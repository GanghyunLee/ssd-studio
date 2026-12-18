# SSD Studio 아키텍처 및 MVP 계약

이 문서는 SSD Studio의 구조와 모듈 간 계약을 정의한다. 인터페이스를 바꿀 때는 이 문서를 먼저 고친다.
향후 계획은 [roadmap.md](roadmap.md)에 둔다.

## 1. 기존 agent-loom 분석 요약

| 영역 | 현재 상태 | SSD Studio에서의 처리 |
|---|---|---|
| Python 패키지 | uv workspace. `agent-loom-core/openai/claude/mcp/network`, `agent-loom-server`(FastAPI REST+SSE), `agent-loom-desktop` | path source(editable)로 그대로 의존 |
| Provider | Claude(`ClaudeCodeRuntime`), Local LLM(`LocalLLMRuntime`), OpenAI 호환(`OpenAICompatibleProvider`+`LoopAgentRuntime`), Mock | 전부 사용. **Codex 런타임은 agent-loom에 없다 → Roadmap** |
| FastAPI 연동 | `create_app(ComposedService, Authenticator, ServerSettings)`, `create_api_router` | (Workspace × Provider)별 앱을 지연 생성해 마운트 |
| React UI | `@agent-loom/chat-ui` (`ChatPanel`, `RuntimePicker`, `createHttpAgentClient`). 전역 CSS 없음, 컨테이너 크기에 맞춤 | `file:` 링크로 소스 그대로 소비 |
| Tool | `Tool`/`ToolRegistry`/`ToolPolicy`. Loop 런타임 전용. 승인은 Claude만 | agent-loom 보강(아래 2.2) |
| 시스템 프롬프트 | Loop: 호스트 문자열이 기본값을 **대체**. Claude: `claude_code` preset + append | agent-loom 보강(아래 2.2) |
| 세션 | `SessionStore`(메모리/SQLite). 목록 조회 없음 | agent-loom 보강(아래 2.2) |
| Test용 에이전트 | `agent_server` 기본 조합(Mock LLM, 날씨 Tool, 용어집) + `frontend/apps/web` | 범용 부분은 agent-loom에 유지. 데모 전용 부분은 가져오지 않음 |

## 2. Repository 분리

```
D:\work\
  agent-loom\     범용 Agent Framework (도메인 지식 없음)
  ssd-studio\     SSD Studio (이 저장소). agent-loom에 단방향 의존
```

### 2.1 의존 규칙

- `ssd-studio → agent-loom` 단방향. agent-loom은 SSD/스토리지/터미널 개념을 알지 못한다.
- Python: `pyproject.toml`의 `[tool.uv.sources]`에서 `../agent-loom/packages/*`, `../agent-loom/apps/server`를 `editable = true` path source로 참조한다.
- React: `frontend/package.json`에서 `"@agent-loom/chat-ui": "file:../../agent-loom/frontend/packages/chat-ui"`. Vite에 `resolve.dedupe: ["react","react-dom"]`와 `server.fs.allow`를 설정한다. agent-loom `frontend/`에서 `npm install`이 선행되어야 한다.
- agent-loom 코드를 복사하지 않는다. 범용으로 쓸 수 있는 기능이 부족하면 agent-loom에 추가한다.

### 2.2 Foundation에서 agent-loom에 추가하는 범용 기능

| 항목 | 내용 |
|---|---|
| 호스트 Tool 승인 | `Tool.approval(args, ctx)` 훅. Loop/Local 런타임과 Claude 런타임이 같은 승인 게이트를 사용. `force` 승인은 bypass 모드에서도 요청 |
| Claude 호스트 Tool | `ClaudeRuntimeConfig.tools/tool_policy` → in-process SDK MCP 서버로 노출 |
| 프롬프트 계층화 | 기본 Agent Prompt + 호스트 도메인 지시 조합 헬퍼 (Loop/Local용) |
| Workspace 파일 Tool | 루트 디렉터리에 갇힌 read/write/edit/list/search Tool (Loop/Local용 범용 코딩 Tool) |
| 세션 목록 | `SessionStore.list`, `GET /api/sessions`, chat-ui 대화 기록 UI |

