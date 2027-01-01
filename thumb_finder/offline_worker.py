"""Run the downloaded models within the optional Python environment."""
import sys
import os

UHD = (3840, 2160)
EIGHT_K = (7680, 4320)


def repair_region(image, selection, reconstruct):
    from PIL import Image, ImageFilter

    box = selection.getbbox()
    if not box:
        return None
    margin = max(2, min(5, round(image.width / 400)))
    fill_mask = selection.filter(ImageFilter.MaxFilter(2 * margin + 1))
    left, top, right, bottom = fill_mask.getbbox()
    span = max(right - left, bottom - top)
    width, height = image.size
    # Large removals need the composition and scene geometry of the full frame.
    wide_repair = (right - left >= width * 0.27 or bottom - top >= height * 0.4)
    side = max(image.size) if wide_repair else max(320, round(span * 2.0) + 48)

    def axis(low, high, size):
        if side >= size:
            return 0, size
        start = min(max(0, (low + high - side) // 2), size - side)
        return start, start + side

    x1, x2 = axis(left, right, image.width)
    y1, y2 = axis(top, bottom, image.height)
    context = image.crop((x1, y1, x2, y2))
    local_mask = fill_mask.crop((x1, y1, x2, y2))
    side = max(context.size)
    offset = ((side - context.width) // 2, (side - context.height) // 2)
    # Extend edge pixels where the source is narrower than the model's square input.
    square = Image.new("RGB", (side, side))
    x, y = offset
    if y:
        square.paste(context.crop((0, 0, context.width, 1)).resize((side, y)), (0, 0))
    if y + context.height < side:
        height = side - y - context.height
        square.paste(context.crop((0, context.height - 1, context.width, context.height)).resize((side, height)),
                     (0, y + context.height))
    if x:
        square.paste(context.crop((0, 0, 1, context.height)).resize((x, side)), (0, 0))
    if x + context.width < side:
        width = side - x - context.width
        square.paste(context.crop((context.width - 1, 0, context.width, context.height)).resize((width, side)),
                     (x + context.width, 0))
    square.paste(context, offset)
    model_mask = Image.new("L", square.size)
    model_mask.paste(local_mask, offset)
    resized_mask = model_mask.resize((512, 512), Image.Resampling.BILINEAR).point(lambda level: 255 if level > 8 else 0)
    prediction = reconstruct(square.resize((512, 512), Image.Resampling.LANCZOS), resized_mask)
    patch = prediction.resize(square.size, Image.Resampling.LANCZOS).crop(
        (x, y, x + context.width, y + context.height))
    patch = match_repair_edges(patch, context, local_mask)
    # Keep the entire inpainted area opaque, then feather into a narrow collar.
    blend = local_mask.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(0.9))
    blend.paste(255, mask=local_mask)
    bounds = blend.getbbox()
    patch = patch.crop(bounds)
    patch.putalpha(blend.crop(bounds))
    return (x1 + bounds[0], y1 + bounds[1]), patch


def match_repair_edges(patch, context, mask):
    from PIL import ImageChops, ImageFilter, ImageStat

    collar = ImageChops.subtract(mask.filter(ImageFilter.MaxFilter(17)), mask)
    if not collar.getbbox():
        return patch
    reference = ImageStat.Stat(context, collar).median
    prediction = ImageStat.Stat(patch, collar).median
    differences = [int(wanted - actual) for wanted, actual in zip(reference, prediction)]
    if max(map(abs, differences)) > 22:
        return patch
    # Compensate for small model color shifts measured just outside the repair.
    lut = [max(0, min(255, level + round(delta * 0.65)))
           for delta in differences for level in range(256)]
    return patch.point(lut)


def finish_enhancement(upscaled, original, output_size=UHD, strength=80):
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps, ImageStat

    # Work at 4K before enlarging to 8K to keep intermediate buffers smaller.
    working_size = UHD if output_size == EIGHT_K else output_size
    clean = upscaled.resize(working_size, Image.Resampling.LANCZOS)
    baseline = original.resize(working_size, Image.Resampling.LANCZOS)
    # Let people trade stronger AI detail for a more natural, source-preserving result.
    clean = Image.blend(baseline, clean, max(0, min(100, int(strength))) / 100)
    del baseline
    probe = clean.resize((160, 90), Image.Resampling.BOX).convert("L")
    levels = ImageStat.Stat(probe)
    if levels.stddev[0] < 8:
        return clean if clean.size == output_size else clean.resize(output_size, Image.Resampling.LANCZOS)
    light = levels.mean[0]
    gain = 1 + max(-0.035, min(0.10, (112 - light) / 600))
    curve = [max(0, min(255, round(level + (gain - 1) * level * (1 - level / 256))))
             for level in range(256)]
    clean = clean.point(curve * 3)
    if 55 <= light <= 185:
        stretch = ImageOps.autocontrast(clean, cutoff=0.5, preserve_tone=True)
        clean = Image.blend(clean, stretch, 0.12)
        del stretch
    clean = ImageEnhance.Color(clean).enhance(1.035)
    clean = clean.filter(ImageFilter.UnsharpMask(radius=1.2, percent=25, threshold=4))
    return clean if clean.size == output_size else clean.resize(output_size, Image.Resampling.LANCZOS)


def enhancer_session(model, options, ort):
    """Prefer Core ML for SwinIR on Apple Silicon and retain a CPU fallback."""
    import platform
    from pathlib import Path

    if (sys.platform == "darwin" and platform.machine() == "arm64" and
            "CoreMLExecutionProvider" in ort.get_available_providers()):
        cache = Path(model).parent / (Path(model).stem + "-coreml-cache")
        try:
            cache.mkdir(exist_ok=True)
            providers = [("CoreMLExecutionProvider", {
                "ModelFormat": "MLProgram", "MLComputeUnits": "ALL",
                "RequireStaticInputShapes": "1", "ModelCacheDirectory": str(cache),
            }), "CPUExecutionProvider"]
            return ort.InferenceSession(str(model), sess_options=options, providers=providers)
        except Exception:
            pass
    return ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])


