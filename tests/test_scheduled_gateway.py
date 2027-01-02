import asyncio
import sys
import unittest
from pathlib import Path

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/lib"))
from scheduled_gateway import Gateway


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.fail_queue = False
        self.queue_calls = 0
        inner = web.Application()
        inner.router.add_route("*", "/{tail:.*}", self.backend)
        self.server = TestServer(inner)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        from aiohttp import ClientSession
        session = ClientSession(headers={"Authorization": "Bearer private"})
        self.addAsyncCleanup(session.close)
        config = {"groups": {"heavy": {"members": ["a", "b", "bad", "comfyui"]}},
                  "models": {"a": {"aliases": ["alias"]}, "b": {}, "bad": {"checkEndpoint": "/fail"},
                             "cpu": {}, "comfyui": {}},
                  "healthCheckTimeout": 5}
        self.gateway = Gateway(config, {"max_pending_per_model": 1}, "test",
                               str(self.server.make_url("/")).rstrip("/"), session)
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.gateway.handle)
        self.client = TestClient(TestServer(app, handler_cancellation=True),
                                 headers={"Authorization": "Bearer test"})
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.addCleanup(self.release.set)

    async def backend(self, req):
        self.assertEqual(req.headers["Authorization"], "Bearer private")
        self.calls.append(req.path)
        if req.path == "/upstream/comfyui/prompt":
            return web.json_response({"prompt_id": "render"})
        if req.path == "/upstream/comfyui/queue":
            self.queue_calls += 1
            self.started.set()
            if self.fail_queue:
                return web.Response(status=500, text="queue unavailable")
            return web.json_response({"queue_running": [] if self.release.is_set() else [1], "queue_pending": []})
        if req.path == "/running":
            return web.json_response({"running": []})
        if req.path == "/upstream/bad/fail":
            return web.Response(status=500, text="load failed")
        if req.path == "/upstream/a/stream":
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(req)
            await response.write(b"first")
            self.started.set()
            await self.release.wait()
            await response.write(b"last")
            return response
        if req.path == "/v1/audio/transcriptions":
            data = await req.post()
            return web.Response(body=data["file"].file.read())
        return web.Response(body=await req.read())

    async def test_stream_holds_gpu_but_cpu_and_status_bypass_it(self):
        stream = await self.client.get("/upstream/a/stream")
        self.assertEqual(await stream.content.readexactly(5), b"first")
        waiting = asyncio.create_task(self.client.post("/v1/chat/completions", json={"model": "b"}))
        async with asyncio.timeout(2):
            while "b" not in self.gateway.queue._queues:
                await asyncio.sleep(0.001)
        overflow = await self.client.get("/upstream/b/more")
        self.assertEqual(overflow.status, 429)
        self.assertTrue(overflow.headers["Retry-After"])
        form = FormData()
        form.add_field("model", "cpu")
        form.add_field("file", b"audio", filename="test.wav")
        response = await self.client.post("/v1/audio/transcriptions", data=form)
        self.assertEqual(await response.read(), b"audio")
        self.assertEqual((await self.client.get("/v1/models")).status, 200)
        self.assertNotIn("/upstream/b/health", self.calls)
        self.release.set()
        self.assertEqual(await stream.read(), b"last")
        self.assertEqual(await (await waiting).json(content_type=None), {"model": "b"})

    async def test_auth_aliases_and_invalid_inputs(self):
        r = await self.client.get("/v1/models", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(r.status, 401)
        self.assertEqual((await self.client.get("/upstream/missing/")).status, 400)
        self.assertEqual(self.calls, [])
        self.assertEqual((await self.client.post("/v1/chat/completions", json={"model": "alias"})).status, 200)
        self.assertIn("/upstream/a/health", self.calls)

    async def test_disconnected_waiter_is_dropped_without_loading(self):
        stream = await self.client.get("/upstream/a/stream")
        self.assertEqual(await stream.content.readexactly(5), b"first")
        waiting = asyncio.create_task(self.client.get("/upstream/b/chat"))
        async with asyncio.timeout(2):
            while "b" not in self.gateway.queue._queues:
                await asyncio.sleep(0.001)
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        async with asyncio.timeout(2):
            while "b" in self.gateway.queue._queues:
                await asyncio.sleep(0.001)
        self.release.set()
        await stream.read()
        self.assertNotIn("/upstream/b/health", self.calls)

    async def test_failed_load_releases_the_gpu_slot(self):
        failed = await self.client.get("/upstream/bad/chat")
        self.assertEqual(failed.status, 502)
        self.assertEqual((await self.client.get("/upstream/b/chat")).status, 200)
        self.assertIn("/upstream/b/health", self.calls)

    async def test_multipart_model_is_routed_through_the_heavy_queue(self):
        form = FormData()
        form.add_field("model", "b")
        form.add_field("image", b"png-bytes", filename="input.png", content_type="image/png")
        response = await self.client.post("/v1/images/edits", data=form)
        self.assertEqual(response.status, 200)
        self.assertIn("/upstream/b/health", self.calls)
        self.assertIn(b'name="model"', await response.read())

    async def test_async_workflow_holds_gpu_through_polling(self):
        async with asyncio.timeout(5):
            resp = await self.client.post("/upstream/comfyui/prompt", json={})
            self.assertEqual((await resp.json())["prompt_id"], "render")
            waiting = asyncio.create_task(self.client.get("/upstream/b/chat"))
            await self.started.wait()
            history = await self.client.get("/upstream/comfyui/history/render")
            self.assertEqual(history.status, 200)
            self.assertNotIn("/upstream/b/health", self.calls)
            self.release.set()
            self.assertEqual((await waiting).status, 200)
            self.assertIn("/upstream/b/health", self.calls)

    async def test_failed_queue_checks_release_slot_after_limit(self):
        self.fail_queue = True
        self.gateway.workflow_poll_interval = 0.01
        self.gateway.workflow_retry_interval = 0.01
        self.gateway.workflow_max_failures = 2
        async with asyncio.timeout(2):
            resp = await self.client.post("/upstream/comfyui/prompt", json={})
            self.assertEqual((await resp.json())["prompt_id"], "render")
            waiting = await self.client.get("/upstream/b/chat")
        self.assertEqual(waiting.status, 200)
        self.assertGreaterEqual(self.queue_calls, 2)

    async def test_workflow_tracking_timeout_releases_slot(self):
        self.gateway.workflow_poll_interval = 0.01
        self.gateway.workflow_timeout = 0.03
        async with asyncio.timeout(2):
            resp = await self.client.post("/upstream/comfyui/prompt", json={})
            self.assertEqual((await resp.json())["prompt_id"], "render")
            waiting = await self.client.get("/upstream/b/chat")
        self.assertEqual(waiting.status, 200)

    async def test_only_known_comfyui_read_and_cancel_routes_bypass_queue(self):
        self.gateway.workflow_poll_interval = 0.01
        async with asyncio.timeout(5):
            resp = await self.client.post("/upstream/comfyui/prompt", json={})
            self.assertEqual((await resp.json())["prompt_id"], "render")
            await self.started.wait()
            history = await self.client.get("/comfyui/history/render")
            self.assertEqual(history.status, 200)
            blocked = asyncio.create_task(self.client.get("/upstream/comfyui/prompt"))
            await asyncio.sleep(0.05)
            self.assertFalse(blocked.done())
            self.release.set()
            self.assertEqual((await blocked).status, 200)

    async def test_shutdown_cancels_active_workflow_tracking(self):
        self.gateway.workflow_poll_interval = 0.01
        async with asyncio.timeout(2):
            resp = await self.client.post("/upstream/comfyui/prompt", json={})
            self.assertEqual((await resp.json())["prompt_id"], "render")
            await self.started.wait()
            workflow = self.gateway.workflow
            self.assertIsNotNone(workflow)
            await self.gateway.close(None)
            with self.assertRaises(asyncio.CancelledError):
                await workflow
            self.release.set()

    async def test_expired_waiter_does_not_trigger_a_load(self):
        self.gateway.queue_timeout = 0.02
        stream = await self.client.get("/upstream/a/stream")
        self.assertEqual(await stream.content.readexactly(5), b"first")
        self.assertEqual((await self.client.get("/upstream/b/chat")).status, 504)
        self.release.set()
        await stream.read()
        self.assertNotIn("/upstream/b/health", self.calls)
        self.assertEqual((await self.client.get("/upstream/b/chat")).status, 200)


class GatewayConfigTest(unittest.TestCase):
    def make_gateway(self, options):
        config = {
            "groups": {"heavy": {"members": ["a"]}},
            "models": {"a": {}},
            "healthCheckTimeout": 5,
        }
        return Gateway(config, dict(options), "key", "http://127.0.0.1", None)

    def test_rejects_invalid_timeouts(self):
        for name in ("queue_timeout_seconds", "workflow_timeout_seconds"):
            for value in (0, -1, None, "bad", True, float("nan"), float("inf")):
                with self.subTest(name=name, value=value):
                    with self.assertRaisesRegex(ValueError, name):
                        self.make_gateway({name: value})

    def test_rejects_invalid_workflow_failure_limit(self):
        for value in (0, -1, 1.5, None, "bad", True):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "workflow_max_failures"):
                    self.make_gateway({"workflow_max_failures": value})

    def test_accepts_numeric_strings(self):
        gateway = self.make_gateway(
            {
                "queue_timeout_seconds": "30",
                "workflow_timeout_seconds": "60",
                "workflow_max_failures": "2",
            }
        )
        self.assertEqual(gateway.queue_timeout, 30)
        self.assertEqual(gateway.workflow_timeout, 60)
        self.assertEqual(gateway.workflow_max_failures, 2)

