"""디코 에이전트 백엔드 오프라인 테스트.

네트워크·CGV·anthropic 없이 로직만 검증합니다. (모니터를 실제로 start 하면
CGV·웹훅을 때리므로 절대 하지 않습니다 — 메서드만 직접 부릅니다.)

실행: venv/bin/python tests/test_agent_system.py
"""
import os
import sys
import tempfile
from datetime import date
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.agent import MonitorAgent
from src.agent_tools import AgentTools
from src.control import MonitorController
from src.monitor import ScheduleMonitor
from src.nlu import resolve_dates, resolve_theater, resolve_time_range
from src.targets_store import TargetError, TargetStore


def _seed_config(path):
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            "notifications: {}\n"
            "targets:\n"
            "  - {name: 씨앗, type: cgv, site_no: '0013', mode: cancel,\n"
            "     screen_filter: IMAX, movie_filter: 듄-파트 3}\n"
        )


def test_target_store():
    with tempfile.TemporaryDirectory() as d:
        cfg = os.path.join(d, "config.yaml")
        store_path = os.path.join(d, "targets.json")
        _seed_config(cfg)
        s = TargetStore(store_path, seed_config=cfg)
        assert [t["name"] for t in s.list()] == ["씨앗"]      # 씨앗 반영
        assert os.path.exists(store_path)                      # 파일로 저장됨

        s.add({"name": "A", "type": "cgv", "site_no": "0199", "mode": "open"})
        assert s.get("A")["site_no"] == "0199"
        try:
            s.add({"name": "A", "type": "cgv", "site_no": "0199",
                   "mode": "open"})
            assert False, "중복인데 통과"
        except TargetError:
            pass
        try:
            s.add({"name": "B", "type": "cgv", "site_no": "0199",
                   "mode": "weird"})
            assert False, "잘못된 mode인데 통과"
        except TargetError:
            pass
        s.update("A", {"mode": "cancel"})
        assert s.get("A")["mode"] == "cancel"
        assert s.remove("A") is True
        assert s.remove("A") is False
        # 디스크에서 다시 읽어도 동일 (영속성)
        assert [t["name"] for t in TargetStore(store_path).list()] == ["씨앗"]
    print("  test_target_store PASS")


def test_monitor_live_mutation():
    m = ScheduleMonitor({"targets": [{"name": "x"}], "notifications": {},
                         "max_requests_per_minute": 60})
    m.add_target({"name": "y"})
    assert [t["name"] for t in m.targets] == ["x", "y"]
    assert m.remove_target("x") is True
    assert [t["name"] for t in m.targets] == ["y"]
    m.set_targets([{"name": "z"}])
    assert [t["name"] for t in m.targets] == ["z"]
    assert not m._stop.is_set()
    m.stop()
    assert m._stop.is_set()        # run 루프가 다음 바퀴에 빠져나감
    print("  test_monitor_live_mutation PASS")


def _tools(tmp):
    cfg = os.path.join(tmp, "config.yaml")
    _seed_config(cfg)
    store = TargetStore(os.path.join(tmp, "targets.json"), seed_config=cfg)
    ctl = MonitorController(store, {}, 60)        # start() 안 함 = 네트워크 0

    def fake_fetch(site_no, date):
        return [
            {"movNm": "듄-파트 3", "scnsNm": "IMAX관", "scnsrtTm": "2225",
             "frSeatCnt": 5, "stcnt": 624},
            {"movNm": "다른영화", "scnsNm": "일반관", "scnsrtTm": "1300",
             "frSeatCnt": 1, "stcnt": 100},
        ]
    return AgentTools(ctl, store, fetch_schedule=fake_fetch), ctl


def test_agent_tools():
    with tempfile.TemporaryDirectory() as d:
        t, ctl = _tools(d)
        # 검색 필터 (site_no + YYYYMMDD)
        res = t.search_showtimes(site_no="0013", date="20261220",
                                 movie="듄", screen="IMAX")
        assert res["count"] == 1 and res["showtimes"][0]["time"] == "22:25"
        assert res["site_no"] == "0013" and res["date"] == "20261220"
        # 극장명 + 자연어 날짜도 통함 (fake_fetch 는 인자 무시 → 2건)
        res2 = t.search_showtimes(theater="용산", date="내일")
        assert res2["site_no"] == "0013" and res2["count"] == 2
        # 추가: 극장명 + 자연어 날짜 (미기동이라 저장만) + 영속
        r = t.add_monitor(name="용산취소", theater="용산", movie="듄-파트 3",
                          mode="cancel", rows=["G", "H"], seat_no=[14, 31],
                          dates="주말", weekday=["20:00", "24:00"])
        assert r["ok"] and r["running"] is False
        assert r["added"]["site_no"] == "0013"       # 극장명이 코드로
        assert "용산취소" in ctl.status()["targets"]
        tgt = next(x for x in t.store.list() if x["name"] == "용산취소")
        assert tgt["seats"]["rows"] == ["G", "H"]
        assert tgt["time_rules"]["weekday"] == ["20:00", "24:00"]
        assert isinstance(tgt["dates"], list) and len(tgt["dates"]) == 2  # 주말→2일
        # 자연어 시간창: time="저녁" → time_range (요일 구분 없음)
        t.add_monitor(name="저녁감시", theater="강남", movie="듄",
                      mode="cancel", time="저녁")
        tgt2 = next(x for x in t.store.list() if x["name"] == "저녁감시")
        assert tgt2["time_range"] == ["18:00", "24:00"]
        assert "time" not in tgt2 and "time_rules" not in tgt2
        # weekday 자연어도 time_rules 로
        t.add_monitor(name="평일밤", theater="강남", movie="듄",
                      mode="cancel", weekday="20시 이후")
        tgt3 = next(x for x in t.store.list() if x["name"] == "평일밤")
        assert tgt3["time_rules"]["weekday"] == ["20:00", "24:00"]
        # 상태 요약에 사람이 읽을 summary 가 들어감
        st = t.monitoring_status()
        assert st["target_count"] >= 1 and "summary" in st["targets"][0]
        # 제거
        assert t.remove_monitor("용산취소")["ok"] is True
        # dispatch: 알 수 없는 툴 / 검증 에러·모르는 극장을 메시지로
        assert "error" in t.dispatch("nope", {})
        assert "error" in t.dispatch("add_monitor", {
            "name": "", "site_no": "0013", "movie": "x", "mode": "cancel"})
        assert "error" in t.dispatch("add_monitor", {
            "name": "엉뚱", "theater": "없는극장", "movie": "x", "mode": "cancel"})
    print("  test_agent_tools PASS")


