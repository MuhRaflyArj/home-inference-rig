import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/lib"))
import services


class ServiceCommandTest(unittest.TestCase):
    def test_systemd_command_quotes_paths_and_specifiers(self):
        command = [
            "/home/user/My Rig/uv",
            "run",
            "--script",
            '/home/o"brien/scripts/a%b.py',
        ]
        self.assertEqual(
            services.systemd_command(command),
            '"/home/user/My Rig/uv" run --script "/home/o\\"brien/scripts/a%%b.py"',
        )

    def test_gateway_command_uses_scheduler_when_enabled(self):
        uv = "/home/user/My Rig/uv"
        with (
            patch.object(services, "load_config", return_value={"scheduler": {"enabled": True}}),
            patch.object(services.shutil, "which", return_value=uv),
            patch.object(services.subprocess, "run") as run,
        ):
            command = services.gateway_command(Path("/bin"), "127.0.0.1:8080")
        script = str(services.REPO_ROOT / "scripts/lib/scheduled_gateway.py")
        self.assertEqual(command, [uv, "run", "--script", script])
        run.assert_called_once_with([uv, "sync", "--script", script], check=True)

    def test_gateway_command_uses_direct_mode_by_default(self):
        with (
            patch.object(services, "load_config", return_value={}),
            patch.object(services.subprocess, "run") as run,
        ):
            command = services.gateway_command(Path("/bin"), "127.0.0.1:8080")
        self.assertEqual(
            command,
            ["/bin/llama-swap", "-config", str(services.CONFIG_PATH), "-listen", "127.0.0.1:8080"],
        )
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
