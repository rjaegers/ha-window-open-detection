"""Home Assistant independent detection logic and state machine.

The logic consumes periodic observations of a heating zone and returns the
actions that the Home Assistant controller has to execute. Keeping it free of
Home Assistant imports makes the behavior deterministic and easy to test.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any


class Phase(StrEnum):
    """Phase of a zone."""

    IDLE = "idle"
    DETECTED = "detected"
    OVERRIDE = "override"
    COOLDOWN = "cooldown"


class EndReason(StrEnum):
    """Reason for ending a window open episode."""

    REBOUND = "rebound"
    TIMEOUT = "timeout"
    USER_CLOSED = "user_closed"
    FALSE_POSITIVE = "false_positive"
    EXTERNAL_CHANGE = "external_change"
    CONTROL_DISABLED = "control_disabled"


# Reasons for which we know the episode is over; they reset the timeout counter.
_CONCLUSIVE_END_REASONS = {
    EndReason.REBOUND,
    EndReason.USER_CLOSED,
    EndReason.FALSE_POSITIVE,
    EndReason.EXTERNAL_CHANGE,
}

HEATING_ACTIONS = {"heating", "preheating"}


@dataclass(slots=True)
class Settings:
    """Tunable parameters, temperatures in °C and durations in minutes."""

    slope_window: float = 15.0
    fast_min_rate: float = 2.0
    fast_dt_factor: float = 0.15
    min_delta_t: float = 8.0
    confirm: float = 2.0
    blanking: float = 20.0
    valve_drop: float = 20.0
    solar_min: float = 0.0
    solar_drop_ratio: float = 0.5
    stale_after: float = 60.0

    slow_enabled: bool = True
    slow_valve_threshold: float = 70.0
    slow_duration: float = 45.0
    slow_setpoint_gap: float = 1.0
    slow_min_rise: float = 0.1
    slow_controls: bool = False

    override_method: str = "temperature"
    override_temperature: float = 12.0
    override_preset: str = "no_frost"
    restore_schedule: bool = True
    external_change_grace: float = 3.0

    rebound_rate: float = 0.5
    rebound_duration: float = 5.0
    max_duration: float = 60.0
    max_cycles: int = 2
    cooldown: float = 15.0
    false_positive_cooldown: float = 60.0
    lockout: float = 180.0

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> Settings:
        """Create settings from a (flattened) options mapping."""
        defaults = cls()
        known = {f.name for f in fields(cls)}
        kwargs: dict[str, Any] = {}
        for key, value in data.items():
            if key not in known or value is None:
                continue
            default = getattr(defaults, key)
            if isinstance(default, bool):
                kwargs[key] = bool(value)
            elif isinstance(default, int):
                kwargs[key] = int(value)
            elif isinstance(default, float):
                kwargs[key] = float(value)
            else:
                kwargs[key] = value
        return cls(**kwargs)

    def minutes(self, name: str) -> timedelta:
        """Return a duration setting as timedelta."""
        return timedelta(minutes=getattr(self, name))


@dataclass(slots=True)
class Observation:
    """Snapshot of the zone at a point in time."""

    room_temp: float | None = None
    outdoor_temp: float | None = None
    valve: float | None = None
    hvac_action: str | None = None
    hvac_mode: str | None = None
    target_temp: float | None = None
    preset: str | None = None
    solar: float | None = None

    @property
    def delta_t(self) -> float | None:
        """Indoor minus outdoor temperature."""
        if self.room_temp is None or self.outdoor_temp is None:
            return None
        return self.room_temp - self.outdoor_temp


@dataclass(slots=True)
class ClimateSnapshot:
    """Climate settings saved before overriding them."""

    hvac_mode: str | None
    target_temp: float | None
    preset: str | None


@dataclass(slots=True)
class ApplyOverride:
    """Lower the heating of the zone."""

    method: str
    temperature: float | None = None
    preset: str | None = None


@dataclass(slots=True)
class Restore:
    """Restore the climate settings saved before the override."""

    snapshot: ClimateSnapshot
    applied: ApplyOverride
    restore_schedule: bool
    schedule_requested: bool = False
    failures: int = 0


class RestoreOutcome(StrEnum):
    """Result of a restore attempt reported back by the controller."""

    DONE = "done"
    RETRY = "retry"
    FAILED = "failed"
    SCHEDULE_REQUESTED = "schedule_requested"


RESTORE_RETRY = timedelta(minutes=1)
RESTORE_SCHEDULE_WAIT = timedelta(seconds=90)
# Guards against re-emitting a restore while the controller is executing it.
RESTORE_IN_FLIGHT = timedelta(minutes=5)


@dataclass(slots=True)
class Notify:
    """Report something to the user and the event bus."""

    kind: str
    data: dict[str, Any] = field(default_factory=dict)


Action = ApplyOverride | Restore | Notify


class SlopeTracker:
    """Least squares temperature slope over a sliding time window."""

    def __init__(self) -> None:
        """Initialize the tracker."""
        self._samples: deque[tuple[datetime, float]] = deque()

    def clear(self) -> None:
        """Forget all samples."""
        self._samples.clear()

    def add(self, now: datetime, value: float, window: timedelta) -> None:
        """Add a sample and drop samples outside the window."""
        if self._samples and now <= self._samples[-1][0]:
            self._samples[-1] = (self._samples[-1][0], value)
        else:
            self._samples.append((now, value))
        while self._samples and now - self._samples[0][0] > window:
            self._samples.popleft()

    def slope(self, window: timedelta, min_coverage: float = 0.6) -> float | None:
        """Return the slope in °C per hour or None without enough data."""
        if len(self._samples) < 3:
            return None
        start = self._samples[0][0]
        span = self._samples[-1][0] - start
        if span < window * min_coverage:
            return None
        xs = [(t - start).total_seconds() / 3600 for t, _ in self._samples]
        ys = [v for _, v in self._samples]
        mean_x = sum(xs) / len(xs)
        mean_y = sum(ys) / len(ys)
        var_x = sum((x - mean_x) ** 2 for x in xs)
        if var_x == 0:
            return None
        cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
        return cov / var_x


class _WindowMax:
    """Maximum of a value over a sliding time window."""

    def __init__(self) -> None:
        self._samples: deque[tuple[datetime, float]] = deque()

    def add(self, now: datetime, value: float, window: timedelta) -> float:
        """Add a sample and return the maximum within the window."""
        self._samples.append((now, value))
        while self._samples and now - self._samples[0][0] > window:
            self._samples.popleft()
        return max(v for _, v in self._samples)


def _dt_to_str(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _dt_from_str(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class ZoneLogic:
    """Window open detection state machine for a single zone."""

    def __init__(self, settings: Settings) -> None:
        """Initialize the logic."""
        self.settings = settings
        self.control_enabled = False

        self.phase = Phase.IDLE
        self.reason: str | None = None
        self.started: datetime | None = None
        self.phase_until: datetime | None = None
        self.cycles = 0
        self.last_end: datetime | None = None
        self.lockout_until: datetime | None = None
        self.snapshot: ClimateSnapshot | None = None
        self.applied: ApplyOverride | None = None
        self.last_end_reason: str | None = None
        self.pending_restore: Restore | None = None
        self.restore_next_attempt: datetime | None = None

        self.slope: float | None = None
        self.threshold: float | None = None
        self.heating_ineffective = False
        self.blanked_until: datetime | None = None

        self._slope = SlopeTracker()
        self._valve_max = _WindowMax()
        self._solar_max = _WindowMax()
        self._fast_since: datetime | None = None
        self._rebound_since: datetime | None = None
        self._slow_since: datetime | None = None
        self._slow_start_temp: float | None = None
        self._prev: Observation | None = None
        self._external_change_seen = False

    # Persistence

    def to_dict(self) -> dict[str, Any]:
        """Serialize the persistent part of the state."""
        return {
            "control_enabled": self.control_enabled,
            "phase": self.phase.value,
            "reason": self.reason,
            "started": _dt_to_str(self.started),
            "phase_until": _dt_to_str(self.phase_until),
            "cycles": self.cycles,
            "last_end": _dt_to_str(self.last_end),
            "lockout_until": _dt_to_str(self.lockout_until),
            "snapshot": asdict(self.snapshot) if self.snapshot else None,
            "applied": asdict(self.applied) if self.applied else None,
            "pending_restore": (
                asdict(self.pending_restore) if self.pending_restore else None
            ),
        }

    def load(self, data: dict[str, Any]) -> None:
        """Restore state from to_dict output."""
        self.control_enabled = bool(data.get("control_enabled", False))
        self.phase = Phase(data.get("phase", Phase.IDLE))
        self.reason = data.get("reason")
        self.started = _dt_from_str(data.get("started"))
        self.phase_until = _dt_from_str(data.get("phase_until"))
        self.cycles = int(data.get("cycles", 0))
        self.last_end = _dt_from_str(data.get("last_end"))
        self.lockout_until = _dt_from_str(data.get("lockout_until"))
        snapshot = data.get("snapshot")
        self.snapshot = ClimateSnapshot(**snapshot) if snapshot else None
        applied = data.get("applied")
        self.applied = ApplyOverride(**applied) if applied else None
        if self.phase == Phase.OVERRIDE and (not self.snapshot or not self.applied):
            self.phase = Phase.DETECTED
        if pending := data.get("pending_restore"):
            self.pending_restore = Restore(
                snapshot=ClimateSnapshot(**pending["snapshot"]),
                applied=ApplyOverride(**pending["applied"]),
                restore_schedule=pending["restore_schedule"],
                schedule_requested=pending.get("schedule_requested", False),
                failures=pending.get("failures", 0),
            )
            # Retry right away after a restart.
            self.restore_next_attempt = None

    # Public API

    @property
    def window_open(self) -> bool:
        """Whether a window is currently believed to be open."""
        return self.phase in (Phase.DETECTED, Phase.OVERRIDE)

    def locked_out(self, now: datetime) -> bool:
        """Whether automatic control is suspended after repeated timeouts."""
        return self.lockout_until is not None and now < self.lockout_until

    def step(self, now: datetime, obs: Observation) -> list[Action]:
        """Process an observation and return the actions to execute."""
        actions: list[Action] = []
        s = self.settings
        window = s.minutes("slope_window")

        if obs.room_temp is not None:
            self._slope.add(now, obs.room_temp, window)
        self.slope = self._slope.slope(window)
        self._update_blanking(now, obs)

        if self.lockout_until and now >= self.lockout_until:
            self.lockout_until = None

        if self.phase == Phase.COOLDOWN and (
            self.phase_until is None or now >= self.phase_until
        ):
            self.phase = Phase.IDLE
            self.phase_until = None

        if self.phase in (Phase.DETECTED, Phase.OVERRIDE):
            actions += self._step_open(now, obs)

        actions += self._step_slow(now, obs)

        if self.phase == Phase.IDLE:
            actions += self._step_fast(now, obs)
        else:
            self._fast_since = None

        # After detection, which may take over the pending restore.
        if self.pending_restore is not None and (
            self.restore_next_attempt is None or now >= self.restore_next_attempt
        ):
            self.restore_next_attempt = now + RESTORE_IN_FLIGHT
            actions.append(self.pending_restore)

        self._prev = obs
        return actions

    def set_control(self, now: datetime, enabled: bool) -> list[Action]:
        """Enable or disable heating control."""
        self.control_enabled = enabled
        if not enabled and self.phase == Phase.OVERRIDE:
            return self._end(now, EndReason.CONTROL_DISABLED)
        return []

    def feedback(self, now: datetime, closed: bool) -> list[Action]:
        """Handle user feedback: window closed, or not a window at all."""
        actions: list[Action] = [
            Notify(
                "feedback",
                {
                    "label": "window" if closed else "false_positive",
                    "phase": self.phase.value,
                    "reason": self.reason,
                },
            )
        ]
        if self.window_open:
            actions += self._end(
                now, EndReason.USER_CLOSED if closed else EndReason.FALSE_POSITIVE
            )
        return actions

    def override_failed(self) -> None:
        """Fall back to detection only when applying the override failed."""
        if self.phase == Phase.OVERRIDE:
            self.phase = Phase.DETECTED
            self.snapshot = None
            self.applied = None

    def restore_outcome(
        self, now: datetime, restore: Restore, outcome: RestoreOutcome
    ) -> None:
        """Record the result of a restore attempt."""
        if self.pending_restore is not restore:
            return
        if outcome == RestoreOutcome.DONE:
            self.pending_restore = None
            self.restore_next_attempt = None
            return
        if outcome == RestoreOutcome.SCHEDULE_REQUESTED:
            restore.schedule_requested = True
            self.restore_next_attempt = now + RESTORE_SCHEDULE_WAIT
            return
        if outcome == RestoreOutcome.FAILED:
            restore.failures += 1
        self.restore_next_attempt = now + RESTORE_RETRY

    # Internals

    def _update_blanking(self, now: datetime, obs: Observation) -> None:
        """Suppress fast detection after events that cause a normal drop."""
        s = self.settings
        blank = False
        prev = self._prev

        if obs.valve is not None:
            peak = self._valve_max.add(now, obs.valve, s.minutes("blanking"))
            if peak - obs.valve >= s.valve_drop:
                blank = True

        if prev is not None:
            if (
                prev.hvac_action in HEATING_ACTIONS
                and obs.hvac_action is not None
                and obs.hvac_action not in HEATING_ACTIONS
            ):
                blank = True
            if (
                prev.target_temp is not None
                and obs.target_temp is not None
                and obs.target_temp < prev.target_temp - 0.05
            ):
                blank = True

        if obs.solar is not None:
            peak = self._solar_max.add(now, obs.solar, s.minutes("slope_window"))
            if (
                s.solar_min > 0
                and peak >= s.solar_min
                and obs.solar <= peak * s.solar_drop_ratio
            ):
                blank = True

        if blank:
            self.blanked_until = now + s.minutes("blanking")
        elif self.blanked_until and now >= self.blanked_until:
            self.blanked_until = None

    def _blanked(self, now: datetime) -> bool:
        return self.blanked_until is not None and now < self.blanked_until

    def _delta_t_ok(self, obs: Observation) -> bool:
        delta_t = obs.delta_t
        return delta_t is None or delta_t >= self.settings.min_delta_t

    def _step_fast(self, now: datetime, obs: Observation) -> list[Action]:
        s = self.settings
        delta_t = obs.delta_t
        self.threshold = max(
            s.fast_min_rate, s.fast_dt_factor * delta_t if delta_t else 0.0
        )
        candidate = (
            self.slope is not None
            and obs.room_temp is not None
            and obs.hvac_mode != "off"
            and self._delta_t_ok(obs)
            and not self._blanked(now)
            and self.slope <= -self.threshold
        )
        if not candidate:
            self._fast_since = None
            return []
        if self._fast_since is None:
            self._fast_since = now
        if now - self._fast_since < s.minutes("confirm"):
            return []
        return self._detect(now, obs, "fast")

    def _step_slow(self, now: datetime, obs: Observation) -> list[Action]:
        s = self.settings
        if not s.slow_enabled:
            self.heating_ineffective = False
            return []

        if obs.valve is not None:
            demand = obs.valve >= s.slow_valve_threshold
        else:
            demand = obs.hvac_action in HEATING_ACTIONS
        candidate = (
            demand
            and obs.room_temp is not None
            and obs.target_temp is not None
            and obs.target_temp - obs.room_temp >= s.slow_setpoint_gap
            and obs.hvac_mode != "off"
            and self._delta_t_ok(obs)
        )
        if not candidate:
            self._slow_since = None
            self._slow_start_temp = None
            was = self.heating_ineffective
            self.heating_ineffective = False
            return [Notify("heating_ineffective_cleared")] if was else []

        if self._slow_since is None:
            self._slow_since = now
            self._slow_start_temp = obs.room_temp
            return []
        assert self._slow_start_temp is not None and obs.room_temp is not None
        if obs.room_temp > self._slow_start_temp + s.slow_min_rise:
            # Heating works: restart the observation period from here.
            self._slow_since = now
            self._slow_start_temp = obs.room_temp
            return []
        if self.heating_ineffective or now - self._slow_since < s.minutes(
            "slow_duration"
        ):
            return []

        self.heating_ineffective = True
        actions: list[Action] = [
            Notify(
                "heating_ineffective",
                {
                    "minutes": round((now - self._slow_since).total_seconds() / 60),
                    "room_temperature": obs.room_temp,
                    "target_temperature": obs.target_temp,
                    "valve": obs.valve,
                },
            )
        ]
        if s.slow_controls and self.phase == Phase.IDLE:
            actions += self._detect(now, obs, "slow")
        return actions

    def _detect(self, now: datetime, obs: Observation, reason: str) -> list[Action]:
        s = self.settings
        self._fast_since = None
        self._rebound_since = None
        self._external_change_seen = False
        if self.last_end and now - self.last_end > s.minutes("lockout"):
            self.cycles = 0

        self.reason = reason
        self.started = now
        self.phase_until = now + s.minutes("max_duration")
        data: dict[str, Any] = {
            "reason": reason,
            "slope": _round(self.slope),
            "threshold": _round(self.threshold),
            "room_temperature": obs.room_temp,
            "outdoor_temperature": obs.outdoor_temp,
            "valve": obs.valve,
        }

        override = self._build_override(obs)
        can_control = (
            self.control_enabled
            and not self.locked_out(now)
            and obs.hvac_mode not in (None, "off")
        )
        pending = self.pending_restore
        if pending is not None and can_control:
            self.pending_restore = None
            self.restore_next_attempt = None
        if (
            pending is not None
            and can_control
            and _shows_override(obs, pending.applied)
        ):
            # Heating is still lowered from the previous episode: keep it so.
            self.phase = Phase.OVERRIDE
            self.cycles += 1
            self.snapshot = pending.snapshot
            self.applied = pending.applied
            data["action"] = "override"
            return [Notify("detected", data)]
        if can_control and override is not None:
            self.phase = Phase.OVERRIDE
            self.cycles += 1
            self.snapshot = ClimateSnapshot(obs.hvac_mode, obs.target_temp, obs.preset)
            self.applied = override
            data["action"] = "override"
            return [Notify("detected", data), override]

        self.phase = Phase.DETECTED
        if not self.control_enabled:
            data["action"] = "notify_only"
        elif self.locked_out(now):
            data["action"] = "locked_out"
        else:
            data["action"] = "not_applicable"
        return [Notify("detected", data)]

    def _build_override(self, obs: Observation) -> ApplyOverride | None:
        s = self.settings
        # Without a current preset there is no preset to return to, so lower
        # the setpoint instead.
        if s.override_method == "preset" and obs.preset is not None:
            if obs.preset == s.override_preset:
                return None
            return ApplyOverride("preset", preset=s.override_preset)
        if obs.target_temp is None or obs.target_temp <= s.override_temperature:
            return None
        return ApplyOverride("temperature", temperature=s.override_temperature)

    def _step_open(self, now: datetime, obs: Observation) -> list[Action]:
        s = self.settings

        if self.phase == Phase.OVERRIDE and self._externally_changed(now, obs):
            return self._end(now, EndReason.EXTERNAL_CHANGE)

        if self.slope is not None and self.slope >= s.rebound_rate:
            if self._rebound_since is None:
                self._rebound_since = now
            if now - self._rebound_since >= s.minutes("rebound_duration"):
                return self._end(now, EndReason.REBOUND)
        else:
            self._rebound_since = None

        if self.phase_until is not None and now >= self.phase_until:
            return self._end(now, EndReason.TIMEOUT)
        return []

    def _externally_changed(self, now: datetime, obs: Observation) -> bool:
        """Detect a user or schedule change of the overridden climate."""
        applied = self.applied
        if applied is None or self.started is None:
            return False
        if now - self.started < self.settings.minutes("external_change_grace"):
            return False
        if obs.hvac_mode is None:
            return False
        if obs.hvac_mode == "off":
            changed = True
        elif applied.method == "preset":
            changed = obs.preset != applied.preset
        else:
            changed = (
                obs.target_temp is not None
                and applied.temperature is not None
                and abs(obs.target_temp - applied.temperature) > 0.05
            )
        # Require two consecutive observations to ride out transient values.
        if changed and self._external_change_seen:
            return True
        self._external_change_seen = changed
        return False

    def _end(self, now: datetime, reason: EndReason) -> list[Action]:
        s = self.settings
        actions: list[Action] = []
        duration = (now - self.started).total_seconds() / 60 if self.started else 0

        if (
            self.phase == Phase.OVERRIDE
            and reason != EndReason.EXTERNAL_CHANGE
            and self.snapshot is not None
            and self.applied is not None
        ):
            self.pending_restore = Restore(
                self.snapshot, self.applied, s.restore_schedule
            )
            self.restore_next_attempt = now + RESTORE_IN_FLIGHT
            actions.append(self.pending_restore)

        data: dict[str, Any] = {
            "reason": self.reason,
            "end_reason": reason.value,
            "minutes": round(duration),
            "restored": bool(actions),
        }
        actions.insert(0, Notify("ended", data))

        if reason in _CONCLUSIVE_END_REASONS:
            self.cycles = 0
        elif (
            reason == EndReason.TIMEOUT
            and self.phase == Phase.OVERRIDE
            and self.cycles >= s.max_cycles
        ):
            self.cycles = 0
            self.lockout_until = now + s.minutes("lockout")
            actions.append(Notify("lockout", {"until": self.lockout_until.isoformat()}))

        cooldown = (
            s.minutes("false_positive_cooldown")
            if reason == EndReason.FALSE_POSITIVE
            else s.minutes("cooldown")
        )
        self.phase = Phase.COOLDOWN if cooldown > timedelta(0) else Phase.IDLE
        self.phase_until = now + cooldown if cooldown > timedelta(0) else None
        self.last_end = now
        self.last_end_reason = reason.value
        self.snapshot = None
        self.applied = None
        self._rebound_since = None
        self._external_change_seen = False
        return actions


def _round(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


def _shows_override(obs: Observation, applied: ApplyOverride) -> bool:
    """Whether the observed climate still shows the applied override."""
    if obs.hvac_mode in (None, "off"):
        return False
    if applied.method == "preset":
        return obs.preset == applied.preset
    return (
        obs.target_temp is not None
        and applied.temperature is not None
        and abs(obs.target_temp - applied.temperature) <= 0.05
    )
