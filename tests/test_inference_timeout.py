import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/lib"))
from check_common import inference_timeout


class InferenceTimeoutTest(unittest.TestCase):
    def test_defaults_without_scheduler(self):
        self.assertEqual(inference_timeout({}), 600)
        self.assertEqual(
            inference_timeout({"scheduler": {"enabled": False, "queue_timeout_seconds": 10}}),
            600,
        )

    def test_enabled_scheduler_adds_full_budget(self):
        cfg = {
            "gateway": {"health_check_timeout": 600},
            "scheduler": {"enabled": True, "queue_timeout_seconds": 900},
        }
        self.assertEqual(inference_timeout(cfg), 5200)
        cfg["gateway"]["health_check_timeout"] = 60
        cfg["scheduler"]["queue_timeout_seconds"] = 30
        self.assertEqual(inference_timeout(cfg), 3790)

    def test_numeric_strings_are_accepted(self):
        cfg = {
            "gateway": {"health_check_timeout": "60"},
            "scheduler": {"enabled": True, "queue_timeout_seconds": "30"},
        }
        self.assertEqual(inference_timeout(cfg), 3790)

    def test_invalid_values_fall_back_to_defaults(self):
        invalid = (0, -1, None, "bad", True, math.nan, math.inf)
        for value in invalid:
            with self.subTest(value=value):
                self.assertEqual(
                    inference_timeout({"gateway": {"health_check_timeout": value}}),
                    600,
                )
                self.assertEqual(
                    inference_timeout(
                        {
                            "gateway": {"health_check_timeout": 100},
                            "scheduler": {
                                "enabled": True,
                                "queue_timeout_seconds": value,
                            },
                        }
                    ),
                    100 + 900 + 3600 + 100,
                )

    def test_malformed_sections_are_ignored(self):
        self.assertEqual(inference_timeout(None), 600)
        self.assertEqual(
            inference_timeout({"gateway": None, "scheduler": {"enabled": True}}),
            5200,
        )
        self.assertEqual(inference_timeout({"scheduler": "enabled"}), 600)


if __name__ == "__main__":
    unittest.main()