## 3. SSD Studio 구조

```
ssd-studio/
  pyproject.toml
  src/ssd_studio/
    services/     UI와 무관한 Service API (FastAPI/LLM import 금지)
    terminal/     PTY 백엔드, 세션, 입력 중재, 명령 실행(sentinel)
    safety/       명령 분류 정책
    agent/        agent-loom 연동: 프롬프트, Tool, Context, Provider, Hub
    api/          FastAPI 라우터(REST/WS), 인증, 정적 파일
    app.py        앱 팩토리
    __main__.py   실행 진입점 (`ssd-studio`)
  frontend/       Vite + React + xterm.js
  tests/
  docs/
```

### 3.1 계층

```
GUI(React) ──REST/WS──┐
(향후) sds CLI ──REST──┼─> api/ ──> services/ ──> terminal/, git, subprocess
Agent Tool ───────────┘            (StudioServices)
```

- **Service API(`services/`)가 유일한 기능 구현부다.** REST 라우터와 Agent Tool은 얇은 어댑터다.
- `services/`, `terminal/`, `safety/`는 `agent_*` 패키지와 FastAPI를 import하지 않는다. 터미널·장치·VM 기능이 특정 LLM/Agent SDK에 묶이지 않게 하기 위함이다. 테스트로 강제한다.
- 향후 `sds` CLI는 실행 중인 서버의 REST API를 호출한다(터미널 세션이 서버 프로세스에 있으므로).

### 3.2 Service API

`StudioServices` 컨테이너가 아래 서비스를 묶는다.

| 서비스 | 책임 |
|---|---|
| `StateStore` | `studio.json` 원자적 읽기/쓰기 (프로젝트, SSH 호스트, 산출물) |
| `ProjectService` | 프로젝트 등록/해제/이름 변경, Workspace(루트+Git Worktree) 조회, Worktree 추가/제거 |
| `EnvironmentService` | 실행 환경 탐지(PowerShell, CMD, Git Bash, WSL 배포판, SSH 호스트), SSH 호스트 CRUD |
| `TerminalService` | 터미널 세션 생성/조회/종료, 출력 버퍼, 입력 중재, 공유 명령 실행 |
| `ExecService` | 비대화형 명령 실행. stdout/stderr/exit code 분리 수집 |
| `ArtifactService` | 프로젝트별 CLI 산출물 등록, 실행(터미널 표시 또는 캡처) |
| `EventBus` | 상태 변경 알림(`projects_changed`, `terminals_changed`, …) |

데이터 디렉터리: Windows `%LOCALAPPDATA%\SSDStudio`, 그 외 `~/.local/share/ssd-studio`. `SSD_STUDIO_HOME`으로 재정의한다. POSIX에서는 0700으로 만들고, 이미 있으면 그룹·기타 권한을 뺀다. Windows는 상속 ACL을 그대로 쓴다.

```
<data>/studio.json                         프로젝트, SSH 호스트, 산출물
<data>/providers.yaml                      Provider 설정 (사용자 편집)
<data>/sessions/<workspace_id>/<provider_id>.sqlite3   대화 기록
```

### 3.3 도메인 모델

```
Project     { id, name, path, is_git, exists }
Workspace   { id, project_id, path, kind: "root"|"worktree", branch, head, is_main, locked, prunable }
            id = sha1(정규화한 절대 경로)[:12]. 저장하지 않고 `git worktree list --porcelain`에서 유도
Environment { id, kind, label, location, detail, available }
            kind: "powershell"|"cmd"|"gitbash"|"wsl"|"ssh"|"bash"   (향후 "qemu")
            location: "local"|"wsl"|"remote"                         (향후 "vm")
            id 예: "powershell", "cmd", "gitbash", "wsl:Ubuntu", "ssh:<host_id>"
SshHost     { id, name, host, port, user, identity_file?, remote_shell: "posix"|"powershell"|"cmd" }
Terminal    { id, title, environment: Environment, workspace_id?, cwd?, status: "running"|"exited",
              exit_code?, created_at, controller: "none"|"user"|"agent", agent_command? }
Artifact    { id, project_id, name, path, environment_id, args, cwd?, description? }
ExecResult  { exit_code, stdout, stderr, duration_ms, timed_out, truncated }
```

