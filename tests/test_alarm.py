from app.alarm import CLEAR, INTRUSION, Alarm


def make(**kw):
    return Alarm(**{"threshold": 0.5, "alarm_frames": 3, "clear_frames": 4, "clear_margin": 0.1, **kw})


def feed(alarm, scores):
    return [alarm.update(s) for s in scores]


def test_raises_after_consecutive_hits():
    alarm = make()
    assert feed(alarm, [0.6, 0.6]) == [None, None]
    assert alarm.state == CLEAR
    assert alarm.update(0.5) == INTRUSION  # threshold is inclusive
    assert alarm.state == INTRUSION


def test_single_miss_resets_hit_streak():
    alarm = make()
    feed(alarm, [0.9, 0.9, 0.1, 0.9, 0.9])
    assert alarm.state == CLEAR
    assert alarm.update(0.9) == INTRUSION


def test_clears_after_consecutive_misses_below_margin():
    alarm = make()
    feed(alarm, [0.9] * 3)
    assert feed(alarm, [0.3] * 3) == [None] * 3
    assert alarm.update(0.3) == CLEAR
    assert alarm.state == CLEAR


def test_hysteresis_band_keeps_alarm_on():
    alarm = make()
    feed(alarm, [0.9] * 3)
    # 0.45 is below the on threshold but above the off threshold (0.4): not a miss
    assert feed(alarm, [0.45] * 20) == [None] * 20
    assert alarm.state == INTRUSION


def test_detection_resets_miss_streak():
    alarm = make()
    feed(alarm, [0.9] * 3)
    feed(alarm, [0.1, 0.1, 0.1, 0.9, 0.1, 0.1, 0.1])
    assert alarm.state == INTRUSION
    assert alarm.update(0.1) == CLEAR


def test_new_alarm_needs_full_streak_again():
    alarm = make()
    feed(alarm, [0.9] * 3 + [0.1] * 4)
    assert alarm.state == CLEAR
    assert feed(alarm, [0.9, 0.9]) == [None, None]


def test_off_threshold_not_negative():
    assert make(threshold=0.05, clear_margin=0.1).off_threshold == 0.0


def test_name_in_log(caplog):
    alarm = make(alarm_frames=1, name="Motion alarm")
    alarm.update(1.0)
    assert "Motion alarm state -> INTRUSION" in caplog.text
