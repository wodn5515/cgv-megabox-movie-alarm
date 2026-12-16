"""에이전트가 관리하는 모니터링 타겟 저장소.

config.yaml 은 비밀값(알림 토큰)과 손으로 쓴 주석을 담고 있어 건드리지 않고,
타겟 목록만 별도 JSON(targets.json)으로 떼어 에이전트가 자유롭게 넣고 뺍니다.
targets.json 이 없으면 config.yaml 의 targets 로 한 번만 씨앗을 뿌립니다.

비밀값은 여기 저장하지 않습니다. kakaopay(휴대폰·생년월일) 같은 개인정보가
타겟에 들어가면 targets.json 은 .gitignore 대상입니다.
"""
from __future__ import annotations

import json
import os
import threading

import yaml

_REQUIRED = ("name", "type", "site_no", "mode")
_VALID_MODES = ("cancel", "open")
_VALID_TYPES = ("cgv", "megabox")


class TargetError(ValueError):
    """타겟 입력이 잘못됐을 때 (에이전트에 그대로 돌려줄 사용자용 메시지)."""


def validate(target: dict) -> dict:
    """타겟 한 건을 검증합니다. 통과하면 그대로, 아니면 TargetError."""
    if not isinstance(target, dict):
        raise TargetError("타겟은 딕셔너리여야 합니다.")
    for k in _REQUIRED:
        if not target.get(k):
            raise TargetError(f"'{k}' 가 비어 있습니다.")
    if target["mode"] not in _VALID_MODES:
        raise TargetError(f"mode 는 {', '.join(_VALID_MODES)} 중 하나여야 합니다.")
    if target["type"] not in _VALID_TYPES:
        raise TargetError(f"type 은 {', '.join(_VALID_TYPES)} 중 하나여야 합니다.")
    return target


class TargetStore:
    """targets.json 을 읽고 쓰는 스레드-안전 저장소."""

    def __init__(self, path: str = "targets.json",
                 seed_config: str | None = "config.yaml"):
        self.path = path
        self._lock = threading.RLock()
        self._targets: list[dict] = []
        self._load(seed_config)

    def _load(self, seed_config):
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self._targets = json.load(f)
        elif seed_config and os.path.exists(seed_config):
            with open(seed_config, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            self._targets = [dict(t) for t in (cfg.get("targets") or [])]
            self._save_locked()
        else:
            self._targets = []

    def _save_locked(self):
        # 중간에 죽어도 반쪽 파일이 남지 않도록 임시파일→교체.
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._targets, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def list(self) -> list[dict]:
        with self._lock:
            return [dict(t) for t in self._targets]

    def get(self, name: str) -> dict | None:
        with self._lock:
            return next((dict(t) for t in self._targets
                         if t.get("name") == name), None)

    def add(self, target: dict) -> dict:
        target = validate(dict(target))
        with self._lock:
            if any(t.get("name") == target["name"] for t in self._targets):
                raise TargetError(f"'{target['name']}' 는 이미 있습니다.")
            self._targets.append(target)
            self._save_locked()
        return dict(target)

    def update(self, name: str, patch: dict) -> dict:
        with self._lock:
            for i, t in enumerate(self._targets):
                if t.get("name") == name:
                    merged = validate({**t, **patch, "name": name})
                    self._targets[i] = merged
                    self._save_locked()
                    return dict(merged)
        raise TargetError(f"'{name}' 를 찾지 못했습니다.")

    def remove(self, name: str) -> bool:
        with self._lock:
            before = len(self._targets)
            self._targets = [t for t in self._targets
                             if t.get("name") != name]
            changed = len(self._targets) != before
            if changed:
                self._save_locked()
        return changed
