from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from nsbot.config import CheckinCfg
from nsbot.pipeline.checkin import is_checkin_due, run_checkin, scheduled_checkin_minutes
from nsbot.pipeline.runner import Runner
from nsbot.store.db import session_scope
from nsbot.store.repo import get_kv
from nsbot.timeutil import tz

from .test_generator import FakeLLM


def _local(hour: int = 9, minute: int = 0) -> datetime:
    return datetime(2026, 12, 23, hour, minute, tzinfo=tz("Asia/Shanghai"))


class FakeCheckinClient:
    def __init__(self, record=None, post_record=None, resp=None, error: Exception | None = None):
        self.record = record
        self.post_record = post_record
        self.resp = resp or {"success": True, "message": "签到成功，获得鸡腿 7 个", "current": 123}
        self.error = error
        self.status_calls = 0
        self.attendance_calls: list[bool] = []

    def attendance_status(self):
        self.status_calls += 1
        if self.error:
            raise self.error
        record = self.record if self.status_calls == 1 else self.post_record
        return {"list": [], "record": record, "order": 5, "total": 1}

    def attendance(self, *, random_mode: bool = True):
        self.attendance_calls.append(random_mode)
        if self.error:
            raise self.error
        return self.resp


def test_checkin_random_success_saves_state(db, cfg):
    _, factory = db
    cfg.checkin.enabled = True
    cfg.checkin.random = True
    cfg.checkin.time = "08:30"
    client = FakeCheckinClient(post_record={"gain": 7})
    res = run_checkin(cfg, factory, client, now=_local(9, 0))
    assert res is not None and res.status == "done"
    assert res.gain == 7 and res.coin == 123
    assert res.random_mode is True
    assert client.attendance_calls == [True]
    with session_scope(factory) as s:
        state = get_kv(s, "checkin_state")
    assert state["date"] == "2026-12-23"
    assert state["status"] == "done"
    assert state["random"] is True
    assert state["gain"] == 7


def test_checkin_uses_gain_from_response(db, cfg):
    _, factory = db
    cfg.checkin.enabled = True
    client = FakeCheckinClient(
        resp={"success": True, "message": "今天的签到收益是5个鸡腿", "gain": 5, "current": 279}
    )
    res = run_checkin(cfg, factory, client, now=_local(9, 0))
    assert res is not None and res.status == "done"
    assert res.gain == 5 and res.coin == 279


def test_checkin_not_due_before_scheduled_time(db, cfg):
    _, factory = db
    cfg.checkin.enabled = True
    cfg.checkin.time = "08:30"
    client = FakeCheckinClient()
    assert run_checkin(cfg, factory, client, now=_local(8, 29)) is None
    assert client.status_calls == 0
    assert client.attendance_calls == []


def test_checkin_already_signed_skips_post(db, cfg):
    _, factory = db
    cfg.checkin.enabled = True
    client = FakeCheckinClient(record={"gain": 5})
    res = run_checkin(cfg, factory, client, now=_local(9, 0))
    assert res is not None and res.status == "already"
    assert res.gain == 5
    assert client.attendance_calls == []
    with session_scope(factory) as s:
        state = get_kv(s, "checkin_state")
    assert state["status"] == "done"
    assert state["gain"] == 5


def test_checkin_failure_schedules_retry(db, cfg):
    _, factory = db
    cfg.checkin.enabled = True
    cfg.checkin.time = "08:30"
    cfg.checkin.retry_minutes = 30
    client = FakeCheckinClient(resp={"success": False, "message": "服务繁忙"})
    res = run_checkin(cfg, factory, client, now=_local(9, 0))
    assert res is not None and res.status == "failed"
    assert client.attendance_calls == [True]
    with session_scope(factory) as s:
        state = get_kv(s, "checkin_state")
    assert state["status"] == "failed"
    assert state["attempts"] == 1
    assert state["next_retry_at"]

    # 重试时间未到：不发起网络请求
    client2 = FakeCheckinClient()
    assert run_checkin(cfg, factory, client2, now=_local(9, 10)) is None
    assert client2.status_calls == 0

    # 重试时间已到：再次尝试并累计次数
    res2 = run_checkin(cfg, factory, client2, now=_local(9, 31))
    assert res2 is not None and res2.status == "done"
    with session_scope(factory) as s:
        state2 = get_kv(s, "checkin_state")
    assert state2["status"] == "done"
    assert state2["attempts"] == 1


