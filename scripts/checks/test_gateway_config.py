import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import gateway


class GatewayConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "configs" / "config.generated.yaml"
        self.output.parent.mkdir()
        self.output.write_text("known-good\n")
        self.validator = self.root / "llama-swap"
        self.cfg = {
            "server": {"bin_dir": str(self.root), "models_dir": "models"},
            "groups": {"heavy": {}},
            "models": {
                "chat": {
                    "enabled": True, "group": "heavy", "engine": "basalt",
                    "params": {"model_file": "chat.basalt"},
                },
            },
        }

    def generate(self):
        with (
            patch.multiple(gateway, REPO_ROOT=self.root, OUTPUT_PATH=self.output),
            patch.object(gateway, "load_config", return_value=self.cfg),
            patch.object(gateway, "ensure_env", return_value="test-key"),
            patch.dict(os.environ, PATH=str(self.root)),
        ):
            gateway.main()

    def test_missing_validator_preserves_config(self):
        with self.assertRaisesRegex(SystemExit, "llama-swap not found"):
            self.generate()
        self.assertEqual(self.output.read_text(), "known-good\n")

    def test_rejection_preserves_config_and_cleans_up(self):
        self.validator.write_text("#!/bin/sh\nexit 1\n")
        self.validator.chmod(0o700)
        with self.assertRaisesRegex(SystemExit, "validation failed"):
            self.generate()
        self.assertEqual(self.output.read_text(), "known-good\n")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_success_validates_candidate_before_replacing(self):
        self.validator.write_text(
            '#!/bin/sh\n'
            'test "$1" = -config && test -s "$2" && test "$3" = -validate && '
            'test "$SERVER_API_KEY" = test-key && '
            f'test "$2" != "{self.output}" && read -r active < "{self.output}" && test "$active" = known-good\n'
        )
        self.validator.chmod(0o700)
        self.generate()
        self.assertIn("chat", yaml.safe_load(self.output.read_text())["models"])
