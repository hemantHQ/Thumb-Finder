from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path
import csv
import re
import shutil
import uuid

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps, ImageStat
from .offline_worker import EIGHT_K, UHD

SIZE = (1280, 720)
AI_INPUT_SIZE = (UHD[0] // 2, UHD[1] // 2)
ADJUSTMENTS = ("Brightness", "Contrast", "Highlights", "Shadows", "Temperature",
               "Tint", "Saturation", "Vibrance", "Clarity", "Sharpness")


@dataclass
class Edit:
    crop: int = 50
    vertical: int = 50
    zoom: int = 100
    text: str = ""
    quality: int = 94
    values: dict = field(default_factory=dict)
    enhanced_image: bytes = b""
    repair_layers: tuple[bytes, ...] = ()

    @property
    def enhanced(self):
        return bool(self.enhanced_image)


@dataclass
class Candidate:
    source: bytes = b""
    filename: str = ""
    edit: Edit = field(default_factory=Edit)
    undo: list = field(default_factory=list)
    redo: list = field(default_factory=list)

    def change(self, edit):
        if self.edit != edit:
            self.undo.append(self.edit)
            del self.undo[:-80]
            self.redo.clear()
            self.edit = edit

    def step(self, backwards):
        origin, destination = (self.undo, self.redo) if backwards else (self.redo, self.undo)
        if origin:
            destination.append(self.edit)
            self.edit = origin.pop()


def open_image(data):
    with Image.open(BytesIO(data)) as image:
        return ImageOps.exif_transpose(image).convert("RGB")


def auto_adjust(data):
    image = open_image(data)
    image.thumbnail((320, 320))
    luma = image.convert("L")
    gray = ImageStat.Stat(luma)
    histogram = luma.histogram()
    def percentile(fraction):
        target = sum(histogram) * fraction
        seen = 0
        for level, count in enumerate(histogram):
            seen += count
            if seen >= target:
                return level
        return 255
    dark, middle, bright = (percentile(fraction) for fraction in (0.1, 0.5, 0.95))
    return {
        "Brightness": max(-12, min(16, round((123 - middle) / 5))),
        "Contrast": max(0, min(12, round((155 - (bright - dark)) / 9))) if gray.stddev[0] > 12 else 0,
        "Highlights": -max(0, round((bright - 175) / 4)),
        "Shadows": max(0, round((60 - dark) / 3)),
        "Vibrance": 6,
        "Sharpness": 6,
    }


def render(source, edit, size=SIZE, original=False):
    if original:
        return crop_source(source, edit, size)
    if edit.enhanced or edit.repair_layers:
        image = edit_pixels(source, edit).resize(size, Image.Resampling.LANCZOS)
    else:
        image = crop_source(source, edit, size)
    return apply_adjustments(image, edit, size)


def edit_pixels(source, edit):
    image = open_image(edit.enhanced_image) if edit.enhanced else crop_source(source, edit, AI_INPUT_SIZE)
    for data in edit.repair_layers:
        with Image.open(BytesIO(data)) as layer:
            image.paste(layer, mask=layer.getchannel("A"))
    return image


def crop_source(source, edit, size):
    return crop_image(open_image(source), edit, size)


def crop_image(image, edit, size):
    width, height = image.size
    factor = min(width / size[0], height / size[1]) * 100 / edit.zoom
    crop_width, crop_height = size[0] * factor, size[1] * factor
    left = (width - crop_width) * edit.crop / 100
    top = (height - crop_height) * edit.vertical / 100
    return image.resize(size, Image.Resampling.LANCZOS, box=(left, top, left + crop_width, top + crop_height))


def trim_black_borders(image):
    probe = image.convert("L")
    probe.thumbnail((480, 480), Image.Resampling.BOX)
    width, height = probe.size
    if min(width, height) < 32:
        return image
    pixels = probe.tobytes()

    def band(edge, length, line, coverage):
        minimum = max(2, round(length * 0.01))
        limit = round(length * 0.21)
        depth = 0
        for index in range(limit + 1):
            values = line(edge(index))
            if sum(value <= 16 for value in values) < len(values) * coverage:
                break
            depth += 1
        if not minimum <= depth <= limit:
            return 0
        interior = line(edge(min(length - 1, depth + 3)))
        return depth if sum(value > 30 for value in interior) >= len(interior) * 0.18 else 0

    x_margin = width // 12

    def row(y):
        return pixels[y * width + x_margin:(y + 1) * width - x_margin]

    top = band(lambda index: index, height, row, 0.98)
    bottom = band(lambda index: height - 1 - index, height, row, 0.98)
    y_margin = max(1, (height - top - bottom) // 12)

    def column(x):
        return pixels[(top + y_margin) * width + x:(height - bottom - y_margin) * width + x:width]

    left = band(lambda index: index, width, column, 0.98)
    right = band(lambda index: width - 1 - index, width, column, 0.98)
    if not any((top, bottom, left, right)):
        return image
    return image.crop((round(left * image.width / width), round(top * image.height / height),
                       image.width - round(right * image.width / width),
                       image.height - round(bottom * image.height / height)))


def black_border_selections(image):
    """Return normalized box masks for solid dark bars at the outer image edges."""
    probe = image.convert("L")
    probe.thumbnail((640, 640), Image.Resampling.BOX)
    width, height = probe.size
    if min(width, height) < 64:
        return []
    pixels = probe.tobytes()

    def scan(length, line, sample_count):
        minimum = max(3, round(length * 0.018))
        maximum = round(length * 0.22)
        depth = 0
        for index in range(maximum):
            values = line(index)
            if sum(value <= 18 for value in values) < sample_count * 0.985:
                break
            depth += 1
        if depth < minimum or depth >= maximum:
            return 0
        inside = line(min(length - 1, depth + 3))
        return depth if sum(value > 30 for value in inside) >= sample_count * 0.12 else 0

    x0, x1 = round(width * 0.04), round(width * 0.96)
    y0, y1 = round(height * 0.04), round(height * 0.96)

    def row(index):
        y = index if index < height // 2 else height - 1 - index
        return pixels[y * width + x0:y * width + x1]

    top = scan(height, row, x1 - x0)
    bottom = 0
    if top < height * 0.22:
        # Bottom-edge rows are scanned in reverse, independently of the top band.
        def bottom_row(index):
            y = height - 1 - index
            return pixels[y * width + x0:y * width + x1]
        bottom = scan(height, bottom_row, x1 - x0)

    # Scan the horizontal sides only through the visible picture, excluding detected bars.
    visible_top = min(height - 1, top + 3)
    visible_bottom = max(visible_top + 1, height - bottom - 3)
    sample_height = visible_bottom - visible_top

    def column(index, reverse=False):
        x = width - 1 - index if reverse else index
        return pixels[visible_top * width + x:visible_bottom * width + x:width]

    left = scan(width, lambda index: column(index), sample_height)
    right = scan(width, lambda index: column(index, True), sample_height)
    boxes = []
    if top:
        boxes.append(("box", [(0.0, 0.0), (1.0, top / height)], 0.04))
    if bottom:
        boxes.append(("box", [(0.0, (height - bottom) / height), (1.0, 1.0)], 0.04))
    if left:
        boxes.append(("box", [(0.0, visible_top / height), (left / width, visible_bottom / height)], 0.04))
    if right:
        boxes.append(("box", [((width - right) / width, visible_top / height),
                               (1.0, visible_bottom / height)], 0.04))
    return boxes


def enhancement_input(source, edit, max_width=AI_INPUT_SIZE[0]):
    if edit.repair_layers:
        image = trim_black_borders(edit_pixels(source, edit))
        edit = Edit()
    else:
        image = trim_black_borders(open_image(source))
    # Keep native pixels when available; smaller inputs are prepared at 960 px
    # so the x4 model can produce a full 4K frame without the old 1920 px cost.
    width = max(960, min(image.width, max_width))
    height = max(1, round(width * 9 / 16))
    return crop_image(image, edit, (width, height))


def apply_adjustments(image, edit, size):
    values = edit.values
    for name, enhancer in (("Brightness", ImageEnhance.Brightness), ("Contrast", ImageEnhance.Contrast),
                           ("Saturation", ImageEnhance.Color), ("Sharpness", ImageEnhance.Sharpness)):
        if values.get(name):
            image = enhancer(image).enhance(1 + values[name] / 100)
    shadows = values.get("Shadows", 0)
    highlights = values.get("Highlights", 0)
    warmth = values.get("Temperature", 0) * 0.45
    tint = values.get("Tint", 0) * 0.3
    if any((shadows, highlights, warmth, tint)):
        lookup = []
        for bias in (warmth + tint, -tint, -warmth + tint):
            for level in range(256):
                t = level / 255
                delta = 1.8 * (shadows * (1 - t) ** 2 + highlights * t ** 2) * t * (1 - t)
                lookup.append(max(0, min(255, round(level + delta + bias))))
        image = image.point(lookup)
    vibrance = values.get("Vibrance", 0)
    if vibrance:
        red, green, blue = image.split()
        from PIL import ImageChops
        maximum = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        minimum = ImageChops.darker(ImageChops.darker(red, green), blue)
        mask = ImageOps.invert(ImageChops.subtract(maximum, minimum))
        image = Image.composite(ImageEnhance.Color(image).enhance(1 + vibrance / 100), image, mask)
    clarity = values.get("Clarity", 0)
    if clarity > 0:
        image = image.filter(ImageFilter.UnsharpMask(max(1, size[0] // 160), clarity, 4))
    elif clarity < 0:
        image = Image.blend(image, image.filter(ImageFilter.GaussianBlur(2)), -clarity / 160)
    if edit.text.strip():
        draw = ImageDraw.Draw(image)
        text = edit.text.strip()
        stroke = max(1, size[0] // 250)
        for pixels in range(size[0] // 11, 8, -2):
            font = ImageFont.load_default(size=pixels)
            if draw.textlength(text, font=font) <= size[0] * 0.9:
                break
        draw.text((size[0] // 2, int(size[1] * 0.92)), text, anchor="ms", font=font,
                  fill="white", stroke_width=stroke, stroke_fill="#111111")
    return image


def image_bytes(image):
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def save_jpeg(candidate, path):
    if candidate.edit.enhanced:
        with Image.open(BytesIO(candidate.edit.enhanced_image)) as enhanced:
            size = enhanced.size
    else:
        image = open_image(candidate.source)
        # Use all available source detail while keeping the editor's 16:9 output.
        width = max(SIZE[0], min(image.width, round(image.height * 16 / 9)))
        size = (width, round(width * 9 / 16))
        untouched = (not candidate.edit.enhanced and not candidate.edit.repair_layers and
                     candidate.edit.crop == 50 and candidate.edit.vertical == 50 and
                     candidate.edit.zoom == 100 and not candidate.edit.text.strip() and
                     candidate.edit.quality == 94 and not candidate.edit.values)
        if untouched:
            try:
                with Image.open(BytesIO(candidate.source)) as original:
                    if (original.format == "JPEG" and original.size == size and
                            original.getexif().get(274, 1) == 1):
                        Path(path).write_bytes(candidate.source)
                        return size
            except (OSError, ValueError):
                pass
    render(candidate.source, candidate.edit, size).save(
        path, "JPEG", quality=candidate.edit.quality, optimize=True, progressive=True)
    with Image.open(path) as result:
        if result.size != size or result.format != "JPEG":
            raise ValueError("The saved image failed JPEG validation.")
        result.verify()
    return size


def download(candidate, path):
    path = Path(path)
    temporary = path.with_name(f".thumb-finder-{uuid.uuid4().hex}.tmp")
    try:
        size = save_jpeg(candidate, temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return size


def export(candidates, directory, project):
    if len(candidates) != 3 or not all(candidate.source for candidate in candidates):
        raise ValueError("Load an image into each of A, B and C before exporting.")
    safe = re.sub(r'[^\w -]+', '', project).strip()[:65] or "Untitled movie"
    project_dir = Path(directory) / f"Movie - {safe}"
    project_dir.mkdir(parents=True, exist_ok=True)
    run = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    staging = project_dir / f".{run}.partial"
    final = project_dir / run
    staging.mkdir()
    try:
        with (staging / "manifest.csv").open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file)
            writer.writerow(("Candidate", "File", "Source", "Width", "Height", "Quality", "Bytes"))
            for label, candidate in zip("ABC", candidates):
                path = staging / f"{label}.jpg"
                size = save_jpeg(candidate, path)
                source = candidate.filename
                if source and source[0] in "=+-@\t\r\n":
                    source = "'" + source
                writer.writerow((label, path.name, source, *size, candidate.edit.quality, path.stat().st_size))
        staging.rename(final)
    except Exception:
        shutil.rmtree(staging)
        raise
    return final
