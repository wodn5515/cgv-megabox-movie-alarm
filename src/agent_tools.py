"""디코 에이전트가 호출하는 툴 모음.

유저가 디코 채널에서 "용산 아이맥스 듄3 주말 저녁 2연석 감시해줘" 처럼 말하면
LLM(src/agent.py)이 이 툴들을 순서대로 불러(검색→추가→시작) 처리합니다.
각 메서드는 사람이 읽을 수 있는 dict/문자열을 돌려주고, 잘못된 입력은
TargetError 메시지로 돌려줘 LLM이 사용자에게 되물을 수 있게 합니다.

CGV 조회(search_showtimes)는 주입된 fetch 함수를 씁니다. serve.py 는 모니터의
RPM 제한을 공유하는 fetch 를 넘겨, 조회가 감시와 겹쳐도 429를 피합니다.
"""
from __future__ import annotations

from src import cgv_client
from src.control import MonitorController
from src.nlu import (known_theaters, resolve_dates, resolve_theater,
                     resolve_time_range)
from src.targets_store import TargetError, TargetStore


def _fmt_time(raw: str) -> str:
    """CGV scnsrtTm('2225') → '22:25'. 심야 24:00/25:00 표기는 그대로 둡니다."""
    return f"{raw[:2]}:{raw[2:]}" if len(raw) == 4 else raw


def _fmt_dates(dates) -> str:
    """dates 필드를 사람이 읽을 한 조각으로."""
    if not dates or dates == "all":
        return "전체"
    if isinstance(dates, dict):
        return f"{dates.get('from', '?')}~{dates.get('to', '?')}"
    if isinstance(dates, (list, tuple)):
        return ",".join(str(d) for d in dates) if len(dates) <= 4 else f"{len(dates)}일"
    return str(dates)


def _summarize_target(t: dict) -> dict:
    """타겟 dict → 디코에 그대로 보여줄 수 있는 요약."""
    mode = {"cancel": "취소표", "open": "오픈런"}.get(t.get("mode"), t.get("mode"))
    seats = t.get("seats") or {}
    bits = [t.get("screen_filter"), t.get("movie_filter"), _fmt_dates(t.get("dates"))]
    if seats.get("min_consecutive"):
        bits.append(f"{seats['min_consecutive']}연석")
    return {
        "name": t.get("name"),
        "mode": mode,
        "site_no": t.get("site_no"),
        "summary": " · ".join(str(b) for b in bits if b),
    }


def build_target(name: str, site_no: str, movie: str, *,
                 screen: str = "IMAX", mode: str = "cancel",
                 rows: list[str] | None = None,
                 seat_no: list[int] | None = None,
                 min_consecutive: int = 2, tickets: int | None = None,
                 dates="all", weekday: list[str] | None = None,
                 weekend: list[str] | None = None,
                 time_range: list[str] | None = None,
                 auto_book: bool = True, auto_pay: bool = True,
                 auto_book_once: bool = False, pay_timeout_sec: int = 240,
                 repeat_alert_sec: int = 60, type: str = "cgv") -> dict:
    """친숙한 인자들을 config.yaml 타겟 스키마로 조립합니다."""
    target: dict = {
        "name": name, "type": type, "site_no": site_no, "mode": mode,
        "dates": dates, "screen_filter": screen, "movie_filter": movie,
        "tickets": tickets or min_consecutive,
        "auto_book": auto_book, "auto_pay": auto_pay,
        "auto_book_once": auto_book_once, "pay_timeout_sec": pay_timeout_sec,
    }
    if mode == "cancel":
        target["repeat_alert_sec"] = repeat_alert_sec
    if rows or seat_no:
        target["seats"] = {
            "rows": rows or [],
            "seat_no": seat_no or [],
            "min_consecutive": min_consecutive,
        }
    if weekday or weekend:
        target["time_rules"] = {}
        if weekday:
            target["time_rules"]["weekday"] = weekday
        if weekend:
            target["time_rules"]["weekend"] = weekend
    elif time_range:
        target["time_range"] = time_range
    return target


