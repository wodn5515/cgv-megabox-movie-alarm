"""자연어 극장명·날짜를 타겟 필드로 바꾸는 helper.

디코에서 유저가 "용산 내일 저녁" 처럼 말하면 에이전트 툴(src/agent_tools.py)이
이걸로 site_no("0013")와 ["20261218"]로 바꿉니다. 네트워크 없는 순수 함수라
오프라인에서 그대로 테스트됩니다. 극장맵(src/theaters_data.py)은
scripts/collect_theaters.py 로 재생성합니다(신규 개관 반영).
"""
from __future__ import annotations

import re
from calendar import monthrange
from datetime import date, datetime, timedelta

from src.targets_store import TargetError
from src.theaters_data import SITES   # {siteNo: 극장명}, scripts/collect_theaters.py 생성

# 흔한 별칭/약칭 → site_no. 부분일치가 여러 극장에 걸리는 이름(용산=용산아이파크몰
# vs 씨네드쉐프 용산)은 여기서 의도를 못박는다. 새 극장은 collect_theaters.py 재실행.
ALIASES = {
    "용산": "0013", "용아맥": "0013", "용산아이맥스": "0013",
    "센텀": "0089", "영등포": "0059",
}
_NAME2CODE = {nm.replace(" ", ""): code for code, nm in SITES.items()}


def known_theaters() -> str:
    return f"전국 CGV {len(SITES)}곳 (예: 용산, 강남, 왕십리, 센텀시티, 해운대 …)"


def resolve_theater(name: str) -> str:
    """극장명/별칭 → site_no. 코드면 그대로. 모르거나 모호하면 TargetError."""
    s = (name or "").strip()
    if s in SITES:
        return s
    if re.fullmatch(r"[A-Za-z0-9]{4}", s):          # 4자리 코드 (0013, P013) 통과
        return s.upper() if s.upper() in SITES else s
    key = s.replace(" ", "")
    if key in ALIASES:
        return ALIASES[key]
    if key in _NAME2CODE:                            # 정식명 완전일치
        return _NAME2CODE[key]
    hits = {code for nm, code in _NAME2CODE.items() if key and (key in nm or nm in key)}
    if len(hits) == 1:
        return hits.pop()
    if len(hits) > 1:
        names = ", ".join(f"{SITES[c]}({c})" for c in sorted(hits))
        raise TargetError(f"'{name}' 은(는) 여러 극장에 걸립니다: {names}. 더 정확히 알려주세요.")
    raise TargetError(f"'{name}' 극장을 못 찾았습니다. 정확한 극장명이나 "
                      f"4자리 site_no 로 알려주세요.")


_WD = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}
_REL = {"오늘": 0, "금일": 0, "내일": 1, "낼": 1, "모레": 2, "내일모레": 2, "글피": 3}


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
