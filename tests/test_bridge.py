"""Unit tests for TelegramAPI safety, message splitting, and TelegramBridge commands."""

import io
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from telegram_bridge.adapters.base import AgentAdapter, AgentResponse, ModelInfo
from telegram_bridge.bridge import TelegramBridge
from telegram_bridge.config import AgentConfig, BotConfig
from telegram_bridge.state import BotStateStore
from telegram_bridge.telegram_api import TelegramAPIError, TelegramClient, split_message


class FakeClient:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    def send_message(self, chat_id: int, text: str) -> None:
        self.sent.append((chat_id, text))

    def get_updates(self, offset: int) -> list[dict]:
        return []

    def get_me(self) -> dict:
        return {"username": "test_bot"}


class DummyAdapter(AgentAdapter):
    name = "dummy"

    def __init__(self, bot_id: str, models: list[ModelInfo]) -> None:
        super().__init__(bot_id, {})
        self.models = models
        self.invocations: list[tuple[str, str]] = []
        self.reset_called = False
        self.raise_on_invoke = False

    def list_models(self) -> list[ModelInfo]:
        return list(self.models)

    def invoke(
        self, prompt: str, model: str, state: dict, workdir: Path, timeout: int
    ) -> AgentResponse:
        if self.raise_on_invoke:
            raise RuntimeError("boom")
        self.invocations.append((prompt, model))
        state["session_token"] = "sess-1"
        return AgentResponse(ok=True, text=f"[{model}] {prompt}")

    def reset_session(self, state: dict, workdir: Path) -> None:
        self.reset_called = True
        state.clear()

    def session_summary(self, state: dict) -> str:
        return f"dummy: {state.get('session_token', 'none')}"


def _make_bridge(
    tmp: str,
    allowed_models: list[str] | None = None,
) -> tuple[TelegramBridge, FakeClient, BotStateStore, DummyAdapter]:
    root = Path(tmp)
    token_file = root / "token"
    token_file.write_text("SECRET_BOT_TOKEN_DO_NOT_LEAK", encoding="utf-8")
    workdir = root / "work"
    workdir.mkdir()
    state = BotStateStore(root / "state")
    cfg = BotConfig(
        bot_id="testbot",
        name="Test Bot",
        bot_dir=root,
        token_file=token_file,
        workdir=workdir,
        state_dir=root / "state",
        timeout_seconds=60,
        poll_seconds=30,
        agent=AgentConfig(
            name="dummy",
            default_model="model-a",
            allowed_models=allowed_models or [],
            model_cache_ttl_seconds=300,
            options={},
        ),
    )
    adapter = DummyAdapter(
        "testbot",
        [
            ModelInfo("model-a", "Model A"),
            ModelInfo("model-b", "Model B"),
            ModelInfo("model-c", "Model C"),
        ],
    )
    client = FakeClient()
    bridge = TelegramBridge(config=cfg, client=client, state=state, adapter=adapter)
    bridge.reconcile_startup()
    return (bridge, client, state, adapter)


class TelegramAPISafetyTests(unittest.TestCase):
    def test_split_message_prefers_newlines_and_respects_limit(self) -> None:
        lines = [f"line-{i:03d}" for i in range(60)]
        text = "\n".join(lines)
        chunks = split_message(text, limit=100)
        self.assertTrue(len(chunks) > 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 100)
        self.assertEqual("\n".join(chunks), text)

        long_line = "x" * 250
        hard_chunks = split_message(long_line, limit=100)
        self.assertEqual([len(c) for c in hard_chunks], [100, 100, 50])

    def test_http_error_never_leaks_bot_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "token"
            secret = "999999999:SUPER_SECRET_BOT_TOKEN_XYZ"
            token_file.write_text(secret, encoding="utf-8")
            client = TelegramClient(token_file, sleep_fn=lambda _: None)

            err = urllib.error.HTTPError(
                url=f"https://api.telegram.org/bot{secret}/getUpdates",
                code=409,
                msg="Conflict",
                hdrs=None,
                fp=io.BytesIO(b'{"ok":false,"description":"Conflict: terminated by other getUpdates"}'),
            )
            with patch("urllib.request.urlopen", side_effect=err):
                with self.assertRaises(TelegramAPIError) as ctx:
                    client.get_updates(0)
            self.assertNotIn(secret, str(ctx.exception))
            self.assertIn("409", str(ctx.exception))


