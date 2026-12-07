import cv2
import numpy as np
import pytest

from app import recorder
from app.recorder import ClipWriter, Recorder

from .conftest import requires_ffmpeg

T0 = 1_000_000.0
FPS = 5.0


class FakeWriter:
    """Stands in for ClipWriter: counts frames instead of running ffmpeg."""

    def __init__(self, path, final_path, fps, crf, on_done=None):
        self.name = final_path.name
        self.frames = 0
        self.closed = False
        self._thread = self

    def write(self, jpeg, count=1):
        self.frames += count

    def close(self):
        self.closed = True

    def join(self, timeout=None):
        pass

    def is_alive(self):
        return False


@pytest.fixture
def writers(monkeypatch):
    created = []

    def factory(*args, **kwargs):
        created.append(FakeWriter(*args, **kwargs))
        return created[-1]

    monkeypatch.setattr(recorder, "ClipWriter", factory)
    monkeypatch.setattr(recorder.shutil, "which", lambda name: "/usr/bin/" + name)
    return created


@pytest.fixture
def make_recorder(tmp_path, writers):
    def make(**kw):
        files = []
        rec = Recorder(tmp_path, **{"fps": FPS, "width": 64, "on_file": lambda: files.append(1), **kw})
        rec.notified = files
        return rec

    return make


FRAME = np.zeros((48, 64, 3), np.uint8)


def run(rec, start, end, step, detected, alarm=None):
    """Feed frames every `step` s in [start, end); `detected(t)` / `alarm(t)` give the flags."""
    alarm = alarm or detected
    n = round((end - start) / step)
    for i in range(n):
        t = start + i * step
        rec.push(FRAME, [], detected(t), alarm(t), now=T0 + t)


def test_no_recording_without_alarm(make_recorder, writers, tmp_path):
    rec = make_recorder()
    run(rec, 0, 30, 0.1, detected=lambda t: True, alarm=lambda t: False)
    assert writers == []
    assert not any((tmp_path / "outbox").iterdir())


def test_clip_has_pre_roll_and_post_roll(make_recorder, writers, tmp_path):
    rec = make_recorder(pre_roll=5, post_roll=10, max_clip=60)
    # person visible 20..25 s; the alarm confirms it 0.3 s later
    run(rec, 0, 50, 0.1, detected=lambda t: 20 <= t < 25, alarm=lambda t: 20.3 <= t < 25)
    assert [w.name for w in writers] == [f"{rec._event}_p01.mp4"]
    clip = writers[0]
    assert clip.closed and not rec.recording
    # 5 s pre-roll + 5 s person + 10 s post-roll at 5 fps
    assert clip.frames == pytest.approx(20 * FPS, abs=2)
    assert (tmp_path / "outbox" / f"{rec._event}_alarm.jpg").exists()
    assert rec.notified  # snapshot announced to the uploader


def test_long_intrusion_is_split(make_recorder, writers):
    rec = make_recorder(pre_roll=5, post_roll=10, max_clip=30)
    run(rec, 0, 100, 0.1, detected=lambda t: 10 <= t < 75)
    # 5..85 s of footage: 30 + 30 + 20 s
    assert [w.name[-7:] for w in writers] == ["p01.mp4", "p02.mp4", "p03.mp4"]
    assert all(w.closed for w in writers)
    assert [w.frames for w in writers] == [pytest.approx(s * FPS, abs=2) for s in (30, 30, 20)]


def test_slow_loop_duplicates_frames(make_recorder, writers):
    rec = make_recorder(pre_roll=0, post_roll=5, max_clip=60)
    run(rec, 0, 30, 0.5, detected=lambda t: 0 <= t < 20)  # 2 fps input
    # real duration is kept: 25 s at 5 fps
    assert writers[0].frames == pytest.approx(25 * FPS, abs=3)


