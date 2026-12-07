import logging

import numpy as np
import pytest

main = pytest.importorskip("app.main")


def test_warns_about_directory_open_to_other_users(tmp_path, caplog):
    shared, private = tmp_path / "shared", tmp_path / "private"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    private.mkdir(mode=0o700)
    with caplog.at_level(logging.WARNING):
        main._warn_if_shared(str(private))
        main._warn_if_shared(str(tmp_path / "missing"))
        assert caplog.text == ""
        main._warn_if_shared(str(shared))
    assert "accessible to other users" in caplog.text and "755" in caplog.text


class FakeArming:
    def __init__(self, events):
        self.events, self.calls = list(events), []

    def update(self, active, kind):
        self.calls.append((active, kind))
        return self.events.pop(0)


class FakeNotifier:
    def __init__(self):
        self.images = []

    def intrusion(self, image=None):
        self.images.append(image)


FRAME = np.zeros((48, 64, 3), np.uint8)


def test_trigger_sends_the_snapshot_from_the_start_of_the_intrusion(monkeypatch):
    shots = iter([b"start", b"later"])
    monkeypatch.setattr(main, "_snapshot", lambda frame, boxes: next(shots))
    notifier = FakeNotifier()
    trigger = main.Trigger("motion", FakeArming([main.ENTRY, None, main.ALERT]), notifier)
    for _ in range(3):
        trigger.step(True, FRAME, [])
    assert notifier.images == [b"start"]
    assert trigger.arming.calls == [(True, "motion")] * 3


def test_trigger_without_entry_delay_and_without_image(monkeypatch):
    monkeypatch.setattr(main, "_snapshot", lambda frame, boxes: b"now")
    notifier = FakeNotifier()
    main.Trigger("person", FakeArming([main.ALERT]), notifier).step(True, FRAME, [])
    main.Trigger("person", FakeArming([main.ALERT]), notifier, with_image=False).step(True, FRAME, [])
    assert notifier.images == [b"now", None]


class FakeRecorder:
    def __init__(self):
        self.calls = []

    def push(self, frame, boxes, detected, active):
        self.calls.append(("push", detected, active))

    def pause(self):
        self.calls.append(("pause",))


def test_only_an_armed_system_records():
    rec = FakeRecorder()
    main.record_step(rec, True, FRAME, [], detected=True, active=True)
    main.record_step(rec, False, FRAME, [], detected=True, active=True)
    assert rec.calls == [("push", True, True), ("pause",)]
