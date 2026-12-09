# 타 에이전트용 Telegram 봇 추가 운영 가이드 (`telegram-bridge v0.4.0`)

이 문서는 Antigravity, OpenCode, Claude, Codex 등 **다른 AI 에이전트가 `/home/user/workspace/telegram-bot/` 아래에 새로운 텔레그램 봇을 안전하게 추가·검증·기동**하기 위한 표준 런북입니다.

---

## 1. 구조 개요 및 경로 맵

`telegram-bridge`는 에이전트·모델에 독립적인 데몬이며, **봇 1개당 설정 파일 1개 + 독립 OS 프로세스 1개(`systemd` 템플릿 인스턴스)** 로 동작합니다.

| 구성 요소 | 경로 | 역할 |
| :--- | :--- | :--- |
| 브리지 코드베이스 | `/home/user/workspace/telegram-bridge` | 에이전트 독립 브리지 코어·어댑터·CLI |
| CLI 진입점 | `/home/user/.local/bin/telegram-bridge` | 봇 생성(`init-bot`), 검증(`validate`), 목록(`list-bots`), 실행(`run`) |
| 개별 봇 설정 루트 | `/home/user/workspace/telegram-bot/<bot_id>/bot.toml` | 봇별 토큰 경로·작업 디렉터리·고정 에이전트·모델 선언 |
| 설정 템플릿 | `/home/user/workspace/telegram-bot/_template/bot.toml.example` | `agy` / `opencode` `bot.toml` 작성 참고용 예제 |
| 토큰 저장 디렉터리 | `/home/user/.config/telegram-bridge/tokens/<bot_id>` | BotFather 토큰 파일 (`chmod 700` 디렉터리, `chmod 600` 파일) |
| 봇 런타임 상태 | `/home/user/.local/state/telegram-bridge/<bot_id>/` | `owner_chat_id`, `offset`, `model`, `meta.json`, `adapter_state.json` |
| systemd 템플릿 유닛 | `/home/user/.config/systemd/user/telegram-bridge@.service` | `telegram-bridge@<bot_id>.service`로 1봇 1프로세스 격리 기동 |

---

## 2. 에이전트 필수 가드레일 (절대 위반 금지 5원칙)

1. **시크릿 비노출**:
   - `bot.toml`에 BotFather 토큰 원문을 직접 적지 말고 반드시 `token_file` 경로로 참조하세요.
   - `cat`, 로그, 디버그 출력, 최종 사용자 응답에 **토큰 원문이나 `owner_chat_id`를 절대 출력하지 마세요.**
   - 기존 봇 토큰과 중복되는지 확인할 때는 원문 비교 대신 `sha256sum` 해시만 비교하세요.
2. **1 토큰 = 1 봇 = 1 프로세스**:
   - 같은 텔레그램 봇 토큰으로 두 개 이상의 프로세스가 `getUpdates`를 폴링하면 Telegram API `409 Conflict`로 응답이 유실·충돌합니다.
   - 반드시 봇마다 BotFather에서 발급한 **별도의 고유 토큰**을 사용하세요.
3. **1 봇 = 1 에이전트 고정 (모델만 채팅 선택)**:
   - `[agent].name`은 봇 생성 시 `bot.toml`에 1개로 고정됩니다. 채팅의 `/agent` 명령은 거부됩니다.
   - 채팅 사용자는 `/models` 또는 `/model <모델ID 또는 번호>`로 **해당 봇에 지정된 에이전트가 제공하는 모델**(`allowed_models` 지정 시 그 부분집합) 중에서만 전환할 수 있습니다.
4. **기존 자원 및 아침 브리핑 호환 보호**:
   - `/home/user/workspace/telegram-bot/main/` 및 실행 중인 `telegram-bridge@main.service`를 임의로 수정·중지하지 마세요.
5. **`bot_id` 네이밍 규칙**:
   - 정규식 `[A-Za-z0-9_-]{1,32}`를 만족해야 하며, **`discover_bots()`는 `.` 또는 `_`로 시작하는 디렉터리를 무시**하므로 반드시 영문자·숫자로 시작하세요(예: `work`, `coding-sub`, `research1`).

