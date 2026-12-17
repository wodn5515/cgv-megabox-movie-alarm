"""모니터를 한 프로세스 안에서 켜고 끄고, 타겟을 라이브로 넣고 빼는 제어기.

디코봇/에이전트가 이걸 통해 모니터링을 "넣었다 뺐다" 합니다. 모니터는
run() 이 매 바퀴 targets 스냅샷을 뜨므로(src/monitor.py), 돌아가는 중에
타겟을 더하거나 빼도 다음 바퀴에 바로 반영됩니다.

주의: CGV는 사이트별 RPM 제한이 있어, 모니터는 프로세스당 하나만 돌려야
합니다. 기존 main.py 를 띄운 채로 이걸 또 start 하면 CGV 호출이 겹쳐
429를 맞습니다. 이 제어기를 쓰는 serve.py 가 main.py 를 대체합니다.
"""
from __future__ import annotations

import threading

from src.monitor import ScheduleMonitor
from src.targets_store import TargetStore


class MonitorController:
    def __init__(self, store: TargetStore, notif: dict, max_rpm: int = 60):
        self._store = store
        self._notif = notif
        self._max_rpm = max_rpm
        self._monitor: ScheduleMonitor | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def status(self) -> dict:
        return {
            "running": self.is_running(),
            "target_count": len(self._store.list()),
            "targets": [t.get("name") for t in self._store.list()],
        }

    def start(self) -> bool:
        """모니터를 새 인스턴스로 띄웁니다. 이미 돌고 있으면 False."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            cfg = {
                "targets": [t for t in self._store.list()
                            if t.get("enabled", True)],   # 일시정지(pause)된 건 제외
                "notifications": self._notif,
                "max_requests_per_minute": self._max_rpm,
            }
            self._monitor = ScheduleMonitor(cfg)
            self._thread = threading.Thread(
                target=self._monitor.run, daemon=True, name="monitor")
            self._thread.start()
            return True

    def stop(self, timeout: float = 15.0) -> bool:
        """모니터 루프를 멈춥니다. 돌고 있지 않았으면 False."""
        with self._lock:
            monitor, thread = self._monitor, self._thread
            self._monitor = self._thread = None
        if not (thread and thread.is_alive()):
            return False
        monitor.stop()
        thread.join(timeout)
        return True

    def restart(self) -> bool:
        """현재 저장된 타겟으로 모니터를 재가동합니다(상태 초기화)."""
        self.stop()
        return self.start()

    def add_target(self, target: dict) -> dict:
        """타겟을 저장하고, 모니터가 돌고 있으면 라이브로 추가합니다."""
        saved = self._store.add(target)
        with self._lock:
            if self._monitor:
                self._monitor.add_target(dict(saved))
        return saved

    def remove_target(self, name: str) -> bool:
        removed = self._store.remove(name)
        with self._lock:
            if self._monitor:
                self._monitor.remove_target(name)
        return removed

    def rate_limit(self, typ: str = "cgv"):
        """모니터가 돌고 있으면 그 RPM 제한을 공유해 대기합니다(조회용).

        감시와 조회가 같은 한도를 함께 지켜 429를 피합니다. 모니터가 없으면
        그냥 통과합니다.
        """
        with self._lock:
            monitor = self._monitor
        if monitor:
            monitor._wait_for_rate_limit(typ)

    def update_target(self, name: str, patch: dict) -> dict:
        """타겟을 수정합니다. 라이브 반영은 제거→추가로 단순하게 처리합니다."""
        updated = self._store.update(name, patch)
        with self._lock:
            if self._monitor:
                self._monitor.remove_target(name)
                if updated.get("enabled", True):
                    self._monitor.add_target(dict(updated))
        return updated

    def set_enabled(self, name: str, enabled: bool) -> dict:
        """타겟을 일시정지/재개합니다(enabled 플래그 저장 + 라이브 반영).

        끄면 돌아가는 모니터에서 바로 빼고, 켜면 다시 넣습니다. 재시작 후에도
        start() 가 꺼진 타겟을 걸러 유지됩니다.
        """
        updated = self._store.update(name, {"enabled": enabled})
        with self._lock:
            if self._monitor:
                self._monitor.remove_target(name)
                if enabled:
                    self._monitor.add_target(dict(updated))
        return updated
