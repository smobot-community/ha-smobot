"""
Pure-Python cook session and alert state machine for the Smobot integration.

No `homeassistant` imports - this is unit-testable in isolation and, per
notes/phase2-integration-spec.md, may move into `pysmobot` later. It has no device
access of its own: it only *decides* what should happen (phase changes, alerts,
prompts, probe notes) from a stream of `SmobotStatus` readings (or poll failures)
plus explicit user actions. The integration layer turns its output into HA events,
entities, and notifications, and is the only thing that ever talks to the device.

Rules are from notes/alerts.md, revised Dec 29, 2026 from two logged real cooks.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pysmobot import SmobotStatus

_LOGGER = logging.getLogger(__name__)

# --- Constants (see notes/alerts.md for the evidence behind each) ----------------

OFFLINE_WINDOW = timedelta(seconds=90)
NOT_CONTROLLING_DURATION = timedelta(seconds=60)
DAMPER_FAULT_DURATION = timedelta(seconds=15)
PIT_PROBE_LOST_DURATION = timedelta(seconds=15)
FOOD_PROBE_LOST_DURATION = timedelta(seconds=30)

PIT_TOO_HOT_DELTA_F = 25
PIT_TOO_HOT_CLEAR_DELTA_F = 15
PIT_TOO_HOT_DURATION = timedelta(minutes=5)

PIT_TOO_COLD_DELTA_F = 25
PIT_TOO_COLD_CLEAR_DELTA_F = 15
PIT_TOO_COLD_DURATION = timedelta(minutes=10)
NOT_RISING_WINDOW = timedelta(minutes=5)

FIRE_DYING_WINDOW = timedelta(minutes=10)
FIRE_DYING_DAMPER_PCT = 90
# Not in notes/alerts.md - added so a single noisy sample in the 10-minute trend
# comparison can't flip the alert on its own; the condition must hold briefly first.
FIRE_DYING_CONFIRM = timedelta(minutes=2)
# notes/phase3-wiring-brief.md 1b: clearing as soon as the pit isn't lower than 10
# minutes ago let 1°F of drift on a cold grill repeatedly clear and re-raise this.
# Now it clears only once the pit has really recovered, by either measure.
FIRE_DYING_CLEAR_ABOVE_SETPOINT_DELTA_F = 15
FIRE_DYING_CLEAR_RECOVERY_DELTA_F = 10

FOOD_APPROACHING_DELTA_F = 10
FOOD_APPROACHING_CLEAR_DELTA_F = 15
FOOD_DONE_CLEAR_DELTA_F = 5

DEFAULT_REST_DROPPING_THRESHOLD_F = 145
# Not in notes/alerts.md - added so a probe reading low for a few seconds while
# being pulled out of the meat at meat-off doesn't look like a real, sustained drop.
REST_DROPPING_DURATION = timedelta(minutes=2)

STARTUP_BAND_F = 15
SETPOINT_REBASELINE_WINDOW = timedelta(minutes=15)

LID_DROP_DELTA_F = 15
LID_DROP_WINDOW = timedelta(seconds=30)
LID_RECOVERY_WINDOW = timedelta(minutes=5)

PROBE_MOVED_DELTA_F = 25
PROBE_MOVED_WINDOW = timedelta(seconds=15)

FROZEN_CENTER_LOW_F = 30
FROZEN_CENTER_HIGH_F = 34
FROZEN_CENTER_DURATION = timedelta(minutes=30)

# notes/phase3-wiring-brief.md 1e: used up by an earlier tenderness check, the
# original one-shot-per-cook prompt never fired again when the meat really came
# off. Allowed again at a later lid opening, this long after the last prompt.
MEAT_OFF_REPROMPT_WINDOW = timedelta(minutes=10)

_HISTORY_MAX_AGE = FIRE_DYING_WINDOW + timedelta(minutes=1)

DAMPER_FAULT_BIT = 512

_PROBE_LABELS = {"fd1": "Probe 1", "fd2": "Probe 2"}


def _probe_label(probe_id: str) -> str:
    """User-facing probe name - notes/phase3-wiring-brief.md 1c: never fd1/fd2."""
    return _PROBE_LABELS.get(probe_id, probe_id)


# Bump if the to_dict()/from_dict() schema changes incompatibly.
_STATE_VERSION = 1


class Phase(StrEnum):
    """Cook phase. Transitions only on explicit user actions - see notes/alerts.md."""

    IDLE = "idle"
    WARMING = "warming"
    COOKING = "cooking"
    RESTING = "resting"


class AlertLevel(StrEnum):
    """Maps to the HA companion app's iOS notification levels."""

    CRITICAL = "critical"
    TIME_SENSITIVE = "time_sensitive"
    PASSIVE = "passive"


# --- Output events -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AlertRaised:
    """A new or still-active alert. `key` is stable across raise/clear for one alert."""

    key: str
    level: AlertLevel
    message: str
    at: datetime


@dataclass(frozen=True, slots=True)
class AlertCleared:
    """An alert that was active and no longer is."""

    key: str
    message: str
    at: datetime


@dataclass(frozen=True, slots=True)
class Prompt:
    """A suggestion for the user ("meat on?"); never acted on by itself."""

    key: str
    message: str
    at: datetime