class AgentTools:
    def __init__(self, controller: MonitorController, store: TargetStore,
                 fetch_schedule=cgv_client.fetch_schedule):
        self.ctl = controller
        self.store = store
        self._fetch = fetch_schedule

    # ---- 조회 ----
    def search_showtimes(self, date: str, site_no: str = "", theater: str = "",
                         movie: str = "", screen: str = "") -> dict:
        """극장·날짜의 회차를 조회해 (영화/상영관/시간/잔여)로 간추립니다.

        극장은 site_no(0013) 또는 theater("용산") 중 아무거나, 날짜는
        자연어("내일")도 됩니다. 여러 날이 나오면 첫 날짜를 조회합니다.
        """
        if not site_no:
            site_no = resolve_theater(theater)
        ymds = resolve_dates(date)
        if not ymds:
            raise TargetError(f"'{date}' 는 특정 날짜가 아닙니다. 예: 내일, 금요일, 1220")
        ymd = ymds[0]
        rows = []
        for s in self._fetch(site_no, ymd):
            mv, sc = s.get("movNm", ""), s.get("scnsNm", "")
            if movie and movie.upper() not in mv.upper():
                continue
            if screen and screen.upper() not in sc.upper():
                continue
            rows.append({
                "time": _fmt_time(s.get("scnsrtTm", "")),
                "screen": sc, "movie": mv,
                "free": s.get("frSeatCnt"), "total": s.get("stcnt"),
            })
        return {"site_no": site_no, "date": ymd, "count": len(rows), "showtimes": rows}

    # ---- 타겟 CRUD ----
    def list_targets(self) -> list[dict]:
        return [_summarize_target(t) for t in self.store.list()]

    def add_monitor(self, theater: str = "", **kw) -> dict:
        """감시 타겟을 만들어 저장하고, 모니터가 켜져 있으면 라이브로 넣습니다.

        극장은 theater("용산")로 줘도 site_no 로 바뀝니다. dates 자연어 OK.
        """
        if theater and not kw.get("site_no"):
            kw["site_no"] = resolve_theater(theater)
        if "dates" in kw:
            kw["dates"] = resolve_dates(kw["dates"]) or "all"
        for k in ("weekday", "weekend", "time_range"):   # 자연어 시간창 허용
            if kw.get(k) is not None:
                rng = resolve_time_range(kw[k])
                kw[k] = rng if rng else None
                if rng is None:
                    kw.pop(k)
        time_nl = kw.pop("time", None)                    # 요일 구분 없는 단일 시간창
        if time_nl and not (kw.get("weekday") or kw.get("weekend")):
            rng = resolve_time_range(time_nl)
            if rng:
                kw["time_range"] = rng
        target = build_target(**kw)
        saved = self.ctl.add_target(target)   # 내부에서 validate
        return {"ok": True, "added": _summarize_target(saved),
                "running": self.ctl.is_running()}

    def remove_monitor(self, name: str) -> dict:
        removed = self.ctl.remove_target(name)
        return {"ok": removed,
                "message": f"'{name}' 제거됨" if removed
                else f"'{name}' 가 없습니다"}

    # ---- 모니터 on/off ----
    def start_monitoring(self) -> dict:
        started = self.ctl.start()
        return {"ok": True, "started": started,
                "message": "감시 시작" if started else "이미 돌고 있음"}

    def stop_monitoring(self) -> dict:
        stopped = self.ctl.stop()
        return {"ok": True, "stopped": stopped,
                "message": "감시 중지" if stopped else "돌고 있지 않았음"}

    def monitoring_status(self) -> dict:
        targets = [_summarize_target(t) for t in self.store.list()]
        return {"running": self.ctl.is_running(),
                "target_count": len(targets), "targets": targets}

    # ---- LLM 디스패치 ----
    def dispatch(self, name: str, args: dict):
        """LLM tool_use 를 실제 메서드로 연결합니다. 실패는 메시지로 돌려줍니다."""
        fn = getattr(self, name, None)
        if not callable(fn) or name.startswith("_") or name == "dispatch":
            return {"error": f"알 수 없는 툴: {name}"}
        try:
            return fn(**(args or {}))
        except TargetError as e:
            return {"error": str(e)}
        except Exception as e:  # noqa: BLE001  LLM에 원인 전달
            return {"error": f"{type(e).__name__}: {e}"}


