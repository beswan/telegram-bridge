# telegram-bridge (`v0.4.0`)

Agent- and model-independent Telegram bridge daemon using Python 3.14 stdlib only.

> **새 봇을 추가하는 AI 에이전트/운영자**: 상세 절차·가드레일·트러블슈팅은 [ADD_BOT_GUIDE.md](./ADD_BOT_GUIDE.md)를 참고하세요.

## Architecture

- **One isolated process per bot** via systemd template unit `telegram-bridge@<bot_id>.service`.
- **Bridge core** (`config.py`, `state.py`, `telegram_api.py`, `bridge.py`, `cli.py`) has zero hardcoded knowledge of any specific agent binary (`agy`, `opencode`, etc.) or model name.
- **Pluggable adapters** (`telegram_bridge/adapters/`):
  - `agy`: Antigravity CLI adapter (`agy --model ... --output-format json`)
  - `opencode`: OpenCode CLI adapter (`opencode run ...`) — optional; removing `opencode` does not affect the core or other bots
  - `command`: Generic config-driven CLI adapter (`invoke_argv`, `models_argv` / `static_models`, `reset_argv`)
  - Custom Python plugin via `module.path:ClassName` subclassing `AgentAdapter`
- **One pinned agent per bot, dynamic model selection within that agent:**
  - Each bot directory `/home/user/workspace/telegram-bot/<bot_id>/bot.toml` binds that bot to one `[agent].name`.
  - In Telegram chat, `/models` (or `/model`) lists available models from that agent, and `/model <id|index>` switches among them. Cross-agent or disallowed models are rejected.

## Bot Directory Layout

```text
/home/user/workspace/telegram-bot/
├── main/
│   └── bot.toml
├── <second_bot>/
│   └── bot.toml
└── _template/
    └── bot.toml.example
```

### `bot.toml` Schema

```toml
[bot]
id = "main"
name = "Main Assistant"
token_file = "/home/user/.config/telegram-bridge/tokens/main"
workdir = "/home/user/workspace"
state_dir = "/home/user/.local/state/telegram-bridge/main"
timeout_seconds = 1800
poll_seconds = 50

[agent]
name = "agy"
default_model = "gemini-4-hydrogen-medium"
allowed_models = []
model_cache_ttl_seconds = 300

[agent.options]
dangerously_skip_permissions = true

[security]
token_leak_action = "block"      # "block" (default) or "redact"
protect_sibling_tokens = true    # also guard sibling bot tokens in the same dir
```

## CLI & Systemd Commands

```bash
telegram-bridge --version
telegram-bridge list-bots
telegram-bridge validate main --check-telegram
telegram-bridge list-models main

# Add a new bot
telegram-bridge init-bot work --agent agy --model gemini-4-neon-medium --workdir ~/workspace
telegram-set-token work   # securely reads token without echo, validates via getMe
systemctl --user enable --now telegram-bridge@work.service

# Rotate or enter a bot token interactively (prompts for bot ID first, then hidden token)
telegram-set-token
```

## Chat Commands

- `/start`: Register the first caller as owner
- `/status`: Show bot ID, pinned agent, active model, session summary, workdir
- `/models` or `/model`: Show available models for the pinned agent
- `/model <id|index>`: Switch to another model provided by the pinned agent
- `/new`: Reset the pinned agent's conversation/session state
- `/help`: Show supported chat commands
