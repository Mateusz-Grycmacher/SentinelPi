import json

from app.arming import ALERT, ARMED, ARMING, DISARMED, ENTRY, Arming


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def make(tmp_path=None, exit_delay=60, entry_delay=30, default_armed=False, clock=None):
    state = tmp_path / "state" / "arming.json" if tmp_path else None
    return Arming(exit_delay, entry_delay, state, default_armed=default_armed, clock=clock or Clock())


def run(arming, clock, seconds, intrusion, step=1.0):
    """Feed one frame per step; returns the events with their times."""
    events, end = [], clock.t + seconds
    while clock.t < end:
        event = arming.update(intrusion)
        if event:
            events.append((event, clock.t))
        clock.t += step
    return events


def test_disarmed_ignores_intrusions():
    clock = Clock()
    arming = make(clock=clock)
    assert arming.mode == DISARMED
    assert run(arming, clock, 120, True) == []


def test_exit_delay_then_armed():
    clock = Clock()
    arming = make(clock=clock)
    status = arming.arm()
    assert status == {"mode": ARMING, "exit_left": 60.0, "entry_left": None}
    assert run(arming, clock, 59, True) == []  # leaving the camper: seen, but no alarm
    clock.t += 1
    assert arming.mode == ARMED


def test_entry_delay_gives_time_to_disarm():
    clock = Clock()
    arming = make(exit_delay=0, clock=clock)
    arming.arm()
    events = run(arming, clock, 10, True)
    assert events == [(ENTRY, 1000.0)]
    assert arming.status()["entry_left"] == 20.0
    arming.disarm()
    assert run(arming, clock, 60, True) == []


def test_alert_after_entry_delay_even_if_intruder_left():
    clock = Clock()
    arming = make(exit_delay=0, clock=clock)
    arming.arm()
    events = run(arming, clock, 3, True) + run(arming, clock, 40, False)
    assert events == [(ENTRY, 1000.0), (ALERT, 1030.0)]


def test_one_alert_per_intrusion_and_a_new_one_after_it_clears():
    clock = Clock()
    arming = make(exit_delay=0, clock=clock)
    arming.arm()
    first = run(arming, clock, 100, True)
    assert [e for e, _ in first] == [ENTRY, ALERT]
    run(arming, clock, 5, False)
    second = run(arming, clock, 40, True)
    assert [e for e, _ in second] == [ENTRY, ALERT]


def test_without_entry_delay_alert_is_immediate():
    clock = Clock()
    arming = make(exit_delay=0, entry_delay=0, clock=clock)
    arming.arm()
    assert run(arming, clock, 10, True) == [(ALERT, 1000.0)]


def test_person_still_visible_when_exit_delay_ends_starts_entry_delay():
    clock = Clock()
    arming = make(clock=clock)
    arming.arm()
    events = run(arming, clock, 100, True)
    assert events == [(ENTRY, 1060.0), (ALERT, 1090.0)]


def test_rearming_restarts_nothing_while_armed():
    clock = Clock()
    arming = make(clock=clock)
    arming.arm()
    clock.t += 30
    assert arming.arm()["exit_left"] == 30.0


def test_state_survives_restart(tmp_path):
    clock = Clock()
    make(tmp_path, clock=clock).arm()
    clock.t += 20
    restored = make(tmp_path, clock=clock)
    assert restored.status() == {"mode": ARMING, "exit_left": 40.0, "entry_left": None}
    clock.t += 40
    assert restored.mode == ARMED
    restored.disarm()
    assert make(tmp_path, default_armed=True, clock=clock).mode == DISARMED


def test_first_start_uses_default(tmp_path):
    assert make(tmp_path, default_armed=True).mode == ARMED
    assert make(tmp_path, default_armed=False).mode == DISARMED


def test_broken_state_file_starts_armed(tmp_path):
    path = tmp_path / "state" / "arming.json"
    path.parent.mkdir()
    path.write_text("{not json")
    assert make(tmp_path, default_armed=False).mode == ARMED


def test_state_file_content(tmp_path):
    clock = Clock(1234.0)
    make(tmp_path, clock=clock).arm()
    assert json.loads((tmp_path / "state" / "arming.json").read_text()) == {"armed": True, "armed_at": 1234.0}


def test_disarm_while_arming_and_logs(caplog):
    clock = Clock()
    arming = make(clock=clock)
    arming.arm()
    clock.t += 10
    assert arming.disarm()["mode"] == DISARMED
    clock.t += 100
    assert arming.mode == DISARMED
    arming.arm()
    clock.t += 60
    assert arming.mode == ARMED
    assert "Exit delay over" in caplog.text and "disarmed by panel" in caplog.text


def test_unwritable_state_dir_keeps_working(tmp_path):
    blocker = tmp_path / "state"
    blocker.write_text("not a directory")
    arming = make(tmp_path)
    assert arming.mode == ARMED  # unreadable state: armed
    assert arming.disarm()["mode"] == DISARMED  # saving fails, the state still changes in memory


def test_person_and_motion_alarms_are_independent():
    clock = Clock()
    arming = make(exit_delay=0, entry_delay=0, clock=clock)
    arming.arm()
    assert arming.update(True, kind="motion") == ALERT
    assert arming.update(True, kind="motion") is None  # same motion, no second alert
    assert arming.update(True, kind="person") == ALERT  # the person alarm is separate
    assert arming.update(False, kind="motion") is None
    assert arming.update(True, kind="motion") == ALERT  # new motion


def test_entry_delay_per_kind_and_status_shows_the_nearest():
    clock = Clock()
    arming = make(exit_delay=0, entry_delay=30, clock=clock)
    arming.arm()
    assert arming.update(True, kind="motion") == ENTRY
    clock.t += 10
    assert arming.update(True, kind="person") == ENTRY
    assert arming.status()["entry_left"] == 20.0
    clock.t += 20
    assert arming.update(True, kind="motion") == ALERT
    assert arming.update(True, kind="person") is None
    clock.t += 10
    assert arming.update(True, kind="person") == ALERT
