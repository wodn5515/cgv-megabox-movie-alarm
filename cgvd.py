"""CGV 감시 데몬 — 상시 프로세스로 모니터를 돌리고, 로컬 HTTP /tool 로 제어를 받는다.

main.py 를 대체한다(한 프로세스만 CGV 를 호출해야 429 를 피함 — 둘 다 켜지 말 것).
Hermes 의 cgv-monitor 스킬이 cgvtool.py 를 거쳐 이 /tool 엔드포인트를 호출하고,
요청은 AgentTools.dispatch 로 그대로 넘어간다(search/add/remove/start/stop/status).

띄우기:  venv/bin/python cgvd.py [config.yaml]
포트:    127.0.0.1:$CGVD_PORT (기본 8787). 로컬 전용·인증 없음(단일 사용자 기기용).
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

import yaml

from src import cgv_client
from src.agent_tools import AgentTools
from src.control import MonitorController
from src.targets_store import TargetStore


def build(config_path):
    with open(config_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    store = TargetStore("targets.json", seed_config=config_path)
    ctl = MonitorController(store, cfg.get("notifications", {}) or {},
                            cfg.get("max_requests_per_minute", 60))

    def fetch(site_no, date):
        ctl.rate_limit("cgv")   # 조회도 감시의 RPM 한도를 공유 → 429 회피
        return cgv_client.fetch_schedule(site_no, date)

    return AgentTools(ctl, store, fetch_schedule=fetch), ctl


def make_handler(tools):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n) or b"{}")
                result = tools.dispatch(body.get("name", ""),
                                        body.get("args") or {})
            except Exception as e:  # noqa: BLE001 — 에러도 호출측에 JSON 으로
                result = {"error": f"{type(e).__name__}: {e}"}
            data = json.dumps(result, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):   # 접속 로그 조용히
            pass
    return Handler


def main():
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    port = int(os.environ.get("CGVD_PORT", "8787"))
    tools, ctl = build(config_path)
    ctl.start()   # 모니터 스레드 가동
    print(f"cgvd: 모니터 가동 · 제어 수신 http://127.0.0.1:{port}/tool")
    print(f"상태: {ctl.status()}")
    server = HTTPServer(("127.0.0.1", port), make_handler(tools))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\ncgvd 종료 — 모니터 중지")
        ctl.stop()


if __name__ == "__main__":
    main()
