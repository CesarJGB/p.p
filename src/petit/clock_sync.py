"""Bounded, conservative estimation of the offset between two monotonic clocks.

E04.1 needs to express a host deadline on the Android helper's
``SystemClock.uptimeMillis`` clock.  Comparing the two clocks directly is
invalid: they have different origins and may run at slightly different rates.
The helper instead receives an *absolute Android deadline* computed from the
bounds below.  The bounds come from a small NTP-like exchange:

    host -- PING(id) --> helper
    host <-- PONG(uptime_ms, id) -- helper

For one exchange the host records ``t0`` before writing PING and ``t3`` when
the PONG is read.  The helper reads its uptime ``a`` at some instant ``t2``
with ``t0 <= t2 <= t3``.  If ``theta`` is the (unknown) offset such that
``android(t) = host(t) + theta``, then

    a - t3 <= theta <= a + granularity - t0

which holds without assuming a symmetric network delay.  Intersecting several
independent exchanges narrows the interval.  Every use widens it by a bounded
drift term; if the interval is still too wide, or the samples disagree, the
caller must abstain rather than send a touch command.

This module is stdlib-only so it can be reused by the host and by offline
verification.  It never reads the wall clock.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable


class ClockSyncError(RuntimeError):
    """The samples do not support a safe clock relation."""

    def __init__(self, reason: str, *, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class ClockSample:
    """One PING/PONG exchange.

    ``host_sent_mono`` and ``host_recv_mono`` use the host monotonic clock.
    ``android_uptime_ms`` is the helper's ``SystemClock.uptimeMillis`` value,
    truncated to whole milliseconds.
    """

    ping_id: str
    host_sent_mono: float
    host_recv_mono: float
    android_uptime_ms: int

    def __post_init__(self) -> None:
        if not (math.isfinite(self.host_sent_mono)
                and math.isfinite(self.host_recv_mono)):
            raise ClockSyncError("clock_sample_non_finite")
        if self.host_recv_mono < self.host_sent_mono:
            raise ClockSyncError("clock_sample_negative_rtt")
        if self.android_uptime_ms < 0:
            raise ClockSyncError("clock_sample_negative_android_uptime")

    @property
    def rtt_s(self) -> float:
        return self.host_recv_mono - self.host_sent_mono

    def theta_lower(self, granularity_s: float = 0.001) -> float:
        # a is truncated down by at most `granularity_s`; using a without the
        # truncation margin is still a valid lower bound.
        return self.android_uptime_ms / 1000.0 - self.host_recv_mono

    def theta_upper(self, granularity_s: float = 0.001) -> float:
        return (self.android_uptime_ms / 1000.0 + granularity_s
                - self.host_sent_mono)

    def as_dict(self) -> dict:
        return {
            "ping_id": self.ping_id,
            "host_sent_mono": round(self.host_sent_mono, 6),
            "host_recv_mono": round(self.host_recv_mono, 6),
            "android_uptime_ms": self.android_uptime_ms,
            "rtt_ms": round(self.rtt_s * 1000.0, 3),
            "theta_lower_s": round(self.theta_lower(), 9),
            "theta_upper_s": round(self.theta_upper(), 9),
        }


@dataclass(frozen=True)
class ClockSync:
    """A conservative offset interval valid around ``validated_mono``."""

    theta_lower_s: float
    theta_upper_s: float
    validated_mono: float
    drift_ppm: float
    samples: tuple[ClockSample, ...] = field(default_factory=tuple)
    granularity_s: float = 0.001

    def __post_init__(self) -> None:
        if self.theta_lower_s > self.theta_upper_s:
            raise ClockSyncError("clock_interval_inverted")
        if self.drift_ppm < 0:
            raise ClockSyncError("clock_drift_negative")

    @property
    def uncertainty_s(self) -> float:
        return (self.theta_upper_s - self.theta_lower_s
                + 2.0 * self.granularity_s)

    @property
    def uncertainty_ms(self) -> int:
        return int(math.ceil(self.uncertainty_s * 1000.0))

    @property
    def rtt_min_s(self) -> float:
        return min((s.rtt_s for s in self.samples), default=0.0)

    def _drift_s(self, at_mono: float) -> float:
        return (abs(float(at_mono) - self.validated_mono)
                * self.drift_ppm * 1e-6)

    def bounds_at(self, host_mono: float) -> tuple[float, float]:
        """Widest offset bounds at ``host_mono`` (drift included)."""
        drift = self._drift_s(host_mono)
        return (self.theta_lower_s - drift, self.theta_upper_s + drift)

    def uncertainty_ms_at(self, host_mono: float) -> int:
        lo, hi = self.bounds_at(host_mono)
        return int(math.ceil((hi - lo + 2.0 * self.granularity_s) * 1000.0))

    def android_deadline_ms(self, host_deadline_mono: float) -> int:
        """Conservative Android uptime by which a host deadline has passed.

        If Android's clock reads ``<=`` this value, the host clock is still
        ``<= host_deadline_mono``, so the command has not expired.
        """
        drift = self._drift_s(host_deadline_mono)
        return int(math.floor(
            (float(host_deadline_mono) + self.theta_lower_s - drift) * 1000.0))

    def android_now_bounds_ms(self, host_mono: float) -> tuple[int, int]:
        lo, hi = self.bounds_at(host_mono)
        return (int(math.floor((host_mono + lo) * 1000.0)),
                int(math.ceil((host_mono + hi) * 1000.0)))

    def as_dict(self) -> dict:
        return {
            "theta_lower_s": round(self.theta_lower_s, 9),
            "theta_upper_s": round(self.theta_upper_s, 9),
            "validated_mono": round(self.validated_mono, 6),
            "uncertainty_ms": self.uncertainty_ms,
            "rtt_min_ms": round(self.rtt_min_s * 1000.0, 3),
            "drift_ppm": self.drift_ppm,
            "sample_count": len(self.samples),
            "samples": [s.as_dict() for s in self.samples],
        }


def estimate_clock_sync(
    samples: Iterable[ClockSample],
    *,
    drift_ppm: float = 500.0,
    max_uncertainty_ms: float = 300.0,
    granularity_s: float = 0.001,
) -> ClockSync:
    """Intersect PING/PONG bounds and reject an unusable relation.

    The estimate is *not* a midpoint.  It keeps the full conservative
    interval.  If the smallest observed RTT is above the accepted uncertainty,
    the caller must not send a touch command.
    """
    sample_list = tuple(samples)
    if not sample_list:
        raise ClockSyncError("clock_no_samples")
    lower = max(s.theta_lower(granularity_s) for s in sample_list)
    upper = min(s.theta_upper(granularity_s) for s in sample_list)
    if lower > upper:
        # A negative intersection means the clocks moved, the transport
        # reordered timestamps, or the recorded values are inconsistent.
        raise ClockSyncError(
            "clock_interval_inconsistent",
            detail=f"lower={lower:.6f}s upper={upper:.6f}s")
    validated = min(s.host_recv_mono for s in sample_list)
    sync = ClockSync(theta_lower_s=lower, theta_upper_s=upper,
                     validated_mono=validated, drift_ppm=float(drift_ppm),
                     samples=sample_list, granularity_s=granularity_s)
    if sync.uncertainty_ms > float(max_uncertainty_ms):
        raise ClockSyncError(
            "clock_uncertainty_too_large",
            detail=f"{sync.uncertainty_ms}ms > {max_uncertainty_ms:g}ms")
    return sync