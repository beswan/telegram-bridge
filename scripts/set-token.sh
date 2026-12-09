#!/usr/bin/env bash
set -euo pipefail
umask 077

DEFAULT_BOTS_ROOT="/home/user/workspace/telegram-bot"
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
REPO_ROOT="$(cd "$(dirname "$SCRIPT_PATH")/.." && pwd)"
BRIDGE_BIN="${TELEGRAM_BRIDGE_BIN:-$REPO_ROOT/telegram-bridge}"

BOT_ID=""
BOTS_ROOT="$DEFAULT_BOTS_ROOT"
NO_RESTART=0
FROM_STDIN=0

usage() {
  cat <<'EOF'
Usage: telegram-set-token [BOT_ID] [OPTIONS]

Safely enter a Telegram BotFather token without echo/history exposure,
validate it against Telegram API (`getMe`), auto-rollback on failure,
and restart `telegram-bridge@<BOT_ID>.service` when configured.

Arguments:
  BOT_ID              Bot ID under bots root (if omitted, prompts interactively)

Options:
  --bots-root PATH    Root directory of bot folders (default: /home/user/workspace/telegram-bot)
  --no-restart        Update and validate token only; skip systemd restart
  --from-stdin        Read token from stdin without TTY prompt (for scripted tests)
  -h, --help          Show this help message and exit
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --bots-root)
      [ "$#" -ge 2 ] || { echo "오류: --bots-root 인자가 비어 있습니다." >&2; exit 2; }
      BOTS_ROOT="$2"
      shift 2
      ;;
    --bots-root=*)
      BOTS_ROOT="${1#*=}"
      shift
      ;;
    --no-restart)
      NO_RESTART=1
      shift
      ;;
    --from-stdin)
      FROM_STDIN=1
      shift
      ;;
    -*)
      echo "오류: 알 수 없는 옵션입니다: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      if [ -n "$BOT_ID" ]; then
        echo "오류: BOT_ID는 하나만 지정할 수 있습니다." >&2
        exit 2
      fi
      BOT_ID="$1"
      shift
      ;;
  esac
done

if [ "$FROM_STDIN" -eq 0 ] && [ ! -t 0 ]; then
  echo "오류: 터미널 TTY 환경에서 직접 실행해야 안전하게 숨김 입력을 받을 수 있습니다." >&2
  exit 1
fi

if [ -z "$BOT_ID" ]; then
  KNOWN_BOTS="$(python3 -c '
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from telegram_bridge.config import discover_bots
names = [p.name for p in discover_bots(Path(sys.argv[2]))]
print(", ".join(names) if names else "(없음)")
' "$REPO_ROOT" "$BOTS_ROOT")"
  echo "등록된 봇: $KNOWN_BOTS"
  if [ "$FROM_STDIN" -eq 1 ]; then
    IFS= read -r BOT_ID || true
  else
    read -rp "대상 봇 이름 입력 (예: main, work / 기본값: main): " BOT_ID
  fi
  BOT_ID="${BOT_ID//[[:space:]]/}"
  BOT_ID="${BOT_ID:-main}"
fi

if [[ ! "$BOT_ID" =~ ^[A-Za-z0-9_-]{1,32}$ ]]; then
  echo "오류: BOT_ID는 [A-Za-z0-9_-] 1~32자여야 합니다: $BOT_ID" >&2
  exit 2
fi

BOT_DIR="$BOTS_ROOT/$BOT_ID"
HAS_BOT_TOML=0
if [ -f "$BOT_DIR/bot.toml" ]; then
  HAS_BOT_TOML=1
  LINK_PATH="$(python3 -c '
import os, sys, tomllib
from pathlib import Path

bot_dir = Path(sys.argv[1]).expanduser().resolve()
with (bot_dir / "bot.toml").open("rb") as f:
    raw = tomllib.load(f)
tok = raw.get("bot", {}).get("token_file")
if not isinstance(tok, str) or not tok.strip():
    raise SystemExit("bot.toml에 [bot].token_file이 없습니다.")
p = Path(tok.strip()).expanduser()
if not p.is_absolute():
    p = bot_dir / p
print(os.path.normpath(str(p)))
' "$BOT_DIR")"
else
  LINK_PATH="$HOME/.config/telegram-bridge/tokens/$BOT_ID"
fi

TARGET="$(readlink -m "$LINK_PATH")"
TARGET_DIR="$(dirname "$TARGET")"
LINK_DIR="$(dirname "$LINK_PATH")"

echo "대상 봇: $BOT_ID (저장 위치: $TARGET)"

TOKEN=""
TMP=""
BACKUP=""
HAS_BACKUP=0

cleanup() {
  unset TOKEN
  rm -f "${TMP:-}" "${BACKUP:-}"
}
trap cleanup EXIT

if [ "$FROM_STDIN" -eq 1 ]; then
  IFS= read -r TOKEN || true
else
  read -rsp "[$BOT_ID] 새 Telegram 봇 토큰 입력 (화면에 표시되지 않음): " TOKEN
  echo
