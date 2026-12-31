"""Run with python -m unittest discover -s tests."""

import asyncio
import unittest

from scripts.lib.fair_queue import FairQueue, QueueFull


class FairQueueTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0
        self.queue = FairQueue(clock=lambda: self.now)
        self.order = []

    async def work(self, model, seconds=1, label=None):
        async with self.queue.slot(model):
            self.order.append(model if label is None else label)
            self.now += seconds

    async def submit(self, *jobs):
        tasks = [asyncio.create_task(job) for job in jobs]
        await asyncio.sleep(0)  # Let every arrival register before advancing time.
        return tasks

    async def test_burst_fifo_capacity_and_rotation(self):
        async with self.queue.slot("Muse"):
            jobs = await self.submit(
                *(self.work("Muse", 2, i) for i in range(32)),
                self.work("Qwen"),
                self.work("Flux"),
            )
            with self.assertRaises(QueueFull):
                await self.work("Muse")
        await asyncio.gather(*jobs)
        self.assertEqual(self.order, [*range(15), "Qwen", "Flux", *range(15, 32)])

    async def test_debt_and_rounds(self):
        async with self.queue.slot("Qwen"):
            jobs = await self.submit(
                *(self.work("Qwen", 15) for _ in range(2)),
                *(self.work("OneJev", 10) for _ in range(7)),
            )
            self.now += 45  # Next round Qwen has 15 seconds left.
            self.assertFalse(self.order)
        await asyncio.gather(*jobs)
        self.assertEqual(
            self.order, ["OneJev"] * 3 + ["Qwen"] + ["OneJev"] * 3 + ["Qwen", "OneJev"]
        )

    async def test_long_render_and_oldest_overdue(self):
        async with self.queue.slot("Flux"):
            jobs = await self.submit(self.work("Muse"), self.work("Muse"))
            self.now += 1
            jobs += await self.submit(self.work("Flux"))
            self.now += 1
            jobs += await self.submit(self.work("Qwen"))
            self.now += 300
            self.assertFalse(self.order)
        self.assertEqual(self.queue._credit["Flux"], -120)
        await asyncio.gather(*jobs)
        self.assertEqual(self.order, ["Muse", "Flux", "Qwen", "Muse"])

    async def test_load_and_uncontested_time_are_free(self):
        async with self.queue.slot("A") as slot:
            self.now += 60
            jobs = await self.submit(self.work("A"), self.work("B"))
            self.now += 40
            slot.mark_loaded()
            self.now += 29
        await asyncio.gather(*jobs)
        self.assertEqual(self.order, ["A", "B"])
        async with self.queue.slot("A"):
            self.now += 300
            jobs = await self.submit(self.work("A"), self.work("B"))
        await asyncio.gather(*jobs)
        self.assertEqual(self.order, ["A", "B", "A", "B"])

    async def test_cancel_timeout_and_failed_load(self):
        self.queue = FairQueue(max_pending_per_model=1, clock=lambda: self.now)
        with self.assertRaises(RuntimeError):
            async with self.queue.slot("A") as slot:
                with slot.loading():
                    (cancelled,) = await self.submit(self.work("B"))
                    cancelled.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await cancelled
                    with self.assertRaises(asyncio.TimeoutError):
                        async with self.queue.slot("B", timeout=0):
                            self.fail("admitted while busy")
                    jobs = await self.submit(self.work("A"), self.work("B"))
                    self.now += 45
                    raise RuntimeError("load failed")
        await asyncio.gather(*jobs)
        self.assertEqual(self.order, ["A", "B"])

    async def test_cancel_on_handoff(self):
        async with self.queue.slot("A"):
            b, c = await self.submit(self.work("B"), self.work("C"))
        b.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await b
        await asyncio.wait_for(c, 1)
        self.assertEqual(self.order, ["C"])
