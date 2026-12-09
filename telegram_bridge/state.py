"""Atomic per-bot state persistence and agent change reconciliation."""

import json
import os
from pathlib import Path
from typing import Any


class BotStateStore:
    """Manages persistent state for a single bot inside its state directory."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self._owner_file = state_dir / "owner_chat_id"
        self._offset_file = state_dir / "offset"
        self._model_file = state_dir / "model"
        self._adapter_state_file = state_dir / "adapter_state.json"
        self._meta_file = state_dir / "meta.json"

    def _ensure_dir(self) -> None:
        os.makedirs(self.state_dir, mode=0o700, exist_ok=True)

    def _read_text(self, path: Path, default: str = "") -> str:
        try:
            return path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return default

    def _write_text_atomic(self, path: Path, content: str) -> None:
        self._ensure_dir()
        tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)

    def _read_json(self, path: Path) -> dict[str, Any]:
        raw = self._read_text(path)
        if not raw:
            return {}
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return loaded if isinstance(loaded, dict) else {}

    def _write_json_atomic(self, path: Path, data: dict[str, Any]) -> None:
        self._write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    def get_owner_chat_id(self) -> int | None:
        raw = self._read_text(self._owner_file)
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    def set_owner_chat_id(self, chat_id: int) -> None:
        self._write_text_atomic(self._owner_file, f"{chat_id}\n")

    def get_offset(self) -> int:
        raw = self._read_text(self._offset_file, "0")
        try:
            return int(raw)
        except ValueError:
            return 0

    def set_offset(self, offset: int) -> None:
        self._write_text_atomic(self._offset_file, f"{offset}\n")

    def get_model(self) -> str:
        return self._read_text(self._model_file, "")

    def set_model(self, model_id: str) -> None:
        self._write_text_atomic(self._model_file, f"{model_id.strip()}\n")

    def get_adapter_state(self) -> dict[str, Any]:
        return self._read_json(self._adapter_state_file)

    def set_adapter_state(self, state: dict[str, Any]) -> None:
        self._write_json_atomic(self._adapter_state_file, state)

    def get_meta(self) -> dict[str, Any]:
        return self._read_json(self._meta_file)

    def set_meta(self, meta: dict[str, Any]) -> None:
        self._write_json_atomic(self._meta_file, meta)

    def reconcile_agent(
        self,
        agent_name: str,
        default_model: str,
        allowed_models: list[str] | None = None,
    ) -> str:
        """Reset stored model/adapter state if pinned agent changed or model is invalid."""
        meta = self.get_meta()
        stored_agent = meta.get("agent")
        allowed = set(allowed_models or [])

        if stored_agent != agent_name:
            self.set_adapter_state({})
            self.set_model(default_model)
            meta["agent"] = agent_name
            self.set_meta(meta)
            return default_model

        current = self.get_model()
        if not current or (allowed and current not in allowed):
            self.set_model(default_model)
            return default_model
        return current