`location`은 UI와 에이전트 Context 모두에서 실행 대상을 구분하는 기준이다.

## 4. HTTP/WS 계약

모든 경로는 같은 origin이다. JSON 필드는 snake_case.

### 4.1 인증

- 서버는 `127.0.0.1`에만 바인딩한다.
- 실행 시 임의 토큰을 만들고 `http://127.0.0.1:<port>/_studio/bootstrap/<token>`을 연다. 이 경로가 `HttpOnly; SameSite=Strict` 세션 쿠키를 설정하고 `/`로 리다이렉트한다. 다른 출처(`Sec-Fetch-Site`가 `cross-site` 등)에서 들어오면 303 대신 `/`로 이동하는 HTML을 돌려준다. 리다이렉트 체인이 cross-site로 남으면 `/`에 Strict 쿠키가 실리지 않기 때문이다.
- 브라우저 열기:
  - Windows: URL을 그대로 `webbrowser.open`(ShellExecute)에 넘긴다. URL은 브라우저 명령줄에 남지만 다른 사용자의 프로세스 명령줄은 관리자만 읽을 수 있다.
  - POSIX: ps나 `/proc/<pid>/cmdline`으로 다른 사용자가 볼 수 없게 URL을 인수로 넘기지 않는다. 0700 임시 디렉터리에 0600 HTML 파일을 만들어 그 `file://` 경로만 넘기고, 그 파일이 부트스트랩 주소로 이동시킨다. 파일은 120초 뒤나 종료 시 지운다.
- `/api/**`, `/agent/**`와 모든 WebSocket은 쿠키, `Host`, `Origin`을 검증한다. 다른 웹사이트가 로컬 터미널에 접속하는 것을 막기 위함이다.
- 개발 모드(`--dev`)에서는 Vite(5173) origin을 추가로 허용한다.
- 한계:
  - 토큰은 서버가 도는 동안 여러 번 쓸 수 있다. 다른 브라우저나 세션이 밀려난 뒤에 다시 들어올 다른 경로가 없어서다. 따라서 토큰을 본 사람은 서버가 도는 동안 세션을 만들 수 있다.
  - 토큰은 실행한 콘솔에 출력되고 브라우저 방문 기록에도 남는다.
  - snap이나 Flatpak으로 격리된 브라우저는 임시 디렉터리를 읽지 못할 수 있다. 이때는 `TMPDIR`을 브라우저가 읽을 수 있는 곳으로 지정하거나, 콘솔의 주소를 주소창에 붙여 넣는다.

### 4.2 REST (`/api/studio`)

