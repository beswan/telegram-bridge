"""Config-driven generic CLI adapter supporting arbitrary agent binaries."""

from pathlib import Path
import re
import subprocess
from typing import Any

from .base import AdapterError, AgentAdapter, AgentResponse, ModelInfo

_PLACEHOLDER_RE = re.compile(r"\{(prompt|model|workdir|bot_id|session_id)\}")


class GenericCommandAdapter(AgentAdapter):
    """Generic CLI adapter driven completely by `[agent.options]` in bot.toml."""

    name = "command"

    def __init__(self, bot_id: str, options: dict[str, Any] | None = None) -> None:
        super().__init__(bot_id, options)
        invoke_argv = self.options.get("invoke_argv")
        if not isinstance(invoke_argv, list) or not invoke_argv or not all(
            isinstance(x, str) for x in invoke_argv
        ):
            raise AdapterError("command adapter requires non-empty string list option 'invoke_argv'")
        self.invoke_argv: list[str] = list(invoke_argv)

        models_argv = self.options.get("models_argv")
        self.models_argv: list[str] = (
            [str(x) for x in models_argv] if isinstance(models_argv, list) else []
        )

        reset_argv = self.options.get("reset_argv")
        self.reset_argv: list[str] = (
            [str(x) for x in reset_argv] if isinstance(reset_argv, list) else []
        )

        self.static_models = self._parse_static_models(self.options.get("static_models", []))
        self.session_id = str(self.options.get("session_id") or f"telegram-{bot_id}")

    @staticmethod
    def _parse_static_models(raw: Any) -> list[ModelInfo]:
        if not isinstance(raw, list):
            return []
        result: list[ModelInfo] = []
        seen: set[str] = set()
        for item in raw:
            if isinstance(item, str) and item.strip():
                model_id = item.strip()
                label = ""
            elif isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                model_id = item["id"].strip()
                label = str(item.get("label") or "").strip()
            else:
                continue
            if model_id not in seen:
                seen.add(model_id)
                result.append(ModelInfo(id=model_id, label=label))
        return result

    @staticmethod
    def _render_argv(template: list[str], mapping: dict[str, str]) -> list[str]:
        return [
            _PLACEHOLDER_RE.sub(lambda m: mapping[m.group(1)], part)
            for part in template
        ]

    def list_models(self) -> list[ModelInfo]:
        if self.models_argv:
            try:
                proc = subprocess.run(
                    self.models_argv,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    shell=False,
                    env=self._subprocess_env(),
                )
            except FileNotFoundError as exc:
                raise AdapterError(f"명령을 찾을 수 없습니다: {self.models_argv[0]}") from exc
            except subprocess.TimeoutExpired as exc:
                raise AdapterError("모델 목록 조회 시간이 초과되었습니다.") from exc
            except OSError as exc:
                raise AdapterError(f"모델 목록 조회 오류: {exc}") from exc

            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                raise AdapterError(f"모델 목록 조회 실패(code {proc.returncode}): {detail}")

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
                    model_id = stripped.split(None, 1)[0]
                    label = ""
                if model_id and model_id not in seen:
                    seen.add(model_id)
                    models.append(ModelInfo(id=model_id, label=label))
            return models

        if self.static_models:
            return list(self.static_models)
        raise AdapterError("command adapter has neither 'models_argv' nor 'static_models'")

    def invoke(
        self,
        prompt: str,
        model: str,
        state: dict[str, Any],
        workdir: Path,
        timeout: int,
    ) -> AgentResponse:
        mapping = {
            "prompt": prompt,
            "model": model,
            "workdir": str(workdir),
            "bot_id": self.bot_id,
            "session_id": self.session_id,
        }
        cmd = self._render_argv(self.invoke_argv, mapping)
        try:
            proc = subprocess.run(
                cmd,
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False,
                env=self._subprocess_env(),
            )
        except FileNotFoundError:
            return AgentResponse(ok=False, text="", error=f"명령을 찾을 수 없습니다: {cmd[0]}")
        except subprocess.TimeoutExpired:
            return AgentResponse(ok=False, text="", error=f"처리 시간이 {timeout}초를 초과했습니다.")
        except OSError as exc:
            return AgentResponse(ok=False, text="", error=f"명령 실행 오류: {exc}")

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            return AgentResponse(
                ok=False,
                text="",
                error=f"실행 실패(code {proc.returncode}): {detail or '원인 불명'}",
            )
        out = proc.stdout.strip() or "(응답 없음)"
        return AgentResponse(ok=True, text=out)

    def reset_session(self, state: dict[str, Any], workdir: Path) -> None:
        state.clear()
        if not self.reset_argv:
            return
        mapping = {
            "prompt": "",
            "model": "",
            "workdir": str(workdir),
            "bot_id": self.bot_id,
            "session_id": self.session_id,
        }
        cmd = self._render_argv(self.reset_argv, mapping)
        try:
            subprocess.run(
                cmd,
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=60,
                shell=False,
                env=self._subprocess_env(),
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            pass

    def session_summary(self, state: dict[str, Any]) -> str:
        return f"command 세션: {self.session_id}"
