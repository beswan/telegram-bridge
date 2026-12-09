"""Command-line interface for telegram-bridge."""

import argparse
import os
from pathlib import Path
import stat
import sys

from . import __version__
from .adapters import available_builtin_adapters, create_adapter
from .adapters.base import AdapterError
from .bridge import TelegramBridge
from .config import BOT_ID_PATTERN, BotConfig, ConfigError, discover_bots, load_bot_config
from .security import TokenGuard
from .state import BotStateStore
from .telegram_api import TelegramAPIError, TelegramClient

DEFAULT_BOTS_ROOT = Path.home() / "workspace" / "telegram-bot"


def _resolve_bot_dir(target: str | None, bot_dir_opt: str | None, bots_root: Path) -> Path:
    if bot_dir_opt:
        return Path(bot_dir_opt).expanduser().resolve()
    if target:
        candidate = Path(target).expanduser()
        if candidate.is_dir() and (candidate / "bot.toml").is_file():
            return candidate.resolve()
        return (bots_root.expanduser().resolve() / target).resolve()
    raise ConfigError("Either a bot ID positional argument or --bot-dir must be provided")


def _load_target(args: argparse.Namespace) -> BotConfig:
    bots_root = Path(args.bots_root).expanduser().resolve()
    bot_dir = _resolve_bot_dir(getattr(args, "bot", None), getattr(args, "bot_dir", None), bots_root)
    return load_bot_config(bot_dir)


def _cmd_run(args: argparse.Namespace) -> int:
    cfg = _load_target(args)
    adapter = create_adapter(cfg.agent.name, cfg.bot_id, cfg.agent.options)
    token_guard = TokenGuard(
        cfg.token_file,
        protect_sibling_tokens=cfg.security.protect_sibling_tokens,
        leak_action=cfg.security.token_leak_action,
    )
    client = TelegramClient(
        cfg.token_file,
        poll_seconds=cfg.poll_seconds,
        token_guard=token_guard,
    )
    state = BotStateStore(cfg.state_dir)
    bridge = TelegramBridge(
        config=cfg,
        client=client,
        state=state,
        adapter=adapter,
        token_guard=token_guard,
    )
    bridge.run_forever()
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    cfg = _load_target(args)
    errors: list[str] = []
    warnings: list[str] = []

    if not cfg.token_file.is_file():
        errors.append(f"Token file missing: {cfg.token_file}")
    else:
        try:
            token_val = cfg.token_file.read_text(encoding="utf-8").strip()
            if not token_val:
                errors.append(f"Token file is empty: {cfg.token_file}")
            mode = stat.S_IMODE(cfg.token_file.stat().st_mode)
            if mode & 0o077:
                warnings.append(
                    f"Token file permissions {oct(mode)} are wider than 0o600: {cfg.token_file}"
                )
        except OSError as exc:
            errors.append(f"Cannot read token file {cfg.token_file}: {exc}")

    if not cfg.workdir.is_dir():
        errors.append(f"Workdir does not exist: {cfg.workdir}")

    adapter = None
    try:
        adapter = create_adapter(cfg.agent.name, cfg.bot_id, cfg.agent.options)
    except AdapterError as exc:
        errors.append(f"Adapter initialization failed: {exc}")

    models = []
    if adapter is not None:
        ok, detail = adapter.health_check()
        if not ok:
            errors.append(f"Adapter health_check failed: {detail}")
        try:
            models = adapter.list_models()
        except AdapterError as exc:
            errors.append(f"Adapter list_models failed: {exc}")
        else:
            if cfg.agent.allowed_models:
                allowed_set = set(cfg.agent.allowed_models)
                models = [m for m in models if m.id in allowed_set]
            model_ids = {m.id for m in models}
            if cfg.agent.default_model not in model_ids:
                errors.append(
                    f"default_model '{cfg.agent.default_model}' is not available from agent '{cfg.agent.name}'"
                )

    tg_info = ""
    if getattr(args, "check_telegram", False) and not any("Token file" in e for e in errors):
        token_guard = TokenGuard(
            cfg.token_file,
            protect_sibling_tokens=cfg.security.protect_sibling_tokens,
            leak_action=cfg.security.token_leak_action,
        )
        client = TelegramClient(
            cfg.token_file,
            poll_seconds=cfg.poll_seconds,
            token_guard=token_guard,
        )
        try:
            me = client.get_me()
            username = me.get("username") or "(no username)"
            tg_info = f"@{username}"
        except TelegramAPIError as exc:
            errors.append(f"Telegram getMe failed: {exc}")

    print(f"Bot ID: {cfg.bot_id}")
    print(f"Name: {cfg.name}")
    print(f"Agent: {cfg.agent.name}")
    print(f"Default model: {cfg.agent.default_model}")
    print(f"Workdir: {cfg.workdir}")
    print(f"State dir: {cfg.state_dir}")
    print(f"Available models: {len(models)}")
    if tg_info:
        print(f"Telegram account: {tg_info}")

    for warn in warnings:
        print(f"WARNING: {warn}", file=sys.stderr)
    for err in errors:
        print(f"ERROR: {err}", file=sys.stderr)

    return 1 if errors else 0


