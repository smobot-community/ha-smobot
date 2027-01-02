"""
Unit tests for cook_manager's alert rules: thresholds, hysteresis, and re-arm.

Each rule is tested against notes/alerts.md in isolation with synthetic data; the two
real cook logs are replayed end-to-end in test_cook_manager_replay.py.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.smobot.cook_manager import (
    AlertCleared,
    AlertLevel,
    AlertRaised,
    CookManager,
    Phase,
    PhaseChanged,
    ProbeEvent,
    Prompt,
)

from .conftest import make_status

T0 = datetime(2027, 1, 1, tzinfo=UTC)
STEP = timedelta(seconds=5)


def run(
    mgr: CookManager, start: datetime, duration: timedelta, **overrides: object
) -> list:
    """Feed identical readings every STEP for `duration`; return all events, in order."""
    events: list = []
    t = start
    end = start + duration
    while t <= end:
        events.extend(mgr.process_status(t, make_status(**overrides)))
        t += STEP
    return events


def started(
    target_f: int = 195, driving_probe: str = "fd1"
) -> tuple[CookManager, datetime]:
    """A cook in COOKING phase, pit already settled at set point."""
    mgr = CookManager()
    mgr.start_cook(T0, meat="test", target_f=target_f, driving_probe=driving_probe)
    mgr.meat_on(T0)
    # Settle startup: one reading at set point before any alert-relevant data.
    mgr.process_status(T0, make_status(grl=225, set=225))
    return mgr, T0


def alerts_raised(events: list, key: str) -> list[AlertRaised]:
    return [e for e in events if isinstance(e, AlertRaised) and e.key == key]


def alerts_cleared(events: list, key: str) -> list[AlertCleared]:
    return [e for e in events if isinstance(e, AlertCleared) and e.key == key]


# --- Phases ------------------------------------------------------------------


def test_phases_only_change_on_explicit_actions() -> None:
    mgr = CookManager()
    assert mgr.phase is Phase.IDLE

    events = mgr.start_cook(T0, meat="ribs", target_f=195)
    assert events == [PhaseChanged(Phase.WARMING, T0)]
    assert mgr.phase is Phase.WARMING

    events = mgr.meat_on(T0 + STEP)
    assert events == [PhaseChanged(Phase.COOKING, T0 + STEP)]

    events = mgr.meat_off(T0 + STEP * 2)
    assert events == [PhaseChanged(Phase.RESTING, T0 + STEP * 2)]

    events = mgr.end_cook(T0 + STEP * 3)
    assert PhaseChanged(Phase.IDLE, T0 + STEP * 3) in events
    assert mgr.phase is Phase.IDLE


def test_meat_on_is_a_noop_outside_warming() -> None:
    mgr = CookManager()
    assert mgr.meat_on(T0) == []
    assert mgr.phase is Phase.IDLE


def test_meat_off_is_a_noop_outside_cooking() -> None:
    mgr = CookManager()
    mgr.start_cook(T0, meat="ribs", target_f=195)
    assert mgr.meat_off(T0) == []
    assert mgr.phase is Phase.WARMING


# --- Smobot offline ------------------------------------------------------------


def test_offline_fires_after_90s_and_clears_on_recovery() -> None:
    mgr = CookManager()
    mgr.start_cook(T0, meat="ribs", target_f=195)
    mgr.meat_on(T0)
    mgr.process_status(T0, make_status())  # establish a last-success baseline

    events = mgr.process_poll_failure(T0 + timedelta(seconds=89))
    assert alerts_raised(events, "offline") == []

    events = mgr.process_poll_failure(T0 + timedelta(seconds=91))
    raised = alerts_raised(events, "offline")
    assert len(raised) == 1
    assert raised[0].level is AlertLevel.CRITICAL

    events = mgr.process_status(T0 + timedelta(seconds=96), make_status())
    assert len(alerts_cleared(events, "offline")) == 1


def test_offline_is_passive_outside_a_cook() -> None:
    mgr = CookManager()
    mgr.process_poll_failure(T0)  # establish a last-contact baseline
    events = mgr.process_poll_failure(T0 + timedelta(seconds=91))
    raised = alerts_raised(events, "offline")
    assert len(raised) == 1
    assert raised[0].level is AlertLevel.PASSIVE


def test_isolated_single_failures_never_trigger_offline() -> None:
    """Matches the real logs: isolated failures, never two in a row, never 90s."""
    mgr = CookManager()
    mgr.start_cook(T0, meat="ribs", target_f=195)
    mgr.meat_on(T0)
    t = T0
    all_events: list = []
    for _ in range(20):
        all_events.extend(mgr.process_status(t, make_status()))
        t += timedelta(seconds=5)
        all_events.extend(mgr.process_poll_failure(t))  # one isolated failure
        t += timedelta(seconds=5)
    assert alerts_raised(all_events, "offline") == []


# --- Smobot not controlling ----------------------------------------------------


def test_not_controlling_fires_after_60s() -> None:
    mgr, t0 = started()
    events = run(mgr, t0 + STEP, timedelta(seconds=55), ds=0, grl=225, set=225)
    assert alerts_raised(events, "not_controlling") == []
    events = run(
        mgr, t0 + timedelta(seconds=65), timedelta(seconds=5), ds=0, grl=225, set=225
    )
    assert len(alerts_raised(events, "not_controlling")) == 1


def test_not_controlling_clears_when_auto_resumes() -> None:
    mgr, t0 = started()
    run(mgr, t0, timedelta(seconds=65), ds=0, grl=225, set=225)
    events = mgr.process_status(
        t0 + timedelta(seconds=70), make_status(ds=1, grl=225, set=225)
    )
    assert len(alerts_cleared(events, "not_controlling")) == 1


def test_not_controlling_message_mentions_restart_after_reboot() -> None:
    mgr, t0 = started()
    events = run(
        mgr,
        t0,
        timedelta(seconds=65),
        ds=0,
        dpr=999,
        err=999,
        p=999,
        i=999,
        d=999,
        flg=0,
    )
    raised = alerts_raised(events, "not_controlling")
    assert len(raised) == 1
    assert "restart" in raised[0].message.lower()


def test_not_controlling_suppressed_by_manual_mode() -> None:
    mgr, t0 = started()
    mgr.manual_mode(t0)
    events = run(mgr, t0, timedelta(seconds=65), ds=0, grl=225, set=225)
    assert alerts_raised(events, "not_controlling") == []


def test_not_controlling_suppressed_during_damper_fault() -> None:
    """The real Dec 27 fault test: grill + damper unplugged together."""
    mgr, t0 = started()
    events = run(mgr, t0, timedelta(seconds=65), ds=0, flg=578, dpr=0, grl=200, set=225)
    assert alerts_raised(events, "not_controlling") == []
    assert len(alerts_raised(events, "damper_fault")) == 1


def test_manual_mode_clears_an_active_not_controlling_alert() -> None:
    mgr, t0 = started()
    run(mgr, t0, timedelta(seconds=65), ds=0, grl=225, set=225)
    events = mgr.manual_mode(t0 + timedelta(seconds=70))
    assert len(alerts_cleared(events, "not_controlling")) == 1


def test_manual_mode_flag_clears_once_auto_resumes() -> None:
    mgr, t0 = started()
    mgr.manual_mode(t0)
    # ds=1 observed -> manual mode flag lifts, so a later not-controlling can fire again
    mgr.process_status(t0 + STEP, make_status(ds=1, grl=225, set=225))
    events = run(mgr, t0 + STEP * 2, timedelta(seconds=65), ds=0, grl=225, set=225)
    assert len(alerts_raised(events, "not_controlling")) == 1


# --- Damper fault ---------------------------------------------------------------


def test_damper_fault_fires_after_15s_and_clears() -> None:
    mgr, t0 = started()
    events = run(mgr, t0, timedelta(seconds=10), flg=578, grl=225, set=225)
    assert alerts_raised(events, "damper_fault") == []
    events = run(
        mgr, t0 + timedelta(seconds=15), timedelta(seconds=5), flg=578, grl=225, set=225
    )
    assert len(alerts_raised(events, "damper_fault")) == 1

    events = mgr.process_status(
        t0 + timedelta(seconds=30), make_status(flg=66, grl=225, set=225)
    )
    assert len(alerts_cleared(events, "damper_fault")) == 1


# --- Pit probe lost --------------------------------------------------------------


def test_pit_probe_lost_fires_after_15s_and_clears() -> None:
    mgr, t0 = started()
    events = run(mgr, t0, timedelta(seconds=10), grl=999)
    assert alerts_raised(events, "pit_probe_lost") == []
    events = run(mgr, t0 + timedelta(seconds=15), timedelta(seconds=5), grl=999)
    assert len(alerts_raised(events, "pit_probe_lost")) == 1

    events = mgr.process_status(
        t0 + timedelta(seconds=30), make_status(grl=225, set=225)
    )
    assert len(alerts_cleared(events, "pit_probe_lost")) == 1


# --- Pit too hot / too cold -----------------------------------------------------


def test_pit_too_hot_fires_after_5min_and_clears_with_hysteresis() -> None:
    mgr, t0 = started()
    events = run(mgr, t0, timedelta(minutes=5) - STEP, grl=251, set=225)
    assert alerts_raised(events, "pit_too_hot") == []
    events = run(mgr, t0 + timedelta(minutes=5), timedelta(seconds=5), grl=251, set=225)
    assert len(alerts_raised(events, "pit_too_hot")) == 1

    # Hysteresis: dropping just under the raise threshold (set+25) must NOT clear yet.
    events = mgr.process_status(
        t0 + timedelta(minutes=5, seconds=10), make_status(grl=249, set=225)
    )
    assert alerts_cleared(events, "pit_too_hot") == []
    # Only below set+15 clears it.
    events = mgr.process_status(
        t0 + timedelta(minutes=5, seconds=15), make_status(grl=239, set=225)
    )
    assert len(alerts_cleared(events, "pit_too_hot")) == 1


def test_pit_too_cold_requires_both_threshold_and_not_rising() -> None:
    mgr, t0 = started()
    # Below threshold but actively recovering (rising) for the whole window: no alert.
    t = t0
    grl = 150
    events: list = []
    for _ in range(int(timedelta(minutes=11) / STEP)):
        events.extend(mgr.process_status(t, make_status(grl=grl, set=225)))
        grl += 1  # steadily rising -> "not rising" never holds
        t += STEP
    assert alerts_raised(events, "pit_too_cold") == []


def test_pit_too_cold_fires_when_flat_and_low_for_10min() -> None:
    mgr, t0 = started()
    # Ramp down gradually (not a sudden drop - that's a different signal, a lid
    # opening) from set point to 150F, then hold flat there.
    ramp = timedelta(minutes=3)
    t = t0
    while t < t0 + ramp:
        frac = (t - t0) / ramp
        grl = round(225 - 75 * frac)
        mgr.process_status(t, make_status(grl=grl, set=225))
        t += STEP
    hold_start = t

    events = run(mgr, t, timedelta(minutes=6) - STEP, grl=150, set=225)
    assert alerts_raised(events, "pit_too_cold") == []

    t = hold_start + timedelta(minutes=6)
    events = run(mgr, t, timedelta(minutes=7), grl=150, set=225)
    assert len(alerts_raised(events, "pit_too_cold")) == 1

    events = mgr.process_status(
        t + timedelta(minutes=7, seconds=5), make_status(grl=211, set=225)
    )
    assert len(alerts_cleared(events, "pit_too_cold")) == 1


def test_startup_suppresses_too_cold_before_pit_first_settles() -> None:
    mgr = CookManager()
    mgr.start_cook(T0, meat="ribs", target_f=195)
    mgr.meat_on(T0)
    # Never reaches within 15F of set point during this window: a real cold start.
    events = run(mgr, T0, timedelta(minutes=11), grl=80, set=225)
    assert alerts_raised(events, "pit_too_cold") == []


def test_setpoint_change_rebaselines_pit_alerts_for_15min() -> None:
    mgr, t0 = started()
    # Raise set point by 50F - pit is now "too cold" relative to the new target.
    t1 = t0 + STEP
    mgr.process_status(t1, make_status(grl=225, set=275))
    events = run(mgr, t1 + STEP, timedelta(minutes=10), grl=225, set=275)
    assert alerts_raised(events, "pit_too_cold") == []


# --- Fire dying ------------------------------------------------------------------


def test_fire_dying_fires_when_falling_with_damper_near_open() -> None:
    mgr, t0 = started()
    t = t0
    grl = 225
    events: list = []
    # Falls ~1F per step for 14 minutes with the damper pegged near 100% - comfortably
    # past the 10-minute trend window plus the 2-minute confirmation debounce.
    for _ in range(int(timedelta(minutes=14) / STEP)):
        events.extend(
            mgr.process_status(t, make_status(grl=grl, set=225, dpr=95, ds=1))
        )
        grl -= 1
        t += STEP
    assert len(alerts_raised(events, "fire_dying")) == 1


def test_fire_dying_does_not_fire_with_damper_in_normal_range() -> None:
    mgr, t0 = started()
    t = t0
    grl = 225
    events: list = []
    for _ in range(int(timedelta(minutes=12) / STEP)):
        events.extend(
            mgr.process_status(t, make_status(grl=grl, set=225, dpr=40, ds=1))
        )
        grl -= 1
        t += STEP
    assert alerts_raised(events, "fire_dying") == []


# --- Lid-opening suppression -----------------------------------------------------


def test_lid_opening_suppresses_too_cold_during_a_brief_check() -> None:
    """A ~5 minute lid-check dip must not accumulate toward the 10-minute threshold."""
    mgr, t0 = started()
    t = t0
    events: list = []
    # Sudden drop (lid opens), brief dip, lid closes and pit climbs straight back.
    for grl in (225, 180, 150, 150, 150, 150, 150, 160, 180, 210, 224, 225):
        events.extend(mgr.process_status(t, make_status(grl=grl, set=225)))
        t += timedelta(seconds=30)
    assert alerts_raised(events, "pit_too_cold") == []


# --- Food probes: lost, moved, reseated, approaching/done -----------------------


def test_food_probe_lost_fires_after_30s_and_clears() -> None:
    mgr, t0 = started()
    mgr.process_status(t0, make_status(fd1=100, grl=225, set=225))
    events = run(mgr, t0 + STEP, timedelta(seconds=25), fd1=999, grl=225, set=225)
    assert alerts_raised(events, "food_probe_lost_fd1") == []
    events = run(
        mgr, t0 + timedelta(seconds=35), timedelta(seconds=5), fd1=999, grl=225, set=225
    )
    assert len(alerts_raised(events, "food_probe_lost_fd1")) == 1

    events = mgr.process_status(
        t0 + timedelta(seconds=45), make_status(fd1=105, grl=225, set=225)
    )
    assert len(alerts_cleared(events, "food_probe_lost_fd1")) == 1


def test_brief_probe_blip_under_30s_logs_reseated_not_lost() -> None:
    mgr, t0 = started()
    mgr.process_status(t0, make_status(fd1=100, grl=225, set=225))
    mgr.process_status(t0 + STEP, make_status(fd1=999, grl=225, set=225))
    events = mgr.process_status(
        t0 + timedelta(seconds=10), make_status(fd1=101, grl=225, set=225)
    )
    assert alerts_raised(events, "food_probe_lost_fd1") == []
    reseated = [e for e in events if isinstance(e, ProbeEvent) and e.kind == "reseated"]
    assert len(reseated) == 1
    assert reseated[0].probe == "fd1"


def test_probe_moved_detected_and_rearms_approaching() -> None:
    mgr, t0 = started(target_f=195)
    mgr.process_status(t0, make_status(fd1=201, grl=225, set=225))
    events = mgr.process_status(
        t0 + timedelta(seconds=10), make_status(fd1=160, grl=225, set=225)
    )
    moved = [e for e in events if isinstance(e, ProbeEvent) and e.kind == "moved"]
    assert len(moved) == 1
    assert alerts_raised(events, "food_probe_lost_fd1") == []
    # food_done was active (201 >= 195); the move should have re-armed it.
    assert "food_done" not in mgr.active_alerts


def test_probe_move_within_window_is_not_flagged_as_lost() -> None:
    """
    notes/api.md: fd2 went 201 -> 160 directly (no 999 pass-through) - must not
    also trigger food_probe_lost.
    """
    mgr, t0 = started(driving_probe="fd2")
    mgr.process_status(t0, make_status(fd2=201, grl=225, set=225))
    events = run(mgr, t0 + STEP, timedelta(seconds=40), fd2=160, grl=225, set=225)
    assert alerts_raised(events, "food_probe_lost_fd2") == []


def test_food_approaching_and_done_fire_and_rearm() -> None:
    mgr, t0 = started(target_f=195)
    events = mgr.process_status(t0, make_status(fd1=186, grl=225, set=225))
    assert len(alerts_raised(events, "food_approaching")) == 1

    events = mgr.process_status(t0 + STEP, make_status(fd1=195, grl=225, set=225))
    assert len(alerts_raised(events, "food_done")) == 1

    # Re-arm: approaching clears only once well below target again.
    events = mgr.process_status(t0 + STEP * 2, make_status(fd1=178, grl=225, set=225))
    assert len(alerts_cleared(events, "food_approaching")) == 1


def test_frozen_center_note_after_30min_flat_in_band() -> None:
    mgr, t0 = started()
    events = run(mgr, t0, timedelta(minutes=30) - STEP, fd1=31, grl=225, set=225)
    frozen = [
        e for e in events if isinstance(e, ProbeEvent) and e.kind == "frozen_center"
    ]
    assert frozen == []
    events = run(
        mgr, t0 + timedelta(minutes=30), timedelta(seconds=5), fd1=31, grl=225, set=225
    )
    frozen = [
        e for e in events if isinstance(e, ProbeEvent) and e.kind == "frozen_center"
    ]
    assert len(frozen) == 1


# --- Resting ---------------------------------------------------------------------


def test_rest_dropping_requires_a_sustained_drop_not_a_probe_pull_blip() -> None:
    """
    A probe read low for a few seconds while being pulled at meat-off must not
    look like a real, sustained rest-temperature drop.
    """
    mgr = CookManager()
    mgr.start_cook(T0, meat="pork", target_f=203)
    mgr.meat_on(T0)
    mgr.meat_off(T0 + STEP)
    events = mgr.process_status(
        T0 + STEP * 2, make_status(fd1=100, fd2=150, grl=200, set=225)
    )
    assert alerts_raised(events, "rest_dropping") == []


def test_rest_dropping_fires_after_sustained_2min_drop() -> None:
    mgr = CookManager()
    mgr.start_cook(T0, meat="pork", target_f=203)
    mgr.meat_on(T0)
    mgr.meat_off(T0 + STEP)
    t0 = T0 + STEP * 2
    events = run(
        mgr, t0, timedelta(minutes=2) - STEP, fd1=144, fd2=150, grl=200, set=225
    )
    assert alerts_raised(events, "rest_dropping") == []
    events = run(
        mgr,
        t0 + timedelta(minutes=2),
        timedelta(seconds=5),
        fd1=144,
        fd2=150,
        grl=200,
        set=225,
    )
    assert len(alerts_raised(events, "rest_dropping")) == 1


def test_no_pit_alerts_during_resting() -> None:
    mgr, t0 = started()
    mgr.meat_off(t0 + STEP)
    events = run(
        mgr,
        t0 + STEP * 2,
        timedelta(seconds=65),
        ds=0,
        flg=578,
        dpr=0,
        grl=100,
        set=225,
    )
    assert alerts_raised(events, "not_controlling") == []
    assert alerts_raised(events, "damper_fault") == []
    assert alerts_raised(events, "pit_probe_lost") == []
    assert alerts_raised(events, "pit_too_cold") == []


def test_end_cook_clears_every_active_alert() -> None:
    mgr, t0 = started()
    run(mgr, t0, timedelta(seconds=65), ds=0, grl=225, set=225)
    assert mgr.active_alerts  # sanity: something is active
    mgr.meat_off(t0 + timedelta(seconds=70))
    events = mgr.end_cook(t0 + timedelta(seconds=75))
    assert not mgr.active_alerts
    assert any(isinstance(e, PhaseChanged) and e.phase is Phase.IDLE for e in events)


# --- Prompts -----------------------------------------------------------------------


def test_meat_on_prompt_after_lid_opening_once_settled() -> None:
    mgr = CookManager()
    mgr.start_cook(T0, meat="ribs", target_f=195)
    mgr.process_status(T0, make_status(grl=225, set=225))  # settle startup
    t1 = T0 + timedelta(seconds=10)
    events = mgr.process_status(
        t1, make_status(grl=200, set=225)
    )  # lid opens (drop >=15F)
    prompts = [e for e in events if isinstance(e, Prompt) and e.key == "meat_on"]
    assert len(prompts) == 1


def test_meat_off_prompt_once_driving_probe_near_target() -> None:
    mgr, t0 = started(target_f=195)
    mgr.process_status(t0, make_status(fd1=186, grl=225, set=225))
    t1 = t0 + timedelta(seconds=10)
    events = mgr.process_status(t1, make_status(fd1=186, grl=205, set=225))  # lid opens
    prompts = [e for e in events if isinstance(e, Prompt) and e.key == "meat_off"]
    assert len(prompts) == 1


@pytest.mark.parametrize("bad_value", [999, None])
def test_food_alerts_skip_cleanly_when_driving_probe_missing(
    bad_value: int | None,
) -> None:
    mgr, t0 = started(target_f=195)
    kwargs = {"fd1": 999} if bad_value == 999 else {}
    events = mgr.process_status(t0, make_status(grl=225, set=225, **kwargs))
    assert alerts_raised(events, "food_approaching") == []
    assert alerts_raised(events, "food_done") == []


# --- 1b: fire dying only clears on a real recovery --------------------------------


def _fall_until_fire_dying(
    mgr: CookManager, t0: datetime, minutes: int = 14
) -> datetime:
    """Fall for `minutes`, raising fire_dying partway through; return the next `t`."""
    t = t0
    grl = 225
    events: list = []
    for _ in range(int(timedelta(minutes=minutes) / STEP)):
        events.extend(
            mgr.process_status(t, make_status(grl=grl, set=225, dpr=95, ds=1))
        )
        grl -= 1
        t += STEP
    assert len(alerts_raised(events, "fire_dying")) == 1
    return t


def test_fire_dying_does_not_reclear_on_minor_drift() -> None:
    """Before the fix, clearing as soon as grl wasn't below the 10-min-ago value let
    1°F of drift on a cold grill repeatedly clear and re-raise this."""
    mgr, t0 = started()
    t = _fall_until_fire_dying(mgr, t0)
    low = 225 - int(timedelta(minutes=14) / STEP) + 1  # last grl value actually fed

    drift_events: list = []
    for i in range(int(timedelta(minutes=10) / STEP)):
        grl = low + (1 if i % 2 else 0)  # oscillate by 1F, never recovering
        drift_events.extend(
            mgr.process_status(t, make_status(grl=grl, set=225, dpr=95, ds=1))
        )
        t += STEP
    assert alerts_raised(drift_events, "fire_dying") == []
    assert alerts_cleared(drift_events, "fire_dying") == []


def test_fire_dying_clears_on_10f_recovery_from_the_low() -> None:
    mgr, t0 = started()
    t = _fall_until_fire_dying(mgr, t0)
    low = 225 - int(timedelta(minutes=14) / STEP) + 1  # last grl value actually fed

    flat = mgr.process_status(t, make_status(grl=low, set=225, dpr=95, ds=1))
    assert alerts_cleared(flat, "fire_dying") == []

    recovered = mgr.process_status(
        t + STEP, make_status(grl=low + 10, set=225, dpr=95, ds=1)
    )
    assert len(alerts_cleared(recovered, "fire_dying")) == 1


def test_fire_dying_clears_when_pit_recovers_near_set_point() -> None:
    """Clears via the set-point-relative measure well short of a 10F recovery from
    the low - the low (~205) only just crossed the raise threshold (set - 25)."""
    mgr, t0 = started()
    t = t0
    grl = 225
    events: list = []
    n = int(timedelta(minutes=14) / STEP)
    for i in range(n):
        events.extend(
            mgr.process_status(t, make_status(grl=grl, set=225, dpr=95, ds=1))
        )
        if i % 8 == 7:  # a steady decline - about 1F every 40s
            grl -= 1
        t += STEP
    assert len(alerts_raised(events, "fire_dying")) == 1

    # 211 > set point (225) - 15 = 210, but nowhere near low + 10 (the low only
    # reached ~205, so low + 10 = 215 > 211).
    recovered = mgr.process_status(t, make_status(grl=211, set=225, dpr=95, ds=1))
    assert len(alerts_cleared(recovered, "fire_dying")) == 1


# --- 1c: user-facing text says "Probe 1"/"Probe 2", never fd1/fd2 -----------------


def test_food_done_message_says_check_for_tenderness() -> None:
    mgr, t0 = started(target_f=195, driving_probe="fd1")
    events = mgr.process_status(t0, make_status(fd1=196, grl=225, set=225))
    raised = alerts_raised(events, "food_done")
    assert len(raised) == 1
    assert raised[0].message == "Probe 1 reached 195°F. Check for tenderness."


@pytest.mark.parametrize(
    ("probe_id", "label"), [("fd1", "Probe 1"), ("fd2", "Probe 2")]
)
def test_food_probe_lost_message_uses_probe_label(probe_id: str, label: str) -> None:
    mgr, t0 = started(driving_probe=probe_id)
    mgr.process_status(t0, make_status(grl=225, set=225, **{probe_id: 100}))
    events = run(
        mgr, t0 + STEP, timedelta(seconds=35), grl=225, set=225, **{probe_id: 999}
    )
    lost = alerts_raised(events, f"food_probe_lost_{probe_id}")
    assert len(lost) == 1
    assert lost[0].message == f"{label} reading lost."


def test_probe_moved_message_uses_probe_label() -> None:
    mgr, t0 = started(target_f=195, driving_probe="fd2")
    mgr.process_status(t0, make_status(fd1=201, grl=225, set=225))
    events = mgr.process_status(
        t0 + timedelta(seconds=10), make_status(fd1=160, grl=225, set=225)
    )
    moved = [e for e in events if isinstance(e, ProbeEvent) and e.kind == "moved"]
    assert len(moved) == 1
    assert moved[0].message.startswith("Probe 1 ")


def test_frozen_center_message_uses_probe_label() -> None:
    mgr, t0 = started()
    events = run(mgr, t0, timedelta(minutes=30), fd1=31, grl=225, set=225)
    frozen = [
        e for e in events if isinstance(e, ProbeEvent) and e.kind == "frozen_center"
    ]
    assert len(frozen) == 1
    assert frozen[0].message.startswith("Probe 1 ")


# --- 1d: changing the driving probe or target mid-cook ---------------------------


def test_set_driving_probe_rejects_unknown_probe() -> None:
    mgr, t0 = started()
    with pytest.raises(ValueError, match="fd9"):
        mgr.set_driving_probe(t0, "fd9")


def test_set_driving_probe_is_a_noop_if_unchanged() -> None:
    mgr, t0 = started(driving_probe="fd1")
    assert mgr.set_driving_probe(t0, "fd1") == []


def test_set_target_is_a_noop_if_unchanged() -> None:
    mgr, t0 = started(target_f=195)
    assert mgr.set_target(t0, 195) == []


def test_set_driving_probe_clears_an_alert_that_no_longer_applies() -> None:
    """The wrap scenario: probe 2 was driving and near target; after the wrap the
    warmer probe is 1, and approaching/done must track probe 1 instead."""
    mgr, t0 = started(target_f=195, driving_probe="fd2")
    mgr.process_status(t0, make_status(fd1=150, fd2=190, grl=225, set=225))
    assert "food_approaching" in mgr.active_alerts

    events = mgr.set_driving_probe(t0 + STEP, "fd1")
    assert len(alerts_cleared(events, "food_approaching")) == 1
    assert "food_approaching" not in mgr.active_alerts


def test_set_driving_probe_immediately_raises_if_new_probe_already_qualifies() -> None:
    mgr, t0 = started(target_f=195, driving_probe="fd2")
    mgr.process_status(t0, make_status(fd1=196, fd2=100, grl=225, set=225))
    events = mgr.set_driving_probe(t0 + STEP, "fd1")
    assert len(alerts_raised(events, "food_done")) == 1


def test_set_target_rearms_done_when_raised_mid_cook() -> None:
    mgr, t0 = started(target_f=195)
    mgr.process_status(t0, make_status(fd1=196, grl=225, set=225))
    assert "food_done" in mgr.active_alerts

    events = mgr.set_target(t0 + STEP, 205)
    assert len(alerts_cleared(events, "food_done")) == 1
    assert "food_done" not in mgr.active_alerts


# --- 1e: "meat off?" can be asked again later -------------------------------------


def test_meat_off_prompt_fires_again_after_10min_but_not_sooner() -> None:
    mgr, t0 = started(target_f=195)
    mgr.process_status(t0, make_status(fd1=186, grl=225, set=225))

    def lid_drop(at: datetime) -> list:
        # Seed the 30s lid-drop window with a recent high reading first - by
        # itself, the long gap since the last call would leave no recent peak to
        # drop from.
        mgr.process_status(
            at - timedelta(seconds=10), make_status(fd1=186, grl=225, set=225)
        )
        return mgr.process_status(at, make_status(fd1=186, grl=205, set=225))

    def settle(at: datetime) -> None:
        mgr.process_status(at, make_status(fd1=186, grl=225, set=225))

    def meat_off_prompts(events: list) -> list:
        return [e for e in events if isinstance(e, Prompt) and e.key == "meat_off"]

    t = t0 + timedelta(seconds=10)
    assert len(meat_off_prompts(lid_drop(t))) == 1  # first prompt, used up at an
    # earlier tenderness check in the real cook (notes/phase3-wiring-brief.md 1e)

    t += timedelta(minutes=6)  # let lid-opening suppression lift before the next drop
    settle(t)
    t += timedelta(minutes=3)  # 9 min since the last prompt: too soon
    assert meat_off_prompts(lid_drop(t)) == []

    t += timedelta(minutes=6)
    settle(t)
    t += timedelta(minutes=3)  # 18 min since the last prompt: allowed again
    assert len(meat_off_prompts(lid_drop(t))) == 1


# --- 1f: save and restore ----------------------------------------------------------


def test_to_dict_from_dict_roundtrip_preserves_phase_and_cook_details() -> None:
    mgr, t0 = started(target_f=195, driving_probe="fd2")
    mgr.process_status(t0, make_status(fd1=100, fd2=186, grl=225, set=225))

    restored = CookManager.from_dict(mgr.to_dict())
    assert restored.phase is Phase.COOKING
    assert "food_approaching" in restored.active_alerts


def test_from_dict_restores_active_alerts_without_reemitting_them() -> None:
    mgr, t0 = started()
    events = run(mgr, t0, timedelta(seconds=65), ds=0, grl=225, set=225)
    assert len(alerts_raised(events, "not_controlling")) == 1

    restored = CookManager.from_dict(mgr.to_dict())
    assert "not_controlling" in restored.active_alerts

    # The still-failing condition must not re-raise what's already known to be
    # active - no duplicate notification for something the user already saw.
    more = restored.process_status(
        t0 + timedelta(seconds=70), make_status(ds=0, grl=225, set=225)
    )
    assert alerts_raised(more, "not_controlling") == []

    # But it still clears normally once the real condition clears.
    cleared = restored.process_status(
        t0 + timedelta(seconds=75), make_status(ds=1, grl=225, set=225)
    )
    assert len(alerts_cleared(cleared, "not_controlling")) == 1


def test_from_dict_restores_the_fire_dying_low_point() -> None:
    mgr, t0 = started()
    t = _fall_until_fire_dying(mgr, t0)
    low = 225 - int(timedelta(minutes=14) / STEP) + 1  # last grl value actually fed

    data = mgr.to_dict()
    assert data["fire_dying_low_f"] == low
    restored = CookManager.from_dict(data)
    assert "fire_dying" in restored.active_alerts

    # Without the persisted low point, any small rise could look like a 10F
    # recovery. It must take a real 10F rise from the *actual* low to clear.
    not_enough = restored.process_status(
        t, make_status(grl=low + 5, set=225, dpr=95, ds=1)
    )
    assert alerts_cleared(not_enough, "fire_dying") == []
    enough = restored.process_status(
        t + STEP, make_status(grl=low + 10, set=225, dpr=95, ds=1)
    )
    assert len(alerts_cleared(enough, "fire_dying")) == 1


def test_from_dict_falls_back_to_idle_on_an_unknown_phase() -> None:
    restored = CookManager.from_dict({"phase": "not-a-real-phase"})
    assert restored.phase is Phase.IDLE
    assert restored.active_alerts == frozenset()


def test_from_dict_falls_back_to_idle_on_empty_data() -> None:
    restored = CookManager.from_dict({})
    assert restored.phase is Phase.IDLE


def test_offline_window_is_configurable() -> None:
    mgr = CookManager(offline_window=timedelta(seconds=30))
    mgr.start_cook(T0, meat="ribs", target_f=195)
    mgr.meat_on(T0)
    mgr.process_status(T0, make_status())
    events = mgr.process_poll_failure(T0 + timedelta(seconds=31))
    assert len(alerts_raised(events, "offline")) == 1


def test_from_dict_uses_the_passed_offline_window_not_a_saved_one() -> None:
    mgr, t0 = started()
    restored = CookManager.from_dict(
        mgr.to_dict(), offline_window=timedelta(seconds=30)
    )
    restored.process_status(t0, make_status())
    events = restored.process_poll_failure(t0 + timedelta(seconds=31))
    assert len(alerts_raised(events, "offline")) == 1
