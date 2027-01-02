"""
Replay real cook logs through CookManager with the spec's scripted actions.

See notes/phase2-integration-spec.md's replay acceptance table and
notes/phase3-wiring-brief.md 1a (in the main repo). Times there are local EST;
our fixtures are UTC = local + 5h. "Only the listed alerts may fire" - for each
scenario we assert the exact *counts* of every alert that was ever raised, not
just that the required ones appeared at least once (phase3-wiring-brief.md 1a:
asserting a set of keys hides repeats, which is exactly the bug 1b fixes).
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pysmobot import SmobotStatus

from custom_components.smobot.cook_manager import (
    AlertRaised,
    CookEvent,
    CookManager,
    Phase,
    ProbeEvent,
)

FIXTURES = Path(__file__).parent / "fixtures" / "cooks"

Action = tuple[datetime, Callable[[CookManager, datetime], list[CookEvent]]]


def _utc(local_date: str, local_time: str) -> datetime:
    """Convert a local-EST wall-clock time (as in notes/cooks/*.md) to the fixtures' UTC."""
    naive = datetime.fromisoformat(f"{local_date}T{local_time}")
    return (naive + timedelta(hours=5)).replace(tzinfo=UTC)


def _load_rows(name: str) -> list[dict]:
    with (FIXTURES / name).open() as f:
        return [json.loads(line) for line in f]


def replay(
    rows: list[dict], actions: list[Action]
) -> tuple[CookManager, list[CookEvent]]:
    """Feed `rows` through a fresh CookManager, firing each action at/after its time."""
    mgr = CookManager()
    events: list[CookEvent] = []
    pending = sorted(actions, key=lambda a: a[0])
    i = 0
    for row in rows:
        at = datetime.fromisoformat(row["ts_utc"])
        while i < len(pending) and pending[i][0] <= at:
            action_at, fn = pending[i]
            events.extend(fn(mgr, action_at))
            i += 1
        if row["ok"]:
            events.extend(mgr.process_status(at, SmobotStatus.from_json(row["raw"])))
        else:
            events.extend(mgr.process_poll_failure(at))
    last_at = datetime.fromisoformat(rows[-1]["ts_utc"])
    while i < len(pending):
        action_at, fn = pending[i]
        events.extend(fn(mgr, max(action_at, last_at)))
        i += 1
    return mgr, events


def raised_counts(events: list[CookEvent]) -> Counter[str]:
    """How many times each alert key was raised - repeats included."""
    return Counter(e.key for e in events if isinstance(e, AlertRaised))


def fired_near(
    events: list[CookEvent], key: str, expected: datetime, tolerance: timedelta
) -> None:
    candidates = [e for e in events if isinstance(e, AlertRaised) and e.key == key]
    assert candidates, f"{key!r} never fired; expected near {expected.isoformat()}"
    closest = min(candidates, key=lambda e: abs(e.at - expected))
    gap = abs(closest.at - expected)
    assert gap <= tolerance, (
        f"{key!r} fired at {closest.at.isoformat()}, {gap} away from expected "
        f"{expected.isoformat()} (tolerance {tolerance})"
    )


# --- rib tips (Nov 27, 2026) --------------------------------------------------


def _rib_tips_actions() -> list[Action]:
    def start(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.start_cook(
            at, meat="rib tips", target_f=195, piece_count=8, driving_probe="fd1"
        )

    def meat_on(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.meat_on(at)

    def meat_off(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.meat_off(at)

    def end(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.end_cook(at)

    return [
        (_utc("2026-11-27", "07:23:00"), start),
        (_utc("2026-11-27", "08:27:00"), meat_on),
        (_utc("2026-11-27", "14:52:00"), meat_off),
        (_utc("2026-11-27", "14:55:00"), end),
    ]


def test_rib_tips_replay_fires_only_food_approaching() -> None:
    rows = _load_rows("cook-20261126-rib-tips.jsonl")
    _mgr, events = replay(rows, _rib_tips_actions())

    fired_near(
        events,
        "food_approaching",
        _utc("2026-11-27", "14:20:00"),
        timedelta(minutes=10),
    )

    # Not in notes/phase2-integration-spec.md's acceptance table, but correct: the
    # real log has fd1 (the driving probe) reach 196°F before meat-off, at/above the
    # scripted 195°F target - "food done" firing here is the alert rule working as
    # designed (notes/alerts.md: "Food done ... Clears: ... or cook ended"), not a bug.
    expected = Counter({"food_approaching": 1, "food_done": 1})
    assert raised_counts(events) == expected, (
        f"got {dict(raised_counts(events))}, expected {dict(expected)}"
    )


# --- pork shoulder (Dec 26-27, 2026) -------------------------------------------


def _shoulder_actions(*, include_meat_off: bool) -> list[Action]:
    def start(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.start_cook(
            at, meat="pork shoulder", target_f=203, piece_count=1, driving_probe="fd1"
        )

    def meat_on(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.meat_on(at)

    def meat_off(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.meat_off(at)

    actions = [
        (_utc("2026-12-26", "19:24:00"), start),
        (_utc("2026-12-26", "21:02:00"), meat_on),
    ]
    if include_meat_off:
        actions.append((_utc("2026-12-27", "09:36:00"), meat_off))
    return actions


def test_shoulder_replay_with_meat_off_fires_only_food_approaching() -> None:
    rows = _load_rows("cook-20261226-pork-shoulder.jsonl")
    mgr, events = replay(rows, _shoulder_actions(include_meat_off=True))

    fired_near(
        events,
        "food_approaching",
        _utc("2026-12-27", "09:00:00"),
        timedelta(minutes=15),
    )
    frozen = [
        e
        for e in events
        if isinstance(e, ProbeEvent) and e.kind == "frozen_center" and e.probe == "fd1"
    ]
    assert frozen, "expected a frozen-center note around 21:33"
    assert abs(frozen[0].at - _utc("2026-12-26", "21:33:00")) <= timedelta(minutes=5)

    # Not in the acceptance table, but correct: this variant never calls end_cook, so
    # the real multi-hour rest plays out to the end of the fixture, and the resting
    # meat genuinely falls below 145°F per notes/cooks/2026-12-26-pork-shoulder.md
    # ("+4h 155, +5h 147... 140°F at 15:25"). Rest dropping firing here is the alert
    # doing its job, not noise - the acceptance table's "nothing else until power-off"
    # was about the fault-testing teardown, not this many hours later.
    expected = Counter({"food_approaching": 1, "rest_dropping": 1})
    assert raised_counts(events) == expected, (
        f"got {dict(raised_counts(events))}, expected {dict(expected)}"
    )
    # Resting should have suppressed every pit/device-health alert through the
    # fault-testing teardown and the first (brief) reboot.
    assert mgr.phase is Phase.RESTING


def test_shoulder_replay_without_meat_off_fires_fault_alerts() -> None:
    rows = _load_rows("cook-20261226-pork-shoulder.jsonl")
    _mgr, events = replay(rows, _shoulder_actions(include_meat_off=False))

    fired_near(
        events,
        "food_approaching",
        _utc("2026-12-27", "09:00:00"),
        timedelta(minutes=15),
    )
    fired_near(
        events, "pit_probe_lost", _utc("2026-12-27", "09:37:41"), timedelta(minutes=1)
    )
    fired_near(
        events, "damper_fault", _utc("2026-12-27", "09:37:46"), timedelta(minutes=1)
    )
    fired_near(
        events, "not_controlling", _utc("2026-12-27", "09:40:42"), timedelta(minutes=2)
    )

    expected = Counter(
        {
            "food_approaching": 1,
            "pit_probe_lost": 1,
            "damper_fault": 1,
            "not_controlling": 1,
        }
    )
    assert raised_counts(events) == expected, (
        f"got {dict(raised_counts(events))}, expected {dict(expected)}"
    )


# --- brisket (Dec 31, 2026 - Jan 1, 2027) --------------------------------------
# notes/cooks/2026-12-31-brisket.md; notes/phase3-wiring-brief.md 1a. One row every
# 15s. Its ds/ld/flg/PID fields are placeholders, so this fixture is only used for
# the food-probe and pit-temperature alerts listed below - never not_controlling,
# damper_fault, or anything lid-flag related.


def _brisket_actions(
    *, target_f: int = 203, include_meat_off_and_end: bool = True
) -> list[Action]:
    def start(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.start_cook(
            at, meat="brisket", target_f=target_f, piece_count=1, driving_probe="fd1"
        )

    def meat_on(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.meat_on(at)

    def meat_off(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.meat_off(at)

    def end(mgr: CookManager, at: datetime) -> list[CookEvent]:
        return mgr.end_cook(at)

    actions = [
        (_utc("2026-12-31", "22:19:20"), start),
        (_utc("2026-12-31", "22:43:10"), meat_on),
    ]
    if include_meat_off_and_end:
        actions.append((_utc("2027-01-01", "12:17:10"), meat_off))
        actions.append((_utc("2027-01-01", "12:40:00"), end))
    return actions


def test_brisket_replay_target_203_fires_only_food_approaching() -> None:
    rows = _load_rows("cook-20261231-brisket.jsonl")
    _mgr, events = replay(rows, _brisket_actions(target_f=203))

    fired_near(
        events,
        "food_approaching",
        _utc("2027-01-01", "09:48:00"),
        timedelta(minutes=10),
    )

    expected = Counter({"food_approaching": 1})
    assert raised_counts(events) == expected, (
        f"got {dict(raised_counts(events))}, expected {dict(expected)}"
    )


def test_brisket_replay_target_195_fires_approaching_and_done() -> None:
    rows = _load_rows("cook-20261231-brisket.jsonl")
    _mgr, events = replay(rows, _brisket_actions(target_f=195))

    fired_near(
        events,
        "food_approaching",
        _utc("2027-01-01", "09:05:00"),
        timedelta(minutes=10),
    )
    fired_near(
        events, "food_done", _utc("2027-01-01", "10:00:00"), timedelta(minutes=10)
    )

    expected = Counter({"food_approaching": 1, "food_done": 1})
    assert raised_counts(events) == expected, (
        f"got {dict(raised_counts(events))}, expected {dict(expected)}"
    )


def test_brisket_replay_without_meat_off_fires_each_alert_once() -> None:
    """notes/phase3-wiring-brief.md 1b: before the fix, fire_dying re-fired 9 times
    here (17:48-20:39) as the cold pit drifted by a degree. Now it fires once."""
    rows = _load_rows("cook-20261231-brisket.jsonl")
    _mgr, events = replay(rows, _brisket_actions(include_meat_off_and_end=False))

    fired_near(
        events,
        "food_approaching",
        _utc("2027-01-01", "09:48:00"),
        timedelta(minutes=10),
    )
    fired_near(
        events,
        "food_probe_lost_fd1",
        _utc("2027-01-01", "12:19:00"),
        timedelta(minutes=2),
    )
    fired_near(
        events,
        "food_probe_lost_fd2",
        _utc("2027-01-01", "12:19:00"),
        timedelta(minutes=2),
    )
    fired_near(
        events, "fire_dying", _utc("2027-01-01", "12:53:00"), timedelta(minutes=5)
    )
    fired_near(
        events, "pit_too_cold", _utc("2027-01-01", "12:57:00"), timedelta(minutes=5)
    )

    expected = Counter(
        {
            "food_approaching": 1,
            "food_probe_lost_fd1": 1,
            "food_probe_lost_fd2": 1,
            "fire_dying": 1,
            "pit_too_cold": 1,
        }
    )
    assert raised_counts(events) == expected, (
        f"got {dict(raised_counts(events))}, expected {dict(expected)}"
    )


# --- synthetic: Smobot offline after the final real power-off ------------------


def test_shoulder_synthetic_offline_after_power_off() -> None:
    rows = _load_rows("cook-20261226-pork-shoulder.jsonl")
    mgr, events = replay(rows, _shoulder_actions(include_meat_off=False))
    assert raised_counts(events) == Counter(
        {
            "food_approaching": 1,
            "pit_probe_lost": 1,
            "damper_fault": 1,
            "not_controlling": 1,
        }
    )

    last_at = datetime.fromisoformat(rows[-1]["ts_utc"])
    assert last_at == _utc("2026-12-27", "15:29:34")

    synthetic_events: list[CookEvent] = []
    t = last_at
    offline_at: datetime | None = None
    while t <= last_at + timedelta(seconds=100):
        t += timedelta(seconds=5)
        synthetic_events.extend(mgr.process_poll_failure(t))
        if offline_at is None and any(
            isinstance(e, AlertRaised) and e.key == "offline" for e in synthetic_events
        ):
            offline_at = t

    assert offline_at is not None, "Smobot offline never fired"
    elapsed = (offline_at - last_at).total_seconds()
    assert 90 <= elapsed <= 100, f"offline fired after {elapsed}s, expected 90-100s"
