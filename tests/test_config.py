"""Unit tests for config loading, validation, and core independence."""

from pathlib import Path
import tempfile
import unittest

from telegram_bridge.config import ConfigError, discover_bots, load_bot_config


class ConfigTests(unittest.TestCase):
    def test_load_bot_config_defaults_and_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bot_dir = root / "bot1"
            bot_dir.mkdir()
            (bot_dir / "bot.toml").write_text(
                "\n".join(
                    [
                        "[bot]",
                        'token_file = "tokens/bot1.token"',
                        "",
                        "[agent]",
                        'name = "custom"',
                        'default_model = "m1"',
                    ]
                ),
                encoding="utf-8",
            )
            cfg = load_bot_config(bot_dir)
            self.assertEqual(cfg.bot_id, "bot1")
            self.assertEqual(cfg.name, "bot1")
            self.assertEqual(cfg.token_file, (bot_dir / "tokens/bot1.token").resolve())
            self.assertEqual(cfg.workdir, bot_dir.resolve())
            self.assertEqual(cfg.timeout_seconds, 1800)
            self.assertEqual(cfg.poll_seconds, 50)
            self.assertEqual(cfg.agent.name, "custom")
            self.assertEqual(cfg.agent.default_model, "m1")
            self.assertEqual(cfg.agent.allowed_models, [])
            self.assertEqual(cfg.security.token_leak_action, "block")
            self.assertTrue(cfg.security.protect_sibling_tokens)

            # Optional [security] overrides
            (bot_dir / "bot.toml").write_text(
                "\n".join(
                    [
                        "[bot]",
                        'token_file = "tokens/bot1.token"',
                        "[agent]",
                        'name = "custom"',
                        'default_model = "m1"',
                        "[security]",
                        'token_leak_action = "redact"',
                        "protect_sibling_tokens = false",
                    ]
                ),
                encoding="utf-8",
            )
            cfg2 = load_bot_config(bot_dir)
            self.assertEqual(cfg2.security.token_leak_action, "redact")
            self.assertFalse(cfg2.security.protect_sibling_tokens)

    def test_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bot_dir = Path(tmp) / "bad"
            bot_dir.mkdir()

            # Missing token_file
            (bot_dir / "bot.toml").write_text(
                '[bot]\nid = "bad"\n[agent]\nname = "x"\ndefault_model = "m"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_bot_config(bot_dir)

            # Invalid [security].token_leak_action
            (bot_dir / "bot.toml").write_text(
                "\n".join(
                    [
                        "[bot]",
                        'id = "ok"',
                        'token_file = "/tmp/t"',
                        "[agent]",
                        'name = "x"',
                        'default_model = "m"',
                        "[security]",
                        'token_leak_action = "ignore"',
                    ]
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_bot_config(bot_dir)

            # Invalid bot id
            (bot_dir / "bot.toml").write_text(
                '[bot]\nid = "bad id!"\ntoken_file = "/tmp/t"\n[agent]\nname = "x"\ndefault_model = "m"\n',
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_bot_config(bot_dir)

            # Invalid [security].token_leak_action
            (bot_dir / "bot.toml").write_text(
                "\n".join(
                    [
                        "[bot]",
                        'id = "ok"',
                        'token_file = "/tmp/t"',
                        "[agent]",
                        'name = "x"',
                        'default_model = "m"',
                        "[security]",
                        'token_leak_action = "ignore"',
                    ]
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_bot_config(bot_dir)

            # default_model not in allowed_models
            (bot_dir / "bot.toml").write_text(
                "\n".join(
                    [
                        "[bot]",
                        'id = "ok"',
                        'token_file = "/tmp/t"',
                        "[agent]",
                        'name = "x"',
                        'default_model = "m1"',
                        'allowed_models = ["m2"]',
                    ]
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_bot_config(bot_dir)

            # Invalid [security].token_leak_action
            (bot_dir / "bot.toml").write_text(
                "\n".join(
                    [
                        "[bot]",
                        'id = "ok"',
                        'token_file = "/tmp/t"',
                        "[agent]",
                        'name = "x"',
                        'default_model = "m"',
                        "[security]",
                        'token_leak_action = "ignore"',
                    ]
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_bot_config(bot_dir)

    def test_discover_bots_ignores_template_hidden_and_misc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for d in ("alpha", "beta", "_template", ".hidden", "results", "tmp"):
                (root / d).mkdir()
            (root / "alpha" / "bot.toml").write_text("", encoding="utf-8")
            (root / "beta" / "bot.toml").write_text("", encoding="utf-8")
            (root / "_template" / "bot.toml").write_text("", encoding="utf-8")
            (root / ".hidden" / "bot.toml").write_text("", encoding="utf-8")
            (root / "results" / "note.md").write_text("hi", encoding="utf-8")

            found = [p.name for p in discover_bots(root)]
            self.assertEqual(found, ["alpha", "beta"])

    def test_core_modules_have_no_hardcoded_agents(self) -> None:
        pkg_dir = Path(__file__).resolve().parent.parent / "telegram_bridge"
        for filename in ("config.py", "state.py", "telegram_api.py", "security.py", "bridge.py", "cli.py"):
            content = (pkg_dir / filename).read_text(encoding="utf-8").lower()
            self.assertNotIn("opencode", content, f"{filename} must not hardcode opencode")
            self.assertNotIn("agy", content, f"{filename} must not hardcode agy")


if __name__ == "__main__":
    unittest.main()
