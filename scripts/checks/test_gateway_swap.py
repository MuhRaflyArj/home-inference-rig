"""Test a candidate llama-swap on PATH without a GPU, model files or user settings.

uv run --with pyyaml --with python-dotenv --with pillow python scripts/checks/test_gateway_swap.py
"""
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import gateway
from check_common import check_group_swap, fetch_running


class Backend(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            Path("active").touch()
            time.sleep(0.5)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(str(os.getpid()).encode())


def test_swap():
    llama_swap = shutil.which("llama-swap")
    assert llama_swap, "llama-swap not found on PATH; run scripts/install/core.sh first"
    cfg = yaml.safe_load((gateway.REPO_ROOT / "settings.example.yaml").read_text())
    chat = cfg["defaults"]["chat_model"]
    decision = cfg["defaults"]["decision_model"]
    cpu = cfg["defaults"]["reranker_model"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg["server"]["bin_dir"] = tmp
        (root / "qev").symlink_to(sys.executable)
        (root / "llama-swap").symlink_to(llama_swap)
        config = root / "generated.yaml"
        with patch.multiple(gateway, REPO_ROOT=root, ENV_PATH=root / ".env", OUTPUT_PATH=config), \
                patch.object(gateway, "load_config", return_value=cfg):
            gateway.main()
        data = yaml.safe_load(config.read_text())
        for model in data["models"].values():
            model["cmd"] = shlex.join([sys.executable, str(Path(__file__).resolve())]) + " ${PORT}"
            model["checkEndpoint"] = "/health"
        data["apiKeys"] = ["test-key"]
        config.write_text(yaml.safe_dump(data))

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            address = f"127.0.0.1:{sock.getsockname()[1]}"
        url = f"http://{address}"

        def send(model, path="ready"):
            req = urllib.request.Request(f"{url}/upstream/{model}/{path}",
                                         headers={"Authorization": "Bearer test-key"})
            with urllib.request.urlopen(req, timeout=15) as response:
                return int(response.read())

        proc = subprocess.Popen(
            [llama_swap, "-config", str(config), "-listen", address],
            cwd=root,
            start_new_session=True,
        )
        try:
            for _ in range(100):
                try:
                    fetch_running(url, "test-key", 2)
                    break
                except OSError:
                    time.sleep(0.05)
            pid = send(cpu)
            send(decision)
            assert {cpu, decision} <= set(fetch_running(url, "test-key", 2))
            with ThreadPoolExecutor(6) as pool:
                active = pool.submit(send, decision, "slow")
                for _ in range(100):
                    if (root / "active").exists():
                        break
                    time.sleep(0.01)
                assert (root / "active").exists()
                waiting = pool.submit(send, chat)
                burst = [pool.submit(send, decision, "slow") for _ in range(4)]
                active.result()
                waiting.result()
                for future in burst:
                    future.result()
            send(decision)
            assert decision in fetch_running(url, "test-key", 2)
            send(chat)
            print(check_group_swap(url, "test-key", 2, chat, [decision, cpu], cfg["models"], cfg["groups"]))
            assert send(cpu) == pid
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Backend).serve_forever()
    else:
        test_swap()