def test_fast_loop_drops_frames(make_recorder, writers):
    rec = make_recorder(pre_roll=0, post_roll=5, max_clip=60)
    run(rec, 0, 30, 1 / 30, detected=lambda t: 0 <= t < 20)  # 30 fps input
    assert writers[0].frames == pytest.approx(25 * FPS, abs=2)


def test_long_stall_is_not_filled_with_copies(make_recorder, writers):
    rec = make_recorder(pre_roll=0, post_roll=60, max_clip=600)
    run(rec, 0, 5, 0.1, detected=lambda t: True)
    rec.push(FRAME, [], True, True, now=T0 + 65)  # 60 s without frames
    assert writers[0].frames == pytest.approx(5 * FPS + 1, abs=2)


def test_close_finishes_running_clip(make_recorder, writers):
    rec = make_recorder()
    run(rec, 0, 5, 0.1, detected=lambda t: True)
    assert rec.recording
    rec.close()
    assert writers[0].closed and not rec.recording


def test_new_event_after_previous_finished(make_recorder, writers):
    rec = make_recorder(pre_roll=1, post_roll=2, max_clip=60)
    run(rec, 0, 30, 0.1, detected=lambda t: 5 <= t < 7 or 20 <= t < 22)
    assert len(writers) == 2
    assert writers[0].name != writers[1].name


def test_leftover_parts_are_recovered(tmp_path, writers):
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    (tmp / "a_p01.mp4.part").write_bytes(b"x" * 5000)
    (tmp / "b_p01.mp4.part").write_bytes(b"x" * 28)  # header only, nothing to play
    Recorder(tmp_path)
    assert [p.name for p in (tmp_path / "outbox").iterdir()] == ["a_p01.mp4"]
    assert not any(tmp.iterdir())


def test_missing_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="ffmpeg"):
        Recorder(tmp_path)


def test_encoded_frame_is_scaled_to_even_size(make_recorder):
    rec = make_recorder(width=101)
    jpeg = rec._encode(np.zeros((240, 320, 3), np.uint8), [(0.1, 0.1, 0.5, 0.5, 0.9)], T0)
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img.shape[1] % 2 == 0 and img.shape[0] % 2 == 0
    assert img.shape[1] == 100


@requires_ffmpeg
def test_clip_writer_produces_playable_mp4(tmp_path):
    done = []
    jpeg = cv2.imencode(".jpg", np.full((96, 128, 3), 120, np.uint8))[1].tobytes()
    writer = ClipWriter(tmp_path / "c.mp4.part", tmp_path / "c.mp4", 5, 28, on_done=lambda: done.append(1))
    writer.write(jpeg, 10)
    writer.write(jpeg)
    writer.close()
    writer.join(30)
    assert done == [1]
    assert not (tmp_path / "c.mp4.part").exists()
    data = (tmp_path / "c.mp4").read_bytes()
    assert data[4:8] == b"ftyp"
    cap = cv2.VideoCapture(str(tmp_path / "c.mp4"))
    frames = 0
    while cap.read()[0]:
        frames += 1
    assert frames == 11


def test_pause_ends_the_clip_at_once_and_drops_the_pre_roll(make_recorder, writers, tmp_path):
    rec = make_recorder(pre_roll=5, post_roll=10, max_clip=60)
    run(rec, 0, 10, 0.2, detected=lambda t: t >= 5)
    assert rec.recording and len(writers) == 1
    rec.pause()  # disarmed: no post-roll
    assert not rec.recording and writers[0].closed
    frames_in_first = writers[0].frames
    run(rec, 10, 20, 0.2, detected=lambda t: False)  # (would be the post-roll)
    assert writers[0].frames == frames_in_first
    rec.pause()  # disarmed again: what was buffered is gone
    run(rec, 20, 21, 0.2, detected=lambda t: True)
    assert len(writers) == 2
    assert writers[1].frames == 5  # only the 5 frames after the pause, no pre-roll from before it
