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
from src.nlu import (find_theaters, known_theaters, resolve_dates,
                     resolve_theater, resolve_time_range)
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
    out = {
        "name": t.get("name"),
        "mode": mode,
        "site_no": t.get("site_no"),
        "summary": " · ".join(str(b) for b in bits if b),
    }
    if t.get("enabled", True) is False:
        out["paused"] = True
    return out


_UNSET = object()          # "안 줌" 과 "null(제한없음)" 을 구분하는 센티넬
_NO_LIMIT = {"없음", "제한없음", "무제한", "상관없음", "무", "none", "full"}


def _resolve_next_off(v):
    """weekend_next_off 값: None/'제한없음' → None(심야 끝까지), 아니면 시간창."""
    if v is None:
        return None
    if isinstance(v, str) and v.strip() in _NO_LIMIT:
        return None
    return resolve_time_range(v)


def build_target(name: str, site_no: str, movie: str, *,
                 screen: str = "IMAX", mode: str = "cancel",
                 rows: list[str] | None = None,
                 seat_no: list[int] | None = None,
                 min_consecutive: int = 2, tickets: int | None = None,
                 dates="all", weekday: list[str] | None = None,
                 weekend: list[str] | None = None,
                 time_range: list[str] | None = None,
                 weekend_next_off=_UNSET,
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
    if weekday or weekend or weekend_next_off is not _UNSET:
        rules: dict = {}
        if weekday:
            rules["weekday"] = weekday
        if weekend:
            rules["weekend"] = weekend
        if weekend_next_off is not _UNSET:
            rules["weekend_next_off"] = weekend_next_off
        target["time_rules"] = rules
    elif time_range:
        target["time_range"] = time_range
    return target


def _patch_from_inputs(kw: dict) -> dict:
    """친숙한 입력(add_monitor 와 같은 이름)을 저장 스키마 부분 patch 로.

    준 필드만 담는다. 이름 매핑은 build_target 과 같다(movie→movie_filter,
    weekday/weekend→time_rules). 중첩 dict(time_rules·seats)의 '나머지 보존'은
    호출부(update_monitor)가 기존과 병합해 처리한다.
    """
    patch: dict = {}
    if kw.get("theater") and not kw.get("site_no"):
        patch["site_no"] = resolve_theater(kw["theater"])
    if kw.get("site_no"):
        patch["site_no"] = kw["site_no"]
    if kw.get("movie") is not None:
        patch["movie_filter"] = kw["movie"]
    if kw.get("screen") is not None:
        patch["screen_filter"] = kw["screen"]
    if kw.get("mode") is not None:
        patch["mode"] = kw["mode"]
    if kw.get("dates") is not None:
        patch["dates"] = resolve_dates(kw["dates"]) or "all"
    for b in ("auto_book", "auto_pay", "tickets"):
        if kw.get(b) is not None:
            patch[b] = kw[b]
    seats = {}
    if kw.get("rows") is not None:
        seats["rows"] = kw["rows"]
    if kw.get("seat_no") is not None:
        seats["seat_no"] = kw["seat_no"]
    if kw.get("min_consecutive") is not None:
        seats["min_consecutive"] = kw["min_consecutive"]
    if seats:
        patch["seats"] = seats
    wd = resolve_time_range(kw["weekday"]) if kw.get("weekday") is not None else None
    we = resolve_time_range(kw["weekend"]) if kw.get("weekend") is not None else None
    if wd or we:
        rules = {}
        if wd:
            rules["weekday"] = wd
        if we:
            rules["weekend"] = we
        patch["time_rules"] = rules
        patch["time_range"] = None            # 요일별로 바꾸면 단일 시간창은 비움
    elif kw.get("time") is not None:
        rng = resolve_time_range(kw["time"])
        if rng:
            patch["time_range"] = rng
            patch["time_rules"] = None         # 단일로 바꾸면 요일별 규칙은 비움
    if "weekend_next_off" in kw:               # 휴일 전날 규칙(null=제한없음)
        rules = patch.get("time_rules")
        rules = dict(rules) if isinstance(rules, dict) else {}
        rules["weekend_next_off"] = _resolve_next_off(kw["weekend_next_off"])
        patch["time_rules"] = rules
        patch["time_range"] = None
    return patch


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

    def find_theater(self, query: str) -> dict:
        """극장명 일부로 CGV 극장 코드 후보를 찾습니다(add_monitor 전 확인용)."""
        hits = find_theaters(query)
        return {"query": query, "count": len(hits), "theaters": hits}

    # ---- 타겟 CRUD ----
    def list_targets(self) -> list[dict]:
        return [_summarize_target(t) for t in self.store.list()]

    def get_target(self, name: str) -> dict:
        """타겟 하나의 전체 설정(시간창·좌석·날짜 등)을 그대로 돌려줍니다."""
        t = self.store.get(name)
        if not t:
            return {"error": f"'{name}' 가 없습니다"}
        return {"target": t, "summary": _summarize_target(t)}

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
        if "weekend_next_off" in kw:                      # null/'제한없음' 허용
            kw["weekend_next_off"] = _resolve_next_off(kw["weekend_next_off"])
        time_nl = kw.pop("time", None)                    # 요일 구분 없는 단일 시간창
        if time_nl and not (kw.get("weekday") or kw.get("weekend")):
            rng = resolve_time_range(time_nl)
            if rng:
                kw["time_range"] = rng
        target = build_target(**kw)
        saved = self.ctl.add_target(target)   # 내부에서 validate
        return {"ok": True, "added": _summarize_target(saved),
                "running": self.ctl.is_running()}

    def update_monitor(self, name: str, **kw) -> dict:
        """기존 타겟의 일부 필드만 고칩니다. 라이브(재시작 없이) 반영됩니다.

        시간만 바꿀 때 특히 유용: time(단일 시간창) 또는 weekday/weekend(요일별).
        그 밖에 dates·극장·screen·movie·좌석·tickets·auto_book/pay 도 가능.
        """
        cur = self.store.get(name)
        if not cur:
            return {"error": f"'{name}' 가 없습니다"}
        patch = _patch_from_inputs(kw)
        if not patch:
            return {"error": "바꿀 내용이 없습니다. (time/weekday/weekend/dates 등)"}
        for key in ("time_rules", "seats"):   # 부분 수정이 나머지를 지우지 않게 병합
            if patch.get(key) and cur.get(key):
                patch[key] = {**cur[key], **patch[key]}
        updated = self.ctl.update_target(name, patch)
        return {"ok": True, "updated": _summarize_target(updated),
                "running": self.ctl.is_running()}

    def remove_monitor(self, name: str) -> dict:
        removed = self.ctl.remove_target(name)
        return {"ok": removed,
                "message": f"'{name}' 제거됨" if removed
                else f"'{name}' 가 없습니다"}

    def pause_target(self, name: str) -> dict:
        """타겟을 지우지 않고 잠깐 끕니다(설정 유지, 재개 가능)."""
        if not self.store.get(name):
            return {"error": f"'{name}' 가 없습니다"}
        self.ctl.set_enabled(name, False)
        return {"ok": True, "paused": name}

    def resume_target(self, name: str) -> dict:
        """일시정지한 타겟을 다시 켭니다."""
        if not self.store.get(name):
            return {"error": f"'{name}' 가 없습니다"}
        self.ctl.set_enabled(name, True)
        return {"ok": True, "resumed": name}

    # ---- 모니터 on/off ----
    def start_monitoring(self) -> dict:
        started = self.ctl.start()
        return {"ok": True, "started": started,
                "message": "감시 시작" if started else "이미 돌고 있음"}

    def stop_monitoring(self) -> dict:
        stopped = self.ctl.stop()
        return {"ok": True, "stopped": stopped,
                "message": "감시 중지" if stopped else "돌고 있지 않았음"}

    def restart_monitoring(self) -> dict:
        """모니터를 멈췄다 다시 켭니다(상태 초기화). 설정 꼬였을 때용."""
        self.ctl.restart()
        return {"ok": True, "message": "재시작됨", "running": self.ctl.is_running()}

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
                "weekend_next_off": {"description": "'다음날도 쉬는 날'인 주말·공휴일 "
                                     "시간창 — [lo,hi] 또는 자연어. null/\"제한없음\" "
                                     "이면 시간 제한 없음(심야 끝까지)"},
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
    {
        "name": "find_theater",
        "description": "극장명 일부로 CGV 극장 코드 후보를 찾는다. 극장명이 "
                       "모호할 때 add_monitor 전에 확인용으로 쓴다.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "예: 용산, 강남"}},
            "required": ["query"],
        },
    },
    {
        "name": "get_target",
        "description": "타겟 하나의 전체 설정(시간창·좌석·날짜 등)을 보여준다. "
                       "수정 전에 지금 값이 뭔지 확인할 때.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "update_monitor",
        "description": "기존 감시 타겟의 일부만 수정한다(재시작 없이 라이브 반영). "
                       "시간만 바꿀 때 쓴다: time(단일 시간창) 또는 weekday/weekend. "
                       "name 은 필수, 바꿀 필드만 준다. 준 요일만 바뀌고 나머지는 유지.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "time": {"type": "string",
                         "description": "요일 구분 없는 시간창(자연어): 저녁, 밤, "
                                        "20시 이후, 13:00~24:00"},
                "weekday": {"description": "평일 시간창 — [lo,hi] 또는 자연어"},
                "weekend": {"description": "주말·공휴일 시간창 — [lo,hi] 또는 자연어"},
                "weekend_next_off": {"description": "'다음날도 쉬는 날'인 주말·공휴일 "
                                     "시간창 — [lo,hi]/자연어, null/\"제한없음\"=심야 끝까지"},
                "dates": {"description": "all, 자연어(주말/내일/금요일), {from,to}, [YYYYMMDD...]"},
                "theater": {"type": "string", "description": "극장 바꿀 때 극장명"},
                "site_no": {"type": "string"},
                "screen": {"type": "string"},
                "movie": {"type": "string", "description": "movie_filter 키워드"},
                "rows": {"type": "array", "items": {"type": "string"}},
                "seat_no": {"type": "array", "items": {"type": "integer"}},
                "min_consecutive": {"type": "integer"},
                "tickets": {"type": "integer"},
                "auto_book": {"type": "boolean"},
                "auto_pay": {"type": "boolean"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "pause_target",
        "description": "타겟을 지우지 않고 잠깐 끈다(설정 유지). 다시 켜려면 resume_target.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "resume_target",
        "description": "일시정지(pause_target)한 타겟을 다시 켠다.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "restart_monitoring",
        "description": "모니터를 멈췄다 다시 켠다(상태 초기화). 보통은 필요 없고 "
                       "설정이 꼬였거나 데몬이 이상할 때만.",
        "input_schema": {"type": "object", "properties": {}},
    },
]
