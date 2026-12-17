# 디코 에이전트 (헤르메스류) — 설계 & 현황

> 목표: 유저가 **디코 채널에서 말로** 원하는 영화·회차·상영관을 골라
> 감시 타겟을 넣고 빼고, 모니터링을 켜고 끈다. LLM이 에이전틱 루프로
> 툴(검색→확인→추가→시작)을 호출한다. 실제 결제는 지금처럼 폰 스캔으로만.

## 아키텍처 — 단일 프로세스

```
          디코 채널 메시지
                │
      [디코 레이어]  ← 내일 네가 붙임 (gateway/REST → agent.send)
                │  text
        MonitorAgent (src/agent.py)      채널/유저마다 1개
                │  Anthropic tool-use 루프
          AgentTools (src/agent_tools.py)   툴 = 검색·CRUD·on/off
            │           │
   MonitorController   TargetStore
   (src/control.py)    (src/targets_store.py)
            │
   ScheduleMonitor.run()  ← 백그라운드 스레드
   (매 바퀴 targets 스냅샷 → 라이브로 넣다뺐다 반영)
```

핵심: `monitor.run()` 이 **매 바퀴 `self.targets` 스냅샷**을 뜨므로, 돌아가는
중에 타겟을 더하거나 빼도 다음 바퀴에 바로 반영된다. 그래서 "넣었다 뺐다"가
재시작 없이 된다. 모니터 전체 on/off 는 `stop()`(정지 이벤트)·`start()`(새 인스턴스).

## 데이터

- **config.yaml** — 알림 비밀값(텔레그램/디코 토큰), RPM. 손으로 관리. **읽기 전용**, 에이전트가 절대 안 쓴다. (gitignore)
- **targets.json** — 감시 타겟 목록. 에이전트가 자유롭게 넣고 뺀다. 없으면 config.yaml 의 targets 로 1회 씨앗. (gitignore — kakaopay 개인정보 들어갈 수 있음)

## 모듈

| 파일 | 역할 | 상태 |
|------|------|------|
| `src/targets_store.py` | targets.json CRUD + 검증 | ✅ (테스트) |
| `src/control.py` | 모니터 스레드 start/stop/restart, 라이브 add/remove, RPM 공유 | ✅ (테스트) |
| `src/agent_tools.py` | 툴 함수 + Anthropic tool 스키마 | ✅ (테스트) |
| `src/agent.py` | LLM tool-use 루프 (`MonitorAgent.send`) | ✅ (루프 테스트, 실호출은 키 필요) |
| `serve.py` | 진입점 = 지금은 터미널 REPL (main.py 대체) | ✅ |
| `src/monitor.py` | `stop()`/`add_target`/`remove_target`/`set_targets` 훅 (동작 보존) | ✅ |
| 디코 레이어 | 채널 I/O → `agent.send` | ⏳ 내일 |

## 툴 (LLM이 부르는 것)
`search_showtimes`, `list_targets`, `add_monitor`, `remove_monitor`,
`start_monitoring`, `stop_monitoring`, `monitoring_status`.
극장은 이름(`theater="용산"`)으로, 날짜는 자연어(`"주말"/"내일"/"금요일"/"1220"`)로
받아 `src/nlu.py` 가 site_no·YYYYMMDD 로 바꾼다. 상태·목록은 사람이 읽을 요약 포함.

## 지금 실행 (디코 전, 터미널에서 검증)
```bash
# 기존 main.py(모니터 단독)는 끄고! (둘 다 돌면 CGV 429)
export ANTHROPIC_API_KEY=...
venv/bin/python serve.py config.yaml
# > 용산 아이맥스 듄3 주말 저녁 2연석 취소표 감시 넣어줘
```

## 내일 디코 레이어 (네 몫)
- 봇 토큰 발급 + 서버 초대(메시지/반응 읽기 권한), 알림 채널 id.
- 상시 접속: `discord.py`(Gateway) 권장. 채널 메시지 → `agent.send(text)` → 답 전송.
- 채널/유저별 `MonitorAgent` 세션 하나씩(대화 맥락 유지).
- 보너스: QR 알림 메시지에 이모지 반응 → `stop`/`remove` (텔레그램 '취소'와 통합).

## 안전/주의
- **모니터는 프로세스당 하나.** serve.py 가 main.py 를 대체한다. 둘 다 금지(429).
- 조회(search)는 모니터 RPM 제한을 공유(`ctl.rate_limit`)해 감시와 안 겹친다.
- 비밀값은 config.yaml 에만. 에이전트/targets.json 엔 안 들어간다.
- auto_pay 타겟 추가 전 LLM이 한 줄 요약으로 유저 확인. 결제 최종 승인은 폰.

## 제안 기능 (backlog, 우선순위 순)
- ✅ **극장명으로 지정** (전체): `src/theaters_data.py` 에 전국 CGV 171곳
  (siteNo→극장명). `scripts/collect_theaters.py` 가 `/searchRegnList` 1회로 생성
  (모니터 정지 후 실행; 가동 중 수동 CGV 호출은 429라 금지). 신규 개관 시 재실행.
  별칭/모호성(용산=용산아이파크몰 vs 씨네드쉐프 용산)은 `nlu.ALIASES` 로 처리.
- ✅ **상태/목록 풍부화**: `monitoring_status`·`list_targets` 가 타겟별 사람이 읽을
  요약(모드·상영관·영화·날짜·연석) 반환. (최근 빈자리·마지막 체크 시각은 모니터가
  상태를 노출해야 해서 추후.)
- ✅ **자연어 날짜 파싱**: 오늘/내일/주말/평일/요일/이번주·다음주/MMDD/N일.
- ✅ **자연어 시간 파싱**: 저녁/밤/심야/오후·"20시 이후"·"13:00~24:00" → time/weekday/
  weekend. `nlu.resolve_time_range`. 요일 구분 없으면 time, 평일·주말 다르면 각각.
1. **좌석맵 미리보기**: search 후 특정 회차 좌석 배치 이미지로.
2. **텔레그램 '취소'와 통합**: 디코 이모지/명령으로도 그 회차 쿨다운.
3. **영속 모니터**: REPL 프로세스 종료와 분리(데몬/서비스)해 봇만 재시작해도 감시 유지.
4. **권한**: 누가(어떤 디코 유저) 명령 가능한지 제한.
5. **메가박스 경로 동등 지원** 확인(현재 cgv 중심).
