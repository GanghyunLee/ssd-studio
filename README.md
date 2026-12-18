# SSD Studio

SSD 소프트웨어 개발, 빌드, 테스트를 한 화면에서 하는 스토리지 도메인 에이전트 작업 환경이다.
[agent-loom](../agent-loom)을 Python 패키지와 React UI로 재사용한다.

![메인 화면](docs/images/main.png)

**현재 단계: MVP.** 프로젝트·Worktree 관리, 공유 터미널(PowerShell, CMD, Git Bash, WSL2, SSH), CLI 산출물 실행, 에이전트 연동이 동작한다.
SSD 동결건조, QEMU 가상 머신, `sds` CLI, Codex Provider는 **구현되지 않았다.** 계획은 [docs/roadmap.md](docs/roadmap.md)에 있다.

## 요구 사항

- Windows 10/11 (개발과 검증을 Windows에서 했다. Linux 호스트용 코드는 있으나 실제 Linux에서 실행해 보지 않았다)
- [uv](https://docs.astral.sh/uv/) (Python 3.12는 uv가 설치한다)
- Node.js 22.12 이상
- Git
- 선택: WSL2 배포판, OpenSSH 클라이언트(`ssh`), Git for Windows(Git Bash)
- 에이전트: Claude Code CLI 로그인(`claude auth login`) 또는 Local LLM / OpenAI 호환 API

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

실행하면 브라우저가 열린다. 콘솔에 출력되는 `http://127.0.0.1:<port>/_studio/bootstrap/<token>` 주소로 접속해야 세션이 만들어진다. 서버를 다시 시작하면 새 주소로 다시 접속한다.

| 옵션 | 설명 |
|---|---|
| `--port PORT` | 포트. 기본 8765, 지정하지 않으면 사용 중일 때 빈 포트를 쓴다 |
| `--no-browser` | 브라우저를 열지 않는다 |
| `--data-dir DIR` | 데이터 디렉터리. 기본 `%LOCALAPPDATA%\SSDStudio` (`SSD_STUDIO_HOME`으로도 지정) |
| `--dev` | Vite 개발 서버(5173) origin 허용 |

### 개발 모드

```powershell
uv run ssd-studio --dev --no-browser     # 콘솔에 5173 포트 주소가 출력된다
npm --prefix frontend run dev            # 다른 터미널에서
```

## Provider 설정

`<데이터 디렉터리>\providers.yaml`이 첫 실행 때 만들어진다. 저장하면 다음 요청부터 반영된다. 설정 화면의 Provider 탭에 파일 경로와 상태가 표시된다.

```yaml
providers:
  - id: claude
    kind: claude            # Claude Code CLI. 구독 로그인 사용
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

| Provider | 시스템 프롬프트 | 권한 모드 | Tool |
|---|---|---|---|
| Claude | Claude Code 기본 프롬프트 + SSD Studio 지시 추가 | 일반, 계획 | Claude Code 내장 Tool + SSD Studio Tool |
| Local / OpenAI 호환 | agent-loom 기본 Agent Prompt + SSD Studio 지시 | 일반, 모두 허용 | SSD Studio Tool + Workspace 파일 Tool |

## 기능 확인 방법

| 항목 | 방법 |
|---|---|
| 프로젝트 등록·전환 | 좌측 "프로젝트"의 + 버튼에 폴더 경로 입력. Git 저장소면 Worktree가 하위에 표시된다. Worktree 추가·제거는 프로젝트 메뉴에서 한다 |
| 로컬 터미널 | 중앙 탭의 + 메뉴에서 PowerShell, CMD, Git Bash, WSL 선택. 셸은 활성 Workspace 폴더에서 시작한다 |
| SSH | 설정 → SSH 호스트에서 등록(또는 `~/.ssh/config`에서 가져오기) 후 + 메뉴에서 선택. 비밀번호는 터미널에 직접 입력한다 |
| CLI 산출물 | 하단 "실행 파일"에서 경로와 실행 환경을 등록. "터미널에서 실행" 또는 "결과 캡처"(exit code, stdout, stderr 분리) |
| Provider·모델 선택 | 우측 에이전트 패널 상단에서 Provider, 입력창에서 모델과 권한 모드 선택 |
| 에이전트 대화·Tool | 메시지를 보낸다. Tool 실행은 승인 카드로 묻는다. 대화 기록은 헤더의 기록 버튼 |
| 공유 터미널 | 에이전트에게 "지금 열린 터미널에서 `<명령>` 실행해 줘"라고 요청. 승인하면 해당 터미널에 명령이 보이고 "에이전트 실행 중" 배너가 뜬다. [제어권 가져오기]로 중단할 수 있다 |

![에이전트가 공유 터미널에서 실행 중](docs/images/agent-running.png)

## 테스트

```powershell
uv run pytest                      # 1009 passed, 3 skipped
uv run ruff check .
uv run ruff format --check .
uv run pyright
npm --prefix frontend run typecheck
npm --prefix frontend test         # 146 passed
```

건너뛴 3건은 Windows에 없는 네이티브 bash 환경 테스트다. 터미널 테스트는 실제 PowerShell, CMD, Git Bash, WSL을 띄우므로 해당 셸이 없으면 건너뛴다.

### 검증한 범위

| 범위 | 방법 |
|---|---|
| PowerShell 5.1, CMD, Git Bash, WSL(Ubuntu) 터미널 | 실제 ConPTY 자동 테스트 + 브라우저에서 수동 확인 |
| 에이전트 명령의 exit code 수집, 입력 중재, 제어권 회수 | 자동 테스트 |
| SSH 대화형 터미널, 에이전트 명령, 비대화형 실행 | 테스트가 띄우는 루프백 SSH 서버(asyncssh, 키 인증) 대상 자동 테스트 |
| Claude Provider 대화, Tool 승인, 공유 터미널 실행 | 실제 Claude 호출로 브라우저에서 확인 |
| 인증(쿠키, Host, Origin) | 자동 테스트 + 실제 서버에 요청 |

### 검증하지 못한 범위

- 실제 원격 sshd 접속: 비밀번호·패스프레이즈 프롬프트, 처음 보는 호스트 키 확인, 원격 PTY 동작
- Local LLM, OpenAI 호환 Provider의 실제 모델 호출 (구성과 Tool 경로는 Mock LLM으로 테스트)
- Claude API 키 인증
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

- 서버는 `127.0.0.1`에만 바인딩하고 모든 HTTP·WebSocket 요청에서 세션 쿠키, Host, Origin을 검사한다.
- 명령을 실행하는 에이전트 Tool은 일반 모드에서 항상 승인을 묻는다.
- 저장 장치에 파괴적일 수 있는 명령(`nvme format`, `sanitize`, `dd of=/dev/…`, `mkfs`, `fio` 장치 쓰기, `diskpart`, `Format-Volume` 등)은 "모두 허용" 모드에서도 승인을 묻는다.
- Provider API 키 환경 변수는 터미널과 실행 프로세스에 상속되지 않는다.

한계는 다음과 같다. **이 정책은 안전을 보장하지 않는다.**

- 명령 분류기는 패턴 기반 휴리스틱이다. 스크립트 파일 내부, 별칭, 다른 실행 파일을 통한 장치 접근은 탐지하지 못한다. `git commit -m mkfs` 같은 오탐도 있다. 내려받은 스크립트를 바로 실행하는 명령(`curl … | sh`)은 내용을 알 수 없지만 파괴적으로 분류하지 않는다. 반대로 판정할 수 없는 명령(10,000자 초과, 깊은 중첩, 치환으로 만든 쓰기 대상)은 파괴적으로 보고 승인을 요청한다.
- 사용자가 터미널에 직접 입력하는 명령은 검사하지 않는다.
- Claude Code 내장 Bash/PowerShell Tool은 분류기를 거치지 않는다. 그래서 Claude Provider는 "모두 허용" 모드를 제공하지 않는다. 또 Claude Code CLI 프로세스는 서버 환경 변수를 상속한다.
- 장치 식별 기반 보호(OS 디스크, 보호 장치 등록, 장치별 잠금)는 구현되지 않았다.
- 부트스트랩 토큰은 서버가 실행되는 동안 재사용할 수 있다. 콘솔 출력이나 브라우저 방문 기록을 볼 수 있는 사람은 접속할 수 있다.

## 알려진 제약

- 에이전트 명령은 exit code를 얻기 위해 표식으로 감싸 입력하므로, 감싼 명령 줄(`printf '__SDS_…'; eval …`)이 터미널에 그대로 보인다. 셸 통합으로 대체할 계획이다.
- 터미널 안에서 다른 대화형 프로그램(수동으로 실행한 `ssh`, REPL)이 떠 있으면 에이전트 명령의 표식 문법이 맞지 않아 시간 초과로 끝난다.
- 에이전트 명령이 시간 초과되면 명령은 계속 실행되고, 끝나거나 사용자가 개입할 때까지 그 터미널에서 새 에이전트 명령은 거부된다.
- 사용자가 3초 넘게 방치한 미완성 입력 줄은 에이전트 명령 실행 전에 지워진다.
- ConPTY 특성상 패널 폭을 바꾸면 화면이 다시 배치되어 이전 줄이 흐트러질 수 있다.
- CMD 대화형 터미널은 시스템 코드페이지(한국어 Windows는 949)를 쓴다. UTF-8 출력 스크립트는 `chcp 65001` 후 실행한다.
- SSH 비대화형 실행("결과 캡처", `exec_command`)은 키 인증 호스트에서만 동작한다. 산출물을 원격 호스트로 복사하는 배포 기능은 없다.
- PowerShell 5.1은 네이티브 프로그램에 큰따옴표가 든 인수나 빈 문자열 인수를 정확히 전달하지 못한다. CMD 산출물은 인수에 큰따옴표를 쓸 수 없다.
- Claude Provider는 Workspace의 `CLAUDE.md`와 프로젝트 설정을 읽지 않는다.
- 터미널 세션은 서버 프로세스에 있다. 서버를 종료하면 모두 종료된다.
- 프론트엔드가 agent-loom의 chat-ui를 소스로 참조하므로 agent-loom `frontend/`에 `npm install`이 되어 있어야 빌드된다.