class BridgeBehaviorTests(unittest.TestCase):
    def _update(self, chat_id: int, text: str, update_id: int = 1) -> dict:
        return {"update_id": update_id, "message": {"chat": {"id": chat_id}, "text": text}}

    def test_owner_registration_and_unauthorized_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge, client, state, _ = _make_bridge(tmp)
            bridge.handle_update(self._update(1001, "/status"))
            self.assertEqual(client.sent, [])

            bridge.handle_update(self._update(1001, "/start"))
            self.assertEqual(state.get_owner_chat_id(), 1001)
            self.assertIn("등록 완료", client.sent[-1][1])

            client.sent.clear()
            bridge.handle_update(self._update(2002, "/start"))
            bridge.handle_update(self._update(2002, "/models"))
            bridge.handle_update(self._update(2002, "hello"))
            self.assertEqual(client.sent, [])

    def test_model_list_selection_and_cross_agent_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge, client, state, adapter = _make_bridge(
                tmp, allowed_models=["model-a", "model-b"]
            )
            bridge.handle_update(self._update(1001, "/start"))
            client.sent.clear()

            bridge.handle_update(self._update(1001, "/models"))
            models_msg = client.sent[-1][1]
            self.assertIn("1. model-a", models_msg)
            self.assertIn("2. model-b", models_msg)
            self.assertNotIn("model-c", models_msg)

            # Switch by 1-based index
            bridge.handle_update(self._update(1001, "/model 2"))
            self.assertEqual(state.get_model(), "model-b")
            self.assertIn("모델 변경 완료: model-b", client.sent[-1][1])

            # Cross-agent or disallowed model must be rejected without modifying state
            bridge.handle_update(self._update(1001, "/model other-agent/gpt"))
            self.assertEqual(state.get_model(), "model-b")
            self.assertIn("선택할 수 없는 모델입니다", client.sent[-1][1])

            bridge.handle_update(self._update(1001, "/model model-c"))
            self.assertEqual(state.get_model(), "model-b")

            # Agent switching from chat is explicitly disallowed
            bridge.handle_update(self._update(1001, "/agent opencode"))
            self.assertIn("고정되어 있어 채팅으로 에이전트를 변경할 수 없습니다", client.sent[-1][1])

            # Plain prompt invokes current model and stores adapter state
            bridge.handle_update(self._update(1001, "테스트 질문"))
            self.assertEqual(adapter.invocations, [("테스트 질문", "model-b")])
            self.assertEqual(state.get_adapter_state(), {"session_token": "sess-1"})
            self.assertEqual(client.sent[-1][1], "[model-b] 테스트 질문")

            # /new resets session via adapter
            bridge.handle_update(self._update(1001, "/new"))
            self.assertTrue(adapter.reset_called)
            self.assertEqual(state.get_adapter_state(), {})

    def test_unexpected_adapter_error_is_isolated_and_plain_text_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge, client, _, adapter = _make_bridge(tmp)
            bridge.handle_update(self._update(1001, "/start"))
            adapter.raise_on_invoke = True
            bridge.handle_update(self._update(1001, "will fail"))
            self.assertIn("예외가 발생했습니다", client.sent[-1][1])

            # Check plain-text policy on help and status messages
            client.sent.clear()
            bridge.handle_update(self._update(1001, "/help"))
            bridge.handle_update(self._update(1001, "/status"))
            for _, msg in client.sent:
                self.assertNotIn("**", msg)
                self.assertNotIn("`", msg)


if __name__ == "__main__":
    unittest.main()
