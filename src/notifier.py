"""알림 발송.

Discord Webhook과 텔레그램 봇으로 동시에 보냅니다.
둘 다 설정에서 비워두면 콘솔 출력만 됩니다.

    notifications:
      discord_webhook_url: "https://discord.com/api/webhooks/..."
      heartbeat_webhook_url: ""        # 비우면 위 웹훅으로 폴백
      telegram:
        bot_token: "123456:ABC..."
        chat_id: "123456789"
"""
from datetime import datetime

import requests

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"


def send_telegram(cfg: dict | None, text: str, silent: bool = False):
    """텔레그램으로 평문 메시지를 보냅니다.

    silent=True면 알림음 없이 조용히 도착합니다 (하트비트용).
    """
    cfg = cfg or {}
    token = cfg.get("bot_token", "")
    chat_id = cfg.get("chat_id", "")
    if not token or not chat_id:
        return

    try:
        resp = requests.post(
            TELEGRAM_API.format(token=token),
            json={
                "chat_id": str(chat_id),
                "text": text,
                "disable_notification": silent,
                "disable_web_page_preview": True,
            },
            timeout=10,
        )
        if resp.status_code != 200:
            print(f"[텔레그램 알림 실패] {resp.status_code} {resp.text[:200]}")
    except Exception as e:
        print(f"[텔레그램 알림 실패] {e}")


def _send_discord(webhook_url: str, payload: dict):
    if not webhook_url:
        return
    try:
        resp = requests.post(webhook_url, json=payload, timeout=10)
        # 디코 웹훅 성공은 204. 404(Unknown Webhook) 등은 예외를 안 던지므로
        # 상태코드를 직접 봐야 조용히 실패하지 않는다.
        if resp.status_code >= 300:
            print(f"[Discord 알림 실패] {resp.status_code} {resp.text[:200]}")
    except Exception as e:
        print(f"[Discord 알림 실패] {e}")


def _send_discord_image(webhook_url: str, image: bytes, content: str):
    """QR 등 이미지를 디코 웹훅에 첨부로 보냅니다 (멀티파트)."""
    if not webhook_url or not image:
        return
    try:
        resp = requests.post(
            webhook_url,
            data={"content": content},
            files={"file": ("qr.png", image, "image/png")},
            timeout=15,
        )
        if resp.status_code >= 300:
            print(f"[Discord QR 전송 실패] {resp.status_code} {resp.text[:200]}")
    except Exception as e:
        print(f"[Discord QR 전송 실패] {e}")


def _send_telegram_photo(cfg: dict | None, image: bytes, caption: str):
    """QR 등 이미지를 텔레그램 sendPhoto로 보냅니다."""
    cfg = cfg or {}
    token = cfg.get("bot_token", "")
    chat_id = cfg.get("chat_id", "")
    if not token or not chat_id or not image:
        return
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendPhoto",
            data={"chat_id": str(chat_id), "caption": caption},
            files={"photo": ("qr.png", image, "image/png")},
            timeout=15,
        )
        if resp.status_code != 200:
            print(f"[텔레그램 QR 전송 실패] {resp.status_code} {resp.text[:200]}")
    except Exception as e:
        print(f"[텔레그램 QR 전송 실패] {e}")


def _telegram_cfg(notif: dict) -> dict:
    return notif.get("telegram") or {}


# QR 알림을 받은 뒤 "안 잡을 표"를 폰에서 바로 흘려보내는 원격 명령어.
SKIP_WORDS = {"취소", "skip", "x", "pass", "패스", "넘겨", "넘김",
              "/skip", "/cancel", "/취소"}


def _is_skip(update: dict, chat_id, words) -> bool:
    """getUpdates 항목 하나가 해당 chat에서 온 스킵 명령인지."""
    msg = update.get("message") or {}
    if str((msg.get("chat") or {}).get("id")) != str(chat_id):
        return False
    return (msg.get("text") or "").strip().lower() in words