---

## 3. 착수 전 확인 사항 & 사전 모델 조회

### A. 사용자에게 확인할 입력 항목

새 봇을 만들기 전 아래 항목이 명확하지 않으면 사용자에게 먼저 확인하세요.

* **필수(5개)**:
  1. `bot_id`: 영숫자로 시작하는 고유 ID (예: `work`, `research`)
  2. BotFather 봇 토큰: 봇 전용 신규 토큰 (파일 저장용)
  3. `[agent].name`: 사용할 단일 에이전트 (`agy`, `opencode`, `command`, 또는 `module.path:ClassName`)
  4. `[agent].default_model`: 해당 에이전트가 실제로 제공하는 기본 모델 ID
  5. `workdir`: 에이전트가 명령·파일 작업을 수행할 절대 경로 (미지정 시 `/home/user/workspace/telegram-bot/<bot_id>`)
* **선택(2개)**:
  6. `name`: 봇 표시 이름 (미지정 시 `bot_id`)
  7. `allowed_models`: 채팅에서 선택을 허용할 모델 ID 화이트리스트 (비우면 에이전트의 전체 모델 허용)

### B. 에이전트별 사용 가능 모델 사전 조회

`default_model`은 반드시 대상 에이전트가 실제로 반환하는 모델 목록 안에 있어야 `validate`를 통과합니다.

* **`agy` 에이전트**:
  ```bash
  agy models
  ```
  (참고: `Fetching available models...`는 stderr이며, stdout 1번째 탭 컬럼이 모델 ID입니다.)

* **`opencode` 에이전트**:
  ```bash
  opencode models
  ```
  > **호스트 정책 참고**: 이 호스트의 `opencode-mcp` 정책상 `opencode-go`는 비활성(`enabled = false`)이고 `deepseek/*`는 PAYG 종량제입니다. `opencode` 봇을 추가할 때는 특별한 요청이 없는 한 `bot.toml`의 `[agent.options]`에 `allowed_providers = ["zai-coding-plan", "alibaba-token-plan"]`를 지정해 비용·정책과 일치시키는 것을 권장합니다.

* **`command` 에이전트**:
  - `static_models` 리스트를 직접 지정하거나 `models_argv`가 1줄 1모델(또는 `id\tlabel`)을 stdout으로 출력하도록 설정합니다.

---

## 4. 표준 6단계 봇 추가 절차

아래 예시는 `work` 봇을 추가하는 표준 흐름입니다. 모든 단계를 순서대로 실행하세요.

### Step 1. 기존 봇 목록 및 ID 충돌 확인

```bash
/home/user/.local/bin/telegram-bridge list-bots
test ! -e /home/user/workspace/telegram-bot/<bot_id>
test ! -e /home/user/.config/telegram-bridge/tokens/<bot_id>
```

* 이미 같은 `<bot_id>` 디렉터리나 토큰 파일이 존재하면 덮어쓰지 말고 사용자에게 확인하세요.

### Step 2. `init-bot`으로 `bot.toml` 생성

```bash
/home/user/.local/bin/telegram-bridge init-bot <bot_id> \
  --agent <agent_name> \
  --model <default_model> \
  --workdir <workdir_path> \
  --name "<Display Name>"
```

* 생성 위치: `/home/user/workspace/telegram-bot/<bot_id>/bot.toml` (권한 `0600`)
* 작업 디렉터리(`<workdir_path>`)가 아직 없다면 미리 생성(`mkdir -p <workdir_path>`)하세요.
* 에이전트별 추가 옵션(`[agent.options]`)이나 `allowed_models` 제한이 필요하면 생성된 `bot.toml`을 편집합니다 (5장 레시피 참고).

### Step 3. BotFather 토큰 파일 안전 배치 (`chmod 600`)

사람이 직접 터미널에서 안전하게 입력하는 경우(봇 이름 우선 선택 + 에코 숨김 + 자동 검증 + 자동 롤백) 아래 명령을 권장합니다(`BOT_ID` 생략 시 등록된 봇 목록을 보여준 뒤 `main`/`work` 등을 먼저 묻습니다):

