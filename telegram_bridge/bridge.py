"""Core agent- and model-independent Telegram polling & command router."""

import signal
import sys
import time
from typing import Any, Callable

from .adapters.base import AdapterError, AgentAdapter, ModelInfo
from .config import BotConfig
from .security import TokenGuard
from .state import BotStateStore
from .telegram_api import TelegramAPIError, TelegramClient


def _log(msg: str, guard: TokenGuard | None = None) -> None:
    safe_msg = guard.redact(msg)[0] if guard is not None else msg
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {safe_msg}", file=sys.stderr, flush=True)


def _split_command(text: str) -> tuple[str, str]:
    parts = text.strip().split(None, 1)
    head = parts[0]
    cmd = head.split("@", 1)[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    return (cmd, arg)


class TelegramBridge:
    """Routes Telegram updates for one bot to its single pinned AgentAdapter."""

    def __init__(
        self,
        config: BotConfig,
        client: TelegramClient,
        state: BotStateStore,
        adapter: AgentAdapter,
        clock_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
        token_guard: TokenGuard | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self.state = state
        self.adapter = adapter
        self._clock = clock_fn
        self._sleep = sleep_fn
        self._stop = False
        self._cached_models: list[ModelInfo] = []
        self._models_fetched_at: float = 0.0
        self._token_guard = token_guard or TokenGuard(
            config.token_file,
            protect_sibling_tokens=config.security.protect_sibling_tokens,
            leak_action=config.security.token_leak_action,
        )
        self.adapter.set_env_sanitizer(self._token_guard.sanitized_env)

    def _safe_log(self, msg: str) -> None:
        _log(msg, self._token_guard)

    def _safe_send(self, chat_id: int, text: str) -> None:
        safe_text, leaked = self._token_guard.protect_outgoing(text)
        if leaked:
            self._safe_log(
                f"[{self.config.bot_id}] blocked/redacted potential token leak in outgoing reply"
            )
        self.client.send_message(chat_id, safe_text)

    def request_stop(self) -> None:
        """Signal the polling loop to exit cleanly after the current step."""
        self._stop = True

    def reconcile_startup(self) -> str:
        """Align stored state with bot.toml's pinned agent and return active model."""
        return self.state.reconcile_agent(
            agent_name=self.config.agent.name,
            default_model=self.config.agent.default_model,
            allowed_models=self.config.agent.allowed_models,
        )

    def _active_model(self) -> str:
        return self.state.reconcile_agent(
            agent_name=self.config.agent.name,
            default_model=self.config.agent.default_model,
            allowed_models=self.config.agent.allowed_models,
        )

    def get_available_models(self, force_refresh: bool = False) -> list[ModelInfo]:
        """Fetch and cache models provided by this bot's pinned agent."""
        now = self._clock()
        ttl = self.config.agent.model_cache_ttl_seconds
        if not force_refresh and self._cached_models and (now - self._models_fetched_at) < ttl:
            return list(self._cached_models)

        models = self.adapter.list_models()
        allowed = self.config.agent.allowed_models
        if allowed:
            allowed_set = set(allowed)
            models = [m for m in models if m.id in allowed_set]

        self._cached_models = list(models)
        self._models_fetched_at = now
        return list(self._cached_models)

    def _handle_start(self, chat_id: int) -> None:
        owner = self.state.get_owner_chat_id()
        if owner is None:
            self.state.set_owner_chat_id(chat_id)
            active_model = self.reconcile_startup()
            self._safe_send(
                chat_id,
                "\n".join(
                    [
                        f"등록 완료: {self.config.name} ({self.config.bot_id})",
                        f"고정 에이전트: {self.config.agent.name}",
                        f"현재 모델: {active_model}",
                        "명령어: /status /models /model /new /help",
                        "그 외 모든 메시지는 에이전트에게 전달됩니다.",
                    ]
                ),
            )
            self._safe_log(f"[{self.config.bot_id}] owner registered")
            return

        if owner == chat_id:
            self._safe_send(
                chat_id,
                f"이미 등록된 소유자입니다 ({self.config.name}). /help 로 명령어를 확인할 수 있습니다.",
            )
            return

        self._safe_log(f"[{self.config.bot_id}] ignored unauthorized /start attempt")

    def _handle_status(self, chat_id: int) -> None:
        active_model = self._active_model()
        adapter_state = self.state.get_adapter_state()
        summary = self.adapter.session_summary(adapter_state)
        self._safe_send(
            chat_id,
            "\n".join(
                [
                    f"봇: {self.config.name} ({self.config.bot_id})",
                    f"고정 에이전트: {self.config.agent.name}",
                    f"현재 모델: {active_model}",
                    f"세션 상태: {summary}",
                    f"작업 디렉토리: {self.config.workdir}",
                ]
            ),
        )

    def _handle_models_list(self, chat_id: int) -> None:
        try:
            models = self.get_available_models(force_refresh=True)
        except AdapterError as exc:
            self._safe_send(chat_id, f"모델 목록을 조회하지 못했습니다: {exc}")
            return

        active_model = self._active_model()
        if not models:
            self._safe_send(
                chat_id,
                f"에이전트 {self.config.agent.name} 에서 선택 가능한 모델이 없습니다.",
            )
            return

        lines = [
            f"사용 가능한 모델 (봇: {self.config.bot_id}, 에이전트: {self.config.agent.name})",
            f"현재 모델: {active_model}",
            "",
        ]
        for idx, m in enumerate(models, 1):
            marker = " [현재]" if m.id == active_model else ""
            if m.label and m.label != m.id:
                lines.append(f"{idx}. {m.id} ({m.label}){marker}")
            else:
                lines.append(f"{idx}. {m.id}{marker}")
        lines.extend(["", "변경: /model <모델ID 또는 번호>"])
        self._safe_send(chat_id, "\n".join(lines))

    def _handle_model_select(self, chat_id: int, arg: str) -> None:
        try:
            models = self.get_available_models(force_refresh=True)
        except AdapterError as exc:
            self._safe_send(chat_id, f"모델 목록을 조회하지 못했습니다: {exc}")
            return

        if not models:
            self._safe_send(
                chat_id,
                f"에이전트 {self.config.agent.name} 에 선택 가능한 모델이 없습니다.",
            )
            return

        available_ids = {m.id for m in models}
        selected = ""

        if arg.isdigit():
            idx = int(arg)
            if 1 <= idx <= len(models):
                selected = models[idx - 1].id
            else:
                self._safe_send(
                    chat_id,
                    f"유효하지 않은 번호입니다: {arg} (허용 범위: 1~{len(models)}). /models 로 목록을 확인하세요.",
                )
                return
        else:
            candidate = self.adapter.resolve_model_alias(arg, models)
            if candidate in available_ids:
                selected = candidate
            else:
                self._safe_send(
                    chat_id,
                    "\n".join(
                        [
                            f"선택할 수 없는 모델입니다: {arg}",
                            f"이 봇({self.config.bot_id})은 {self.config.agent.name} 에이전트로 고정되어 있으며, 해당 에이전트가 제공하는 모델만 선택할 수 있습니다.",
                            "/models 로 허용 모델 목록을 확인하세요.",
                        ]
                    ),
                )
                return

        self.state.set_model(selected)
        note = f" (입력: {arg})" if arg != selected else ""
        self._safe_send(
            chat_id,
            f"모델 변경 완료: {selected}{note}\n에이전트: {self.config.agent.name}",
        )

    def _handle_new(self, chat_id: int) -> None:
        adapter_state = self.state.get_adapter_state()
        self.adapter.reset_session(adapter_state, self.config.workdir)
        self.state.set_adapter_state(adapter_state)
        self._safe_send(
            chat_id,
            "새 대화를 시작합니다. 다음 메시지부터 깨끗한 컨텍스트로 작동합니다.",
        )

    def _handle_agent_rejected(self, chat_id: int) -> None:
        self._safe_send(
            chat_id,
            "\n".join(
                [
                    f"이 봇({self.config.bot_id})은 설정 파일(bot.toml)에서 {self.config.agent.name} 에이전트로 고정되어 있어 채팅으로 에이전트를 변경할 수 없습니다.",
                    "모델 변경은 /models 또는 /model <모델ID 또는 번호> 를 사용하세요.",
                ]
            ),
        )

    def _handle_help(self, chat_id: int) -> None:
        self._safe_send(
            chat_id,
            "\n".join(
                [
                    f"명령어 안내 ({self.config.name}, 고정 에이전트: {self.config.agent.name})",
                    "/status - 현재 봇, 에이전트, 모델, 세션 상태 확인",
                    "/models - 현재 에이전트에서 선택 가능한 모델 목록 조회",
                    "/model <모델ID 또는 번호> - 모델 변경",
                    "/new - 현재 에이전트 대화 세션 초기화",
                    "/help - 명령어 안내 표시",
                ]
            ),
        )

    def _handle_command(self, chat_id: int, text: str) -> None:
        cmd, arg = _split_command(text)
        if cmd == "/start":
            self._handle_start(chat_id)
            return

        owner = self.state.get_owner_chat_id()
        if owner is None or chat_id != owner:
            self._safe_log(f"[{self.config.bot_id}] ignored unauthorized command {cmd}")
            return

        if cmd == "/status":
            self._handle_status(chat_id)
        elif cmd == "/models":
            self._handle_models_list(chat_id)
        elif cmd == "/model":
            if arg:
                self._handle_model_select(chat_id, arg)
            else:
                self._handle_models_list(chat_id)
        elif cmd == "/new":
            self._handle_new(chat_id)
        elif cmd == "/agent":
            self._handle_agent_rejected(chat_id)
        elif cmd == "/help":
            self._handle_help(chat_id)
        else:
            self._safe_send(
                chat_id,
                "알 수 없는 명령입니다. /status /models /model /new /help 만 지원합니다.",
            )

    def _handle_prompt(self, chat_id: int, text: str) -> None:
        owner = self.state.get_owner_chat_id()
        if owner is None:
            self._safe_log(f"[{self.config.bot_id}] prompt received before /start registration")
            self._safe_send(chat_id, "먼저 /start 로 소유자를 등록해주세요.")
            return
        if chat_id != owner:
            self._safe_log(f"[{self.config.bot_id}] ignored unauthorized message")
            return

        self._safe_send(chat_id, "처리 중...")
        active_model = self._active_model()
        adapter_state = self.state.get_adapter_state()
        try:
            response = self.adapter.invoke(
                prompt=text,
                model=active_model,
                state=adapter_state,
                workdir=self.config.workdir,
                timeout=self.config.timeout_seconds,
            )
        except Exception as exc:
            self.state.set_adapter_state(adapter_state)
            self._safe_log(f"[{self.config.bot_id}] adapter invoke unexpected error: {type(exc).__name__}")
            self._safe_send(chat_id, f"오류: 에이전트 실행 중 예외가 발생했습니다 ({type(exc).__name__}).")
            return

        self.state.set_adapter_state(adapter_state)
        if not response.ok:
            self._safe_send(chat_id, f"오류: {response.error or '에이전트 실행 실패'}")
            return

        self._safe_send(chat_id, response.text or "(응답 없음)")

    def handle_update(self, update: dict[str, Any]) -> None:
        """Process a single Telegram update dictionary."""
        msg = update.get("message") or update.get("edited_message")
        if not isinstance(msg, dict):
            return
        chat = msg.get("chat")
        chat_id = chat.get("id") if isinstance(chat, dict) else None
        text = (msg.get("text") or "").strip()
        if not isinstance(chat_id, int) or not text:
            return

        if text.startswith("/"):
            self._handle_command(chat_id, text)
        else:
            self._handle_prompt(chat_id, text)

    def _install_signal_handlers(self) -> None:
        def _on_signal(signum: int, _frame: Any) -> None:
            self._safe_log(f"[{self.config.bot_id}] received signal {signum}, stopping cleanly")
            self._stop = True

        signal.signal(signal.SIGTERM, _on_signal)
        signal.signal(signal.SIGINT, _on_signal)

    def run_forever(self) -> None:
        """Run isolated Telegram long-polling loop for this bot."""
        active_model = self.reconcile_startup()
        offset = self.state.get_offset()
        owner_registered = self.state.get_owner_chat_id() is not None
        self._safe_log(
            f"[{self.config.bot_id}] bridge started "
            f"(agent={self.config.agent.name}, model={active_model}, "
            f"owner_registered={owner_registered})"
        )
        self._install_signal_handlers()

        while not self._stop:
            try:
                updates = self.client.get_updates(offset)
            except TelegramAPIError as exc:
                self._safe_log(f"[{self.config.bot_id}] getUpdates error: {exc}")
                self._sleep(10)
                continue

            for update in updates:
                if self._stop:
                    break
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                    self.state.set_offset(offset)
                try:
                    self.handle_update(update)
                except Exception as exc:
                    self._safe_log(f"[{self.config.bot_id}] unhandled update error: {type(exc).__name__}: {exc}")
