# /// script
# requires-python = ">=3.11"
# dependencies = ["aiohttp>=3.12,<4", "pyyaml>=6", "python-dotenv>=1"]
# ///
"""One loopback admission point for HIR. llama-swap owns the model processes."""

import asyncio
import hmac
import json
import logging
import os
import secrets
import socket
import time
from email.parser import BytesParser
from pathlib import Path

import aiohttp
import yaml
from aiohttp import web

from fair_queue import FairQueue, QueueFull

ROOT = Path(__file__).resolve().parents[2]
LOG = logging.getLogger("hir")
STATUS_PATHS = {"/health", "/v1/models", "/models", "/running", "/metrics"}
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
       "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length"}


def headers_for_proxy(headers):
    excluded = HOP.union(v.strip().lower() for v in headers.get("Connection", "").split(","))
    return {k: v for k, v in headers.items() if k.lower() not in excluded}


def requested_model(request, body, aliases):
    path = request.path
    if path.startswith("/upstream/"):
        suffix = path.removeprefix("/upstream/") + "/"
        return next((aliases[k] for k in sorted(aliases, key=len, reverse=True)
                     if suffix.startswith(k + "/")), None)
    if path.startswith("/comfyui/"):
        return aliases.get("comfyui")
    model = request.query.get("model")
    try:
        if request.content_type == "multipart/form-data":
            prefix = f"Content-Type: {request.headers['Content-Type']}\r\n\r\n".encode()
            parts = BytesParser().parsebytes(prefix + body).get_payload()
            fields = [p.get_payload(decode=True).decode() for p in parts
                      if p.get_param("name", header="content-disposition") == "model"]
            if len(fields) != 1:
                raise ValueError
            model = fields[0]
        elif body:
            model = json.loads(body).get("model", model)
        return aliases.get(model)
    except (ValueError, TypeError, AttributeError) as exc:
        raise web.HTTPBadRequest(text="Expected a model in JSON or multipart form") from exc


class Gateway:
    def __init__(self, config, options, public_key, backend, session):
        self.key = public_key
        self.backend = backend
        self.session = session
        self.models = config["models"]
        self.aliases = {alias: name for name, m in self.models.items()
                        for alias in [name, *m.get("aliases", [])]}
        self.heavy = set(config["groups"].get("heavy", {}).get("members", []))
        self.queue_timeout = options.pop("queue_timeout_seconds", 900)
        self.queue = FairQueue(**options)
        self.workflow = None
        self.workflow_model = None
        self.load_timeout = config["healthCheckTimeout"] + 10

    async def handle(self, request):
        token = request.headers.get("Authorization", "")
        scheme, _, key = token.partition(" ")
        if scheme.lower() != "bearer":
            key = request.headers.get("X-API-Key", "")
        if not key or not hmac.compare_digest(key.encode(), self.key.encode()):
            raise web.HTTPUnauthorized()
        if request.headers.get("Upgrade"):
            raise web.HTTPNotImplemented(text="Use direct mode for WebSockets")
        if request.path.startswith("/api/") or request.path.startswith("/unload"):
            raise web.HTTPForbidden(text="Gateway administration requires direct mode")
        body = await request.read()
        try:
            if request.method == "GET" and request.path in STATUS_PATHS:
                return await self.forward(request, body)
            model = requested_model(request, body, self.aliases)
            if not model:
                raise web.HTTPBadRequest(text="Missing or unknown model")
            if model not in self.heavy:
                return await self.forward(request, body)
            path = request.path
            if model == self.workflow_model and (
                request.method == "GET" or path.endswith(("/interrupt", "/queue"))
            ):
                return await self.forward(request, body)
            return await self.run_heavy(request, body, model)
        except QueueFull as exc:
            raise web.HTTPTooManyRequests(headers={"Retry-After": "5"}) from exc
        except TimeoutError as exc:
            raise web.HTTPGatewayTimeout(text="Queue or backend timeout") from exc
        except aiohttp.ClientError as exc:
            raise web.HTTPBadGateway(text="Gateway backend unavailable") from exc

    async def run_heavy(self, request, body, model):
        start = time.monotonic()
        async with self.queue.slot(model, timeout=self.queue_timeout) as slot:
            admitted = time.monotonic()
            with slot.loading():
                await self.ensure_ready(model)
            ready = time.monotonic()
            try:
                if (request.method == "POST" and model == self.aliases.get("comfyui")
                    and request.path.rstrip("/").endswith("/prompt")):
                    # The submission returns before inference finishes. Keep this
                    # handler's GPU slot while allowing the client to poll progress.
                    self.workflow_model = model
                    self.workflow = asyncio.create_task(self.run_prompt(request, body, model))
                    try:
                        return await asyncio.shield(self.workflow)
                    except asyncio.CancelledError:
                        # A lost client does not cancel an accepted ComfyUI job.
                        await self.workflow
                        raise
                    finally:
                        self.workflow_model = self.workflow = None
                return await self.forward(request, body)
            finally:
                LOG.info("model=%s wait=%.3f load=%.3f service=%.3f", model,
                         admitted-start, ready-admitted, time.monotonic()-ready)

    async def run_prompt(self, request, body, model):
        try:
            return await self.forward(request, body)
        finally:
            # ComfyUI moves a prompt atomically from pending to running. Both
            # lists empty also covers errors and prompts cancelled before start.
            url = f"{self.backend}/upstream/{model}/queue"
            while True:
                await asyncio.sleep(0.5)
                try:
                    async with self.session.get(url, timeout=10) as resp:
                        resp.raise_for_status()
                        state = await resp.json()
                        if not state["queue_running"] and not state["queue_pending"]:
                            break
                except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
                    LOG.warning("Cannot confirm %s is idle. Holding GPU and retrying.", model)
                    await asyncio.sleep(4.5)

    async def close(self, app):
        if self.workflow:
            self.workflow.cancel()

    async def ensure_ready(self, model):
        # Check readiness on each turn because the backend can expire while idle.
        async with asyncio.timeout(self.load_timeout):
            async with self.session.get(self.backend + "/running") as resp:
                resp.raise_for_status()
                running = (await resp.json())["running"]
            if any(m["model"] == model and m["state"] == "ready" for m in running):
                return
            path = self.models[model].get("checkEndpoint", "/health")
            async with self.session.get(f"{self.backend}/upstream/{model}{path}") as resp:
                resp.raise_for_status()

    async def forward(self, request, body):
        headers = headers_for_proxy(request.headers)
        headers = {k: v for k, v in headers.items()
                   if k.lower() not in {"authorization", "x-api-key", "accept-encoding", "expect", "content-encoding"}}
        url = self.backend + request.raw_path
        async with self.session.request(request.method, url, data=body or None, headers=headers,
                                        allow_redirects=False) as upstream:
            response = web.StreamResponse(status=upstream.status, headers=headers_for_proxy(upstream.headers))
            if asyncio.current_task() is self.workflow:
                response.force_close()
            await response.prepare(request)
            try:
                async for chunk in upstream.content.iter_any():
                    await response.write(chunk)
                await response.write_eof()
            except (TimeoutError, aiohttp.ClientError, ConnectionError):
                # After headers, a second HTTP status would corrupt a stream.
                if request.transport:
                    request.transport.close()
            return response


