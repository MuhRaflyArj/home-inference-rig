"""Single-event-loop admission for resolved GPU model names."""

import asyncio
import math
import time
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass


class QueueFull(Exception):
    """The target model has filled its pending queue."""


@dataclass
class _Slot:
    model: str
    queued_at: float
    ready: asyncio.Future
    clock: Callable[[], float]
    started: float = 0
    charged: float = 0
    load_seconds: float = 0

    def mark_loaded(self):
        """Exclude the initial load from this turn's service time."""
        now = self.clock()
        self.load_seconds = now - self.started
        self.charged = 0

    @contextmanager
    def loading(self):
        """Wrap initial loading, including a failed or cancelled load."""
        try:
            yield
        finally:
            self.mark_loaded()


class FairQueue:
    """Time-based deficit round robin with one non-preemptible active request.

    The caller resolves aliases and bypasses the queue for CPU requests.
    Slot transitions have no await points, so cancellation cannot split them.
    """

    def __init__(
        self,
        time_slice_seconds=30,
        max_wait_seconds=120,
        max_pending_per_model=32,
        max_deficit_seconds=120,
        *,
        clock=time.monotonic,
    ):
        if not all(
            math.isfinite(v) and v > 0 for v in (time_slice_seconds, max_wait_seconds)
        ):
            raise ValueError("time slice and maximum wait must be positive")
        if not math.isfinite(max_deficit_seconds) or max_deficit_seconds < 0:
            raise ValueError("maximum deficit must be nonnegative")
        if not isinstance(max_pending_per_model, int) or max_pending_per_model < 1:
            raise ValueError("pending limit must be a positive integer")
        self._slice = time_slice_seconds
        self._wait = max_wait_seconds
        self._limit = max_pending_per_model
        self._debt = max_deficit_seconds
        self._clock = clock
        self._queues: dict[str, deque[_Slot]] = {}
        self._credit: dict[str, float] = {}
        self._last_grant: dict[str, float] = {}
        self._active: _Slot | None = None
        self._last = clock()

    def _account(self, now):
        # Account before a competitor joins or leaves, never for time spent alone.
        slot = self._active
        if slot and len(self._queues) > 1:
            slot.charged += now - max(self._last, slot.started + slot.load_seconds)
        self._last = now

    def _choose(self, now):
        queues = self._queues
        if len(queues) == 1:
            model = next(iter(queues))
            self._credit[model] = self._slice
            return model

        # A backlog earns one overdue grant, not one per stale request.
        def waiting_since(model):
            return max(queues[model][0].queued_at, self._last_grant[model])

        oldest = min(queues, key=waiting_since)
        if now - waiting_since(oldest) >= self._wait:
            return oldest

        # A model with credit keeps its turn until it runs out or drains.
        # When all owe time, skip whole empty rounds without sleeping.
        best = max(self._credit.values())
        if best <= 0:
            rounds = math.floor(-best / self._slice) + 1
            for model in queues:
                self._credit[model] += rounds * self._slice
        return next(m for m in queues if self._credit[m] > 0)

    def _dispatch(self, now):
        if self._active or not self._queues:
            return
        model = self._choose(now)
        self._active = self._queues[model].popleft()
        self._last_grant[model] = now
        self._active.started = now
        self._active.ready.set_result(None)

    @asynccontextmanager
    async def slot(self, model: str, *, timeout=None):
        """Wait up to timeout seconds for admission. Never time out active work."""
        if len(self._queues.get(model, ())) >= self._limit:
            raise QueueFull(model)
        now = self._clock()
        self._account(now)
        slot = _Slot(
            model, now, asyncio.get_running_loop().create_future(), self._clock
        )
        self._queues.setdefault(model, deque()).append(slot)
        self._credit.setdefault(model, self._slice)
        self._last_grant.setdefault(model, now)
        self._dispatch(now)
        try:
            if not slot.ready.done():
                await asyncio.wait_for(asyncio.shield(slot.ready), timeout)
            yield slot
        finally:
            now = self._clock()
            self._account(now)
            pending = self._queues[model]
            if self._active is slot:
                self._active = None
                self._credit[model] = max(
                    -self._debt, self._credit[model] - slot.charged
                )
                if self._credit[model] <= 0:
                    self._queues[model] = self._queues.pop(model)
            else:
                pending.remove(slot)
            if not pending and (not self._active or self._active.model != model):
                del self._queues[model]
                del self._credit[model]
                del self._last_grant[model]
            self._dispatch(now)