def _cmd_list_models(args: argparse.Namespace) -> int:
    cfg = _load_target(args)
    adapter = create_adapter(cfg.agent.name, cfg.bot_id, cfg.agent.options)
    models = adapter.list_models()
    if cfg.agent.allowed_models:
        allowed_set = set(cfg.agent.allowed_models)
        models = [m for m in models if m.id in allowed_set]
    for m in models:
        if m.label and m.label != m.id:
            print(f"{m.id}\t{m.label}")
        else:
            print(m.id)
    return 0


def _cmd_list_bots(args: argparse.Namespace) -> int:
    bots_root = Path(args.bots_root).expanduser().resolve()
    bot_dirs = discover_bots(bots_root)
    if not bot_dirs:
        print(f"No bots found under {bots_root}")
        return 0
    for bot_dir in bot_dirs:
        try:
            cfg = load_bot_config(bot_dir)
            print(
                f"{cfg.bot_id}\tagent={cfg.agent.name}\tdefault_model={cfg.agent.default_model}\tworkdir={cfg.workdir}"
            )
        except ConfigError as exc:
            print(f"{bot_dir.name}\tINVALID: {exc}", file=sys.stderr)
    return 0


def _toml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _cmd_init_bot(args: argparse.Namespace) -> int:
    bot_id = args.bot_id.strip()
    if not BOT_ID_PATTERN.fullmatch(bot_id):
        raise ConfigError("bot_id must match [A-Za-z0-9_-]{1,32}")

    bots_root = Path(args.bots_root).expanduser().resolve()
    bot_dir = bots_root / bot_id
    config_path = bot_dir / "bot.toml"
    if config_path.exists() and not args.force:
        raise ConfigError(f"Bot configuration already exists: {config_path} (use --force to overwrite)")

    bot_dir.mkdir(parents=True, exist_ok=True)
    display_name = args.name or bot_id
    token_file = args.token_file or str(Path.home() / ".config" / "telegram-bridge" / "tokens" / bot_id)
    workdir = args.workdir or str(bot_dir)
    state_dir = args.state_dir or str(Path.home() / ".local" / "state" / "telegram-bridge" / bot_id)

    content = "\n".join(
        [
            "[bot]",
            f"id = {_toml_quote(bot_id)}",
            f"name = {_toml_quote(display_name)}",
            f"token_file = {_toml_quote(token_file)}",
            f"workdir = {_toml_quote(workdir)}",
            f"state_dir = {_toml_quote(state_dir)}",
            "timeout_seconds = 1800",
            "poll_seconds = 50",
            "",
            "[agent]",
            f"name = {_toml_quote(args.agent)}",
            f"default_model = {_toml_quote(args.model)}",
            "allowed_models = []",
            "model_cache_ttl_seconds = 300",
            "",
            "[agent.options]",
            "",
        ]
    )
    config_path.write_text(content, encoding="utf-8")
    os.chmod(config_path, 0o600)
    print(f"Created {config_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="telegram-bridge",
        description="Agent- and model-independent Telegram bridge daemon",
    )
    parser.add_argument("--version", action="version", version=f"telegram-bridge {__version__}")
    parser.add_argument(
        "--bots-root",
        default=str(DEFAULT_BOTS_ROOT),
        help=f"Root directory containing bot subdirectories (default: {DEFAULT_BOTS_ROOT})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run polling loop for a single bot")
    p_run.add_argument("bot", nargs="?", help="Bot ID under --bots-root or path to bot directory")
    p_run.add_argument("--bot-dir", help="Explicit path to a bot directory containing bot.toml")
    p_run.set_defaults(func=_cmd_run)

    p_val = sub.add_parser("validate", help="Validate bot configuration and agent readiness")
    p_val.add_argument("bot", nargs="?", help="Bot ID under --bots-root or path to bot directory")
    p_val.add_argument("--bot-dir", help="Explicit path to a bot directory containing bot.toml")
    p_val.add_argument("--check-telegram", action="store_true", help="Call Telegram getMe")
    p_val.set_defaults(func=_cmd_validate)

    p_models = sub.add_parser("list-models", help="List available models for a bot's pinned agent")
    p_models.add_argument("bot", nargs="?", help="Bot ID under --bots-root or path to bot directory")
    p_models.add_argument("--bot-dir", help="Explicit path to a bot directory containing bot.toml")
    p_models.set_defaults(func=_cmd_list_models)

    p_bots = sub.add_parser("list-bots", help="List configured bots under --bots-root")
    p_bots.set_defaults(func=_cmd_list_bots)

    p_init = sub.add_parser(
        "init-bot",
        help=f"Create a new bot subdirectory config (built-in agents: {', '.join(available_builtin_adapters())})",
    )
    p_init.add_argument("bot_id", help="Unique bot identifier ([A-Za-z0-9_-]{1,32})")
    p_init.add_argument("--agent", required=True, help="Pinned agent adapter name or module:Class")
    p_init.add_argument("--model", required=True, help="Default model ID for that agent")
    p_init.add_argument("--workdir", help="Working directory for agent execution")
    p_init.add_argument("--token-file", help="Path to Telegram bot token file")
    p_init.add_argument("--state-dir", help="Path to per-bot state directory")
    p_init.add_argument("--name", help="Human-readable display name for the bot")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing bot.toml")
    p_init.set_defaults(func=_cmd_init_bot)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, AdapterError, TelegramAPIError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
