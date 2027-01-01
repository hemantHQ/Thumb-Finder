from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image
from thumb_finder import offline, offline_worker, services


class OfflineSetupTests(TestCase):
    def test_apple_silicon_enhancer_falls_back_to_cpu(self):
        with TemporaryDirectory() as directory:
            model = Path(directory) / "swinir.onnx"
            runtime = Mock()
            runtime.get_available_providers.return_value = ["CoreMLExecutionProvider", "CPUExecutionProvider"]
            runtime.InferenceSession.side_effect = [RuntimeError("Core ML unavailable"), "cpu session"]
            with patch.object(offline_worker.sys, "platform", "darwin"), \
                    patch("platform.machine", return_value="arm64"):
                self.assertEqual(offline_worker.enhancer_session(model, None, runtime), "cpu session")
            self.assertEqual(runtime.InferenceSession.call_args.kwargs["providers"], ["CPUExecutionProvider"])

    def test_swinir_tiles_cover_uneven_image_dimensions(self):
        import numpy as np

        session = Mock()
        session.get_inputs.return_value = [Mock(name="input")]
        session.get_inputs.return_value[0].name = "image"

        def upscale(_, inputs):
            tile = inputs["image"]
            self.assertEqual(tile.shape, (1, 3, 256, 256))
            return [tile.repeat(4, axis=2).repeat(4, axis=3)]

        session.run.side_effect = upscale
        source = Image.new("RGB", (231, 173), (80, 120, 160))
        result, _, _ = offline_worker.swinir_upscale(source, session, np, Image)
        self.assertEqual(result.size, (924, 692))
        self.assertEqual(result.getpixel((923, 691)), (80, 120, 160))

    def test_enhancement_finishes_at_4k_without_tinting_neutrals(self):
        original = Image.new("RGB", (32, 18), (80, 80, 80))
        original.paste((140, 140, 140), (16, 0, 32, 18))
        enhanced = offline_worker.finish_enhancement(original.resize((64, 36)), original)
        self.assertEqual(enhanced.size, (3840, 2160))
        for point in ((150, 500), (1750, 500)):
            red, green, blue = enhanced.getpixel(point)
            self.assertEqual(red, green)
            self.assertEqual(green, blue)

    def test_repair_maps_separate_marks_and_preserves_surroundings(self):
        image = Image.new("RGB", (400, 225), "red")
        selections = (
            ("box", [(0, 0.30), (0.05, 0.44)], 0.04),
            ("brush", [(0.90, 0.60), (0.97, 0.60)], 0.03),
            ("brush", [(0.02, 0.41)], 0.03),
        )
        masks = services.repair_masks(image.size, selections)
        self.assertEqual(len(masks), 2)

        def reconstruct(context, selection):
            self.assertEqual(context.size, (512, 512))
            self.assertEqual(selection.size, (512, 512))
            return Image.new("RGB", context.size, "blue")

        result = image.copy()
        for mask in masks:
            position, layer = offline_worker.repair_region(result, mask, reconstruct)
            self.assertEqual(layer.mode, "RGBA")
            result.paste(layer, position, layer.getchannel("A"))
        for point in ((0, 80), (375, 135)):
            self.assertEqual(result.getpixel(point), (0, 0, 255))
        for point in ((200, 80), (100, 160)):
            self.assertEqual(result.getpixel(point), (255, 0, 0))

    def test_model_install_reuses_runtime_and_keeps_downloads_independent(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            messages = []

            def download(url, destination, *args):
                destination.write_bytes(b"synthetic model")

            with patch.object(offline, "FROZEN", False), \
                    patch.object(offline, "run_command") as command, \
                    patch.object(offline, "download", side_effect=download) as transfer:
                offline.install(root, "remove", messages.append, Event())
                self.assertTrue(offline.ready(root, "remove"))
                self.assertFalse(offline.ready(root, "enhance"))
                offline.install(root, "remove", messages.append, Event())
                offline.install(root, "enhance", messages.append, Event())
                self.assertTrue(offline.ready(root, "enhance"))
                self.assertEqual(transfer.call_count,
                                 sum(len(model.files) for model in offline.MODELS.values()))
                self.assertEqual(command.call_count, 2)
                self.assertEqual(list(root.glob("setup-*")), [])
                offline.delete_model(root, "remove")
                self.assertFalse(offline.ready(root, "remove"))
                self.assertTrue(offline.ready(root, "enhance"))

    @patch("thumb_finder.offline.requests.get")
    def test_download_rejects_wrong_digest(self, get):
        response = Mock(headers={"Content-Length": "3"})
        response.iter_content.return_value = [b"abc"]
        get.return_value.__enter__.return_value = response
        with TemporaryDirectory() as directory:
            file = Path(directory) / "model"
            with self.assertRaisesRegex(ValueError, "integrity"):
                offline.download("https://example.org/model", file, "0" * 64, lambda _: None,
                                 Event(), "the model", 10)
            offline.download("https://example.org/model", file, sha256(b"abc").hexdigest(), lambda _: None,
                             Event(), "the model", 10)
            self.assertEqual(file.read_bytes(), b"abc")