def detect_faces(image, detector, np):
    """Find face boxes with YuNet without identifying or storing anyone."""
    target = 320
    scale = min(target / image.width, target / image.height)
    resized_size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    offset = ((target - resized_size[0]) // 2, (target - resized_size[1]) // 2)
    canvas = np.zeros((target, target, 3), dtype=np.uint8)
    pixels = np.asarray(image.resize(resized_size), dtype=np.uint8)[:, :, ::-1].copy()
    canvas[offset[1]:offset[1] + resized_size[1], offset[0]:offset[0] + resized_size[0]] = pixels
    _, detections = detector.detect(canvas)
    if detections is None:
        return []
    faces = []
    for detection in detections:
        x, y, width, height = (float(value) for value in detection[:4])
        left = max(0, round((x - offset[0]) / scale))
        top = max(0, round((y - offset[1]) / scale))
        right = min(image.width, round((x + width - offset[0]) / scale))
        bottom = min(image.height, round((y + height - offset[1]) / scale))
        if right - left >= 18 and bottom - top >= 18:
            faces.append((left, top, right, bottom, float(detection[-1])))
    return sorted(faces, key=lambda face: face[-1], reverse=True)[:6]


def swinir_upscale(image, session, np, Image):
    """Run the fixed 256-pixel SwinIR export with overlapping tile borders."""
    width, height = image.size
    stride, border, tile_size = 192, 32, 256
    pixels = np.asarray(image, dtype=np.uint8)
    extra_x, extra_y = (-width) % stride, (-height) % stride
    padded = np.pad(pixels, ((border, border + extra_y), (border, border + extra_x), (0, 0)),
                    mode="reflect" if min(width, height) > 1 else "edge")
    output = Image.new("RGB", (width * 4, height * 4))
    input_name = session.get_inputs()[0].name

    def infer(tile):
        tensor = (tile.astype(np.float32) / 255).transpose(2, 0, 1)[None].copy()
        result = session.run(None, {input_name: tensor})[0][0].transpose(1, 2, 0)
        return Image.fromarray((result * 255).clip(0, 255).round().astype(np.uint8))

    for y in range(0, height, stride):
        for x in range(0, width, stride):
            tile = padded[y:y + tile_size, x:x + tile_size]
            patch = infer(tile)
            w, h = min(stride, width - x), min(stride, height - y)
            patch = patch.crop((border * 4, border * 4, (border + w) * 4, (border + h) * 4))
            output.paste(patch, (x * 4, y * 4))
    return output, padded, infer


def enhance_face_regions(image, upscaled, padded, infer, detector, np, Image):
    """Blend a centered SwinIR tile over each detected face."""
    from PIL import ImageDraw, ImageFilter

    for left, top, right, bottom, _ in detect_faces(image, detector, np)[:3]:
        cx, cy = (left + right) / 2, (top + bottom) / 2
        x = min(max(0, round(cx - 128)), max(0, image.width - 192))
        y = min(max(0, round(cy - 128)), max(0, image.height - 192))
        tile = padded[y:y + 256, x:x + 256]
        patch = infer(tile).crop((128, 128, 896, 896))
        w, h = min(192, image.width - x) * 4, min(192, image.height - y) * 4
        patch = patch.crop((0, 0, w, h))
        mask = Image.new("L", patch.size, 0)
        draw = ImageDraw.Draw(mask)
        fx, fy = (cx - x) * 4, (cy - y) * 4
        rx, ry = (right - left) * 3.8, (bottom - top) * 5
        draw.ellipse((fx - rx, fy - ry, fx + rx, fy + ry), fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(max(5, round(min(rx, ry) * 0.18))))
        upscaled.paste(patch, (x * 4, y * 4), mask)


def moebius_inpaint(context, resized_mask, encoder, denoiser, decoder, np, Image):
    """Run the 512 px Moebius ONNX pipeline with the validated 20-step DDIM schedule."""
    image = np.asarray(context, dtype=np.float32) / 127.5 - 1.0
    image = image.transpose(2, 0, 1)[None].copy()
    mask = (np.asarray(resized_mask, dtype=np.float32)[None, None] / 255).clip(0, 1)
    masked_image = image * (1.0 - mask)
    masked_mean = encoder.run(None, {"image": masked_image})[0][:, :4] * 0.13025
    mask_pixels = np.asarray(
        Image.fromarray((mask[0, 0] * 255).astype(np.uint8)).resize((64, 64), Image.Resampling.NEAREST),
        dtype=np.float32,
    )[None, None] / 255

    rng = np.random.default_rng()
    latent = rng.standard_normal((1, 4, 64, 64), dtype=np.float32)
    latent += np.float32(0.0357) * rng.standard_normal((1, 4, 1, 1), dtype=np.float32)
    betas = np.linspace(np.sqrt(0.00085), np.sqrt(0.012), 1000, dtype=np.float64) ** 2
    alpha_products = np.cumprod(1.0 - betas)
    ids = np.stack((np.arange(10, 20), np.arange(0, 10))).astype(np.int64)
    doubled_mask = np.concatenate((mask_pixels, mask_pixels), axis=0)
    doubled_context = np.concatenate((masked_mean, masked_mean), axis=0)

    for timestep in range(950, -1, -50):
        doubled_latent = np.concatenate((latent, latent), axis=0)
        model_input = np.concatenate((doubled_latent, doubled_mask, doubled_context), axis=1)
        times = np.asarray((timestep, timestep), dtype=np.int64)
        noise = denoiser.run(None, {"latent": model_input, "timesteps": times, "input_ids": ids})[0]
        guided = noise[:1] + 2.0 * (noise[1:] - noise[:1])
        alpha = alpha_products[timestep]
        previous = timestep - 50
        previous_alpha = alpha_products[previous] if previous >= 0 else 1.0
        predicted_clean = (latent - np.sqrt(1.0 - alpha) * guided) / np.sqrt(alpha)
        latent = (np.sqrt(previous_alpha) * predicted_clean +
                  np.sqrt(1.0 - previous_alpha) * guided).astype(np.float32, copy=False)

    decoded = decoder.run(None, {"latent": latent / np.float32(0.13025)})[0]
    pixels = ((decoded[0].transpose(1, 2, 0) + 1.0) * 127.5).clip(0, 255).round().astype(np.uint8)
    return Image.fromarray(pixels)


def main():
    packages, tool, model, source, output, *masks = sys.argv[1:]
    sys.path.insert(0, packages)

    import numpy as np
    import onnxruntime as ort
    from PIL import Image

    options = ort.SessionOptions()
    thread_limit = 6 if sys.platform == "darwin" else 8
    options.intra_op_num_threads = min(thread_limit, max(2, (os.cpu_count() or 4) - 1))
    options.inter_op_num_threads = 1
    if tool == "remove":
        from pathlib import Path

        prefix = Path(model).with_suffix("")
        encoder = ort.InferenceSession(str(prefix) + "-vae_encoder.onnx", sess_options=options,
                                       providers=["CPUExecutionProvider"])
        denoiser = ort.InferenceSession(str(prefix) + "-unet.onnx", sess_options=options,
                                        providers=["CPUExecutionProvider"])
        decoder = ort.InferenceSession(str(prefix) + "-vae_decoder.onnx", sess_options=options,
                                       providers=["CPUExecutionProvider"])
        session = None
        detector = None
    else:
        from pathlib import Path
        import cv2

        prefix = Path(model).with_suffix("")
        enhancer_model = str(prefix) + "-swinir.onnx"
        session = enhancer_session(enhancer_model, options, ort)
        detector = cv2.FaceDetectorYN.create(str(prefix) + "-yunet.onnx", "", (320, 320),
                                             0.72, 0.30, 5000)
    with Image.open(source) as file:
        image = file.convert("RGB")

    if tool == "remove":
        def reconstruct(context, resized_mask):
            return moebius_inpaint(context, resized_mask, encoder, denoiser, decoder, np, Image)

        layer = Image.new("RGBA", image.size)
        for path in masks:
            with Image.open(path) as file:
                selection = file.convert("L")
            repair = repair_region(image, selection, reconstruct)
            if repair is not None:
                position, patch = repair
                layer.alpha_composite(patch, position)
                image.paste(patch, position, patch.getchannel("A"))
        image = layer
    else:
        _, resolution, strength = tool.split("-")
        strength = int(strength)
        output_size = EIGHT_K if resolution == "8k" else UHD
        def upscale_with(current):
            result, padded, infer = swinir_upscale(image, current, np, Image)
            enhance_face_regions(image, result, padded, infer, detector, np, Image)
            return result

        try:
            upscale = upscale_with(session)
        except Exception:
            if "CoreMLExecutionProvider" not in session.get_providers():
                raise
            session = ort.InferenceSession(enhancer_model, sess_options=options, providers=["CPUExecutionProvider"])
            upscale = upscale_with(session)
        image = finish_enhancement(upscale, image, output_size, strength)
    image.save(output)


if __name__ == "__main__":
    main()
