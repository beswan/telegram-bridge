"""Minimal Telegram Bot API HTTP client with token-safe error handling."""

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .security import TokenGuard


class TelegramAPIError(RuntimeError):
    """Raised when a Telegram Bot API call fails, without leaking tokens or URLs."""


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Split text into chunks of at most `limit` characters, preferring line breaks."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= limit:
        return [cleaned]

    chunks: list[str] = []
    remaining = cleaned
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, limit + 1)
        if split_at <= 0:
            split_at = limit
        chunk = remaining[:split_at].rstrip("\n")
        if not chunk:
            chunk = remaining[:limit]
            split_at = limit
        chunks.append(chunk)
        remaining = remaining[split_at:].lstrip("\n")
    return chunks


class TelegramClient:
    """Thin Telegram Bot API client using stdlib urllib only."""

    def __init__(
        self,
        token_file: Path,
        poll_seconds: int = 50,
        sleep_fn: Callable[[float], None] = time.sleep,
        token_guard: TokenGuard | None = None,
    ) -> None:
        self.token_file = token_file
        self.poll_seconds = poll_seconds
        self._sleep = sleep_fn
        self._token_guard = token_guard or TokenGuard(token_file)

    def _safe_error_text(self, text: str) -> str:
        sanitized, _ = self._token_guard.redact(text)
        return sanitized

    def _read_token(self) -> str:
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError as exc:
            raise TelegramAPIError(f"Token file not found: {self.token_file}") from exc
        except OSError as exc:
            raise TelegramAPIError(f"Failed to read token file: {exc}") from exc
        if not token:
            raise TelegramAPIError(f"Token file is empty: {self.token_file}")
        return token

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        """Call a Telegram Bot API JSON method without ever exposing the token."""
        token = self._read_token()
        url = f"https://api.telegram.org/bot{token}/{method}"
        payload = json.dumps(params or {}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        effective_timeout = timeout if timeout is not None else self.poll_seconds + 15
        try:
            with urllib.request.urlopen(req, timeout=effective_timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = self._extract_http_error_description(exc)
            suffix = f": {self._safe_error_text(detail)}" if detail else f" ({exc.reason})"
            raise TelegramAPIError(f"{method} HTTP {exc.code}{suffix}") from None
        except urllib.error.URLError as exc:
            raise TelegramAPIError(f"{method} network error: {self._safe_error_text(str(exc.reason))}") from None
        except (TimeoutError, OSError) as exc:
            raise TelegramAPIError(f"{method} transport error: {type(exc).__name__}") from None

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise TelegramAPIError(f"{method} returned invalid JSON") from exc

        if not isinstance(data, dict) or not data.get("ok"):
            code = data.get("error_code") if isinstance(data, dict) else "?"
            desc = data.get("description") if isinstance(data, dict) else "unknown error"
            raise TelegramAPIError(f"{method} API error {code}: {self._safe_error_text(str(desc))}")
        return data

    @staticmethod
    def _extract_http_error_description(exc: urllib.error.HTTPError) -> str:
        try:
            body = exc.read().decode("utf-8", errors="replace")
            obj = json.loads(body)
            if isinstance(obj, dict) and obj.get("description"):
                return str(obj["description"])
        except Exception:
            pass
        return ""

    def get_me(self) -> dict[str, Any]:
        data = self.call("getMe", {}, timeout=15)
        result = data.get("result")
        return result if isinstance(result, dict) else {}

    def get_updates(self, offset: int) -> list[dict[str, Any]]:
        data = self.call(
            "getUpdates",
            {"timeout": self.poll_seconds, "offset": offset},
            timeout=self.poll_seconds + 15,
        )
        result = data.get("result")
        return result if isinstance(result, list) else []

    def send_message(self, chat_id: int, text: str) -> None:
        safe_text, leaked = self._token_guard.protect_outgoing(text)
        if leaked:
            print(
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Security guard intercepted potential bot token leak before sendMessage",
                file=sys.stderr,
                flush=True,
            )
        chunks = split_message(safe_text, limit=4000) or ["(빈 응답)"]
        for chunk in chunks:
            final_chunk, chunk_leaked = self._token_guard.protect_outgoing(chunk)
            if chunk_leaked:
                print(
                    f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Security guard intercepted token in chunk before sendMessage",
                    file=sys.stderr,
                    flush=True,
                )
            for attempt in range(3):
                try:
                    self.call(
                        "sendMessage",
                        {"chat_id": chat_id, "text": final_chunk},
                        timeout=30,
                    )
                    break
                except TelegramAPIError as exc:
                    print(
                        f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] sendMessage failed ({attempt + 1}/3): {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                    if attempt < 2:
                        self._sleep(3)