fi

TOKEN="${TOKEN//[[:space:]]/}"
if [ -z "$TOKEN" ]; then
  echo "오류: 빈 입력이라 변경하지 않고 종료합니다." >&2
  exit 1
fi

if [[ ! "$TOKEN" =~ ^[0-9]{5,}:[A-Za-z0-9_-]{20,}$ ]]; then
  echo "주의: 일반적인 BotFather 토큰 형식(<숫자>:<문자열>)과 다릅니다. 그대로 검증을 진행합니다." >&2
fi

mkdir -p "$TARGET_DIR"
chmod 700 "$TARGET_DIR"
if [ "$LINK_DIR" != "$TARGET_DIR" ] && [ -e "$LINK_PATH" -o -L "$LINK_PATH" ]; then
  mkdir -p "$LINK_DIR"
  chmod 700 "$LINK_DIR"
fi

TMP="$(mktemp "$TARGET_DIR/.token.tmp.XXXXXX")"
chmod 600 "$TMP"

if [ -f "$TARGET" ]; then
  BACKUP="$(mktemp "$TARGET_DIR/.token.bak.XXXXXX")"
  chmod 600 "$BACKUP"
  cp -f "$TARGET" "$BACKUP"
  HAS_BACKUP=1
fi

# Write via shell builtin `printf` so the token never appears in process argv.
printf '%s\n' "$TOKEN" > "$TMP"
chmod 600 "$TMP"
NEW_HASH="$(sha256sum "$TMP" | awk '{print $1}')"
unset TOKEN

if [ -d "$LINK_DIR" ]; then
  for sibling in "$LINK_DIR"/*; do
    [ -e "$sibling" ] || continue
    case "$(basename "$sibling")" in
      .*) continue ;;
    esac
    sibling_target="$(readlink -f "$sibling" 2>/dev/null || printf '%s' "$sibling")"
    if [ "$sibling_target" = "$TARGET" ]; then
      continue
    fi
    if [ -f "$sibling_target" ]; then
      sib_hash="$(sha256sum "$sibling_target" | awk '{print $1}')"
      if [ "$sib_hash" = "$NEW_HASH" ]; then
        echo "주의: 다른 토큰 파일($(basename "$sibling"))과 동일한 토큰입니다. 동시 실행 시 409 Conflict가 발생할 수 있습니다." >&2
      fi
    fi
  done
fi

mv -f "$TMP" "$TARGET"
TMP=""
chmod 600 "$TARGET"

echo "토큰 저장 완료: $TARGET ($(stat -c '%a %s바이트' "$TARGET"))"

rollback() {
  if [ "$HAS_BACKUP" -eq 1 ] && [ -n "$BACKUP" ] && [ -f "$BACKUP" ]; then
    mv -f "$BACKUP" "$TARGET"
    chmod 600 "$TARGET"
    BACKUP=""
    echo "오류: 새 토큰 검증 실패로 기존 토큰으로 자동 복구했습니다." >&2
  else
    rm -f "$TARGET"
    echo "오류: 새 토큰 검증 실패로 잘못된 토큰 파일을 제거했습니다." >&2
  fi
}

echo "Telegram API(getMe)로 새 토큰 검증 중..."
if [ "$HAS_BOT_TOML" -eq 1 ]; then
  if ! "$BRIDGE_BIN" --bots-root "$BOTS_ROOT" validate "$BOT_ID" --check-telegram; then
    rollback
    exit 1
  fi
else
  if ! python3 -c '
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from telegram_bridge.telegram_api import TelegramAPIError, TelegramClient

client = TelegramClient(Path(sys.argv[2]))
try:
    me = client.get_me()
except TelegramAPIError as exc:
    print(f"ERROR: Telegram getMe failed: {exc}", file=sys.stderr)
    raise SystemExit(1)
username = me.get("username") or "(no username)"
print(f"Telegram account: @{username}")
' "$REPO_ROOT" "$TARGET"; then
    rollback
    exit 1
  fi
fi

if [ "$HAS_BOT_TOML" -eq 1 ] && [ "$NO_RESTART" -eq 0 ]; then
  UNIT="telegram-bridge@${BOT_ID}.service"
  if systemctl --user is-active --quiet "$UNIT" 2>/dev/null || systemctl --user is-enabled --quiet "$UNIT" 2>/dev/null; then
    echo "서비스 재시작 중: $UNIT"
    systemctl --user restart "$UNIT"
    sleep 2
    if systemctl --user is-active --quiet "$UNIT"; then
      echo "서비스 정상 기동 확인: $UNIT (active)"
      journalctl --user -u "$UNIT" -n 5 --no-pager || true
    else
      echo "경고: $UNIT 재시작 후 active 상태가 아닙니다. journalctl --user -u $UNIT 를 확인하세요." >&2
      exit 1
    fi
  else
    echo "안내: $UNIT 이 아직 등록/실행되지 않았습니다. 아래 명령으로 시작할 수 있습니다:"
    echo "  systemctl --user enable --now $UNIT"
  fi
fi
