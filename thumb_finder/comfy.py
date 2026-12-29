"""Local ComfyUI model setup and prompt workflows for Create."""
from pathlib import Path
from secrets import randbits, token_hex
from time import monotonic, sleep
from urllib.parse import urlsplit
import os
import subprocess

import requests
from PIL import Image, ImageOps

from .studio import image_bytes, open_image

DEFAULT_SERVER = "http://127.0.0.1:8188"
SETUP_URL = "https://docs.comfy.org/installation/desktop"
MODEL_FILES = {
    "z-image": (
        ("diffusion_models/z_image_turbo_bf16.safetensors",
         "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/diffusion_models/z_image_turbo_bf16.safetensors"),
        ("text_encoders/qwen_3_4b.safetensors",
         "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/text_encoders/qwen_3_4b.safetensors"),
        ("vae/ae.safetensors",
         "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/vae/ae.safetensors"),
    ),
    "flux-klein": (
        ("diffusion_models/flux-2-klein-4b-fp8.safetensors",
         "https://huggingface.co/black-forest-labs/FLUX.2-klein-4b-fp8/resolve/main/flux-2-klein-4b-fp8.safetensors"),
        ("text_encoders/qwen_3_4b.safetensors",
         "https://huggingface.co/Comfy-Org/Flux-2-Klein-4B/resolve/main/split_files/text_encoders/qwen_3_4b.safetensors"),
        ("vae/flux2-vae.safetensors",
         "https://huggingface.co/Comfy-Org/Flux-2-Klein-4B/resolve/main/split_files/vae/flux2-vae.safetensors"),
    ),
    "realvis-xl": (
        ("checkpoints/RealVisXL_V5.0_fp16.safetensors",
         "https://huggingface.co/SG161222/RealVisXL_V5.0/resolve/main/RealVisXL_V5.0_fp16.safetensors"),
    ),
}
MODELS = (
    ("Z Image Turbo", "z-image", "Fast 8-step model · about 20 GB of files; needs substantial memory"),
    ("FLUX.2 [klein] 4B", "flux-klein", "Fast image generation and reference editing · about 13 GB of files; needs substantial memory"),
    ("RealVisXL V5.0 (SDXL)", "realvis-xl", "Photorealistic SDXL checkpoint · about 7 GB"),
)
CONCEPTS = ("Close-up of the lead actor with a strong expression.",
            "Medium shot framing a dramatic confrontation.",
            "Wide action shot with a clear focal subject.")
MAX_MODEL_FILE = 40_000_000_000


def server_url(value):
    value = value.strip().rstrip("/")
    parsed = urlsplit(value)
    local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if (not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment
            or (parsed.scheme != "https" and not (local and parsed.scheme == "http"))):
        raise ValueError("Use a local HTTP URL or an HTTPS URL for your ComfyUI server.")
    return value


def model_paths(root, key):
    base = Path(root) / "models"
    return tuple((base / folder / filename, url)
                 for item, url in MODEL_FILES[key]
                 for folder, filename in (item.split("/", 1),))


def model_ready(root, key):
    try:
        return all(path.is_file() and path.stat().st_size > 10_000_000
                   for path, _ in model_paths(root, key))
    except OSError:
        return False


def install_model(root, key, report, stop):
    if key not in MODEL_FILES:
        raise ValueError("Choose one of the supported local models.")
    root = Path(root)
    for path, url in model_paths(root, key):
        if path.is_file() and path.stat().st_size > 10_000_000:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".download")
        size = 0
        try:
            with requests.get(url, stream=True, timeout=(10, 45)) as response:
                response.raise_for_status()
                total = int(response.headers.get("Content-Length", 0))
                if total > MAX_MODEL_FILE:
                    raise ValueError("The model file is larger than expected.")
                with temporary.open("wb") as output:
                    for chunk in response.iter_content(1024 * 1024):
                        if stop.is_set():
                            raise ValueError("Model download canceled.")
                        if not chunk:
                            continue
                        size += len(chunk)
                        if size > MAX_MODEL_FILE:
                            raise ValueError("The model file is larger than expected.")
                        output.write(chunk)
                        if total:
                            report(f"Downloading {path.name} · {size * 100 // total}%")
        except requests.RequestException:
            temporary.unlink(missing_ok=True)
            raise ValueError(f"Could not download {path.name}. Check your connection and retry.") from None
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        if size < 10_000_000 or (total and size != total):
            temporary.unlink(missing_ok=True)
            raise ValueError(f"The downloaded {path.name} is incomplete. Retry the download.")
        temporary.replace(path)
    if not model_ready(root, key):
        raise ValueError("The model files did not pass their size check. Retry the download.")