@dataclass(frozen=True, slots=True)
class ProbeEvent:
    """An informational, non-alert note about a food probe."""

    probe: str
    kind: str
    message: str
    at: datetime


@dataclass(frozen=True, slots=True)
class PhaseChanged:
    """The cook moved to a new phase."""

    phase: Phase
    at: datetime


CookEvent = AlertRaised | AlertCleared | Prompt | ProbeEvent | PhaseChanged


# --- Small helpers -------------------------------------------------------------


class _ConditionTimer:
    """Tracks how long a boolean condition has been continuously true."""

    def __init__(self) -> None:
        self._since: datetime | None = None

    def update(self, at: datetime, condition: bool) -> timedelta:  # noqa: FBT001
        """Feed the current truth value; return how long it's been continuously true."""
        if not condition:
            self._since = None
            return timedelta(0)
        if self._since is None:
            self._since = at
        return at - self._since

    def reset(self) -> None:
        self._since = None


class _History:
    """Trailing-window samples of a single numeric signal, for trend lookbacks."""

    def __init__(self, max_age: timedelta = _HISTORY_MAX_AGE) -> None:
        self._max_age = max_age
        self._samples: deque[tuple[datetime, float]] = deque()

    def add(self, at: datetime, value: float) -> None:
        self._samples.append((at, value))
        cutoff = at - self._max_age
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def max_since(self, lookback: timedelta) -> float | None:
        """Highest value within the trailing `lookback` window (partial windows OK)."""
        if not self._samples:
            return None
        cutoff = self._samples[-1][0] - lookback
        values = [v for ts, v in self._samples if ts >= cutoff]
        return max(values) if values else None

    def value_about(self, lookback: timedelta) -> float | None:
        """Oldest sample from >= `lookback` ago - None if not enough history yet."""
        if not self._samples:
            return None
        newest = self._samples[-1][0]
        cutoff = newest - lookback
        if self._samples[0][0] > cutoff:
            # Window isn't full yet - avoid a trend judgement on partial data.
            return None
        for ts, value in self._samples:
            if ts >= cutoff:
                return value
        return None  # pragma: no cover - unreachable, the loop above always matches

    def reset(self) -> None:
        self._samples.clear()


@dataclass
class _ProbeState:
    """Per-food-probe tracking (fd1 / fd2)."""

    history: _History = field(default_factory=lambda: _History(PROBE_MOVED_WINDOW * 4))
    has_had_valid_reading: bool = False
    invalid_since: datetime | None = None
    lost_active: bool = False
    band_entry_at: datetime | None = None
    frozen_center_fired: bool = False
    last_value: int | None = None
    """Latest reading (None included), for re-evaluating alerts between polls -
    e.g. when `set_driving_probe`/`set_target` are called from a service, not a
    status update."""

    def reset_for_new_cook(self) -> None:
        self.history.reset()
        self.has_had_valid_reading = False
        self.invalid_since = None
        self.lost_active = False
        self.band_entry_at = None
        self.frozen_center_fired = False
        self.last_value = None


_PIT_ALERT_ATTRS = (
    "not_controlling",
    "damper_fault",
    "pit_probe_lost",
    "pit_too_hot",
    "pit_too_cold",
    "fire_dying",
)


