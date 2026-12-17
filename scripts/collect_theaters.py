"""CGV 전체 극장 코드맵을 1회 수집해 src/theaters_data.py 를 재생성한다.

왜 스크립트냐: 가동 중 수동 CGV 호출은 429를 부르므로(메모리 룰), 극장맵은
코드로 상시 긁지 않고 모니터가 꺼진 상태에서 사람이 1회만 돌린다. 신규 개관
등으로 극장이 늘면 그때 다시 돌리면 된다.

필요: 로그인된 cgv.co.kr 탭을 띄운 크롬(--remote-debugging-port=9222).
호출: 모니터 완전 정지 후  →  venv/bin/python scripts/collect_theaters.py
CGV API는 /searchRegnList 한 번만 때린다(지역별 siteList 를 통째로 돌려줌).
"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import cgv_client

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "src", "theaters_data.py")


def collect() -> tuple[dict, dict]:
    """{siteNo: siteNm}, {regnNm: [siteNo...]} 를 돌려준다(운영중 극장만)."""
    regions = cgv_client._get("/searchRegnList", {"coCd": "A420"}).get("data")
    if not isinstance(regions, list) or not regions:
        raise SystemExit(f"극장목록 응답이 비었습니다: {regions!r} "
                         "(로그인된 cgv.co.kr 탭이 떠 있는지 확인)")
    sites: dict[str, str] = {}
    by_region: dict[str, list[str]] = {}
    for r in regions:
        rn = (r.get("regnGrpNm") or "").strip()
        codes = []
        for s in r.get("siteList") or []:
            no, nm = s.get("siteNo"), (s.get("siteNm") or "").strip()
            if not (no and nm):
                continue
            if s.get("bzplcOperStusNm") not in (None, "", "운영중"):
                continue  # 폐관/휴관 제외
            sites[no] = nm
            codes.append(no)
        if codes:
            by_region[rn] = codes
    return sites, by_region


def write(sites: dict, by_region: dict) -> None:
    lines = [
        '"""CGV 극장 코드맵 — scripts/collect_theaters.py 가 생성. 손으로 고치지 말 것."""',
        f"# 생성: {date.today()}  · 극장 {len(sites)}곳(운영중)  · 출처 /searchRegnList",
        "",
        "SITES = {",
        *[f'    "{no}": "{nm}",' for no, nm in sorted(sites.items())],
        "}",
        "",
        "REGIONS = {",
        *[f'    "{rn}": {codes!r},' for rn, codes in by_region.items()],
        "}",
        "",
    ]
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    sites, by_region = collect()
    write(sites, by_region)
    print(f"{OUT} 생성: 극장 {len(sites)}곳, 지역 {len(by_region)}개")
    for code in ("0013", "0199", "0074", "0040", "0059"):
        print(f"  확인 {code} = {sites.get(code, '??')}")
