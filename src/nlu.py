"""자연어 극장명·날짜를 타겟 필드로 바꾸는 helper.

디코에서 유저가 "용산 내일 저녁" 처럼 말하면 에이전트 툴(src/agent_tools.py)이
이걸로 site_no("0013")와 ["20261218"]로 바꿉니다. 네트워크 없는 순수 함수라
오프라인에서 그대로 테스트됩니다. 모르는 극장은 THEATERS 에 한 줄 추가하면 됩니다.
"""
from __future__ import annotations

import re
from calendar import monthrange
from datetime import date, datetime, timedelta

from src.targets_store import TargetError

# 극장명 → CGV site_no. config.yaml 에서 확인된 코드. 새 극장은 여기 한 줄 추가.
# shortcut: 5곳만 수록. 전체 극장 코드는 모니터 정지 후 1회 수집해 채우면 됨
#           (가동 중 수동 CGV 호출은 429 유발이라 금지).
THEATERS = {
    "0013": ("용산", "용아맥", "용산아이파크몰", "용산아이맥스"),
    "0199": ("천호",),
    "0074": ("왕십리",),
    "0040": ("압구정",),
    "0059": ("영등포", "영등포타임스퀘어"),
}
_ALIAS = {a.replace(" ", ""): code for code, names in THEATERS.items() for a in names}

_WD = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}
_REL = {"오늘": 0, "금일": 0, "내일": 1, "낼": 1, "모레": 2, "내일모레": 2, "글피": 3}


def known_theaters() -> str:
    return ", ".join(names[0] for names in THEATERS.values())


def resolve_theater(name: str) -> str:
    """극장명/별칭 → site_no. 4자리 숫자는 그대로 통과. 모르면 TargetError."""
    s = (name or "").strip()
    if s.isdigit() and len(s) == 4:
        return s
    key = s.replace(" ", "")
    if key in _ALIAS:
        return _ALIAS[key]
    for alias, code in _ALIAS.items():   # "용산cgv" 같은 부분일치
        if alias in key or key in alias:
            return code
    raise TargetError(f"'{name}' 극장 코드를 모릅니다. 아는 극장: {known_theaters()}. "
                      f"또는 4자리 site_no 로 알려주세요.")


def _fmt(d: date) -> str:
    return d.strftime("%Y%m%d")


def _mmdd(today: date, mm: int, dd: int) -> date:
    """올해 mm/dd. 이미 지났으면 내년."""
    d = date(today.year, mm, dd)
    return d if d >= today else date(today.year + 1, mm, dd)


def _day_only(today: date, day: int) -> date:
    """이번 달 day일. 이미 지났으면 다음 달."""
    y, m = today.year, today.month
    if day < today.day:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    if not 1 <= day <= monthrange(y, m)[1]:
        raise ValueError(day)
    return date(y, m, day)


def _parse_numeric(s: str, today: date) -> str:
    t = s.replace(".", "-").replace("/", "-").strip()
    try:
        m = re.fullmatch(r"(\d{1,2})\s*일", t)
        if m:
            d = _day_only(today, int(m.group(1)))
        elif re.fullmatch(r"\d{8}", t):
            d = datetime.strptime(t, "%Y%m%d").date()
        elif re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", t):
            d = datetime.strptime(t, "%Y-%m-%d").date()
        elif re.fullmatch(r"\d{4}", t):            # MMDD
            d = _mmdd(today, int(t[:2]), int(t[2:]))
        elif re.fullmatch(r"\d{1,2}-\d{1,2}", t):  # M-D
            mm, dd = map(int, t.split("-"))
            d = _mmdd(today, mm, dd)
        else:
            raise ValueError(s)
    except ValueError:
        raise TargetError(
            f"'{s}' 날짜를 못 읽었습니다. 예: 내일, 주말, 금요일, 1220, 2026-12-20")
    return _fmt(d)


def _resolve_one(s: str, today: date) -> list[str]:
    s = s.strip()
    if s in _REL:
        return [_fmt(today + timedelta(days=_REL[s]))]

    nxt = s.startswith(("다음주", "담주"))
    cur = s.startswith("이번주")
    weekbase = today + timedelta(days=7) if nxt else today
    body = re.sub(r"^(다음주|담주|이번주)\s*", "", s).strip()
    monday = weekbase - timedelta(days=weekbase.weekday())

    if "주말" in s:
        days = [monday + timedelta(days=5), monday + timedelta(days=6)]
        if not (nxt or cur):                       # "주말" = 다가오는 주말
            days = [d for d in days if d >= today]
        return [_fmt(d) for d in days]

    if "평일" in s:
        days = [monday + timedelta(days=i) for i in range(5)]
        if not (nxt or cur):
            days = [d for d in days if d >= today]
        return [_fmt(d) for d in days]

    m = re.fullmatch(r"([월화수목금토일])(요일)?", body)
    if m:
        wd = _WD[m.group(1)]
        return [_fmt(weekbase + timedelta(days=(wd - weekbase.weekday()) % 7))]

    if (cur or nxt) and not body:                  # "이번주"/"다음주" 단독
        start = today if cur else monday
        end = monday + timedelta(days=6)
        return [_fmt(start + timedelta(days=i)) for i in range((end - start).days + 1)]

    return [_parse_numeric(s, today)]


def resolve_dates(spec, today: date | None = None) -> list[str]:
    """자연어/리스트 → 정렬된 중복없는 YYYYMMDD 리스트.

    지원: 오늘/내일/모레/글피, (이번/다음)주말·평일·요일, 이번주/다음주,
    MMDD·M/D·YYYYMMDD·N일, 콤마 나열. 'all'·빈 값은 [](제약없음).
    """
    today = today or date.today()
    if spec is None:
        return []
    if isinstance(spec, (list, tuple)):
        out: list[str] = []
        for item in spec:
            out += resolve_dates(item, today)
        return sorted(set(out))
    s = str(spec).strip()
    if not s or s.lower() == "all":
        return []
    if "," in s:
        return resolve_dates(s.split(","), today)
    return sorted(set(_resolve_one(s, today)))
