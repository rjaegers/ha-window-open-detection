# Window Open Detection for Home Assistant

Detects open windows per heating zone **without window sensors**, using the
room temperature, the outdoor temperature and the radiator valve opening. When
a window is detected it can temporarily lower the zone setpoint of your existing
heating integration and restore it afterwards.

It was designed for **Plugwise Adam** zones with **Tom** radiator valves, but
works with any `climate` entity.

> [!IMPORTANT]
> Detection is an estimate. Heating control is **disabled by default**: run in
> notification-only mode for a week or two, tune the thresholds, then enable the
> *Control heating* switch.

## How it works

Each heating zone runs its own state machine, re-evaluated every minute and on
every state change of the configured entities.

### Fast detection: temperature drop

- The room temperature slope (°C/h) is a least squares fit over a sliding
  window (15 min by default), so noisy or coarse sensors are smoothed.
- A window is suspected when the temperature falls faster than
  `max(minimum drop rate, factor × (indoor − outdoor))`, by default
  `max(2, 0.15 × ΔT)` °C/h, for the confirmation time (2 min).
- No detection when the indoor/outdoor difference is below 8 °C: an open window
  is hard to detect, and costs little.
- Drops that have a normal cause are ignored for 20 min after:
  - the valve closing by 20 percentage points or more,
  - the climate stopping heating (`hvac_action` leaving `heating`),
  - the setpoint decreasing (for example a schedule setback),
  - strong sunshine disappearing (optional solar/illuminance sensor).

### Slow detection: heating ineffective

Catches windows left tilted for a long time. When the valve stays at least 70 %
open for 45 min, the room is at least 1 °C below the setpoint and the
temperature did not rise, the *Heating ineffective* problem sensor turns on and
a notification is sent. By default it does not lower the heating, because a
cold start or an undersized radiator look the same.

### Lowering and restoring the heating

When control is enabled and a window is detected, the current HVAC mode,
setpoint and preset are saved and the setpoint is lowered to 12 °C (or a preset,
such as Plugwise `no_frost`, is selected). The episode ends when:

| End                 | Condition                                                   | Restores heating |
| ------------------- | ----------------------------------------------------------- | ---------------- |
| Rebound             | Temperature rises ≥ 0.5 °C/h for 5 min (air warms up again) | yes              |
| Window closed       | *Window closed* button or notification action               | yes              |
| Not a window        | *Not a window* button or notification action, 60 min cooldown | yes            |
| Timeout             | 60 min passed                                               | yes              |
| External change     | Someone, or the schedule, changed the setpoint/preset/mode  | no               |
| Control disabled    | *Control heating* switched off                              | yes              |

Restoring never overwrites a change made by someone else: if the climate no
longer shows the lowered value, nothing is restored. When the schedule was
active (`hvac_mode: auto`) and the climate left `auto` because of the override,
`auto` is selected again first; if the lowered value is still active 90 s later,
the saved setpoint is restored. Plugwise zones stay in `auto` while the setpoint
is lowered, so their saved setpoint is restored directly. If the climate is
unavailable or the call fails, the restore is retried every minute, also after a
restart.

With the preset method, a zone without an active preset gets a lowered setpoint
instead, so there is always something to return to.

After two consecutive timeouts, automatic control pauses for 3 hours and you are
notified, so a tilted window that is no longer detectable does not keep
cycling the heating. A 15 min cooldown follows every episode.

The state survives Home Assistant restarts.

## Installation

1. In HACS, add this repository as a custom repository of type *Integration*
   (private repositories need a GitHub token with access to it), or copy
   `custom_components/window_open_detection` into your `config/custom_components`.
2. Restart Home Assistant.
3. *Settings → Devices & services → Add integration → Window Open Detection*,
   once per heating zone.

## Configuration

| Field                    | Notes                                                                                                                     |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------- |
| Climate entity           | The zone thermostat, for example the Plugwise zone `climate` entity.                                                      |
| Room temperature sensor  | Optional. Defaults to the climate's current temperature. Don't use a sensor on the radiator.                              |
| Valve position sensors   | Optional, in %. The highest value is used. Without it, the climate `hvac_action` is used.                                 |
| Outdoor temperature      | Sensor or `weather` entity. Strongly recommended.                                                                         |
| Solar sensor             | Optional irradiance or illuminance sensor; set *Solar level considered strong sunshine* in the options to enable it.      |
| Notify service           | Optional, for example `notify.mobile_app_phone`. Mobile app notifications include *Window closed* / *Not a window* buttons. |

All thresholds are editable under *Configure*, grouped in collapsible sections.

### Plugwise notes

- Plugwise exposes a **Valve position** sensor per Tom. It is a *diagnostic*
  entity, so look for it on the Tom device page. The config flow suggests the
  valve sensors in the same area as the zone, and the Plugwise outdoor
  temperature sensor.
- Use the zone temperature (Lisa, Jip, Emma), which is the default. A Tom
  measures next to the radiator; if a zone only has Toms, expect more false
  positives and raise the thresholds.
- Plugwise is polled every 60 s and battery devices may report less often.
  Check the history of your temperature sensors before tuning.
- Try both override methods: a lowered setpoint (default), or the
  `no_frost` preset. Check how they interact with your schedule.

## Entities

Per zone:

| Entity                              | Description                                                                         |
| ----------------------------------- | ----------------------------------------------------------------------------------- |
| `binary_sensor.<zone>_window_open`  | On while a window is believed to be open.                                           |
| `binary_sensor.<zone>_heating_ineffective` | Slow detector.                                                               |
| `sensor.<zone>_temperature_slope`   | Slope in °C/h. Attributes show the detection threshold, ΔT, valve and blanking.     |
| `sensor.<zone>_status`              | `idle`, `detected` (no control), `override`, `cooldown`, with saved values and lockout. |
| `switch.<zone>_control_heating`     | Off: notification only. Turning it off during an override restores the heating.    |
| `button.<zone>_window_closed`       | Ends the episode.                                                                   |
| `button.<zone>_not_a_window`        | Ends the episode and records a false positive.                                      |

## Events

Every step fires a `window_open_detection_event` with `entry_id`, `name`,
`climate_entity` and a `type`:

| `type`                        | Extra data                                                                    |
| ----------------------------- | ----------------------------------------------------------------------------- |
| `detected`                    | `reason` (`fast`/`slow`), `slope`, `threshold`, temperatures, `valve`, `action` (`override`, `notify_only`, `locked_out`, `not_applicable`) |
| `ended`                       | `reason`, `end_reason`, `minutes`, `restored`                                 |
| `lockout`                     | `until`                                                                       |
| `heating_ineffective`         | `minutes`, temperatures, `valve`                                              |
| `heating_ineffective_cleared` |                                                                               |
| `feedback`                    | `label` (`window`/`false_positive`), `phase`, `reason`                         |
| `error`                       | `action`, `error`                                                             |

Use them for your own notifications, or to log feedback for tuning.

## Tuning

1. Keep *Control heating* off.
2. Plot the room temperature, `sensor.<zone>_temperature_slope` and its
   `detection_threshold` attribute together.
3. Open a window a few times, and answer the notifications. Look for normal
   drops (setback, cooking, sunshine) that come close to the threshold.
4. Adjust *Minimum drop rate*, *Drop rate factor* and the ignore period, then
   enable control.

Temperatures are assumed to be in °C.

## Development

```bash
uv venv --python 3.13 && uv pip install -r requirements_test.txt
.venv/bin/pytest
```

The detection logic in `logic.py` has no Home Assistant dependencies.
