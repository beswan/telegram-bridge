"""Adapter registry and dynamic loader for agent backends."""

import importlib
from typing import Any

from .agy import AgyAdapter
from .base import AdapterError, AgentAdapter
from .command import GenericCommandAdapter
from .opencode import OpenCodeAdapter

_BUILTIN_ADAPTERS: dict[str, type[AgentAdapter]] = {
    "agy": AgyAdapter,
    "opencode": OpenCodeAdapter,
    "command": GenericCommandAdapter,
}


def available_builtin_adapters() -> list[str]:
    """Return sorted built-in adapter names."""
    return sorted(_BUILTIN_ADAPTERS.keys())


def create_adapter(
    agent_name: str, bot_id: str, options: dict[str, Any] | None = None
) -> AgentAdapter:
    """Instantiate an agent adapter from the built-in registry or `module:Class`."""
    key = agent_name.strip()
    if key in _BUILTIN_ADAPTERS:
        return _BUILTIN_ADAPTERS[key](bot_id=bot_id, options=options)

    if ":" in key:
        mod_path, cls_name = key.split(":", 1)
        try:
            module = importlib.import_module(mod_path.strip())
            cls = getattr(module, cls_name.strip())
        except (ImportError, AttributeError) as exc:
            raise AdapterError(f"Failed to load custom adapter '{key}': {exc}") from exc
        if not isinstance(cls, type) or not issubclass(cls, AgentAdapter):
            raise AdapterError(f"Custom adapter '{key}' is not a subclass of AgentAdapter")
        return cls(bot_id=bot_id, options=options)

    supported = ", ".join(available_builtin_adapters())
    raise AdapterError(f"Unknown agent '{agent_name}' (built-ins: {supported})")