def make_telegram_abort_check(notif: dict, words=SKIP_WORDS):
    """QR 전송 후 사용자가 텔레그램으로 '취소'를 보내면 True를 돌려주는 함수.

    텔레그램 설정이 없으면 None(=기능 꺼짐, 동작 변화 없음). 생성 시점의
    기존 메시지(백로그)는 명령으로 치지 않고, 이후 도착한 것만 봅니다.
    네트워크 오류는 False로 보아, 원하던 예매를 사고로 날리지 않습니다.
    """
    cfg = _telegram_cfg(notif)
    token, chat_id = cfg.get("bot_token", ""), cfg.get("chat_id", "")
    if not token or not chat_id:
        return None
    api = f"https://api.telegram.org/bot{token}/getUpdates"

    def _poll(offset):
        params = {"timeout": 0, "allowed_updates": '["message"]'}
        if offset is not None:
            params["offset"] = offset
        r = requests.get(api, params=params, timeout=5)
        return r.json().get("result", []) if r.status_code == 200 else []

    # 백로그는 첫 호출 때 비웁니다(결제 대기 루프 안 = 좌석 선점 이후). 생성
    # 시점에 통신하면 느린 망에서 좌석 잡기 전에 지연이 생길 수 있어 피합니다.
    state = {"offset": None, "primed": False}

    def check() -> bool:
        try:
            result = _poll(state["offset"])
            for u in result:
                state["offset"] = u["update_id"] + 1
            if not state["primed"]:
                state["primed"] = True
                return False  # 생성 이전/직후 메시지는 명령으로 치지 않음
            hit = any(_is_skip(u, chat_id, words) for u in result)
            if hit:
                check.fired = True  # 호출측(monitor)이 쿨다운 적용에 봅니다.
            return hit
        except Exception:
            return False

    check.fired = False
    return check


def _heartbeat_webhook(notif: dict) -> str:
    """모니터 운영용(하트비트·종료·장애) 채널. 없으면 알림 웹훅으로 폴백."""
    return (
        notif.get("heartbeat_webhook_url")
        or notif.get("discord_webhook_url", "")
    )


def notify_console(target_name: str, changes: dict):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n{'='*60}")
    print(f"[{now}] 예매 오픈! {target_name}")
    print(f"  날짜: {changes['date']}")
    print(f"  영화: {', '.join(changes['movies'])}")
    print(f"  상영관: {', '.join(changes['screens'])}")
    print(f"  시간: {', '.join(changes['times'])}")
    print(f"{'='*60}")


def notify_open(notif: dict, target_name: str, changes: dict):
    """예매 오픈 감지를 알립니다."""
    if changes.get("complete"):
        # 모니터 운영 관련 메시지이므로 하트비트 채널로만 보냅니다.
        _send_discord(
            _heartbeat_webhook(notif),
            {"content": "**모든 타겟 오픈 감지 완료. 모니터링 종료.**"},
        )
        return

    times_str = ", ".join(changes["times"])
    movies = ", ".join(changes["movies"])
    screens = ", ".join(changes["screens"])

    _send_discord(notif.get("discord_webhook_url", ""), {"content": (
        f"@here\n"
        f"**예매 오픈! — {target_name}**\n"
        f"날짜: {changes['date']}\n"
        f"영화: {movies}\n"
        f"상영관: {screens}\n"
        f"시간: {times_str}"
    )})
    send_telegram(_telegram_cfg(notif), (
        f"🎬 예매 오픈! — {target_name}\n"
        f"날짜: {changes['date']}\n"
        f"영화: {movies}\n"
        f"상영관: {screens}\n"
        f"시간: {times_str}"
    ))


