"""Antigravity (agy) CLI adapter."""

import json
from pathlib import Path
import re
import subprocess
from typing import Any

from .base import AdapterError, AgentAdapter, AgentResponse, ModelInfo

_DEFAULT_ALIASES = {
    "neon": "gemini-4-neon",
    "carbon": "gemini-4-carbon",
    "hydrogen": "gemini-4-hydrogen",
}
_DEFAULT_TIER = "medium"
_VALID_TIERS = ("low", "medium", "high", "xhigh", "max")


class AgyAdapter(AgentAdapter):
    """Agent adapter backed by the Antigravity (`agy`) CLI."""

    name = "agy"

    def __init__(self, bot_id: str, options: dict[str, Any] | None = None) -> None:
        super().__init__(bot_id, options)
        self.binary = str(self.options.get("binary", "agy"))
        self.dangerously_skip_permissions = bool(
            self.options.get("dangerously_skip_permissions", True)
        )
        mode = self.options.get("mode")
        self.mode = str(mode).strip() if isinstance(mode, str) and mode.strip() else ""
        extra = self.options.get("extra_args", [])
        self.extra_args = [str(item) for item in extra] if isinstance(extra, list) else []
        aliases = dict(_DEFAULT_ALIASES)
        custom_aliases = self.options.get("aliases")
        if isinstance(custom_aliases, dict):
            for k, v in custom_aliases.items():
                if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                    aliases[k.strip()] = v.strip()
        self.aliases = aliases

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
            stripped = line.strip()
            if not stripped:
                continue
            if "\t" in line:
                model_id, label = line.split("\t", 1)
                model_id = model_id.strip()
                label = label.strip()
            else:
                parts = stripped.split(None, 1)
                model_id = parts[0]
                label = parts[1].strip() if len(parts) > 1 else ""
            if model_id and model_id not in seen:
                seen.add(model_id)
                models.append(ModelInfo(id=model_id, label=label))
        return models

    def resolve_model_alias(self, raw: str, models: list[ModelInfo]) -> str:
        available = {m.id for m in models}
        candidate = raw.strip()
        if candidate in available:
            return candidate

        if candidate.startswith("agy/"):
            candidate = candidate[len("agy/") :].strip()
            if candidate in available:
                return candidate

        resolved = ""
        if candidate in self.aliases:
            resolved = f"{self.aliases[candidate]}-{_DEFAULT_TIER}"
        else:
            for short, full in self.aliases.items():
                prefix = f"{short}-"
                if candidate.startswith(prefix):
                    tier = candidate[len(prefix) :]
                    if tier in _VALID_TIERS:
                        resolved = f"{full}-{tier}"
                    break

        if resolved and resolved in available:
            return resolved
        return raw.strip()

    def _conversation_exists(self, conv_id: str, workdir: Path) -> bool:
        if not conv_id:
            return False
        try:
            proc = subprocess.run(
                [self.binary, "conversations", "list", "--limit", "0"],
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=60,
                env=self._subprocess_env(),
            )
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            return True
        if proc.returncode != 0:
            return True
        for line in proc.stdout.splitlines():
            fields = line.split()
            if fields and fields[0] == conv_id:
                return True
        return False

    def _invoke_once(
        self, prompt: str, model: str, conv_id: str, workdir: Path, timeout: int
    ) -> tuple[str, Any, str]:
        cmd = [self.binary]
        if conv_id:
            cmd.extend(["--conversation", conv_id])
        cmd.extend(["--model", model, "--output-format", "json"])
        if self.dangerously_skip_permissions:
            cmd.append("--dangerously-skip-permissions")
        if self.mode:
            cmd.extend(["--mode", self.mode])
        cmd.extend(self.extra_args)
        # Use --prompt=... form so prompts beginning with '-' are never parsed as flags.
        cmd.append(f"--prompt={prompt}")

        proc = subprocess.run(
            cmd,
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=self._subprocess_env(),
        )
        obj: dict[str, Any] | None = None
        for line in reversed(proc.stdout.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                obj = parsed
                break
        if obj is None:
            detail = proc.stderr.strip() or proc.stdout.strip()
            return ("PARSE", detail, "")
        return (str(obj.get("status", "?")), obj, str(obj.get("conversation_id") or ""))

    def invoke(
        self,
        prompt: str,
        model: str,
        state: dict[str, Any],
        workdir: Path,
        timeout: int,
    ) -> AgentResponse:
        conv_id = str(state.get("conversation_id") or "").strip()
        if conv_id and not self._conversation_exists(conv_id, workdir):
            state.pop("conversation_id", None)
            conv_id = ""

        try:
            status, payload, new_conv = self._invoke_once(prompt, model, conv_id, workdir, timeout)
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
            return AgentResponse(
                ok=False,
                text="",
                error=f"{self.binary} 실행 오류: {exc}",
            )

        if status == "ERROR" and conv_id and isinstance(payload, dict):
            detail = str(payload.get("response") or payload.get("error") or "")
            if "not found" in detail.lower():
                state.pop("conversation_id", None)
                try:
                    status, payload, new_conv = self._invoke_once(
                        prompt, model, "", workdir, timeout
                    )
                except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
                    return AgentResponse(ok=False, text="", error=f"{self.binary} 재시도 실패: {exc}")

        if status != "SUCCESS":
            detail = (
                payload.get("response") or payload.get("error")
                if isinstance(payload, dict)
                else str(payload)
            )
            return AgentResponse(
                ok=False,
                text="",
                error=f"agy 실패({status}): {detail or '원인 불명'}",
            )

        if new_conv:
            state["conversation_id"] = new_conv
        reply = (payload.get("response") or "").strip() if isinstance(payload, dict) else ""
        return AgentResponse(ok=True, text=reply or "(응답 없음)")

    def reset_session(self, state: dict[str, Any], workdir: Path) -> None:
        state.pop("conversation_id", None)

    def session_summary(self, state: dict[str, Any]) -> str:
        conv_id = str(state.get("conversation_id") or "").strip()
        if conv_id:
            return f"agy 대화: {conv_id[:8]}…"
        return "agy 대화: (새 대화)"

    @staticmethod
    def _is_valid_tier(tier: str) -> bool:
        return bool(re.fullmatch(r"(?:low|medium|high|xhigh|max)", tier))
