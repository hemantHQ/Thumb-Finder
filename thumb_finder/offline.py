"""Install the optional CPU engine and launch it outside the GUI process."""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import platform
import subprocess
import sys
import tarfile

import requests
from PIL import Image

from . import studio


@dataclass(frozen=True)
class Model:
    label: str
    megabytes: int
    url: str
    digest: str
    files: tuple = ()


MOEBIUS_REVISION = "5db03f2b707343428068eb987fe55c477b533574"
MOEBIUS_FILES = (
    ("unet", 907,
     f"https://huggingface.co/simonw/Moebius-ONNX/resolve/{MOEBIUS_REVISION}/unet.onnx",
     "e3f90f52f72378339b990459fadb29a68d3c7b5c6851545ba42774f489160b08"),
    ("vae_encoder", 137,
     f"https://huggingface.co/simonw/Moebius-ONNX/resolve/{MOEBIUS_REVISION}/vae_encoder.onnx",
     "b8b81d41e757222a0707665ba9d826703987855e5bed056036b90b988968042f"),
    ("vae_decoder", 198,
     f"https://huggingface.co/simonw/Moebius-ONNX/resolve/{MOEBIUS_REVISION}/vae_decoder.onnx",
     "d90ef0b7f6c8c8b7234459c8b449d70be0033bf1576c842e8b9991baf3934280"),
)
ENHANCE_FILES = (
    ("real_esrgan", 68,
     "https://huggingface.co/SceneWorks/real-esrgan-onnx/resolve/09f741b/real_esrgan_x4.onnx",
     "5c586662929cbc686c1a5c38d9c060dbdb4ea5863a1f7672b8c0761e6b89c033"),
    ("yunet", 1,
     "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
     "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
)
MODELS = {
    "remove": Model("Text Remover · Moebius Quality AI", 1242, "", "", MOEBIUS_FILES),
    "enhance": Model(
        "Face-aware Image Enhancer · Real-ESRGAN x4", 69,
        "https://huggingface.co/SceneWorks/real-esrgan-onnx/resolve/09f741b/real_esrgan_x4.onnx",
        "5c586662929cbc686c1a5c38d9c060dbdb4ea5863a1f7672b8c0761e6b89c033", ENHANCE_FILES),
}
PYTHON_URL = ("https://github.com/astral-sh/python-build-standalone/releases/download/20261110/"
              "cpython-3.11.18%2B20261110-aarch64-apple-darwin-install_only.tar.gz")
PYTHON_HASH = "73f1ed14486aa278d331e95f7d6d452f5cfb69d90b418e26e62fd4846d53557d"
FROZEN = getattr(sys, "frozen", False)
VERSION = (3, 11) if FROZEN else sys.version_info[:2]
RUNTIME = "runtime-ort1311-cv411-py{}{}-{}".format(*VERSION, platform.machine())


def model_path(root, tool):
    model = MODELS[tool]
    if model.files:
        fingerprint = sha256("".join(part[3] for part in model.files).encode()).hexdigest()[:12]
        return root / f"{tool}-{fingerprint}.complete"
    return root / f"{tool}-{model.digest[:12]}.onnx"


def model_part_path(root, tool, part):
    return model_path(root, tool).with_name(f"{model_path(root, tool).stem}-{part}.onnx")


def delete_model(root, tool):
    model = MODELS[tool]
    if model.files:
        for name, _, _, _ in model.files:
            model_part_path(root, tool, name).unlink(missing_ok=True)
        if model.digest:
            (root / f"{tool}-{model.digest[:12]}.onnx").unlink(missing_ok=True)
    model_path(root, tool).unlink(missing_ok=True)


def matches_digest(path, digest):
    current = sha256()
    try:
        with path.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                current.update(chunk)
    except OSError:
        return False
    return current.hexdigest() == digest


def ready(root, tool):
    engine_ready = (FROZEN and sys.platform == "win32") or (root / RUNTIME / ".ready").is_file()
    model = MODELS[tool]
    files_ready = all(model_part_path(root, tool, part[0]).is_file() for part in model.files)
    return engine_ready and (files_ready if model.files else model_path(root, tool).is_file())


def needs_runtime_setup(root):
    return not (FROZEN and sys.platform == "win32") and not (root / RUNTIME / ".ready").is_file()


def download(url, destination, digest, report, stop, title, max_bytes):
    target_hash = sha256()
    size = 0
    last_percent = -1
    try:
        with requests.get(url, stream=True, timeout=(8, 30)) as response:
            response.raise_for_status()
            total = int(response.headers.get("Content-Length", 0))
            if total > max_bytes:
                raise ValueError(f"The {title} download is larger than expected.")
            with destination.open("wb") as file:
                for chunk in response.iter_content(chunk_size=512 * 1024):
                    if stop.is_set():
                        raise ValueError("Setup canceled.")
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError(f"The {title} download is larger than expected.")
                    target_hash.update(chunk)
                    file.write(chunk)
                    if total:
                        percent = min(100, size * 100 // total)
                        if percent != last_percent:
                            report(f"Downloading {title}… {percent}%")
                            last_percent = percent
    except requests.RequestException:
        raise ValueError(f"Could not download {title}. Check your connection and try again.") from None
    if target_hash.hexdigest() != digest:
        raise ValueError(f"The {title} download failed its integrity check. Try again.")


def run_command(args, timeout, stage):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("PYTHON", "PIP_")) and key not in {"DYLD_LIBRARY_PATH", "LD_LIBRARY_PATH"}}
    env["ORT_DISABLE_TELEMETRY"] = "1"
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run([str(arg) for arg in args], env=env, capture_output=True, text=True,
                                errors="replace", timeout=timeout, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError(f"{stage} could not finish. Check available disk space and try again.") from None
    if result.returncode:
        details = (result.stderr or result.stdout).strip().splitlines()
        raise ValueError(f"{stage} failed." + (f" {details[-1][:180]}" if details else ""))


def python_path(root):
    return root / "python" / "bin" / "python3" if FROZEN else Path(sys.executable)


def install(root, tool, report, stop):
    if ready(root, tool):
        return
    root.mkdir(parents=True, exist_ok=True)
    installed = root / RUNTIME
    model = MODELS[tool]
    with TemporaryDirectory(prefix="setup-", dir=root) as directory:
        staging = Path(directory)
        if needs_runtime_setup(root):
            runtime = staging / "runtime"
            runtime.mkdir()
            if FROZEN:
                if sys.platform != "darwin" or platform.machine() != "arm64":
                    raise ValueError("The packaged AI runtime supports Apple Silicon.")
                archive = staging / "python.tar.gz"
                report("Downloading the AI runtime…")
                download(PYTHON_URL, archive, PYTHON_HASH, report, stop, "the AI runtime", 40_000_000)
                with tarfile.open(archive, "r:gz") as bundle:
                    bundle.extractall(runtime, filter="data")
            python = python_path(runtime)
            report("Installing the shared AI engine…")
            run_command([python, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
                         "--index-url", "https://pypi.org/simple", "--only-binary=:all:", "--no-input",
                         "--retries", "2", "--target", runtime / "packages",
                         "onnxruntime==1.31.1", "Pillow>=11,<13",
                         "opencv-python-headless==4.11.0.86"], 300, "AI engine setup")
            run_command([python, "-I", "-c",
                         "import sys; sys.path.insert(0, sys.argv[1]); import onnxruntime, PIL, cv2",
                         runtime / "packages"], 35, "AI engine verification")
            (runtime / ".ready").touch()
            try:
                runtime.rename(installed)
            except OSError:
                if not (installed / ".ready").is_file():
                    raise
        if model.files:
            titles = {
                "remove": {"unet": "Moebius inpainting model", "vae_encoder": "Moebius image encoder",
                           "vae_decoder": "Moebius image decoder"},
                "enhance": {"real_esrgan": "Real-ESRGAN x4 enhancer", "yunet": "YuNet face detector"},
            }
            for name, megabytes, url, digest in model.files:
                target = model_part_path(root, tool, name)
                if target.is_file():
                    continue
                legacy = root / f"{tool}-{model.digest[:12]}.onnx" if model.digest else None
                if (tool == "enhance" and name == "real_esrgan" and legacy and
                        legacy.is_file() and matches_digest(legacy, digest)):
                    legacy.replace(target)
                    continue
                title = titles.get(tool, {}).get(name, f"{model.label} {name.replace('_', ' ')}")
                report(f"Downloading {title}…")
                temporary = staging / f"{name}.onnx"
                download(url, temporary, digest, report, stop, title, (megabytes + 20) * 1_000_000)
                temporary.replace(target)
            model_path(root, tool).touch()
        else:
            target = model_path(root, tool)
            if not target.is_file():
                report(f"Downloading {model.label}…")
                temporary = staging / "model.onnx"
                download(model.url, temporary, model.digest, report, stop, model.label,
                         (model.megabytes + 20) * 1_000_000)
                temporary.replace(target)


def process(root, image, selection, report, stop, resolution="4k", strength=80):
    from .services import repair_masks

    tool = "remove" if selection else "enhance"
    if not ready(root, tool):
        raise ValueError("Download the model before using this tool.")
    if stop.is_set():
        raise ValueError("AI edit canceled.")
    runtime = root / RUNTIME
    with TemporaryDirectory(prefix="edit-", dir=root) as directory:
        folder = Path(directory)
        original, output = (folder / filename for filename in ("source.png", "result.png"))
        image.save(original)
        masks = []
        if selection:
            for index, mask in enumerate(repair_masks(image.size, selection)):
                path = folder / f"mask-{index}.png"
                mask.save(path)
                masks.append(path)
            if not masks:
                raise ValueError("Mark an area on the image before applying removal.")
        worker_tool = "remove" if selection else f"enhance-{resolution}-{int(strength)}"
        output_size = studio.EIGHT_K if not selection and resolution == "8k" else studio.UHD
        report("Rebuilding the selected area…" if selection else f"Enhancing to {resolution.upper()}…")
        if FROZEN and sys.platform == "win32":
            command = [sys.executable, "--ai-worker", sys._MEIPASS, worker_tool,
                       model_path(root, tool), original, output, *masks]
        else:
            command = [python_path(runtime), "-I", Path(__file__).with_name("offline_worker.py"),
                       runtime / "packages", worker_tool, model_path(root, tool), original, output, *masks]
        run_command(command, 1800 if selection else 900, "Local AI edit")
        data = output.read_bytes()
        expected = (image.size, "RGBA") if selection else (output_size, "RGB")
        with Image.open(BytesIO(data)) as result:
            if (result.size, result.mode) != expected:
                raise ValueError("The AI engine returned an image with unexpected dimensions or mode.")
            result.verify()
        return data
