"""Latest load-cycle count of the fatigue testing machine.

The counter hardware is not fixed yet. Whatever it becomes only has to publish
to ``Topics.status_load_cycles()`` once per second, also while the machine
stands still, and NOT retained. A plain number is enough::

    mosquitto_pub -h <broker> -t status/machine/load_cycles -m 1284512

Freshness is judged by the time of arrival, not by the payload's timestamp:
the clocks of the machines on the camera LAN are not guaranteed to agree.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import ValidationError

from .models import LoadCycleCount

logger = logging.getLogger(__name__)

# Frequency estimate when the publisher sends none: change of the count over this window.
_WINDOW_S = 10.0
_MIN_SPAN_S = 2.0
# Without a "running" flag the machine counts as stopped once the count has not moved for
# this long, or for this many load cycles when the test runs slower than 1 Hz.
_IDLE_S = 2.5
_IDLE_CYCLES = 2.5


@dataclass(frozen=True)
class LoadCycleReading:
    count: int
    frequency_hz: float | None
    running: bool | None  # None = not known yet (first message, no rate to compare)
    age_s: float
    fresh: bool


class LoadCycleTracker:
    """Keeps the last count and tells whether it can still be trusted."""

    def __init__(
        self, stale_after_s: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._stale_after_s = stale_after_s
        self._clock = clock
        self._samples: deque[tuple[float, int]] = deque()
        self._last_increase_at = 0.0
        # One tuple so that recorder threads never see a count with the wrong arrival time.
        self._last: tuple[LoadCycleCount, float, float | None, bool | None] | None = None
        self._last_warning: str | None = None

    async def handle_message(self, topic: str, data: Any) -> None:
        """MQTT handler for ``Topics.status_load_cycles()``."""
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            data = {"count": data}
        try:
            message = LoadCycleCount.model_validate(data)
        except ValidationError as exc:
            warning = f"Invalid load cycle payload on {topic}: {data!r}"
            if warning != self._last_warning:  # once per second would flood the log
                logger.warning("%s (%s)", warning, exc.errors()[0]["msg"])
                self._last_warning = warning
            return
        self.update(message)

    def update(self, message: LoadCycleCount) -> None:
        now = self._clock()
        if self._samples and message.count < self._samples[-1][1]:
            logger.info(
                "Load cycle count went back from %d to %d (new test?)",
                self._samples[-1][1], message.count,
            )
            self._samples.clear()
        if not self._samples or message.count > self._samples[-1][1]:
            self._last_increase_at = now
        self._samples.append((now, message.count))
        while now - self._samples[0][0] > _WINDOW_S:
            self._samples.popleft()
        self._last = (message, now, *self._estimate(now))

    def _estimate(self, now: float) -> tuple[float | None, bool | None]:
        """Frequency and running state as seen from the counts alone."""
        (t0, c0), (t1, c1) = self._samples[0], self._samples[-1]
        if t1 - t0 < _MIN_SPAN_S:
            return None, None
        frequency = (c1 - c0) / (t1 - t0)
        if frequency == 0:
            return 0.0, False
        idle = now - self._last_increase_at
        if idle > max(_IDLE_S, _IDLE_CYCLES / frequency):
            return 0.0, False
        return frequency, True

    def read(self) -> LoadCycleReading | None:
        """Last reading, also when it is stale. None if nothing ever arrived."""
        if self._last is None:
            return None
        message, received_at, estimated_hz, estimated_running = self._last
        age = self._clock() - received_at
        return LoadCycleReading(
            count=message.count,
            frequency_hz=(
                message.frequency_hz if message.frequency_hz is not None else estimated_hz
            ),
            running=message.running if message.running is not None else estimated_running,
            age_s=age,
            fresh=age <= self._stale_after_s,
        )

    def reset(self) -> None:
        self._samples.clear()
        self._last = None

    def current_count(self) -> int | None:
        """Count for recording metadata: None rather than an outdated number."""
        reading = self.read()
        return reading.count if reading and reading.fresh else None
