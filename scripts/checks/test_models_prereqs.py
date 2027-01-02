import sys
import tempfile
import types
import unittest
from pathlib import Path

try:
    import huggingface_hub  # noqa: F401
except ImportError:
    fake = types.ModuleType("huggingface_hub")
    fake.hf_hub_download = lambda **kwargs: None
    errors = types.ModuleType("huggingface_hub.errors")
    errors.HfHubHTTPError = type("HfHubHTTPError", (Exception,), {})
    sys.modules["huggingface_hub"] = fake
    sys.modules["huggingface_hub.errors"] = errors

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import models


class PrerequisiteTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin_dir = self.root / "bin"
        self.models_dir = self.root / "models"
        self.bin_dir.mkdir()
        self.env_path = self.root / ".env"
        self.cfg = {
            "server": {"bin_dir": str(self.bin_dir), "models_dir": str(self.models_dir)},
        }

    def add_binary(self, name: str):
        path = self.bin_dir / name
        path.write_text("#!/bin/sh\n")
        path.chmod(path.stat().st_mode | 0o111)

    def test_rejects_placeholder_server_key(self):
        self.env_path.write_text("SERVER_API_KEY=<token_here>\n")
        with self.assertRaisesRegex(SystemExit, "SERVER_API_KEY"):
            models.check_prerequisites(self.cfg, [], self.env_path)

    def test_requires_executable_for_selected_engine(self):
        model = {"engine": "llama-server", "source": {"repo": "x", "files": []}}
        with self.assertRaisesRegex(SystemExit, "Missing executable"):
            models.check_prerequisites(self.cfg, [model], self.env_path)
        self.add_binary("llama-server")
        models.check_prerequisites(self.cfg, [model], self.env_path)

    def test_requires_nonempty_local_basalt_weights(self):
        self.add_binary("basalt")
        weight = self.models_dir / "local.basalt"
        model = {
            "engine": "basalt",
            "source_type": "local",
            "params": {"model_file": "local.basalt"},
        }
        with self.assertRaisesRegex(SystemExit, "Missing local Basalt weights"):
            models.check_prerequisites(self.cfg, [model], self.env_path)
        weight.parent.mkdir(parents=True)
        weight.write_bytes(b"")
        with self.assertRaisesRegex(SystemExit, "Missing local Basalt weights"):
            models.check_prerequisites(self.cfg, [model], self.env_path)
        weight.write_bytes(b"weights")
        models.check_prerequisites(self.cfg, [model], self.env_path)

    def test_skips_unrelated_engines(self):
        model = {"engine": "faster-whisper", "source": {"repo": "x", "files": []}}
        models.check_prerequisites(self.cfg, [model], self.env_path)


if __name__ == "__main__":
    unittest.main()