def delete_model(root, key):
    for path, _ in model_paths(root, key):
        if path.name == "qwen_3_4b.safetensors":
            other = "flux-klein" if key == "z-image" else "z-image"
            if model_paths(root, other)[0][0].is_file():
                continue
        path.unlink(missing_ok=True)


def _nodes():
    graph = {}

    def node(key, class_type, **inputs):
        graph[str(key)] = {"class_type": class_type, "inputs": inputs}
        return [str(key), 0]
    return graph, node


def workflow(prompt, images, seed, model="flux-klein"):
    width, height = 1024, 576
    graph, node = _nodes()
    if model == "flux-klein":
        condition = node("4", "CLIPTextEncode",
                         clip=node("2", "CLIPLoader", clip_name="qwen_3_4b.safetensors",
                                   type="flux2", device="default"), text=prompt)
        model_node = node("1", "UNETLoader", unet_name="flux-2-klein-4b-fp8.safetensors", weight_dtype="default")
        vae = node("3", "VAELoader", vae_name="flux2-vae.safetensors")
        for index, name in enumerate(images, 20):
            pixels = node(str(index * 3), "LoadImage", image=name)
            latent_ref = node(str(index * 3 + 1), "VAEEncode", pixels=pixels, vae=vae)
            condition = node(str(index * 3 + 2), "ReferenceLatent", conditioning=condition, latent=latent_ref)
        latent = node("5", "EmptyFlux2LatentImage", width=width, height=height, batch_size=1)
        schedule = node("6", "Flux2Scheduler", steps=4, width=width, height=height)
        guider = node("7", "BasicGuider", model=model_node, conditioning=condition)
        sampler = node("8", "KSamplerSelect", sampler_name="euler")
        noise = node("9", "RandomNoise", noise_seed=seed)
        samples = node("10", "SamplerCustomAdvanced", noise=noise, guider=guider, sampler=sampler,
                       sigmas=schedule, latent_image=latent)
        decoded = node("11", "VAEDecode", samples=samples, vae=vae)
    elif model == "z-image":
        model_node = node("1", "UNETLoader", unet_name="z_image_turbo_bf16.safetensors", weight_dtype="default")
        encoder = node("2", "CLIPLoader", clip_name="qwen_3_4b.safetensors", type="lumina2", device="default")
        vae = node("3", "VAELoader", vae_name="ae.safetensors")
        positive = node("4", "CLIPTextEncode", clip=encoder, text=prompt)
        negative = node("5", "CLIPTextEncode", clip=encoder, text="")
        latent = node("6", "EmptySD3LatentImage", width=width, height=height, batch_size=1)
        if images:
            pixels = node("20", "LoadImage", image=images[0])
            latent = node("21", "VAEEncode", pixels=pixels, vae=vae)
        sampled_model = node("7", "ModelSamplingAuraFlow", model=model_node, shift=3.0)
        samples = node("8", "KSampler", model=sampled_model, positive=positive, negative=negative,
                       latent_image=latent, seed=seed, steps=8, cfg=1.0, sampler_name="res_multistep",
                       scheduler="simple", denoise=0.72 if images else 1.0)
        decoded = node("9", "VAEDecode", samples=samples, vae=vae)
    else:
        checkpoint = node("1", "CheckpointLoaderSimple", ckpt_name="RealVisXL_V5.0_fp16.safetensors")
        positive = node("2", "CLIPTextEncode", clip=["1", 1], text=prompt)
        negative = node("3", "CLIPTextEncode", clip=["1", 1], text="")
        latent = node("4", "EmptyLatentImage", width=width, height=height, batch_size=1)
        if images:
            pixels = node("20", "LoadImage", image=images[0])
            latent = node("21", "VAEEncode", pixels=pixels, vae=["1", 2])
        samples = node("5", "KSampler", model=["1", 0], positive=positive, negative=negative,
                       latent_image=latent, seed=seed, steps=28, cfg=6.0, sampler_name="dpmpp_2m",
                       scheduler="karras", denoise=0.68 if images else 1.0)
        decoded = node("6", "VAEDecode", samples=samples, vae=["1", 2])
    output = "12" if model == "flux-klein" else "9" if model == "z-image" else "6"
    node(output, "PreviewImage", images=decoded)
    return graph


