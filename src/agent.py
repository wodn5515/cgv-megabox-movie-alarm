"""CGV 모니터를 말로 조종하는 LLM 에이전트 루프.

디코 채널(또는 지금은 터미널)에서 온 자연어를 받아, Anthropic tool-use 로
src/agent_tools.py 의 툴을 필요한 만큼 호출(검색→확인→추가→시작)한 뒤
사람이 읽을 답을 돌려줍니다. 세션(채널/유저)마다 MonitorAgent 하나.

실행에는 ANTHROPIC_API_KEY 환경변수와 `anthropic` 패키지가 필요합니다.
anthropic 은 지연 임포트라, 키 없이도 이 모듈과 툴은 임포트/테스트됩니다.
"""
from __future__ import annotations

import json

from src.agent_tools import SCHEMAS, AgentTools
from src.nlu import known_theaters

DEFAULT_MODEL = "claude-sonnet-5-5"

DEFAULT_SYSTEM = f"""\
너는 CGV 예매 모니터를 관리하는 비서다. 사용자가 보고 싶은 영화·회차·상영관을
말하면, 툴로 감시 타겟을 넣고 빼고, 모니터를 켜고 끈다.

규칙:
- 극장은 극장명(theater)으로 바로 준다. 아는 극장: {known_theaters()}.
  그 밖의 극장은 site_no(4자리)를 사용자에게 물어서 받는다.
- 날짜는 자연어로 받아 그대로 넘겨도 된다: 오늘/내일/주말/금요일/1220 등.
- 시간도 자연어로 된다: 저녁/밤/심야/오후, "20시 이후", "13:00~24:00". 요일 구분
  없으면 time, 평일·주말이 다르면 weekday/weekend 에 넣는다(둘 다 자연어 OK).
- 타겟을 추가하기 전에 search_showtimes 로 그 극장·날짜에 원하는 영화·상영관이
  실제로 있는지 확인한다.
- auto_pay(자동 결제요청)가 켜진 타겟을 추가할 때는, 넣기 직전에 무엇을
  감시할지 한 줄로 요약해 사용자 확인을 받는다. (실제 결제는 사용자가 폰으로 한다.)
- 답은 한국어로 짧고 분명하게. 추측하지 말고 모르면 묻는다.
"""


class MonitorAgent:
    def __init__(self, tools: AgentTools, model: str = DEFAULT_MODEL,
                 max_tokens: int = 1024, client=None,
                 system: str = DEFAULT_SYSTEM, max_tool_loops: int = 8):
        self.tools = tools
        self.model = model
        self.max_tokens = max_tokens
        self.system = system
        self.max_tool_loops = max_tool_loops
        self._client = client
        self.messages: list[dict] = []

    @property
    def client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def send(self, user_text: str) -> str:
        """한 번의 사용자 발화를 처리하고 최종 답(텍스트)을 돌려줍니다."""
        self.messages.append({"role": "user", "content": user_text})
        for _ in range(self.max_tool_loops):
            resp = self.client.messages.create(
                model=self.model, max_tokens=self.max_tokens,
                system=self.system, tools=SCHEMAS, messages=self.messages,
            )
            self.messages.append({"role": "assistant", "content": resp.content})
            tool_uses = [b for b in resp.content
                         if getattr(b, "type", None) == "tool_use"]
            if not tool_uses:
                return "".join(b.text for b in resp.content
                               if getattr(b, "type", None) == "text").strip()
            results = []
            for tu in tool_uses:
                out = self.tools.dispatch(tu.name, tu.input)
                results.append({
                    "type": "tool_result",
                    "tool_use_id": tu.id,
                    "content": json.dumps(out, ensure_ascii=False),
                })
            self.messages.append({"role": "user", "content": results})
        return "툴 호출이 너무 많아 중단했습니다. 다시 말씀해 주세요."
