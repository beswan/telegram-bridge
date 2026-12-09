"""Abstract agent adapter interface and response types."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class AdapterError(RuntimeError):
    """Raised when an agent adapter cannot list models or execute a command."""


@dataclass(frozen=True)
class ModelInfo:
    """Normalized model descriptor returned by an agent adapter."""

    id: str
    label: str = ""


@dataclass(frozen=True)
class AgentResponse:
    """Normalized execution result returned by an agent adapter."""

    ok: bool
    text: str
    error: str = ""


class AgentAdapter(ABC):
    """Base interface implemented by all agent backends."""

    name: str = "base"

    def __init__(self, bot_id: str, options: dict[str, Any] | None = None) -> None:
        self.bot_id = bot_id
        self.options: dict[str, Any] = dict(options or {})

    @abstractmethod
    def list_models(self) -> list[ModelInfo]:
        """Return models supported by this agent."""

    @abstractmethod
    def invoke(
        self,
        prompt: str,
        model: str,
        state: dict[str, Any],
        workdir: Path,
        timeout: int,
    ) -> AgentResponse:
        """Execute a user prompt using `model`, optionally updating `state` in place."""

    @abstractmethod
    def reset_session(self, state: dict[str, Any], workdir: Path) -> None:
        """Reset conversation/session state for `/new`."""

    def session_summary(self, state: dict[str, Any]) -> str:
        """Human-readable single-line session status summary."""
        return "세션 정보 없음"

    def resolve_model_alias(self, raw: str, models: list[ModelInfo]) -> str:
        """Optional alias normalization; only returns an alias if known to `models`."""
        return raw.strip()

    def health_check(self) -> tuple[bool, str]:
        """Verify that the adapter is operational and can query models."""
        try:
            models = self.list_models()
        except AdapterError as exc:
            return (False, str(exc))
        return (True, f"{len(models)} models available")