def test_nlu():
    t = date(2026, 12, 17)                           # 목요일
    assert resolve_theater("용산") == "0013"          # 별칭(모호성 못박음)
    assert resolve_theater("천호") == "0199"          # 정식명 완전일치
    assert resolve_theater("강남") == "0056"          # 전체맵에서
    assert resolve_theater("0040") == "0040"         # 코드는 그대로
    try:                                             # 여러 극장에 걸리면 되물음
        resolve_theater("씨네드쉐프")
        assert False, "모호한데 통과"
    except TargetError:
        pass
    assert resolve_dates("오늘", t) == ["20261217"]
    assert resolve_dates("내일", t) == ["20261218"]
    assert resolve_dates("주말", t) == ["20261219", "20261220"]
    assert resolve_dates("다음주말", t) == ["20261226", "20261227"]
    assert resolve_dates("금요일", t) == ["20261218"]
    assert resolve_dates("월요일", t) == ["20261221"]   # 이번주 월은 지남→다음주
    assert resolve_dates("1220", t) == ["20261220"]
    assert resolve_dates("2026-12-25", t) == ["20261225"]
    assert resolve_dates("20일", t) == ["20261220"]
    assert resolve_dates("all", t) == [] and resolve_dates("", t) == []
    assert resolve_dates(["오늘", "내일"], t) == ["20261217", "20261218"]
    assert resolve_dates("내일, 주말", t) == ["20261218", "20261219", "20261220"]
    for bad in ("헛소리", "13/40"):
        try:
            resolve_dates(bad, t)
            assert False, f"{bad} 통과하면 안 됨"
        except TargetError:
            pass
    try:
        resolve_theater("부산극장")
        assert False, "모르는 극장 통과하면 안 됨"
    except TargetError:
        pass
    print("  test_nlu PASS")


def test_nlu_time():
    rt = resolve_time_range
    assert rt("저녁") == ["18:00", "24:00"]
    assert rt("밤") == ["20:00", "24:00"]
    assert rt("심야") == ["22:00", "26:00"]
    assert rt("오후") == ["12:00", "18:00"]
    assert rt("20시 이후") == ["20:00", "24:00"]
    assert rt("20시부터") == ["20:00", "24:00"]
    assert rt("20시 이전") == ["00:00", "20:00"]
    assert rt("13:00~24:00") == ["13:00", "24:00"]
    assert rt("13시부터 24시까지") == ["13:00", "24:00"]
    assert rt("8시반") == ["08:30", "24:00"]      # 단일=이후, 반=30분
    assert rt("20시") == ["20:00", "24:00"]
    assert rt(["20:00", "24:00"]) == ["20:00", "24:00"]
    assert rt("아무때나") is None and rt("") is None and rt(None) is None
    for bad in ("헛소리", "99시"):
        try:
            rt(bad)
            assert False, f"{bad} 통과하면 안 됨"
        except TargetError:
            pass
    print("  test_nlu_time PASS")


def test_agent_loop():
    with tempfile.TemporaryDirectory() as d:
        tools, _ = _tools(d)

        # tool_use(list_targets) → 그 다음 text, 두 번 호출되는 가짜 클라이언트
        calls = {"n": 0}

        class FakeClient:
            class messages:
                @staticmethod
                def create(**kw):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        return SimpleNamespace(content=[SimpleNamespace(
                            type="tool_use", name="monitoring_status",
                            input={}, id="t1")])
                    return SimpleNamespace(content=[SimpleNamespace(
                        type="text", text="지금 감시 안 돌고 있어요.")])

        agent = MonitorAgent(tools, client=FakeClient())
        out = agent.send("상태 알려줘")
        assert out == "지금 감시 안 돌고 있어요."
        assert calls["n"] == 2                    # 툴 1번 → 답 1번
        # tool_result 가 대화에 들어갔는지
        assert any(isinstance(msg["content"], list)
                   and msg["content"][0].get("type") == "tool_result"
                   for msg in agent.messages if msg["role"] == "user"
                   and isinstance(msg["content"], list))
    print("  test_agent_loop PASS")


if __name__ == "__main__":
    test_target_store()
    test_monitor_live_mutation()
    test_nlu()
    test_nlu_time()
    test_agent_tools()
    test_agent_loop()
    print("ALL PASS")