async def serve():
    from services import parse_listen

    settings = yaml.safe_load((ROOT / "settings.yaml").read_text())
    server = settings["server"]
    host, port = parse_listen(server["gateway_listen"])
    binary = Path(server["bin_dir"]).expanduser() / "llama-swap"
    path = ROOT / "configs/llama-swap/config.generated.yaml"
    config = yaml.safe_load(path.read_text())
    options = dict(settings.get("scheduler", {}))
    options.pop("enabled", None)
    public_key = os.environ["SERVER_API_KEY"]
    private_key = secrets.token_hex(32)
    with socket.socket() as sock:
        sock.bind((host, 0))
        inner = sock.getsockname()[1]
    backend = f"http://{host}:{inner}"
    child = await asyncio.create_subprocess_exec(
        binary, "-config", path, "-listen", f"{host}:{inner}",
        env={**os.environ, "SERVER_API_KEY": private_key},
    )
    try:
        async with aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {private_key}", "Accept-Encoding": "identity"},
            cookie_jar=aiohttp.DummyCookieJar(), auto_decompress=False,
            timeout=aiohttp.ClientTimeout(total=3600, sock_connect=5),
        ) as session:
            async with asyncio.timeout(10):
                while child.returncode is None:
                    try:
                        async with session.get(backend + "/v1/models") as resp:
                            resp.raise_for_status()
                            break
                    except aiohttp.ClientConnectorError:
                        await asyncio.sleep(0.1)
                else:
                    raise RuntimeError("llama-swap exited during startup")
            gateway = Gateway(config, options, public_key, backend, session)
            app = web.Application(client_max_size=64 * 1024**2)
            app.router.add_route("*", "/{tail:.*}", gateway.handle)
            app.on_shutdown.append(gateway.close)
            runner = web.AppRunner(app, handler_cancellation=True, access_log=None)
            await runner.setup()
            try:
                await web.TCPSite(runner, host, port).start()
                await child.wait()
                raise RuntimeError(f"llama-swap exited ({child.returncode})")
            finally:
                await runner.cleanup()
    finally:
        if child.returncode is None:
            child.terminate()
            await child.wait()


if __name__ == "__main__":
    import signal

    logging.basicConfig(level=logging.INFO)
    async def main():
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        try:
            await serve()
        except asyncio.CancelledError:
            pass

    asyncio.run(main())
