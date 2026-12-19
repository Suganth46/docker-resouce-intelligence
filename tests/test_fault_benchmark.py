from benchmarks.faults import score


def test_control_false_alarm_and_first_detection():
    runs = [
        dict(scenario="cpu", alerts=[dict(metric="cpu", seconds=n) for n in (10, 3)]),
        dict(scenario="healthy", alerts=[dict(metric="memory", seconds=3)]),
        dict(scenario="oom", alerts=[]),
    ]
    assert score(runs) == dict(detected=1, false_alarms=1, missed=1, precision=0.5,
                               recall=0.5, median_detection_seconds=3)