| Method | Path | 설명 |
|---|---|---|
| GET | `/bootstrap` | `{ user: {name}, host: {os, hostname}, version, features: {freeze_dry, vm, sds_cli, codex} }` (미구현 기능은 `false`) |
| GET | `/projects` | `Project[]` |
| POST | `/projects` | `{path, name?}` → `Project` |
| PATCH | `/projects/{id}` | `{name}` |
| DELETE | `/projects/{id}` | 등록만 해제. 파일은 지우지 않는다 |
| GET | `/projects/{id}/workspaces` | `Workspace[]` (Git이 없거나 Git 저장소가 아니면 root 하나). Git 저장소인데 `git worktree list`가 실패하면 root만 돌려주지 않고 503 `unavailable`(git stderr 포함) |
| POST | `/projects/{id}/worktrees` | `{branch, new_branch, base?, path?}` → `Workspace` |
| DELETE | `/projects/{id}/worktrees/{workspace_id}` | `?force=&close_terminals=` → `{removed, already_removed, leftover_path}`. main worktree는 거부(409 `main_worktree`). 실행 중인 터미널이 있으면 409 `worktree_in_use`(`close_terminals=true`면 그 Workspace의 터미널을 닫고 진행). Git 등록이 지워졌으면 폴더 삭제에 실패해도 성공으로 보고 남은 폴더를 `leftover_path`로 알린다(빈 폴더만 지우고 재귀 삭제하지 않음). 이미 제거한 Workspace 재요청은 `already_removed: true` |
| GET | `/environments?refresh=` | `Environment[]`. `refresh=true`면 로컬 셸을 다시 탐지한다 |
| GET/POST | `/ssh-hosts` | `SshHost[]` / 생성 |
| PUT/DELETE | `/ssh-hosts/{id}` | 수정 / 삭제 |
| GET | `/ssh-hosts/discovered` | `~/.ssh/config`의 Host 항목 |
| GET | `/terminals` | `?workspace_id=` → `Terminal[]` |
| POST | `/terminals` | `{environment_id, workspace_id?, cwd?, title?, cols?, rows?}` → `Terminal` |
| PATCH | `/terminals/{id}` | `{title}` |
| DELETE | `/terminals/{id}` | 세션 종료 |
| POST | `/terminals/{id}/takeover` | 사용자가 에이전트로부터 제어권 회수 `{interrupt: bool}` |
| GET | `/terminals/{id}/output` | `?lines=` → `{text}` (ANSI 제거) |
| GET | `/projects/{id}/artifacts` | `Artifact[]` |
| POST | `/projects/{id}/artifacts` | 등록 |
| PUT/DELETE | `/projects/{id}/artifacts/{artifact_id}` | 수정 / 삭제 |
| POST | `/projects/{id}/artifacts/{artifact_id}/run` | `{args?, mode: "terminal"|"capture", terminal_id?, workspace_id?, timeout?}` → `{terminal_id}` 또는 `ExecResult`. `workspace_id`(이 프로젝트 소속, 아니면 422)가 있으면 새 터미널을 그 Workspace에 두고 cwd 기본값과 상대 경로 산출물의 기준을 그 경로로 한다(`artifact.cwd`가 우선). 없으면 루트 Workspace |
| POST | `/exec` | `{environment_id, command, cwd?, timeout?}` → `ExecResult` |
| GET | `/agent/providers` | `{providers: [{id, label, kind, available, reason?}], config_path, error?}`. `config_path`는 사용자가 편집할 `providers.yaml`의 절대 경로, `error`는 파일 전체를 읽지 못한 이유 |

오류는 `{ "error": { "code", "message" } }`와 적절한 HTTP 상태로 반환한다.

### 4.3 WebSocket

`/api/studio/terminals/{id}/ws` (JSON 텍스트 프레임)

| 방향 | 메시지 |
|---|---|
| C→S | `{type:"input", data}` , `{type:"resize", cols, rows}` |
| S→C | `{type:"output", data}` (접속 직후 버퍼 재생 포함), `{type:"state", terminal: Terminal}`, `{type:"input_rejected", reason}` |

`/api/studio/events`: S→C `{type: "projects_changed"|"terminals_changed"|"artifacts_changed"|"environments_changed", ...}`. UI는 수신 시 해당 목록을 다시 조회한다.

### 4.4 Agent

agent-loom API를 `/agent/{workspace_id}/{provider_id}` 아래에 마운트한다. chat-ui는 `createHttpAgentClient({ baseUrl: "/agent/<ws>/<provider>" })`로 접속한다. 앱은 첫 요청 시 지연 생성한다.

