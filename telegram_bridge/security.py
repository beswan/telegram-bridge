"""Multi-layer Telegram bot token leak detection, redaction, and env scrubbing."""

import base64
import os
from pathlib import Path
import re
import threading
import urllib.parse

_BOT_API_URL_RE = re.compile(
    r"https?://api\.telegram\.org/bot[^/\s\"'<>]+",
    re.IGNORECASE,
)
_SENSITIVE_ENV_NAME_RE = re.compile(
    r"(?:^|_)(?:TELEGRAM.*TOKEN|BOT_TOKEN)(?:$|_)",
    re.IGNORECASE,
)
_MIN_SECRET_LEN = 12


class TokenGuard:
    """Protects bot tokens across outgoing messages, logs, errors, and subprocess envs."""

    BLOCKED_MESSAGE = "보안 정책에 의해 응답이 차단되었습니다: 봇 토큰 노출 시도가 감지되었습니다."
    REDACTED_PLACEHOLDER = "[REDACTED_BOT_TOKEN]"
    VALID_ACTIONS = ("block", "redact")

    def __init__(
        self,
        token_file: Path,
        protect_sibling_tokens: bool = True,
        leak_action: str = "block",
    ) -> None:
        if leak_action not in self.VALID_ACTIONS:
            raise ValueError(
                f"Invalid leak_action '{leak_action}' (expected one of {self.VALID_ACTIONS})"
            )
        self.token_file = token_file
        self.protect_sibling_tokens = protect_sibling_tokens
        self.leak_action = leak_action
        self._lock = threading.Lock()
        self._cached_sig: tuple[tuple[str, int, int], ...] = ()
        self._literal_re: re.Pattern[str] | None = None
        self._hex_re: re.Pattern[str] | None = None
        self._obfuscated_res: list[re.Pattern[str]] = []

    def _candidate_token_files(self) -> list[Path]:
        candidates: list[Path] = [self.token_file]
        seen_raw: set[str] = {str(self.token_file)}
        if self.protect_sibling_tokens:
            parent = self.token_file.parent
            if parent.is_dir():
                try:
                    for entry in sorted(parent.iterdir(), key=lambda p: p.name):
                        if entry.name.startswith("."):
                            continue
                        key = str(entry)
                        if key not in seen_raw:
                            seen_raw.add(key)
                            candidates.append(entry)
                except OSError:
                    pass
        return candidates

    def _refresh_if_changed(self) -> None:
        candidates = self._candidate_token_files()
        sig_items: list[tuple[str, int, int]] = []
        readable_paths: list[Path] = []
        for path in candidates:
            try:
                st = path.stat()
            except OSError:
                continue
            if path.is_file():
                resolved = str(path.resolve())
                sig_items.append((resolved, st.st_mtime_ns, st.st_size))
                readable_paths.append(path)

        sig = tuple(sig_items)
        if sig == self._cached_sig:
            return

        tokens: list[str] = []
        seen_tokens: set[str] = set()
        for path in readable_paths:
            try:
                tok = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if len(tok) >= _MIN_SECRET_LEN and tok not in seen_tokens:
                seen_tokens.add(tok)
                tokens.append(tok)

        literals: set[str] = set()
        hexes: set[str] = set()
        obfuscated: list[re.Pattern[str]] = []

        for tok in tokens:
            candidates_raw = [tok]
            secret_part = tok.split(":", 1)[1].strip() if ":" in tok else ""
            if len(secret_part) >= _MIN_SECRET_LEN:
                candidates_raw.append(secret_part)

            for raw_item in candidates_raw:
                literals.add(raw_item)
                reversed_item = raw_item[::-1]
                if len(reversed_item) >= _MIN_SECRET_LEN:
                    literals.add(reversed_item)

                quoted = urllib.parse.quote(raw_item, safe="")
                if len(quoted) >= _MIN_SECRET_LEN:
                    literals.add(quoted)

                for payload_str in (raw_item, raw_item + "\n"):
                    raw_bytes = payload_str.encode("utf-8")
                    for b64_bytes in (
                        base64.b64encode(raw_bytes),
                        base64.urlsafe_b64encode(raw_bytes),
                    ):
                        b64_text = b64_bytes.decode("ascii")
                        for variant in (b64_text, b64_text.rstrip("=")):
                            if len(variant) >= _MIN_SECRET_LEN:
                                literals.add(variant)

                hex_str = raw_item.encode("utf-8").hex()
                if len(hex_str) >= _MIN_SECRET_LEN * 2:
                    hexes.add(hex_str)

            obf_target = secret_part if len(secret_part) >= _MIN_SECRET_LEN else tok
            sep = r"[\s.,|/\\:;*`'\"-]{0,3}"
            obf_pattern = sep.join(re.escape(ch) for ch in obf_target)
            obfuscated.append(re.compile(obf_pattern))

        if literals:
            ordered_literals = sorted(literals, key=len, reverse=True)
            literal_re: re.Pattern[str] | None = re.compile(
                "|".join(re.escape(item) for item in ordered_literals)
            )
        else:
            literal_re = None

        if hexes:
            ordered_hexes = sorted(hexes, key=len, reverse=True)
            hex_re: re.Pattern[str] | None = re.compile(
                "|".join(re.escape(item) for item in ordered_hexes),
                re.IGNORECASE,
            )
        else:
            hex_re = None

        self._literal_re = literal_re
        self._hex_re = hex_re
        self._obfuscated_res = obfuscated
        self._cached_sig = sig

    def contains_token(self, text: str) -> bool:
        """Return True if `text` contains any protected token or obfuscated variant."""
        if not text:
            return False
        if _BOT_API_URL_RE.search(text):
            return True
        with self._lock:
            self._refresh_if_changed()
            literal_re = self._literal_re
            hex_re = self._hex_re
            obf_res = list(self._obfuscated_res)

        if literal_re is not None and literal_re.search(text):
            return True
        if hex_re is not None and hex_re.search(text):
            return True
        return any(pattern.search(text) for pattern in obf_res)

    def redact(self, text: str) -> tuple[str, bool]:
        """Redact protected tokens from `text` and report `(sanitized_text, leaked)`."""
        if not text:
            return (text, False)

        leaked = False
        out = text

        out, url_hits = _BOT_API_URL_RE.subn("https://api.telegram.org/bot[REDACTED]", out)
        if url_hits:
            leaked = True

        with self._lock:
            self._refresh_if_changed()
            literal_re = self._literal_re
            hex_re = self._hex_re
            obf_res = list(self._obfuscated_res)

        if literal_re is not None:
            out, hits = literal_re.subn(self.REDACTED_PLACEHOLDER, out)
            if hits:
                leaked = True

        if hex_re is not None:
            out, hits = hex_re.subn(self.REDACTED_PLACEHOLDER, out)
            if hits:
                leaked = True

        for pattern in obf_res:
            out, hits = pattern.subn(self.REDACTED_PLACEHOLDER, out)
            if hits:
                leaked = True

        return (out, leaked)

    def protect_outgoing(self, text: str) -> tuple[str, bool]:
        """Apply configured leak policy (`block` or `redact`) to outgoing text."""
        sanitized, leaked = self.redact(text)
        if not leaked:
            return (text, False)
        if self.leak_action == "block":
            return (self.BLOCKED_MESSAGE, True)
        return (sanitized, True)

    def sanitized_env(self, base_env: dict[str, str] | None = None) -> dict[str, str]:
        """Return an env dict stripped of sensitive token variable names and values."""
        source = os.environ if base_env is None else base_env
        clean: dict[str, str] = {}
        for key, value in source.items():
            if _SENSITIVE_ENV_NAME_RE.search(key):
                continue
            if self.contains_token(value):
                continue
            clean[key] = value
        return clean
