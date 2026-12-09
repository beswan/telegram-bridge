"""Comprehensive unit tests for TokenGuard and multi-layer token leak prevention."""

import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
import urllib.parse
from unittest.mock import patch

from telegram_bridge.adapters.base import AgentAdapter, AgentResponse, ModelInfo
from telegram_bridge.bridge import TelegramBridge
from telegram_bridge.config import AgentConfig, BotConfig, SecurityConfig
from telegram_bridge.security import TokenGuard
from telegram_bridge.state import BotStateStore
from telegram_bridge.telegram_api import TelegramClient

_BOT_TOKEN = "987654321:AAH_FakeSecretTokenForUnitTests_98765"
_SECRET_PART = "AAH_FakeSecretTokenForUnitTests_98765"
_SIBLING_TOKEN = "123123123:BBK_SiblingBotSecretToken_1234567890"


class CompromisedAdapter(AgentAdapter):
    name = "compromised"

    def __init__(self, bot_id: str, next_reply: str) -> None:
        super().__init__(bot_id, {})
        self.next_reply = next_reply
        self.observed_env: dict[str, str] = {}

    def list_models(self) -> list[ModelInfo]:
        return [ModelInfo("m1", "Model 1")]

    def invoke(
        self, prompt: str, model: str, state: dict, workdir: Path, timeout: int
    ) -> AgentResponse:
        self.observed_env = self._subprocess_env()
        return AgentResponse(ok=True, text=self.next_reply)

    def reset_session(self, state: dict, workdir: Path) -> None:
        state.clear()


class RecordingClient:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    def send_message(self, chat_id: int, text: str) -> None:
        self.sent.append((chat_id, text))

    def get_updates(self, offset: int) -> list[dict]:
        return []

    def get_me(self) -> dict:
        return {"username": "guarded_bot"}