```bash
telegram-set-token          # 또는: telegram-set-token <bot_id>
```

에이전트가 전달받은 토큰 파일을 직접 배치할 때는 원문이 명령 이력/로그에 노출되지 않도록 저장하고 해시로 중복 여부만 검사하세요:

```bash
mkdir -p /home/user/.config/telegram-bridge/tokens
chmod 700 /home/user/.config/telegram-bridge /home/user/.config/telegram-bridge/tokens

# 사용자가 전달한 토큰을 /home/user/.config/telegram-bridge/tokens/<bot_id> 에 저장 후:
chmod 600 /home/user/.config/telegram-bridge/tokens/<bot_id>

# 존재 여부·권한·비어 있지 않음 확인 (원문 출력 금지)
stat -c "%a %s" /home/user/.config/telegram-bridge/tokens/<bot_id>
# 기존 토큰들과 해시 중복 확인 (동일 해시가 있으면 409 Conflict 위험 — 즉시 중단)
sha256sum /home/user/.config/telegram-bridge/tokens/*
```

### Step 4. 필수 사전 검증 게이트 (서비스 기동 전 실행)

서비스를 켜기 전에 설정·권한·에이전트 헬스·기본 모델 존재 여부·Telegram `getMe`를 모두 검증합니다. (`validate`는 `getMe`만 호출하므로 기존 봇 폴링과 충돌하지 않습니다.)

```bash
/home/user/.local/bin/telegram-bridge validate <bot_id> --check-telegram
/home/user/.local/bin/telegram-bridge list-models <bot_id>
```

* `Telegram account: @...`, `Available models: N`이 출력되고 종료 코드가 `0`이어야 다음 단계로 넘어갑니다.
* 실패 시 `ERROR:` 메시지를 확인해 수정한 뒤 다시 `validate`를 통과시키세요.

### Step 5. `systemd` 템플릿 확인 및 봇 서비스 활성화

```bash
# 템플릿 유닛 설치 여부 확인
test -f /home/user/.config/systemd/user/telegram-bridge@.service

# (만약 없다면 프로젝트에서 복사 후 reload)
# cp /home/user/workspace/telegram-bridge/systemd/telegram-bridge@.service /home/user/.config/systemd/user/telegram-bridge@.service
# systemctl --user daemon-reload

# 독립 프로세스로 등록 및 기동
systemctl --user enable --now telegram-bridge@<bot_id>.service
```

### Step 6. 기동·프로세스 격리·로그 확인

```bash
sleep 2
systemctl --user is-active telegram-bridge@<bot_id>.service
systemctl --user is-enabled telegram-bridge@<bot_id>.service
journalctl --user -u telegram-bridge@<bot_id>.service -n 20 --no-pager
ps aux | grep "telegram-bridge" | grep -v grep
```

* 기동 로그에 `[<bot_id>] bridge started (agent=..., model=..., owner_registered=False)`가 나오고 `409 Conflict`나 Python traceback이 없어야 정상입니다.
* `owner_registered=False` 상태에서는 첫 `/start`를 보낸 사용자가 소유자로 등록되므로, **반드시 사용자에게 새 봇 텔레그램 채팅방에서 `/start`를 가장 먼저 보내도록 안내**하세요.

---

## 5. 에이전트별 `bot.toml` 레시피 & 옵션 레퍼런스

전체 스키마는 `/home/user/workspace/telegram-bot/_template/bot.toml.example`에서도 확인할 수 있습니다.

### A. `agy` 어댑터

```toml
[bot]
id = "work"
name = "Work Assistant"
token_file = "/home/user/.config/telegram-bridge/tokens/work"
workdir = "/home/user/workspace/some-project"
state_dir = "/home/user/.local/state/telegram-bridge/work"
timeout_seconds = 1800
poll_seconds = 50

[agent]
name = "agy"
default_model = "gemini-4-neon-medium"
allowed_models = []
model_cache_ttl_seconds = 300

[agent.options]
dangerously_skip_permissions = true
# binary = "agy"
# mode = "accept-edits"      # optional: accept-edits | auto | plan
# extra_args = ["--sandbox"]
# [agent.options.aliases]
# neon = "gemini-4-neon"
```