- 하위 경로와 응답은 agent-loom API 그대로다(`/api/sessions`, `/api/sessions/{id}/messages`(SSE), 승인, 취소, `/api/runtime`).
- 없는 Workspace·Provider는 404(`not_found`, `provider_not_found`), 쓸 수 없는 Provider는 503(`provider_unavailable`, `message`가 이유)이다. 형식은 4.2와 같다.
- 인증은 4.1과 같다. 세션이 없는 요청은 Runtime을 만들기 전에 거부한다.
- UI는 메시지를 보낼 때 `client_context.active_terminal_id`에 사용자가 보고 있는 터미널 id를 넣는다. 서버는 이 값을 신뢰하지 않고, 그 Workspace에 실제로 있는 터미널일 때만 Context에 표시한다.

## 5. Terminal

- PTY: Windows는 ConPTY(pywinpty), POSIX는 pty. 백엔드는 `PtyBackend` 프로토콜 뒤에 둔다. 향후 QEMU Guest(Serial/SSH)도 같은 프로토콜의 구현으로 추가한다.
- SSH는 시스템 `ssh` 클라이언트를 PTY 안에서 실행한다. 비밀번호·패스프레이즈는 사용자가 터미널에 직접 입력하며 SSD Studio는 저장하지 않는다.
- 세션은 서버에서 출력 링 버퍼를 유지한다. 재접속 시 재생하고, 에이전트는 ANSI를 제거한 텍스트를 읽는다.

### 5.1 입력 중재

세션마다 `controller`(`none|user|agent`)가 있다.

- 에이전트 명령 실행 중(`agent`)에는 사용자 키 입력을 거부하고 `input_rejected`를 보낸다. UI는 "에이전트 실행 중"과 [제어권 가져오기]를 표시한다.
- 사용자가 제어권을 가져오면 에이전트의 실행은 `user_takeover`로 끝난다.
- 사용자가 입력 중(마지막 입력이 Enter가 아니고 최근 N초 이내)이면 에이전트는 대기하고, 시한 내에 비지 않으면 실패를 반환한다.
- 한 세션에서 에이전트 명령은 동시에 하나만 실행한다.

### 5.2 공유 명령 실행

`TerminalService.run_command(terminal_id, command, timeout)`은 명령 뒤에 고유 sentinel과 exit code 출력을 붙여 보내고, 출력에서 sentinel을 찾아 `{output, exit_code, timed_out, interrupted}`를 반환한다. `interrupted`는 명령을 입력한 뒤 사용자가 제어권을 가져간 경우다. 입력하기 전(Ctrl-C 뒤의 대기, 쓰기 대기 중)에 제어권을 가져가면 `send_agent_input`과 같이 `user_takeover`, 셸이 끝났으면 `terminal_exited` 오류를 낸다. 셸 종류(posix/powershell/cmd)별로 문법이 다르다. PTY에서는 stdout과 stderr를 분리할 수 없으므로 분리 수집이 필요하면 `ExecService`를 쓴다.

### 5.3 ExecService

| 대상 | 방식 |
|---|---|
| 로컬 | 해당 셸의 `-Command`/`-c`/`/c`로 subprocess 실행 |
| WSL | `wsl.exe -d <distro> --cd ~ --exec bash -lc` (`--`는 기본 셸이 인수를 다시 해석하므로 쓰지 않는다). cwd는 셸 안에서 `cd`하고 실패하면 명령을 실행하지 않는다(`wsl --cd`는 없는 리눅스 경로에서 경고만 하고 `/`에서 실행한다). 대화형 터미널도 같다 |
| SSH | `ssh -o BatchMode=yes`. 키 인증일 때만 동작. 비밀번호 인증 호스트는 공유 터미널을 사용. cwd는 원격 셸별로 이동 문장을 앞에 붙이고, 이동에 실패하면 셸을 끝내 명령의 어느 부분도 실행하지 않는다. posix `cd -- … \|\| exit 1`과 줄바꿈, cmd `cd /d … \|\| exit /b 1 & …`(`&`가 `\|\|`보다 약하게 묶이고 `exit /b`가 `/c` 줄의 나머지를 끊는다), PowerShell `try{Set-Location -LiteralPath … -ErrorAction Stop}catch{…;exit 1};`(명령 안의 `trap`이 이동 오류를 삼키지 못하게 한다). `cd … && 명령`은 `&&`가 명령의 첫 문장에만 걸려 `a; b`, `a \|\| b`, 여러 줄, cmd의 `a & b`에서 뒷부분이 원격 홈에서 실행되므로 쓰지 않는다 |

