# SSD Studio 아키텍처와 모듈 계약

인터페이스를 바꾸기 전에 이 문서와 해당 주제의 계약을 먼저 고친다. 아래 주제별 문서도 이 계약의 일부다.
코드와 테스트에서 참조하는 절 번호는 그대로 유지한다.

## 계약 찾기

Provider 전환 후에도 `ProviderSessions.checkpoint_turn(session, run_id, turn_id)`는 부모의 원래 SQLite 파일에서 준비된 자식과 함께 복구 기록을 갱신한다. 삭제 증거와 사본 대조, 별도 사본 복구는 [위임 기록 점검](architecture-agent-tools.md#이전-버전의-위임-기록-점검)을 따른다.

- [Dev Studio](#dev-studio) · [§3 계층](#31-계층) · [화면 상태](#프런트엔드의-공유-상태와-요청-처리) · [서비스와 저장소](#32-service-api) · [도메인 모델](#33-도메인-모델) · [프로젝트 트리](#34-프로젝트-트리)
- [§4 인증](#41-인증) · [REST](#42-rest-apistudio) · [WebSocket](#43-websocket) · [Agent](#44-agent) · [환경 그룹](#실행-환경-그룹) · [§11 화면 전환과 제스처](#11-studio-전환)
- [§1–2 agent-loom 의존성과 chat-ui 확장](architecture-loom.md)
- [§5–5.4 터미널, 명령 실행, 디스크 목록](architecture-terminal.md)
- [§5.5 QEMU, 직접 할당, SSD 동결건조](architecture-vm.md)
- [§6 Provider와 병렬 작업](architecture-agent.md) · [대화와 워크트리 이동](architecture-agent-chat.md) · [도구, 위임, 스킬과 메모리](architecture-agent-tools.md)
  - SSD·Dev 공통 자동 위임은 `providers.yaml` 최상위 `auto_delegate`로 지정한다. 기본값은 true이며 Provider 목록 API가 같은 필드로 반환한다. [동작과 범위](architecture-agent-tools.md#64-작업-위임과-fixture-검증)를 따른다.
  - 일반 Workspace에서 Codex와 Claude는 각 CLI의 네이티브 서브에이전트에 독립적인 구현을 맡긴다. 에이전트 선택과 작업 분해는 리더 모델이 담당한다. 모델 선택창에서 대화별 동시 서브에이전트 상한을 1~8개로 조정한다(기본 3개).
- [§7 승인 정책, 장치 판정, 입력 중재와 한계](architecture-safety.md) · [명령 분류](architecture-safety.md#72-명령-분류기-ssd_studiosafety) · [승인 판정](architecture-safety.md#75-판정-규칙-decide)
- [§9 산출물, Worktree 검토, 파일 편집과 배포](architecture-workspace.md)
- [§10 Windows 실행 파일, 업데이트와 폴더 선택](architecture-distribution.md)
- [§11 Git Studio](architecture-git.md) · [병합](architecture-git.md#병합) · [리셋과 복구](architecture-git.md#리셋과-복구)
- [§11.0 Excel·DB 공통 데이터 계획](architecture-data.md)
- [§11.1–11.7 Excel 연결, 결과와 문서 변경](architecture-excel.md) · [§11.8–11.10 탐색기와 원본 범위](architecture-excel-scope.md)
- [§12 DB 소스, 조회, 실행 계획과 내보내기](architecture-db.md) · [Oracle 범위와 메타데이터 검색](architecture-db-schema.md)

사용 방법은 [README](../README.md), [Excel 안내](excel-studio.md), [DB 안내](db-studio.md)를 참고한다.
[로드맵](roadmap.md)에 향후 계획을, [안전 정책 검증 기준](safety-must-catch.md)에 판정 사례를 둔다.

## 대화 목표

입력창 위에 실행 중인 목표 요청을 한 줄로 표시한다. 펼치면 목표 전문을 볼 수 있다. Local은 현재 패널에서 실행 ID가 확인된 목표만 일시 정지할 수 있고, 저장된 일시 정지 상태를 복원해 사유와 재개·해제 동작을 제공한다. 완료 기록은 대화에 남긴다. Claude·Codex는 요청 실행 중에만 표시하고 네이티브 목표의 결과나 제어 가능 여부를 추정하지 않는다. 조작 버튼은 아이콘과 접근 가능한 이름을 사용한다.

일반 SSD·Dev 대화에서 agent-loom의 ChatPanel.goalMode를 설정한다. Claude·Codex는 네이티브 `/goal`을 쓰며 Local은 모델 선택 팝업에서 Goal과 팀 모드를 켜고, 입력창에 표시된 켜진 항목을 눌러 끌 수 있다. Goal은 현재 초안에만 적용한다. 도구를 지원하지 않는 모델에서는 두 토글을 숨긴다. DB·Excel 전용 창에는 표시하지 않는다.

Local의 `/goal 목표`와 `/goal resume`은 agent-loom에서 [OpenCode의 목표 판정](https://github.com/anomalyco/opencode/blob/6e366542dc02e023aecf5d254baf38f5fed0e1f1/packages/core/src/plugin/goal.ts)과 [Pi의 실행 종료 전 후속 입력 처리](https://github.com/earendil-works/pi/blob/fb582c9f461a7b5711aff99d59de29aff4d0be96/packages/coding-agent/docs/extensions.md#agent_before_settle)를 따른다. 목표 전용 도구는 없다. 도구와 끼어들기 처리가 끝나면 같은 모델이 근거를 판정하므로 추가 토큰이 발생한다. 정지 버튼으로 멈추며 현재 패널에서 시작한 실행은 실행 ID를 확인한 뒤 입력창의 `/goal pause`로도 멈출 수 있다. `/goal`로 상태를 보며 `/goal clear`로 지운다. 일반 대화에서는 자동 재개하지 않는다.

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

#### 프런트엔드의 공유 상태와 요청 처리

[실행 파일 목록](architecture-workspace.md#92-화면) · [디스크 조회와 선택](architecture-terminal.md#디스크-화면) · [VM 상태와 작업](architecture-vm.md#vm-화면)

- `SelectionProvider`는 Dev용 터미널 목록과 선택을 한 번 계산해 헤더·탭·대화에 제공한다. VM 시리얼은 Dev에서 제외한다.
- `ProjectsProvider`는 워크트리 조회 순서와 취소를 관리한다. `state/workspaceSnapshot.ts`에서 체크아웃 경로의 최신 판정과 목록을 병합한다. 터미널과 Workspace 목록은 내용과 순서가 같은 재조회 결과로 구독 화면을 다시 그리지 않는다. 오류 복구와 대상 재검증은 그대로 수행한다.
- 파일 트리는 행마다 네이티브 이벤트 리스너를 등록하지 않고 React 이벤트로 포인터와 키보드 메뉴를 연다. 경로 작업은 열린 메뉴에서만 구성한다.
- 설정의 실행 환경·SSH 호스트·Provider·실행 파일 목록은 `SettingsRow`로 제목과 상세 정보, 작업 버튼을 배치하고 최초 로딩과 새로고침 오류 표시를 공유한다. SSH 가져오기는 등록 이름과 접속 대상(호스트·포트·사용자)을 각각 비교한다.
- 터미널 메뉴와 설정이 동시에 실행 환경을 다시 탐지하면 진행 중인 요청을 공유한다. 성공 후 목록 조회와 소켓 이벤트에 따른 동기화는 유지한다.
- SSH 호스트·Local LLM·실행 파일 편집기의 한 줄 입력은 `TextField`에서 공통 `Field`의 레이블·도움말·오류 연결을 사용한다. 값 검증과 저장은 각 폼에서 처리한다.
- `CatalogProvider`의 실행 환경과 에이전트 제공자 목록은 각각 구독한다. 실행 환경 ID 색인은 목록이 바뀔 때만 만든다. `EventsProvider`는 이벤트 구독과 소켓 연결 상태를 분리하며 첫 연결과 재연결에서 목록을 다시 동기화한다.
- [DB·Excel의 대화 대상과 초안](architecture-data.md#화면의-대화-대상과-초안)은 두 Studio가 공유하는 선택기와 대화 패널에서 관리한다.
- 프로젝트 등록과 DB 내보내기는 `useFolderPicker`로 Windows 폴더 선택 요청을 관리한다. 화면이 닫히면 요청을 취소하고 뒤늦은 응답은 무시한다.
- `state/startRead.ts`는 `useResource`, 터미널 목록, Git과 변경분 조회에서 effect가 즉시 정리되면 호출을 생략하고, 진행 중인 조회는 취소하고 늦은 응답을 무시한다. Git 캐시가 소유하는 조회는 구독만 해제한다.
- `intervalRead`는 사용량과 이전 모델 설정 확인에 쓰는 고정 주기 조회를 관리한다. 요청 중인 주기는 건너뛰고 종료하면 타이머와 요청을 취소한다. 사용량은 첫 표시와 포커스 복귀 시에도 조회한다.
- `useResource`의 새로고침은 기본적으로 기존 데이터를 유지한다. 산출물은 다시 읽는 중임을 표시하고, 파일 재조회와 VM·SSD 장치 선택은 이전 조회 결과를 즉시 비운다. 편집기 초안과 장치 연결 동의는 화면에서 별도로 관리한다.
  - 현재 조회가 자체적으로 중단 오류를 반환하면 조회 실패로 처리한다. 키 변경이나 화면 정리로 취소된 조회의 결과는 무시한다.
- 산출물 배포와 SSD 원격 수집은 등록된 POSIX SSH 환경 ID를 집합으로 조회한다. 배포는 WSL도 허용하며 원격 수집에는 SSH 연결 버전이 필요하다.
- DB 범위 선택과 검색 목록은 같은 테이블 펼침 버튼을 쓴다. Oracle 범위의 편집 상태는 소유자별 집합으로 두고 저장 시 기존 배열 형식으로 변환한다.
- Excel 탐색기는 검증한 헤더의 열 이름과 주소를 검색과 선택 목록에서 함께 사용한다.
- DB·Excel 결과 표는 `useGridSelection`으로 범위 선택을 관리한다. 드래그 종료 감시는 드래그 중에만 유지하며 DB의 마우스 입력과 Excel의 포인터 입력, 각 화면의 복사 형식은 구분한다.

### 3.2 Service API

`StudioServices` 컨테이너가 아래 서비스를 묶는다. `ProjectService.git_write`는 Git Studio 변경과
연결된 Worktree의 생성·제거를 직렬화한다. 제거 전 검사와 실제 제거 모두 [복구 자료](architecture-git.md#병합)를 확인한다.
체크아웃 확인과 제거 전 검사는 `_checkout.read_git_marker`로 열기 전후의 파일 식별자가 같은 일반 파일만 읽는다.
복구 자료 검사는 기존 체크아웃 확인 프로세스의 `backups` 작업으로 실행한다. 시간 초과, 중복 등록, 검사 실패 시 제거를 중단한다.
생성·제거 대상 조회와 실행에는 Git 검토 명령과 동일하게 상속한 `GIT_*` 환경 변수를 제외한다.
제거는 대상 Workspace만 조회한다. `ProjectService.remove_worktree`는 Worktree의 `index.lock`과
Studio 잠금을 잡고 등록과 복구 자료를 확인한 뒤 `before_remove` 콜백에 제거할 체크아웃 루트(이미 제거했으면 `None`)를 전달한다.
콜백이 끝나면 복구 자료를 다시 확인하며 Git이 종료될 때까지 잠금을 유지한다.
중첩 Worktree 생성·제거도 대상 경로와 Git 관리 디렉터리를 포함하는 연결된 Worktree의 Studio 잠금을 잡는다.
생성과 제거는 공용 Git 디렉터리의 `ssd-worktree-add.lock`으로 직렬화한다. 제거 전 검사의 등록 경로와
`gitdir` 파일 식별자를 터미널 정리 후에도 확인한다.
같은 서버에서 `TerminalService.reserve_removal`은 대상 Workspace의 터미널이 시작·종료 중이면 제거를 거부한다.
제거가 끝날 때까지 같은 체크아웃의 새 셸과 콘솔 시작을 거부한다. `ProjectService.checkout_key`는
하위 폴더로 조회한 Workspace ID를 해당 체크아웃 루트 ID와 연결한다. 다른 등록 경로의 실행 중 터미널은
자동 종료하지 않고 제거를 거부한다. 로컬 셸을 시작할 때 확인한 실제 경로도 비교해
링크 대상이 달라지거나 중첩 Worktree에 셸이 있어도 보호한다. 셸과 산출물 명령은 이 실제 경로로
시작하며 요청 경로는 터미널 정보에 따로 유지한다. WSL의 리눅스 경로는 조합 계층이 제공하는
`resolve_wsl_cwd`로 해당 배포판의 물리 경로와 Windows 경로를 확인해 각각 실행과 제거 검사에 쓴다.
WSL 배포도 업로드 전에 `ExecService.resolve_wsl_cwd`로 대상 폴더를 확인하고 실행 명세와 함께
해당 Windows 경로를 `TerminalService.create`의 내부 배포 인수에 전달한다. SSH는 로컬 경로를 쓰지 않는다.
업로드 후 실행되지 않았음이 확인되면 임시 파일 정리를 시도한다. SSH 채널 개설 중 연결 종료 등으로
실행 여부를 확인할 수 없으면 자동으로 지우지 않고 `unknown` 오류에 대상 임시 경로를 안내한다.
이 경로는 배포 객체 내부에서만 보관하고 별도 API 필드로 보내지 않는다.
터미널 시작을 취소해도 진행 중인 PTY 종료 작업을 계속 추적한다.
Studio의 기존 저장소 변경과 Worktree 제거는 Git 관리 디렉터리의 `ssd-studio-write.lock`을 공유한다.
별도 등록한 서브모듈도 Git이 알려 주는 상위 저장소들까지 잠근다. 외부 체크아웃도 실제 Git 관리 디렉터리가
들어 있는 연결된 Worktree까지 잠근다. 경합하면 기다리지 않고 변경 요청을 거부한다.
gitlink가 사라진 뒤에도 작업 폴더를 포함하는 연결된 Worktree는 등록 연결을 확인해 잠근다.
제거 중 `.git`이 먼저 사라져도 하위 저장소에서 Studio 쓰기를 시작하지 않도록 작업 폴더 옆에
`.<폴더 이름>.ssd-studio-removing`을 배타적으로 만들고 Git이 종료될 때까지 유지한다.
상위 등록을 찾지 못하면 탐색이 끝난 뒤에도 제거 잠금을 확인한다. 초기화와 복제도 같은 검사를 통과해야 한다.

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
Environment { id, kind, label, location, detail, available, connection_version?, shared_login, openssh_only }
            connection_version: SSH 접속 설정의 지문. 표시 이름은 제외한다. 다른 환경에서는 null이다.
            kind: "powershell"|"cmd"|"gitbash"|"wsl"|"ssh"|"bash"
            location: "local"|"wsl"|"remote"
            id 예: "powershell", "cmd", "gitbash", "wsl:Ubuntu", "ssh:<host_id>"
SshHost     { id, name, host, port, user, identity_file?, shared_login?: boolean, openssh_only?: boolean, remote_shell: "posix"|"powershell"|"cmd" }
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

```

`location`은 UI와 에이전트 Context 모두에서 실행 대상을 구분하는 기준이다.
디스크 응답과 장치별 경로 형식은 [§5.4 디스크 모델](architecture-terminal.md#디스크-모델)을 따른다.

### 3.4 프로젝트 트리

- Dev·SSD Studio에서 실행 중이거나 응답을 기다리는 대화마다 Workspace 행에 Provider 아이콘 버튼을 하나씩 표시한다. 프로젝트를 접으면 그 프로젝트의 버튼을 프로젝트 행에 모은다. 버튼의 툴팁과 접근성 이름에는 Studio, 프로젝트, Workspace, Provider, 요청 제목과 상태를 표시한다. 같은 이름의 프로젝트는 경로로 구분한다. 프로젝트 트리와 모델 설정의 작업 상태는 프로젝트 ID와 Workspace ID를 함께 비교한다.
- 같은 탭에서 화면을 새로고침할 때 Dev·SSD별로 실행 중이던 Codex 대화 키와 세션 ID를 sessionStorage에서 읽는다. 저장된 세션이 일치하고 원래 프로젝트와 Workspace를 확인한 패널만 다시 열어 서버에 실행 상태를 확인한다. 현재 선택은 유지하고, 복원 중인 대화는 유휴 패널 정리에서 제외한다.
- 아이콘을 누르면 해당 Studio와 Workspace를 선택하고 오른쪽 에이전트 탭을 펼쳐 기존 대화를 연다. 같은 Provider의 여러 대화와 새 워크트리로 이동 중인 대화도 헤더 작업 메뉴와 같은 대화 키로 구분한다.
- 프로젝트와 Workspace를 우클릭하면 행의 `…` 버튼과 같은 작업 메뉴가 포인터 위치에 열린다.
- [경로 복사와 전체 경로 복사](architecture-workspace.md#99-workspace-파일-탐색과-편집)는 파일 트리와 같은 규칙을 쓰고 성공 또는 실패를 알림으로 표시한다.

## 4. HTTP/WS 계약

모든 경로는 같은 origin이다. JSON 필드는 snake_case.

### 4.1 인증

- 서버는 `127.0.0.1`에만 바인딩한다.
- 실행 시 임의 토큰을 만들고 `http://127.0.0.1:<port>/_studio/bootstrap/<token>`을 연다. 이 경로가 `HttpOnly; SameSite=Strict` 세션 쿠키를 설정하고 `/`로 리다이렉트한다. 다른 출처(`Sec-Fetch-Site`가 `cross-site` 등)에서 들어오면 303 대신 `/`로 이동하는 HTML을 돌려준다. 리다이렉트 체인이 cross-site로 남으면 `/`에 Strict 쿠키가 실리지 않기 때문이다.
- 브라우저 열기:
  - Windows: URL을 그대로 `webbrowser.open`(ShellExecute)에 넘긴다. URL은 브라우저 명령줄에 남지만 다른 사용자의 프로세스 명령줄은 관리자만 읽을 수 있다.
  - POSIX: ps나 `/proc/<pid>/cmdline`으로 다른 사용자가 볼 수 없게 URL을 인수로 넘기지 않는다. 0700 임시 디렉터리에 0600 HTML 파일을 만들어 그 `file://` 경로만 넘기고, 그 파일이 부트스트랩 주소로 이동시킨다. 파일은 120초 뒤나 종료 시 지운다.
- Windows 내장 창은 데이터 디렉터리의 전용 WebView2 프로필(`webview2/`)에서 같은 부트스트랩을 수행한다. 레이아웃과 선택 등 로컬 UI 설정은 이 프로필에 저장한다. 내장 창에 전달하는 부트스트랩 토큰은 첫 사용 즉시 무효화하고 주소를 콘솔·접속 로그·오류에 표시하지 않는다. 브라우저 대체 경로는 별도의 기존 브라우저 부트스트랩 주소를 사용한다. 최상위 탐색은 Studio origin으로 제한하고, Python 브리지와 WebView2의 호스트 객체를 비활성화한다. 웹 메시지는 [파일 드롭](architecture-distribution.md#파일-드롭)의 경로 확인과 작업 완료 알림에만 사용한다.
- `/api/**`, `/agent/**`, `/excel-agent/**`와 모든 WebSocket은 쿠키, `Host`, `Origin`을 검증한다. 개발 서버도 같은 경로를 프록시한다. 다른 웹사이트가 로컬 터미널에 접속하는 것을 막기 위함이다.
- 개발 모드(`--dev`)에서는 Vite(5173) origin을 추가로 허용한다.
- `sds`는 실행 중인 서버의 `127.0.0.1:<port>` REST API에 별도 `Authorization: Bearer <token>`을 보낸다. 브라우저 사용자가 설정에서 발급하거나 폐기한다. 서버 메모리에 조회 토큰 하나를 두고 재발급·폐기·재시작 시 이전 토큰을 무효화한다. 발급 응답에서만 토큰과 실제 API 포트를 돌려준다. CLI에는 `SDS_TOKEN` 환경 변수 또는 숨김 입력으로 전달한다. Studio가 만드는 터미널·실행 프로세스의 환경에서 `SDS_TOKEN`을 제거한다.
- 조회 토큰은 `GET /api/studio/projects`, `GET /api/studio/terminals`, `GET /api/studio/environments`, `GET /api/studio/environments/{id}/disks`에만 허용한다. 기존 Host·Origin·Fetch Metadata 검사를 같이 적용한다. Authorization 헤더가 있으면 브라우저 쿠키로 권한을 올리지 않는다. 산출물 관리·실행·배포, 허용 디스크 변경, 승인 응답, 토큰 관리, 터미널 출력과 WebSocket은 기존 사용자 세션이 필요하다. 에이전트 `artifact_run`의 승인·원격 접속 판정은 7.5를 따른다.
- 한계:
  - 외부 브라우저용 토큰은 서버가 도는 동안 여러 번 쓸 수 있다. 다른 브라우저에서 열거나 만료된 세션을 다시 시작할 때 사용한다. 따라서 이 토큰을 본 사람은 서버가 도는 동안 세션을 만들 수 있다.
  - 외부 브라우저 전용 모드와 `--no-browser`에서는 토큰이 실행 콘솔에 출력된다. 외부 브라우저로 연 주소는 브라우저 방문 기록에 남을 수 있다.
  - snap이나 Flatpak으로 격리된 브라우저는 임시 디렉터리를 읽지 못할 수 있다. 이때는 `TMPDIR`을 브라우저가 읽을 수 있는 곳으로 지정하거나, 콘솔의 주소를 주소창에 붙여 넣는다.

### 4.2 REST (`/api/studio`)

[프로젝트와 워크트리](architecture-rest.md#프로젝트와-워크트리) · [실행 환경과 터미널](architecture-rest.md#실행-환경과-터미널) · [산출물](architecture-rest.md#산출물) · [Provider와 모델](architecture-rest.md#provider와-모델) · [초기화와 기타 요청](architecture-rest.md#초기화와-기타-요청)

기능별 추가 경로와 요청 제약은 [파일·변경분 및 배포](architecture-workspace.md), [VM·SSD](architecture-vm.md),
[Git](architecture-git.md), [DB](architecture-db.md), [Excel](architecture-excel.md), [업데이트](architecture-distribution.md)에서 관리한다.

오류는 `{ "error": { "code", "message" } }`와 적절한 HTTP 상태로 반환한다.

### 4.3 WebSocket

클라이언트의 `ReconnectingSocket`은 이벤트와 터미널 연결에서 4401·4403을 세션 종료로 처리한다.
핸드셰이크가 두 번 이상 연속으로 실패하면 `sessionCheckFor`로 인증을 확인한다. 연결에 성공하면 실패 횟수를 초기화한다.
일반 종료·터미널 소멸·프로세스 종료에 따른 재연결 중단은 `TerminalSocket`에서 판단한다.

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

같은 Studio와 Workspace에서 세션 ID로 대화를 이어 간다. Provider를 바꿔도 세션과 기록 목록은 유지한다. Dev·SSD에서는 기존 SQLite 파일들을 한 목록으로 읽고 각 대화는 처음 만든 파일에 계속 저장한다. Claude는 일치하는 로컬 CLI 기록이 확인되면 그 세션을 복원하고, 없으면 저장된 대화와 압축 요약을 참고한다. Codex는 같은 계정·작업 폴더·도구 구성에서 확인된 스레드를 다시 열며, 새 스레드와 Local LLM도 같은 대화 기록으로 요청을 구성한다. 긴 도구 출력 때문에 이전 턴 전체가 빠질 때는 예산 안에서 최근 사용자 요청과 답변을 발췌한다. 새 대화에는 이전 기록을 넘기지 않는다. 같은 세션에서 다른 Provider의 메시지 전송·압축·삭제가 겹치면 409로 거부한다. Excel은 결과 값 공유를 켜고 요청한 대화를 다른 Provider에게 전달하기 전에 별도로 동의를 받는다.

agent-loom API를 `/agent/{workspace_id}/{provider_id}` 아래에 마운트한다. chat-ui는 `createHttpAgentClient({ baseUrl: "/agent/<ws>/<provider>" })`로 접속한다. 앱의 생성과 정리는 [AgentHub](architecture-agent.md#6-agent-연동)가 맡는다.

Local LLM의 컨텍스트 미터는 agent-loom의 주 모델 `usage.input_chars`가 있으면 마지막 요청의 입력 구성을 마우스 오버와 키보드 포커스로 보여 준다. 시스템 프롬프트·도구 정의·사용자·어시스턴트·도구 결과의 토큰 추정치는 서버의 전체 사용량 및 입력 예산과 구분한다. Studio에서 요청을 다시 구성하거나 모델을 추가 호출하지 않는다.

다음 자식 세션 조회 규칙은 SSD·Dev의 SQLite 대화에 적용한다.

- 대화 기록과 이전·다음 대화 제스처가 사용하는 세션 목록은 개수 제한 전에 `delegation`이 있는 모든 자식 세션을 제외한다. 기존 기록도 같은 기준을 적용한다.
- 위임으로 시작한 자식 세션은 부모 Workspace·Provider 마운트의 `GET /api/sessions/{id}`로 읽는다. 다른 Provider로 위임한 기록도 실행을 시작한 부모 마운트에 저장한다. Provider 변경 후 자식 기록을 읽을 때는 GET 요청의 `X-Studio-Parent-Session`이 실제 부모 세션 ID와 일치해야 한다. 응답 `delegation`에는 부모 세션·Run·호스트 도구 호출 ID와 자식 Run ID가 들어 있다. 자식 세션에서는 메시지 전송과 압축을 거부하며 실행 중에는 부모 Run으로 취소한다. 부모 채팅에서 기록을 읽기 전용으로 연다.

- 하위 경로와 응답은 agent-loom API 그대로다(`/api/sessions`, `/api/sessions/{id}/messages`(SSE), 승인, [질문·계획](architecture-agent-chat.md#62-질문계획할-일) 응답(`/api/sessions/{id}/runs/{run_id}/inputs/{request_id}`, 6.2), 취소, `/api/runtime`).
- [실행 중 끼어들기](architecture-agent-chat.md#67-실행-중-끼어들기)는 `POST /api/sessions/{id}/runs/{run_id}/steer`를 사용한다.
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

가로 탭과 설정의 세로 탭은 `ui/Tabs.tsx`에서 방향키 순환과 Home·End 이동을 처리한다. 활성 탭의 접근성 속성은 `TabButton`에서 설정한다. 포커스 이동, 닫기와 이름 변경 규칙은 각 화면이 유지한다.

AppShell의 상단 탭은 Dev Studio(초기값), SSD Studio, Git Studio, DB Studio, Excel Studio 순서다.
각 탭 이름 앞에는 코드·드라이브·브랜치·데이터베이스·스프레드시트 아이콘을 표시하고 선택한 탭의 아이콘을 강조한다. 창 너비가 1440px 이하면 공통 접미사 Studio를, 900px 이하면 아이콘도 생략한다. 접근성 이름은 유지한다.
프로젝트·Workspace 선택, 패널 너비와 접힘, 설정은 공유한다. 기본 너비는 창 너비에 따라 왼쪽 프로젝트 16%(200~290px), 오른쪽 패널 27%(300~480px)로 조절한다. 앱을 열면 이전 배치에 상관없이 두 패널을 기본 너비로 펼친다. 패널을 조절하거나 접은 상태는 현재 창에서만 유지한다. 기본 배치는 좁은 창에서 중앙 작업 영역 360px을 확보할 수 있도록 줄어들며, 창을 넓히면 기본 너비로 돌아온다. Dev와 SSD는 셸과 편집기·파일 탭·Git 검토를 공유한다.
대화는 Studio별로 유지한다. 숨은 화면은 포커스를 받지 않고 전환만으로 실행을 취소하지 않는다.
SSD 전용 버튼과 터미널 환경은 SSD에서만 표시한다. DB와 Excel 작업에는 SSD 셸이나 파일 도구를 연결하지 않는다.

Dev와 SSD는 중앙 전체에 터미널을 표시하고 오른쪽에서 에이전트 대화를 연다. 편집기·변경분·계획 크게 보기는 중앙의 터미널 자리에 열린다.

Dev·SSD·DB·Excel 에이전트는 공통 헤더, 대화 패널과 [모델 설정](architecture-loom.md#23-agent-loom에-필요한-확장)을 사용한다.
DB와 Excel은 작업 대상을 선택하면 SSD와 같은 우선순위로 사용 가능한 Provider를 고른다.
사용자가 고른 Provider를 우선하고, 처음에는 Codex를 우선한 뒤 목록 순서를 따른다.
직접 조회는 중앙 작업 화면에서 수행한다.

네 Studio에서 에이전트 요청이 성공하면 Studio 이름과 요청 제목을 담은 완료 알림을 표시한다.
Windows 내장 창은 다른 앱 사용 중에도 화면 작업 영역 오른쪽 아래에 포커스를 가져오지 않는 최상위 창으로 표시한다.
Windows가 전체 화면 게임이나 프레젠테이션 등으로 알림을 제한하거나 다른 앱의 전경 창이 모니터 전체를 덮으면
최상위 창을 숨기고 Studio 안에서만 표시한다. 제한이 풀리면 아직 닫지 않은 최신 목록을 다시 표시한다.
일반 브라우저에서는 브라우저 창 오른쪽 아래에 표시한다. 기록 조회, 실패, 취소에는 추가하지 않는다.
X는 하나만 닫고 왼쪽의 알림 끄기는 모두 닫는다. 설정 → 일반의 작업 완료 알림과 같은
`ssd-studio.preferences`의 `completionNotifications`(기본 켜짐)를 사용하며 꺼진 동안의 알림은 쌓지 않는다.
시간 경과, 새 알림, 일반적인 대화 전환으로 지우지 않으며 새로 고침과 창 종료 시 비운다.
Studio origin에서만 WebView2에 `studio-completions:` 뒤에 `{revision,items,theme}`를 JSON으로 보내 목록을 동기화한다. items는 최신순 `{id,heading,title}` 배열이다.
theme은 현재 적용된 `dark` 또는 `light`이며 생략하면 `dark`로 표시한다. 테마가 바뀌면 기존 알림도 다시 그린다.
내장 창과 브라우저는 폭 340px의 둥근 카드에 완료 아이콘, 두 줄의 텍스트, 알림 끄기와 닫기 아이콘을 표시한다.
내장 창은 `{type:"studio-completion",action:"open"|"dismiss"|"disable",id}`를 돌려주며 열기에서만 Studio를 활성화한다.
목록 처리 결과는 `{type:"studio-completions-status",revision,shown:boolean}`으로 알린다. 최신 목록에 응답이 없거나 표시가 실패하면 창 안에 표시한다. 내장 알림이 떠 있어도 키보드로 창 안의 알림에 접근할 수 있다.
브라우저와 Windows 내장 창 모두 알림 본문을 누르면 해당 알림만 닫고 해당 Studio의 대화 패널을 펼친다. Dev·SSD는 프로젝트·Workspace·Provider·세션으로
대화를 찾아 열며 워크트리로 복사가 끝나면 새 세션을 가리킨다. DB·Excel은 현재 대화가 바뀌었으면
작업 대상과 권한을 바꾸지 않고 해당 Studio에서 완료된 세션을 읽기 전용으로 연다. DB·Excel은
메모리에만 대화를 보관하므로 설정 변경이나 캐시 정리로 서버 세션이 사라지면 기록 조회 실패를 표시한다.
네 Studio의 Codex는 스트림 연결이 끊긴 경우에도 같은 요청의 완료를 재연결 과정에서 확인하면 한 번 알린다.

대화를 위로 스크롤하면 입력란 위에 최신 메시지로 이동하는 원형 아래 화살표를 표시한다.
에이전트 답변 원문과 Markdown 코드 블록을 복사하는 아이콘은 각각 내용 아래에 둔다.

설정 → 일반의 **마우스 제스처**는 기본으로 켜져 있고 브라우저의 `ssd-studio.preferences`에
`mouseGestures`로 저장한다. 켜면 네 Studio의 에이전트 영역에서 마우스 오른쪽 버튼을 누른 채
아래로 곧게 그어 놓으면 현재 대화의 최신 메시지로 이동하고, 아래로 그은 뒤 오른쪽으로
꺾어(ㄴ) 놓으면 현재 패널의 **새 대화**(`/clear`)가 실행된다.
대화 기록이 있는 Dev·SSD Studio에서는 왼쪽으로 그으면 이전(더 오래된) 대화로,
오른쪽으로 그으면 다음(더 최근) 대화로 이동한다. 현재 Workspace의 대화 기록 순서를
따른다. 아직 기록에 없는 초안과 작업은 기록보다 앞에 두며 빈 새 대화에서는 왼쪽으로 가장 최근 대화를 연다.
목록 끝에서는 멈춘다. 대화 기록에서 선택할 때와 같이 기존 패널과 실행 중인 작업을 유지한다.
제공자를 사용할 수 없으면 실행 중이거나 응답 대기 중인 대화만 이동 대상으로 삼는다.
`useConversationHistory`는 Workspace별 세션 ID와 패널 키를 연결하고 서버의 제목과 순서를 관리한다.
각 패널이 목록을 요청할 때 `onSessionListStart`에서 응답 처리 함수를 받는다. 사이드바는
Workspace별로 마지막에 반영한 요청이나 삭제보다 앞서 시작한 목록 응답을 무시한다.
기록에 없는 패널은 처음 열린 순서로 이동한다. 캐시에서 빠졌다 돌아와도 순서가 바뀌지 않는다.
`ChatPanel.onImageDraftChange`로 이미지 첨부 여부를 받아 이미지만 있는 초안도 이동 대상에 넣고 첨부가 있는 동안 해당 패널을 캐시에서 제거하지 않는다.
일반 우클릭은 기존 메뉴를 유지한다. Esc를 누르거나 패널을 벗어나면 취소된다.