def notify_cancel(notif: dict, target_name: str, info: dict):
    """취소표(빈자리) 발생을 콘솔·Discord·텔레그램으로 알립니다.

    info = {
        "date","time","movie","screen","free","total","gained",
        "seats": ["F7~F8", ...],  # 좌석 조건이 있을 때만
        "url": 예매 페이지 링크,
    }
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    seats_str = ", ".join(info.get("seats") or [])
    headline = f"{info['date']} {info['time']} · {info['movie']} · {info['screen']}"
    repeat = bool(info.get("repeat"))
    if repeat:
        title = "아직 열려 있음"
        icon = "🔁"
        counts = f"잔여 {info['free']}/{info['total']}석"
    else:
        title = "취소표 발견!"
        icon = "🎟️"
        counts = f"잔여 {info['free']}/{info['total']}석 (신규 {info['gained']}석)"

    print(f"\n{'='*60}")
    print(f"[{now}] {title} {target_name}")
    print(f"  {headline}")
    print(f"  {counts}")
    if seats_str:
        print(f"  좌석: {seats_str}")
    print(f"{'='*60}")

    discord_lines = [
        "@here",
        f"{icon} **{title} — {target_name}**",
        headline,
        counts.replace(
            f"{info['free']}/", f"**{info['free']}**/", 1
        ),
    ]
    telegram_lines = [
        f"{icon} {title} — {target_name}",
        headline,
        counts,
    ]
    if seats_str:
        discord_lines.append(f"좌석: **{seats_str}**")
        telegram_lines.append(f"좌석: {seats_str}")

    _send_discord(
        notif.get("discord_webhook_url", ""),
        {"content": "\n".join(discord_lines)},
    )
    send_telegram(_telegram_cfg(notif), "\n".join(telegram_lines))


def notify_pay_request(notif: dict, target_name: str, method: str, info: dict,
                       image: bytes | None = None):
    """auto_pay로 결제요청(QR/카톡)이 나갔을 때, 결제 마무리를 재촉합니다.

    좌석은 이미 선점됐고 QR 스캔·카톡 승인만 하면 되는 상태이므로, 놓치지
    않게 @here 멘션으로 한 번 더 크게 알립니다.

    method: "QR" 또는 "카톡결제"
    info = {"date","time","movie","screen","seats"(옵션)}
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    headline = f"{info['date']} {info['time']} · {info['movie']} · {info['screen']}"
    seats_str = ", ".join(info.get("seats") or [])
    how = "QR을 스캔해" if method == "QR" else "카톡으로 온 결제요청을 승인해"

    print(f"[{now}] 결제 요청({method}) 발송 — {target_name}: {how} 결제 완료 필요")

    lines = [
        "@here",
        f"💳 **결제해주세요! ({method}) — {target_name}**",
        headline,
    ]
    if seats_str:
        lines.append(f"좌석: **{seats_str}**")
    lines.append(f"좌석 선점됨 · 폰에서 {how} 주세요. (미결제 시 곧 풀립니다)")

    _send_discord(notif.get("discord_webhook_url", ""), {"content": "\n".join(lines)})
    tg_lines = [l.replace("**", "") for l in lines if l != "@here"]
    tg_lines.append("⏭️ 안 잡을 표면 여기 '/취소' 라고 보내면 바로 감시로 돌아갑니다. "
                    "(그룹에선 슬래시 '/취소' 만 봇에 전달됩니다)")
    send_telegram(_telegram_cfg(notif), "\n".join(tg_lines))

    # QR 화면 캡처가 있으면 이미지로도 보내, 폰 하나로(화면공유·스캔 없이)
    # 바로 스캔/승인할 수 있게 한다. 이미지 실패해도 위 텍스트 알림은 이미 나갔다.
    if image:
        cap = f"💳 결제 QR — {target_name}\n{headline}"
        if seats_str:
            cap += f"\n좌석: {seats_str}"
        cap += "\n폰 카카오페이로 이 QR을 스캔하세요 (미결제 시 곧 풀림)"
        _send_discord_image(notif.get("discord_webhook_url", ""), image, cap)
        _send_telegram_photo(_telegram_cfg(notif), image, cap)


def _format_uptime(seconds: float) -> str:
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    parts = []
    if d:
        parts.append(f"{d}일")
    if h:
        parts.append(f"{h}시간")
    parts.append(f"{m}분")
    return " ".join(parts)


def _target_icon(t: dict) -> str:
    if t.get("mode") == "cancel":
        return "🎟️ 취소표 감시중"
    return "✅ 오픈 감지됨" if t["opened"] else "⏳ 대기중"


def notify_heartbeat(notif: dict, status: dict):
    """모니터 상태를 Discord 하트비트 채널로만 주기적으로 전송합니다.

    status = {
        "targets": [{"name","type","mode","date","screen","movie","opened"}...],
        "last_check": "YYYY-MM-DD HH:MM:SS" | None,
        "uptime_sec": float,
        "hits": int,
    }
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    targets = status.get("targets", [])
    remaining = sum(1 for t in targets if not t["opened"])
    last_check = status.get("last_check") or "아직 없음"
    uptime = _format_uptime(status.get("uptime_sec", 0))
    hits = status.get("hits", 0)

    print(f"[{now}] 하트비트: 정상 동작 중 "
          f"(감시 {len(targets)}개 / 대기중 {remaining}개 / 마지막 체크 {last_check})")

    lines = []
    for t in targets:
        icon = _target_icon(t)
        typ = t["type"].upper()
        detail = f"{t['date']} · {t['screen'] or '전체관'} · {t['movie'] or '전체영화'}"
        lines.append(f"{icon}\n`[{typ}]` **{t['name']}**\n　{detail}")
    targets_text = "\n\n".join(lines) if lines else "등록된 타겟 없음"

    webhook_url = _heartbeat_webhook(notif)
    embed = {
        "title": "🎬 예매 모니터 상태",
        "description": "1시간마다 자동으로 살아있음을 알립니다.",
        "color": 0x2ECC71,  # green
        "fields": [
            {"name": "상태", "value": "🟢 정상 동작 중", "inline": True},
            {"name": "가동 시간", "value": uptime, "inline": True},
            {"name": "대기중 타겟", "value": f"{remaining} / {len(targets)}개",
             "inline": True},
            {"name": "누적 알림", "value": f"{hits}회", "inline": True},
            {"name": "마지막 체크", "value": last_check, "inline": False},
            {"name": f"감시 대상 ({len(targets)}개)", "value": targets_text,
             "inline": False},
        ],
        "footer": {"text": f"하트비트 · {now}"},
    }
    # 하트비트는 Discord 하트비트 채널로만 보냅니다.
    # 텔레그램은 취소표·예매 오픈 같은 실제 알림 전용으로 비워둡니다.
    _send_discord(webhook_url, {"embeds": [embed]})