POSIX 셸에 넘기는 경로(SSH posix의 cwd, WSL·SSH 산출물의 실행 경로)는 선행 `~`, `~/`만 인용 밖에 두어 셸이 홈으로 확장하게 하고 나머지는 인용한다(`~/'a b'`). `~user/…`는 확장하지 않고 전부 인용한다. 산출물 인수는 확장하지 않고 글자 그대로 넘긴다.

로컬 셸(PowerShell/cmd/Git Bash/bash)은 cwd가 없으면 실행 전에 422 `invalid_request`로 거부한다.

`EnvironmentService.set_protected_env(names)`로 지정한 변수(Provider API 키 등)는 모든 `LaunchSpec.unset_env`에 들어간다. 터미널과 exec 자식은 이 변수를 상속하지 않는다. ProjectService도 같은 목록(`ProtectedEnv`, `create_services`가 두 서비스에 같은 객체를 넘긴다)으로 git 자식(저장소 hook 등)의 환경에서 뺀다. Windows에서는 대소문자를 구분하지 않는다. 상속한 `WSLENV`에서도 빠지고, SSH는 로컬 ssh 프로세스 환경에서 빼므로 `SendEnv`로도 넘어가지 않는다. `spec.env`에 명시한 값은 그대로 넘긴다.

## 6. Agent 연동

- `AgentHub`: (workspace_id, provider_id)별로 런타임, `AgentService`, FastAPI 앱을 지연 생성한다. 세션은 위 SQLite 경로에 저장한다.
  - 세 종류 모두 agent-loom의 `build_agent_service`와 `create_app`으로 조립한다. 설정은 `providers.yaml`에서만 오며 `AGENT_*` 환경 변수와 `.env`는 읽지 않는다.
  - 앱은 최대 8개를 유지하고, 넘으면 요청을 처리 중이지 않은 것부터 닫는다. `providers.yaml`(또는 Local LLM YAML)이 바뀌면 해당 앱을 유휴일 때 다시 만든다. 서버 재시작은 필요 없다. 요청을 처리 중인 앱은 그동안 그대로 쓰므로, Provider가 바뀌거나 지워지거나 쓸 수 없게 돼도 진행 중인 Run의 승인·취소 요청은 그 Run에 닿는다.
  - Run 한도는 30분, 50단계다(agent-loom 기본값은 챗봇 기준이라 빌드·테스트에 짧다).
- Provider는 `providers.yaml`에서 읽는다. `claude`(CLI 존재 시 사용 가능), `local`(Local LLM YAML), `openai`(base_url, model, API 키 환경 변수 이름). API 키 값은 파일에 저장하지 않는다.
  - 파일이 없으면 주석이 달린 기본 파일(`claude` 항목 하나)을 만든다. 항목: `id`, `kind`, `label?`, `enabled?`와 종류별 필드(`claude`: `cli_path?`, `api_key_env?` / `local`: `config` / `openai`: `base_url`, `model`, `models?`, `api_key_env` 또는 `no_api_key: true`).
  - Claude 인증: 기본은 구독 로그인(`claude auth login`)이다. `api_key_env`에 환경 변수 이름을 적으면 채팅의 인증 선택에서 "API 키"를 고를 수 있다(기본값은 구독 그대로). 적어 둔 변수가 없으면 그 Provider는 `available: false`다. agent-loom의 `AGENT_CLAUDE_API_KEY`는 읽지 않는다.
  - `api_key_env`가 없는 Claude 항목에서는 인증 선택의 "API 키"가 사용 불가로 보이고, 안내 문구가 `providers.yaml`의 실제 경로와 `api_key_env` 필드를 알려 준다(agent-loom 기본 안내인 `AGENT_CLAUDE_API_KEY`는 나오지 않는다).
  - 잘못된 항목, 꺼진 항목, 환경 변수가 없는 항목, CLI를 찾지 못한 항목은 목록에 `available: false`와 `reason`으로 남는다. 가짜 항목(예: Codex)은 만들지 않는다.
