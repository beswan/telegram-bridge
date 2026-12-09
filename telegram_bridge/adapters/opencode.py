"""OpenCode CLI adapter (optional plugin; not required by bridge core)."""

import json
from pathlib import Path
import re
import subprocess
from typing import Any

from .base import AdapterError, AgentAdapter, AgentResponse, ModelInfo


class OpenCodeAdapter(AgentAdapter):
    """Agent adapter backed by `opencode run`."""

    name = "opencode"

    def __init__(self, bot_id: str, options: dict[str, Any] | None = None) -> None:
        super().__init__(bot_id, options)
        self.binary = str(self.options.get("binary", "opencode"))
        self.session_id = str(self.options.get("session_id") or f"sestelegram-{bot_id}")
        self.session_title = str(self.options.get("session_title") or f"Telegram Bridge ({bot_id})")
        raw_providers = self.options.get("allowed_providers", [])
        self.allowed_providers = (
            {str(p).strip() for p in raw_providers if isinstance(p, str) and p.strip()}
            if isinstance(raw_providers, list)
            else set()
        )
        extra = self.options.get("extra_args", [])
        self.extra_args = [str(item) for item in extra] if isinstance(extra, list) else []

    def list_models(self) -> list[ModelInfo]:
        try:
            proc = subprocess.run(
                [self.binary, "models"],
                capture_output=True,
                text=True,
                timeout=30,
                env=self._subprocess_env(),
            )
        except FileNotFoundError as exc:
            raise AdapterError(f"{self.binary} CLI를 찾을 수 없습니다.") from exc
        except subprocess.TimeoutExpired as exc:
            raise AdapterError(f"{self.binary} models 조회 시간이 초과되었습니다.") from exc
        except OSError as exc:
            raise AdapterError(f"{self.binary} models 실행 오류: {exc}") from exc

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise AdapterError(f"{self.binary} models 실패(code {proc.returncode}): {detail}")

        models: list[ModelInfo] = []
        seen: set[str] = set()
        for line in proc.stdout.splitlines():
            model_id = line.strip()
            if not model_id or "/" not in model_id:
                continue
            provider = model_id.split("/", 1)[0]
            if self.allowed_providers and provider not in self.allowed_providers:
                continue
            if model_id not in seen:
                seen.add(model_id)
                models.append(ModelInfo(id=model_id))
        return models

    def invoke(
        self,
        prompt: str,
        model: str,
        state: dict[str, Any],
        workdir: Path,
        timeout: int,
    ) -> AgentResponse:
        cmd = [
            self.binary,
            "run",
            "--session",
            self.session_id,
            "--title",
            self.session_title,
            "--model",
            model,
            "--format",
            "json",
            "--auto",
            *self.extra_args,
            prompt,
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=self._subprocess_env(),
            )
        except subprocess.TimeoutExpired:
            return AgentResponse(
                ok=False,
                text="",
                error=f"처리 시간이 {timeout}초를 초과했습니다.",
            )
        except FileNotFoundError:
            return AgentResponse(
                ok=False,
                text="",
                error=f"{self.binary} CLI를 찾을 수 없습니다.",
            )
        except OSError as exc:
            return AgentResponse(ok=False, text="", error=f"{self.binary} 실행 오류: {exc}")

        reply_parts: list[str] = []
        for raw_line in proc.stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            etype = obj.get("type")
            if etype == "error":
                err = obj.get("error", {})
                emsg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                etype_inner = err.get("type") if isinstance(err, dict) else ""
                if etype_inner == "provider.free-limit" or "Free usage limit" in emsg:
                    m = re.search(r"retryAfterMs\D*(\d+)", line)
                    hours = int(m.group(1)) / 3600000 if m else 8.8
                    return AgentResponse(
                        ok=False,
                        text="",
                        error=f"무료 사용량 한도에 도달했습니다 (약 {hours:.1f}시간 후 리셋). /models 로 다른 모델을 선택할 수 있습니다.",
                    )
                return AgentResponse(ok=False, text="", error=f"오류: {emsg}")
            part = obj.get("part", {})
            if etype == "text" and isinstance(part, dict) and part.get("type") == "text":
                text_val = part.get("text", "")
                if text_val:
                    reply_parts.append(str(text_val))

        if reply_parts:
            return AgentResponse(ok=True, text="\n".join(reply_parts))

        if proc.returncode != 0:
            raw = (proc.stderr or proc.stdout or "").strip()
            return AgentResponse(
                ok=False,
                text="",
                error=f"opencode 실패(code {proc.returncode}): {raw[-1500:] or '원인 불명'}",
            )

        raw = proc.stdout.strip() or proc.stderr.strip()
        return AgentResponse(ok=True, text=raw[-3000:] if raw else "(응답 없음)")

    def reset_session(self, state: dict[str, Any], workdir: Path) -> None:
        state.pop("session_id", None)
        try:
            subprocess.run(
                [self.binary, "session", "delete", self.session_id],
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=60,
                env=self._subprocess_env(),
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            pass

    def session_summary(self, state: dict[str, Any]) -> str:
        return f"opencode 세션: {self.session_id}"
