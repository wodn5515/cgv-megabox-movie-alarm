"""디코 에이전트 백엔드를 한 프로세스로 띄우는 진입점 (지금은 터미널 REPL).

main.py(모니터 단독)를 대체합니다. 기존 main.py 를 끄고 이걸 실행하세요 —
둘 다 켜면 CGV 호출이 겹쳐 429를 맞습니다.

터미널에서 말을 걸어 감시를 넣고 뺄 수 있습니다. 내일 붙일 디코 봇 레이어는
이 REPL 의 입출력을 디코 채널 메시지로 바꾸기만 하면 됩니다:

    agent, ctl = build_agent()
    reply = agent.send(channel_message)   # 채널/유저마다 agent 하나

주의: REPL(이 프로세스)을 끄면 백그라운드 모니터 스레드도 같이 죽습니다.
감시를 상시 유지하려면 프로세스를 띄워 두세요(디코 봇이 그 역할).
"""
import sys

import yaml

from src import cgv_client
from src.agent import MonitorAgent
from src.agent_tools import AgentTools
from src.control import MonitorController
from src.targets_store import TargetStore


def build_agent(config_path: str = "config.yaml"):
    with open(config_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    store = TargetStore("targets.json", seed_config=config_path)
    ctl = MonitorController(
        store, cfg.get("notifications", {}) or {},
        cfg.get("max_requests_per_minute", 60),
    )

    def fetch(site_no, date):
        ctl.rate_limit("cgv")   # 감시와 RPM 제한 공유 → 429 회피
        return cgv_client.fetch_schedule(site_no, date)

    tools = AgentTools(ctl, store, fetch_schedule=fetch)
    return MonitorAgent(tools), ctl


def main():
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.yaml"
    agent, ctl = build_agent(config_path)
    print("CGV 모니터 에이전트 — 말로 감시를 넣고 뺄 수 있습니다. (끝: Ctrl+C)")
    print(f"현재 상태: {ctl.status()}")
    try:
        while True:
            text = input("\n> ").strip()
            if text:
                print(agent.send(text))
    except (KeyboardInterrupt, EOFError):
        print("\n종료합니다.")


if __name__ == "__main__":
    main()
