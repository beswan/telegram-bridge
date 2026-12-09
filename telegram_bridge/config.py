"""Configuration loading and bot discovery for telegram-bridge."""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tomllib
from typing import Any

from .security import TokenGuard

BOT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
DEFAULT_STATE_BASE = Path.home() / ".local" / "state" / "telegram-bridge"


class ConfigError(ValueError):
    """Raised when a bot configuration file is missing or invalid."""


@dataclass(frozen=True)
class AgentConfig:
    """Configuration for the single pinned agent assigned to a bot."""

    name: str
    default_model: str
    allowed_models: list[str] = field(default_factory=list)
    model_cache_ttl_seconds: int = 300
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SecurityConfig:
    """Outbound token protection policy for a bot instance."""

    token_leak_action: str = "block"
    protect_sibling_tokens: bool = True


@dataclass(frozen=True)
class BotConfig:
    """Top-level configuration for a single isolated Telegram bot instance."""

    bot_id: str
    name: str
    bot_dir: Path
    token_file: Path
    workdir: Path
    state_dir: Path
    timeout_seconds: int
    poll_seconds: int
    agent: AgentConfig
    security: SecurityConfig = field(default_factory=SecurityConfig)


def _resolve_path(raw_path: str, base_dir: Path, follow_symlinks: bool = True) -> Path:
    expanded = Path(raw_path).expanduser()
    joined = expanded if expanded.is_absolute() else (base_dir / expanded)
    if follow_symlinks:
        return joined.resolve()
    return Path(os.path.normpath(str(joined)))


def _require_non_empty_str(table: dict[str, Any], key: str, section: str) -> str:
    val = table.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ConfigError(f"[{section}].{key} must be a non-empty string")
    return val.strip()


def _optional_positive_int(table: dict[str, Any], key: str, default: int, section: str) -> int:
    if key not in table:
        return default
    val = table[key]
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise ConfigError(f"[{section}].{key} must be a positive integer")
    return val


def load_bot_config(bot_dir: Path) -> BotConfig:
    """Load and validate <bot_dir>/bot.toml."""
    resolved_dir = bot_dir.expanduser().resolve()
    config_path = resolved_dir / "bot.toml"
    if not config_path.is_file():
        raise ConfigError(f"Configuration file not found: {config_path}")

    try:
        with config_path.open("rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Failed to parse {config_path}: {exc}") from exc

    bot_tbl = raw.get("bot")
    agent_tbl = raw.get("agent")
    if not isinstance(bot_tbl, dict):
        raise ConfigError(f"Missing [bot] table in {config_path}")
    if not isinstance(agent_tbl, dict):
        raise ConfigError(f"Missing [agent] table in {config_path}")

    bot_id = bot_tbl.get("id", resolved_dir.name)
    if not isinstance(bot_id, str) or not BOT_ID_PATTERN.fullmatch(bot_id.strip()):
        raise ConfigError("[bot].id must match [A-Za-z0-9_-]{1,32}")
    bot_id = bot_id.strip()

    display_name = bot_tbl.get("name", bot_id)
    if not isinstance(display_name, str) or not display_name.strip():
        raise ConfigError("[bot].name must be a non-empty string")
    display_name = display_name.strip()

    token_raw = _require_non_empty_str(bot_tbl, "token_file", "bot")
    # Preserve symlink path (e.g., tokens/main -> legacy/token) so sibling token scanning works.
    token_file = _resolve_path(token_raw, resolved_dir, follow_symlinks=False)

    workdir_raw = bot_tbl.get("workdir")
    if workdir_raw is None:
        workdir = resolved_dir
    elif isinstance(workdir_raw, str) and workdir_raw.strip():
        workdir = _resolve_path(workdir_raw.strip(), resolved_dir)
    else:
        raise ConfigError("[bot].workdir must be a non-empty string")

    state_raw = bot_tbl.get("state_dir")
    if state_raw is None:
        state_dir = (DEFAULT_STATE_BASE / bot_id).resolve()
    elif isinstance(state_raw, str) and state_raw.strip():
        state_dir = _resolve_path(state_raw.strip(), resolved_dir)
    else:
        raise ConfigError("[bot].state_dir must be a non-empty string")

    timeout_seconds = _optional_positive_int(bot_tbl, "timeout_seconds", 1800, "bot")
    poll_seconds = _optional_positive_int(bot_tbl, "poll_seconds", 50, "bot")

    agent_name = _require_non_empty_str(agent_tbl, "name", "agent")
    default_model = _require_non_empty_str(agent_tbl, "default_model", "agent")

    allowed_raw = agent_tbl.get("allowed_models", [])
    if not isinstance(allowed_raw, list) or not all(
        isinstance(item, str) and item.strip() for item in allowed_raw
    ):
        raise ConfigError("[agent].allowed_models must be a list of non-empty strings")
    allowed_models = [item.strip() for item in allowed_raw]
    if allowed_models and default_model not in allowed_models:
        raise ConfigError("[agent].default_model must be included in [agent].allowed_models")

    cache_ttl = _optional_positive_int(agent_tbl, "model_cache_ttl_seconds", 300, "agent")

    options_raw = agent_tbl.get("options", {})
    if not isinstance(options_raw, dict):
        raise ConfigError("[agent.options] must be a table")

    sec_raw = raw.get("security", {})
    if not isinstance(sec_raw, dict):
        raise ConfigError("[security] must be a table")
    leak_action = sec_raw.get("token_leak_action", "block")
    if not isinstance(leak_action, str) or leak_action not in TokenGuard.VALID_ACTIONS:
        raise ConfigError(
            f"[security].token_leak_action must be one of {TokenGuard.VALID_ACTIONS}"
        )
    protect_siblings = sec_raw.get("protect_sibling_tokens", True)
    if not isinstance(protect_siblings, bool):
        raise ConfigError("[security].protect_sibling_tokens must be a boolean")

    agent_cfg = AgentConfig(
        name=agent_name,
        default_model=default_model,
        allowed_models=allowed_models,
        model_cache_ttl_seconds=cache_ttl,
        options=dict(options_raw),
    )

    security_cfg = SecurityConfig(
        token_leak_action=leak_action,
        protect_sibling_tokens=protect_siblings,
    )

    return BotConfig(
        bot_id=bot_id,
        name=display_name,
        bot_dir=resolved_dir,
        token_file=token_file,
        workdir=workdir,
        state_dir=state_dir,
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
        agent=agent_cfg,
        security=security_cfg,
    )


def discover_bots(bots_root: Path) -> list[Path]:
    """Discover sorted bot subdirectories containing bot.toml."""
    root = bots_root.expanduser().resolve()
    if not root.is_dir():
        return []
    found: list[Path] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        if entry.name.startswith(".") or entry.name.startswith("_"):
            continue
        if (entry / "bot.toml").is_file():
            found.append(entry)
    return found