def test_checkin_message_already_counts_as_done(db, cfg):
    _, factory = db
    cfg.checkin.enabled = True
    client = FakeCheckinClient(resp={"success": False, "message": "今天已经签到过了"})
    res = run_checkin(cfg, factory, client, now=_local(9, 0))
    assert res is not None and res.status == "already"
    with session_scope(factory) as s:
        assert get_kv(s, "checkin_state")["status"] == "done"


def test_checkin_repeat_message_counts_as_done(db, cfg):
    _, factory = db
    cfg.checkin.enabled = True
    client = FakeCheckinClient(resp={"success": False, "message": "今天已完成签到，请勿重复操作"})
    res = run_checkin(cfg, factory, client, now=_local(9, 0))
    assert res is not None and res.status == "already"
    with session_scope(factory) as s:
        assert get_kv(s, "checkin_state")["status"] == "done"


def test_checkin_disabled_returns_none(db, cfg):
    _, factory = db
    cfg.checkin.enabled = False
    client = FakeCheckinClient()
    assert run_checkin(cfg, factory, client, now=_local(9, 0)) is None
    assert client.status_calls == 0


def test_checkin_force_ignores_time_and_config_disabled(db, cfg):
    _, factory = db
    cfg.checkin.enabled = False
    client = FakeCheckinClient(post_record={"gain": 9})
    res = run_checkin(cfg, factory, client, force=True, now=_local(1, 0))
    assert res is not None and res.status == "done"
    assert res.gain == 9


def test_runner_runs_checkin_once_per_day(db, cfg):
    _, factory = db
    cfg.checkin.enabled = True
    cfg.checkin.time = "00:00"
    cfg.checkin.random = True
    client = FakeCheckinClient(post_record={"gain": 6})
    runner = Runner(cfg, factory, llm=FakeLLM([]), client=client)
    runner._next_poll = float("inf")
    runner._maybe_checkin()
    assert client.attendance_calls == [True]
    runner._next_checkin_check = 0.0
    runner._maybe_checkin()
    assert client.attendance_calls == [True]
    with session_scope(factory) as s:
        assert get_kv(s, "checkin_state")["status"] == "done"


def test_checkin_time_validation():
    with pytest.raises(ValidationError):
        CheckinCfg(time="25:00")
    with pytest.raises(ValidationError):
        CheckinCfg(time="8:30")
    assert CheckinCfg(time="08:30").time == "08:30"


def test_random_time_mode_picks_deterministic_time_in_window():
    c = CheckinCfg(enabled=True, time_mode="random", random_window=["08:00", "10:00"])
    day = _local(0, 0)
    target = scheduled_checkin_minutes(c, day)
    assert 8 * 60 <= target <= 10 * 60
    assert scheduled_checkin_minutes(c, day) == target
    target_at = day.replace(hour=target // 60, minute=target % 60)
    assert is_checkin_due(c, {}, target_at - timedelta(minutes=1)) is False
    assert is_checkin_due(c, {}, target_at) is True
    next_day = day + timedelta(days=1)
    assert 8 * 60 <= scheduled_checkin_minutes(c, next_day) <= 10 * 60


def test_checkin_random_window_validation():
    with pytest.raises(ValidationError):
        CheckinCfg(random_window=["10:00", "08:00"])
    with pytest.raises(ValidationError):
        CheckinCfg(random_window=["08:00"])
    with pytest.raises(ValidationError):
        CheckinCfg(random_window=["08:00", "8:30"])
    assert CheckinCfg(random_window=["08:00", "10:00"]).random_window == ["08:00", "10:00"]


def test_is_checkin_due_respects_max_attempts():
    c = CheckinCfg(enabled=True, time="08:30", max_attempts=2)
    now = _local(9, 0)
    state = {"date": "2026-12-23", "status": "failed", "attempts": 2}
    assert is_checkin_due(c, state, now) is False
    state["attempts"] = 1
    assert is_checkin_due(c, state, now) is True