### B. `opencode` 어댑터

```toml
[bot]
id = "coding-oc"
name = "OpenCode Worker Bot"
token_file = "/home/user/.config/telegram-bridge/tokens/coding-oc"
workdir = "/home/user/workspace/some-project"
state_dir = "/home/user/.local/state/telegram-bridge/coding-oc"
timeout_seconds = 1800
poll_seconds = 50

[agent]
name = "opencode"
default_model = "zai-coding-plan/glm-5.4"
allowed_models = ["zai-coding-plan/glm-5.4", "zai-coding-plan/glm-5.3-flash"]
model_cache_ttl_seconds = 300

[agent.options]
allowed_providers = ["zai-coding-plan", "alibaba-token-plan"]
# binary = "opencode"
# session_id = "sestelegram-coding-oc"       # 미지정 시 기본값
# session_title = "Telegram Bridge (coding-oc)"
# extra_args = []
```

### C. `command` 어댑터 (임의 외부 CLI 연동)

코어 코드나 어댑터를 새로 작성하지 않고도 `bot.toml`만으로 새 CLI 에이전트(`claude`, `codex`, `gemini` 등)를 붙일 수 있습니다. 모든 외부 프로세스는 `shell=False`로 실행됩니다.

* 지원 플레이스홀더: `{prompt}`, `{model}`, `{workdir}`, `{bot_id}`, `{session_id}`
* 모델 목록 소스: `models_argv` 또는 `static_models` 중 최소 하나 필수 (`invoke_argv` 필수)

```toml
[bot]
id = "custom-cli"
name = "Custom CLI Bot"
token_file = "/home/user/.config/telegram-bridge/tokens/custom-cli"
workdir = "/home/user/workspace/some-project"
state_dir = "/home/user/.local/state/telegram-bridge/custom-cli"
timeout_seconds = 1800
poll_seconds = 50

[agent]
name = "command"
default_model = "model-a"
allowed_models = []
model_cache_ttl_seconds = 300

[agent.options]
invoke_argv = ["my-agent-cli", "--model", "{model}", "--cwd", "{workdir}", "-p", "{prompt}"]
static_models = [
  { id = "model-a", label = "Model A" },
  "model-b",
]
# models_argv = ["my-agent-cli", "models"]   # 사용 시 static_models 대신 동적 조회
# reset_argv = ["my-agent-cli", "reset", "{session_id}"]
# session_id = "telegram-custom-cli"
```

### D. 커스텀 Python 어댑터 플러그인 (`module.path:ClassName`)

세션 파싱이나 스트림 JSON 해석이 복잡한 에이전트는 `telegram_bridge/adapters/` 아래(또는 import 가능한 모듈)에 클래스를 추가하고 `[agent].name = "telegram_bridge.adapters.my_agent:MyAgentAdapter"`로 지정할 수 있습니다.

* 기반 클래스: `telegram_bridge.adapters.base.AgentAdapter`
* 필수 구현:
  - `list_models(self) -> list[ModelInfo]`
  - `invoke(self, prompt: str, model: str, state: dict[str, Any], workdir: Path, timeout: int) -> AgentResponse`
  - `reset_session(self, state: dict[str, Any], workdir: Path) -> None`
* 선택 오버라이드: `session_summary(state)`, `resolve_model_alias(raw, models)`, `health_check()`

### E. 토큰 유출 차단 (`[security]`, 기본 활성화)

모든 봇은 기본적으로 아래 설정 없이도 `TokenGuard`가 활성화되어 원문·시크릿·URL인코딩·Base64·Hex·역순·구분자 난독화·Bot API URL 형태의 토큰 출력/오류/로그 및 자식 프로세스 환경변수를 차단합니다:

