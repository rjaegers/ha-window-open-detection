"""Tests for the Home Assistant independent logic."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.window_open_detection.logic import (
    ApplyOverride,
    Notify,
    Observation,
    Phase,
    Restore,
    RestoreOutcome,
    Settings,
    SlopeTracker,
    ZoneLogic,
)

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


class Zone:
    """Drive a ZoneLogic minute by minute."""

    def __init__(self, settings: Settings | None = None, control: bool = True) -> None:
        self.logic = ZoneLogic(settings or Settings())
        self.logic.control_enabled = control
        self.now = T0
        self.obs = Observation(
            room_temp=20.0,
            outdoor_temp=0.0,
            valve=30.0,
            hvac_action="heating",
            hvac_mode="auto",
            target_temp=20.5,
            preset="home",
        )
        self.actions: list = []
        self.restore_fails = False

    def run(self, minutes: int, rate: float = 0.0, **changes) -> list:
        """Advance with a temperature change rate in °C per minute."""
        for key, value in changes.items():
            setattr(self.obs, key, value)
        produced = []
        for _ in range(minutes):
            self.now += MINUTE
            self.obs.room_temp = round(self.obs.room_temp + rate, 4)
            step = self.logic.step(self.now, Observation(**vars_of(self.obs)))
            self.simulate_climate(step)
            produced += step
        self.actions += produced
        return produced

    def simulate_climate(self, actions: list) -> None:
        """Apply override and restore actions like a climate entity would."""
        for action in actions:
            if isinstance(action, ApplyOverride):
                if action.method == "preset":
                    self.obs.preset = action.preset
                else:
                    self.obs.target_temp = action.temperature
            elif isinstance(action, Restore) and self.restore_fails:
                self.logic.restore_outcome(self.now, action, RestoreOutcome.RETRY)
            elif isinstance(action, Restore):
                self.obs.target_temp = action.snapshot.target_temp
                self.obs.preset = action.snapshot.preset
                self.logic.restore_outcome(self.now, action, RestoreOutcome.DONE)


def vars_of(obs: Observation) -> dict:
    return {name: getattr(obs, name) for name in obs.__slots__}


def kinds(actions: list) -> list[str]:
    return [a.kind if isinstance(a, Notify) else type(a).__name__ for a in actions]


def test_slope_is_least_squares_rate_per_hour() -> None:
    tracker = SlopeTracker()
    window = timedelta(minutes=15)
    for minute in range(16):
        tracker.add(T0 + minute * MINUTE, 20 - 0.1 * minute, window)
    assert tracker.slope(window) == pytest.approx(-6.0)


def test_slope_requires_coverage_of_the_window() -> None:
    tracker = SlopeTracker()
    window = timedelta(minutes=15)
    for minute in range(5):
        tracker.add(T0 + minute * MINUTE, 20 - 0.1 * minute, window)
    assert tracker.slope(window) is None


def test_fast_drop_lowers_heating_and_rebound_restores() -> None:
    zone = Zone()
    zone.run(15)
    actions = zone.run(15, rate=-0.1, valve=100.0)

    assert kinds(actions) == ["detected", "ApplyOverride"]
    assert actions[1] == ApplyOverride("temperature", temperature=12.0)
    assert zone.logic.phase == Phase.OVERRIDE
    assert actions[0].data["reason"] == "fast"

    zone.run(10, rate=-0.05, valve=0.0, hvac_action="idle")
    assert zone.logic.phase == Phase.OVERRIDE

    actions = zone.run(20, rate=0.05)
    assert kinds(actions) == ["ended", "Restore"]
    assert actions[0].data["end_reason"] == "rebound"
    restore = actions[1]
    assert isinstance(restore, Restore)
    assert restore.snapshot.target_temp == 20.5
    assert restore.snapshot.hvac_mode == "auto"
    assert zone.logic.phase == Phase.COOLDOWN


def test_threshold_scales_with_indoor_outdoor_difference() -> None:
    zone = Zone()
    zone.run(15)
    # 2.4 °C/h is above the 2 °C/h minimum but below 0.15 * 20 = 3 °C/h.
    assert zone.run(30, rate=-0.04) == []
    assert zone.logic.threshold == pytest.approx(0.15 * zone.obs.delta_t)


def test_no_detection_when_outdoor_is_mild() -> None:
    zone = Zone()
    zone.obs.outdoor_temp = 15.0
    zone.run(15)
    assert zone.run(15, rate=-0.1) == []
    assert zone.logic.phase == Phase.IDLE


def test_valve_closing_blanks_detection() -> None:
    zone = Zone()
    zone.run(15, valve=100.0)
    assert zone.run(15, rate=-0.1, valve=0.0) == []
    assert zone.logic.blanked_until is not None


def test_setpoint_decrease_blanks_detection() -> None:
    zone = Zone()
    zone.run(15)
    assert zone.run(15, rate=-0.1, target_temp=17.0) == []


def test_solar_drop_blanks_detection() -> None:
    zone = Zone(Settings(solar_min=200))
    zone.run(15, solar=600.0)
    assert zone.run(15, rate=-0.1, solar=100.0) == []


def test_notify_only_when_control_disabled() -> None:
    zone = Zone(control=False)
    zone.run(15)
    actions = zone.run(15, rate=-0.1)
    assert kinds(actions) == ["detected"]
    assert actions[0].data["action"] == "notify_only"
    assert zone.logic.phase == Phase.DETECTED

    actions = zone.run(20, rate=0.05)
    assert kinds(actions) == ["ended"]
    assert actions[0].data["restored"] is False


def test_external_change_ends_without_restore() -> None:
    zone = Zone()
    zone.run(15)
    zone.run(15, rate=-0.1)
    zone.run(2)
    actions = zone.run(5, target_temp=21.0)
    assert kinds(actions) == ["ended"]
    assert actions[0].data["end_reason"] == "external_change"


def test_repeated_timeouts_lock_out_control() -> None:
    zone = Zone(Settings(max_duration=30, cooldown=5))
    zone.run(15)
    zone.run(15, rate=-0.1)
    actions = zone.run(30, rate=-0.01)
    assert kinds(actions) == ["ended", "Restore"]
    assert zone.logic.cycles == 1

    zone.run(5)
    zone.run(15, rate=-0.1)
    assert zone.logic.phase == Phase.OVERRIDE
    actions = zone.run(30)
    assert kinds(actions) == ["ended", "Restore", "lockout"]
    assert zone.logic.locked_out(zone.now)

    zone.run(5)
    actions = zone.run(15, rate=-0.1)
    assert kinds(actions) == ["detected"]
    assert actions[0].data["action"] == "locked_out"


def test_feedback_ends_episode() -> None:
    zone = Zone()
    zone.run(15)
    zone.run(15, rate=-0.1)
    actions = zone.logic.feedback(zone.now, closed=False)
    assert kinds(actions) == ["feedback", "ended", "Restore"]
    assert actions[0].data["label"] == "false_positive"
    assert zone.logic.phase_until == zone.now + timedelta(minutes=60)


def test_disabling_control_restores_heating() -> None:
    zone = Zone()
    zone.run(15)
    zone.run(15, rate=-0.1)
    actions = zone.logic.set_control(zone.now, False)
    assert kinds(actions) == ["ended", "Restore"]


def test_preset_override() -> None:
    zone = Zone(Settings(override_method="preset", override_preset="no_frost"))
    zone.run(15)
    actions = zone.run(15, rate=-0.1)
    assert actions[1] == ApplyOverride("preset", preset="no_frost")


@pytest.mark.parametrize("slow_controls", [False, True])
def test_slow_detection(slow_controls: bool) -> None:
    zone = Zone(Settings(slow_controls=slow_controls))
    zone.run(30, room_temp=18.0, valve=100.0)
    assert not zone.logic.heating_ineffective

    actions = zone.run(20)
    expected = ["heating_ineffective"]
    if slow_controls:
        # Lowering the setpoint removes the demand, which clears the problem.
        expected += ["detected", "ApplyOverride", "heating_ineffective_cleared"]
    assert kinds(actions) == expected
    assert zone.logic.heating_ineffective is not slow_controls


def test_slow_detection_resets_when_temperature_rises() -> None:
    zone = Zone()
    zone.obs.room_temp = 18.0
    assert zone.run(60, rate=0.01, valve=100.0) == []
    assert not zone.logic.heating_ineffective


def test_state_survives_serialization() -> None:
    zone = Zone()
    zone.run(15)
    zone.run(15, rate=-0.1)

    restored = ZoneLogic(Settings())
    restored.load(zone.logic.to_dict())
    assert restored.to_dict() == zone.logic.to_dict()
    assert restored.phase == Phase.OVERRIDE
    assert restored.snapshot == zone.logic.snapshot


def test_preset_override_without_current_preset_lowers_setpoint() -> None:
    zone = Zone(Settings(override_method="preset"))
    zone.obs.preset = None
    zone.run(15)
    actions = zone.run(15, rate=-0.1)
    assert actions[1] == ApplyOverride("temperature", temperature=12.0)


def test_new_detection_keeps_heating_lowered_while_restore_pending() -> None:
    zone = Zone(Settings(cooldown=0, blanking=0))
    zone.run(15)
    zone.run(15, rate=-0.1)
    zone.restore_fails = True
    ended = zone.logic.feedback(zone.now, closed=True)
    zone.simulate_climate(ended)

    # Restoring keeps failing, and the temperature drops again.
    steps = [zone.run(1, rate=-0.1) for _ in range(5)]
    detected = [step for step in steps if "detected" in kinds(step)]
    assert len(detected) == 1
    # The new episode took over the pending restore, so it is not sent.
    assert kinds(detected[0]) == ["detected"]
    assert detected[0][0].data["action"] == "override"
    assert zone.logic.phase == Phase.OVERRIDE
    assert zone.logic.pending_restore is None
    assert zone.logic.snapshot.target_temp == 20.5


def test_new_detection_after_setpoint_change_takes_fresh_snapshot() -> None:
    zone = Zone(Settings(cooldown=0, blanking=0))
    zone.run(15)
    zone.run(15, rate=-0.1)
    zone.restore_fails = True
    zone.simulate_climate(zone.logic.feedback(zone.now, closed=True))

    actions = zone.run(5, rate=-0.1, target_temp=19.0)
    assert ApplyOverride("temperature", temperature=12.0) in actions
    assert zone.logic.snapshot.target_temp == 19.0
