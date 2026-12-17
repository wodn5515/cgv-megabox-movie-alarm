#!/usr/bin/env python3
"""cgv-monitor Hermes 스킬이 호출하는 얇은 클라이언트.

cgvd 데몬(상시 모니터 프로세스)의 /tool 엔드포인트에 tool 호출을 넘기고
결과 JSON 을 그대로 출력한다. stdlib 만 쓴다(venv 불필요, 아무 python3 로나 실행).

사용:
    cgvtool.py <tool> [key=value ...]
값이 JSON 으로 파싱되면 그 값(리스트/숫자/불리언)으로, 아니면 문자열로 보낸다.
예:
    cgvtool.py monitoring_status
    cgvtool.py search_showtimes theater=용산 date=내일 movie=듄 screen=IMAX
    cgvtool.py add_monitor name="용아맥 취소표" theater=용산 movie=듄 mode=cancel \\
               screen=IMAX dates=주말 time=저녁 rows='["G","H","I"]' min_consecutive=2
"""
import json
import os
import sys
import urllib.error
import urllib.request

PORT = os.environ.get("CGVD_PORT", "8787")
TOOLS = ("search_showtimes", "find_theater", "list_targets", "get_target",
         "add_monitor", "update_monitor", "remove_monitor",
         "pause_target", "resume_target",
         "start_monitoring", "stop_monitoring", "restart_monitoring",
         "monitoring_status")


def parse(pairs):
    """key=value 목록 → args dict. 값은 JSON 우선, 실패하면 문자열."""
    args = {}
    for p in pairs:
        key, sep, val = p.partition("=")
        if not sep:
            raise SystemExit(f"잘못된 인자('key=value' 형식 아님): {p}")
        try:
            args[key] = json.loads(val)
        except ValueError:
            args[key] = val
    return args


def call(name, args):
    body = json.dumps({"name": name, "args": args}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/tool", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read().decode()


def main(argv):
    if argv[:1] == ["--selftest"]:
        return _selftest()
    if not argv:
        print("usage: cgvtool.py <tool> [key=value ...]\n  tools: "
              + ", ".join(TOOLS))
        return 2
    name, args = argv[0], parse(argv[1:])
    try:
        print(call(name, args))
    except urllib.error.URLError as e:
        print(json.dumps(
            {"error": f"cgvd 데몬에 연결 실패({e}). 먼저 cgvd 를 띄우세요: "
                      "venv/bin/python cgvd.py config.yaml"},
            ensure_ascii=False))
        return 1
    return 0


def _selftest():
    assert parse(["a=1", "b=hi", 'c=["G","H"]', "d=true"]) == {
        "a": 1, "b": "hi", "c": ["G", "H"], "d": True}
    assert parse(["name=용아맥 취소표"]) == {"name": "용아맥 취소표"}
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