class ComfyUI:
    def __init__(self, server, stop, session, root=None):
        self.server = server_url(server)
        self.stop = stop
        self.session = session
        self.root = Path(root) if root else None

    def call(self, method, path, **kwargs):
        try:
            response = self.session.request(method, self.server + path, timeout=(4, 15),
                                            allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise ValueError("Could not reach the local ComfyUI engine.") from None
        if not 200 <= response.status_code < 300:
            if path == "/prompt" and response.status_code == 400:
                try:
                    body = response.json()
                    errors = [error for item in body.get("node_errors", {}).values()
                              for error in item.get("errors", [])]
                    detail = (errors[0].get("details") or errors[0].get("message")) if errors else ""
                except (AttributeError, KeyError, TypeError, ValueError):
                    detail = ""
                raise ValueError("ComfyUI rejected the workflow. Update ComfyUI and check that the selected model is installed."
                                 + (f" {detail[:170]}" if detail else ""))
            raise ValueError(f"ComfyUI returned HTTP {response.status_code}. Check the local setup.")
        return response

    def ensure_server(self):
        try:
            self.call("GET", "/system_stats")
            return
        except ValueError:
            pass
        parsed = urlsplit(self.server)
        if parsed.hostname not in ("127.0.0.1", "localhost", "::1") or not self.root:
            raise ValueError(f"Start ComfyUI locally, then retry. Setup guide: {SETUP_URL}")
        main = self.root / "main.py"
        if not main.is_file():
            raise ValueError(f"Select the ComfyUI folder containing main.py. Setup guide: {SETUP_URL}")
        candidates = (self.root / ".venv" / "bin" / "python", self.root / "venv" / "bin" / "python",
                      self.root / ".venv" / "Scripts" / "python.exe", self.root / "venv" / "Scripts" / "python.exe",
                      self.root / "python_embeded" / "python.exe",
                      self.root.parent / "python_embeded" / "python.exe",
                      self.root.parent / "venv" / "Scripts" / "python.exe")
        python = next((path for path in candidates if path.is_file()), None)
        if not python:
            raise ValueError("No ComfyUI Python environment was found. Start ComfyUI yourself, then retry.")
        port = parsed.port or 8188
        command = [str(python), str(main), "--listen", "127.0.0.1", "--port", str(port)]
        try:
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            subprocess.Popen(command, cwd=self.root, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True, creationflags=flags)
        except OSError:
            raise ValueError("Could not start ComfyUI. Start it manually and retry.") from None
        deadline = monotonic() + 90
        while monotonic() < deadline and not self.stop.wait(1):
            try:
                self.call("GET", "/system_stats")
                return
            except ValueError:
                continue
        raise ValueError("ComfyUI did not start within 90 seconds. Check its local setup and retry.")

    def upload(self, path, widescreen=False):
        image = open_image(Path(path).read_bytes())
        if widescreen:
            image = ImageOps.fit(image, (1024, 576), method=Image.Resampling.LANCZOS)
        else:
            image.thumbnail((1024, 1024))
        filename = f"thumb-finder-{token_hex(8)}.png"
        result = self.call("POST", "/upload/image",
                           files={"image": (filename, image_bytes(image), "image/png")},
                           data={"type": "input", "subfolder": "thumb-finder"}).json()
        return "/".join(filter(None, (result.get("subfolder"), result["name"])))

    def generate(self, prompt, references, count, model, report=lambda _: None):
        names, roles = [], []
        self.ensure_server()
        for role, path in references:
            if path:
                names.append(self.upload(path, widescreen=model != "flux-klein"))
                roles.append(f"Reference {len(names)} is the {role}.")
        base = " ".join((prompt.strip(), *roles, "Cinematic 16:9 movie thumbnail, clear focal subject."))
        concepts = CONCEPTS if count == 3 else ("",) * count
        results = []
        for index, concept in enumerate(concepts, 1):
            if self.stop.is_set():
                break
            report(f"Generating image {index} of {len(concepts)}…")
            data = self.render(f"{base} {concept}".strip(), names, model)
            if data:
                results.append(data)
        return results

    def render(self, prompt, references, model):
        graph = workflow(prompt, references, randbits(63), model)
        result = self.call("POST", "/prompt", json={"prompt": graph, "client_id": token_hex(16)}).json()
        job = result.get("prompt_id")
        if not job:
            raise ValueError("ComfyUI did not return a job ID.")
        output = "12" if model == "flux-klein" else "9" if model == "z-image" else "6"
        deadline = monotonic() + 900
        while monotonic() < deadline and not self.stop.wait(1):
            item = self.call("GET", f"/history/{job}").json().get(job, {})
            if item.get("status", {}).get("status_str") == "error":
                messages = item["status"].get("messages", [])
                details = next((data.get("exception_message", "") for kind, data in messages
                                if kind == "execution_error"), "")
                raise ValueError("ComfyUI could not render this image." + (f" {details[:180]}" if details else ""))
            images = item.get("outputs", {}).get(output, {}).get("images", [])
            if images:
                image = images[0]
                params = {"filename": image["filename"], "subfolder": image.get("subfolder", ""),
                          "type": image.get("type", "temp")}
                data = self.call("GET", "/view", params=params).content
                open_image(data)
                return data
            if item.get("status", {}).get("completed"):
                raise ValueError("ComfyUI finished without returning a preview image.")
        if self.stop.is_set():
            return None
        raise ValueError("ComfyUI took too long. Check its queue before trying again.")