- 시스템 프롬프트는 세 부분으로 나눈다.
  - 공통 도메인 지시: `agent/prompts/domain.md`
  - Provider별 지시: Claude는 preset + append, Local/OpenAI는 agent-loom 기본 Agent Prompt + 도메인 지시
  - Runtime Context: `ContextProvider`가 매 턴 현재 호스트, 프로젝트, Workspace, 실행 환경, 터미널 목록(사용자가 보고 있는 터미널 표시), 산출물을 제공. 3,600자 이내로 자른다(Claude는 시스템 프롬프트와 Context를 합쳐 12,000자까지만 받는다)
- 구현되지 않은 기능(동결건조, VM, `sds`, 장치 식별 기반 보호)은 프롬프트에서 사용 가능하다고 안내하지 않는다. `/bootstrap`의 `features`와 같은 값에서 "이 빌드에 없는 기능" 절을 만든다.

### 6.1 Agent Tool

모두 Service API만 호출한다.

| Tool | 승인 | 설명 |
|---|---|---|
| `terminal_list` | 없음 | 터미널 세션과 실행 대상 |
| `terminal_read` | 없음 | 세션 최근 출력 |
| `terminal_open` | 필요 | 새 터미널 세션 |
| `terminal_run` | 필요 | 공유 터미널에서 명령 실행, 출력과 exit code 반환 |
| `terminal_send_input` | 필요 | 대화형 프롬프트에 입력 전송 |
| `exec_command` | 필요 | 비대화형 실행, stdout/stderr/exit code 분리 |
| `artifact_list` | 없음 | 등록된 산출물 |
| `artifact_run` | 필요 | 산출물 실행. 상대 경로 산출물은 Tool의 Workspace(worktree 포함) 기준 |
| 파일 Tool (Local/OpenAI) | 쓰기만 필요 | agent-loom Workspace 파일 Tool |

- 터미널 Tool은 그 Workspace의 터미널과 Workspace에 속하지 않은 터미널만 다룬다. 다른 Workspace의 터미널은 없는 것으로 취급한다.
- 승인 내용에는 실행 대상(환경 이름, 로컬/WSL/원격과 접속 주소), 터미널, 실행할 명령 전체가 들어간다.
- 승인 요청을 받을 수 없는 Run(클라이언트가 `tool_approvals`를 보내지 않은 경우)에서는 "필요" Tool이 실행되지 않는다.
- Claude에서는 위 Tool이 `mcp__host__<이름>`으로 보인다. Claude Code 자체 Tool(파일, Bash/PowerShell)은 Claude Code의 권한 모드를 따른다.

## 7. 안전 정책 (MVP 범위)

