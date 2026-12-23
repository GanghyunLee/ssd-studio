# SSD Studio

SSD 소프트웨어 개발, 빌드, 테스트를 한 화면에서 하는 스토리지 도메인 에이전트 작업 환경이다.
[agent-loom](../agent-loom)을 Python 패키지와 React UI로 재사용한다.

![메인 화면](docs/images/main.png)

**현재 단계: MVP.** 프로젝트·Worktree 관리, 공유 터미널(PowerShell, CMD, Git Bash, WSL2, SSH), 실행 파일(CLI 산출물) 실행, 에이전트 연동이 동작한다.
0.0.2부터 Codex SDK 채팅, Worktree 변경분 검토, 로컬 개발 서버 미리보기를 지원한다. Windows 내장 창, `sds` 조회 CLI와 [격리된 QEMU 가상 머신](#격리된-qemu-가상-머신)도 제공한다. [SSD 동결건조](#ssd-동결건조)로 NVMe 관리 명령 응답을 저장하고 재현할 수 있다.

## Windows 테스트판 다운로드

Windows x64에서 [GitHub Releases](https://github.com/GanghyunLee/ssd-studio/releases)의 `win-x64.zip`을 풀고 `SSDStudio\ssd-studio.exe`를 실행한다. 서버 준비가 끝나면 콘솔 창 없이 Studio가 내장 창에 열린다. Python, Node.js, uv 없이 실행할 수 있다.

내장 창은 Windows 10/11 x64에서 .NET Framework 4.6.2 이상과 Microsoft Edge WebView2 Evergreen Runtime을 사용한다. 런타임이 없으면 Microsoft의 Evergreen Bootstrapper 또는 x64 Standalone Installer로 설치할 수 있다. 엔진을 사용할 수 없으면 오류 창에서 기본 브라우저로 열 수 있다. [Microsoft 다운로드](https://developer.microsoft.com/microsoft-edge/webview2/#download-section) · [pywebview 엔진 요구 사항](https://pywebview.flowrl.com/guide/web_engine.html)

**설정 → 정보 → 업데이트**에서 **새 버전 준비**를 누른다. 다운로드와 검증이 끝나면 **업데이트 후 재시작**을 누른다. 열린 터미널이나 에이전트 작업이 있으면 종료 여부를 확인한다.

GitHub API에 연결할 수 없거나 요청 한도에 도달하면 같은 버전의 공개 릴리스 목록에서 Windows ZIP과 SHA-256을 확인한다. 두 정보를 모두 찾으면 그대로 **새 버전 준비**를 사용할 수 있다. 정보 화면에 조회 결과와 요청 한도 해제 시각을 표시한다. 공개 목록에서도 파일을 확인하지 못하면 **GitHub 릴리스 보기**로 수동 다운로드할 수 있다.

새 버전의 시작이 확인되면 다음부터 기존 바로가기로도 새 버전이 열린다. 기존 실행에 지정한 `--data-dir`, 포트와 창 모드는 재시작에 그대로 전달된다. 기존 바로가기가 사용자 지정 데이터 디렉터리를 가리킨다면 그 인수도 유지한다. 새 버전의 시작이 실패하면 직전 버전으로 돌아가며, 실패 원인과 데이터 디렉터리의 `logs/update.log` 경로가 대화 상자와 정보 화면에 표시된다.

자동 재시작을 지원하기 전의 배포본이나 소스 실행에서는 현재 Studio를 닫은 뒤 화면에 표시된 새 `ssd-studio.exe`를 수동으로 연다. `--data-dir`을 사용 중이면 같은 경로를 지정한다. 기존 릴리스에서 처음 옮길 때는 자동 재시작을 지원하는 배포본의 실행 파일을 바로가기에 지정한다. 이후에는 그 바로가기를 계속 사용할 수 있다.

릴리스 확인과 ZIP 다운로드에는 agent-loom의 네트워크 설정이 적용된다. 저장된 설정이 없으면 시스템 프록시와 시스템 CA를 사용한다. Windows에서 저장 설정을 읽는 경로는 `%LOCALAPPDATA%\AgentLoom\network.json`이다. 비공개 저장소는 SSD Studio 시작 환경의 `SSD_STUDIO_GITHUB_TOKEN`에 해당 저장소의 Contents 읽기 권한이 있는 GitHub 토큰을 지정한다.

## 소스 개발·빌드 요구 사항

- Windows 10/11 (개발과 검증을 Windows에서 했다. Linux 호스트용 코드는 있으나 실제 Linux에서 실행해 보지 않았다)
- [uv](https://docs.astral.sh/uv/) (Python 3.12는 uv가 설치한다)
- Node.js 22.12 이상
- Git
- 선택: WSL2 배포판, OpenSSH 클라이언트(`ssh`), Git for Windows(Git Bash)
- 에이전트는 Codex의 ChatGPT 로그인, Claude Code CLI 로그인(`claude auth login`), Local LLM 또는 OpenAI 호환 API 중 선택한다.

## 디렉터리 배치

두 저장소가 같은 상위 디렉터리에 있어야 한다. SSD Studio는 agent-loom을 editable path source로 참조한다.

```
D:\work\
  agent-loom\
  ssd-studio\
```

`ssd-studio.code-workspace`를 열면 두 저장소를 함께 편집할 수 있다. Claude Code는 `.claude/settings.json`이 `../agent-loom`을 추가 작업 디렉터리로 지정한다.

## 설치와 실행

```powershell
# 1. agent-loom 프론트엔드 의존성 (chat-ui를 소스로 참조하므로 필요)
npm --prefix ..\agent-loom\frontend install

# 2. SSD Studio
uv sync
npm --prefix frontend install
npm --prefix frontend run build

# 3. 실행
uv run ssd-studio
```

소스에서 `uv run ssd-studio`를 실행하면 기본 브라우저가 열린다. Windows에서 내장 창을 확인하려면 `uv run ssd-studio --desktop`을 사용한다. 브라우저에서 다시 접속할 때는 현재 실행 콘솔에 표시된 부트스트랩 주소를 연다.

| 옵션 | 설명 |
|---|---|
| `--port PORT` | 포트. 기본 8765, 지정하지 않으면 사용 중일 때 빈 포트를 쓴다 |
| `--desktop` | Windows 내장 창. Windows ZIP 배포본의 기본 모드 |
| `--browser` | 기본 브라우저. 소스 실행의 기본 모드 |
| `--no-browser` | 서버만 실행하고 콘솔에 접속 주소를 표시 |
| `--data-dir DIR` | 데이터 디렉터리. 기본 `%LOCALAPPDATA%\SSDStudio` (`SSD_STUDIO_HOME`으로도 지정) |
| `--dev` | Vite 개발 서버(5173) origin 허용. 브라우저 또는 서버 전용 모드에서 사용 |
| `--version` | 버전 출력 후 종료 |

### 개발 모드

```powershell
uv run ssd-studio --dev --no-browser     # 콘솔에 5173 포트 주소가 출력된다
npm --prefix frontend run dev            # 다른 터미널에서
```

### Windows 실행 파일(배포용)

Python, Node.js, uv가 없는 Windows PC에서 실행할 수 있도록 PyInstaller로 묶는다. 위 1~2단계(agent-loom과 SSD Studio 의존성 설치)를 마친 개발 PC에서 빌드한다.

```powershell
uv run --group build python packaging/build_exe.py
```

프론트엔드 빌드 → PyInstaller → WebView2 SDK 파일과 `--version` 확인 → 빌드 정보 기록 → ZIP 순서로 진행한다. `node_modules`가 없거나 `package-lock.json`보다 오래됐으면 먼저 `npm ci`를 실행한다(네트워크 필요). 커밋한 뒤에 빌드해야 ZIP 이름과 빌드 정보에 커밋이 정확히 남는다(커밋하지 않은 변경이 있으면 `-dirty`).

| 결과 | 설명 |
|---|---|
| `dist\SSDStudio\ssd-studio.exe` | 콘솔 창 없이 내장 창을 여는 실행 파일. `SSDStudio\` 폴더째 옮긴다 |
| `dist\SSDStudio\ssd-studio-console.exe` | `--browser`, `--no-browser`, `--version` 등 콘솔을 사용하는 실행 파일 |
| `dist\SSDStudio\BUILD-INFO.txt` | 버전, 빌드 시각, 두 저장소의 커밋, Codex·Claude Python SDK 및 pywebview 버전 |
| `dist\SSDStudio-<버전>-<커밋>-win-x64.zip` | 배포용 압축. 풀면 `SSDStudio\` 폴더가 나온다 |

| 빌드 옵션 | 설명 |
|---|---|
| `--skip-frontend` | `frontend\dist`를 다시 빌드하지 않는다 |
| `--no-zip` | zip을 만들지 않는다 |

내장 창을 닫을 때는 터미널과 실행 중인 작업의 종료를 확인한다. 서버가 정리를 끝내면 창이 닫힌다. 기본 브라우저를 사용하려면 `ssd-studio-console.exe --browser`로 실행하고 콘솔에서 `Ctrl+C`로 종료한다. WebView2 시작 실패 후 대화 상자에서 브라우저를 열었다면, 이어서 표시되는 종료 대화 상자에서 **확인**을 눌러 서버를 종료한다. 내장 창의 시작 오류와 WebView2 대체 대화 상자에 로그 경로가 표시된다. 기본 위치는 `%LOCALAPPDATA%\SSDStudio\logs\studio.log`이며, `--data-dir`이나 `SSD_STUDIO_HOME`을 지정하면 해당 경로의 `logs` 아래에 기록한다. 그 위치에 쓸 수 없으면 사용자 임시 디렉터리를 사용한다.

- Claude와 Codex는 소스 실행과 Windows 배포본 모두 실행 PC에 설치된 CLI를 쓴다. Windows 배포본에는 Python SDK만 들어 있다.
- Claude는 `providers.yaml`의 `cli_path`, PATH의 `claude.exe`, `~\.local\bin\claude.exe` 순으로 찾는다. Windows에서는 네이티브 `claude.exe`가 필요하다. Studio를 실행한 사용자 환경에서 `claude auth status`로 로그인 상태를 확인할 수 있다.
- Codex는 PATH의 `codex.exe` 또는 공식 npm 설치의 `codex.cmd`와 함께 설치된 `codex.exe`를 쓴다. 로그인 상태는 `codex login status`로 확인한다. `/compact`를 쓰려면 도구가 격리된 요약 스레드를 지원하는 CLI가 필요하다. Codex CLI 0.179.0은 이 프로토콜을 지원한다.
- WSL, Git Bash, OpenSSH 클라이언트는 exe에 들어 있지 않다. 실행 PC에 설치된 것을 탐지해 쓴다.
- 서명하지 않은 실행 파일이므로 SmartScreen이나 백신이 처음 실행을 막을 수 있다.
- 탐색기에서 콘솔 실행 파일을 열면 콘솔 창의 빠른 편집(QuickEdit)을 끈다. 주소가 표시되는 모드에서는 콘솔 메뉴의 편집 → 표시로 접속 주소를 복사할 수 있다.

## Provider 설정

`<데이터 디렉터리>\providers.yaml`이 첫 실행 때 만들어진다. 저장하면 다음 요청부터 반영된다. 설정 화면의 Provider 탭에 파일 경로와 상태가 표시된다.

새 설치는 Codex가 기본이다. 기존 선택과 대화는 유지한다. 이전 기본 파일은 불러올 때 Codex를 자동으로 추가한다. 설정을 직접 수정했거나 기존 로컬 모델·기록이 같은 ID를 사용한다면 아래처럼 `providers`에 사용하지 않는 ID로 `kind: codex`를 추가한다.

Studio의 Codex 모델은 **GPT Sol (`gpt-6.2-sol`)** 로 고정한다. Sol을 사용할 수 없으면 실행을 중단한다. 실제 검증 시 Codex는 Sol, Claude는 최저 등급 Haiku만 사용하며 전송 전에 모델을 확인한다([AGENTS.md](AGENTS.md)).

```yaml
providers:
  - id: codex
    kind: codex
  - id: claude
    kind: claude            # Claude Code CLI. 환경에 맞는 인증 자동 선택
    # api_key_env: ANTHROPIC_API_KEY   # API 키 인증도 쓰려면 환경 변수 "이름"을 적는다
  - id: local
    kind: local             # agent-loom Local LLM YAML (../agent-loom/examples/local-llm.example.yaml)
    config: local-llm.yaml
  - id: gateway
    kind: openai            # OpenAI 호환 Chat Completions API
    base_url: https://api.example.com/v1
    model: my-model
    api_key_env: MY_API_KEY # 키 값은 파일에 적지 않는다
```

사내 Claude Code가 커스텀 HTTPS `ANTHROPIC_BASE_URL`을 사용하면 Studio도 기본 `auth: auto`에서 게이트웨이를 감지한다. 설정이 들어 있는 환경에서 Studio를 시작한다. Claude Code 사용자 설정의 `apiKeyHelper`, API 키, Bearer 토큰, 커스텀 인증 헤더를 사용할 수 있다. 채팅의 모델 설정에서 **Claude Code 게이트웨이**를 선택할 수 있고, Provider의 기본으로 지정하려면 `auth: gateway`를 적는다. 사내 인증서가 필요한 경우 Claude Code 사용자 설정이나 Studio 시작 환경의 `NODE_EXTRA_CA_CERTS`에 사내 PEM 경로를 지정한다.

| Provider | 시스템 프롬프트 | 권한 모드 | Tool |
|---|---|---|---|
| Codex | Codex 기본 지시 + SSD Studio 지시 | 일반, 모두 허용 | SSD Studio·Workspace 도구. 자체 셸은 끈다 |
| Claude | Claude Code 기본 프롬프트 + SSD Studio 지시 추가 | 일반, 모두 허용, 계획 | Claude Code 내장 Tool + SSD Studio Tool |
| Local / OpenAI 호환 | agent-loom 기본 Agent Prompt + SSD Studio 지시 | 일반, 모두 허용, 계획 | SSD Studio Tool + Workspace 파일 Tool |

Local LLM은 설정 화면의 Provider 탭에서 "Local LLM 추가"로도 만든다(이름, 서버 종류 Ollama·llama.cpp·OpenAI 호환, 주소, 모델, 컨텍스트 길이, API 키 환경 변수 이름). `providers.yaml`은 그대로 두고 `<데이터 디렉터리>\local-llms\<id>.yaml`에 agent-loom Local LLM YAML이 하나씩 만들어지며, 같은 화면에서 YAML을 편집하거나 삭제한다(삭제해도 대화 기록은 남는다). `providers.yaml`의 `kind: local` 항목은 화면에 "providers.yaml에서 관리"로 보이고 화면에서는 고치지 않는다.

Claude 채팅에서 일반과 모두 허용 사이의 변경은 실행 중인 대화에도 적용된다. 모두 허용으로 바꾸면 일반 명령 승인 대기가 해제된다. 시스템 디스크 등 강제 승인 대상은 계속 확인한다. 일반·모두 허용 모드에서 "로컬 모델 ‘실험실 Ollama’에게 이 파일 검토를 맡겨 줘"처럼 등록 이름이나 ID를 지정할 수 있다. "여러 로컬 모델에 같은 검토를 맡겨 비교해 줘"라고 요청하면 모델별로 위임할 수 있다. 승인 카드에서 대상과 전달 내용을 확인하면 지시와 참조가 자식 세션으로 넘어간다. 상세 기록은 부모 채팅의 **자식 실행 기록**에서 연다. Local 채팅에서는 같은 모델로 자식 작업을 분리할 수 있고, 다른 모델을 지목하는 Studio 위임은 등록된 Local LLM만 대상으로 한다.

추론 모델은 Local LLM YAML의 모델 항목에 `reasoning: {selectable: true}`를 넣으면 모델 선택에서 "추론"을 켜고 끌 수 있다. 컨텍스트가 작은 모델(예: 4096)은 예제의 `qwen3:8b`처럼 `enabled: false`로 기본을 꺼 두고, 자주 켜려면 `context_window`와 `max_output_tokens`를 함께 늘린다. gpt-oss는 `replay: current_turn`을 검토한다(`docs/architecture.md` 6.3).

같은 모델로 대화하다가 간헐적으로 거부되면 오류 시각에 맞춰 Studio 로그와 모델 서버 로그를 비교한다. Studio 로그에서 `local_models`는 모델 목록 조회, `local_first_output`은 채팅 요청이며 `http_status`에 응답 코드가 남는다.

- `401`이면 서버가 요구하는 인증 방식과 Studio를 실행한 환경의 `api_key_env` 설정을 확인한다. [Ollama의 기본 로컬 API](https://docs.ollama.com/api/authentication)는 키 없이 쓸 수 있다.
- `403`이거나 HTML 응답을 받았다면 서버의 접근 정책과 중간 프록시의 차단 기록을 확인한다. 다른 PC의 IP를 직접 입력해도 Studio가 시스템 프록시를 사용하면 오류에 **프록시 경유**가 표시된다.

### Local LLM 지침과 스킬

Local LLM 채팅은 선택한 Workspace의 `AGENTS.md`, `CLAUDE.md`, `.claude/CLAUDE.md`와 Studio 서버를 실행한 사용자의 `~/.claude/CLAUDE.md`를 자동으로 읽습니다. `CLAUDE_CONFIG_DIR`을 설정했다면 그 디렉터리를 사용합니다. 파일을 바꾸면 다음 메시지부터 반영됩니다.

Workspace의 `.agents/skills/<이름>/SKILL.md`, `.claude/skills/<이름>/SKILL.md`와 사용자 스킬 폴더에서 스킬을 찾습니다. 관련 작업을 요청하면 도구 호출을 지원하는 모델이 필요한 스킬을 불러옵니다. `/스킬명 인수` 또는 `$스킬명`을 입력해 직접 선택할 수도 있습니다. 지침 파일과 불러온 스킬 내용은 선택한 Local LLM 엔드포인트에 전달됩니다. [파일 검색 순서와 지원 범위](docs/architecture.md#65-local-llm-지침과-스킬)

Local LLM은 확인된 작업 규칙이나 장기 선호를 `<데이터 디렉터리>/memory/<workspace_id>/LOCAL_MEMORY.md`에 기록하고, 같은 Workspace의 이후 채팅에서 참고합니다. 채팅에서 지속적으로 기억할 내용이나 정정·삭제할 항목을 요청할 수 있습니다. [작업 메모리 범위와 저장 정책](docs/architecture.md#66-local-llm-작업-메모리)

## 기능 확인 방법

| 항목 | 방법 |
|---|---|
| 프로젝트 등록·전환 | 좌측 "프로젝트"의 + 버튼에 폴더 경로를 입력하거나, Windows에서는 "찾아보기…"로 탐색기 형식 폴더 선택 창을 열어 고른다(주소 표시줄에 경로를 붙여 넣어도 된다). 창은 서버가 도는 PC 화면에 뜬다. Git 저장소면 Worktree가 하위에 표시된다. Worktree 추가·제거는 프로젝트 메뉴에서 한다 |
| 로컬 터미널 | 중앙 탭의 + 메뉴에서 PowerShell, CMD, Git Bash, WSL 선택. 셸은 활성 Workspace 폴더에서 시작한다. WSL 터미널을 여는 동안 탭 줄에 진행 상태가 표시되며 같은 Workspace의 같은 배포판은 한 번만 열린다. 완료 후에는 탭을 더 열 수 있다 |
| SSH | 터미널의 + 메뉴 → "SSH 호스트 추가…"에서 등록한다. 설정 → SSH 호스트에서 `~/.ssh/config`의 호스트를 가져올 수도 있다. 등록한 호스트는 + 메뉴에서 선택하고 비밀번호는 터미널에 직접 입력한다 |
| PC 보기 | 터미널에서 **PC 보기**를 누르면 왼쪽에 등록된 SSH 호스트와 현재 Workspace에서 보이는 탭 수가 나온다. 호스트를 고르고 **터미널 열기**로 첫 탭을 열거나 +로 탭을 추가한다. **탭 보기**로 돌아가도 실행 중인 명령과 출력은 유지된다. |
| 허용 디스크 | 중앙 터미널 하단 도크의 **허용 디스크**에서 해당 셸에 허용할 디스크를 고른다. 새 셸에서는 꺼져 있다. `모두 허용`에서는 기본적으로 시스템 디스크로 확인된 장치 작업만 묻는다. |
| 실행 파일 등록 | 중앙 탭의 + 메뉴 → "실행 파일 추가…"에서 이름, 실행 환경, 실행 파일 경로와 기본 인자 또는 명령 줄을 등록. 편집·삭제는 설정 → 실행 파일 |
| 에이전트의 실행 파일 제안 | 에이전트에게 빌드를 맡기거나 `./out/tool` 같은 경로를 알려 주고 등록을 요청한다. 채팅의 제안 카드에서 **확인하고 등록**을 누르면 이름·경로·실행 환경이 채워진다. Windows `.exe`와 WSL·SSH의 Linux 실행 파일을 같은 방식으로 등록한다 |
| 실행 파일 실행 | + 메뉴의 "실행 파일" 구역에서 고르면 그 실행 환경의 새 터미널 탭(제목은 실행 파일 이름)에서 실행한다. 끝나면 탭에 종료 코드 배지가 붙고 아래 줄에서 "다시 실행"할 수 있다. SSH 비밀번호는 그 탭에 입력한다 |
| 실행 파일 배포 | 소스 Workspace를 선택하고 터미널 + 메뉴 → **복사 후 실행…**에서 등록된 실행 파일과 SSH·WSL 대상 경로를 확인한다. 새 산출물 탭의 배포 결과에서 SHA-256과 종료 코드를 확인한다 |
| `sds` 조회 | 설정 → **sds CLI**에서 조회 토큰을 발급한 뒤 `uv run sds help`로 명령을 확인한다 |
| 에이전트 명령 고정 | 에이전트 대화에서 Tool 묶음을 펼쳐 완료된 `exec_command` 또는 Claude `Bash`·`PowerShell` 줄의 "고정"을 누른다. 실행 환경과 명령 줄(`exec_command`는 작업 폴더도)이 채워진 등록 대화 상자에서 확인하고 저장한다 |
| Provider·모델 선택 | 우측 채팅 입력창의 모델 설정에서 Codex, Claude, Local LLM 등을 고르고 지원되는 옵션과 권한 모드를 선택한다 |
| Worktree 변경분 | **변경분**에서 HEAD 대비 현재 파일을 본다. 스테이징 여부와 관계없이 수정·삭제·새 파일이 보인다. 바이너리는 상태만 보인다. 추가·삭제 줄의 코멘트는 수정·삭제할 수 있고 새로고침 후에도 남는다. 원래 줄을 특정할 수 없으면 **이전 변경분**으로 표시한다 |
| 리뷰 전달 | 코멘트를 고르고 **첨부 미리보기**에서 대상 채팅, 경로, 줄 번호와 diff를 확인한다. **초안에 첨부** 후 기존 채팅에서 직접 전송한다. 브랜치 비교와 GitHub PR 동기화는 지원하지 않는다 |
| 브라우저 미리보기 | 터미널에서 개발 서버를 실행하고 **브라우저 미리보기**에 `http://localhost:3000` 같은 주소를 입력한다. 같은 브라우저에서 프로젝트·Worktree별로 마지막 입력 주소를 기억한다. 화면 전환 중에도 터미널과 에이전트는 계속 실행된다 |
| 병렬 작업 | Worktree에서 첫 메시지를 보낸 뒤 다른 Worktree를 선택하거나 에이전트 헤더의 작업 메뉴에서 **새 Worktree에서 작업…**을 고른다. 새 Worktree는 같은 Provider로 열리며, 두 번째 메시지를 보내면 별도로 실행된다 |
| 작업 전환 | 에이전트 헤더의 **작업**·**실행 중**·**응답 대기** 버튼을 눌러 프로젝트·브랜치·Provider와 상태를 확인한다. 항목을 고르면 해당 채팅에서 승인·답변·중지하거나 결과를 다시 볼 수 있다. 목록에는 화면을 연 동안 각 채팅의 최근 상태가 남고, 새로 고침 후에는 대화 기록에서 결과를 찾는다 |
| 에이전트 대화·Tool | 메시지를 보낸다. Tool 실행은 승인 카드로 묻는다. 대화 기록은 헤더의 기록 버튼 |
| 표와 Markdown 붙여넣기 | Excel에서 셀 범위를 복사하거나 Markdown 원문을 붙여넣으면 입력창 위쪽에 미리보기가 열린다. 아래에서 원문을 편집하거나 미리보기를 접을 수 있다. 탭으로 구분된 2행 2열 이상(최대 64열, 총 10,000셀)의 표는 첫 행을 머리글로 표시한다. 전송한 메시지와 대화 기록에서도 같은 서식으로 보인다. 셀 색상과 글꼴은 가져오지 않는다. |
| 이미지 붙여넣기 | 화면 캡처나 이미지 파일을 복사하고 대화 입력창에서 `Ctrl+V`를 누른다. 미리보기의 ×로 개별 삭제한 뒤 설명과 함께 또는 이미지만 전송할 수 있다. PNG·JPEG·WebP·GIF를 한 메시지에 최대 4장, 합계 5 MiB까지 지원한다. 이미지 입력을 지원하는 모델이 필요하며 보낸 이미지는 대화 기록에 저장된다. 실행 중 끼어들기는 텍스트만 지원한다 |
| 실행 중 끼어들기 | Codex, Claude, Local LLM, OpenAI 호환 채팅에서 에이전트가 작업하는 동안 추가 프롬프트를 쓰고 **끼어들기** 또는 `Enter`로 보낸다. Claude는 **지금 보내기** 우선순위로 반영하고, Local LLM과 OpenAI 호환 모델은 진행 중인 응답이나 도구 실행이 끝난 뒤 다음 모델 호출에 반영한다. 전달된 프롬프트는 대화 기록에 남는다 |
| 추론("생각") | 추론하는 모델에 메시지를 보내면 답 위에 "생각" 블록이 펼쳐져 "생각 중"을 보이고, 끝나면 접혀 "N초 동안 생각함"이 된다. 머리 줄을 눌러 펼친다. Local LLM에서 `reasoning.selectable`을 켠 모델은 모델 선택에 "추론" 토글이 보인다 |
| 질문·계획 | 도구 승인과 질문은 입력창 위 팝업에 표시된다. Esc로 접었다가 다시 열 수 있다. 여러 질문은 이전·다음으로 이동하며 마지막에 답변을 한 번에 보낸다. 권한 모드 "계획"으로 보내면 읽기 전용 Tool로 조사한 뒤 계획 카드를 띄운다. [승인하고 실행]에서 고른 모드로 같은 작업을 이어 가고 다음 메시지도 그 모드로 보낸다 |
| 계획 크게 보기 | 계획 카드나 처리 기록의 **크게 보기**로 중앙에 계획을 열고, **닫기** 또는 중앙 화면에서 `Esc`로 터미널 영역으로 돌아간다. 승인과 피드백은 오른쪽 에이전트 패널에서 한다 |
| 공유 터미널 | 에이전트에게 "지금 열린 터미널에서 `<명령>` 실행해 줘"라고 요청. 승인하면 해당 터미널에 명령이 보이고 "에이전트 실행 중" 배너가 뜬다. [제어권 가져오기]로 명령을 계속 실행한 채 직접 입력하거나 [중단하고 가져오기]로 Ctrl+C를 보낼 수 있다 |
| sudo 인증 | 공유 POSIX 터미널에서 sudo 암호 요청을 감지하면 즉시 사용자에게 입력권이 돌아온다. 호스트와 명령을 확인하고 신뢰할 수 있는 프롬프트에만 직접 입력한다. 비밀번호를 채팅에 보내지 않는다. 감지하지 못한 사용자 지정 문구에는 [제어권 가져오기]를 사용한다 |

**SSH에서 한 번 로그인하기** — 서버 지문을 확인해 둔 호스트를 **+**에서 열면, 자동 모드는 호환되는 직접 연결에서 한 번의 터미널 로그인으로 에이전트의 비대화형 명령 실행, 허용 디스크 조회, 가상 머신 관리, POSIX 호스트로의 파일 전송을 지원한다. VM 화면에 **SSH 터미널 열기**가 표시되면 해당 호스트에 로그인한 뒤 가상 머신 화면으로 돌아온다. 점프 호스트처럼 별도 접속 설정이 필요한 호스트는 기본 OpenSSH로 연결한다. 첫 접속에서 서버 지문 확인이 필요하면 OpenSSH에서 확인한 뒤 새 터미널을 연다.

기본 OpenSSH로 열린 탭은 **SSH로 로그인해 조회**에서 디스크 목록을 별도로 가져올 수 있다. 이 방식으로 비대화형 명령을 실행하거나 파일을 전송하거나 VM에 접속하려면 비대화형 공개 키 인증이 필요하다.

![에이전트가 공유 터미널에서 실행 중](docs/images/agent-running.png)

미리보기는 `localhost`와 `127.0.0.1`의 HTTP(S) 주소만 받는다. Studio 포트는 사용할 수 없다. 쿠키를 격리하는 `credentialless` 프레임을 지원하는 Chrome·Edge를 권장한다. 연결이 안 되거나 사이트가 임베딩을 제한하면 주소를 바꾸거나 **새 탭에서 열기**를 쓴다. Studio와 호스트가 같으면 새 탭에서는 쿠키 보호를 위해 다른 루프백 이름으로 바꾼다. 이 때문에 개발 서버의 호스트 허용 목록이나 인증서 설정에 따라 열리지 않을 수 있다. 자동 탐지, SSH 포워딩, 에이전트 브라우저 제어는 지원하지 않는다.

### SSH·WSL로 복사 후 실행

1. 소스 Workspace의 빌드 결과를 파일형 실행 파일로 등록한다. Studio 호스트에서 읽을 수 있는 로컬·WSL 파일을 쓸 수 있다. 등록 경로가 상대 경로면 선택한 Workspace를 기준으로 찾는다.
2. 터미널 + 메뉴 → **복사 후 실행…**에서 파일과 Workspace를 확인하고, POSIX 셸로 등록한 SSH 호스트 또는 WSL 배포판을 고른다. 대상 부모 폴더를 만들고 최종 파일 경로를 입력한다. 예를 들어 `/opt/test/실행 파일.sh`, `~/실행 파일.sh`, WSL에서 `D:\test\실행 파일.sh`를 쓸 수 있다.
3. **복사 후 실행**을 누른다. 대상에 임시 파일로 전송해 SHA-256을 검증한 뒤 최종 경로로 교체하고 등록된 인수로 실행한다. 작업 폴더는 대상 파일의 부모다. 새 산출물 탭에서 전송과 실행 상태를 펼쳐 소스·대상·체크섬을 확인한다. 연결이 끊겨 결과를 알 수 없으면 대상에서 실행 상태를 확인한다.

비밀번호로 SSH에 접속한다면 **설정 → SSH 호스트 → 로그인 방식**에서 **자동 (권장)** 또는 **직접 연결만 사용**을 고른다. 대상 호스트의 공유 로그인 터미널을 열어 직접 로그인한 뒤 탭을 열어 둔다. **복사 후 실행**과 에이전트의 `exec_command`, `artifact_run` 출력 캡처가 같은 인증 연결을 사용한다. 예를 들어 “테스트 서버 홈에 `ssd-test` 폴더를 만들고 `build/fwtool`을 거기에 복사한 뒤 해시를 비교하고 `--version`으로 확인해 줘”라고 요청할 수 있다.

에이전트는 `exec_command`의 `stdin_file`로 Workspace 안의 일반 파일을 명령의 표준 입력에 연결할 수 있다. POSIX 서버에서는 `mkdir -p ~/ssd-test`로 폴더를 만들고 `stdin_file`에 `build/fwtool`을 지정해 `set -C && cat > ~/ssd-test/fwtool`로 새 파일을 만든다. 해시 확인과 실행 권한 설정은 별도 명령으로 한다. **복사 후 실행** 메뉴는 전송 후 SHA-256을 자동 확인한다.

비대화형 명령은 로그인 계정으로 별도 채널에서 실행한다. 터미널에서 이동한 폴더나 설정한 환경 변수가 필요하거나 사용자가 sudo 암호를 입력해야 하면 그 탭에서 `terminal_run`으로 실행한다. 원격 계정에 대상 폴더의 쓰기 권한이 있어야 한다.

공유 연결을 사용할 수 없는 OpenSSH 전용 호스트에서는 등록된 사용자·포트·키 파일과 설정을 사용한다. 호스트 키를 신뢰할 수 있는 경로로 확인해 OpenSSH의 `known_hosts`에 등록하고, 등록과 동일한 옵션으로 `ssh -o BatchMode=yes …` 접속을 확인한다. 비대화형 공개 키 인증은 키 파일이나 SSH 에이전트로 설정한다. 키에 암호가 있으면 먼저 SSH 에이전트에 추가한다. 배포 대상에는 POSIX 셸, `sha256sum -b`, `mv -T`가 필요하다.

### 에이전트에 환경 그룹으로 요청하기

1. 채팅 입력창의 **환경 그룹**에서 이름을 정하고 로컬 셸, WSL 배포판, SSH 호스트, 열린 VM 시리얼 콘솔을 선택한다. **저장하고 선택**을 누르면 입력창에 그룹 이름과 대상 수가 표시된다.
2. 예를 들어 “각 환경에서 호스트 이름과 Git 버전을 확인해서 표로 비교해 줘”라고 한 번 요청한다. 에이전트가 환경별로 적합한 명령을 호출한다. 대상마다 기존 승인과 디스크 정책이 적용된다. 한 대상에서 실패해도 이미 실행된 명령은 취소되지 않는다.
3. 그룹 이름을 눌러 다른 그룹을 선택하거나 수정·삭제한다. **×**로 선택을 해제하면 다시 현재 탭을 에이전트에 전달한다. 그룹은 이 브라우저의 Workspace별로 저장되며 대화를 새로 열면 다시 선택한다.

VM은 현재 Workspace에서 **시리얼 콘솔 열기**로 연결한 뒤 POSIX 셸에 직접 로그인한다. 게스트 명령은 ‘모두 허용’에서도 매번 묻는다. 승인 전에 게스트 ID와 빈 셸 프롬프트를 확인한다. 호스트의 허용 디스크 설정은 게스트에 적용되지 않는다. 콘솔을 다시 열거나 SSH 접속 설정을 바꾸면 그룹 수정에서 이전 대상을 제외하고 다시 선택한다.

그룹은 Studio 명령 도구의 실행 대상을 지정한다. Claude 자체 셸도 그룹 요청에서는 차단한다. 파일 접근은 별도로 격리하지 않는다.

### 격리된 QEMU 가상 머신

터미널이 없어도 **가상 머신**을 열 수 있다. 터미널 탭을 선택하면 셸이나 콘솔로 돌아간다. VM 실행 대상은 터미널과 독립적으로 선택한다.

1. 터미널 탭 줄 오른쪽의 **가상 머신**에서 로컬 Windows·Linux, WSL2 배포판 또는 등록한 SSH 호스트를 고른다. SSH는 신뢰한 호스트 키와 비대화형 공개 키 인증 또는 열린 공유 로그인 터미널이 필요하다. Linux는 POSIX 셸, Windows는 PowerShell 또는 CMD로 등록한다. 대상에는 Python 3, `qemu-system-x86_64`, 새 디스크 생성용 `qemu-img`가 필요하다. [Windows 호스트 준비](docs/vm-windows.md)에는 Python 3.12 이상, Windows용 QEMU x64와 로컬 NTFS가 필요하다.
2. **ISO 관리**에서 PC의 설치 ISO를 업로드한다. Linux 호스트에서는 먼저 **영구 VM**을 선택한다. 대상의 사용자 전용 저장소가 첫 조회 때 만들어진다. 파일은 대상 계정이 소유한 일반 파일이어야 한다. 링크는 거부한다. 업로드(최대 64 GiB)는 취소할 수 있고 전송 길이와 SHA-256이 일치해야 완료된다. 배포처의 공식 체크섬은 다운로드 후 따로 확인한다.
3. **VM 만들기**에서 이름, 게스트 프로필, ISO, 부팅 순서, 디스크 크기, 메모리와 CPU 수를 정한다. Linux는 virtio 블록 드라이버가 있는 x86-64 BIOS ISO를 쓴다. **Windows Server 2025**는 [공식 ISO](https://www.microsoft.com/en-us/evalcenter/download-windows-server-2025), ISO 우선, 4096 MiB 이상, 64 GiB 디스크를 권장한다. Windows 호스트에서는 1 vCPU로 시작한다. Linux의 KVM이나 Windows의 WHPX를 사용할 수 없으면 TCG로 실행한다. 부팅이 멈추면 정지 후 설정에서 TCG를 직접 선택할 수 있다. TCG는 느릴 수 있다.
4. **시작 → 그래픽 콘솔 열기**로 설치 화면을 조작한다. 화면 맞춤, 확대, 다시 연결을 지원한다. 설치 대상은 새 전용 디스크(일반적인 Linux에서는 `/dev/vda`)다. 시리얼을 지원하는 게스트에서는 **시리얼 콘솔 열기**도 쓸 수 있다. Linux는 `console=ttyS0,115200`과 ttyS0 로그인 설정을 확인한다. 연결 이후의 출력만 보이면 Enter를 누른다.
5. 설치가 끝나면 게스트에서 설치 매체 사용을 해제하고 **ISO 분리**를 누른다. 게스트가 매체를 잠갔으면 정상 종료한 뒤 **설정 → 설치 ISO → 연결 안 함**을 저장한다. ISO 우선은 QEMU를 새로 시작할 때의 첫 부팅에 적용된다. 분리 후에는 설치한 디스크만으로 시작한다.
6. **정상 종료**는 게스트에 전원 버튼 신호를 보낸다. 게스트가 응답하지 않으면 콘솔에서 직접 종료한다. 리셋과 강제 종료는 저장하지 않은 작업을 잃거나 파일시스템이 손상될 수 있다. **VM 삭제**는 정지된 VM의 설정과 디스크를 함께 지운다. ISO는 모든 VM에서 분리한 후 ISO 관리에서 별도로 삭제한다.

**Windows 11 x64**는 새 영구 VM 전용이며 [호스트 승인·설치 및 인수 절차](docs/vm-windows.md#Windows-11-x64)를 먼저 확인한다. 네이티브 Linux KVM과 그래픽, 2 vCPU·4096 MiB·64 GiB 이상, 승인된 OVMF와 swtpm 2.0 구성이 필요하다. BIOS의 일회성 부팅·TCG 대체 안내는 적용되지 않는다. UEFI DVD 부팅 키는 처음에만 누른다. 설치 후 ISO를 분리한다. 네트워크와 실제 블록 디스크 연결은 제공하지 않는다. NVMe PCI 직접 할당은 아래 추가 인수가 필요하다. 종료 후 전용 디스크와 설정, UEFI 변수, TPM 상태를 함께 백업한다. VM 삭제 시 모두 삭제된다. Windows 11 실설치 검증은 남아 있다.

Windows 설치 화면에서 새 SATA 디스크를 선택한다. 설치 후 로그인에는 그래픽 콘솔의 **Ctrl+Alt+Del** 버튼을 쓴다. [Microsoft 평가판](https://www.microsoft.com/en-us/evalcenter/download-windows-server-2025)은 180일 기한이며 자동 종료를 피하려면 첫 10일 안에 인터넷 활성화가 필요하다. 격리된 VM에서는 인터넷 활성화가 불가능하다.

**영구 VM**은 Windows의 `%LOCALAPPDATA%\ssd-studio\vm`, Linux의 `~/.local/share/ssd-studio/vm/` 아래 `machines/<UUID>/`에 설정과 qcow2 디스크를 보관한다. `iso/`에는 설치 매체를 보관한다. 가상 디스크 크기 이상의 여유 공간이 있어야 만들 수 있고 실제 사용량은 게스트가 쓸수록 늘어난다. Linux 호스트의 **임시 이미지**는 `images/`의 `.raw`·`.img`를 읽기 전용으로 열어 임시 스냅샷에서 실행하며 전원을 끄면 쓰기 내용이 사라진다.

같은 계정에서 서로 다른 VM을 동시에 실행할 수 있다. **+ → 가상 머신 열기…**에서 호스트와 VM을 고르면 전원을 바꾸지 않고 개별 탭을 연다. **×** 또는 **Delete**로 보기를 닫고 오른쪽 **가상 머신**에서 다시 열 수 있다. 실제 디스크 연결은 계정당 한 실행으로 제한한다. 콘솔 탭이나 Studio를 닫아도 VM은 남는다. SSH가 끊겼다면 같은 대상에서 상태를 다시 조회하고 콘솔을 연다. 호스트 폴더 공유·게스트 네트워크는 꺼져 있고, 에이전트의 게스트 접근은 [환경 그룹](#에이전트에-환경-그룹으로-요청하기)에 선택한 시리얼의 개별 승인 명령으로 제한된다. [격리 범위와 한계](docs/architecture.md#55-격리된-qemu-가상-머신) · [검증한 환경](docs/roadmap.md#5-virtual-machine-integration)

#### SSD 동결건조

**가상 머신 → SSD 프로파일 관리**에서 시작한다. 프로파일을 만들거나 응답을 검사할 때는 VM이 없어도 된다.

1. **로컬 NVMe 수집**에서 Studio 서버의 Windows 또는 Linux 장치를 선택하고 모델과 일련번호를 확인한다. Identify Controller와 SMART/Health 로그, 지원하는 경우 Firmware Slot 로그를 읽는다. Linux는 PCIe 컨트롤러의 관리 명령 조회 권한, Windows는 NVMe 프로토콜 속성 조회를 지원하는 드라이버가 필요하다. Studio가 권한을 올리거나 디스크를 오프라인으로 바꾸지 않는다. 로그는 비동기 알림을 유지하도록 RAE=1로 읽고 0과 1 두 요청에 같은 응답을 저장한다.
2. 장치가 없으면 **규칙으로 만들기**에서 예시를 바꿔 저장한다. **외부 명령 기록 추가**에서는 기록한 NVMe 관리 큐의 명령 64바이트(`sqe`), 완료 항목 16바이트(`cqe`), 전송 데이터(`buffer`)를 16진수로 넣어 규칙으로 변환한다. Security Send의 입력과 Security Receive의 응답도 이 방식으로 가져온다. Studio는 실제 SSD에 보안 명령을 보내지 않는다. 가져온 규칙과 수정한 규칙은 직접 정의로 표시한다.
3. **규칙 보기 → 재생 검사**에서 요청을 바꿔 응답 바이트와 완료 상태를 확인한다. 저장한 opcode, NSID, CDW10~15, 위치, 길이, 입력이 모두 맞아야 한다. [필드와 정규화 규칙](docs/architecture.md#556-ssd-동결건조)을 참고한다. 일치하지 않는 Identify와 큐 관리 등 필수 명령은 QEMU 기본 처리로 표시하고, 그 밖의 미정의 관리 명령은 Abort(7)를 반환한다.
4. 게스트에서 재현하려면 Linux 실행 대상(WSL2·Linux SSH 포함)에 [전용 QEMU를 빌드](packaging/qemu/README.md)한다. 정지된 영구 VM의 **SSD 프로파일 연결 후 시작**에서 프로파일과 전송 대상을 확인한다. 여러 VM에 같은 버전을 동시에 연결할 수 있다. 실행 중 원본을 편집하거나 삭제해도 해당 실행은 시작할 때 선택한 버전을 유지한다. Windows 호스트, Windows 11 게스트, 실제 디스크나 PCIe 직접 연결과의 조합은 지원하지 않는다.

**추가 가상 NVMe는 1 GiB이며 쓰기를 버리고 읽을 때 0을 돌려준다.** 실제 디스크의 파일과 파티션은 수집하지 않는다. Identify가 보고하는 기능과 가상 하드웨어가 다르면 게스트 드라이버가 장치를 인식하지 못할 수 있다. 프로파일은 Studio 데이터 폴더의 `ssd-profiles.sqlite3`에 저장한다. 일련번호와 보안 데이터가 포함될 수 있어 신뢰하는 실행 호스트와 게스트에만 전달한다. CLI와 에이전트에는 제공하지 않는다.

#### 실제 데이터 디스크 연결

**게스트가 부팅만으로도 원본에 쓸 수 있다.** Windows Server 설치 ISO로 부팅할 때 빈 테스트 디스크에 512바이트가 기록된 것을 확인했다. 파티션을 삭제하거나 포맷하면 원본 데이터가 지워진다. 백업을 마친 전용 테스트 디스크만 사용한다. 먼저 가상 디스크에 OS 설치를 마치고 VM을 종료한다.

1. **가상 머신**에서 로컬 또는 SSH 실행 호스트를 고른다. SSH에서는 원격 컴퓨터의 디스크를 사용한다. WSL과 임시 이미지에는 제공하지 않는다.
2. 호스트에서 해당 디스크를 쓰는 모든 작업을 중지한다. Linux는 모든 파티션의 마운트와 스왑·LVM 등의 사용을 해제하고 실행 계정에 대상 장치의 읽기·쓰기 권한이 있는지 확인한다. Windows는 관리자 권한이 필요하며 디스크 관리에서 테스트 디스크를 미리 오프라인으로 둔다. Studio는 호스트 상태나 권한을 바꾸지 않는다.
3. 정지된 **영구 VM**의 **실제 디스크 연결 후 시작**을 누른다. 호스트, VM, 장치 경로, 모델, 일련번호, 크기를 대조한 뒤 원본 쓰기를 확인한다. 시스템 디스크, 사용 중이거나 안전하게 판정할 수 없는 디스크는 선택할 수 없다. 512바이트 논리 섹터인 디스크를 여러 개 선택할 수 있다. Linux 호스트에서 NVMe 컨트롤러를 선택하면 그 아래 공개된 네임스페이스를 모두 블록 디스크로 연결한다. 실제 컨트롤러와 네임스페이스의 동작을 시험할 때는 아래 **NVMe PCIe 직접 연결**을 사용한다.
4. 시리얼 또는 그래픽 콘솔을 연다. 기존 가상 부팅 디스크와 ISO 설정은 유지된다. 추가 장치는 게스트에서 순서대로 일련번호 `SSD-STUDIO-DATA`, `SSD-STUDIO-DATA-2` 등으로 표시된다. Linux에서는 일반적으로 `/dev/vdb`, Windows Server에서는 추가 SATA 디스크다. 게스트에서 장치 번호와 크기를 다시 확인한다. 블록 읽기·쓰기를 지원하며 실제 SSD의 펌웨어·SMART·NVMe 관리 명령은 전달하지 않는다.
5. **VM이 종료될 때까지 호스트에서 이 디스크를 사용하거나 분리하지 않는다.** 콘솔이나 SSH 연결을 끊어도 쓰기는 계속될 수 있다. 게스트를 정상 종료하고 **가상 머신**에서 정지 상태를 확인한 다음 호스트에서 다시 사용한다. 다음에 일반 **시작**을 누르면 가상 디스크만 연결된다.

Linux에는 `diskseq`와 `BLKGETDISKSEQ`를 지원하는 커널과 파티션 정보를 제공하는 `lsblk`가 필요하다. Linux에서는 다른 계정의 직접 쓰기나 부팅 표식이 없는 별도 레거시 부트로더를 감지하지 못할 수 있다. [호스트별 검증 범위](docs/architecture.md#553-실행별-실제-데이터-디스크)를 확인한다.

#### Windows 10·11과 NVMe PCIe 직접 연결

**컨트롤러 전체를 넘기므로 모든 네임스페이스의 데이터와 펌웨어가 변경될 수 있다.** 승인된 전용 Linux KVM 호스트에서만 [VFIO 준비 및 인수 절차](docs/vm-windows.md#nvme-pcie-직접-연결)를 따른다. 실물 인수 전에는 테스트용 데이터도 백업한다.

1. **Windows 10 x64** 또는 **Windows 11 x64** 영구 VM을 장치 없이 가상 SATA 디스크에 설치한다. 별도 읽기 전용 데이터 ISO로 프로그램을 복사하는 절차는 Windows 10에만 적용한다.
   Windows 11은 [부팅 차단 정책과 VM별 관리자 승인](docs/vm-windows.md#windows-11-직접-할당-승인)이 필수다. 승인 후 ISO 없이 장치가 없는 상태로 일반 시작해 Windows 로그인과 UEFI·Secure Boot·TPM 2.0을 재확인하고 정상 종료한다. VM 전체 백업과 BitLocker 복구 키 별도 보관을 확인한다. 기본 설정으로는 직접 연결을 차단한다.
2. ISO를 분리하고 정상 종료한다. TCG 강제 사용은 해제한다. **NVMe PCIe 직접 연결 후 시작**에서 호스트, VM, 컨트롤러별 PCI 주소와 ID, 일련번호, 모든 네임스페이스를 대조하고 이번 실행에만 확인한다. 같은 NVMe 서브시스템의 컨트롤러는 모두 선택한다. 독립 격리된 컨트롤러 최대 16개, 컨트롤러당 네임스페이스 1~64개를 지원한다. 여러 컨트롤러를 연결하려면 호스트에 [최신 VFIO 브로커](packaging/vfio/broker.py)가 필요하다.
3. 게스트에서 실제 컨트롤러와 StorNVMe 연결을 확인한다. 탭·SSH 종료 후에도 할당이 유지된다. 정상 종료 후 관리 화면에서 복구가 끝나고 전원이 꺼졌는지 확인한다. 다음 일반 시작에는 연결하지 않는다.

### sds CLI

`uv sync` 후 Studio가 실행 중인 PC에서 호출한다. 설정 → **sds CLI**에서 **토큰 발급**을 눌러 조회 토큰과 API 포트를 확인한다. 명령이 물으면 토큰을 입력한다. 자동화에서는 해당 CLI 프로세스에 `SDS_TOKEN`을 전달한다.

```powershell
uv run sds help
uv run sds projects
uv run sds terminals
uv run sds environments
uv run sds disks 'wsl:Ubuntu' --refresh
uv run sds --port 8877 projects
```

기본 포트는 `8765`다. Studio가 다른 포트에서 실행 중이면 설정에 표시된 값을 `--port`에 지정한다. `disks`에는 `environments`로 확인한 환경 ID를 넘긴다. 명령의 조회 결과는 JSON이다.

조회 토큰은 실행 중인 Studio 인스턴스에서 하나만 활성 상태다. 설정의 **토큰 폐기**로 접근을 끊을 수 있고 재발급이나 Studio 재시작 시에도 이전 토큰이 만료된다. 산출물 관리·배포·실행, 허용 디스크 설정, 승인 응답에는 브라우저 사용자 세션이 필요하다.

## 테스트

```powershell
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
npm --prefix frontend run typecheck
npm --prefix frontend test
```

Windows에서 건너뛰는 테스트는 네이티브 bash 환경 테스트다. 터미널 테스트는 실제 PowerShell, CMD, Git Bash, WSL을 띄우므로 해당 셸이 없으면 건너뛴다.

### 검증한 범위

| 범위 | 방법 |
|---|---|
| Windows 데스크톱 내장 창 | Windows 10 x64에서 소스와 PyInstaller ZIP 확인. 콘솔과 앱 창, PowerShell 입력·출력·크기 조절, 네이티브 폴더 선택 창, 설정 저장, `sds` 조회, 미리보기 격리와 외부 열기, 터미널 자식 종료와 같은 포트 재실행을 확인. WebView2 초기화 실패는 잘못된 런타임 경로로 유도해 브라우저 대체를 확인. 에이전트 승인과 업데이트 확인·준비 UI에는 모의 응답을 사용했고, 준비된 경로에서는 실제 ZIP 실행 파일을 실행 |
| Windows 업데이트 후 재시작 | 로컬에서 빌드한 0.0.5·0.0.6 Windows ZIP으로 내장 창의 업데이트 버튼, 기존 바로가기, 터미널 종료 확인, 지정 포트와 한글 사용자 데이터 경로의 프로젝트 유지, 시작 실패와 시간 초과 후 복구를 확인했다. ZIP은 로컬에서 준비했고 GitHub 내려받기·검증은 모의 릴리스 응답으로 테스트했다. |
| PowerShell 5.1, CMD, Git Bash, WSL(Ubuntu) 터미널 | 실제 ConPTY 자동 테스트 + 브라우저에서 수동 확인 |
| 에이전트 명령의 exit code 수집, 입력 중재, 제어권 회수 | 자동 테스트 |
| SSH 대화형 터미널, 에이전트 명령, 비대화형 실행 | 테스트가 띄우는 루프백 SSH 서버(asyncssh, 키 인증 및 비밀번호 공유 로그인) 대상 자동 테스트 |
| QEMU VM | [로드맵 5단계의 검증 환경](docs/roadmap.md#5-virtual-machine-integration). Windows PowerShell에서 `$env:SSD_STUDIO_VM_LIVE = "1"`을 설정한 뒤 `uv run pytest tests/integration/test_vm_live.py`로 실제 부팅 테스트를 실행한다. Ubuntu WSL2, QEMU, qemu-img, GNU binutils, OpenSSH 클라이언트가 필요하다. 영구 설치 테스트는 `$env:SSD_STUDIO_VM_ALPINE_ISO`에 [Alpine Extended 3.25.1 x86_64](https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/x86_64/) ISO의 로컬 경로도 지정한다. SSH 검증은 Ubuntu의 apt 패키지를 임시로 풀어 bubblewrap 안에서 루프백 서버를 띄운다. |
| 산출물 배포 | 루프백 OpenSSH 클라이언트·asyncssh 서버와 실제 WSL Ubuntu에서 복사 후 실행, 전송 실패·체크섬 불일치 시 미실행, 실행 실패의 종료 코드 전달을 테스트. SSH 호스트 키 불일치와 실행 중 연결 단절도 확인 |
| `sds` 조회와 권한 | 루프백 REST API에서 조회 네 가지, 토큰 교체·폐기, 사용자 전용 HTTP·WebSocket 접근 거부를 자동 테스트 |
| Claude Provider 대화, Tool 승인, 공유 터미널 실행 | 실제 Claude 호출로 브라우저에서 확인 |
| 인증(쿠키, Host, Origin) | 자동 테스트 + 실제 서버에 요청 |
| 명령 분류기, 허용 디스크 판정 규칙, Claude 셸 정책 | 자동 테스트. 장치 명령은 실행하지 않고 문자열로 분류만 한다. 터미널 쪽은 가짜 PTY로 돈다 |
| 디스크 목록 조회, 시스템 디스크 판별, 이름 대응 | 로컬 Windows(`Get-Disk`, 관리자 아님)와 WSL Ubuntu(lsblk 2.41)에서 실제 조회, 루프백 SSH 서버의 PowerShell 원격으로 실제 `Get-Disk` 조회. Git Bash `/dev/sdX`와 디스크 번호·파티션·드라이브 문자의 대응은 Git Bash `/proc/partitions`로 확인. Linux 실기 구성(NVMe·LVM·md RAID1·dm-crypt·NVMe multipath·bcache·옛 lsblk)은 직접 만든 표본으로 자동 테스트. 목록 고르기와 시스템 디스크 경고는 브라우저에서 확인. 실제 Claude(Haiku 5.5) 에이전트로 '모두 허용'에서 확인: WSL에서 목록으로 지정한 가상 디스크의 by-id 경로 대상 `nvme format`(echo만 하는 가짜 셸 함수)은 카드 없이 실행, 지정한 시스템 디스크와 지정하지 않은 디스크의 by-id는 카드. PowerShell에서 지정한 `\\.\PhysicalDriveN`의 `E:` 대상 `Format-Volume`(가짜 함수)은 카드 없이 실행 |
| Windows 폴더 선택 창(프로젝트 추가의 "찾아보기…") | 이 PC(Windows 10, 모니터 2대)에서 `pick_folder`로 실제 창을 띄워 창 메시지·UI Automation·실제 키 입력으로 확인: 탐색기 형식 화면(주소 표시줄, 검색, 탐색 창), 처음 폴더, 폴더 칸 입력과 주소 표시줄 입력 뒤 선택, Esc·취소 단추·취소 신호는 None(창이 띄운 오류 상자가 열려 있어도 닫힌다), 마우스 포인터가 있는 모니터 가운데 배치, 실제 uvicorn에서 HTTP 연결을 끊으면 열린 창이 1초 안에 닫힘. 포그라운드 권한이 없는 프로세스(WMI로 시작)에서 Chromium 앱이 포그라운드이고 방금 입력을 받은 상태로 열어 최상위·포커스를 확인했다(소유자 창이 최상위가 아니면 그 앱 뒤에 열린다). REST와 화면은 자동 테스트(창은 대역) |

### 검증하지 못한 범위

- 실제 테스트 PC와 SSD에서 허용 디스크 지정 흐름: 실제 Linux 장비의 디스크 목록(NVMe multipath, LVM·md·LUKS 루트, util-linux 2.27~2.32), 실제 원격 sshd로 하는 조회(원격 cmd 셸 포함), 장치를 다시 꽂았을 때의 지정 해제, 실제 SSD의 by-id 대상 "모두 허용" 무승인 실행(WSL 가상 디스크와 가짜 셸 함수로만 확인)
- Studio 정책을 단 Claude "모두 허용"의 실제 CLI 실행 (훅이 승인 카드로 이어지는 것은 agent-loom에서 실제 CLI로 확인)
- 실제 원격 sshd 접속: 비밀번호·패스프레이즈 프롬프트, 처음 보는 호스트 키 확인, 원격 PTY 동작
- Local LLM, OpenAI 호환 Provider의 실제 모델 호출 (구성과 Tool 경로, 질문·계획 카드의 HTTP 흐름은 Mock LLM으로 테스트)
- 질문·계획·할 일 도구의 실제 Claude·로컬 모델 호출
- 추론("생각") 표시의 실제 Claude·로컬 모델 호출 (블록 표시와 패널 동작은 가짜 이벤트로 자동 테스트)
- Claude API 키 인증
- Windows 폴더 선택 창: ZIP 배포본을 외부 브라우저 모드로 실행했을 때의 포커스, 회사 PC(그룹 정책)에서의 포커스
- WebView2가 설치되지 않은 새 Windows 환경. 브라우저 대체는 설치된 WebView2의 초기화 실패를 유도해 확인했다.
- Linux/macOS 호스트, PowerShell 7(`pwsh`)

## 구조

```
src/ssd_studio/
  services/   Service API. GUI, 에이전트 Tool, 향후 CLI가 공유한다
  terminal/   PTY 백엔드, 세션, 입력 중재, 명령 실행
  safety/     명령 분류기
  agent/      agent-loom 연동 (Provider, Hub, 프롬프트, Tool, Context)
  api/        FastAPI 라우터, 인증
frontend/     Vite + React + xterm.js
```

`services`, `terminal`, `safety`는 FastAPI와 agent-loom을 import하지 않는다(테스트로 강제). 자세한 계약은 [docs/architecture.md](docs/architecture.md)에 있다.

## 안전 정책과 한계

방어 대상은 실수하는 에이전트(엉뚱한 디스크, 잘못된 옵션)다. 악의적 우회는 대상이 아니다. **이 정책은 안전을 보장하지 않는다.** 명령 분류기와 승인은 실수를 잡는 그물이고 보안 경계가 아니다. 계약과 규칙은 [docs/architecture.md](docs/architecture.md) 7절, 분류기의 승인 기준은 [docs/safety-must-catch.md](docs/safety-must-catch.md)에 있다.

- 서버는 `127.0.0.1`에만 바인딩하고 모든 HTTP·WebSocket 요청에서 세션 쿠키, Host, Origin을 검사한다.
- Provider API 키 환경 변수는 터미널과 실행 프로세스에 상속되지 않는다.

### 허용 디스크 도크

- 새 셸은 **허용 디스크**가 꺼진 상태로 시작한다. SSH에서는 켜기 전까지 도크가 원격 디스크를 조회하지 않는다. 기존 조회 결과가 없으면 시스템 디스크를 판별할 수 없다. 셸 하단 스위치를 켜면 지정한 장치 외의 장치 작업과 대상이 불분명한 작업도 확인한다.
- 실행 중인 셸의 목록에서 모델명·일련번호·시스템 디스크 표시를 확인하고 장치를 고른다. SSH 키 조회가 실패하면 **SSH로 로그인해 조회**에서 접속 암호를 직접 입력한다. 반복 조회용 키는 조회 창에서 에이전트에 전달할 설정 요청문을 복사할 수 있다.
- **디스크 목록 확인**을 켜면 현재 목록에서 식별해 지정한 디스크에만 `모두 허용`의 승인 생략을 적용한다. 조회 중·미조회·실패·식별값이나 대상 불명확은 승인 요청으로 처리한다. 끄면 직접 입력한 경로에 기존 문자열·별칭 판정을 사용할 수 있다. 시스템 디스크로 확인된 대상은 어느 설정에서도 승인한다.
- 허용 목록과 스위치는 셸마다 따로 관리한다. 허용 디스크를 처음 켜도 **디스크 목록 확인**은 기본적으로 꺼져 있다. 허용 디스크를 껐다 켜도 같은 셸에서는 지정 목록과 목록 확인 설정을 유지한다. 접힌 도크의 **시스템 디스크 미확인**은 조회 결과에서 시스템 디스크를 찾지 못했다는 뜻이다. SSH 접속 설정을 고치거나 호스트를 지우면 이전 셸의 허용 목록을 지운다.

### 판정 규칙

명령을 실행하거나 터미널에 입력하는 에이전트 Tool(`terminal_run`, `terminal_send_input`, `exec_command`, `artifact_run`)은 호출마다 명령을 분류해 장치 작업과 그 대상을 찾고 아래 규칙으로 승인을 묻는다.

| 명령 | 일반 | 모두 허용 | 계획 |
|---|---|---|---|
| 장치 작업 없음 (`make`, `nvme list`, `smartctl -a /dev/sda`) | 묻는다 | 묻지 않고 실행 | 실행하지 않음 |
| 시스템 디스크로 확인된 대상의 장치 작업 | 경고와 함께 묻는다 | 경고와 함께 묻는다 | 실행하지 않음 |
| 그 외 장치 작업·판정 불가, 허용 디스크 꺼짐 또는 공유 셸 밖 | 묻는다 | 묻지 않고 실행 | 실행하지 않음 |
| 허용 디스크 켜짐, 모든 대상이 허용 범위에 포함되고 시스템 디스크가 아님 | 묻는다 | 묻지 않고 실행 | 실행하지 않음 |
| 허용 디스크 켜짐, 지정 밖의 장치 또는 대상 불명·판정 불가 | 경고와 함께 묻는다 | 경고와 함께 묻는다 | 실행하지 않음 |
| 다른 호스트로 넘어감 (`ssh host …`, `Enter-PSSession`) | 실행하지 않음 | 실행하지 않음 | 실행하지 않음 |

- 장치 작업은 알려진 장치 제어 도구(`nvme format`, `dd of=/dev/…`, `mkfs`, `fio` 장치 쓰기, `diskpart`, `Clear-Disk`, `Format-Volume` 등)의 호출과, 규칙이 없는 스크립트·프로그램에 장치 경로를 인수로 넘기는 것이다. 조회·도움말·모의 실행은 장치 작업이 아니다.
- 허용 디스크는 에이전트 명령이 그 터미널에서 셸 프롬프트로 정상 종료했다고 확인된 상태에서만 적용한다. 사용자가 터미널을 조작했거나, 시한을 넘긴 명령이 남았거나, 에이전트가 입력을 보낸 뒤에는 다음 에이전트 명령이 정상 종료할 때까지 적용하지 않는다. 그래서 `terminal_send_input`에는 사실상 적용되지 않는다. `exec_command`, 에이전트의 산출물 출력 캡처·새 터미널 실행에도 적용하지 않는다.
- 지정 덕에 묻지 않은 명령은 입력 직전에 지정·사용자 조작·프롬프트 상태를 다시 보고, 그사이 바뀌었으면 입력하지 않는다. 출력이 많아 입력이 나뉘어 늦게 써져도 조각마다 다시 보고, 중간에 멈추면 쓴 부분은 Ctrl-C로 버린다. 지정 해제는 아직 터미널에 써지지 않은 명령에 적용된다. 이미 실행 중인 명령은 멈추지 않는다.
- 다른 호스트로 넘어가는 명령은 묻지 않고 실행하지 않는다. 에이전트에게 그 호스트를 SSH 실행 환경으로 등록해 터미널을 열라고 알린다. 산출물 실행(`artifact_run`)은 예외다: 사용자가 등록한 명령이라 거부하지 않고, 원격 안쪽의 장치 작업은 대상 모름으로 분류한다. 공유 터미널에서 실행하면 원격 셸이 남을 수 있어 실행 직전에 그 터미널의 지정을 지운다. `scp`·`rsync`는 막지 않는다.
- 에이전트가 컨테이너·VM 셸로 들어가는 명령(`docker exec -it c bash`, `wsl`)을 실행하면 실행 직전에 그 터미널의 지정을 지운다. 안쪽의 장치 이름은 바깥 기계의 것이 아니기 때문이다.
- 한 번 허용한 명령을 기억해 다시 묻지 않는 기능은 없다. 승인한 뒤 실행 직전에 다시 판정해, 명령 줄·실행 대상·허용 디스크 설정이 바뀌었으면 실행하지 않는다.
- 그 실행 환경의 디스크 목록이 서버에 있으면 대상이 시스템 디스크인지 본다. 시스템 디스크면 승인 카드의 대상에 `[시스템 디스크]`와 근거를 붙이고, 지정했어도 "모두 허용"에서 묻는다. 명령에 다른 호스트·컨테이너 진입이 섞이면 별칭 대응을 쓰지 않는다(안쪽 장치 이름은 이 목록의 것이 아닐 수 있다).

### Claude 모드와 셸 정책

Claude Code 자체 셸(`Bash`, `PowerShell`)의 명령도 실행 전 훅에서 같은 분류기로 판정한다. Claude 셸은 Studio 서버가 도는 PC의 로컬 환경에서 실행하며 공유 셸의 허용 디스크 설정을 사용하지 않는다. 로컬 디스크 목록이 서버에 있으면 대상이 시스템 디스크일 때 사유에 그 근거를 붙인다.

| 모드 | 자체 셸 | SSD Studio Tool |
|---|---|---|
| 일반 | 위험한 장치 작업은 사유를 붙여 묻는다. 그 밖은 Claude Code 기본 규칙(읽기 전용 명령은 묻지 않고, 그 밖은 묻는다) | 매번 묻는다 |
| 모두 허용 | 시스템 디스크로 확인된 장치 작업만 묻는다 | 위 판정 규칙의 "모두 허용" 열 |
| 계획 | 위험한 장치 작업은 실행하지 않는다. 그 밖은 Claude Code 계획 모드 규칙(읽기 전용 호출은 실행) | 조회 Tool(`terminal_list`, `terminal_read`, `artifact_list`)만 실행 |

- 세 모드 모두 다른 호스트로 넘어가는 셸 명령은 거부한다. 정책 검사가 실패하거나 시간(10초)을 넘기면 실행하지 않는다. 정책이 켜져 있어 Claude의 `Monitor` 도구는 쓸 수 없다(백그라운드 실행은 `Bash`로 한다).
- Local LLM·OpenAI 호환 Provider는 "일반", "모두 허용", "계획"을 제공한다. 계획 모드에서는 `terminal_list`, `terminal_read`, `artifact_list`, Workspace 파일 읽기 Tool과 질문·계획·할 일 도구만 쓴다. 계획을 승인하면 "일반"이나 "모두 허용"을 골라 이어 간다(두 Provider 종류 모두 같다). Claude Code CLI 프로세스는 서버 환경 변수를 상속한다.
- 질문·계획 카드는 별도 제한 시간 없이 답을 기다리지만, 기다리는 시간도 작업 한도(30분)에 들어간다. 30분을 넘기면 작업이 끝나고 카드는 닫힌다.

### 한계

- 장치 대응과 시스템 디스크 판별은 마지막으로 조회한 디스크 목록으로 한다. 조회 뒤에 장치를 다시 꽂아 다른 장치가 지정한 이름을 얻으면, 다시 조회할 때까지 지정은 그 장치를 가리킨다. 일련번호·WWN이 없는 장치는 바뀜을 알 수 없다.
- 디스크 목록 조회에 한 번도 성공하지 못했으면(조회 전, SSH 인증 실패, lsblk 없음) **시스템 디스크를 판별하지 못한다.** 허용 디스크가 꺼진 `모두 허용`에서는 이때 시스템 디스크 쓰기도 승인 없이 실행될 수 있다. 허용 디스크와 목록 확인을 모두 켜면 승인을 요청한다. 목록 확인을 끈 상태에서는 문자열로만 일치하는 허용 경로에 대해 승인을 생략할 수 있다. 성공한 뒤 새로고침이 실패하면 시스템 디스크 판별은 마지막 성공 목록으로 계속 하고, 다른 이름의 대응은 다음 성공까지 하지 않는다.
- 대응하지 않는 이름이 있다: diskpart `volume:N`, `\\.\HarddiskVolumeN`, `/dev/sgN`. 이런 대상은 문자열이 같을 때만 지정에 포함되고 시스템 디스크로 알아보지 못한다. NVMe 문자 장치 `/dev/ngXnY`는 문자열 규칙으로만 지정에 포함되고, 시스템 디스크 판별에서는 `/dev/nvmeXnY`로 본다(multipath로 번호가 어긋난 PC에서는 후보 중 하나라도 시스템이면 시스템으로 본다).
- 시스템 디스크 기준이 좁다. Linux는 `/`, `/boot`, `/boot/efi`, `/efi`, 스왑만 보고(`/var` 같은 다른 마운트, ZFS 루트는 보지 않음), Windows는 부팅·시스템 디스크만 본다(페이지 파일만 있는 디스크는 보지 않음).
- 사용자가 터미널에 직접 입력해 들어간 호스트·컨테이너는 알 수 없다. 사용자가 조작한 뒤에는 지정을 적용하지 않지만, 에이전트 명령이 그 안에서 한 번 정상 종료하면 다시 적용한다.
- `ssh`·`sshpass`·`autossh`·`gcloud compute ssh` 밖의 원격 진입(`az ssh vm`, `aws ssm start-session`, 안에서 `ssh`를 부르는 스크립트)은 막지 않는다.
- NVMe 네이티브 multipath에서는 컨트롤러(`/dev/nvme1`)와 네임스페이스 번호가 어긋날 수 있다. 디스크 목록이 있으면 sysfs로 대응을 교정하지만, 목록이 없으면 컨트롤러 지정이 틀린 장치를 포함할 수 있다. 그런 PC에서 목록을 쓸 수 없으면 네임스페이스 단위로 지정한다.
- 범위 밖 꼴이 있다([docs/safety-must-catch.md](docs/safety-must-catch.md) C절): 출처 모를 변수로의 일반 쓰기(`cat img > $DEV`), 문자열 실행(`bash <(…)`), 장치를 인수로 받지 않는 스크립트·실행 파일 내부, 인터프리터 안의 장치 열기, 대화형 프로그램에 보내는 입력, 함수·별칭을 거친 실행, 목록에 없는 벤더 도구. 이런 명령은 묻지 않을 수 있다.
- 규칙이 없는 읽기 도구에 장치 경로를 넘겨도 장치 작업으로 분류한다(`idctl /dev/nvme0`, `tune2fs -l /dev/sdb1`).
- 사용자가 터미널에 직접 입력하는 명령은 검사하지 않는다. 묻기만 할 뿐 장치 접근을 운영체제 권한으로 막지 않는다.
- 말뭉치 측정(2026-12-19): 장치를 바꾸지 않는 일상 명령 527개 중 1개를 장치 작업으로 판정했다. 장치를 바꾸는 명령 92개 중 84개를 잡았고, 나머지 8개는 사용자 결정으로 묻지 않는 꼴(`hdparm -W0`, `fstrim`, sysfs 재검색 등)이다. 승인 목록의 행을 보고 쓴 블라인드 세트 396건은 모두 기대와 일치한다. 두 측정 모두 실제 사용에서의 정확도를 보장하지 않는다.
- 부트스트랩 토큰은 서버가 실행되는 동안 재사용할 수 있다. 콘솔 출력이나 브라우저 방문 기록을 볼 수 있는 사람은 접속할 수 있다.

## 알려진 제약

- 에이전트 명령은 exit code를 얻기 위해 표식으로 감싸 입력하므로, 감싼 명령 줄(`printf '__SDS_…'; eval …`)이 터미널에 그대로 보인다. 셸 통합으로 대체할 계획이다.
- 터미널 안에서 다른 대화형 프로그램(수동으로 실행한 `ssh`, REPL)이 떠 있으면 에이전트 명령의 표식 문법이 맞지 않아 시간 초과로 끝난다.
- 에이전트 명령이 시간 초과되면 명령은 계속 실행되고, 끝나거나 사용자가 개입할 때까지 그 터미널에서 새 에이전트 명령은 거부된다.
- 사용자가 3초 넘게 방치한 미완성 입력 줄은 에이전트 명령 실행 전에 지워진다.
- ConPTY 특성상 패널 폭을 바꾸면 화면이 다시 배치되어 이전 줄이 흐트러질 수 있다.
- CMD 대화형 터미널은 시스템 코드페이지(한국어 Windows는 949)를 쓴다. UTF-8 출력 스크립트는 `chcp 65001` 후 실행한다.
- 기본 OpenSSH 탭의 비밀번호 인증은 그 탭 안에서만 유효하다. 비대화형 명령과 파일 전송에는 공유 로그인 또는 비대화형 키 인증이 필요하다.
- 실행 파일 탭은 명령이 끝나면 프로세스가 끝난 탭으로 남는다. 같은 탭에서 이어서 입력하거나 다시 실행할 수 없고, "다시 실행"은 새 탭을 연다. 실행할 때 인수를 바꾸는 입력란은 없다.
- PowerShell 5.1은 네이티브 프로그램에 큰따옴표가 든 인수나 빈 문자열 인수를 정확히 전달하지 못한다. CMD 산출물은 인수에 큰따옴표를 쓸 수 없다.
- Claude Provider는 Workspace의 `CLAUDE.md`와 프로젝트 설정을 읽지 않는다.
- 터미널 세션은 서버 프로세스에 있다. 서버를 종료하면 모두 종료된다.
- 프론트엔드가 agent-loom의 chat-ui를 소스로 참조하므로 agent-loom `frontend/`에 `npm install`이 되어 있어야 빌드된다.
