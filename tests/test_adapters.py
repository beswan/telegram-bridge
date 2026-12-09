"""Unit tests for AgyAdapter, OpenCodeAdapter, GenericCommandAdapter, and factory."""

import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from telegram_bridge.adapters import available_builtin_adapters, create_adapter
from telegram_bridge.adapters.agy import AgyAdapter
from telegram_bridge.adapters.base import AdapterError, ModelInfo
from telegram_bridge.adapters.command import GenericCommandAdapter
from telegram_bridge.adapters.opencode import OpenCodeAdapter


class FakeCompletedProcess:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class AgyAdapterTests(unittest.TestCase):
    def test_list_models_tab_parsing(self) -> None:
        adapter = AgyAdapter("main")
        stdout = "\n".join(
            [
                "gemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)",
                "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)",
                "",
            ]
        )
        with patch("subprocess.run", return_value=FakeCompletedProcess(0, stdout, "Fetching...")):
            models = adapter.list_models()
        self.assertEqual(
            models,
            [
                ModelInfo("gemini-4-hydrogen-medium", "Gemini 4 Hydrogen (Medium)"),
                ModelInfo("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
            ],
        )

    def test_resolve_alias_strictly_gated_by_available_models(self) -> None:
        adapter = AgyAdapter("main")
        models = [
            ModelInfo("gemini-4-hydrogen-medium", "Hydrogen"),
            ModelInfo("gemini-4-neon-xhigh", "Neon XHigh"),
        ]
        self.assertEqual(adapter.resolve_model_alias("hydrogen", models), "gemini-4-hydrogen-medium")
        self.assertEqual(adapter.resolve_model_alias("agy/neon-xhigh", models), "gemini-4-neon-xhigh")
        # carbon-medium is NOT in `models`, so alias must NOT resolve to an unavailable model.
        self.assertEqual(adapter.resolve_model_alias("carbon", models), "carbon")
        # Cross-agent model returns untouched so bridge rejects it.
        self.assertEqual(
            adapter.resolve_model_alias("opencode-go/qwen4-max", models),
            "opencode-go/qwen4-max",
        )

    def test_invoke_handles_leading_hyphen_prompt_and_deleted_conv_retry(self) -> None:
        adapter = AgyAdapter("main")
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            if cmd[1:3] == ["conversations", "list"]:
                return FakeCompletedProcess(0, "conv-old  1.0 MB  idle  test\n", "")
            if "--conversation" in cmd:
                err_json = json.dumps({"status": "ERROR", "response": "conversation not found"})
                return FakeCompletedProcess(0, err_json + "\n", "")
            ok_json = json.dumps(
                {"status": "SUCCESS", "response": "답변 완료", "conversation_id": "conv-new"}
            )
            return FakeCompletedProcess(0, ok_json + "\n", "")

        state = {"conversation_id": "conv-old"}
        with patch("subprocess.run", side_effect=fake_run):
            resp = adapter.invoke(
                "- leading hyphen prompt",
                "gemini-4-hydrogen-medium",
                state,
                Path("/tmp"),
                60,
            )

        self.assertTrue(resp.ok)
        self.assertEqual(resp.text, "답변 완료")
        self.assertEqual(state["conversation_id"], "conv-new")
        self.assertTrue(any(arg == "--prompt=- leading hyphen prompt" for arg in calls[-1]))

    def test_reset_session_does_not_call_opencode_and_handles_missing_binary(self) -> None:
        adapter = AgyAdapter("main")
        state = {"conversation_id": "conv-123"}
        with patch("subprocess.run", side_effect=FileNotFoundError("no external bin")):
            adapter.reset_session(state, Path("/tmp"))
        self.assertEqual(state, {})

        with patch("subprocess.run", side_effect=FileNotFoundError("missing agy")):
            resp = adapter.invoke("hi", "gemini-4-hydrogen-medium", state, Path("/tmp"), 60)
        self.assertFalse(resp.ok)
        self.assertIn("agy CLI를 찾을 수 없습니다", resp.error)


class OpenCodeAdapterTests(unittest.TestCase):
    def test_list_models_with_allowed_providers(self) -> None:
        adapter = OpenCodeAdapter("oc", {"allowed_providers": ["zai-coding-plan"]})
        stdout = "\n".join(
            [
                "alibaba-token-plan/qwen4-max",
                "zai-coding-plan/glm-5.4",
                "zai-coding-plan/glm-5.3-flash",
            ]
        )
        with patch("subprocess.run", return_value=FakeCompletedProcess(0, stdout, "")):
            models = adapter.list_models()
        self.assertEqual(
            [m.id for m in models],
            ["zai-coding-plan/glm-5.4", "zai-coding-plan/glm-5.3-flash"],
        )

    def test_invoke_ndjson_and_free_limit(self) -> None:
        adapter = OpenCodeAdapter("oc")
        ndjson = "\n".join(
            [
                json.dumps({"type": "text", "part": {"type": "text", "text": "첫 줄"}}),
                json.dumps({"type": "text", "part": {"type": "text", "text": "둘째 줄"}}),
            ]
        )
        with patch("subprocess.run", return_value=FakeCompletedProcess(0, ndjson, "")):
            resp = adapter.invoke("hello", "zai-coding-plan/glm-5.4", {}, Path("/tmp"), 60)
        self.assertTrue(resp.ok)
        self.assertEqual(resp.text, "첫 줄\n둘째 줄")

        err_line = json.dumps(
            {
                "type": "error",
                "error": {"type": "provider.free-limit", "message": "Free usage limit retryAfterMs: 3600000"},
            }
        )
        with patch("subprocess.run", return_value=FakeCompletedProcess(1, err_line, "")):
            resp2 = adapter.invoke("hello", "zai-coding-plan/glm-5.4", {}, Path("/tmp"), 60)
        self.assertFalse(resp2.ok)
        self.assertIn("1.0시간", resp2.error)

    def test_reset_session_safe_when_binary_missing(self) -> None:
        adapter = OpenCodeAdapter("oc")
        with patch("subprocess.run", side_effect=FileNotFoundError("opencode missing")):
            adapter.reset_session({"session_id": "s"}, Path("/tmp"))


class GenericCommandAdapterTests(unittest.TestCase):
    def test_invoke_substitutes_safely_with_shell_false(self) -> None:
        adapter = GenericCommandAdapter(
            "cmd-bot",
            {
                "invoke_argv": ["my-cli", "--model", "{model}", "--cwd", "{workdir}", "{prompt}"],
                "static_models": [{"id": "m1", "label": "Model 1"}, "m2"],
            },
        )
        self.assertEqual(
            adapter.list_models(),
            [ModelInfo("m1", "Model 1"), ModelInfo("m2", "")],
        )

        captured_kwargs = {}

        def fake_run(cmd, **kwargs):
            captured_kwargs["cmd"] = cmd
            captured_kwargs["shell"] = kwargs.get("shell")
            return FakeCompletedProcess(0, "ok-output", "")

        with patch("subprocess.run", side_effect=fake_run):
            # Prompt with unknown braces `{foo}` must NOT fail string substitution.
            resp = adapter.invoke("check {foo}", "m1", {}, Path("/work"), 30)

        self.assertTrue(resp.ok)
        self.assertEqual(resp.text, "ok-output")
        self.assertFalse(captured_kwargs["shell"])
        self.assertEqual(
            captured_kwargs["cmd"],
            ["my-cli", "--model", "m1", "--cwd", "/work", "check {foo}"],
        )


class AdapterFactoryTests(unittest.TestCase):
    def test_builtin_and_custom_class_loading(self) -> None:
        self.assertEqual(available_builtin_adapters(), ["agy", "command", "opencode"])
        self.assertIsInstance(create_adapter("agy", "b1", {}), AgyAdapter)
        loaded = create_adapter(
            "telegram_bridge.adapters.agy:AgyAdapter", "b1", {"binary": "/custom/agy"}
        )
        self.assertIsInstance(loaded, AgyAdapter)
        self.assertEqual(loaded.binary, "/custom/agy")

        with self.assertRaises(AdapterError):
            create_adapter("pathlib:Path", "b1", {})

        with self.assertRaises(AdapterError):
            create_adapter("nonexistent-agent", "b1", {})


if __name__ == "__main__":
    unittest.main()
