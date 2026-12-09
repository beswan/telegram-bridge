"""Unit tests for scripts/set-token.sh (all isolated in temp dirs)."""

import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = _REPO_ROOT / "scripts" / "set-token.sh"


def _write_mock_bridge(path: Path, exit_code: int, message: str) -> None:
    path.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "{message}"\n'
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    os.chmod(path, 0o755)


def _write_bot_toml(bots_root: Path, bot_id: str, token_file: Path) -> None:
    bot_dir = bots_root / bot_id
    bot_dir.mkdir(parents=True, exist_ok=True)
    (bot_dir / "bot.toml").write_text(
        "\n".join(
            [
                "[bot]",
                f'id = "{bot_id}"',
                f'token_file = "{token_file}"',
                f'workdir = "{bot_dir}"',
                f'state_dir = "{bot_dir / "state"}"',
                "",
                "[agent]",
                'name = "agy"',
                'default_model = "gemini-4-hydrogen-medium"',
                "",
            ]
        ),
        encoding="utf-8",
    )


class SetTokenScriptTests(unittest.TestCase):
    def test_syntax_and_help(self) -> None:
        res_syntax = subprocess.run(["bash", "-n", str(_SCRIPT)], capture_output=True, text=True)
        self.assertEqual(res_syntax.returncode, 0, res_syntax.stderr)

        res_help = subprocess.run([str(_SCRIPT), "--help"], capture_output=True, text=True)
        self.assertEqual(res_help.returncode, 0)
        self.assertIn("Usage: telegram-set-token", res_help.stdout)

    def test_symlink_preserved_permissions_stripped_whitespace_no_secret_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_token = root / "legacy" / "token"
            real_token.parent.mkdir(parents=True)
            real_token.write_text("111111:OLD_SECRET_TOKEN_AAAA\n", encoding="utf-8")
            os.chmod(real_token, 0o600)

            tokens_dir = root / "tokens"
            tokens_dir.mkdir()
            link_path = tokens_dir / "main"
            link_path.symlink_to(real_token)

            bots_root = root / "bots"
            _write_bot_toml(bots_root, "main", link_path)

            mock_bridge = root / "mock-bridge"
            _write_mock_bridge(mock_bridge, 0, "Telegram account: @TestBot")

            new_secret = "222222:NEW_VALID_TOKEN_XYZ_12345"
            env = os.environ.copy()
            env["TELEGRAM_BRIDGE_BIN"] = str(mock_bridge)
            proc = subprocess.run(
                [
                    str(_SCRIPT),
                    "main",
                    "--bots-root",
                    str(bots_root),
                    "--no-restart",
                    "--from-stdin",
                ],
                input=f"  {new_secret}  \r\n",
                env=env,
                capture_output=True,
                text=True,
            )

            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(link_path.is_symlink())
            self.assertEqual(link_path.resolve(), real_token.resolve())
            self.assertEqual(real_token.read_text(encoding="utf-8"), f"{new_secret}\n")
            self.assertEqual(stat.S_IMODE(real_token.stat().st_mode), 0o600)
            self.assertNotIn(new_secret, proc.stdout)
            self.assertNotIn(new_secret, proc.stderr)

    def test_rollback_restores_previous_token_on_validation_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_token = root / "legacy" / "token"
            real_token.parent.mkdir(parents=True)
            old_secret = "111111:PREVIOUS_GOOD_TOKEN_AAA"
            real_token.write_text(f"{old_secret}\n", encoding="utf-8")
            os.chmod(real_token, 0o600)

            tokens_dir = root / "tokens"
            tokens_dir.mkdir()
            link_path = tokens_dir / "main"
            link_path.symlink_to(real_token)

            bots_root = root / "bots"
            _write_bot_toml(bots_root, "main", link_path)

            mock_bridge = root / "mock-bridge-fail"
            _write_mock_bridge(mock_bridge, 1, "ERROR: Telegram getMe failed: HTTP 401")

            bad_secret = "333333:BAD_TOKEN_FOR_ROLLBACK_TEST"
            env = os.environ.copy()
            env["TELEGRAM_BRIDGE_BIN"] = str(mock_bridge)
            proc = subprocess.run(
                [
                    str(_SCRIPT),
                    "main",
                    "--bots-root",
                    str(bots_root),
                    "--no-restart",
                    "--from-stdin",
                ],
                input=f"{bad_secret}\n",
                env=env,
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(proc.returncode, 0)
            self.assertTrue(link_path.is_symlink())
            self.assertEqual(real_token.read_text(encoding="utf-8"), f"{old_secret}\n")
            self.assertEqual(stat.S_IMODE(real_token.stat().st_mode), 0o600)
            self.assertIn("자동 복구", proc.stderr)
            self.assertNotIn(bad_secret, proc.stdout)
            self.assertNotIn(bad_secret, proc.stderr)

    def test_refuses_non_tty_without_from_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bots_root = root / "bots"
            tokens_dir = root / "tokens"
            tokens_dir.mkdir()
            _write_bot_toml(bots_root, "main", tokens_dir / "main")

            proc = subprocess.run(
                [str(_SCRIPT), "main", "--bots-root", str(bots_root), "--no-restart"],
                input="123456:SHOULD_NOT_ACCEPT\n",
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("TTY", proc.stderr)

    def test_warns_on_duplicate_hash_without_leaking_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tokens_dir = root / "tokens"
            tokens_dir.mkdir()
            shared_secret = "444444:SHARED_SECRET_TOKEN_ABCDEF"
            other_token = tokens_dir / "other"
            other_token.write_text(f"{shared_secret}\n", encoding="utf-8")
            os.chmod(other_token, 0o600)

            work_token = tokens_dir / "work"
            bots_root = root / "bots"
            _write_bot_toml(bots_root, "work", work_token)

            mock_bridge = root / "mock-bridge-ok"
            _write_mock_bridge(mock_bridge, 0, "Telegram account: @WorkBot")

            env = os.environ.copy()
            env["TELEGRAM_BRIDGE_BIN"] = str(mock_bridge)
            proc = subprocess.run(
                [
                    str(_SCRIPT),
                    "work",
                    "--bots-root",
                    str(bots_root),
                    "--no-restart",
                    "--from-stdin",
                ],
                input=f"{shared_secret}\n",
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("409 Conflict", proc.stderr)
            self.assertIn("other", proc.stderr)
            self.assertNotIn(shared_secret, proc.stdout)
            self.assertNotIn(shared_secret, proc.stderr)

    def test_omitted_bot_id_prompts_for_bot_name_first_then_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tokens_dir = root / "tokens"
            tokens_dir.mkdir()
            main_token = tokens_dir / "main"
            work_token = tokens_dir / "work"
            main_secret = "111111:MAIN_UNTOUCHED_SECRET_AAA"
            main_token.write_text(f"{main_secret}\n", encoding="utf-8")
            work_token.write_text("000000:OLD_WORK_SECRET_AAA\n", encoding="utf-8")
            os.chmod(main_token, 0o600)
            os.chmod(work_token, 0o600)

            bots_root = root / "bots"
            _write_bot_toml(bots_root, "main", main_token)
            _write_bot_toml(bots_root, "work", work_token)

            mock_bridge = root / "mock-bridge-ok"
            _write_mock_bridge(mock_bridge, 0, "Telegram account: @WorkBot")

            new_work_secret = "555555:NEW_WORK_SECRET_XYZ_987"
            env = os.environ.copy()
            env["TELEGRAM_BRIDGE_BIN"] = str(mock_bridge)
            proc = subprocess.run(
                [
                    str(_SCRIPT),
                    "--bots-root",
                    str(bots_root),
                    "--no-restart",
                    "--from-stdin",
                ],
                input=f"work\n{new_work_secret}\n",
                env=env,
                capture_output=True,
                text=True,
            )

            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("등록된 봇: main, work", proc.stdout)
            self.assertIn("대상 봇: work", proc.stdout)
            self.assertEqual(work_token.read_text(encoding="utf-8"), f"{new_work_secret}\n")
            self.assertEqual(main_token.read_text(encoding="utf-8"), f"{main_secret}\n")
            self.assertNotIn(new_work_secret, proc.stdout)
            self.assertNotIn(new_work_secret, proc.stderr)

    def test_omitted_bot_id_empty_line_defaults_to_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tokens_dir = root / "tokens"
            tokens_dir.mkdir()
            main_token = tokens_dir / "main"
            work_token = tokens_dir / "work"
            work_secret = "999999:WORK_UNTOUCHED_SECRET_AAA"
            main_token.write_text("111111:OLD_MAIN_SECRET_AAA\n", encoding="utf-8")
            work_token.write_text(f"{work_secret}\n", encoding="utf-8")
            os.chmod(main_token, 0o600)
            os.chmod(work_token, 0o600)

            bots_root = root / "bots"
            _write_bot_toml(bots_root, "main", main_token)
            _write_bot_toml(bots_root, "work", work_token)

            mock_bridge = root / "mock-bridge-ok"
            _write_mock_bridge(mock_bridge, 0, "Telegram account: @MainBot")

            new_main_secret = "666666:NEW_MAIN_DEFAULT_XYZ_123"
            env = os.environ.copy()
            env["TELEGRAM_BRIDGE_BIN"] = str(mock_bridge)
            proc = subprocess.run(
                [
                    str(_SCRIPT),
                    "--bots-root",
                    str(bots_root),
                    "--no-restart",
                    "--from-stdin",
                ],
                input=f"\n{new_main_secret}\n",
                env=env,
                capture_output=True,
                text=True,
            )

            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("대상 봇: main", proc.stdout)
            self.assertEqual(main_token.read_text(encoding="utf-8"), f"{new_main_secret}\n")
            self.assertEqual(work_token.read_text(encoding="utf-8"), f"{work_secret}\n")
            self.assertNotIn(new_main_secret, proc.stdout)
            self.assertNotIn(new_main_secret, proc.stderr)


if __name__ == "__main__":
    unittest.main()