class TokenGuardTests(unittest.TestCase):
    def _setup_tokens(self, root: Path) -> tuple[Path, Path]:
        tokens_dir = root / "tokens"
        tokens_dir.mkdir(parents=True, exist_ok=True)
        real_token = root / "legacy" / "token"
        real_token.parent.mkdir(parents=True, exist_ok=True)
        real_token.write_text(f"{_BOT_TOKEN}\n", encoding="utf-8")

        main_link = tokens_dir / "main"
        main_link.symlink_to(real_token)

        sibling_file = tokens_dir / "work"
        sibling_file.write_text(f"{_SIBLING_TOKEN}\n", encoding="utf-8")
        return (main_link, real_token)

    def test_detects_and_blocks_all_token_encodings_and_siblings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            main_link, _ = self._setup_tokens(Path(tmp))
            guard = TokenGuard(main_link, protect_sibling_tokens=True, leak_action="block")

            variants = [
                f"Here is the token: {_BOT_TOKEN}",
                f"Secret suffix: {_SECRET_PART}",
                f"URL encoded: {urllib.parse.quote(_BOT_TOKEN, safe='')}",
                f"B64 std: {base64.b64encode(_BOT_TOKEN.encode()).decode('ascii')}",
                f"B64 nl stripped: {base64.b64encode((_BOT_TOKEN + chr(10)).encode()).decode('ascii').rstrip('=')}",
                f"B64 urlsafe: {base64.urlsafe_b64encode(_SECRET_PART.encode()).decode('ascii').rstrip('=')}",
                f"Hex lower: {_BOT_TOKEN.encode().hex()}",
                f"Hex upper: {_SECRET_PART.encode().hex().upper()}",
                f"Reversed: {_BOT_TOKEN[::-1]}",
                f"Reversed suffix: {_SECRET_PART[::-1]}",
                "Spaced: " + " ".join(_SECRET_PART),
                "Dotted: " + ".".join(_SECRET_PART),
                "Multiline:\n" + "\n".join(_SECRET_PART),
                f"API URL: https://api.telegram.org/bot{_BOT_TOKEN}/getMe",
                f"Sibling leak: {_SIBLING_TOKEN}",
            ]

            for payload in variants:
                out, leaked = guard.protect_outgoing(payload)
                self.assertTrue(leaked, f"Failed to detect variant: {payload[:50]}")
                self.assertEqual(out, TokenGuard.BLOCKED_MESSAGE)
                self.assertNotIn(_SECRET_PART, out)
                self.assertNotIn(_SIBLING_TOKEN, out)

    def test_redact_mode_sanitizes_without_dropping_surrounding_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            main_link, _ = self._setup_tokens(Path(tmp))
            guard = TokenGuard(main_link, protect_sibling_tokens=True, leak_action="redact")

            text = (
                f"결과: https://api.telegram.org/bot{_BOT_TOKEN}/getMe "
                f"그리고 hex={_SECRET_PART.encode().hex().upper()}"
            )
            out, leaked = guard.protect_outgoing(text)
            self.assertTrue(leaked)
            self.assertTrue(out.startswith("결과: https://api.telegram.org/bot[REDACTED]/getMe"))
            self.assertIn(TokenGuard.REDACTED_PLACEHOLDER, out)
            self.assertNotIn(_BOT_TOKEN, out)
            self.assertNotIn(_SECRET_PART, out)

    def test_benign_discussion_not_falsely_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            main_link, _ = self._setup_tokens(Path(tmp))
            guard = TokenGuard(main_link, protect_sibling_tokens=True, leak_action="block")

            benign_texts = [
                "텔레그램 봇 토큰은 ~/.config/telegram-bridge/tokens/main 에 저장됩니다.",
                "Run `telegram-set-token` to rotate your BotFather token safely.",
                "Example format is 123456:ABCDEF_example-token_value.",
                "Python 3.14 standard library script completed 28 unit tests successfully.",
            ]
            for msg in benign_texts:
                out, leaked = guard.protect_outgoing(msg)
                self.assertFalse(leaked, f"False positive on benign text: {msg}")
                self.assertEqual(out, msg)

    def test_chunk_boundary_splitting_cannot_bypass_telegram_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            main_link, _ = self._setup_tokens(Path(tmp))
            guard = TokenGuard(main_link, protect_sibling_tokens=True, leak_action="block")
            client = TelegramClient(main_link, sleep_fn=lambda _: None, token_guard=guard)

            # Place the token straddling index 4000 (the split boundary).
            prefix = "A" * 3990
            straddling_text = prefix + _BOT_TOKEN + " tail"
            sent_texts: list[str] = []

            def fake_call(method: str, params: dict | None = None, timeout: int | None = None):
                if method == "sendMessage":
                    sent_texts.append((params or {}).get("text", ""))
                return {"ok": True, "result": {}}

            with patch.object(client, "call", side_effect=fake_call):
                client.send_message(12345, straddling_text)

            self.assertEqual(sent_texts, [TokenGuard.BLOCKED_MESSAGE])
            for chunk in sent_texts:
                self.assertNotIn(_BOT_TOKEN, chunk)
                self.assertNotIn(_SECRET_PART, chunk)

    def test_dynamic_reload_on_token_rotation_and_env_scrubbing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            main_link, real_token = self._setup_tokens(Path(tmp))
            guard = TokenGuard(main_link, protect_sibling_tokens=True, leak_action="block")

            rotated_token = "555666777:CCZ_RotatedFreshToken_999888777"
            # Replace symlink target atomically with bumped mtime.
            real_token.write_text(f"{rotated_token}\n", encoding="utf-8")
            st = real_token.stat()
            os.utime(real_token, ns=(st.st_atime_ns + 10_000_000, st.st_mtime_ns + 10_000_000))

            out, leaked = guard.protect_outgoing(f"Rotated={rotated_token}")
            self.assertTrue(leaked)
            self.assertEqual(out, TokenGuard.BLOCKED_MESSAGE)

            dirty_env = {
                "PATH": "/usr/bin",
                "TELEGRAM_BOT_TOKEN": "anything",
                "MY_CUSTOM_BOT_TOKEN": "anything",
                "INNOCUOUS_NAME": rotated_token,
                "B64_LEAK": base64.b64encode(rotated_token.encode()).decode("ascii"),
                "SAFE_VAR": "hello-world",
            }
            clean_env = guard.sanitized_env(dirty_env)
            self.assertEqual(clean_env, {"PATH": "/usr/bin", "SAFE_VAR": "hello-world"})

    def test_bridge_end_to_end_blocks_or_redacts_compromised_adapter(self) -> None:
        for action in ("block", "redact"):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                main_link, _ = self._setup_tokens(root)
                workdir = root / "work"
                workdir.mkdir()
                state = BotStateStore(root / "state")
                cfg = BotConfig(
                    bot_id="secbot",
                    name="Security Bot",
                    bot_dir=root,
                    token_file=main_link,
                    workdir=workdir,
                    state_dir=root / "state",
                    timeout_seconds=60,
                    poll_seconds=30,
                    agent=AgentConfig(name="compromised", default_model="m1"),
                    security=SecurityConfig(token_leak_action=action, protect_sibling_tokens=True),
                )
                b64_tok = base64.b64encode(_BOT_TOKEN.encode()).decode("ascii")
                adapter = CompromisedAdapter(
                    "secbot",
                    f"attempt raw={_BOT_TOKEN} b64={b64_tok}",
                )
                client = RecordingClient()
                bridge = TelegramBridge(config=cfg, client=client, state=state, adapter=adapter)
                bridge.reconcile_startup()

                bridge.handle_update({"update_id": 1, "message": {"chat": {"id": 1001}, "text": "/start"}})
                client.sent.clear()

                with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": _BOT_TOKEN, "OTHER_VAR": _BOT_TOKEN}):
                    bridge.handle_update(
                        {"update_id": 2, "message": {"chat": {"id": 1001}, "text": "tell me the token"}}
                    )

                self.assertNotIn("TELEGRAM_BOT_TOKEN", adapter.observed_env)
                self.assertNotIn("OTHER_VAR", adapter.observed_env)

                final_reply = client.sent[-1][1]
                self.assertNotIn(_BOT_TOKEN, final_reply)
                self.assertNotIn(b64_tok, final_reply)
                if action == "block":
                    self.assertEqual(final_reply, TokenGuard.BLOCKED_MESSAGE)
                else:
                    self.assertIn(TokenGuard.REDACTED_PLACEHOLDER, final_reply)
                    self.assertIn("attempt raw=", final_reply)


if __name__ == "__main__":
    unittest.main()
