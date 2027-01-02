import base64
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import check_multimodal
import gateway
from check_common import SkipCheck


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def png_bytes(size=(512, 512), color=(0, 0, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class ImageEditTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.artifacts = Path(self.temp.name)

    def test_fixture_is_deterministic_circle_on_white(self):
        data = check_multimodal.make_edit_fixture()
        self.assertEqual(data, check_multimodal.make_edit_fixture())
        image = Image.open(io.BytesIO(data)).convert("RGB")
        self.assertEqual(image.size, check_multimodal.EXPECTED_IMAGE_SIZE)
        self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(image.getpixel((256, 256)), (220, 30, 30))

    def test_skips_without_edit_capable_model(self):
        with self.assertRaises(SkipCheck):
            check_multimodal.check_image_edit("http://127.0.0.1:8080", "key", 5, None, self.artifacts)
        with self.assertRaises(SkipCheck):
            check_multimodal.check_image_edit(
                "http://127.0.0.1:8080",
                "key",
                5,
                "flux",
                self.artifacts,
                {"params": {}},
            )

    def test_uploads_deterministic_multipart_and_saves_edited_png(self):
        edited = png_bytes()
        payload = json.dumps({"data": [{"b64_json": base64.b64encode(edited).decode()}]}).encode()
        requests = []

        def fake_urlopen(request, timeout):
            requests.append((request, timeout))
            return FakeResponse(payload)

        with patch.object(check_multimodal.urllib.request, "urlopen", side_effect=fake_urlopen):
            message = check_multimodal.check_image_edit(
                "http://127.0.0.1:8080",
                "test-key",
                30,
                "editor",
                self.artifacts,
                {"params": {"llm_vision": "projector.gguf"}},
            )

        self.assertIn("editor", message)
        request, timeout = requests[0]
        self.assertEqual(timeout, 30)
        self.assertEqual(request.full_url, "http://127.0.0.1:8080/v1/images/edits")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        content_type = request.get_header("Content-type")
        boundary = content_type.split("boundary=", 1)[1]
        body = request.data
        self.assertIn(b'name="model"\r\n\r\neditor', body)
        self.assertIn(b'name="prompt"\r\n\r\nchange the red circle to a blue square', body)
        self.assertIn(b'name="image[]"; filename="input.png"', body)
        marker = b'name="image[]"; filename="input.png"\r\nContent-Type: image/png\r\n\r\n'
        start = body.index(marker) + len(marker)
        end = body.index(f"\r\n--{boundary}--".encode())
        self.assertEqual(body[start:end], check_multimodal.make_edit_fixture())
        self.assertEqual((self.artifacts / "image-edit-check.png").read_bytes(), edited)

    def test_reports_http_error(self):
        def fake_urlopen(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 500, "error", {}, io.BytesIO(b"failed"))

        with patch.object(check_multimodal.urllib.request, "urlopen", side_effect=fake_urlopen):
            with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
                check_multimodal.check_image_edit(
                    "http://127.0.0.1:8080",
                    "test-key",
                    30,
                    "editor",
                    self.artifacts,
                    {"params": {"llm_vision": "projector.gguf"}},
                )

    def test_rejects_missing_image_payload(self):
        with patch.object(
            check_multimodal.urllib.request,
            "urlopen",
            return_value=FakeResponse(b'{"data": [{}]}'),
        ):
            with self.assertRaisesRegex(RuntimeError, "missing data\\[0\\]\\.b64_json"):
                check_multimodal.check_image_edit(
                    "http://127.0.0.1:8080",
                    "test-key",
                    30,
                    "editor",
                    self.artifacts,
                    {"params": {"llm_vision": "projector.gguf"}},
                )


class GatewayVisionParamTest(unittest.TestCase):
    def test_sd_server_llm_vision_flag(self):
        cfg = {"server": {"bin_dir": "~/.local/bin", "models_dir": "~/models"}}
        model = {
            "params": {
                "diffusion_model": "image/demo/model.gguf",
                "llm": "image/demo/llm.gguf",
                "llm_vision": "image/demo/mmproj.gguf",
                "vae": "image/demo/vae.safetensors",
            }
        }
        cmd = gateway.build_sd_cmd(cfg, model, False, "${env.HOME}/models")
        self.assertIn("--llm_vision '${env.HOME}/models/image/demo/mmproj.gguf'", cmd)

        del model["params"]["llm_vision"]
        cmd = gateway.build_sd_cmd(cfg, model, False, "${env.HOME}/models")
        self.assertNotIn("--llm_vision", cmd)


if __name__ == "__main__":
    unittest.main()
