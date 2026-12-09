"""Unit tests for per-bot atomic state persistence and agent reconciliation."""

from pathlib import Path
import tempfile
import unittest

from telegram_bridge.state import BotStateStore


class StateTests(unittest.TestCase):
    def test_basic_atomic_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStateStore(Path(tmp) / "state")
            self.assertIsNone(store.get_owner_chat_id())
            self.assertEqual(store.get_offset(), 0)
            self.assertEqual(store.get_model(), "")

            store.set_owner_chat_id(123456)
            store.set_offset(42)
            store.set_model("model-a")
            store.set_adapter_state({"conversation_id": "conv-1"})

            self.assertEqual(store.get_owner_chat_id(), 123456)
            self.assertEqual(store.get_offset(), 42)
            self.assertEqual(store.get_model(), "model-a")
            self.assertEqual(store.get_adapter_state(), {"conversation_id": "conv-1"})

    def test_reconcile_resets_state_when_agent_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStateStore(Path(tmp) / "state")
            store.set_meta({"agent": "old-agent"})
            store.set_model("old-model")
            store.set_adapter_state({"conversation_id": "abc"})

            active = store.reconcile_agent("new-agent", "new-default")
            self.assertEqual(active, "new-default")
            self.assertEqual(store.get_model(), "new-default")
            self.assertEqual(store.get_adapter_state(), {})
            self.assertEqual(store.get_meta(), {"agent": "new-agent"})

    def test_reconcile_resets_disallowed_model_without_wiping_same_agent_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = BotStateStore(Path(tmp) / "state")
            store.set_meta({"agent": "agent-a"})
            store.set_model("model-disallowed")
            store.set_adapter_state({"conversation_id": "keep-me"})

            active = store.reconcile_agent(
                "agent-a",
                "model-1",
                allowed_models=["model-1", "model-2"],
            )
            self.assertEqual(active, "model-1")
            self.assertEqual(store.get_model(), "model-1")
            self.assertEqual(store.get_adapter_state(), {"conversation_id": "keep-me"})


if __name__ == "__main__":
    unittest.main()