class CookManager:
    """
    One cook session's phase and alert state, for one Smobot.

    Feed it a timestamped stream of `SmobotStatus` readings (`process_status`) or
    poll failures (`process_poll_failure`), plus explicit user actions. It returns
    the events that happened as a result - never a current snapshot, so callers
    (an HA integration) can turn each event into a notification, a fired HA event,
    or a log line without re-deriving what's new.
    """

    def __init__(self, *, offline_window: timedelta = OFFLINE_WINDOW) -> None:
        """Start idle, with no cook in progress."""
        self._offline_window = offline_window
        self._phase = Phase.IDLE

        # Cook session metadata
        self._meat: str | None = None
        self._weight_lb: float | None = None
        self._piece_count: int = 1
        self._driving_probe: str = "fd1"
        self._target_f: int | None = None
        self._rest_dropping_threshold_f = DEFAULT_REST_DROPPING_THRESHOLD_F
        self._manual_mode = False
        self._meat_on_prompted = False
        self._last_meat_off_prompt_at: datetime | None = None

        # Device connectivity (persists across cooks)
        self._last_success: datetime | None = None
        self._offline_active = False

        # Pit trend / suppression state
        self._grl_history = _History()
        self._last_setpoint: int | None = None
        self._setpoint_rebaseline_since: datetime | None = None
        self._startup_settled = False
        self._lid_suppression_active = False
        self._lid_trough: float | None = None
        self._lid_last_new_low: datetime | None = None

        # Alert condition timers / active flags
        self._not_controlling_timer = _ConditionTimer()
        self._not_controlling_active = False
        self._damper_fault_timer = _ConditionTimer()
        self._damper_fault_active = False
        self._pit_probe_lost_timer = _ConditionTimer()
        self._pit_probe_lost_active = False
        self._pit_too_hot_timer = _ConditionTimer()
        self._pit_too_hot_active = False
        self._pit_too_cold_timer = _ConditionTimer()
        self._pit_too_cold_active = False
        self._fire_dying_timer = _ConditionTimer()
        self._fire_dying_active = False
        self._fire_dying_low: float | None = None
        self._food_approaching_active = False
        self._food_done_active = False
        self._rest_dropping_timer = _ConditionTimer()
        self._rest_dropping_active = False

        self._probes: dict[str, _ProbeState] = {
            "fd1": _ProbeState(),
            "fd2": _ProbeState(),
        }

    # --- Read-only state for callers (entities, diagnostics, tests) ------------

    @property
    def phase(self) -> Phase:
        """The current cook phase."""
        return self._phase

    @property
    def active_alerts(self) -> frozenset[str]:
        """Keys of every alert currently active - for the "Alert active" sensor."""
        keys = [name for name in _PIT_ALERT_ATTRS if getattr(self, f"_{name}_active")]
        if self._food_approaching_active:
            keys.append("food_approaching")
        if self._food_done_active:
            keys.append("food_done")
        if self._rest_dropping_active:
            keys.append("rest_dropping")
        if self._offline_active:
            keys.append("offline")
        keys.extend(
            f"food_probe_lost_{probe_id}"
            for probe_id, probe in self._probes.items()
            if probe.lost_active
        )
        return frozenset(keys)

    # --- User actions ------------------------------------------------------------

    def start_cook(  # noqa: PLR0913 - mirrors the smobot.start_cook service's own fields
        self,
        at: datetime,
        *,
        meat: str,
        target_f: int,
        weight_lb: float | None = None,
        piece_count: int = 1,
        driving_probe: str = "fd1",
        rest_dropping_threshold_f: int = DEFAULT_REST_DROPPING_THRESHOLD_F,
    ) -> list[CookEvent]:
        """Begin a new cook. Callers should `end_cook` an existing one first."""
        self._reset_for_new_cook()
        self._meat = meat
        self._weight_lb = weight_lb
        self._piece_count = piece_count
        self._driving_probe = driving_probe
        self._target_f = target_f
        self._rest_dropping_threshold_f = rest_dropping_threshold_f
        self._phase = Phase.WARMING
        return [PhaseChanged(Phase.WARMING, at)]

    def meat_on(self, at: datetime) -> list[CookEvent]:
        """Meat went on the grill. No-op if not currently warming."""
        if self._phase is not Phase.WARMING:
            return []
        self._phase = Phase.COOKING
        return [PhaseChanged(Phase.COOKING, at)]

    def meat_off(self, at: datetime) -> list[CookEvent]:
        """Meat came off the grill, entering rest. No-op if not currently cooking."""
        if self._phase is not Phase.COOKING:
            return []
        self._phase = Phase.RESTING
        events = self._clear_pit_alerts(at, reason="meat off")
        events.append(PhaseChanged(Phase.RESTING, at))
        return events

    def end_cook(self, at: datetime) -> list[CookEvent]:
        """End the session entirely. Safe to call from any phase, including idle."""
        if self._phase is Phase.IDLE:
            return []
        events = self._clear_all_active_alerts(at, reason="cook ended")
        events.append(PhaseChanged(Phase.IDLE, at))
        self._reset_for_new_cook()
        self._phase = Phase.IDLE
        return events

    def manual_mode(self, at: datetime) -> list[CookEvent]:
        """Record that the user switched to manual - stop expecting auto control."""
        self._manual_mode = True
        events: list[CookEvent] = []
        if self._not_controlling_active:
            self._not_controlling_active = False
            self._not_controlling_timer.reset()
            events.append(
                AlertCleared("not_controlling", "Switched to manual mode.", at)
            )
        if self._fire_dying_active:
            self._fire_dying_active = False
            self._fire_dying_timer.reset()
            events.append(AlertCleared("fire_dying", "Switched to manual mode.", at))
        return events

    def add_note(self, at: datetime, text: str) -> list[CookEvent]:  # noqa: ARG002
        """Free-text or wrap/spritz note. Storage is the integration layer's job."""
        return []

    # --- Device readings -----------------------------------------------------

    def process_poll_failure(self, at: datetime) -> list[CookEvent]:
        """Record a failed poll - no status, but it still counts toward offline."""
        return self._on_contact(at, success=False)

    def process_status(self, at: datetime, status: SmobotStatus) -> list[CookEvent]:
        """Process a successful reading. Returns every event it produced, in order."""
        events = self._on_contact(at, success=True)

        if self._phase is Phase.IDLE:
            return events

        if status.controlling:
            self._manual_mode = False

        new_lid_opening = False
        if status.grill_f is not None:
            self._grl_history.add(at, status.grill_f)
            new_lid_opening = self._update_lid_suppression(at, status.grill_f)
            if not self._startup_settled and status.setpoint_f is not None:
                startup_gap = abs(status.grill_f - status.setpoint_f)
                if startup_gap <= STARTUP_BAND_F:
                    self._startup_settled = True
        self._update_setpoint_rebaseline(at, status.setpoint_f)

        if new_lid_opening:
            events.extend(self._eval_prompts(at, status))

        if self._phase in (Phase.WARMING, Phase.COOKING):
            events.extend(self._eval_not_controlling(at, status))
            events.extend(self._eval_damper_fault(at, status))
            events.extend(self._eval_pit_probe_lost(at, status))
            events.extend(self._eval_pit_temperature_alerts(at, status))

        if self._phase is Phase.COOKING:
            # Probe lost/moved/frozen-center notes stop once resting: "Food probes
            # keep logging; only 'Rest dropping' applies" (notes/alerts.md). Probes
            # routinely go to 999 as they're pulled at meat-off; that's not a fault.
            events.extend(self._eval_probe(at, status, "fd1"))
            events.extend(self._eval_probe(at, status, "fd2"))
            events.extend(self._eval_food_approaching_done(at, status))
        elif self._phase is Phase.RESTING:
            events.extend(self._eval_rest_dropping(at, status))

        return events

    # --- Connectivity --------------------------------------------------------

    def _on_contact(self, at: datetime, *, success: bool) -> list[CookEvent]:
        if self._last_success is None:
            self._last_success = at
        if success:
            events: list[CookEvent] = []
            if self._offline_active:
                self._offline_active = False
                events.append(AlertCleared("offline", "Smobot is back online.", at))
            self._last_success = at
            return events

        elapsed = at - self._last_success
        if not self._offline_active and elapsed >= self._offline_window:
            self._offline_active = True
            level = (
                AlertLevel.PASSIVE if self._phase is Phase.IDLE else AlertLevel.CRITICAL
            )
            return [
                AlertRaised(
                    "offline", level, "Smobot has not responded in over 90 seconds.", at
                )
            ]
        return []

    # --- Shared pit-trend bookkeeping -----------------------------------------

    def _update_lid_suppression(self, at: datetime, grl: float) -> bool:
        """
        Update our own rate-of-drop lid detection; return True on a new opening.

        Primary signal, not the device's `ld` flag - see notes/alerts.md. Suppresses
        pit too hot/cold and fire dying until the pit stops setting new lows for
        LID_RECOVERY_WINDOW, which is treated as "recovered enough" rather than a
        literal uninterrupted rise (steady-state readings flicker by a degree or two).
        """
        recent_max = self._grl_history.max_since(LID_DROP_WINDOW)
        dropped = recent_max is not None and (recent_max - grl) >= LID_DROP_DELTA_F

        if dropped and not self._lid_suppression_active:
            self._lid_suppression_active = True
            self._lid_trough = grl
            self._lid_last_new_low = at
            return True

        if self._lid_suppression_active:
            if self._lid_trough is None or grl < self._lid_trough:
                # Strictly lower only - a reading that just *ties* the trough (e.g. a
                # perfectly flat stretch at the bottom) must not keep resetting the
                # recovery clock, or suppression would never lift.
                self._lid_trough = grl
                self._lid_last_new_low = at
            elif (
                self._lid_last_new_low is not None
                and (at - self._lid_last_new_low) >= LID_RECOVERY_WINDOW
            ):
                self._lid_suppression_active = False
                self._lid_trough = None
                self._lid_last_new_low = None
        return False

    def _update_setpoint_rebaseline(self, at: datetime, setpoint_f: int | None) -> None:
        if setpoint_f is None:
            return
        if self._last_setpoint is not None and setpoint_f != self._last_setpoint:
            self._setpoint_rebaseline_since = at
        self._last_setpoint = setpoint_f

    def _setpoint_rebaseline_active(self, at: datetime) -> bool:
        return (
            self._setpoint_rebaseline_since is not None
            and (at - self._setpoint_rebaseline_since) < SETPOINT_REBASELINE_WINDOW
        )

    def _eval_prompts(self, at: datetime, status: SmobotStatus) -> list[CookEvent]:
        events: list[CookEvent] = []
        if (
            self._phase is Phase.WARMING
            and self._startup_settled
            and not self._meat_on_prompted
        ):
            self._meat_on_prompted = True
            events.append(
                Prompt("meat_on", "The pit has settled at set point - meat on?", at)
            )
        elif self._phase is Phase.COOKING and (
            self._last_meat_off_prompt_at is None
            or (at - self._last_meat_off_prompt_at) >= MEAT_OFF_REPROMPT_WINDOW
        ):
            value = status.food1_f if self._driving_probe == "fd1" else status.food2_f
            if (
                self._target_f is not None
                and value is not None
                and value >= self._target_f - FOOD_APPROACHING_DELTA_F
            ):
                self._last_meat_off_prompt_at = at
                label = _probe_label(self._driving_probe)
                events.append(
                    Prompt("meat_off", f"{label} is near target - meat off?", at)
                )
        return events

    # --- Pit / device-health alerts --------------------------------------------

    def _eval_not_controlling(
        self, at: datetime, status: SmobotStatus
    ) -> list[CookEvent]:
        suppressed = (
            self._manual_mode
            or self._damper_fault_active
            or self._pit_probe_lost_active
        )
        condition = (not status.controlling) and not suppressed
        elapsed = self._not_controlling_timer.update(at, condition)
        if not self._not_controlling_active and elapsed >= NOT_CONTROLLING_DURATION:
            self._not_controlling_active = True
            looks_restarted = status.damper_pct is None and status.flg == 0
            message = (
                "Smobot appears to have restarted and isn't controlling the fire."
                if looks_restarted
                else "Smobot isn't actively controlling the damper."
            )
            return [AlertRaised("not_controlling", AlertLevel.CRITICAL, message, at)]
        if self._not_controlling_active and status.controlling:
            self._not_controlling_active = False
            self._not_controlling_timer.reset()
            return [AlertCleared("not_controlling", "Smobot is controlling again.", at)]
        return []

    def _eval_damper_fault(self, at: datetime, status: SmobotStatus) -> list[CookEvent]:
        elapsed = self._damper_fault_timer.update(at, status.damper_fault)
        if not self._damper_fault_active and elapsed >= DAMPER_FAULT_DURATION:
            self._damper_fault_active = True
            return [
                AlertRaised(
                    "damper_fault",
                    AlertLevel.CRITICAL,
                    "Damper fault - the controller has stopped driving the damper.",
                    at,
                )
            ]
        if self._damper_fault_active and not status.damper_fault:
            self._damper_fault_active = False
            self._damper_fault_timer.reset()
            return [AlertCleared("damper_fault", "Damper fault cleared.", at)]
        return []

    def _eval_pit_probe_lost(
        self, at: datetime, status: SmobotStatus
    ) -> list[CookEvent]:
        elapsed = self._pit_probe_lost_timer.update(at, status.grill_f is None)
        if not self._pit_probe_lost_active and elapsed >= PIT_PROBE_LOST_DURATION:
            self._pit_probe_lost_active = True
            return [
                AlertRaised(
                    "pit_probe_lost", AlertLevel.CRITICAL, "Pit probe reading lost.", at
                )
            ]
        if self._pit_probe_lost_active and status.grill_f is not None:
            self._pit_probe_lost_active = False
            self._pit_probe_lost_timer.reset()
            return [AlertCleared("pit_probe_lost", "Pit probe reading restored.", at)]
        return []

    def _eval_pit_temperature_alerts(
        self, at: datetime, status: SmobotStatus
    ) -> list[CookEvent]:
        if status.grill_f is None or status.setpoint_f is None:
            return []
        events: list[CookEvent] = []
        grl, setpoint = status.grill_f, status.setpoint_f
        # Not spelled out per-alert in notes/alerts.md (which only names "not
        # controlling" as suppressed by a more specific fault), but the same
        # reasoning applies here: once a device-health fault already explains why
        # the pit isn't being regulated, a pit-temperature-trend alert on top is
        # redundant noise pointing at the same root cause.
        device_fault_active = (
            self._not_controlling_active
            or self._damper_fault_active
            or self._pit_probe_lost_active
        )
        suppressed = (
            self._lid_suppression_active
            or self._setpoint_rebaseline_active(at)
            or device_fault_active
        )

        hot_condition = (
            self._startup_settled
            and not suppressed
            and grl > setpoint + PIT_TOO_HOT_DELTA_F
        )
        elapsed = self._pit_too_hot_timer.update(at, hot_condition)
        if not self._pit_too_hot_active and elapsed >= PIT_TOO_HOT_DURATION:
            self._pit_too_hot_active = True
            events.append(
                AlertRaised(
                    "pit_too_hot",
                    AlertLevel.CRITICAL,
                    f"Pit is running hot: {grl}°F (set {setpoint}°F).",
                    at,
                )
            )
        elif self._pit_too_hot_active and grl < setpoint + PIT_TOO_HOT_CLEAR_DELTA_F:
            self._pit_too_hot_active = False
            self._pit_too_hot_timer.reset()
            events.append(
                AlertCleared("pit_too_hot", "Pit temperature back in range.", at)
            )

        gain = self._grl_history.value_about(NOT_RISING_WINDOW)
        not_rising = gain is not None and grl <= gain
        cold_condition = (
            self._startup_settled
            and not suppressed
            and grl < setpoint - PIT_TOO_COLD_DELTA_F
            and not_rising
        )
        elapsed = self._pit_too_cold_timer.update(at, cold_condition)
        if not self._pit_too_cold_active and elapsed >= PIT_TOO_COLD_DURATION:
            self._pit_too_cold_active = True
            events.append(
                AlertRaised(
                    "pit_too_cold",
                    AlertLevel.TIME_SENSITIVE,
                    f"Pit is running cold: {grl}°F (set {setpoint}°F).",
                    at,
                )
            )
        elif self._pit_too_cold_active and grl > setpoint - PIT_TOO_COLD_CLEAR_DELTA_F:
            self._pit_too_cold_active = False
            self._pit_too_cold_timer.reset()
            events.append(
                AlertCleared("pit_too_cold", "Pit temperature back in range.", at)
            )

        trend = self._grl_history.value_about(FIRE_DYING_WINDOW)
        falling = trend is not None and grl < trend
        dying_condition = (
            self._startup_settled
            and not suppressed
            and status.controlling
            and status.damper_pct is not None
            and status.damper_pct >= FIRE_DYING_DAMPER_PCT
            and falling
        )
        elapsed = self._fire_dying_timer.update(at, dying_condition)
        if not self._fire_dying_active and elapsed >= FIRE_DYING_CONFIRM:
            self._fire_dying_active = True
            self._fire_dying_low = grl
            events.append(
                AlertRaised(
                    "fire_dying",
                    AlertLevel.CRITICAL,
                    f"Fire may be dying: pit falling at {grl}°F with the damper near "
                    "fully open.",
                    at,
                )
            )
        elif self._fire_dying_active:
            if self._fire_dying_low is None or grl < self._fire_dying_low:
                self._fire_dying_low = grl
            # 1b: clearing as soon as a single reading isn't lower than 10 minutes
            # ago let 1°F of drift on a cold grill repeatedly clear and re-raise
            # this. Only a real recovery - back near set point, or well above the
            # lowest point since the alert - clears it now.
            recovered = (
                grl > setpoint - FIRE_DYING_CLEAR_ABOVE_SETPOINT_DELTA_F
                or grl >= self._fire_dying_low + FIRE_DYING_CLEAR_RECOVERY_DELTA_F
            )
            if recovered:
                self._fire_dying_active = False
                self._fire_dying_timer.reset()
                self._fire_dying_low = None
                events.append(AlertCleared("fire_dying", "Pit is rising again.", at))

        return events

    # --- Food probes -----------------------------------------------------------

    def _eval_probe(
        self, at: datetime, status: SmobotStatus, probe_id: str
    ) -> list[CookEvent]:
        probe = self._probes[probe_id]
        value = status.food1_f if probe_id == "fd1" else status.food2_f
        probe.last_value = value

        moved_events, moved = self._eval_probe_moved(at, probe, probe_id, value)
        events = [
            *moved_events,
            *self._eval_probe_lost(at, probe, probe_id, value, moved=moved),
        ]

        if value is not None:
            probe.has_had_valid_reading = True
            if self._phase is Phase.COOKING:
                events.extend(
                    self._eval_probe_frozen_center(at, probe, probe_id, value)
                )

        return events

    def _eval_probe_moved(
        self, at: datetime, probe: _ProbeState, probe_id: str, value: int | None
    ) -> tuple[list[CookEvent], bool]:
        """Detect a sharp drop in a valid reading - likely moved to another piece."""
        if value is None:
            return [], False
        recent_max = probe.history.max_since(PROBE_MOVED_WINDOW)
        probe.history.add(at, value)
        if not (
            probe.has_had_valid_reading
            and recent_max is not None
            and (recent_max - value) >= PROBE_MOVED_DELTA_F
        ):
            return [], False

        msg = (
            f"{_probe_label(probe_id)} dropped sharply - likely moved to another piece."
        )
        if probe_id == self._driving_probe:
            self._food_approaching_active = False
            self._food_done_active = False
        probe.band_entry_at = None
        return [ProbeEvent(probe_id, "moved", msg, at)], True

    def _eval_probe_lost(
        self,
        at: datetime,
        probe: _ProbeState,
        probe_id: str,
        value: int | None,
        *,
        moved: bool,
    ) -> list[CookEvent]:
        if value is None:
            if probe.invalid_since is None:
                probe.invalid_since = at
            elif probe.has_had_valid_reading and not probe.lost_active:
                elapsed = at - probe.invalid_since
                if elapsed >= FOOD_PROBE_LOST_DURATION:
                    probe.lost_active = True
                    msg = f"{_probe_label(probe_id)} reading lost."
                    return [
                        AlertRaised(
                            f"food_probe_lost_{probe_id}",
                            AlertLevel.TIME_SENSITIVE,
                            msg,
                            at,
                        )
                    ]
            return []

        if probe.invalid_since is None:
            return []
        gap = at - probe.invalid_since
        probe.invalid_since = None
        if probe.lost_active:
            probe.lost_active = False
            msg = f"{_probe_label(probe_id)} reading restored."
            return [AlertCleared(f"food_probe_lost_{probe_id}", msg, at)]
        if probe.has_had_valid_reading and gap < FOOD_PROBE_LOST_DURATION and not moved:
            label = _probe_label(probe_id)
            return [
                ProbeEvent(
                    probe_id, "reseated", f"{label} briefly lost and recovered.", at
                )
            ]
        return []

    def _eval_probe_frozen_center(
        self, at: datetime, probe: _ProbeState, probe_id: str, value: int
    ) -> list[CookEvent]:
        if not (FROZEN_CENTER_LOW_F <= value <= FROZEN_CENTER_HIGH_F):
            probe.band_entry_at = None
            return []
        if probe.band_entry_at is None:
            probe.band_entry_at = at
            return []
        if (
            probe.frozen_center_fired
            or (at - probe.band_entry_at) < FROZEN_CENTER_DURATION
        ):
            return []
        probe.frozen_center_fired = True
        label = _probe_label(probe_id)
        msg = f"{label} suggests the center may still be frozen - expect a longer cook."
        return [ProbeEvent(probe_id, "frozen_center", msg, at)]

    def _eval_food_approaching_done(
        self, at: datetime, status: SmobotStatus
    ) -> list[CookEvent]:
        value = status.food1_f if self._driving_probe == "fd1" else status.food2_f
        return self._eval_food_approaching_done_value(at, value)

    def _eval_food_approaching_done_value(
        self, at: datetime, value: int | None
    ) -> list[CookEvent]:
        """Shared by the per-reading eval and `set_driving_probe`/`set_target`."""
        if self._target_f is None or value is None:
            return []
        events: list[CookEvent] = []
        target = self._target_f
        label = _probe_label(self._driving_probe)

        if not self._food_done_active and value >= target:
            self._food_done_active = True
            self._food_approaching_active = True
            # notes/phase3-wiring-brief.md 1c: temperature alone doesn't prove the
            # meat is done (the brisket flat still resisted the probe at 195°F).
            msg = f"{label} reached {target}°F. Check for tenderness."
            events.append(AlertRaised("food_done", AlertLevel.CRITICAL, msg, at))
        elif self._food_done_active and value < target - FOOD_DONE_CLEAR_DELTA_F:
            self._food_done_active = False
            events.append(
                AlertCleared("food_done", f"{label} dropped back below target.", at)
            )

        if (
            not self._food_approaching_active
            and value >= target - FOOD_APPROACHING_DELTA_F
        ):
            self._food_approaching_active = True
            msg = f"{label} approaching target: {value}°F."
            events.append(
                AlertRaised("food_approaching", AlertLevel.TIME_SENSITIVE, msg, at)
            )
        elif (
            self._food_approaching_active
            and not self._food_done_active
            and value < target - FOOD_APPROACHING_CLEAR_DELTA_F
        ):
            self._food_approaching_active = False
            events.append(
                AlertCleared("food_approaching", f"{label} moved away from target.", at)
            )

        return events

    def set_driving_probe(self, at: datetime, probe: str) -> list[CookEvent]:
        """Change which probe drives "approaching"/"done" - e.g. moved at a wrap."""
        if probe not in self._probes:
            msg = f"unknown probe {probe!r}"
            raise ValueError(msg)
        if probe == self._driving_probe:
            return []
        self._driving_probe = probe
        return self._reevaluate_food_alerts(at)

    def set_target(self, at: datetime, target_f: int) -> list[CookEvent]:
        """Change the driving probe's target temperature mid-cook."""
        if target_f == self._target_f:
            return []
        self._target_f = target_f
        return self._reevaluate_food_alerts(at)

    def _reevaluate_food_alerts(self, at: datetime) -> list[CookEvent]:
        """Clear approaching/done if stale, and allow a fresh alert for the change."""
        if self._phase is not Phase.COOKING:
            return []
        was_approaching = self._food_approaching_active
        was_done = self._food_done_active
        self._food_approaching_active = False
        self._food_done_active = False

        value = self._probes[self._driving_probe].last_value
        new_events = self._eval_food_approaching_done_value(at, value)
        raised = {e.key for e in new_events if isinstance(e, AlertRaised)}

        events: list[CookEvent] = []
        if was_done and "food_done" not in raised:
            events.append(
                AlertCleared("food_done", "No longer at target after the change.", at)
            )
        if was_approaching and "food_approaching" not in raised:
            events.append(
                AlertCleared(
                    "food_approaching", "No longer near target after the change.", at
                )
            )
        events.extend(new_events)
        return events

    def _eval_rest_dropping(
        self, at: datetime, status: SmobotStatus
    ) -> list[CookEvent]:
        if self._rest_dropping_active:
            return []
        values = [v for v in (status.food1_f, status.food2_f) if v is not None]
        # A probe reads a brief string of falling values as it's physically pulled out
        # of the meat (into room-temperature air) right at meat-off - a short debounce
        # tells that apart from a real, sustained drop over an actual multi-hour rest.
        condition = bool(values) and min(values) < self._rest_dropping_threshold_f
        elapsed = self._rest_dropping_timer.update(at, condition)
        if elapsed >= REST_DROPPING_DURATION:
            self._rest_dropping_active = True
            threshold = self._rest_dropping_threshold_f
            msg = f"Resting meat has dropped below {threshold}°F."
            return [AlertRaised("rest_dropping", AlertLevel.TIME_SENSITIVE, msg, at)]
        return []

    # --- Cleanup on phase exit ---------------------------------------------------

    def _clear_pit_alerts(self, at: datetime, *, reason: str) -> list[CookEvent]:
        events: list[CookEvent] = []
        for name in _PIT_ALERT_ATTRS:
            if getattr(self, f"_{name}_active"):
                setattr(self, f"_{name}_active", False)
                getattr(self, f"_{name}_timer").reset()
                if name == "fire_dying":
                    self._fire_dying_low = None
                events.append(AlertCleared(name, f"Cleared: {reason}.", at))
        return events

    def _clear_all_active_alerts(self, at: datetime, *, reason: str) -> list[CookEvent]:
        events = self._clear_pit_alerts(at, reason=reason)
        if self._food_approaching_active:
            self._food_approaching_active = False
            events.append(AlertCleared("food_approaching", f"Cleared: {reason}.", at))
        if self._food_done_active:
            self._food_done_active = False
            events.append(AlertCleared("food_done", f"Cleared: {reason}.", at))
        if self._rest_dropping_active:
            self._rest_dropping_active = False
            events.append(AlertCleared("rest_dropping", f"Cleared: {reason}.", at))
        for probe_id, probe in self._probes.items():
            if probe.lost_active:
                probe.lost_active = False
                events.append(
                    AlertCleared(
                        f"food_probe_lost_{probe_id}", f"Cleared: {reason}.", at
                    )
                )
        return events

    def _reset_for_new_cook(self) -> None:
        self._meat = None
        self._weight_lb = None
        self._piece_count = 1
        self._driving_probe = "fd1"
        self._target_f = None
        self._rest_dropping_threshold_f = DEFAULT_REST_DROPPING_THRESHOLD_F
        self._manual_mode = False
        self._meat_on_prompted = False
        self._last_meat_off_prompt_at = None

        self._grl_history.reset()
        self._last_setpoint = None
        self._setpoint_rebaseline_since = None
        self._startup_settled = False
        self._lid_suppression_active = False
        self._lid_trough = None
        self._lid_last_new_low = None

        for name in _PIT_ALERT_ATTRS:
            setattr(self, f"_{name}_active", False)
            getattr(self, f"_{name}_timer").reset()
        self._fire_dying_low = None
        self._food_approaching_active = False
        self._food_done_active = False
        self._rest_dropping_timer.reset()
        self._rest_dropping_active = False

        for probe in self._probes.values():
            probe.reset_for_new_cook()

    # --- Save and restore --------------------------------------------------------
    #
    # Timers and trend history (poll-to-poll windows like the lid or set-point-change
    # suppression, and the grl/probe trailing history) are deliberately NOT saved -
    # they start empty and rebuild from the next few readings. What *is* saved is
    # everything a restart could otherwise get wrong in a way that matters:
    # `startup_settled` (without it, a pit that's already cold after a restart would
    # never raise pit-too-cold/too-hot), which alerts are already active (so a
    # restart doesn't re-send a notification for something the user already knows
    # about), and `fire_dying`'s low-water-mark (so its new recovery check in 1b has
    # something to compare against). `offline` is deliberately excluded - restoring
    # `_last_success` is enough; the first contact after restore recomputes it.

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe snapshot, for HA's `Store`."""
        return {
            "version": _STATE_VERSION,
            "phase": self._phase.value,
            "meat": self._meat,
            "weight_lb": self._weight_lb,
            "piece_count": self._piece_count,
            "driving_probe": self._driving_probe,
            "target_f": self._target_f,
            "rest_dropping_threshold_f": self._rest_dropping_threshold_f,
            "manual_mode": self._manual_mode,
            "meat_on_prompted": self._meat_on_prompted,
            "last_meat_off_prompt_at": _to_iso(self._last_meat_off_prompt_at),
            "startup_settled": self._startup_settled,
            "last_success": _to_iso(self._last_success),
            "fire_dying_low_f": self._fire_dying_low,
            "active_alerts": sorted(self.active_alerts - {"offline"}),
        }

    @classmethod
    def from_dict(
        cls, data: dict[str, Any], *, offline_window: timedelta = OFFLINE_WINDOW
    ) -> CookManager:
        """
        Restore a saved session; fall back to a fresh, idle manager on any problem.

        Bad or unknown data must never stop the integration from loading.
        """
        try:
            return cls._from_dict_unsafe(data, offline_window=offline_window)
        except Exception:
            _LOGGER.warning(
                "Could not restore the saved Smobot cook session; starting idle",
                exc_info=True,
            )
            return cls(offline_window=offline_window)

    @classmethod
    def _from_dict_unsafe(
        cls, data: dict[str, Any], *, offline_window: timedelta
    ) -> CookManager:
        mgr = cls(offline_window=offline_window)
        mgr._phase = Phase(data["phase"])
        mgr._meat = data.get("meat")
        weight_lb = data.get("weight_lb")
        mgr._weight_lb = float(weight_lb) if weight_lb is not None else None
        mgr._piece_count = int(data.get("piece_count", 1))

        driving_probe = data.get("driving_probe", "fd1")
        if driving_probe not in mgr._probes:
            msg = f"bad driving_probe {driving_probe!r}"
            raise ValueError(msg)
        mgr._driving_probe = driving_probe

        target_f = data.get("target_f")
        mgr._target_f = int(target_f) if target_f is not None else None
        mgr._rest_dropping_threshold_f = int(
            data.get("rest_dropping_threshold_f", DEFAULT_REST_DROPPING_THRESHOLD_F)
        )
        mgr._manual_mode = bool(data.get("manual_mode", False))
        mgr._meat_on_prompted = bool(data.get("meat_on_prompted", False))
        mgr._last_meat_off_prompt_at = _from_iso(data.get("last_meat_off_prompt_at"))
        mgr._startup_settled = bool(data.get("startup_settled", False))
        mgr._last_success = _from_iso(data.get("last_success"))
        fire_dying_low = data.get("fire_dying_low_f")
        mgr._fire_dying_low = (
            float(fire_dying_low) if fire_dying_low is not None else None
        )
        mgr._restore_active_alerts(data.get("active_alerts", []))
        return mgr

    def _restore_active_alerts(self, keys: list[str]) -> None:
        active = set(keys)
        for name in _PIT_ALERT_ATTRS:
            setattr(self, f"_{name}_active", name in active)
        self._food_approaching_active = "food_approaching" in active
        self._food_done_active = "food_done" in active
        self._rest_dropping_active = "rest_dropping" in active
        for probe_id, probe in self._probes.items():
            probe.lost_active = f"food_probe_lost_{probe_id}" in active
            if probe.lost_active:
                probe.has_had_valid_reading = True


def _to_iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _from_iso(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None
