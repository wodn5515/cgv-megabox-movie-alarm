"""CGV 예매 조회. 로그인된 크롬 탭 안에서 신 API를 호출한다.

구 방식(api.cgv.co.kr + HMAC 서명)은 Cloudflare가 봇으로 막아 폐기됐다.
신 API는 사이트 본체와 같은 오리진(cgv.co.kr/api/v1/booking)이라, 로그인된
cgv.co.kr 페이지 안에서 accessToken 쿠키로 fetch하면 봇차단·CORS가 없다.
엔드포인트 이름과 응답 형태({statusCode,statusMessage,data})는 구 API와 같아
아래 파서들은 그대로 둔다.
"""
import json

from src.cdp import Tab

API_BASE = "https://cgv.co.kr/api/v1/booking"
CDP_PORT = 9222


def _get(path: str, params: dict) -> dict:
    url = f"{API_BASE}{path}"
    tab = Tab(port=CDP_PORT, url_contains="cgv.co.kr")
    try:
        if "cgv.co.kr" not in (tab.ev("location.origin") or ""):
            raise RuntimeError(
                "cgv.co.kr 탭이 없습니다. 로그인된 cgv.co.kr 페이지를 열어두세요."
            )
        raw = tab.ev(
            f"""
            (async () => {{
              const tok=(document.cookie.match(/(?:^|; )accessToken=([^;]+)/)||[])[1];
              if(!tok) return JSON.stringify({{__err:'no_token'}});
              const u=new URL({json.dumps(url)});
              u.search=new URLSearchParams({json.dumps(params)}).toString();
              const r=await fetch(u.toString(), {{credentials:'include', headers:{{
                Accept:'application/json',
                Authorization:'Bearer '+decodeURIComponent(tok),
              }}}});
              return JSON.stringify({{__status:r.status, __body: await r.text()}});
            }})()
            """,
            await_promise=True,
        )
    finally:
        tab.close()

    res = json.loads(raw)
    if res.get("__err") == "no_token":
        raise RuntimeError("accessToken 쿠키 없음 — cgv.co.kr 로그인이 풀렸습니다.")
    if res["__status"] >= 400:
        raise RuntimeError(f"CGV API {res['__status']}: {res['__body'][:200]}")
    return json.loads(res["__body"])


def fetch_schedule(site_no: str, date: str) -> list[dict]:
    """특정 영화관/날짜의 전체 스케줄을 반환합니다."""
    data = _get(
        "/searchMovScnInfo",
        {"coCd": "A420", "siteNo": site_no, "scnYmd": date, "rtctlScopCd": "08"},
    )
    schedules = data.get("data")
    # API가 간헐적으로 data를 리스트가 아닌 형태(문자열/None 등)로 반환할 수 있음
    if not isinstance(schedules, list):
        return []
    return schedules


def fetch_screening_dates(site_no: str) -> list[dict]:
    """예매 가능한 상영일 목록을 반환합니다.

    [{"scnYmd": "20260805", "hldyYn": "N"}, ...] 형태이며
    hldyYn이 "Y"면 공휴일입니다.
    """
    data = _get(
        "/searchSiteScnscYmdListBySite",
        {"coCd": "A420", "siteNo": site_no},
    ).get("data")
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict) and d.get("scnYmd")]


def fetch_seats(schedule: dict) -> list[dict]:
    """특정 회차의 좌석 배치도를 평탄화하여 반환합니다.

    schedule은 fetch_schedule이 돌려준 회차 dict를 그대로 넘깁니다.
    """
    data = _get(
        "/searchIfSeatData",
        {
            "coCd": schedule.get("coCd", "A420"),
            "siteNo": schedule.get("siteNo", ""),
            "scnYmd": schedule.get("scnYmd", ""),
            "scnsNo": schedule.get("scnsNo", ""),
            "scnSseq": schedule.get("scnSseq", ""),
            "movNo": schedule.get("movNo", ""),
            "prodNo": schedule.get("prodNo", ""),
        },
    ).get("data")
    if not isinstance(data, dict):
        return []
    items = data.get("items")
    if not isinstance(items, list):
        return []

    seats: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        block = item.get("seats")
        if isinstance(block, list):
            seats.extend(s for s in block if isinstance(s, dict))
    return seats


def available_seats(seats: list[dict]) -> list[dict]:
    """판매 가능한(아직 아무도 안 잡은) 좌석만 남깁니다.

    seatStusCd: 00=미정(빈자리), 01=판매됨
    """
    return [
        s for s in seats
        if s.get("seatStusCd") == "00" and s.get("seatSaleYn") == "Y"
    ]


def filter_screen(schedules: list[dict], screen_filter: str) -> list[dict]:
    """특정 상영관 타입으로 필터링합니다."""
    if not screen_filter:
        return schedules
    keyword = screen_filter.upper()
    return [
        s for s in schedules
        if isinstance(s, dict)
        and (
            keyword in (s.get("scnsNm", "") or "").upper()
            or keyword in (s.get("expoScnsNm", "") or "").upper()
        )
    ]


if __name__ == "__main__":
    # smoke 테스트: 로그인된 cgv.co.kr 탭을 띄운 크롬(--remote-debugging-port=9222)에서
    #   python -m src.cgv_client <siteNo> [scnYmd]
    import sys
    site = sys.argv[1] if len(sys.argv) > 1 else "0013"
    dates = fetch_screening_dates(site)
    assert isinstance(dates, list) and dates, f"상영일 조회 실패: {dates!r}"
    print(f"상영일 {len(dates)}건 (예: {dates[0]})")

    ymd = sys.argv[2] if len(sys.argv) > 2 else dates[0]["scnYmd"]
    schedules = fetch_schedule(site, ymd)
    print(f"{ymd} 회차 {len(schedules)}건")
    if schedules:
        seats = fetch_seats(schedules[0])
        print(f"첫 회차({schedules[0].get('scnsNm')}) 좌석 {len(seats)}석, "
              f"빈자리 {len(available_seats(seats))}석")
