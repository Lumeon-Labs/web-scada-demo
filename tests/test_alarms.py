from scada.alarms import AlarmEngine, TagSpec
from scada.config import Limit

SPECS = {"temperature": TagSpec("Temperature", "C", deadband=1.0, decimals=1)}
LIMITS = {"temperature": Limit(low=20, high=80)}


def run(engine, v, ts, **kw):
    return engine.evaluate("d1", {"temperature": v}, LIMITS, SPECS, ts, **kw)


def actions(events):
    return [(e.action, e.alarm.kind) for e in events]


def test_no_alarm_inside_limits():
    assert run(AlarmEngine(), 50, 1) == []


def test_high_raises_once_not_repeatedly():
    e = AlarmEngine()
    assert actions(run(e, 85, 1)) == [("raise", "high")]
    assert run(e, 86, 2) == []  # still high: no duplicate
    assert len(e.active) == 1


def test_high_clears_only_below_limit_minus_deadband():
    e = AlarmEngine()
    run(e, 85, 1)
    assert run(e, 79.5, 2) == []  # under the limit but inside the 1.0 deadband
    assert actions(run(e, 78.9, 3)) == [("clear", "high")]


def test_low_alarm_and_clear():
    e = AlarmEngine()
    assert actions(run(e, 10, 1)) == [("raise", "low")]
    assert run(e, 20.5, 2) == []
    assert actions(run(e, 21.5, 3)) == [("clear", "low")]


def test_low_inhibited_while_machine_stopped():
    e = AlarmEngine()
    assert run(e, 10, 1, running=False) == []
    # and a low alarm that was active clears when the machine stops
    run(e, 10, 2, running=True)
    assert actions(run(e, 10, 3, running=False)) == [("clear", "low")]


def test_high_not_inhibited_when_stopped():
    assert actions(run(AlarmEngine(), 90, 1, running=False)) == [("raise", "high")]


def test_device_fault_raises_and_clears():
    e = AlarmEngine()
    assert actions(run(e, 50, 1, faulted=True)) == [("raise", "fault")]
    assert actions(run(e, 50, 2, faulted=False)) == [("clear", "fault")]


def test_comm_lost_cycle():
    e = AlarmEngine()
    assert actions(e.comm_lost("d1", 1)) == [("raise", "comm_lost")]
    assert e.comm_lost("d1", 2) == []
    assert actions(e.comm_restored("d1", 3)) == [("clear", "comm_lost")]
    assert e.comm_restored("d1", 4) == []


def test_alarm_message_contains_value_and_limit():
    (ev,) = run(AlarmEngine(), 85.25, 1)
    assert "HIGH" in ev.alarm.message and "85.2" in ev.alarm.message and "80.0" in ev.alarm.message


def test_unset_limit_side_is_ignored():
    e = AlarmEngine()
    only_high = {"temperature": Limit(low=None, high=80)}
    assert e.evaluate("d1", {"temperature": -50}, only_high, SPECS, 1) == []


def test_reset_device_drops_value_alarms_only():
    e = AlarmEngine()
    run(e, 90, 1)
    e.comm_lost("d1", 1)
    cleared = e.reset_device("d1", 2)
    assert actions(cleared) == [("clear", "high")]
    assert ("d1", None, "comm_lost") in e.active


def test_low_inhibited_during_startup_ramp():
    e = AlarmEngine(startup_inhibit_s=20)
    assert run(e, 5, 100, running=True) == []      # machine just started, still ramping up
    assert run(e, 5, 110, running=True) == []
    assert actions(run(e, 5, 121, running=True)) == [("raise", "low")]  # 21 s later: real problem


def test_startup_timer_restarts_after_a_stop():
    e = AlarmEngine(startup_inhibit_s=20)
    run(e, 50, 0)
    run(e, 50, 100, running=False)                 # stopped
    assert run(e, 5, 101, running=True) == []     # restarted: inhibit window again
    assert actions(run(e, 5, 125, running=True)) == [("raise", "low")]