- 명령 분류기(`safety/`)가 에이전트 경로의 명령을 검사한다. 저장 장치에 파괴적일 수 있는 패턴(`nvme format`, `sanitize`, `dd of=/dev/…`, `mkfs`, `diskpart`, `Format-Volume`, `Clear-Disk`, 펌웨어 갱신 등)은 **bypass 모드에서도 승인을 요구**한다(`force`).
- 이 검사는 `TerminalService`/`ExecService` 앞단의 Tool 실행 계층에서 강제하며 프롬프트에만 의존하지 않는다.
- 한계: 패턴 기반 휴리스틱이다. 스크립트, 별칭, 외부 실행 파일을 통한 장치 접근은 탐지하지 못한다. 사용자가 터미널에 직접 입력하는 명령은 검사하지 않는다. 안전을 보장하는 장치가 아니다.
- 한계(Claude): 분류기는 SSD Studio Tool만 검사한다. Claude Code 자체 셸 Tool(Bash/PowerShell)의 명령은 분류기를 거치지 않는다. 그래서 Claude Provider는 권한이 필요한 자체 Tool 호출마다 승인을 묻는 `default`와 실행하지 않는 `plan` 권한 모드만 노출한다(`bypassPermissions`, `auto`는 노출하지 않는다). `default`에서도 자체 셸의 승인 요청에는 파괴적 명령 경고가 붙지 않는다. 나머지 모드를 열려면 agent-loom에 자체 Tool 호출을 검사하는 훅이 필요하다.
- Provider 키 보호: `providers.yaml`의 모든 `api_key_env` 이름(꺼진 항목, 잘못된 항목 포함), `local` 항목이 가리키는 Local LLM YAML의 endpoint별 `api_key_env` 이름, Claude 인증 변수(`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`)는 터미널과 `ExecService` 자식 프로세스의 환경에서 뺀다(`EnvironmentService.set_protected_env`). 모델이 `env`를 실행해 키가 Tool 결과, 대화 기록, 다른 Provider의 LLM 호출로 새는 것을 막는다. 서버 시작 시와 `providers.yaml` 또는 Local LLM YAML이 바뀌어 다시 읽을 때(그 설정으로 앱을 만들기 전에) 적용하며, 실행 중에는 목록을 줄이지 않는다. 읽지 못하는 Local LLM YAML은 그 파일의 이름만 빠지고(그 Provider도 쓸 수 없다) 나머지 보호는 유지된다. Provider 자신은 서버 프로세스 환경에서 키를 읽으므로 영향이 없다.
  - 한계: 이름이 추가될 때 이미 열려 있던 터미널은 닫을 때까지 그 변수를 환경에 그대로 가진다. 설정 파일을 고친 뒤 다음 요청(Provider 목록 조회나 에이전트 요청)에서 다시 읽기 전에 연 터미널도 같다.
  - 보호된 변수는 새 터미널에 없다. 사용자가 터미널에서 그 변수를 쓰려면 직접 설정해야 한다.
  - 한계(Claude): Claude Code CLI는 서버 환경을 상속하므로, Claude Code 자체 셸 Tool로 실행한 명령에서는 이 변수들이 보일 수 있다. CLI 자식 환경에서 변수를 빼는 설정이 agent-loom에 필요하다.
  - 한계(Linux): 자식 셸은 같은 사용자로 돌기 때문에 `/proc/$PPID/environ`으로 서버 프로세스의 환경을 읽을 수 있다. 보호 변수 제거는 `env` 출력 같은 우연한 노출을 막을 뿐 의도적인 조회는 막지 못한다(Windows에서도 같은 사용자의 프로세스는 서버 프로세스 메모리를 읽을 수 있다).
- 한계(세션 쿠키): 쿠키는 포트로 격리되지 않는다(브라우저는 같은 호스트의 다른 포트에도 쿠키를 보낸다). 같은 호스트의 다른 로컬 사용자가 `127.0.0.1`의 다른 포트에서 쿠키를 받을 수 있으므로, 다른 로컬 사용자를 신뢰할 수 없는 다중 사용자 환경에서는 보호되지 않는다.
- 장치 식별 기반 보호(OS 디스크, 보호 장치 등록, 장치별 잠금)는 Roadmap 3단계다.

## 8. MVP 구현 순서

1. Foundation: agent-loom 보강(2.2), 저장소 초기화
2. Backend: Service API, 터미널, REST/WS
3. Frontend: 레이아웃, 프로젝트/Worktree, 터미널, 산출물, 설정
4. Agent: Hub, Provider, 프롬프트, Tool, Context
5. 검증: 자동 테스트, 실제 실행 확인, README