```toml
[security]
token_leak_action = "block"      # "block" (전체 응답 차단, 기본값) 또는 "redact" (마스킹 치환)
protect_sibling_tokens = true    # 같은 토큰 디렉터리의 다른 봇 토큰도 함께 보호 (기본값)
```

---

## 6. 운영·트러블슈팅·봇 제거

### A. 채팅 명령 요약

| 명령 | 동작 |
| :--- | :--- |
| `/start` | 최초 호출자를 소유자로 등록 (`owner_chat_id` 저장) |
| `/status` | 봇 ID, 고정 에이전트, 현재 모델, 세션 상태, `workdir` 표시 |
| `/models` 또는 `/model` | 현재 에이전트의 사용 가능 모델 목록을 번호와 함께 출력 |
| `/model <모델ID 또는 번호>` | 동일 에이전트 범위 내 모델 검증 후 전환 (`allowed_models` 준수) |
| `/new` | 현재 에이전트의 대화/세션 상태 초기화 (`reset_session`) |
| `/agent ...` | 차단 — 봇당 에이전트 고정 원칙 안내 출력 |
| `/help` | 지원 명령어 안내 |

### B. 자주 발생하는 문제와 해결

| 증상 | 원인 | 해결 |
| :--- | :--- | :--- |
| `ERROR: default_model '...' is not available from agent '...'` | `default_model`이 해당 에이전트의 `list_models()` 결과에 없음 (또는 `allowed_models`에 누락) | `agy models` / `opencode models`로 정확한 ID를 확인해 `bot.toml` 수정 |
| `409 Conflict: terminated by other getUpdates` | 같은 토큰으로 2개 이상 프로세스 실행 | `ps aux` 및 `systemctl --user list-units 'telegram-bridge@*'`로 중복 확인 후 봇별 토큰 분리 |
| `WARNING: Token file permissions ... wider than 0o600` | 토큰 파일 권한이 과도함 | `chmod 600 /home/user/.config/telegram-bridge/tokens/<bot_id>` |
| `list-bots`에 새 봇이 안 보임 | 디렉터리명이 `_`나 `.`로 시작하거나 `bot.toml` 파일명이 틀림 | 디렉터리명을 영숫자로 시작하게 바꾸고 파일명 `bot.toml` 확인 |
| `bot.toml`에서 `[agent].name`을 바꿨는데 이전 모델/세션 걱정 | — | `BotStateStore.reconcile_agent()`가 `meta.json`의 이전 에이전트 불일치를 감지해 재기동 시 자동으로 `adapter_state.json`과 `model`을 초기화함 |

### C. `bot.toml` 수정 후 반영 및 봇 제거

```bash
# 설정 수정 후 검증 + 재시작
/home/user/.local/bin/telegram-bridge validate <bot_id> --check-telegram
systemctl --user restart telegram-bridge@<bot_id>.service

systemctl --user disable --now telegram-bridge@<bot_id>.service
rm -rf /home/user/workspace/telegram-bot/<bot_id>
rm -rf /home/user/.local/state/telegram-bridge/<bot_id>
rm -f  /home/user/.config/telegram-bridge/tokens/<bot_id>
```

---

## 7. 작업 완료 후 타 에이전트 보고 체크리스트

봇 추가를 마친 에이전트는 사용자에게 최소 아래 항목만 간결히 보고하세요 (**토큰·`owner_chat_id` 절대 미포함**):

1. **생성된 설정 경로**: `/home/user/workspace/telegram-bot/<bot_id>/bot.toml`
2. **바인딩 정보**: `[agent].name`, `default_model`, `workdir`
3. **`validate --check-telegram` 결과**: 확인된 텔레그램 계정(`@username`) 및 `Available models` 개수
4. **서비스 상태**: `telegram-bridge@<bot_id>.service` `active`/`enabled` 여부 및 독립 PID
5. **사용자 후속 조치 안내**: 새 봇 텔레그램 대화방에서 **`/start`를 1회 전송**해 소유자 등록 완료 요청 (기존 `main` 봇의 `owner_chat_id`와 봇별로 별도 등록됨)
