# SSD Studio 아키텍처와 모듈 계약

인터페이스를 바꾸기 전에 이 문서와 해당 주제의 계약을 먼저 고친다. 아래 주제별 문서도 이 계약의 일부다.
코드와 테스트에서 참조하는 절 번호는 그대로 유지한다.

## 계약 찾기

- [Dev Studio](#dev-studio) · [§3 구조와 서비스 계층](#3-ssd-studio-구조) · [§4 HTTP와 WebSocket](#4-httpws-계약) · [§11 화면 전환과 제스처](#11-studio-전환)
- [§1–2 agent-loom 의존성과 chat-ui 확장](architecture-loom.md)
- [§5–5.4 터미널, 명령 실행, 디스크 목록](architecture-terminal.md)
- [§5.5 QEMU, 직접 할당, SSD 동결건조](architecture-vm.md)
- [§6 Provider, 대화, 도구, 위임, Local LLM](architecture-agent.md)
- [§7 승인 정책, 장치 판정, 입력 중재와 한계](architecture-safety.md)
- [§9 산출물, Worktree 검토, 파일 편집과 배포](architecture-workspace.md)
- [§10 Windows 실행 파일, 업데이트와 폴더 선택](architecture-distribution.md)
- [§11 Git Studio](architecture-git.md)
- [§11.0 Excel·DB 공통 데이터 계획](architecture-data.md)
- [§11.1–11.10 Excel 범위, 결과와 문서 변경](architecture-excel.md)
- [§12 DB 소스, 조회, 실행 계획과 내보내기](architecture-db.md)

사용 방법은 [README](../README.md), [Excel 안내](excel-studio.md), [DB 안내](db-studio.md)를 참고한다.
[로드맵](roadmap.md)에 향후 계획을, [안전 정책 검증 기준](safety-must-catch.md)에 판정 사례를 둔다.

## Dev Studio

두 Hub는 공유 터미널의 입력 기록(`TerminalInputs`)을 함께 쓴다. Dev에서는 기존 시스템 디스크 캐시와 명시적인 원시 장치·볼륨 파괴 명령을 기준으로 강제 승인하며, 디스크를 새로 조회하지 않는다. 도구별 쓰기 규칙 없이 인수만으로 분류한 작업(`DeviceOp.argument_only: bool = False` 값이 참)과 일반 SSH 호출만으로는 강제 승인을 요구하지 않는다.

- Dev의 작업 루트는 선택한 Workspace다. Runtime Context는 Workspace 경로와 브랜치를 우선 표시하고 등록 프로젝트의 원본 절대 경로는 별도로 넣지 않는다. Dev의 로컬 `exec_command`에서 생략한 cwd와 상대 cwd 모두 이 루트를 기준으로 한다. 파일 도구의 기존 루트 제한은 유지한다.
- Dev의 기본 실행 환경은 같은 Workspace에서 사용자가 보고 있는 유효한 실행 중 셸의 환경이다. 로컬·WSL 터미널은 시작 경로가 Workspace나 그 하위 폴더로 지정된 경우에만 기본 대상으로 삼는다. 유효한 터미널이 없으면 사용 가능한 첫 로컬 셸을 선택하며 다른 환경으로 자동 전환하지 않는다. 기본 Context와 `terminal_list`에는 그 환경만 표시한다. 다른 환경을 지정한 요청에 한해 `terminal_list(include_other_environments=true)`로 전체 환경과 공유 터미널을 조회할 수 있다. 파일 루트는 실행 환경에 따라 바뀌지 않는다.
- 이 기본값은 모델에 제공하는 안내다. 대상 전환 자체로 별도 승인을 요구하지 않는다. 기존 도구 권한과 위험 명령 승인 정책은 유지한다.
- Dev 대화와 메모리는 [데이터 디렉터리](#32-service-api)의 각 저장소 아래 `dev-<workspace_id>`에 둔다.
- [공유 화면과 탭 전환](#11-studio-전환)을 따르며 VM·디스크 UI와 관련 조작, 환경 그룹은 노출하지 않는다.
- Dev의 대화는 SSD와 동일한 URL 구조를 별도 `/dev-agent` 아래 제공한다. 별도 AgentHub와 세션·메모리·화면 상태로 대화를 분리한다. `WorkspaceScope.dev`는 서버에서 고정한다. 공용 영어 개발 지시와 위임 선호, 프로젝트 지시를 유지하고 제품별 지시·도구·컨텍스트(디스크, VM, DB, Excel)는 넣지 않는다. 일반 개발용 파일·셸·위임 도구를 제공한다.
- Dev의 호스트 셸 도구와 일반·모두 허용 모드의 Claude 자체 셸은 일상적인 개발 명령·불명확한 장치 판정만으로 강제 승인을 요구하지 않는다. 명확한 시스템 디스크 변경에는 모두 허용에서도 승인을 요구한다. SDK 자체 제약과 공유 터미널 입력 무결성 검사는 유지한다. 임의 코드나 SDK 내부 실행까지 가로채는 격리 경계는 아니다.
- [Edge 새 창과 주소 제안](architecture-workspace.md#98-dev-studio의-microsoft-edge-새-창)은 Windows에서 지원한다. 브라우저 자동화에는 프로젝트의 테스트 도구와 셸을 사용한다.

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
sds CLI ────────REST──┼─> api/ ──> services/ ──> terminal/, git, subprocess
Agent Tool ───────────┘            (StudioServices)
```

- **Service API(`services/`)가 유일한 기능 구현부다.** REST 라우터와 Agent Tool은 얇은 어댑터다.
- `api/studio.py`는 Workspace 파일·Git·변경분 검토(`api/workspace.py`), SSD 프로파일(`api/profiles.py`)과 VM(`api/vms.py`) 라우터를 같은 인증 범위에 포함한다. 요청 검증 기본형과 연결 종료·작업 취소 처리는 `api/common.py`에서 공유한다.
- 프런트엔드의 `api/studio.ts`는 공통 HTTP 클라이언트로 `api/db.ts`와 `api/excel.ts`의 요청을 구성한다. 화면은 기존 `StudioApi`와 같은 타입 경로를 사용한다.
- 부트스트랩과 에이전트 프롬프트는 `models.Features`의 기능 플래그를 함께 사용한다.
- `services/`, `terminal/`, `safety/`는 `agent_*` 패키지와 FastAPI를 import하지 않는다. 터미널·장치·VM 기능이 특정 LLM/Agent SDK에 묶이지 않게 하기 위함이다. 테스트로 강제한다.
- `sds` CLI는 현재 서버의 터미널 세션과 프로젝트·환경·디스크 목록을 조회한다(4.1).

프런트엔드의 공유 상태와 요청 처리

- 파일 트리는 행마다 네이티브 이벤트 리스너를 등록하지 않고 React 이벤트로 포인터와 키보드 메뉴를 연다. 경로 작업은 열린 메뉴에서만 구성한다.
- 설정의 실행 환경·SSH 호스트·Provider·실행 파일 목록은 최초 로딩과 새로고침 오류 표시를 공유한다.
- `CatalogProvider`의 실행 환경과 에이전트 제공자 목록은 각각 구독한다. `EventsProvider`는 이벤트 구독과 소켓 연결 상태를 분리하며 첫 연결과 재연결에서 목록을 다시 동기화한다.
- `TerminalDiskDock`이 활성 셸의 디스크 목록과 허용 설정을 관리한다. 목록 버전과 수동 새로고침 중의 선택 잠금은 서버의 `machine_of` 단위로 공유한다. 로컬 셸끼리는 공유하고 WSL과 SSH는 각각 환경 ID로 구분한다. 터미널과 PC 대시보드는 같은 연결에서 겹친 조회 중 더 높은 서버 버전을 우선한다. 재연결 후에는 버전을 새로 비교한다. 터미널에서 진행 중이던 수동 조회는 해당 PC를 표시할 때 `refresh=true`로 서버의 검사 결과를 다시 기다린 후 선택을 허용한다.
- 수동 조회의 응답을 받지 못하면 일반 캐시 응답으로 목록 선택을 다시 열지 않는다. 사용자 SSH 조회가 끝나면 서버에 저장된 결과만 읽고 비대화형 검사를 추가로 시작하지 않는다.
- VM 대상별 상태 조회와 변경 작업의 순서는 `useVmStatus`가 관리한다. 장치와 SSD 프로파일 연결 창은 선택을 변경하거나 시작에 실패하면 이전 확인을 취소한다.
- DB·Excel의 `StudioAgentPanel`은 헤더와 미연결 상태를 표시한다. 입력 초안은 `StudioDraftProvider`가 Workspace와 소스 또는 통합 문서 단위로 관리하고 `AgentChat`만 구독한다.
- 프로젝트 등록과 DB 내보내기는 `useFolderPicker`로 Windows 폴더 선택 요청을 관리한다. 화면이 닫히면 요청을 취소하고 뒤늦은 응답은 무시한다.
- `state/startRead.ts`는 `useResource`, 터미널 목록, Git과 변경분 조회에서 effect가 즉시 정리되면 호출을 생략하고, 진행 중인 조회는 취소하고 늦은 응답을 무시한다. Git 캐시가 소유하는 조회는 구독만 해제한다.
- DB 범위 선택과 검색 목록은 같은 테이블 펼침 버튼을 쓴다. Oracle 범위의 편집 상태는 소유자별 집합으로 두고 저장 시 기존 배열 형식으로 변환한다.
- Excel 탐색기는 검증한 헤더의 열 이름과 주소를 검색과 선택 목록에서 함께 사용한다.

### 3.2 Service API

`StudioServices` 컨테이너가 아래 서비스를 묶는다.

| 서비스 | 책임 |
|---|---|
| `StateStore` | `studio.json` 원자적 읽기/쓰기. `snapshot()`은 전체 상태를 복사한다. 서비스별 조회는 잠금 안에서 필요한 항목만 깊은 복사한다. 프로젝트·SSH 호스트·산출물 단건 조회는 일치한 항목만 복사한다. DB 소스와 복원 탭은 `db_catalog()`로 같은 시점에 읽는다. 변경은 `update()`로만 저장한다. |
| `ProjectService` | 프로젝트 등록/해제/이름 변경, Workspace(루트+Git Worktree) 조회, 파일·산출물용 `find_workspace(project_id, workspace_id)` 단건 조회(하위 폴더 매핑을 다시 확인하고 현재 목록에 일치하는 ID가 없으면 None), Worktree 추가/제거 |
| `WorkspaceFilesService` | 등록된 Workspace의 디렉터리 목록과 UTF-8 텍스트 파일 읽기·저장 (9.9) |
| `EnvironmentService` | 실행 환경 탐지(PowerShell, CMD, Git Bash, WSL 배포판, SSH 호스트), SSH 호스트 CRUD |
| `TerminalService` | 터미널 세션 생성/조회/종료, 출력 버퍼, 입력 중재, 공유 명령 실행, 터미널별 허용 디스크 지정 |
| `VmService` | Linux·Windows 실행 대상, 임시 이미지·영구 VM·ISO 관리, QEMU 전원 제어 및 시리얼·그래픽 연결(5.5) |
| `ProfileService` | 사용자 공용 SSD 프로파일과 출처·버전 관리, 정적 재생 검사 및 실행별 QEMU 규칙 생성(5.5.6) |
| `ExecService` | 비대화형 명령 실행. stdout/stderr/exit code 분리 수집 |
| `DiskService` | 실행 환경별 디스크 목록 조회(읽기 전용)·캐시, 허용 디스크 지정의 장치 식별 기록과 장치 바뀜 확인(5.4, 7.4) |
| `ArtifactService` | 프로젝트별 CLI 산출물 등록, 명령 줄 생성, 사용자 실행(새 산출물 터미널, 9.3) |
| `DeploymentService` | [산출물 복사 후 실행](architecture-workspace.md#910-복사-후-실행) |
| `EventBus` | 상태 변경 알림(`projects_changed`, `terminals_changed`, …) |

컨테이너 밖에서 실행하는 [Windows 폴더 선택 창](architecture-distribution.md#폴더-선택-창)은 `services/dialogs.py`의 `pick_folder`를 사용한다.

데이터 디렉터리: Windows `%LOCALAPPDATA%\SSDStudio`, 그 외 `~/.local/share/ssd-studio`. `SSD_STUDIO_HOME`으로 재정의한다. POSIX에서는 0700으로 만들고, 이미 있으면 그룹·기타 권한을 뺀다. Windows는 상속 ACL을 그대로 쓴다.

```
<data>/studio.json                         프로젝트, SSH 호스트, 산출물, 검토 코멘트, DB 데이터 소스
<data>/ssd-profiles.sqlite3                SSD 관리 명령 프로파일과 수집 응답
<data>/providers.yaml                      Provider 설정 (사용자 편집)
<data>/local-llms/<id>.yaml                설정 화면에서 추가한 Local LLM (agent-loom Local LLM YAML, 6)
<data>/memory/<workspace_id>/LOCAL_MEMORY.md   Local LLM의 Workspace 메모리 (6.6)
<data>/sessions/<workspace_id>/<provider_id>.sqlite3   대화 기록
```

### 3.3 도메인 모델

```
Project     { id, name, path, is_git, exists }
Workspace   { id, project_id, path, kind: "root"|"worktree", branch, head, is_main, locked, prunable, checkout_available: boolean|null, checkout_root_id: string|null, path_revision: number }
            id = sha1(정규화한 절대 경로)[:12]. 저장하지 않고 `git worktree list --porcelain`에서 유도
Environment { id, kind, label, location, detail, available, connection_version? }
            connection_version: SSH 접속 설정의 지문. 표시 이름은 제외한다. 다른 환경에서는 null이다.
            kind: "powershell"|"cmd"|"gitbash"|"wsl"|"ssh"|"bash"   (향후 "qemu")
            location: "local"|"wsl"|"remote"                         (향후 "vm")
            id 예: "powershell", "cmd", "gitbash", "wsl:Ubuntu", "ssh:<host_id>"
SshHost     { id, name, host, port, user, identity_file?, shared_login?: boolean, remote_shell: "posix"|"powershell"|"cmd" }
Terminal    { id, title, environment: Environment, workspace_id?, cwd?, status: "running"|"exited",
              exit_code?, created_at, controller: "none"|"user"|"agent", agent_command?,
              test_devices: string[], test_devices_version: int, require_disk_inventory: bool, disk_allowlist_enabled: bool (7.4),
              artifact_id?, command?, shell_command?, artifact_run?, artifact_rerun?, artifact_ready,
              state_version: int }
            artifact_id가 있으면 전용 산출물 터미널이다(9.3). shell_command는 5.2의 추적 상태다.
Artifact    { id, project_id, name, kind: "program"|"command", path?, command?, environment_id,
              args, cwd?, description? }
            kind "program": path(+ args). kind "command": command(실행 환경 셸 문법의 명령 줄).
            기본 "program" (9.1)
ExecResult  { exit_code, stdout, stderr, duration_ms, timed_out, truncated }
DiskInventory { environment_id, machine, platform: "linux"|"windows"|null, version: int,
              fetched_at?, disks: Disk[], stacked: StackedDevice[], warnings: string[],
              error?, note?, last_good?: DiskInventory, previous_success?: DiskInventory } (5.4)
            machine: 목록을 공유하는 단위. "local"(Studio 서버 기계. Windows의 PowerShell·CMD·Git
            Bash가 공유), "wsl:<배포판>", "ssh:<host_id>". version: machine별로 조회할 때마다 오른다
            (서버 시작 시 0, 첫 조회가 1). error가 있으면 disks·stacked는 비어 있고, 그 machine에서
            앞서 성공한 조회가 있으면 last_good이 그 목록이다(그 last_good은 비어 있다)
Disk        { path, number?, model?, serial?, wwn?, size?, bus?, by_id: string[], aliases: string[],
              gitbash_path?, partitions: DiskPartition[], nvme?: NvmeInfo,
              system: bool, system_reasons: string[] }
            path: Linux "/dev/<kname>", Windows "\\.\PhysicalDriveN"(number가 N). wwn: Linux WWN·
            EUI·NGUID, Windows UniqueId. bus: lsblk TRAN, Windows BusType. aliases: by-id 밖의 다른
            이름(by-path, /dev/<vg>/<lv> 등 이 디스크를 가리키는 링크, Windows "disk:N").
            gitbash_path: Windows에서 Git Bash(Cygwin)가 쓰는 /dev/sdX
DiskPartition { path, number?, size?, fstype?, mountpoints: string[], drive_letter?, aliases: string[],
              gitbash_path? }
            Windows path는 "disk:N:pM"(표시·내부 키), drive_letter는 "E:"
NvmeInfo    { subsystem?, subsysnqn?, controllers: NvmeController[] }
NvmeController { path, model?, serial?, firmware?, transport? }   path: "/dev/nvmeK"
StackedDevice { path, kname_path, type, parents: string[], aliases: string[], mountpoints: string[] }
            Linux dm·md 장치(LVM, dm-crypt, md RAID, dm-multipath). path "/dev/mapper/vg-root",
            kname_path "/dev/dm-0", parents는 바로 아래 장치의 "/dev/<kname>"
```

`location`은 UI와 에이전트 Context 모두에서 실행 대상을 구분하는 기준이다.

### 3.4 프로젝트 트리

- Dev·SSD Studio에서 실행 중이거나 응답을 기다리는 대화마다 Workspace 행에 Provider 아이콘 버튼을 하나씩 표시한다. 프로젝트를 접으면 그 프로젝트의 버튼을 프로젝트 행에 모은다. 버튼의 툴팁과 접근성 이름에는 Studio, 프로젝트, Workspace, Provider, 요청 제목과 상태를 표시한다. 같은 이름의 프로젝트는 경로로 구분한다. 프로젝트 트리와 모델 설정의 작업 상태는 프로젝트 ID와 Workspace ID를 함께 비교한다.
- 같은 탭에서 화면을 새로고침할 때 Dev·SSD별로 실행 중이던 Codex 대화 키와 세션 ID를 sessionStorage에서 읽는다. 저장된 세션이 일치하고 원래 프로젝트와 Workspace를 확인한 패널만 다시 열어 서버에 실행 상태를 확인한다. 현재 선택은 유지하고, 복원 중인 대화는 유휴 패널 정리에서 제외한다.
- 아이콘을 누르면 해당 Studio와 Workspace를 선택하고 오른쪽 에이전트 탭을 펼쳐 기존 대화를 연다. 같은 Provider의 여러 대화와 새 워크트리로 이동 중인 대화도 헤더 작업 메뉴와 같은 대화 키로 구분한다.
- 프로젝트와 Workspace를 우클릭하면 행의 `…` 버튼과 같은 작업 메뉴가 포인터 위치에 열린다.
- `경로 복사`는 해당 행의 `Project.path` 또는 `Workspace.path`를 브라우저 클립보드에 그대로 쓰고, 성공 또는 실패를 알림으로 표시한다.

## 4. HTTP/WS 계약

모든 경로는 같은 origin이다. JSON 필드는 snake_case.

### 4.1 인증

- 서버는 `127.0.0.1`에만 바인딩한다.
- 실행 시 임의 토큰을 만들고 `http://127.0.0.1:<port>/_studio/bootstrap/<token>`을 연다. 이 경로가 `HttpOnly; SameSite=Strict` 세션 쿠키를 설정하고 `/`로 리다이렉트한다. 다른 출처(`Sec-Fetch-Site`가 `cross-site` 등)에서 들어오면 303 대신 `/`로 이동하는 HTML을 돌려준다. 리다이렉트 체인이 cross-site로 남으면 `/`에 Strict 쿠키가 실리지 않기 때문이다.
- 브라우저 열기:
  - Windows: URL을 그대로 `webbrowser.open`(ShellExecute)에 넘긴다. URL은 브라우저 명령줄에 남지만 다른 사용자의 프로세스 명령줄은 관리자만 읽을 수 있다.
  - POSIX: ps나 `/proc/<pid>/cmdline`으로 다른 사용자가 볼 수 없게 URL을 인수로 넘기지 않는다. 0700 임시 디렉터리에 0600 HTML 파일을 만들어 그 `file://` 경로만 넘기고, 그 파일이 부트스트랩 주소로 이동시킨다. 파일은 120초 뒤나 종료 시 지운다.
- Windows 내장 창은 데이터 디렉터리의 전용 WebView2 프로필(`webview2/`)에서 같은 부트스트랩을 수행한다. 레이아웃과 선택 등 로컬 UI 설정은 이 프로필에 저장한다. 내장 창에 전달하는 부트스트랩 토큰은 첫 사용 즉시 무효화하고 주소를 콘솔·접속 로그·오류에 표시하지 않는다. 브라우저 대체 경로는 별도의 기존 브라우저 부트스트랩 주소를 사용한다. 최상위 탐색은 Studio origin으로 제한하고, Python 브리지와 WebView2의 웹 메시지 및 호스트 객체를 비활성화한다.
- `/api/**`, `/agent/**`, `/excel-agent/**`와 모든 WebSocket은 쿠키, `Host`, `Origin`을 검증한다. 개발 서버도 같은 경로를 프록시한다. 다른 웹사이트가 로컬 터미널에 접속하는 것을 막기 위함이다.
- 개발 모드(`--dev`)에서는 Vite(5173) origin을 추가로 허용한다.
- `sds`는 실행 중인 서버의 `127.0.0.1:<port>` REST API에 별도 `Authorization: Bearer <token>`을 보낸다. 브라우저 사용자가 설정에서 발급하거나 폐기한다. 서버 메모리에 조회 토큰 하나를 두고 재발급·폐기·재시작 시 이전 토큰을 무효화한다. 발급 응답에서만 토큰과 실제 API 포트를 돌려준다. CLI에는 `SDS_TOKEN` 환경 변수 또는 숨김 입력으로 전달한다. Studio가 만드는 터미널·실행 프로세스의 환경에서 `SDS_TOKEN`을 제거한다.
- 조회 토큰은 `GET /api/studio/projects`, `GET /api/studio/terminals`, `GET /api/studio/environments`, `GET /api/studio/environments/{id}/disks`에만 허용한다. 기존 Host·Origin·Fetch Metadata 검사를 같이 적용한다. Authorization 헤더가 있으면 브라우저 쿠키로 권한을 올리지 않는다. 산출물 관리·실행·배포, 허용 디스크 변경, 승인 응답, 토큰 관리, 터미널 출력과 WebSocket은 기존 사용자 세션이 필요하다. 에이전트 `artifact_run`의 승인·원격 접속 판정은 7.5를 따른다.
- 한계:
  - 외부 브라우저용 토큰은 서버가 도는 동안 여러 번 쓸 수 있다. 다른 브라우저에서 열거나 만료된 세션을 다시 시작할 때 사용한다. 따라서 이 토큰을 본 사람은 서버가 도는 동안 세션을 만들 수 있다.
  - 외부 브라우저 전용 모드와 `--no-browser`에서는 토큰이 실행 콘솔에 출력된다. 외부 브라우저로 연 주소는 브라우저 방문 기록에 남을 수 있다.
  - snap이나 Flatpak으로 격리된 브라우저는 임시 디렉터리를 읽지 못할 수 있다. 이때는 `TMPDIR`을 브라우저가 읽을 수 있는 곳으로 지정하거나, 콘솔의 주소를 주소창에 붙여 넣는다.

### 4.2 REST (`/api/studio`)

| Method | Path | 설명 |
|---|---|---|
| GET | `/bootstrap` | `{ user: {name}, host: {os, hostname}, version, features: {freeze_dry, vm, sds_cli, codex}, claude_shell_environments: {Bash, PowerShell} }` (미구현 기능은 `false`). `claude_shell_environments`는 Claude 자체 셸 Tool이 도는 로컬 실행 환경 id로, 7.7의 목록 색인 조회와 같은 `claude_policy.local_environment_id()` 값이다(9.4). 둘 다 `services.environments.claude_shell_environment_id()`를 부른다(API 계층이 `agent` 패키지를 import하지 않게) |
| GET/POST/PUT/DELETE | `/ssd-profiles` 및 하위 경로 | 사용자 전용 NVMe 수집, 기록 변환, 프로파일 관리와 재생 검사(5.5.6) |
| GET | `/projects` | `Project[]` |
| POST | `/projects` | `{path, name?}` → `Project` |
| PATCH | `/projects/{id}` | `{name}` |
| DELETE | `/projects/{id}` | 등록만 해제. 파일은 지우지 않는다 |
| GET | `/projects/{id}/workspaces` | `Workspace[]` (Git이 없거나 Git 저장소가 아니면 root 하나). `discovery=true`인 새 워크트리 탐색에서 `discover_checkout=<workspace_id>`를 지정하면 해당 대상의 경로만 다시 확인하고, 다른 미확인 경로는 임시 루트로 돌려준다. 대상 탐색 중에는 원래 대화 패널을 유지한다. 탐색 응답과 최신 목록에서 같은 대상을 확인한 경우에만 전환한다. 대상 탐색 도중 다른 워크트리를 추가하거나 제거하면 기존 제한 시간 안에 대상을 다시 확인한다. 탐색이 실패하면 일반 목록을 갱신한다. 새 워크트리 탐색과 이동 검증에서는 다른 워크트리의 하위 경로 매핑을 이전 목록에서 재사용할 수 있다. 하위 경로가 있으면 `checkout_root_id`는 워크트리 루트 경로의 ID이고 `path_revision`은 루트별 경로 확인 순서다. 재사용한 경로는 이전 순서를 유지한다. 일반 조회는 다시 확인하며, 겹친 조회에서는 루트별로 더 최근에 확인한 경로를 우선한다. `verify_checkout=<workspace_id>`이면 해당 워크트리의 `.git`과 등록된 저장소의 관리 디렉터리가 서로 가리키는지 확인해 `checkout_available`에 담는다. 따로 확인하지 않은 항목은 null이다. Git 저장소인데 `git worktree list`가 실패하면 root만 돌려주지 않고 503 `unavailable`(git stderr 포함) |
| POST | `/projects/{id}/worktrees` | `{branch, new_branch, base?, path?}` → `Workspace` |
| POST | `/agent/worktree-target` | 인증된 Dev·SSD 요청 `{dev, project_id, workspace_id, provider_id, session_id, run_id}` → `{target_id:string, branch:string|null, fresh:boolean}`. 서버는 요청 직전 Git 목록에서 대상이 없었는지 확인하고 로컬 도구가 성공한 시점에 체크아웃 루트와 브랜치를 확인한다. 재연결로 서버의 초기 목록이 누락되면 요청 직전 화면 목록을 사용한다. |
| POST | `/agent/worktree-session` | 위 요청에 `{target_id, branch}` 추가 → `{session_id}`. 같은 프로젝트의 등록된 새 워크트리와 브랜치를 다시 검증하고 같은 Provider에서 완료된 대화를 이어 간다. 이때 앱을 처음 열어도 검증한 프로젝트 안에서만 Workspace를 조회한다. |
| DELETE | `/projects/{id}/worktrees/{workspace_id}` | `?force=&close_terminals=` → `{removed, already_removed, leftover_path}`. main worktree는 거부(409 `main_worktree`). 실행 중인 터미널이 있으면 409 `worktree_in_use`(`close_terminals=true`면 그 Workspace의 터미널을 닫고 진행). Git 등록이 지워졌으면 폴더 삭제에 실패해도 성공으로 보고 남은 폴더를 `leftover_path`로 알린다(빈 폴더만 지우고 재귀 삭제하지 않음). 이미 제거한 Workspace 재요청은 `already_removed: true` |
| GET | `/environments?refresh=` | `Environment[]`. `refresh=true`면 로컬 셸을 다시 탐지한다 |
| GET | `/environments/{id}/disks?refresh=&compare=&cache_only=` | `DiskInventory`(5.4). 기본적으로 캐시가 없거나 `refresh=true`면 조회한다. SSH 대화형 조회 종료 후 `cache_only=true`로 읽으면 새 검사를 시작하지 않고 캐시가 없으면 409 `disks_changed`를 반환한다. `refresh=true`와 함께 지정할 수 없다. `compare=true`면 성공 응답에 직전 성공 목록(`previous_success`)도 포함한다. 조회 실패는 200에 `error`. 없는 실행 환경은 404 |
| GET/POST | `/ssh-hosts` | `SshHost[]` / 생성 |
| PUT/DELETE | `/ssh-hosts/{id}` | 수정 / 삭제 |
| GET | `/ssh-hosts/discovered` | `~/.ssh/config`의 Host 항목 |
| GET | `/terminals` | `?workspace_id=` → `Terminal[]` |
| POST | `/terminals` | `{environment_id, workspace_id?, cwd?, title?, cols?, rows?}` → `Terminal` |
| PATCH | `/terminals/{id}` | `{title}` |
| DELETE | `/terminals/{id}` | 세션 종료 |
| POST | `/terminals/{id}/takeover` | 사용자가 에이전트로부터 제어권 회수 `{interrupt: bool}` |
| POST | `/terminals/{id}/rerun` | 같은 산출물 터미널에서 최초 실행에 사용한 명령을 다시 실행 → `Terminal`. 셸의 프롬프트 복귀가 확인된 탭만 받는다. 준비되지 않았으면 409 `terminal_busy`, 같은 탭 실행을 지원하지 않으면 409 `rerun_unsupported` |
| PUT | `/terminals/{id}/test-devices` | `{devices: string[], version: int, disks_version?: int, require_disk_inventory?: bool, disk_allowlist_enabled?: bool}` → `Terminal`. 허용 디스크 목록 전체와 선택적으로 목록 확인 설정을 바꾼다. 새 셸은 허용 디스크와 디스크 목록 확인이 모두 꺼져 있다. require_disk_inventory를 생략하면 해당 셸의 설정을 유지한다. PUT에서 disk_allowlist_enabled를 생략하면 기존 지정 요청과 호환되도록 켠다. `version`은 화면이 본 `test_devices_version`이다. `disks_version`은 화면의 조회 버전이고, 최신 성공 목록과 다르면 409 `disks_changed`다. 접속 설정 변경 전에 연 SSH 터미널은 409 `environment_changed`, 산출물 터미널은 409 `not_shell_terminal`이다. |
| GET | `/terminals/{id}/output` | `?lines=` → `{text}` (ANSI 제거) |
| GET | `/projects/{id}/artifacts` | `Artifact[]` |
| POST | `/projects/{id}/artifacts` | `{name, kind?, path?, command?, environment_id, args?, cwd?, description?}` → `Artifact`. 검증은 9.1 |
| PUT/DELETE | `/projects/{id}/artifacts/{artifact_id}` | 수정(본문은 등록과 같다) / 삭제 |
| POST | `/projects/{id}/artifacts/{artifact_id}/run` | `{workspace_id?, cols?, rows?}` → `Terminal`. 산출물을 새 산출물 터미널에서 실행한다(9.3). `workspace_id`(이 프로젝트 소속, 아니면 422)가 있으면 새 터미널을 그 Workspace에 두고 cwd 기본값과 상대 경로 산출물의 기준을 그 경로로 한다(`artifact.cwd`가 우선). 없으면 루트 Workspace. 그 밖의 필드(`mode`, `args`, `terminal_id`, `timeout`)는 422다. 출력 캡처와 기존 터미널 실행은 에이전트 `artifact_run`에만 있다 |
| POST | `/projects/{id}/artifacts/{artifact_id}/deploy` | `{workspace_id, environment_id, connection_version?, path, cols?, rows?}` → `{deployment, terminal}`. 전송 실패 시 `terminal`은 null이다. 사용자 세션 전용(9.10) |
| GET/POST/DELETE | `/cli-token` | 설정의 조회 자격 증명. GET은 `{active, port}`, POST는 발급/교체 후 `{token, port}`, DELETE는 폐기(204). 사용자 세션 전용 |
| GET/POST/PUT | `/agent/models/{provider_id}` | 사용자 세션 전용. GET은 Provider별 실행 옵션, POST는 명시적 새로고침, PUT은 `{kind, revision, expected, models: [{id, label, added}]}`로 사용자 지정 항목을 저장한다. 응답은 `{catalog, steering, models, revision, isolated_available}`다. models는 사용자가 추가한 ID와 표시 이름 변경분이다. 편집 시작 시점의 Provider 구성 revision과 models(expected)를 보내며 저장된 값이 다르면 409로 거절한다. DB·Excel은 isolated_available로 Codex 격리 지원을 확인한다. |
| POST | `/exec` | `{environment_id, command, cwd?, timeout?}` → `ExecResult` |
| POST | `/dialogs/folder` | `{initial?}` → `{path: string \| null}`. [폴더 선택 창의 취소·오류 처리](architecture-distribution.md#폴더-선택-창) |
| GET | `/agent/providers` | `{providers: [{id, label, kind, available, reason?, managed, local_llm_id?}], config_path, error?}`. `config_path`는 사용자가 편집할 `providers.yaml`의 절대 경로, `error`는 파일 전체를 읽지 못한 이유. `managed`는 설정 화면에서 관리하는 Local LLM(`<data>/local-llms/`의 파일, 6)이면 true. `local_llm_id`는 그 파일을 가리키는 아래 `/agent/local-llms/{id}`의 id다(파일 이름이 id 규칙에 맞을 때만. 정상 항목에서는 `id`와 같다) |
| POST | `/agent/local-llms` | `{label, id?, server_type: "ollama"\|"llama.cpp"\|"openai", base_url, models: string[], context_window?, api_key_env?}` → `{id, path, text}`. 주석이 달린 agent-loom Local LLM YAML을 만들어 agent-loom 로더로 검증한 뒤 `<data>/local-llms/<id>.yaml`로 새로 만든다(덮어쓰지 않는다). `models`의 첫 모델이 `default_model`, `context_window`는 모든 모델에 적용한다. `id`를 생략하면 `label`의 영문자·숫자로 만들고(겹치면 `-2`, `-3`…), 남는 것이 없으면 `local-N`이다. 이때 대화 기록 DB(`<data>/sessions/*/<id>.sqlite3`)가 남은 id(지운 Local LLM)도 겹치는 것으로 본다. 같은 이름으로 다시 추가한 다른 서버가 이전 대화를 이어받아 그 내용을 받지 않게 하기 위함이며, `id`를 직접 적으면 그대로 써서 그 기록을 이어 간다. Windows 장치 이름(`con`, `nul`, `com1` 등)은 id로 쓰지 않는다. `api_key_env`에 시스템 환경 변수(`PATH`, `USERPROFILE` 등. 키 보호가 터미널에서 빼 버린다, 7.10)는 받지 않는다. 다른 Provider id와 겹치면(대소문자 무시) 409 `provider_exists`, `providers.yaml`을 읽지 못하고 이 서버 실행 중 한 번도 읽은 적이 없으면(겹치는지 알 수 없다) 503 `providers_unreadable`, 그 밖의 검증 실패는 422 |
| GET | `/agent/local-llms/{id}` | `{id, path, text}`(파일 원문). 없으면 404 `local_llm_not_found`. `{id}`는 파일 이름과 대소문자까지 같아야 한다(GET/PUT/DELETE 모두. Windows에서 대소문자만 다른 이름으로 고쳐 Provider id가 바뀌지 않게) |
| PUT | `/agent/local-llms/{id}` | `{text, expected_text?}` → `{id, path, text}`(64KB 이하). 편집기는 열 때 읽은 원문을 expected_text로 보내고 원문이 달라지면 409다. YAML 문법, 키 값 필드 금지(6), 시스템 환경 변수인 `api_key_env` 금지, agent-loom 로더 순으로 검증한 뒤 원자적으로 바꾼다. 실패하면 422 `invalid_request`(짧은 이유, 입력 값은 싣지 않는다)이고 파일은 그대로다 |
| DELETE | `/agent/local-llms/{id}` | 파일을 지운다(204). 그 Provider의 대화 기록 DB는 남긴다(같은 `id`를 직접 적어 다시 만들면 이어진다. 삭제 확인 화면이 알린다) |

오류는 `{ "error": { "code", "message" } }`와 적절한 HTTP 상태로 반환한다.

### 4.3 WebSocket

`api/studio.py`의 이벤트 전송과 VM 화면 중계는 한 방향이 끝나거나 상위 요청이 취소되면
양쪽 작업을 정리하고 종료를 기다린다. 워크트리 확인과 ISO 업로드의 연결 종료 감시도 이 규칙을 따른다.
ISO 업로드는 본문을 모두 읽은 뒤에만 별도로 연결 종료를 감시한다.

`/api/studio/terminals/{id}/ws` (JSON 텍스트 프레임)

| 방향 | 메시지 |
|---|---|
| C→S | `{type:"input", data}`, `{type:"resize", cols, rows}`, 공유 SSH 로그인 전용 `{type:"ssh_password", attempt, data}` |
| S→C | `{type:"output", data}` (접속 직후 버퍼 재생 포함), `{type:"state", terminal: Terminal}`, `{type:"input_rejected", reason}` |

`Terminal.state_version`은 세션 상태가 바뀔 때마다 오른다. 목록과 동작의 REST 응답이 WebSocket보다 늦게 도착하면 UI는 같은 터미널의 최신 버전을 유지한다.

`/api/studio/events`: S→C `{type: "projects_changed"|"terminals_changed"|"artifacts_changed"|"environments_changed", ...}`. UI는 수신 시 해당 목록을 다시 조회한다. 허용 디스크 지정이 사용자 조작 밖에서 지워지면 `{type: "test_devices_cleared", terminal_id, reason: "exited"|"container_hop"|"remote_hop"|"device_changed"|"host_changed"|"disk_in_use"}`를 보낸다(7.4). 디스크 목록을 새로 조회하면 `{type: "disks_changed", machine}`을 보낸다(5.4). UI는 그 machine의 목록을 캐시로 다시 읽는다(`refresh` 없이).

### 4.4 Agent

같은 Workspace·Provider·세션에서 agent-loom이 SQLite에 저장한 대화를 이어 간다. Claude는 일치하는 로컬 CLI 기록이 확인되면 그 세션을 복원하고, 없으면 저장된 대화와 압축 요약을 참고한다. Codex는 같은 계정·작업 폴더·도구 구성에서 확인된 스레드를 다시 열며, 새 스레드와 Local LLM도 같은 대화 기록으로 요청을 구성한다. 긴 도구 출력 때문에 이전 턴 전체가 빠질 때는 예산 안에서 최근 사용자 요청과 답변을 발췌한다. 새 대화나 다른 Provider로 기록을 복사하지 않는다.

agent-loom API를 `/agent/{workspace_id}/{provider_id}` 아래에 마운트한다. chat-ui는 `createHttpAgentClient({ baseUrl: "/agent/<ws>/<provider>" })`로 접속한다. 앱의 생성과 정리는 [AgentHub](architecture-agent.md#6-agent-연동)가 맡는다.

- `delegate_task`가 시작한 자식 세션은 부모 Workspace·Provider 마운트의 `GET /api/sessions/{id}`로 읽는다. 다른 Provider로 위임한 기록도 부모 마운트에 저장한다. 응답 `delegation`에는 부모 세션·Run·호스트 도구 호출 ID와 자식 Run ID가 들어 있다. 자식 세션에서는 메시지 전송과 압축을 거부하며 실행 중에는 부모 Run으로 취소한다. 부모 채팅에서 기록을 읽기 전용으로 연다.

- 하위 경로와 응답은 agent-loom API 그대로다(`/api/sessions`, `/api/sessions/{id}/messages`(SSE), 승인, 질문·계획 응답(`/api/sessions/{id}/runs/{run_id}/inputs/{request_id}`, 6.2), 취소, `/api/runtime`).
- 실행 중 추가 입력은 대화별로 예약한다. 사용자가 끼어들기를 선택한 항목만 `POST /api/sessions/{id}/runs/{run_id}/steer`로 전송한다(6.7).
- 없는 Workspace·Provider는 404(`not_found`, `provider_not_found`), 쓸 수 없는 Provider는 503(`provider_unavailable`, `message`가 이유)이다. 형식은 4.2와 같다.
- 인증은 4.1과 같다. 세션이 없는 요청은 Runtime을 만들기 전에 거부한다.
- UI는 메시지를 보낼 때 `client_context.active_terminal_id`에 사용자가 보고 있는 터미널 id를 넣는다. 서버는 이 값을 신뢰하지 않고, 그 Workspace에 실제로 있는 터미널일 때만 Context에 표시한다.

#### 실행 환경 그룹

- 채팅의 **환경 그룹**에서 이름과 대상 1~32개를 저장·수정·삭제한다. 브라우저의 Workspace별 저장소에 보관하고 대화마다 그룹을 고르고 선택을 해제하거나 패널을 닫을 때까지 유지한다. agent-loom의 Loop·Claude 호스트·Codex는 시작 요청의 client_context를 ToolContext.run_client_context에 전달한다. 끼어들기는 실행 중인 그룹을 변경하지 않는다. 현재 탭 대신 `client_context.target_group = {name, environments: [{id, version}], consoles: [{id, vm_id}]}`를 보낸다. SSH의 version은 Environment.connection_version(저장된 접속 설정의 지문), 나머지는 null이다. 콘솔 id는 열려 있는 터미널 ID다. 탭이 여러 개여도 환경당 한 대상이다.
- 서버는 환경과 Workspace의 VM 시리얼을 다시 확인한다. 대상이 사라지거나 접속 설정이 바뀌면 그룹 요청의 Studio 명령을 거부한다. 그룹의 `terminal_open`은 SSH 설정 해석이 끝난 뒤 셸을 시작하기 전에도 선택한 접속 버전을 확인한다. Runtime Context에 선택을 우선 표시하며 terminal_list로 전체 대상을 확인한다. 에이전트가 대상별로 기존 도구를 호출해 결과와 실패를 구분해 알린다. 일괄 승인이나 원자적 실행은 제공하지 않는다.
- 그룹이 전달된 Studio 터미널 도구와 exec_command·artifact_run은 해당 대상만 허용한다. Claude의 자체 Bash·PowerShell은 그룹 요청에서 거부한다. 파일 접근 등 다른 도구를 격리하는 샌드박스가 아니다. 시스템 지시는 그룹 명령에 Studio 도구만 사용하도록 한다.

## 8. MVP 구현 순서

1. Foundation: agent-loom 보강(2.2), 저장소 초기화
2. Backend: Service API, 터미널, REST/WS
3. Frontend: 레이아웃, 프로젝트/Worktree, 터미널, 산출물, 설정
4. Agent: Hub, Provider, 프롬프트, Tool, Context
5. 검증: 자동 테스트, 실제 실행 확인, README

## 11. Studio 전환

AppShell의 상단 탭은 Dev Studio(초기값), SSD Studio, Git Studio, DB Studio, Excel Studio 순서다.
각 탭 이름 앞에는 코드·드라이브·브랜치·데이터베이스·스프레드시트 아이콘을 표시하고 선택한 탭의 아이콘을 강조한다. 창 너비가 1100px 이하면 공통 접미사 Studio를, 900px 이하면 아이콘도 생략한다. 접근성 이름은 유지한다.
프로젝트·Workspace 선택, 패널 너비와 접힘, 설정은 공유한다. 기본 너비는 창 너비에 따라 왼쪽 프로젝트 16%(200~290px), 오른쪽 패널 29%(300~535px)로 조절한다. 앱을 열면 이전 배치에 상관없이 두 패널을 기본 너비로 펼친다. 패널을 조절하거나 접은 상태는 현재 창에서만 유지한다. 기본 배치는 좁은 창에서 중앙 작업 영역 360px을 확보할 수 있도록 줄어들며, 창을 넓히면 기본 너비로 돌아온다. Dev와 SSD는 셸과 편집기·파일 탭·Git 검토를 공유한다.
대화는 Studio별로 유지한다. 숨은 화면은 포커스를 받지 않고 전환만으로 실행을 취소하지 않는다.
SSD 전용 버튼과 터미널 환경은 SSD에서만 표시한다. DB와 Excel 작업에는 SSD 셸이나 파일 도구를 연결하지 않는다.

Dev와 SSD는 중앙 전체에 터미널을 표시하고 오른쪽에서 에이전트 대화를 연다. 편집기·변경분·계획 크게 보기는 중앙의 터미널 자리에 열린다.

Dev·SSD·DB·Excel 에이전트는 공통 헤더, 대화 패널과 [모델 설정](architecture-loom.md#23-agent-loom에-필요한-확장)을 사용한다.
DB와 Excel은 작업 대상을 선택하면 SSD와 같은 우선순위로 사용 가능한 Provider를 고른다.
사용자가 고른 Provider를 우선하고, 처음에는 Codex를 우선한 뒤 목록 순서를 따른다.
직접 조회는 중앙 작업 화면에서 수행한다.

설정 → 일반의 **마우스 제스처**는 기본으로 켜져 있고 브라우저의 `ssd-studio.preferences`에
`mouseGestures`로 저장한다. 켜면 네 Studio의 에이전트 영역에서 마우스 오른쪽 버튼을 누른 채
아래로 곧게 그어 놓으면 현재 대화의 최신 메시지로 이동하고, 아래로 그은 뒤 오른쪽으로
꺾어(ㄴ) 놓으면 현재 패널의 **새 대화**(`/clear`)가 실행된다.
대화 기록이 있는 Dev·SSD Studio에서는 왼쪽으로 그으면 이전(더 오래된) 대화로,
오른쪽으로 그으면 다음(더 최근) 대화로 이동한다. 현재 Workspace와 제공자의 대화 기록 순서를
따른다. 아직 기록에 없는 초안과 작업은 기록보다 앞에 두며 빈 새 대화에서는 왼쪽으로 가장 최근 대화를 연다.
목록 끝에서는 멈춘다. 대화 기록에서 선택할 때와 같이 기존 패널과 실행 중인 작업을 유지한다.
제공자를 사용할 수 없으면 실행 중이거나 응답 대기 중인 대화만 이동 대상으로 삼는다.
`useConversationHistory`는 Workspace·제공자별 세션 ID와 패널 키를 연결하고 서버의 제목과 순서를 관리한다.
각 패널이 목록을 요청할 때 `onSessionListStart`에서 응답 처리 함수를 받는다. 사이드바는
Workspace·제공자별로 마지막에 반영한 요청이나 삭제보다 앞서 시작한 목록 응답을 무시한다.
기록에 없는 패널은 처음 열린 순서로 이동한다. 캐시에서 빠졌다 돌아와도 순서가 바뀌지 않는다.
`ChatPanel.onImageDraftChange`로 이미지 첨부 여부를 받아 이미지만 있는 초안도 이동 대상에 넣고 첨부가 있는 동안 해당 패널을 캐시에서 제거하지 않는다.
일반 우클릭은 기존 메뉴를 유지한다. Esc를 누르거나 패널을 벗어나면 취소된다.