# Anthropic Messages API tool-use 스키마. src/agent.py 가 이대로 넘깁니다.
SCHEMAS = [
    {
        "name": "search_showtimes",
        "description": "극장과 날짜의 상영 회차를 조회한다. 영화/상영관 키워드로 "
                       "거를 수 있다. 타겟을 추가하기 전에 원하는 회차·상영관이 "
                       "실제로 있는지 확인하는 용도. 극장은 theater(극장명)나 "
                       "site_no 중 아무거나, 날짜는 자연어도 된다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "theater": {"type": "string", "description": "극장명, 예: 용산/천호/왕십리"},
                "site_no": {"type": "string", "description": "CGV 극장 코드 (예 0013)"},
                "date": {"type": "string",
                         "description": "YYYYMMDD 또는 자연어(내일, 금요일, 1220)"},
                "movie": {"type": "string"},
                "screen": {"type": "string", "description": "예: IMAX"},
            },
            "required": ["date"],
        },
    },
    {
        "name": "list_targets",
        "description": "현재 감시 중인 타겟 목록을 돌려준다.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "add_monitor",
        "description": "감시 타겟을 추가한다. 추가 전에 search_showtimes 로 "
                       "회차·상영관을 확인하고, name 은 사람이 알아볼 수 있게 짓는다. "
                       "극장은 theater(극장명)나 site_no 중 하나는 꼭 준다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "theater": {"type": "string", "description": "극장명, 예: 용산"},
                "site_no": {"type": "string", "description": "극장 코드(theater 대신)"},
                "movie": {"type": "string", "description": "movie_filter 키워드"},
                "screen": {"type": "string", "description": "기본 IMAX"},
                "mode": {"type": "string", "enum": ["cancel", "open"],
                         "description": "cancel=취소표, open=오픈런"},
                "rows": {"type": "array", "items": {"type": "string"},
                         "description": "좌석 열, 예 [\"G\",\"H\"]"},
                "seat_no": {"type": "array", "items": {"type": "integer"},
                            "description": "좌석 번호 범위 [lo, hi]"},
                "min_consecutive": {"type": "integer", "description": "연석 수"},
                "tickets": {"type": "integer"},
                "dates": {"description": "all, 또는 자연어(주말, 내일, 금요일), "
                                         "또는 {from,to}, 또는 [YYYYMMDD...]"},
                "time": {"type": "string",
                         "description": "요일 구분 없는 시간창(자연어): 저녁, 밤, "
                                        "심야, 20시 이후, 13:00~24:00. 평일/주말 "
                                        "다르면 이건 비우고 weekday/weekend 사용"},
                "weekday": {"description": "평일 시간창 — [lo,hi] 또는 자연어"
                                           "(저녁, 20시 이후). 예 [\"20:00\",\"24:00\"]"},
                "weekend": {"description": "주말·공휴일 시간창 — [lo,hi] 또는 자연어"},
                "auto_book": {"type": "boolean"},
                "auto_pay": {"type": "boolean"},
            },
            "required": ["name", "movie", "mode"],
        },
    },
    {
        "name": "remove_monitor",
        "description": "이름으로 감시 타겟을 제거한다.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "start_monitoring",
        "description": "모니터링을 시작(재가동)한다.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "stop_monitoring",
        "description": "모니터링을 중지한다(타겟은 그대로 저장돼 있음).",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "monitoring_status",
        "description": "모니터가 돌고 있는지와 타겟 수를 돌려준다.",
        "input_schema": {"type": "object", "properties": {}},
    },
]
