# SSD Studio 아키텍처 및 MVP 계약

이 문서는 SSD Studio의 구조와 모듈 간 계약을 정의한다. 인터페이스를 바꿀 때는 이 문서를 먼저 고친다.
향후 계획은 [roadmap.md](roadmap.md)에 둔다.

## Dev Studio

두 Hub는 공유 터미널의 입력 기록(`TerminalInputs`)을 함께 쓴다. Dev에서는 기존 시스템 디스크 캐시와 명시적인 원시 장치·볼륨 파괴 명령을 기준으로 강제 승인하며, 디스크를 새로 조회하지 않는다. 도구별 쓰기 규칙 없이 인수만으로 분류한 작업(`DeviceOp.argument_only: bool = False` 값이 참)과 일반 SSH 호출만으로는 강제 승인을 요구하지 않는다.

- Dev의 작업 루트는 선택한 Workspace다. Runtime Context는 Workspace 경로와 브랜치를 우선 표시하고 등록 프로젝트의 원본 절대 경로는 별도로 넣지 않는다. Dev의 로컬 `exec_command`에서 생략한 cwd와 상대 cwd 모두 이 루트를 기준으로 한다. 파일 도구의 기존 루트 제한은 유지한다.
- Dev의 기본 실행 환경은 같은 Workspace에서 사용자가 보고 있는 유효한 실행 중 셸의 환경이다. 로컬·WSL 터미널은 시작 경로가 Workspace나 그 하위 폴더로 지정된 경우에만 기본 대상으로 삼는다. 유효한 터미널이 없으면 사용 가능한 첫 로컬 셸을 선택하며 다른 환경으로 자동 전환하지 않는다. 기본 Context와 `terminal_list`에는 그 환경만 표시한다. 다른 환경을 지정한 요청에 한해 `terminal_list(include_other_environments=true)`로 전체 환경과 공유 터미널을 조회할 수 있다. 파일 루트는 실행 환경에 따라 바뀌지 않는다.
- 이 기본값은 모델에 제공하는 안내다. 대상 전환 자체로 별도 승인을 요구하지 않는다. 기존 도구 권한과 위험 명령 승인 정책은 유지한다.

Dev 대화와 메모리는 각 저장소의 `dev-<workspace_id>` 디렉터리에 둔다. 활성 Dev 대화의 `tool_call_completed` 스트림에서 성공한 `preview_open`의 JSON 결과(`url`)를 읽는다. 다른 대화나 기록 재생에서 자동 탐색하지 않는다.

- 상단 탭 순서는 Dev(시작 시 선택), SSD, Git, DB, Excel이다. Dev와 SSD는 프로젝트·Workspace, 파일 편집, Git 검토, 셸 터미널을 공유한다. Dev에서는 VM·디스크 UI와 관련 조작, 환경 그룹을 노출하지 않는다. 개발용 중앙 화면은 터미널·파일·변경분·계획을 제공하고 Windows에서 별도 Edge 새 창(9.8)을 연다.
- Dev의 대화는 SSD와 동일한 URL 구조를 별도 `/dev-agent` 아래 제공한다. 별도 AgentHub와 세션·메모리·화면 상태로 대화를 분리한다. `WorkspaceScope.dev`는 서버에서 고정한다. 공용 영어 개발 지시와 위임 선호, 프로젝트 지시를 유지하고 제품별 지시·도구·컨텍스트(디스크, VM, DB, Excel)는 넣지 않는다. 일반 개발용 파일·셸·위임 도구를 제공한다.
- Dev의 호스트 셸 도구와 일반·모두 허용 모드의 Claude 자체 셸은 일상적인 개발 명령·불명확한 장치 판정만으로 강제 승인을 요구하지 않는다. 명확한 시스템 디스크 변경에는 모두 허용에서도 승인을 요구한다. SDK 자체 제약과 공유 터미널 입력 무결성 검사는 유지한다. 임의 코드나 SDK 내부 실행까지 가로채는 격리 경계는 아니다.
- Dev 에이전트는 `preview_open(url)`로 Edge 새 창에서 테스트할 주소를 제안한다. 브라우저 자동화 테스트는 프로젝트의 테스트 도구와 셸을 활용한다.

## 1. 기존 agent-loom 분석 요약

| 영역 | 현재 상태 | SSD Studio에서의 처리 |
|---|---|---|
| Python 패키지 | uv workspace. `agent-loom-core/openai/claude/mcp/network`, `agent-loom-server`(FastAPI REST+SSE), `agent-loom-desktop` | path source(editable)로 그대로 의존 |
| Provider | Codex(`CodexRuntime`), Claude(`ClaudeCodeRuntime`), Local LLM(`LocalLLMRuntime`), OpenAI 호환(`OpenAICompatibleProvider`+`LoopAgentRuntime`), Mock | Mock은 테스트 전용 |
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

Dev·SSD의 Workspace 파일 도구(`fs_*`)는 Local LLM과 OpenAI 호환 런타임에만 등록한다. Codex와 Claude Code는 자체 하네스로 로컬 파일을 조회하고 편집한다. 두 런타임에서 Local LLM에 위임하면 Local 자식만 읽기 전용 파일 도구를 받는다.

Workspace의 `fs_edit`는 agent-loom의 계약을 따른다. `path`와 단일 `old_string`·`new_string` 또는 `edits` 배열을 받는다. 배열은 같은 파일의 원본에서 각 위치를 찾고 전부 적용하거나 전부 거부한다. 승인 게이트가 `ask`이면 배열 전체에 한 번만 승인을 요청하고, `bypass`이면 일반 파일 편집의 승인 절차를 생략한다. 승인 카드에는 실제 치환 범위의 변경 요약을 표시한다. 승인 대기 중 원본이 바뀌거나 저장 직전 변경이 감지되면 거부한다. 검색 실패 시 승인 게이트를 통과하고 같은 작업 공간의 `fs_read`도 허용된 경우에만 OpenCode 방식으로 가까운 원문이나 이미 적용되었을 가능성을 안내한다. 이 안내는 치환 범위에 영향을 주지 않는다. 검색 오류에는 중복 일치 수나 검색에 실패한 `edits` 항목의 위치를 표시한다. Codex·Claude 자체 도구와 읽기 전용 위임에는 적용하지 않는다.

- 단일·일괄 모두 [OpenCode](https://github.com/anomalyco/opencode/blob/9161ad38e2d982a393acfc00117d74e246364631/packages/core/src/tool/plugin/edit.ts)처럼 줄바꿈을 통일한 정확 일치 → 따옴표·대시·특수 공백 변형 → 전체 줄의 끝 공백 차이 순으로 찾는다. 처음 성공한 단계의 겹치지 않는 일치만 센다. 단일 치환에서 `replace_all=true`를 지정하면 그 단계의 모든 일치를 바꾼다. 승인 카드에는 전체 일치 수와 실제로 바뀌는 첫 구간의 예시만 표시한다. 나머지 구간은 예시와 따옴표나 공백이 다를 수 있다. 두 문자열이 CR 문자만 다르면 원문의 줄바꿈을 직접 치환한다.
- [Pi](https://github.com/earendil-works/pi/blob/295ba95efc37a1096fe9aea1f6ee518447968008/packages/coding-agent/src/core/tools/edit-diff.ts)처럼 배열의 각 항목은 원본에서 유일해야 하고 서로 겹치면 안 된다. 반복 구간은 양쪽 문자열에 문맥을 추가해 구별한다. 일치 범위 안은 입력한 새 텍스트로 바꾸며 범위 밖의 표기와 줄바꿈은 유지한다.
- 줄 지정, 들여쓰기 재작성, 내부 공백 보정, 매칭 방식 선택, 예상 횟수와 읽기 버전 인자는 제공하지 않는다. 승인 전 읽기 이후의 변경은 별도로 감지하지 않는다.

### 2.3 agent-loom에 필요한 확장

에이전트 대화는 chat-ui의 `renderUserMarkdown`을 켠다. 입력창은 Markdown과 Excel에서 복사한 탭 구분 표를 원문 편집란 위에 미리 보여 준다. 전송한 사용자 메시지와 대화 기록도 같은 방식으로 표시한다. Excel이 이미지와 함께 제공한 표는 텍스트를 우선한다. 셀 값은 서식 없이 표시하고 클립보드 HTML은 메시지에 넣지 않는다. 기존 텍스트 전송·저장 형식을 유지한다.

Dev·SSD·DB·Excel의 대화와 입력창에서 사용자가 붙여넣은 이미지와 응답에 포함된 이미지의 썸네일을 클릭하면 확대 창을 연다. Dev·SSD는 `ChatPanel.resolveImageUrl`로 Markdown 이미지와 에이전트가 읽거나 생성한 이미지 경로를 현재 Workspace의 이미지 API에 연결한다. 작업공간 경로는 파일의 현재 내용을 보여 준다. 외부 URL을 자동으로 요청하지 않는다. DB·Excel은 작업공간 이미지 파일 접근을 제공하지 않는다.

에이전트 대화의 일반 메시지 입력창은 chat-ui의 `allowImagePaste`를 켠다. 클립보드의 화면 캡처 또는 복사한 이미지 파일(PNG·JPEG·WebP·GIF, 메시지당 최대 4장, 원본 합계 5 MiB)을 붙여넣으면 전송 전에 미리 보고 개별 삭제할 수 있다. 텍스트 없이도 전송한다. 실행 중 추가 지시에는 이미지를 받지 않는다. 첨부 초안은 패널 메모리에만 두고, 전송한 이미지는 세션 기록에 저장한다. 전송 형식은 agent-loom의 `images` 계약을 따른다. OpenAI 호환·로컬 모델은 이미지 입력 지원 여부가 모델과 서버에 달려 있다.

에이전트 명령 고정(9.4)은 chat-ui의 Tool 호출 줄에 호스트가 정한 동작 버튼을 붙여야 한다. chat-ui는 SSD Studio를 모르므로 Tool 이름·인자·결과를 받아 버튼 목록을 돌려주는 범용 확장점을 둔다. agent-loom 구현과 함께 agent-loom `docs`와 chat-ui README에 같은 계약을 적는다.

```ts
// @agent-loom/chat-ui (index.ts에서 export)
export interface ToolCallActionTarget {
  toolName: string;              // 이벤트의 Tool 이름 그대로 (ToolCallViewItem.toolName)
  callId: string;
  arguments: string;             // 원본 JSON 문자열 (ToolCallViewItem.arguments)
  parsedArguments: Record<string, unknown> | null;  // JSON 객체로 읽히면 그 값, 아니면 null
  status: ToolCallViewStatus;    // "pending" | "success" | "error" | "interrupted"
  result: string | null;
  sessionId: string | null;      // 패널이 지금 보여 주는 대화
}

export interface ToolCallAction {
  id: string;                    // 한 호출 안에서 고유. React key
  label: string;                 // 버튼 글자이자 접근 가능한 이름 (예: "고정")
  title?: string;                // 툴팁. 접근성 설명에도 싣는다
  icon?: ReactNode;
  disabled?: boolean;
  onSelect: () => void;
}

interface ChatPanelProps {
  // …기존 props
  /** Tool 호출 줄을 렌더링할 때 부른다(횟수 무관). 빈 배열이나 undefined면 버튼이 없다. */
  getToolCallActions?: (call: ToolCallActionTarget) => readonly ToolCallAction[] | undefined;
}
```

동작:

- `ChatPanel` → `MessageList` → `TurnView` → `ToolGroup` → 호출 줄(`ToolCallRow`)까지 그대로 내려보낸다. prop이 없으면 지금 화면과 DOM이 같다.
- 버튼은 호출 줄의 펼침 버튼(`alc-tool-row`)의 형제 요소로 줄 오른쪽 끝에 둔다(버튼 안에 버튼을 넣지 않는다). 누르면 `onSelect`만 부르고 줄을 펼치거나 접지 않는다. 키보드로 닿을 수 있다. 접근 가능한 이름은 언제나 `label`이고, 접근성 설명(`aria-describedby`)은 Tool 이름과 `title`이다. `title`은 툴팁이기도 하다. 한 호출에서 `id`가 겹치면 처음 것만 그리고 개발 모드에서 콘솔에 경고한다. 스타일은 chat-ui 테마(`alc-` 클래스, 밝음·어두움)를 따른다.
- 호출 줄은 Tool 묶음(`ToolGroup`)을 펼쳤을 때 보인다. 묶음 요약 줄에는 버튼을 두지 않는다.
- 실시간 Run의 호출과 대화 기록에서 불러온 호출 모두에 같은 규칙으로 부른다. 상태가 바뀌면(`pending` → `success`) 다시 부른다.
- 렌더링 중에 몇 번이든 불릴 수 있다. 콜백은 순수하고 가벼워야 하며 부수 효과는 `onSelect`에만 둔다.
- `ToolGroup`·`TurnView`의 `memo` 비교에 `getToolCallActions`의 동일성을 넣는다. 호스트는 `useCallback`으로 고정하고, 결과를 바꾸는 상태(예: `claude_shell_environments`, 진행 중 저장 여부)가 바뀔 때만 동일성을 바꾼다.
- 콜백이 예외를 던지면 그 호출 줄에는 버튼이 없고 대화 화면은 그대로 돈다. 예외는 비동기로 다시 던져 콘솔·오류 보고에 남긴다.
- `sessionId`는 호출을 그리는 시점에 패널이 보여 주는 대화 id다(새 대화 전이면 null).
- chat-ui는 버튼을 눌러도 서버나 에이전트에 아무것도 보내지 않는다. 동작은 전부 호스트가 한다. 에이전트는 이 확장점을 볼 수도 부를 수도 없다.
- Tool 이름과 인자는 이벤트에 실린 값 그대로다. chat-ui는 인자를 다시 가리거나 복원하지 않는다. Claude Runtime(`agent_claude/_convert.py`)은 호스트 Tool을 등록 이름(`exec_command`)과 원본 인자로 기록하고, Claude 자체 Tool은 SDK 이름(`Bash`, `PowerShell`)으로 기록한다. 승인 채널이 있는 Run에서는 자체 Tool 인자를 표시 허용 목록(`_permissions.preview`)으로 줄인 값을 싣는다(9.4). 호스트는 `mcp__host__exec_command` 꼴도 `exec_command`로 받아야 한다.
- agent-loom 테스트(vitest): prop이 없으면 버튼이 없다, 돌려준 버튼만 해당 호출 줄에 보인다, 누르면 `onSelect`가 불리고 줄이 펼쳐지지 않는다, 인자가 JSON 객체가 아니면 `parsedArguments`가 null이다, 상태가 바뀌면 다시 불린다, 대화 기록에서 불러온 호출에도 보인다.

에이전트 패널에는 Provider 선택 컨트롤이 따로 없다. 모델 설정 팝업(chat-ui `RuntimePicker`)의 Provider 탭에서 고른다.
`components/agent/AgentProviders.tsx`에서 기본 선택, 그룹 구성, 사용 불가 표시를 공유한다.
Dev·SSD의 `AgentSidebar`만 그룹 구성에 프로젝트·Workspace별 활동을 전달하고,
DB·Excel의 `useStudioAgentPicker`는 작업 중 전환 제한을 적용한다.
이를 위해 chat-ui에 다음을 더했고, 계약은 agent-loom `docs/chat-ui-design.md` 8.8에 있다.

- `providers`: 탭과 그룹별 Provider 목록, 활성 Provider(`groups`, `selected`), `onSelect(providerId, source)`. `source`는 전환에 쓴 컨트롤이다(`"tab"` | `"list"`).
- `open`·`onOpenChange`: 호스트가 팝업 열림을 제어한다. Provider마다 패널이 따로 있어서, 전환한 뒤 새로 보이는 패널의 팝업을 열린 채로 둔다.
- `focusOnOpen`: 열릴 때 포커스 대상이다(`"model"` | `"provider"` | `"provider-row"`). 전환한 뒤에는 사용자가 누른 탭이나 Provider 행에 포커스를 둔다.
- `catalog: null`과 `status`·`error`·`onRetry`: 모델 설정을 불러오는 중이거나 실패했거나 없을 때도 팝업이 열려서 다른 Provider로 바꿀 수 있다.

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
| `EventBus` | 상태 변경 알림(`projects_changed`, `terminals_changed`, …) |

컨테이너에 넣지 않는 함수:

- `services/dialogs.py`의 `pick_folder(initial: Path | None, title: str, *, cancel: threading.Event | None = None) -> Path | None`: 서버 기계에 Windows 탐색기 형식 폴더 선택 창을 띄우고 고른 폴더를 돌려준다. 취소하면 None. 블로킹 호출이다(REST는 `asyncio.to_thread`로 부른다, 4.2). 서버가 사용자 데스크톱에서 `127.0.0.1`로만 돌기 때문에(4.1) 이 창이 브라우저를 쓰는 사용자 화면에 뜬다.
  - 구현: 표준 라이브러리 ctypes로 같은 프로세스에서 COM `IFileOpenDialog`를 부른다. `FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST | FOS_NOCHANGEDIR`(서버의 현재 디렉터리를 바꾸지 않는다)이고, 결과는 `IShellItem::GetDisplayName(SIGDN_FILESYSPATH)`다. 탐색기와 같은 화면이라 주소 표시줄에 경로를 입력하거나 붙여 넣을 수 있다.
  - 받아들인 위험: 같은 프로세스의 `IFileDialog`는 다른 데스크톱 앱의 파일 창처럼 설치된 제3자 셸 확장(미리 보기, 아이콘 오버레이, 클라우드 동기화 등)을 서버 프로세스에 불러온다. 확장이 죽으면 서버도 함께 죽는다. 문제가 생기면 대화 상자만 자식 프로세스에서 띄우는 방식으로 바꾼다.
  - 쓰지 않는 것: 새 의존성, PowerShell `Add-Type`(회사 PC의 Constrained Language Mode가 막는다), tkinter(exe 번들에서 뺐다, 10절), 옛 트리 대화 상자(`SHBrowseForFolder`, .NET Framework `FolderBrowserDialog`).
  - 스레드: 호출마다 전용 스레드에서 `CoInitializeEx(COINIT_APARTMENTTHREADED)`부터 `CoUninitialize`까지 하고, 끝날 때까지 기다린다. 그 스레드는 모니터별 DPI(PMv2)로 창을 만든다.
  - 처음 폴더: `initial`이 있는 디렉터리의 절대 경로면 그 폴더에서 연다(`SetFolder`). 아니면 무시하고 Windows 기본 위치에서 연다.
  - 앞에 띄우기: 서버는 사용자 입력을 받지 않은 백그라운드 프로세스라 포그라운드 잠금에 걸린다. 그대로 열면 창이 브라우저 뒤에 숨는다(이 PC에서 확인했다). 그래서 보이지 않는 `WS_EX_TOPMOST | WS_EX_TOOLWINDOW` 소유자 창을 `Show`에 넘겨 대화 상자를 최상위 띠에 띄운다. 소유자 창은 그 스레드에서 만들고 없애며, 작업 표시줄 버튼은 없다. 소유자 창을 만들지 못하면 열지 않고 `UnavailableError`다(소유자 없이 열면 브라우저 뒤에 숨고 취소 신호도 닿지 않는다).
  - 위치와 포커스: 보이기 직전(`WM_SHOWWINDOW`. 스레드 `WH_CALLWNDPROCRET` 훅으로 받는다)에 대화 상자 창을 기억하고, 마우스 포인터가 있는 모니터의 작업 영역 가운데로 옮기고 훅을 뗀다(창이 저장해 둔 위치 대신). 훅을 걸지 못했으면 타이머가 소유자의 활성 팝업(`GW_ENABLEDPOPUP`)으로 찾는다. 훅과 타이머는 `Show`를 감싼 `try`/`finally` 안에서 걸고 뗀다. 보이면 `SetForegroundWindow`로 포커스를 준다. 거부되면 지금 포그라운드 창(방금 사용자가 누른 브라우저)의 입력 스레드에 잠깐 붙어(`AttachThreadInput`) 다시 시도하고 바로 뗀다. 그래도 거부되면 최상위로 보이기만 한다. 이미 취소 신호가 왔으면 포커스를 가져오지 않는다.
  - 취소 신호: `cancel`이 설정되면 열린 창에 `WM_COMMAND(IDCANCEL)`(Esc 키와 같은 명령)을 보내 닫는다. 0.1초 타이머로 확인하고, 창이 띄운 상자(오류 메시지 등)가 있으면 그것부터 닫히므로 닫힐 때까지 1초마다 맨 위 활성 창에 다시 보낸다. `IFileDialog::Close`는 이 타이머에서 부르면 `S_OK`만 돌려주고 창을 닫지 않아 쓰지 않는다.
  - 오류: Windows가 아니면 `UnsupportedError`(501 `unsupported`), COM 호출이 실패하면 `UnavailableError`(503 `unavailable`, HRESULT 포함)다.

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
| POST | `/dialogs/folder` | `{initial?}` → `{path: string \| null}`. 서버 기계에 폴더 선택 창(3.2 `pick_folder`, 제목 "폴더 선택 - SSD Studio")을 띄우고, 사용자가 고르거나 취소할 때까지 응답하지 않는다. 취소하면 `path: null`. `initial`(32,767자 이하)은 앞뒤 공백을 지우고, 있는 디렉터리의 절대 경로일 때만 처음 폴더로 쓴다. 한 번에 하나만 연다: 열려 있는 동안 온 요청은 409 `dialog_open`. Windows가 아닌 서버는 501 `unsupported`. 브라우저가 요청을 버리면(폼이 사라짐, 새로 고침. 0.5초마다 연결 끊김을 확인한다) 열린 창을 취소로 닫고, 창이 닫힐 때까지 잠금을 쥔다. 요청 작업이 취소되거나(서버 종료) 기다리다 예외가 나도 창을 닫고, 닫힐 때까지 최대 5초 잠금을 쥔다. 요청이 버린 창의 오류는 응답으로 갈 곳이 없어 로그에 남긴다. 서버를 정상 종료(Ctrl+C)할 때도 요청 유예 시간이 지나면 열린 창의 취소를 요청한다. 화면은 프로젝트 추가 폼의 "찾아보기…" 단추다. `/bootstrap`의 `host.os`가 `windows`일 때만 보인다. 누르면 응답이 올 때까지 단추가 진행 중(비활성)이고, 그동안 경로 칸은 읽기 전용이고 등록은 막힌다. 취소 단추와 Escape는 폼을 닫지 않고 요청을 중단해(`AbortSignal`) 서버가 열린 창을 닫게 한다. 폼이 사라져도(사이드바 "+") 요청을 중단한다. 중단 직후(서버가 끊김을 알아채고 창을 닫기 전, 1초 이내)에 다시 누르면 409일 수 있다. 고르면 경로 칸을 채우고 등록은 사용자가 누른다. 취소하면 그대로이고, 실패하면 폼의 다른 오류처럼 경로 칸 아래에 보인다. 처음 폴더는 경로 칸의 값(따옴표 제거)이다. 에이전트 Tool은 없다 |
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

agent-loom API를 `/agent/{workspace_id}/{provider_id}` 아래에 마운트한다. chat-ui는 `createHttpAgentClient({ baseUrl: "/agent/<ws>/<provider>" })`로 접속한다. 앱은 첫 요청 시 지연 생성한다.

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

## 5. Terminal

- PTY: Windows는 ConPTY(pywinpty), POSIX는 pty. 백엔드는 `PtyBackend` 프로토콜 뒤에 둔다. QEMU 시리얼은 같은 터미널 세션에 파이프 기반 `PtyProcess`를 연결한다(5.5).
- Windows에서 ConPTY가 시작한 셸은 이미 실행 중이므로 `ProcessTree(pid, suspended=False)`로 Job에 연결한다. 터미널을 닫을 때 `taskkill`이 목록을 얻은 뒤 만들어진 자식까지 Job을 닫아 정리한다. Job 할당 전 실행된 자식과 할당이 제한된 환경을 위해 기존 트리 종료도 유지한다. 일시 중지로 시작하는 일반 명령과 VM 시리얼은 기존대로 Job에 연결한 뒤 실행을 재개한다.
- 기본 SSH는 시스템 `ssh` 클라이언트를 PTY 안에서 실행한다. 비밀번호·패스프레이즈는 사용자가 터미널에 직접 입력하며 SSD Studio는 저장하지 않는다.
- 대화형 SSH 셸의 비밀번호 입력은 최초 포함 최대 5회다. 기본 OpenSSH에는 `NumberOfPasswordPrompts=5`를 준다. 공유 SSH에서는 같은 연결에서 password와 단일 비밀번호 keyboard-interactive 요청을 합산한다. 서버가 먼저 거절·종료하거나 로그인 제한 시간이 지나면 재접속하지 않는다.
- 공유 SSH의 `Terminal.ssh_password_attempt`는 입력 요청 중인 회차(1~5), 그 외에는 null이다. 터미널은 영문 입력을 기본으로 하는 마스킹된 비밀번호 입력란을 사용한다. `TerminalService.submit_ssh_password(terminal_id, attempt, data, remember)`는 현재 대기 중인 회차에만 한 번 전달하고, 늦거나 중복된 제출은 `ssh_password_expired`로 거절한다. 셸에 쓰지 않는다. 로그인 후 일반 터미널의 한글 입력은 그대로다.
- 사용자가 직접 연결 SSH 터미널을 열면 호스트 키 검증 뒤 Windows 자격 증명 관리자의 비밀번호를 한 번 시도한다. 비밀번호 입력란의 `ssh_password_can_save`가 참일 때 사용자가 저장을 선택하면 인증 성공 뒤 저장한다. 자격 증명은 등록 호스트 및 실제 주소·포트·사용자에 귀속된다. 저장한 값이 거절되면 수동 입력을 표시한다. SSH 호스트 설정에서 비밀번호를 지울 수 있다. 접속 설정 변경 및 호스트 삭제 시에도 지운다. OpenSSH 모드와 에이전트가 시작한 연결은 저장된 비밀번호를 자동 제출하지 않는다.
- SSH 호스트의 `shared_login`(기본 false, Environment에도 표시)을 켜면 OpenSSH의 유효 설정으로 주소·포트·사용자를 정한 뒤 직접 연결한다. 호스트 키를 확인한 직접 연결에 비밀번호 인증과 단일 비밀번호를 요구하는 keyboard-interactive 인증을 지원한다. 호환되지 않는 SSH 설정이면 터미널 종료 화면에 원인을 표시하며, `POST /terminals`의 `openssh: true`로 해당 탭을 기본 OpenSSH 방식으로 열 수 있다. 인증 입력은 셸 입력과 별도로 받아 제어권을 바꾸지 않는다. 에이전트 입력은 인증에 사용할 수 없으며 입력을 저장하거나 출력하지 않는다. terminal_list는 공유 로그인 대기·셸 시작·종료를 구분한다.
- 사용자가 **+** 또는 가상 머신 화면에서, 혹은 에이전트가 `terminal_open`으로 SSH 터미널을 열면 기존 저장 호스트도 자동 모드를 사용한다. OpenSSH의 유효 설정(`ssh -G`)으로 직접 접속할 주소·포트·계정을 결정한다. 그 값 외에는 OpenSSH 기본 설정과 같고 `known_hosts`에 서버가 등록되어 있으면 AsyncSSH로 셸·비대화형 명령·읽기 전용 디스크 조회·사용자 VM·파일 전송과 배포 채널을 한 연결에서 연다. 자동 모드는 키와 사용자 입력 비밀번호를 지원한다. 점프 호스트 등 별도 접속 설정이나 호스트 키 확인이 필요한 접속은 기본 OpenSSH를 사용한다. SSH 호스트 편집에서 `openssh_only`를 지정하면 자동 선택을 끌 수 있다. VM 상태 응답의 `error_code`가 `ssh_login_required` 또는 `ssh_public_key`이면 가상 머신 화면에서 같은 대상의 SSH 탭을 열거나 기존 공유 SSH 탭으로 이동할 수 있다.
- **+** 메뉴의 SSH 항목은 등록된 접속 대상을 표시한다. 직접 연결의 유효 설정을 확인하면 해당 터미널의 `environment.detail`에 `계정명@주소`를 표시하고 기본 포트가 아니면 포트도 덧붙인다. 비밀번호 프롬프트와 연결 완료 메시지에도 같은 대상을 표시한다.
- 내부 LaunchSpec의 shared_ssh는 셸과 같은 호스트의 비대화형 명령, 산출물 출력 캡처, 디스크 목록, 사용자 VM 작업, 파일 전송과 배포에 사용한다. 셸이 열린 동안 인증된 연결에서 각각 별도 채널을 연다. 셸 종료나 접속 설정 변경·삭제 시 재사용을 중단한다. 접속 설정을 바꾸기 전에 열린 터미널은 `host_changed`로 표시하며, 허용 디스크 화면에서 같은 호스트의 새 탭을 열 수 있다. 초기 SSH 실패 원인은 `ssh_start_error`에 표시한다. 사용자가 원격에 이미 있는 산출물을 새 탭에서 바로 실행하면 OpenSSH 설정과 별도의 인증을 사용한다.
- 세션은 서버에서 출력 링 버퍼를 유지한다. 재접속 시 재생하고, 에이전트는 ANSI를 제거한 텍스트를 읽는다.
- 대량 출력 중에도 Ctrl+C 등 입력이 처리되도록 이벤트 루프에 한 번에 넘기는 출력 크기를 제한한다. 화면 폭 이내의 일반 ASCII 줄은 일괄 처리할 수 있다. 원본 출력, 화면 줄 번호와 명령 표식 순서는 유지한다.

#### 터미널 탐색

- WSL 셸 생성 요청 중에는 현재 Workspace와 배포판에 대해 열기 진행 상태를 표시한다. 빠른 시작, + 메뉴와 종료된 탭에서 같은 요청을 중복 전송하지 않는다. 다른 Workspace나 배포판은 독립적이고, 성공하거나 실패하면 다시 열 수 있다. 기다리던 중 다른 탭이나 보기로 이동했으면 완료 시 현재 선택을 유지한다.
- Dev Studio는 탭 줄과 + 메뉴만, SSD Studio는 PC 목록과 해당 PC의 세션 탭만 제공한다. 보기 전환 버튼은 없다. SSD Studio의 **이 PC**에는 로컬과 WSL을 모은다. 등록된 SSH 호스트는 환경 ID별로 나누고, 등록이 사라진 세션도 닫을 수 있게 유지한다. VM 관리와 실행 파일 메뉴는 SSD Studio에서 유지한다.
- 두 Studio 모두 `terminalsForWorkspace`로 범위를 정하고 종료 후 닫지 않은 탭도 포함한다. `SelectionProvider`는 Dev 탭과 별도로 Workspace별 마지막 PC와 PC별 마지막 세션을 화면이 열린 동안 기억한다. `activeTerminal`은 실제 보이는 탭이며 빈 PC와 VM 화면에서는 null이다.
- SSD Studio에서 PC 행은 탐색용이다. 별도 체크박스로 사용 가능한 SSH 호스트를 최대 32개 선택한다. 선택한 PC에 각각 터미널을 열 때는 기존 `POST /terminals`와 SSH 인증을 사용한다. 선택 당시의 `connection_version`을 선택 필드로 받아 실제 실행 환경과 다르면 시작 전에 409로 거부한다. 일반 키 입력은 보이는 세션에만 보낸다.
- `SelectionProvider`의 `pcTargets`는 Workspace별 임시 선택이다. null은 일반 요청, 배열은 체크 시점의 `{id, version}` 목록이다. SSD 채팅의 새 요청은 선택 중에 저장 그룹이나 현재 탭 대신 위 환경 그룹 계약을 사용한다. 선택이 비거나 대상이 바뀌면 새 요청을 막고 다시 선택하거나 명시적으로 선택 모드를 끝내야 한다. 실행 중인 요청과 다른 Studio에는 적용하지 않는다.
- SSD 채팅에 전송 대기 중인 예약 메시지나 확인되지 않은 끼어들기가 있으면 같은 Workspace에서 PC 선택 변경과 종료를 잠근다. 마지막 대기 항목이 전송되거나 취소되면 해제한다. 빈 선택이나 만료된 선택으로 새 메시지를 예약할 수 없다.
- 보기와 호스트를 바꿔도 같은 세션의 xterm과 WebSocket을 유지한다. 입력 중재와 허용 디스크는 기존 세션 규칙을 따른다.

### 5.1 입력 중재

세션마다 `controller`(`none|user|agent`)가 있다.

- 에이전트 명령 실행 중(`agent`)에는 사용자 키 입력을 거부하고 `input_rejected`를 보낸다. UI는 "에이전트 실행 중"과 [제어권 가져오기]를 표시한다.
- 공유 POSIX 셸에서 에이전트 명령에 sudo가 있고 실행 시작 표식 이후 현재 커서 줄이 sudo 인증 요청으로 보이면 명령을 중단하지 않고 즉시 controller=user로 바꾼다. Terminal.sudo_prompt가 true인 동안 탭과 배너에 사용자 확인 필요를 표시한다. 화면 문자열은 인증 주체나 입력 숨김을 보증하지 않는다. 사용자가 호스트·명령·실제 프롬프트를 확인한 뒤 해당 터미널에만 직접 입력하거나 Ctrl+C로 중단한다. 별도의 비밀번호 폼·저장·채팅 전달은 없다. PTY에서 되울린 내용은 일반 출력처럼 보일 수 있다.
- 인증 대기 중 terminal_run과 terminal_send_input 모두 거부한다. 사용자 Enter 뒤 배너를 내리고 원래 명령의 종료 표식까지 에이전트 쓰기를 차단한다. 재인증 요청은 다시 표시하며, 사용자 입력은 기존 허용 디스크 판정을 무효화한다. 사용자 중단·셸 종료·프롬프트 복귀는 기존 중재 규칙을 따른다. 사용자 정의 인증 문구 등 미탐지 시 일반 제어권 가져오기를 유지한다. 에이전트는 채팅에 비밀번호를 요구하거나 도구로 대신 입력하지 않는다.
- 사용자가 제어권을 가져오면 에이전트의 실행은 `user_takeover`로 끝난다.
- 사용자가 입력 중(마지막 입력이 Enter가 아니고 최근 N초 이내)이면 에이전트는 대기하고, 시한 내에 비지 않으면 실패를 반환한다.
- 한 세션에서 에이전트 명령은 동시에 하나만 실행한다.
- 제어권 회수는 대기 중인 모든 에이전트 쓰기를 무효화한다. PTY에 쓸 수 있게 된 시점에도 각 조각을 보내기 전에 회수 여부를 확인한다.

### 5.2 공유 명령 실행

`terminal/session.py`는 터미널 제어권과 명령의 실행 수명을 관리한다. `terminal/_command.py`의 `TrackedCommand`는 명령 하나의 시작·종료 표식을 추적하고 `terminal/screen.py`의 화면 이력에서 출력을 수집한다.

`TerminalService.run_command(terminal_id, command, timeout)`은 `{output, exit_code, timed_out, interrupted, truncated, shell_exited, needs_user_input}`를 반환한다. `needs_user_input`은 sudo 인증 대기로 도구가 먼저 반환한 경우다. 이때 종료 코드는 없으며 타임아웃이나 취소로 처리하지 않는다. 원래 명령은 계속 추적하고 같은 명령을 재실행하지 않는다. terminal_read는 sudo 인증 대기 상태에서 추가 출력을 기다리지 않으며, 사용자가 제어 중인 에이전트 명령의 최근 상태와 확인된 종료 코드를 함께 보여 준다. `interrupted`는 명령을 입력한 뒤 사용자가 제어권을 가져간 경우다. `shell_exited`는 셸이 실행 결과를 내기 전에 끝났음을 나타낸다. 쓰기 전에 제어권을 회수하거나 셸이 끝나면 각각 `user_takeover`와 `terminal_exited` 오류를 낸다. PTY는 stdout과 stderr를 합친다. 산출물 탭은 `run_command`를 거부한다(`not_shell_terminal`).

Studio가 시작한 셸의 OSC 133 통합은 `A`(프롬프트), `C`(명령 시작), `D`(종료와 가능한 경우 종료 코드)를 읽는다. `sds` 속성으로 셸과 실행을 연결한다. 프롬프트 훅의 순번과 Studio가 입력한 명령의 실행 ID를 구별한다. 범위가 맞지 않는 표식, 이미 지난 프롬프트와 실행, 시작이 확인되지 않은 종료는 실행 결과로 쓰지 않는다. 화면 파서는 BEL과 ST 종결 및 PTY 청크 분할을 처리한다. `Terminal.shell_command`는 확인한 사용자 또는 Studio 명령의 출처, 상태, 종료 코드를 WebSocket `state`와 REST에서 제공한다. 시한 초과·제어권 회수 이후의 표식은 이미 보고한 결과를 바꾸지 않는다.

| 셸·연결 | 경계 추적 |
|---|---|
| 로컬 Bash·Git Bash | 세션 시작 시 Bash `PS0`와 `PROMPT_COMMAND`에 훅 설치. 프로필과 시작 파일은 읽기만 한다 |
| WSL | 기본 Bash 셸에 같은 훅을 설치. 다른 기본 셸은 기존 실행과 POSIX sentinel 사용 |
| 로컬 PowerShell | 세션의 `prompt`와 사용 가능한 `PSConsoleHostReadLine`을 감싼다. 입력 함수가 비어 있지 않은 명령을 반환할 때 시작을 기록하고, PSReadLine의 기록 로딩과 저장은 그대로 둔다. 직접 입력한 명령의 정확한 종료 코드를 알 수 없으면 비워 둔다 |
| CMD | 고유 sentinel. 직접 입력 이벤트와 프롬프트 복귀는 확인할 수 없다 |
| SSH | 시스템 SSH와 설정한 원격 셸 문법의 sentinel. 인증·기본 셸·원격 훅을 확인할 수 없는 연결에서는 통합을 설치하지 않는다 |

지원 셸의 초기 프롬프트 표식을 확인하지 못하면 공유 명령은 기존 sentinel로 추적한다. 전송 계층에서 OSC가 빠지는 경우에도 실행별 sentinel을 사용할 수 있다. OSC 프롬프트만으로 실행 권한을 부여하지 않는다. 통합이 확인된 셸에서 지연되거나 중단된 실행이 있으면 원래 셸의 다음 프롬프트를 확인할 때까지 새 명령을 대기시키지 않고 거부한다.

### 5.3 ExecService

| 대상 | 방식 |
|---|---|
| 로컬 | 해당 셸의 `-Command`/`-c`/`/c`로 subprocess 실행 |
| WSL | `wsl.exe -d <distro> --cd ~ --exec bash -lc` (`--`는 기본 셸이 인수를 다시 해석하므로 쓰지 않는다). cwd는 셸 안에서 `cd`하고 실패하면 명령을 실행하지 않는다(`wsl --cd`는 없는 리눅스 경로에서 경고만 하고 `/`에서 실행한다). 대화형 터미널도 같다 |
| SSH | 파일 전송과 같은 `ssh_shared_launch`로 공유 로그인의 독립 채널을 우선 사용한다. 공유 로그인 전용이거나 자동 공유 셸이 열렸으면 인증 전에는 `ssh_login_required`로 중단하며 채널 오류 때 재실행하지 않는다. 그 외에는 `ssh -o BatchMode=yes`로 키 인증한다. |

SSH 비대화형 실행은 로그인 계정으로 시작한다. 터미널의 현재 폴더, 셸 변수, sudo 상태를 물려받지 않는다. 시한이 지나면 해당 채널이나 로컬 SSH 프로세스를 닫으며 원격 명령 종료를 보장하지 않는다. cwd는 두 방식 모두 원격 셸별로 이동 문장을 앞에 붙인다. 이동에 실패하면 셸을 끝내 명령의 어느 부분도 실행하지 않는다. POSIX는 `cd -- … || exit 1`과 줄바꿈, cmd는 `cd /d … || exit /b 1 & …`, PowerShell은 `try{Set-Location -LiteralPath … -ErrorAction Stop}catch{…;exit 1};`을 사용한다. `cd … && 명령`은 여러 문장 중 첫 문장에만 조건이 적용돼 뒷부분이 원격 홈에서 실행될 수 있다.

POSIX 셸에 넘기는 경로(SSH posix의 cwd, WSL·SSH 산출물의 실행 경로)는 선행 `~`, `~/`만 인용 밖에 두어 셸이 홈으로 확장하게 하고 나머지는 인용한다(`~/'a b'`). `~user/…`는 확장하지 않고 전부 인용한다. 산출물 인수는 확장하지 않고 글자 그대로 넘긴다.

로컬 셸(PowerShell/cmd/Git Bash/bash)은 cwd가 없으면 실행 전에 422 `invalid_request`로 거부한다.

`EnvironmentService.set_protected_env(names)`로 지정한 변수(Provider API 키 등)는 모든 `LaunchSpec.unset_env`에 들어간다. 터미널과 exec 자식은 이 변수를 상속하지 않는다. ProjectService도 같은 목록(`ProtectedEnv`, `create_services`가 두 서비스에 같은 객체를 넘긴다)으로 git 자식(저장소 hook 등)의 환경에서 뺀다. Windows에서는 대소문자를 구분하지 않는다. 상속한 `WSLENV`에서도 빠지고, SSH는 로컬 ssh 프로세스 환경에서 빼므로 `SendEnv`로도 넘어가지 않는다. `spec.env`에 명시한 값은 그대로 넘긴다.

### 5.4 디스크 목록 (`DiskService`)

실행 환경의 디스크 목록을 읽기 전용 명령으로 조회해 서버 메모리에 machine별로 캐시한다. 허용 디스크 지정 UI(7.4), 같은 장치 판정(7.3), 시스템 디스크 판별(7.5)이 쓴다. 장치에 쓰는 명령은 실행하지 않는다. 루트·관리자 권한 없이 도는 명령만 쓴다.

| 실행 환경 | machine | 조회 경로 | 명령 |
|---|---|---|---|
| 로컬 PowerShell·CMD·Git Bash (Windows) | `local` | `ExecService`, 로컬 `powershell` 실행 환경 | Windows 스크립트 |
| 로컬 `bash` (Linux 서버) | `local` | `ExecService`, `bash` | Linux 스크립트 |
| WSL | `wsl:<배포판>` | `ExecService` | Linux 스크립트. `note`: "WSL VM의 가상 디스크 목록이다(Windows 물리 디스크가 아니다)" |
| SSH `remote_shell=posix` | `ssh:<id>` | `ExecService`의 키 인증 또는 조회 전용 터미널의 사용자 인증 | Linux 스크립트 |
| SSH `remote_shell=powershell`·`cmd` | `ssh:<id>` | 같음 | `powershell -NoProfile -NonInteractive -EncodedCommand <Windows 스크립트>` |

- 공유 로그인에서는 연결 시 캐시를 비우고 공유 연결로 조회한다. 그 외 기본 디스크 목록 조회는 별도의 `BatchMode` 연결에서 실행한다. ssh가 접속하지 못하면 `error`에 원인을 표시한다. SSH 목록에서 **SSH로 로그인해 조회**를 선택하면 별도 사용자 전용 터미널에서 기존 계정으로 인증하고 같은 읽기 전용 조회를 실행한다. 알려진 호스트 키를 검증하고, 비밀번호와 키 암호는 OpenSSH가 표시하는 프롬프트에 입력한다. 이 터미널과 입력은 에이전트의 공유 터미널 목록, 도구, 대화 기록에 들어가지 않는다.
- 대화형 조회의 인증된 WebSocket은 `/environments/{id}/disks/ssh/ws`다. Studio는 선택 시점의 SSH 접속 설정 지문을 선택 쿼리 매개변수 `connection_version`으로 보낸다. 지문과 실제 실행 대상의 설정이 다르면 SSH를 시작하지 않고 조회 실패로 소켓을 닫는다. SSH 연결과 고정 조회 명령을 이 소켓의 수명에 묶고 120초 후 종료한다. 조회가 끝났을 때 시작 당시와 같은 호스트 설정 및 목록 버전이면 결과를 캐시하고 `disks_changed`를 보낸다. 사용자가 취소하면 기존 목록을 계속 사용한다.
- 키가 필요하면 같은 창에서 사용할 SSH 호스트의 이름과 셸을 포함한 설정 요청문을 복사한다. 사용자 확인 뒤 선택한 에이전트에 전달한다. 암호와 개인 키 내용은 요청문에 넣지 않는다.
- 시한 30초. 실패(실행 불가, 시한 초과, 종료 코드, 출력 해석 실패)는 `error`가 있는 목록이 되고 캐시에 남는다. 화면은 까닭을 보이고 직접 입력으로 떨어진다. 다시 조회는 `refresh=true`다.
- 실패해도 그 machine의 마지막 성공 목록은 버리지 않는다. 시스템 디스크 판별과 multipath 교정(더 묻는 방향)은 그 목록으로 계속 하고, 별칭 대응(덜 묻는 방향)은 다음 성공까지 쓰지 않는다(7.3, 7.5). 응답의 `last_good`이 그 목록이다. 한 번도 성공하지 못했으면 목록이 없는 것과 같다.
- SSH 호스트의 접속 설정(`host`, `port`, `user`, `identity_file`, `remote_shell`)을 고치거나 호스트를 지우면 그 machine의 캐시와 마지막 성공 목록을 버리고 `version`을 올린 뒤 `disks_changed`를 보낸다(같은 id가 다른 기계를 가리킬 수 있어서다). 이름만 바꾸면 목록을 버리지 않는다. 화면이 들고 있던 `disks_version`은 409 `disks_changed`를 받는다. 그때 진행 중이던 조회의 결과는 오류 목록("조회하는 동안 SSH 호스트 설정이 바뀌었다. 다시 조회하라", `last_good` 없음)이 된다. 그 호스트로 열려 있던 터미널은 바꾸기 전 설정으로 접속한 세션이라 새 목록으로 확인할 수 없으므로, 지정을 지우고(`host_changed`) 그 터미널에서는 다시 지정하지 못한다(409 `environment_changed`, 7.4).
- 같은 machine의 조회는 하나씩 한다. 조회 중에 온 요청은 그 결과를 함께 받는다.
- 조회가 끝나면(실패 포함) `version`이 오르고 `disks_changed`를 보낸다. 성공한 조회면 그 뒤 장치 바뀜을 확인한다(7.4).
- 공유 셸의 쓰기 승인 생략을 확인하는 조회는 캐시 대신 비대화형 조회를 사용한다. 같은 machine의 진행 중인 비대화형 조회를 기다릴 수 있다. 대화형 SSH 조회와 겹치면 캐시로 대체하지 않고 승인 카드에 사유를 표시한다(7.5).
- 사용자가 화면에서 조회·새로고침할 때와 공유 셸 쓰기의 승인 생략을 확인할 때 조회한다. 허용 디스크 화면이 처음 보일 때 캐시가 없으면 한 번 조회한다.

**PC 통합 대시보드.** SSD Studio의 PC 목록에서 열면 로컬 셸 하나와 등록된 SSH 환경별로 위 목록을 읽는다. WSL 가상 디스크와 등록이 해제된 세션은 제외한다. 터미널이나 에이전트 대상 선택과 독립적이며, 조회 시각을 표시하고 전체 또는 PC별로 새로고침한다. 실패한 PC에는 이전 목록을 현재 장치로 표시하지 않는다. SSH 로그인 조회는 기존 사용자 전용 소켓을 사용한다.

- 같은 PC에서 NVMe 서브시스템·컨트롤러, Linux multipath 부모 경로, WWN 또는 모델과 일련번호가 같은 항목을 묶어 표시한다. 모델·일련번호 일치는 추정으로 구분한다. 각 디스크 경로를 유지하고 네임스페이스와 컨트롤러 경로는 최대 한 단계 들여쓴다. 이 묶음은 화면 표시 전용이며 장치 동일성이나 쓰기 승인에 사용하지 않는다.
- 각 `system` 행에 시스템 디스크 배지를 붙이고 해당 그룹에도 포함 사실을 표시한다. 조회 경고를 유지하고 디스크가 있는데 시스템 디스크를 찾지 못했으면 판별 불가를 표시한다.
- 서버 세션 메모리에 machine별로 서로 다른 version의 최근 성공 목록 두 건만 유지한다. 최초 성공은 기준만 만든다. 대시보드를 닫아도 다른 화면과 SSH 로그인 조회 등의 성공을 반영한다. 캐시 재조회, 실패, 공유 SSH 로그인에 따른 캐시 무효화는 기준을 바꾸지 않는다. SSH 접속 설정 변경·삭제 시 해당 기록도 폐기한다. `previous_success`는 요청한 성공 버전 바로 전의 성공 목록 한 단계만 담으며 실패 응답의 `last_good`과 독립적이다. 대시보드는 기존 이벤트로 캐시를 다시 읽고 낮은 버전으로 되돌아가지 않는다.
- 변경 건수는 OS 디스크 경로 단위다. 양쪽 전체에서 유일한 WWN(Windows UniqueId 포함)을 먼저 대응시키고 WWN이 부족하면 유일한 모델·일련번호 쌍으로 추정한다. 경로 맞교환도 각각 경로 변경이다. 남은 같은 경로에서 비교 가능한 식별자가 달라지면 교체다. 중복·식별 불가 시 교체나 이동을 단정하지 않는다. 네임스페이스와 multipath 경로를 그룹·컨트롤러만으로 대응시키지 않는다. 남은 새 경로는 신규, 사라진 경로는 제거로 별도 표시한다. PC별 요약과 변경 내용만 보기는 표시 전용이며 허용 디스크·쓰기 승인·VM 충돌 판정에 쓰지 않는다.

**Linux 스크립트**(POSIX sh, `LC_ALL=C`). 구획 표식(`@@lsblk` 등) 뒤에 출력을 이어 쓰고 서버가 나눠 읽는다. 일부 구획이 실패하면 나머지로 만든 목록과 `warnings`를 낸다. lsblk가 없거나 JSON을 지원하지 않으면(util-linux 2.27 미만) `error`다. nvme-cli에 의존하지 않는다.

| 구획 | 명령 | 쓰는 곳 |
|---|---|---|
| `lsblk` | `lsblk -J -b -o NAME,KNAME,PATH,PKNAME,TYPE,SIZE,MODEL,SERIAL,WWN,TRAN,MAJ:MIN,FSTYPE`. 실패하면 `PATH` 없이 다시(첫 시도의 stderr는 버린다). 둘 다 실패하면 `@@failed` 뒤에 낸 오류가 `error`가 된다 | 장치 트리. PATH가 없으면 dm 장치는 `/dev/mapper/<NAME>`, 그 밖은 `/dev/<KNAME>`. 값이 문자열인 옛 출력도 읽는다. loop·rom·ram·zram은 버린다 |
| `mountinfo` | `cat /proc/self/mountinfo` | 마운트 위치. lsblk의 `MOUNTPOINT`는 한 곳만 보이고(WSL에서 `/`가 빠지는 것을 확인했다) `MOUNTPOINTS`는 2.37 이상이라 쓰지 않는다. `major:minor`로 lsblk 장치(`MAJ:MIN`)를 찾고, 없으면(btrfs 등) 마운트 원본 경로로 찾는다 |
| `swaps` | `cat /proc/swaps` | 스왑 장치. 스왑 파일은 버린다 |
| `links` | `/dev/disk/by-*/*`, `/dev/*/*` 중 블록 장치를 가리키는 링크와 `readlink -f` | 별칭(by-id, by-path, by-uuid, `/dev/mapper/*`, `/dev/<vg>/<lv>`, `/dev/md/*`) |
| `nvme` | `/sys/class/nvme/nvme*/{model,serial,firmware_rev,subsysnqn,transport}`와 그 아래 `nvme*` 항목, `/sys/class/nvme-subsystem/nvme-subsys*/subsysnqn`과 그 아래 `nvme*` 항목 | 컨트롤러와 네임스페이스 대응(아래) |

- 디스크: 부모가 없는 장치(`TYPE`과 상관없다. 버린 loop·rom·ram·zram 제외). 파티션: `TYPE=part`. 그 밖은 `stacked`이고 lsblk 트리의 부모를 모두 `parents`에 둔다(md RAID1처럼 부모가 여럿일 수 있다). bcache·drbd처럼 lsblk가 `TYPE=disk`로 내더라도 부모가 있으면 `stacked`다.
- NVMe 대응: 컨트롤러 `nvmeK` 디렉터리 아래 항목 `nvmeKnY`는 비 multipath 네임스페이스 `/dev/nvmeKnY`, `nvmeScKnY`는 네이티브 multipath 경로로 그 네임스페이스는 서브시스템 S의 `/dev/nvmeSnY`다. 컨트롤러가 속한 서브시스템은 서브시스템 디렉터리 아래 `nvmeK` 항목으로, 없으면 `subsysnqn`이 같은 것으로 정한다. 네임스페이스 디스크의 `nvme.controllers`는 그 네임스페이스로 가는 경로가 있는 컨트롤러다.

**Windows 스크립트**(PowerShell 5.1 호환, 출력 UTF-8, 진행률 끔). `Get-Disk`의 Number, FriendlyName, Model, SerialNumber, BusType, Size, IsBoot, IsSystem, UniqueId와 `Get-Partition`의 DiskNumber, PartitionNumber, DriveLetter, IsBoot, IsSystem, Size, Type을 `[pscustomobject]@{disks=@(…); partitions=@(…); warnings=@(…)} | ConvertTo-Json -Depth 4 -Compress` 하나로 `@@json` 표식 뒤에 낸다(서버는 마지막 표식 뒤만 읽는다. 원격 셸 프로필의 출력이 앞에 붙어도 된다). ASCII 밖 글자는 `\uXXXX`로 낸다. 배열은 `@()`로 감싸 항목이 하나여도 배열이게 하고, 읽을 때도 객체 하나·`{value: […]}` 꼴을 배열로 받는다. DriveLetter는 문자열로 바꾸고 빈 문자(`\0`)는 없음으로 본다. `Get-Partition`이 실패하면 디스크만 내고 경고한다.

- `gitbash_path`: Git Bash(Cygwin)는 디스크 N을 `/dev/sd<N의 글자>`(0=`a`, 25=`z`, 26=`aa` …), 그 파티션 M을 `/dev/sd<글자><M>`으로 보인다. 이 PC에서 `/proc/partitions`의 디스크·파티션 번호와 드라이브 문자가 `Get-Partition`과 일치함을 확인했다. 이 이름은 Git Bash 실행 환경(`gitbash`, Windows의 Claude `Bash`)의 판정에만 쓴다(7.3).

**시스템 디스크.** `system_reasons`에 근거를 적는다.

- Linux: `/`, `/boot`, `/boot/efi`, `/efi`에 마운트된 장치와 스왑 장치에서 `parents`를 따라 올라가 닿는 디스크 전부(LVM, md, dm-crypt를 거친다). 예: "`/` ← /dev/mapper/vg-root ← /dev/sda3". WSL은 배포판의 루트 VHD가 여기에 걸린다. 이 마운트 위치의 장치를 목록에서 찾지 못하면(ZFS 등) 경고("`/`의 장치 X를 목록에서 찾지 못해 시스템 디스크를 판별하지 못했다")를, 찾았지만 부모를 따라 디스크에 닿지 못하면(loop 위의 `/` 등) "…를 디스크까지 따라가지 못해 …" 경고를 내고 그 근거는 빠진다. zram·ram 스왑은 디스크가 없으므로 경고하지 않는다.
- Windows: 디스크 또는 소속 파티션에 `IsBoot` 또는 `IsSystem`이 표시된 디스크. 근거는 "부팅 디스크(IsBoot, C:)", "시스템 디스크(IsSystem)".

### 5.5 격리된 QEMU 가상 머신

- 터미널 탭 줄 오른쪽의 **가상 머신**에서 사용자가 실행 대상과 해당 대상의 게스트 이미지를 선택한다. 로컬 Linux(`bash`)·Windows(`powershell`), 탐지한 WSL2 배포판(`wsl:<배포판>`), 등록한 SSH 호스트(`ssh:<id>`)를 지원한다. SSH의 POSIX 셸은 Linux, PowerShell·CMD는 Windows 어댑터를 선택한다. 대상에 Python 3와 `qemu-system-x86_64`가 필요하다. WSL은 배포판을 명시하고 SSH는 공유 로그인(5.1) 또는 기존 등록 설정과 OpenSSH의 비대화형 키 인증·호스트 키 검증을 사용한다. 터미널 로그인과 디스크·VM 조회 성공 여부는 별개다. terminal_list와 실패 시 다음 Run의 터미널 컨텍스트는 해당 SSH 환경의 마지막 디스크 조회 성공 여부와 VM 상태 조회 결과 분류만 표시한다. 추가 접속이나 VM 정보·원격 오류 원문 노출은 없다. 보호 환경 변수를 제거한다. Linux에서 KVM 초기화가 불가능하면 TCG 사용 가능 여부와 느려질 수 있음을 안내한다. Linux 저장소와 fd 규칙은 아래에, Windows 차이는 §5.5.2에 기술한다.
- Linux 호스트의 계정별 전용 폴더 `~/.local/share/ssd-studio/vm/` 아래에 원본 `images/*.raw`·`*.img`(읽기 전용, 임시 스냅샷), 설치 미디어 `iso/*.iso`(읽기 전용 raw CD-ROM), 영구 VM `machines/<machine_id>/{machine.json,disk.qcow2}`와 잠금·소켓 `run/`을 둔다. x86-64 BIOS 게스트를 지원한다. qemu-img로 전용 희소 qcow2만 새로 만들고 덮어쓰지 않는다. 형식을 고정하고 [libvirt의 이미지 체인 보안 지침](https://libvirt.org/kbase/backing_chains.html)에 따라 backing·외부 데이터 파일을 거부한다. 경로 탈출·링크·장치·FIFO를 거부하고 소유권과 열린 inode를 검증한다. 관리 디스크는 VM과 함께만 삭제하고 ISO는 별도로 삭제한다.
- QEMU 인수는 서버가 고정한다. 기본 장치·사용자 설정·모니터 셸·게스트 네트워크를 끈다. 5.5.3의 실제 데이터 디스크와 5.5.4의 직접 할당 외에 장치 전달, 폴더 공유, 포트 전달 및 임의 추가 옵션이 없다. QMP·시리얼과 선택적 VGA/VNC는 사용자 전용 Unix 소켓으로만 연결한다. [QMP](https://www.qemu.org/docs/master/interop/qmp-spec.html) 협상 후 실행 UUID, 상태, 영구 디스크와 CD-ROM 장착 상태를 확인한다. 호스트 계정 자체와 QEMU는 신뢰 경계 안에 있다.
- 같은 계정에서 서로 다른 영구 VM을 동시에 실행할 수 있다. 호스트 파일 잠금과 실행별 UUID(`vm_id`, 영구 식별자 `machine_id`와 별개)를 사용한다. Studio·콘솔 연결과 VM 수명을 분리하고 SSH 단절·조회 실패 시 unknown으로 표시해 변경을 차단한다. 같은 대상의 QMP로 복구한다. 실행 중인 VM의 설정 변경·삭제를 거부하고 ISO 분리는 QMP로도 지원한다. ISO 우선은 QEMU를 시작할 때마다 첫 부팅에만 적용한다. 같은 프로세스의 재부팅은 디스크 우선이다. 분리하면 저장 설정도 디스크 부팅으로 바꾼다. 종료는 system_powerdown 요청 후 상태를 재조회하며 system_reset과 quit은 데이터 손상 경고와 명시적 확인을 거친다.
- 사용자 인증 전용 `/api/studio/vms` 아래 기존 GET /targets, GET /status?environment_id=…, POST /start(임시 raw), /stop(임시 강제 종료), /console(시리얼 Terminal)을 유지한다. CLI 토큰은 허용하지 않는다. 상태 응답은 기존 environment_id,state,vm_id,image,images,qemu,accelerator,message에 `machines`(아래 설정 객체 배열), `isos:string[]`, `machine_id,iso,qemu_version`(문자열 또는 null), `qemu_img,kvm,tcg,graphics`(boolean), `free_bytes`(정수)를 추가한다. 영구 VM의 image는 null이다.
- POST /machines/{create,update,delete,start}는 environment_id,target_version과 함께 create는 {name,iso,boot,memory_mb,cpus,disk_gb,guest?,force_tcg?}, update는 {machine_id,name,iso,boot,memory_mb,cpus,force_tcg?}, delete는 machine_id와 confirmed:true, start는 machine_id를 받는다. machines 항목은 create 필드와 machine_id다. name 1–64자, iso는 파일명 또는 null(생성 시 필수), boot는 iso 또는 disk, 메모리 256–65536 MiB, CPU 1–32, 디스크 1–2048 GiB다. POST /power는 environment_id,target_version,vm_id,action(shutdown,reset,force,eject), reset·force는 confirmed:true를 받는다. POST /isos/delete는 environment_id,target_version,name,confirmed:true를 받는다. 모두 상태를 반환한다.
- POST /isos/upload?environment_id=…&target_version=…&name=…&size=… 는 브라우저의 `application/octet-stream` 본문(512 B–64 GiB, 대소문자 무관 .iso)을 대상에 스트리밍한다. 전송 진행률과 취소를 제공하며 길이 및 Studio와 대상 간 SHA-256 일치 확인 후에만 새 파일을 공개하고 {name,sha256}을 반환한다. WS /graphics?environment_id=…&target_version=…&vm_id=… 는 인증된 브라우저 noVNC와 잠금 안에서 실행 ID를 재검증한 호스트의 VNC 소켓 사이에서 RFB 바이너리만 중계한다(WebSocket 하위 프로토콜 `binary`). 그래픽과 시리얼 출력 기록은 에이전트에 노출하지 않는다.
- SSH 호스트는 같은 ID로 접속 설정을 바꿀 수 있다. 가상 머신 화면은 설정 버전(`target_version`)이 달라지면 대상과 이미지를 다시 선택하게 한다. SSH 시작·stop·console·영구 VM 변경·ISO 관리·전원·그래픽 요청에 버전이 없거나 현재 설정과 다르면 서버가 접속 전에 409 `environment_changed`로 거절한다. 표시 이름만 바뀌면 버전을 유지한다. 로컬·WSL은 버전이 `null`이다.
- 시리얼은 `Terminal.vm_id`로 구분한다. 탭을 닫으면 연결만 종료한다. SSD 응답은 §5.5.6에서 재현한다. 셸 통합, 허용 디스크, 산출물 실행, 일반 에이전트 접근에서 제외한다.
- 예외로 그룹에 명시한 실행 중인 시리얼에서만 `terminal_run`으로 POSIX 게스트 명령을 실행할 수 있다. 사용자가 먼저 로그인하고 빈 셸 프롬프트를 직접 확인한다. 호스트 셸 종류와 디스크 목록을 적용하지 않는다. 매번 게스트 실행 ID와 명령을 표시해 강제 승인하고, 입력 중이거나 승인 대기 중 사용자 조작이 있으면 거부한다. TerminalService는 이 경우에만 승인한 VM ID와 사용자 입력 버전을 받는다. 명령 제어권 회수와 사용자 인증은 공유 셸 규칙을 따른다. 시작·끝 표식으로 구분한 명령 결과만 전달한다. 임의 입력과 콘솔 기록 조회는 허용하지 않는다.

- 호스트 기능은 상태 응답의 최상위 필드와 기본 가속기 `host_accelerator`, 그래픽 지원 `host_graphics`로, 저장 목록은 `machines`, 실행은 `instances[]`로 구분한다. 실행마다 vm_id, machine_id 또는 image, state(running/unknown), iso, physical_disk, accelerator, graphics, serial, legacy(이전 단일 실행 여부), message를 반환한다. 신원 미확인 실행은 식별자가 null일 수 있다. 시작 응답의 `started_vm_id`가 새 실행이다. 기존 단일 응답은 실행이 하나일 때만 투영하고, 여러 개면 최상위 실행 식별자와 매체는 null이다. 하나라도 확인할 수 없으면 전체 state는 unknown이며 검증된 다른 실행은 UUID로 계속 제어할 수 있다. 연결 실패 시 빈 목록을 정지로 해석하지 않는다. status의 선택적 target_version도 주어지면 검사한다.
- 계정의 control.lock 안에서 시작 예약부터 QMP 확인까지 직렬화하고, 전체 실행과 설정을 검사한 뒤 공유 자원을 변경한다. 같은 machine_id와 동일 임시 이미지의 중복을 거부한다. 실제 디스크 할당은 장치 별칭에 의한 중복을 막기 위해 계정당 한 실행으로 제한한다. 식별 불명 시 시작·설정·삭제를 차단한다. 기존 run 바로 아래 실행도 조회·제어하되 정지 전까지 새 시작은 거부한다. 구버전 Studio와 동시 관리는 지원하지 않는다. 새 실행은 run/vm-<vm_id>/에 기록·생존 잠금·로그·소켓·시작 상태를 분리한다. 작업 디렉터리는 run 그대로이며 Windows 관리자는 SID와 실행 UUID별 전역 뮤텍스 및 고유 Job을 사용한다.

#### 5.5.1 호스트 저장 및 콘솔 경계

- 새 디스크는 전용 UUID 폴더 안에서 배타적으로 생성한다. [qcow2 v3 헤더](https://www.qemu.org/docs/master/interop/qcow2.html)의 가상 크기, backing offset/size, incompatible feature 비트(외부 데이터 파일 등)를 검사한다. 형식을 해석하는 도구에 전달하기 전에 검증한다. 영구 디스크는 `-blockdev`의 file → qcow2, `backing: null`로 고정한다. Linux에서는 파일명 대신 검증한 파일 디스크립터만 전달한다.
- 전송은 SSH 산출물 배포와 같은 호스트 키 검증, 포워딩 금지, 비대화형 파이프 및 보호 환경 변수 제거를 적용한다. 배포와 달리 기존 ISO를 교체하지 않는다. 호스트 헬퍼에는 길이가 정해진 바이트와 32바이트 SHA-256을 보낸다. 전송 중에는 VM 제어 잠금을 점유하지 않는다. 익명 임시 파일(지원하지 않으면 .part)을 동기화한 후 단일 링크로 공개한다.
- QMP `query-uuid`의 실행 ID, Linux의 `query-fdsets` 식별자, `query-block`의 장치·형식·쓰기 권한을 실행 기록과 대조한다. [QEMU 부팅 순서](https://www.qemu.org/docs/master/system/invocation.html)의 once 옵션과 [QMP](https://www.qemu.org/docs/master/interop/qemu-qmp-ref.html) eject를 사용한다. 게스트가 매체를 잠갔으면 강제로 분리하지 않는다.
- [noVNC RFB](https://github.com/novnc/noVNC/blob/master/docs/API.md)의 화면 맞춤과 재연결을 이용한다. [websockify](https://github.com/novnc/websockify)의 바이너리 중계처럼 양방향으로 전달하되 별도 공개 리스너는 없다. [virt-manager](https://github.com/virt-manager/virt-manager/blob/main/virtManager/details/console.py)와 [Cockpit Machines](https://github.com/cockpit-project/cockpit-machines)의 콘솔 선택과 전원 관리 흐름을 참고한다.

#### 5.5.2 Windows 호스트와 게스트

- targets 항목에 `platform: "linux" | "windows"`, 상태에 `whpx: boolean`과 accelerator 값 `whpx`를 추가한다. Windows는 Python 3.12 이상과 QEMU x64가 필요하다. 가속기와 전용 Unix 소켓 초기화가 모두 성공한 경우에만 시작을 허용한다. WHPX를 우선하고 초기화 실패 시 TCG를 사용한다. 모든 호스트에서 qemu-img 탐지 결과는 새 디스크 생성에 적용한다. 기존 디스크는 호스트 어댑터가 직접 헤더를 확인한다.
- Windows는 환경별 실행 명세 LaunchSpec의 선택적 `stdin_prefix: bytes`로 크기를 제한한 독립 Python 코드와 JSON 요청을 바이너리 스트림 앞에 전달한다. 로컬과 Windows OpenSSH에서 같은 프로그램을 사용한다. 원격 명령에 사용자 데이터가 없고 Linux 배포의 SSH 보안 옵션과 버전 검사를 그대로 적용한다. Windows 실행 관리자는 WMI로 요청의 Job과 독립 실행하며 계정별 잠금과 VM 파일 핸들을 유지한다. Studio 재시작·SSH 재접속 후에는 실행 기록, 잠금, QMP UUID와 실제 블록 장치·경로를 대조한다. 불일치하거나 잠금만 남았으면 변경을 차단한다.
- Windows 저장소는 `%LOCALAPPDATA%\ssd-studio\vm`의 사용자 전용 ACL 아래 Linux와 같은 하위 구조를 쓴다. Windows에서는 영구 VM만 제공한다. 고정 로컬 NTFS 볼륨만 허용한다. UNC, 장치, ADS, 재분석 지점, 하드 링크를 거부하고 볼륨·파일 ID와 삭제 공유를 거부한 핸들로 검증한 파일만 고정된 run 기준 상대 경로와 고정 형식으로 전달한다. Windows QEMU의 코드 페이지 문제를 피하기 위해 Windows로 전송할 ISO 이름에 비ASCII 문자가 있으면 ASCII 부분과 원래 이름의 SHA-256 접미사로 사본을 저장한다. 업로드 응답의 name이 실제 저장 이름이다. QMP·VNC·시리얼은 이 계정만 접근하는 run 디렉터리의 AF_UNIX로만 연결한다. TCP 대체 경로는 없다. 자세한 수명과 검증 범위는 [Windows VM 문서](vm-windows.md)를 따른다.
- 영구 VM 생성 및 목록에 `guest: "linux" | "windows-server-2025" | "windows-10"`를 추가한다. 생략한 요청과 기존 파일은 linux다. 생성 후 프로필은 고정하며 수정·ISO 분리 때 보존한다. 두 Windows x64 프로필은 RAM 4096 MiB 이상, 디스크 32 GiB 이상, 그래픽 필수, BIOS와 q35 내장 SATA AHCI, 읽기 전용 SATA CD-ROM을 사용한다. Linux 게스트의 virtio 구성은 유지한다. KVM은 host, TCG는 max, WHPX는 Westmere CPU 모델을 사용한다. UEFI·TPM 및 드라이버 ISO는 제공하지 않는다.
- 영구 VM 생성·수정과 목록의 `force_tcg: boolean`은 하드웨어 가속에서 부팅·설치가 불안정한 게스트를 위한 선택 설정이다. 기본은 false이며 수정 시 생략하면 저장된 값을 유지한다. true일 때는 TCG 초기화에 실패하면 시작을 거절한다. 상태의 accelerator는 정지 중에는 호스트 기본값, 실행 중에는 실제 사용 중인 가속기다.
- Windows Server 게스트 로그인에는 연결된 그래픽 콘솔의 noVNC Ctrl+Alt+Del 전송 버튼을 사용한다. 일반 키 입력과 동일한 사용자 전용 RFB 세션을 거친다.

#### 5.5.3 실행별 실제 데이터 디스크

- Studio가 관리하는 VM의 물리 장치 연결과 같은 호스트의 허용 디스크 지정은 상호 배타적이다. 호스트별로 VM 실행 응답에서 실제 디스크·대체 경로·컨트롤러와 PCIe 직접 할당 경로를 기록한다. 게스트의 합성 일련번호로 호스트를 추정하지 않는다. 허용 목록과 겹치는 선택은 `blocked_reason`으로 표시하고 시작 직전에 다시 확인한다. 연결 요청 중에는 호스트의 허용 디스크 추가를 막고, 연결 결과를 확인할 수 없으면 VM 상태를 다시 확인할 때까지 차단한다. VM 상태 복구 시 겹치는 허용 지정은 해제한다.
- 같은 데이터 디렉터리에서 시작하거나 확인한 VM이 대상이다. 연결 요청 전에 `studio.json`의 `vm_disk_checks`에 로컬 실행 환경 ID 또는 SSH 접속 대상(호스트·포트·계정)의 해시를 저장한다. 물리 연결이 없다고 확인된 대상의 기록만 제거한다. 호스트명(대소문자 무시)·포트·계정이 같은 등록은 VM 연결과 충돌 검사 상태를 공유한다. SSH 등록을 모두 삭제해도 원격 VM은 계속 실행될 수 있어 해제 확인 전까지 대상 해시를 유지한다. 같은 대상을 재등록하면 허용 지정 전에 다시 확인한다. 서버 재시작이나 SSH 접속 설정 변경 후에는 기존 장치 경로를 버리고 대상별 재조회 표시를 유지한다. 이 PC에서 허용 디스크를 추가하면 새 설정으로 VM 상태를 먼저 재조회한다. 대화형 SSH 디스크 조회 중에는 VM 충돌 검사에서 기존 목록을 대신 사용하지 않고 409 `disks_busy`로 거부한다.
- 허용 지정이 있는 호스트에서 VM에 장치를 연결할 때는 디스크 목록을 갱신하고 선택 ID 전부와 각 ID에 연결되는 모든 장치의 사용 가능 여부를 확인한다. VM 연결 중 직접 입력으로 지정할 때도 디스크 목록을 다시 읽는다. 유효한 목록이나 상위 디스크를 확인할 수 없으면 중복 가능성이 있어 거부한다. 목록에 아직 없는 파티션이나 컨트롤러는 경로와 multipath 관계로 확인한 부모 장치도 중복 거부에만 사용한다.

- 사용자 전용 `GET /api/studio/vms/physical-disks?environment_id=…&target_version=…`는 실행 대상에서 새로 조사한 `{disks: VmPhysicalDisk[]}`를 반환한다. `VmPhysicalDisk = {id: string, path: string, model: string, serial: string, size: int, blocked_reason?: string|null}`의 size는 바이트, id는 대상 장치 식별 정보의 SHA-256 소문자 64자리다. `blocked_reason`이 있으면 선택할 수 없고 서버도 거부한다. 로컬과 SSH에서 같은 검사를 수행하고 SSH 설정 버전을 검사한다. WSL은 Windows 측 사용 상태를 검증할 수 없어 제외한다. 셸의 허용 목록은 추가 차단에만 사용한다.
- Linux의 `GET /vms/physical-disks`는 `disks` 외에 `unmapped_controllers?: {path,model,serial,blocked_reason}[]`를 반환한다. `/sys/class/nvme`에서 발견했지만 블록 디스크와 대응되지 않은 컨트롤러다. 공개된 네임스페이스가 없는 경우와 경로를 확인하지 못한 경우를 구분해 표시한다. 선택 ID는 발급하지 않으며 시작 요청과 실행 기록에서 제외한다.
- 정지된 영구 VM을 시작할 때만 `POST /vms/machines/start`에 선택적으로 `physical_disk_ids: string[]`와 `confirmed: true`를 함께 보낸다. 중복 없는 호스트 발급 선택 ID 1~64개를 받는다. Linux 호스트에서는 네임스페이스 전개 후 최대 128개다. Windows 게스트는 시스템과 ISO 포트를 제외한 SATA 1·3·4·5부터 채우고 이후 6포트 AHCI를 추가한다. Windows 11은 블록 연결에서 제외한다. 단건 `physical_disk_id`도 호환하며 두 형식을 섞을 수 없다. 임의 경로를 받지 않는다. 가상 시스템 디스크와 ISO 설정은 유지한다. 게스트 쓰기가 원본에 반영되므로 선택이 바뀔 때마다 전체 장치와 위험을 확인받는다. 실행과 단일 실행 상태에 `physical_disks[]`를 반환하고 `physical_disk`는 첫 장치 또는 null이다. VM 설정에 저장하지 않으며 실행 중 콘솔 연결·재연결은 장치를 변경하지 않는다.
- Linux NVMe에는 sysfs로 확인한 `controllers: {path,id}[]`를 각 장치에 추가한다. 예를 들어 /dev/nvme0을 선택하면 이 경로와 전체 공개 네임스페이스의 모든 블록 경로 신원에 묶인 선택 ID를 보낸다. 서버는 각 선택을 다시 전개하고 공유 네임스페이스는 게스트에 한 번만 연결한다. 하나라도 차단되거나 재조회 시 구성이 다르면 전체 시작을 거부한다. 네이티브 multipath의 단일 블록 장치는 서브시스템 소속과 컨트롤러별 경로로 대응한다. Windows 호스트는 PhysicalDrive 단위다.
- Linux에서 동일 NQN과 NSID가 여러 블록 장치로 보이면 같은 커널 서브시스템에 속한 서로 다른 컨트롤러의 경로인지 확인한다. WWID가 비어 있거나 장치 식별 정보·크기가 일치하지 않거나 소속이 불명확하면 차단한다. 확인된 경로는 이름순 첫 장치를 I/O에 사용하고 나머지는 `VmPhysicalDisk.alternate_paths?: {path,id}[]`에 표시한다. 모든 경로의 사용 상태를 검사하고 모두 배타적으로 열어 VM 종료까지 유지한다. 추가 경로는 데이터 디스크 다음 번호부터 별도 fdset으로 전달하고 QMP에서 각 태그를 검증한다. 게스트에 추가 디스크로 노출하거나 장애 시 자동으로 전환하지 않는다.
- 대상에서 식별 가능한 비시스템 전체 디스크만 허용하고 시작 직전에 다시 확인한다. Linux는 마운트·스왑·하위 장치 사용 여부를 검사하고 배타적으로 연 블록 장치 fd를 전달한다. Windows는 부팅·시스템 디스크를 제외하고 관리자가 미리 오프라인으로 둔 디스크만 허용한다. 자동 마운트 해제, 오프라인 전환, 권한 상승은 하지 않는다. 판정 실패나 장치 변경 시 연결하지 않는다.
- [libvirt 블록 디스크](https://libvirt.org/formatdomain.html#hard-drives-floppy-disks-cdroms)처럼 raw 형식을 고정하고 QEMU host_device 위에 둔다. Linux 게스트는 처음 16개에 virtio-blk, 이후 virtio-scsi, Windows Server 게스트는 q35 SATA의 별도 포트를 쓴다. 가상 컨트롤러를 통한 블록 읽기·쓰기만 제공한다. 실제 NVMe 관리 명령과 PCI 전달은 지원하지 않는다. 게스트를 정지한 상태로 열어 QMP 블록 구성과 실행 기록을 검증한 뒤 실행한다.
- 두 게스트의 추가 디스크는 순서대로 일련번호 `SSD-STUDIO-DATA`, `SSD-STUDIO-DATA-2` 등, 논리 섹터 512바이트다. 호스트의 논리 섹터가 다르면 차단한다. `query-block`의 여러 디스크가 같은 빈 device 이름을 쓸 수 있어 `inserted.node-name`으로 가상 시스템 디스크와 데이터 디스크를 구분한다. 실행 기록에 없는 추가 장치, 잘못된 형식·경로·크기·쓰기 속성은 검증을 통과하지 못한다.
- Linux는 mountinfo·swaps·fstab, sysfs의 파티션과 holders, `lsblk`의 PARTTYPE·PARTFLAGS와 파일시스템 식별자, 조회 가능한 다른 프로세스의 열린 블록 장치를 검사한다. 마운트되지 않은 EFI·BIOS 부팅 파티션도 차단한다. 커널 부팅 ID, 장치 번호, 노드 inode, 크기 및 [diskseq](https://www.kernel.org/doc/html/latest/admin-guide/abi-stable.html)로 변경을 감지한다. `O_PATH`로 고정한 노드를 `O_RDWR | O_EXCL`로 열고 BLKGETDISKSEQ와 다시 대조한다. [QEMU fdset](https://www.qemu.org/docs/master/system/invocation.html) 4와 9번부터 순서대로 넘기고 QMP에서 태그와 크기를 확인한다. [커널의 배타적 점유](https://github.com/torvalds/linux/blob/master/block/bdev.c)는 일반 사용자의 모든 원시 쓰기를 통제하지 않는다. 다른 계정의 프로세스나 별도 부팅 표식 없는 MBR 전용 디스크도 놓칠 수 있다. 호스트 쪽의 동시 사용을 금지한다.
- Windows는 [MSFT_Disk](https://learn.microsoft.com/windows-hardware/drivers/storage/msft-disk)의 부팅·시스템·클러스터 플래그와 오프라인·쓰기 상태, 장치 인터페이스 경로와 UniqueId의 유일성을 요구한다. 관리자는 번호로 `\\.\PhysicalDriveN`을 구성한다. [QEMU Windows 백엔드](https://github.com/qemu/qemu/blob/master/block/file-win32.c)는 파일 디스크립터 전달 대신 이름으로 열고 읽기 공유만 허용한다. 열기 전과 게스트 실행 직전에 조회한 정보를 비교한다. 열린 핸들의 하드웨어 ID를 QMP로 직접 읽을 수 없으므로 장치를 실행 중에 교체하지 않는다.

#### 5.5.4 실행별 NVMe PCIe 직접 할당

- 사용자 인증 전용 GET /api/studio/vms/nvme-controllers?environment_id=…&target_version=… 는 {multi?:boolean,controllers:[{id,controller?,subsysnqn?,cntlid?,bdf,vendor,device,model,serial,driver,group,namespaces:[{name,nsid,size}],blocked_reason}]}를 반환한다. size는 바이트다. POST /machines/start는 machine_id와 nvme_controller_ids(호스트 발급 64자리 해시 1~16개, 중복 금지) 또는 단건 nvme_controller_id와 confirmed:true를 받는다. 블록 연결·SSD 프로파일과 양립하지 않는다. 컨트롤러 경로는 확인 가능한 경우 controller로 제공한다. 기존 SSH 버전 검사, CLI·에이전트 금지, 입력 오류 422, 변경·충돌 409, 통신 장애 503을 적용한다. 장치 경로나 옵션은 받지 않는다.
- 로컬·SSH 네이티브 Linux 일반 계정, KVM, 그래픽, 정지된 windows-10 또는 §5.5.5를 충족한 windows-11 영구 VM, ISO 없는 디스크 부팅만 허용한다. 설치는 장치 없이 qcow2에 한다. TCG·WSL·핫플러그는 제외한다. 설정에 저장하지 않는다. QEMU는 -S로 시작하고 UUID, 가상 부팅 디스크, VFIO 장치의 QOM sysfsdev와 PCI ID, 임대 fd를 확인한 뒤 cont한다. 게스트 슬롯을 호스트 주소로 간주하지 않는다.
- 관리자가 전용 호스트에 [Linux VFIO](https://docs.kernel.org/driver-api/vfio.html), IOMMU와 인터럽트 재매핑, vfio-pci, 단독 그룹과 단독 하위 버스, FLR 전용 리셋, 전용 계정의 KVM과 해당 그룹 접근만 준비한다. ACS override, unsafe 모드, 공유·자동 마운트·핫플러그·외부 동시 접근을 금지한다. [설치 및 인수 절차](vm-windows.md)에 따라 관리자 소유 소켓 서비스에 UID와 전용 PCI·모델·일련번호·네임스페이스 목록을 등록한다. Studio와 QEMU는 권한을 올리지 않는다. 서비스는 고정 작업만 수락하고 peer UID를 확인한다.
- 조회는 읽기 전용이다. 시작 시 계정 잠금 안에서 호스트 공용 배타 잠금(블록 연결은 공유)을 얻고 부팅 ID, PCI sysfs inode, 그룹·리셋 범위, 드라이버, 모든 네임스페이스·파티션과 diskseq, 열린 장치, 마운트·스왑·시스템·스토리지 계층을 재검사한다. 신원이나 점유 불명, 사전 VFIO 바인딩은 차단한다. 원래 드라이버·override와 신원, machine_id, vm_id, 작업 단계를 관리자 전용 영속 기록에 먼저 동기화한다.
- 호스트 sysfs에서 같은 subsysnqn을 보고하는 컨트롤러는 모두 함께 할당해야 한다. cntlid, NSID, 크기는 시작 시점의 정보다. 각 컨트롤러는 독립 격리와 관리자 승인이 필요하며 VFIO 멀티패스는 제외한다. 여러 컨트롤러를 한 번에 할당할 때 브로커 list의 multi 지원을 확인하고 claim·verify에 ids 배열을 보내며 controllers 배열을 대조한다. 단건은 기존 id·controller를 사용한다. 모든 장치를 하나의 잠금·임대 소켓·복구 기록으로 관리한다. 장치별 전환 내역을 기록하고 일부 전환 실패 시에도 역순으로 복원한다. 모두 복구될 때까지 기록을 보존한다. QEMU fdset 5 태그는 단건 ID 또는 순서대로 쉼표 없이 이어 붙인 ID 목록의 SHA-256이다.
- GET /status의 instances[].nvme_controllers에 실행 장치를 표시한다. nvme_controller는 첫 장치 또는 null이다. QEMU 종료 뒤 회수 중이거나 실패한 실행은 state=unknown, nvme_recovery=restoring 또는 failed 및 message로 보존하고 변경을 막는다. QEMU가 상속한 소켓의 마지막 연결 종료 후 호스트 서비스가 프로세스 종료, 그룹 해제, 동일 PCI 객체를 확인하고 이번 전환만 복구한다. SSH·Studio 수명에 의존하지 않는다. 미완료 기록은 재할당을 막고 관리자가 원인을 제거한 후 같은 검사를 거쳐 재시도한다. 재부팅·교체 등 소유권 불명 시 자동 복원하지 않는다.
- Windows에서 같은 장치의 PCI ID, Microsoft 공급자, stornvme 서비스와 stornvme.sys를 대조하고 읽기 전용 Identify와 로그를 별도 검증한다. [StorNVMe 명령 지원](https://learn.microsoft.com/en-us/windows-hardware/drivers/storage/stornvme-command-set-support)은 Windows 빌드·IOCTL·Opcode별로 확인한다. Studio가 게스트 검증 성공을 추정하지 않는다.

#### 5.5.5 Windows 11 x64 영구 게스트

- Linux QEMU의 fdset 6은 기존 실제 디스크 연결의 VFIO 공유 잠금에 예약한다. Windows 11의 pflash CODE는 fdset 7, VARS는 fdset 8을 사용한다.

- 생성·목록의 guest에 `windows-11`을 추가한다. 새 VM에만 적용하고 기존 BIOS 프로필을 변환하지 않는다. 로컬 bash 또는 등록한 POSIX SSH의 네이티브 Linux x86-64 일반 계정, KVM host CPU, 그래픽, 2 vCPU·4096 MiB·64 GiB 이상이 필수다. 수정은 저장 프로필과 디스크 크기로 검사한다. WSL·Windows 호스트, TCG와 실제 블록 디스크 연결은 금지한다. PCI 직접 할당은 아래 추가 조건을 모두 만족해야 한다.
- status의 선택적 `windows11`은 {blocked_reason:string|null, release:string|null, cpu:string|null}이다. 없으면 지원 미확인이다. 만들기에서 차단 사유·준비 방법, 관리자 대조 범위, 네트워크 없는 설치 제약, BitLocker 복구 키 보관을 안내한다. 설치 매체·에디션·오프라인 배포 방식과 CPU 지원은 관리자가 Microsoft 자료로 검토한다. 호스트는 관리자 소유 승인 목록과 CPU 모델, q35용 시스템 펌웨어 기술자(secure-boot, enrolled-keys, requires-smm), 승인한 CODE·VARS와 ISO의 SHA-256을 대조한다. 키 등록·서명 호환성을 검토한 조합만 허용한다. 실제 게스트 보안 부팅·TPM·초기 설정 확인은 별도 인수다.
- q35 SMM과 보호된 pflash, 읽기 전용 CODE와 VM별 VARS, swtpm 2.0 전용 파일을 사용한다. 관리 디스크·설정·VARS·TPM·상태 기록을 종료 후 함께 백업하고 삭제 확인 시 범위를 알린다. 파일 신원과 종료 시점 상태 검사가 실패하거나 펌웨어가 바뀌면 재생성하지 않는다. 실행 UUID는 QMP, 영구 UUID는 SMBIOS type 1에 쓴다. ISO 우선은 UEFI 장치 bootindex와 DVD 키 입력으로 요청한다. 설치 재부팅에는 키를 누르지 않고 분리 후 Windows Boot Manager로 부팅한다. BIOS once 동작은 보장하지 않는다.
- Linux 헬퍼는 표준 입력 앞부분에 전송한다. control.lock에서 예약한 실행별 전용 폴더에 독립 세션 관리자가 생존 잠금을 유지하고 swtpm 소켓 준비 후 QEMU를 -S로 실행한다. UUID·fdset·블록(정확한 pflash 두 개 포함)·KVM·TPM·소켓을 검사한 뒤 cont한다. 재접속에서도 대조한다. 관리자는 직접 시작한 자식만 회수하며 SSH·브라우저와 독립적이다. 종료 기록 불일치 시 자동 복구를 중단한다. 오류와 응답에 비밀 상태를 포함하지 않는다.

##### Windows 11 직접 할당의 추가 조건

- 기본은 차단이다. 관리자가 설치와 게스트 검사를 마친 VM의 machine_id와 승인 CODE 해시를 root 소유 승인 파일의 선택적 vfio 항목에 등록한다. ISO 없는 부팅에서 전용 SATA 0 Windows Boot Manager만 허용하고 실패 시 중단하며 BootNext·BootOrder·복구·외부 드라이버·옵션 ROM 등으로 NVMe 부팅이 불가능한 검토된 펌웨어가 필수다. 일반 OVMF, bootindex와 rombar=0만으로 허용하지 않는다. 이 속성은 관리자와 승인 바이너리를 신뢰하며 Studio가 바이너리 동작을 입증하지 않는다.
- 기존 VM도 ISO를 분리하고 장치 없이 일반 시작해 Windows 부팅 및 정상 종료를 재확인한다. Windows 11 실행 관리자는 호스트의 QMP 검증과 별도 비공개 QMP 채널의 [SHUTDOWN guest-shutdown](https://www.qemu.org/docs/master/interop/qemu-qmp-ref.html), 두 자식의 성공 종료를 관찰한다. 이는 Windows 설치·로그인이나 게스트 보안 상태의 증명이 아니다. 이전 TPM이 초기화된 디스크 단독 실행에 대해서만 종료 시 state.json에 선택적 증거를 남긴다. 성공한 직접 실행의 정상 종료는 기존 증거를 새 상태에 연계한다. 부팅 ID·UID·VM 설정 및 정책·관리자 승인·디스크와 설정 파일 신원 및 변경 시각·VARS와 TPM 종료 스냅샷·실행 UUID에 묶는다. 계정 자체와 저장소는 신뢰 경계 안이다. ISO 재연결, 설정 변경, 재부팅, 비정상 종료, 상태 불일치 시 새로 확인한다. 증거만 없으면 일반 시작 가능하다.
- machines[]의 선택적 nvme_blocked_reason 또는 nvme_evidence(64자리 해시)로 안내한다. 사용자 전용 POST /machines/start는 Windows 11 직접 할당에만 현재 증거를 win11_acceptance로 돌려받는다. 설치·디스크 단독 부팅·정상 종료·UEFI·Secure Boot·TPM 2.0·백업과 복구 키 별도 보관을 사용자가 직접 확인했다는 뜻이다. 장치의 confirmed와 별도이며 저장하지 않는다. 서버는 현재 대상 상태와 대조하고 호스트는 control.lock 안에서 다시 계산한다.
- Windows 11 관리자 한 개가 control.lock 상속 후 live.lock을 잡고 종료 기록을 active로 전환한다. swtpm 준비, qcow2와 승인 재검사, 실행 기록 저장 후 브로커의 호스트 배타 임대를 얻는다. 생존 잠금은 두 자식에, 임대 fdset 5는 QEMU에만 넘긴다. 디스크 1·잠금 2·임대 5·CODE 7·VARS 8 외 fdset과 추가 장치는 거부한다. 단일 -S와 QMP 검증 및 임대 대조 후 한 번만 cont하고 제어 잠금 해제와 준비 통지를 한다. 재연결도 임대를 검사한다. Windows 11은 브로커 list의 partitions_checked=true와 선택 신원을 claim 전에 요구하고 verify가 반환한 모든 컨트롤러를 실행 기록과 대조한다. 마지막 임대 연결이 닫히면 브로커가 독립 복구한다. 두 자식 종료 후 관리자는 종료 기록을 갱신하고 생존 잠금을 놓는다. 종료 기록 실패도 VFIO 회수 상태와 함께 표시하고 관리자 확인 전 변경을 차단한다.

#### 5.5.6 SSD 동결건조

- 사용자 전용 `/api/studio/ssd-profiles`에서 로컬 Studio 데이터 디렉터리의 공용 NVMe 프로파일을 관리한다. CLI·에이전트에는 노출하지 않는다. GET은 `{profiles:[{id,name,revision,rule_count,captured_count}]}`, GET /{id}는 `{id,revision,name,rules}`, POST는 `{name,rules}`, PUT /{id}는 `{revision,name,rules}`로 저장한 상세를 반환한다. DELETE /{id}?revision=… 는 204다. id는 32자리 소문자 hex, revision은 내용의 SHA-256 hex다. 이름 1~64자, 규칙 1~16384개, 전체 데이터 64 MiB 이하. 충돌은 409다. 직접 입력·가져오기는 defined로 저장하며 같은 프로파일에서 변경하지 않은 수집 규칙만 captured로 유지한다.
- GET /devices는 Studio 서버 로컬의 `{devices:[{id,path,model,serial}],message:string|null}`이다. POST /capture에 `{device_id,name,confirmed:true}`를 보내면 다시 식별한 로컬 NVMe에서 고정된 읽기 전용 Identify Controller와 SMART/Health Get Log Page, 지원 시 Firmware Slot 로그를 수집해 새 상세를 반환한다. 비동기 알림을 유지하도록 RAE=1로 읽고 RAE=1 원본과 같은 내용을 RAE=0으로도 재생하도록 두 규칙을 저장한다. 장치 경로나 임의 명령, 권한 상승은 받지 않는다. Security Send는 장치를 변경할 수 있어 자동 발행하지 않는다.
- 외부에서 기록한 관리 명령은 POST /trace에 `{entries:[{sqe,cqe,buffer}]}`를 보내 저장 전 `{rules:[...]}`로 변환한다. sqe는 64바이트 명령, cqe는 같은 CID의 16바이트 완료 항목(SQID 0), buffer는 Send 입력이나 성공한 읽기 결과다. 모두 원시 바이트의 hex 문자열이며 전송이 없으면 빈 문자열이다. 완료 상태는 phase를 제외한다. 지원 명령·크기·중복 검사는 저장과 같다. 보안 프로토콜 데이터가 포함될 수 있다. 장치에 명령을 보내지 않으며 검증할 수 없는 외부 출처이므로 직접 정의로 취급한다. 사용자가 저장 전 검토·수정할 수 있다.
- 규칙은 `{opcode,nsid,cdw,offset,length,payload,status,data,source}`다. 명령은 앞의 여섯 필드다. opcode는 Identify(6), Get Log Page(2, SMART LID 2), Security Send(129), Receive(130)이며 nsid와 cdw[6]은 uint32(CDW10~15)다. 로그는 NUMD와 CDW12~13, 보안은 CDW11을 0으로 정규화하고 offset(로그의 4바이트 정렬 byte 위치, JS 안전 정수)과 length(0~1048576 바이트, Identify 4096, 로그 양수 4의 배수)로 따로 표현한다. 그 외 offset은 0이다. payload는 Send 입력, data는 성공한 읽기 응답이며 해당하지 않는 값은 빈 문자열이다. 길이를 일치시킨 hex를 쓴다. status는 phase 제외 NVMe 상태 0~32767, source는 captured 또는 defined다.
- POST /{id}/replay는 명령을 받고 선택 쿼리 `revision`이 있으면 일치하는 버전에서만 검사한다. Studio는 화면에 표시한 revision을 항상 전송하며 409가 발생하면 검사 상태를 초기화하고 다시 조회해야 한다. API에서 revision 생략 시 기존 단건 검사와 호환되도록 최신 버전을 사용한다. 응답으로 `{action:"respond"|"emulate"|"abort",status:number|null,data:string,source:"captured"|"defined"|null}`를 돌려준다. 일치하는 명령을 우선하고 중복을 거절한다. 규칙 없는 Identify와 Format NVM, 드라이버 필수 관리 명령(큐 생성·삭제, Abort, Set/Get Features, AER)은 QEMU 기본 구현으로 넘긴다. 나머지 미정의 관리 명령은 Abort(7)다. 일반 블록 I/O는 프로파일에 저장하지 않는다.
- Linux 호스트(WSL2·SSH 포함)의 영구 VM 시작에 선택적 `ssd_profile_id`, `ssd_profile_revision`과 confirmed:true를 함께 받는다. 실제 디스크·직접 할당·Windows 11과 양립하지 않는다. status의 `freeze_dry:boolean`은 해당 QEMU의 확장 지원 여부다. instances[].ssd_profile은 실행 시점의 `{id,name,revision}` 또는 null이다. 선택은 실행별이며 수정·삭제해도 기존 실행에는 영향이 없다. 규칙은 표준 입력으로 전송하고 시리얼·보안 데이터가 게스트와 대상 호스트에 전달됨을 안내한다.
- 전용 QEMU의 `nvme,ssd-profile=/proc/self/fd/N`과 1 GiB null-co 네임스페이스 하나를 사용한다. 쓰기는 버린다. 실행 전에 `-device nvme,help`에서 `ssd-profile=<str>`, `ssd-profile-v2-1m=<bool>`, `ssd-profile-v3=<bool>`을 함께 확인하며 구버전이면 동결건조 연결을 거절한다. 기본 규칙 파일은 ASCII `SSDFDR01`, uint32 규칙 수, 각 규칙마다 uint32 opcode, nsid, cdw[6], uint64 offset, uint32 length, status, payload 바이트 수, data 바이트 수, 이어서 payload와 data 원본 바이트다. 정수는 little endian, 패딩은 없다.

##### 5.5.6.1 동결건조 확장 계약

- 프로파일 상세와 POST·PUT에 선택 필드 `serial: string | null`을 둔다. 공백만으로 구성되지 않은 출력 가능 ASCII 1~20자이며 생략·null은 원래 응답을 사용한다. 지정 시 정적 검사와 VM의 모든 성공한 Identify Controller(CNS 1)에서 SN(바이트 4~23)을 오른쪽 공백으로 채워 대체한다. 수집 규칙과 출처는 보존한다. 지정한 경우에만 `SSDFDR03`을 사용하며 규칙 수 직후 20바이트 SN을 넣고 나머지는 SSDFDR02와 같다.
- VM의 단일 null-co 장치에서 Namespace Management(0x0d)의 삭제·생성과 Attachment(0x15)의 분리·연결을 처리한다. NSID 1 한 개, 1 GiB 이내의 같은 NSZE·NCAP, LBAF 0 또는 4를 지원한다. 삭제는 연결도 해제하고 재생성 직후에는 미연결이다. Identify의 컨트롤러 ID·용량·목록, Changed Namespace List 및 I/O에 적용한다. 할당된 NS가 없어도 Identify Namespace의 전체 지정(0xffffffff)으로 포맷 정보를 조회할 수 있다. 포맷·네임스페이스 변경은 VM 실행 동안만 유지한다. 정적 검사는 상태 변경 명령을 emulate로 분류한다.
- 표준 SMART 전체 기준값이 없는 경우도 VM의 성공한 I/O를 집계한다. NSID 1 조회는 연결 중에만 가능하며 전용 기준값이 없으면 전체 기준값을 사용한다. 전체 기준값 없이 부분 성공 규칙만 일치하면 해당 범위의 원본에 증가량을 반영한다. 정확히 일치하는 오류 규칙을 우선한다. NSID 1과 전체 지정 외의 SMART는 정확히 일치한 기존 규칙을 그대로 재생한다. 규칙 없는 표준 SMART, 변경 목록과 명령 효과 로그는 정적 검사에서 emulate로 분류한다.
- 네임스페이스 변경과 포맷은 다른 컨트롤러 또는 예약된 컨트롤러 슬롯이 없는 전용 서브시스템에서만 허용한다. VM의 Command Effects 로그(LID 5)는 수집값이 있어도 Namespace Management, Attachment, Format의 항목을 가상 장치의 지원 여부와 효과에 맞춘다. 세 명령 모두 다른 네임스페이스의 I/O도 완료해야 한다(CSE=2). 정적 검사에서 이 항목과 겹치는 성공 응답은 emulate로 표시한다.
- SMART 부분 규칙이 카운터의 중간부터 시작하고 전체 기준값이 없으면 하위 바이트의 자리올림을 알 수 없으므로 해당 카운터의 수집값은 보존한다.
- SMART 경고 바이트에는 수집한 경고와 가상 컨트롤러의 현재 경고를 OR로 합산한다. 프로파일에서 지원하지 않는 Doorbell Buffer Config는 Identify Controller와 Command Effects에서 지원 표시를 지운다.

- 사용자 전용 SSH Linux 수집은 같은 /devices와 /capture에 `environment_id=ssh:…`, `connection_version`을 함께 지정한다(조회는 쿼리, 수집은 본문). 둘 다 생략하면 기존 로컬 수집이다. POSIX SSH 대상과 접속 지문을 확인하고, 원격 Python 3 고정 스크립트로 같은 읽기 전용 항목만 가져온다. 선택 ID는 대상과 장치에 귀속한다. Studio가 권한을 올리지 않는다.
- `SsdTraceDialog`가 외부 기록 입력·누락 확인·변환 요청을 관리한다. 프로파일 편집기는 변환에 성공한 결과만 반영한다. 관찰 전용 기록은 편집 중인 규칙을 그대로 둔다.
- `--allow-incomplete`로 변환한 파일에는 `dropped`와 `missed`를 보존한다. 누락이 있으면 사용자에게 두 수치를 표시하고 해당 가져오기에서 명시적으로 동의한 뒤에만 병합한다. /trace는 두 수치(생략 시 각각 0) 중 하나라도 양수이면 `accept_incomplete:true`를 요구한다. 이미 한도 초과가 확인된 SSH 수집은 스냅샷을 읽기 전에 중단하고 별도 파일 변환을 안내한다.
- /trace는 기본적으로 중복을 거절한다. 선택 값 `latest:true`에서는 완료 순으로 받은 유효한 항목 중 같은 명령 키의 마지막 응답을 남긴 뒤 프로파일 한도를 검사한다. latest 모드 입력은 16384건, 기본 모드는 128건이며 원시 버퍼 합계 32 MiB까지다. 외부 수집기는 동일 장치별로 나눠 기존 entries JSON을 출력한다. I/O 데이터와 누락된 응답은 규칙에 포함하지 않는다.
- 관리 큐 Vendor Specific opcode 0xc0~0xff 중 하위 두 비트가 0(전송 없음), 1(Send), 2(Receive)인 규칙을 추가한다. CDW10~15 원문과 전송 길이를 사용한다. 수집 기록은 buffer 길이를 사용하므로 실패한 Receive의 요청 길이는 별도 `length`(바이트)가 필요하다. 양방향 전송은 제외한다. 규칙·재생 결과에 선택적 `result`(CQE DW0, uint32, 기본 0)를 둔다. Vendor 또는 0이 아닌 result가 있거나 기존 한도(128개·1 MiB)를 넘으면 SSDFDR02를 쓰며 기존 56바이트 헤더 뒤에 규칙별 uint32 result를 추가한다. 그 밖에는 SSDFDR01을 유지한다.
- 전용 QEMU에서 SMART(LID 2)는 성공한 전체 512바이트 규칙을 기준으로 VM 실행별 읽기·쓰기 명령 수와 전송량, 가동 시간 증가량을 합산한다. 같은 NSID의 부분 조회와 RAE 변형도 동일한 누적값을 본다. 오류 응답을 우선하고 원본 프로파일을 변경하지 않는다. 서버의 정적 재생 검사에는 실행 통계를 적용하지 않는다.

- /trace의 latest 모드에서는 기존 편집 중인 `base` 규칙 배열(최대 16384개)을 먼저 병합할 수 있다. Vendor 규칙은 SQE에서 전송 길이를 일괄 추론할 수 없으므로 같은 opcode·NSID·CDW 조합의 길이가 서로 다르면 저장을 거절한다. QEMU는 일치한 규칙의 길이를 사용한다. Vendor 프로토콜을 신뢰할 수 있는 격리 게스트에서만 사용한다.
- 실시간 기록은 실제 Linux 호스트의 nvme-pci 드라이버를 사용하는 소프트웨어에 한정한다. QEMU 프록시·게스트 기록·VFIO 수집은 제공하지 않는다. Format NVM 등 상태 변경 명령은 정적 성공 규칙을 만들지 않는다. 가상 SSD의 Format은 QEMU의 단일 null-co 네임스페이스에서만 메타데이터·보호 정보·보안 삭제 없이 LBAF 0(512 B)과 4(4096 B)를 지원한다. Identify Namespace(CNS 0)는 QEMU의 실제 가상 용량·포맷 정보를 사용하며 수집한 성공 데이터로 대체하지 않는다. 활성 NS 목록 등 토폴로지도 QEMU가 관리한다. Set/Get Features, 큐 관리, AER, Abort와 지원되는 일반 I/O는 QEMU 자체 상태를 따른다. 실제 SSD로 전달하는 경로는 없다.

- 사용자가 관리자 설치형 수집기를 실행 중이면 `POST /ssd-profiles/collector`로 SSH에서 한 세션을 종료·가져올 수 있다. 요청은 `{environment_id,connection_version,bdf,session_id,stopped,confirmed:true,include_vendor:boolean,base:Rule[]}`이다. GET /ssd-profiles/collector?environment_id=…&connection_version=… 으로 먼저 조회한 ssd_capture 세션의 32자리 hex session_id, 종료 여부(stopped), PCI 주소(bdf), Vendor 설정(include_vendor)을 읽기 직전에 대조하고 debugfs 스냅샷을 읽는다. 스냅샷 헤더의 세션 ID도 일치해야 한다. GET은 재생 대상 관리 명령의 최대 요청 바이트 수 `max_payload_bytes`와 건별 한도 초과 횟수 `oversize_count`도 제공한다. 수집 중 바뀔 수 있는 통계는 POST 확인값에서 제외한다. 설치·권한 상승·장치 명령 발행·모듈 제거는 하지 않는다. `vendor=1` 세션은 단방향 Vendor Send(opcode 0xc0 이상, 하위 2비트 01)의 입력도 수집한다. Linux 드라이버의 DMA 매핑 전 제출 준비 시점에 복사하고 같은 컨트롤러·요청·명령 ID와 파라미터의 완료에 연결한다. 실제 버스에서 관측한 바이트와 동일하다고 보장하지 않는다. `SSDTRC04`는 03과 같은 헤더와 레코드 배치를 사용하며 Send는 성공·오류 모두 length 바이트 입력을 보관한다. 01~03에서 수집한 Send는 재생하지 않는다. 입력이 다른 Send는 별도 규칙이고 입력까지 같은 경우 최종 완료만 재생한다. 짝이 없거나 입력이 불완전한 경우 누락으로 표시하며 임의 데이터를 대신 채우지 않는다. 양방향 Vendor 명령은 관찰 전용, Security Send/Receive는 수집 제외다. 최초 읽기가 수집을 중단하며 SSH 오류가 나도 자동 재시도하지 않는다. 누락이나 손상이 있으면 변환을 거부한다. 응답은 `{rules:Rule[],reads:int,writes:int,other_io:int,skipped:int,captured:int,observations:[{opcode,nsid,cdw,status,result,count}]}`이다. 완료 순서로 latest 병합 후 직접 정의로 검토하며 저장은 별도다. 중복 키는 최신 완료 위치로 옮긴다. 같은 범위의 SMART RAE 변형은 가장 최근 성공한 전체 응답을 공유한다. 전체 SMART(위치 0·512바이트)만 성공과 실패를 수집기에서 별도 슬롯에 둔다. 동일 키의 최종 완료가 오류이면 정확한 요청에는 오류를 재생하고 직전 성공 데이터는 선택 필드 `smart_base`로 유지한다. SSDFDR02에서 이 경우에만 오류 규칙의 payload 자리에 512바이트 기준값을 저장한다. 전체 SMART 규칙의 상대적 순서는 마지막 성공 순서(성공이 없으면 마지막 완료 순서)이며 기준값도 프로파일 용량에 포함한다.

- Vendor 규칙의 선택 속성 `state`(요구 상태), `next_state`(성공 후 변경할 상태)는 0~65535 정수다. 생략 또는 null이면 각각 모든 상태와 변경 없음이다. VM 실행별 컨트롤러 상태는 0에서 시작하고 성공한 Vendor 명령에만 반응한다. 같은 요청에 상태별 규칙을 여러 개 둘 수 있으나 무조건 규칙과 섞지 않는다. 상태가 다르면 Abort이며 오류·DMA 실패 시 상태를 유지한다. SSDFDR02의 Vendor 전용 미사용 offset 영역에 하위 uint32 state+1, 상위 uint32 next_state+1을 넣는다(각각 0은 생략). 정적 검사 요청의 state는 현재 상태(기본 0), 응답의 next_state는 처리 후 상태다. 서버에 세션을 남기지 않는다. 설명은 편집기에서 제한된 한국어 형식으로 해석해 JSON 초안으로만 반영한다. 임의 프로그램이나 모델을 실행하지 않는다.

- Vendor 명령과 Telemetry는 세션 단위로 수집에 동의하면 별도 설명 없이 일괄 변환·저장할 수 있다. 개별 명령 확인 절차는 없다. 명령별 입력과 파라미터가 일치하면 마지막 완료 결과를 그대로 재생한다. 상태 설명은 저장 이후 선택적으로 추가한다. 기존 상태 규칙을 새 기록이 암묵적으로 무효화하지 않는다. 사용자 정의 상태 동작이 있는 동일 Vendor 요청은 후속 일괄 수집에서 보존하며 응답 갱신을 건너뛴 명령 종류 수(`/trace`와 `/collector`의 `preserved`)를 표시한다.
- 한 세션당 16384건·32 MiB, 프로파일은 여러 번 합쳐 16384개·64 MiB까지 보관한다. 명령 하나는 최대 1 MiB를 전송한다. 128개, 합계 1 MiB 또는 명령당 64 KiB를 초과하는 프로파일은 SSDFDR02를 사용한다. 수집 단계에서는 동일한 Vendor 읽기·Get Log·Identify의 반복이 버퍼를 소진하지 않도록 최근 결과로 합칠 수 있다. 수집 누락·초과는 성공으로 다루지 않는다.

## 6. Agent 연동

`frontend/src/components/agent/AgentChat.tsx`는 대화 패널을 구성한다. 같은 디렉터리의 `useAgentChatClient.ts`는 HTTP 요청과 실행 이벤트를 처리하고, `useAgentRuntime.tsx`는 제공자별 모델 목록과 저장된 실행 옵션을 동기화한다.

- `이번 대화 $`는 같은 워크스페이스·제공자의 같은 대화에서 agent-loom이 보고한 비용을 누적한다. SQLite에 비용 이벤트를 먼저 저장해 재시작 후 복원하고, 재연결 시 이미 저장된 비용은 다시 더하지 않는다. 비용을 보고하지 않는 실행은 기존 합계를 유지한다.
- Claude 채팅에는 대화 비용과 별도로 GatewayCLI 사용액과 한도를 `$12.34/$50.00(25%)` 형식으로 표시한다. 인증된 `GET /api/studio/agent/gateway-budget`는 Windows Studio 서버에 설치된 `C:\Program Files\GatewayCLI\statusline.exe`에 빈 JSON 객체를 보내고, 상태줄에서 이 형식으로 단독 표시된 필드만 읽어 `{used_usd, limit_usd, used_percent}`로 돌려준다. 파일이 없거나 해당 필드를 읽지 못하면 `null`이며 화면에는 표시하지 않는다. 실행 경로와 입력은 고정이며 상태줄 원문은 노출하지 않는다. 조회 결과는 서버 프로세스에서 15초 재사용하며, 활성 Claude 채팅은 열릴 때와 30초 간격으로 조회한다.
- 채팅 입력창 위의 컨텍스트 표시에는 agent-loom의 공통 미터를 사용한다. 주 모델의 최근 호출 사용량과 한도(`context_usage` 또는 모델 설정), Local LLM의 입력 예산이 있으면 해당 기준의 사용 비율을 막대와 백분율로 표시한다. 마우스를 올리면 `컨텍스트 35.7k 토큰`처럼 사용량을 보여 준다. 한도를 알 수 없으면 토큰 수만 표시한다. Codex는 SDK가 보고한 한도를 쓰며 보조 요약 호출은 반영하지 않는다. Claude는 SDK 결과에 주 모델의 한도가 없으면 같은 턴의 `Stop` 훅에 실린 한도를 쓴다.
- Codex와 Claude 구독 사용 중에는 채팅 입력창 위 컨텍스트 표시 왼쪽에 같은 막대와 백분율 형식으로 주간 사용량을 표시한다. 열린 패널에서 agent-loom의 `/api/runtime/subscription-usage`를 조회한다. Codex는 계정의 7일 한도를 읽고, Claude는 같은 Runtime의 구독 실행에서 받은 전체 모델 7일 한도 이벤트를 사용한다. 공급자가 값을 제공하지 않으면 표시를 숨긴다.
- `AgentHub`: (workspace_id, provider_id)별로 런타임, `AgentService`, FastAPI 앱을 지연 생성한다. 세션은 위 SQLite 경로에 저장한다.
  - 네 종류 모두 agent-loom의 `build_agent_service`와 `create_app`으로 조립한다. 설정은 `providers.yaml`(과 아래 `local-llms/` 디렉터리)에서만 오며 `AGENT_*` 환경 변수와 `.env`는 읽지 않는다.
  - 앱은 최대 8개를 유지하고, 넘으면 열린 HTTP 요청과 실행 중인 Run이 둘 다 없는 것부터 닫는다. `providers.yaml`(또는 Local LLM YAML, `local-llms/`의 파일)이 바뀌면 해당 앱을 유휴일 때 다시 만들고, 항목이 없어졌으면 유휴 앱을 닫고 404다. Provider가 바뀌거나 지워져도 재연결 유예 중인 Run의 상태 조회·재연결·승인·취소 요청은 기존 앱에 닿는다.
  - Run 한도는 2시간이고 공통 `max_steps`는 50이다. SSD·Dev의 Codex 주 대화와 Studio 관리 Codex 자식은 자체 셸·파일 변경(`codex_max_native_calls="unlimited"`)과 각 프로필에 등록된 모든 호스트 도구(`codex_unlimited_tools`)의 호출 횟수를 제한하지 않는다. 도구별 권한과 승인 정책은 유지한다. 자식은 별도 임시 세션에서 호스트 도구 없이 Codex 자체 셸을 읽기 전용으로 쓴다. 이 설정은 Local LLM 위임과 대화 압축에는 적용하지 않는다.
  - Local LLM 대화(Dev·SSD·DB·Excel)와 Local 위임은 agent-loom 3.9의 `use_local_steps` 또는 `use_config_steps`를 켠다. [Pi](https://github.com/earendil-works/pi/blob/d5c6ac060b2949b62a0ff274da7e27fb10ed0cbb/packages/agent/src/agent-loop.ts#L188-L327)처럼 도구 호출이나 추가 지시가 있으면 50단계 이후에도 계속한다. [OpenCode](https://opencode.ai/docs/agents/#steps)처럼 Local YAML 최상위에 양의 정수 `steps`를 지정하면 마지막 단계는 도구 없는 답변 전용이고 새 사용자 지시를 반영하면 처음부터 센다. 같은 도구와 인자가 세 번 연속 나오면 실행 전에 별도로 확인한다. 거절·만료·승인 채널 부재 시 남은 호출을 실행하지 않고 결과를 요약한다. Run 시간과 수동 압축 한도는 유지한다.
  - Codex는 App Server의 `turn/completed` 상태로 성공과 실패를 구분한다. 사용자 중지나 시간 만료 시 진행 중인 턴에 `turn/interrupt`를 요청하고 응답이 없으면 연결을 닫는다. 승인·질문·계획 카드 대기도 2시간에 들어간다(6.2). 스트림은 작업 출력이 없는 동안에도 SSE keepalive를 보낸다.
- Provider는 `providers.yaml`에서 읽는다. `codex`(Codex SDK), `claude`(CLI 존재 시 사용 가능), `local`(Local LLM YAML), `openai`(base_url, model, API 키 환경 변수 이름). API 키 값은 파일에 저장하지 않는다.
  - 파일이 없으면 주석이 달린 기본 파일(`codex`, `claude` 순)을 만든다. 항목: `id`, `kind`, `label?`, `enabled?`와 종류별 필드(`claude`: `cli_path?`, `api_key_env?`, `auth?`, `setting_sources?` / `local`: `config` / `openai`: `base_url`, `model`, `models?`, `api_key_env` 또는 `no_api_key: true`).
  - Codex는 기존 기본 파일에도 보이도록 이전 버전의 기본 파일만 읽을 때 메모리에서 앞에 추가한다. 사용자가 편집한 파일에는 `- {id: codex, kind: codex}`를 직접 추가한다. 기존 선택과 세션은 유지한다. PATH의 Codex CLI와 그 CLI의 ChatGPT 로그인을 쓴다. Windows에서는 PATH의 `codex.exe` 또는 PATH의 `codex.cmd`와 함께 설치된 공식 npm 패키지의 `codex.exe`를 실행한다. 인증되지 않은 경우 `codex login`을 안내하고 API 키로 전환하지 않는다.
  - Claude는 `cli_path`가 있으면 지정한 CLI를, 생략하면 PATH 또는 Claude Code 기본 설치 위치에서 찾은 CLI를 쓴다. 계정 조회와 모델 조회, Run은 검증한 CLI 경로를 사용한다. Studio는 소스 실행과 Windows 배포 모두 agent-loom의 시스템 CLI 전용 모드를 사용한다. 설치된 CLI를 찾을 수 없으면 Provider에서 그 이유를 표시한다.
  - 기존 관리 파일이나 대화 기록이 codex id를 쓰면 기본 항목을 자동 추가하지 않는다. Codex 대화는 다른 종류의 같은 id가 남긴 기록과 섞이지 않도록 `sessions/<workspace_id>/<provider_id>.codex.sqlite3`에 저장한다.
  - Dev·SSD·Excel·DB의 Codex 기본 모델은 GPT-6.2-Sol이다. App Server 계정 목록에 있는 GPT-6.3-Astra도 직접 선택할 수 있다. 메시지와 압축은 선택한 모델 ID를 명시하고, 스레드에서 확인한 모델로만 턴을 시작한다. 선택한 모델이 없으면 중단한다. 기본 추론 강도는 모델이 지원하는 경우 High다. 위임한 읽기 전용 Codex 자식은 GPT-6.2-Sol을 고정으로 사용한다.
  - SSD·Dev의 Codex 권한은 서버에서 `로컬 전체 권한`으로 고정한다. 카탈로그에는 권한 선택지가 없고 저장된 권한은 요청에서 제외한다. 일반 Workspace 작업에서 App Server의 샌드박스를 해제하고 자체 셸·파일 편집을 승인 없이 사용한다. 공유 터미널 및 등록된 WSL·SSH 작업과 대상 그룹 명령은 Studio 도구로 처리한다. 대상 그룹이 지정되면 자체 실행 환경을 끄고 일반 승인 모드에서 선택한 대상에 Studio 명령 도구를 사용한다. 로컬 Workspace 파일을 직접 다루려면 그룹을 해제한다. Studio 도구는 로컬 전체 권한에서도 강제 승인을 유지한다. 자체 셸 실행과 파일 변경은 채팅의 도구 기록에 표시한다. Codex 자식과 Local LLM 대상의 위임 조건은 6.4를 따른다.
  - 네 Studio가 같은 ProviderCatalog, provider_settings, agent-loom의 build_agent_service와 AgentChat을 사용한다. 모델 목록·기본값·인증은 Provider의 런타임 카탈로그에서 정한다. 각 Studio의 저장된 선택과 대화는 분리하고, 도구 프로필에 따라 권한 선택만 숨긴다. 파생 앱은 WebToolProfile.allowed_providers로 조립할 수 있는 제공자 종류를 제한하고 같은 목록으로 선택기를 구성할 수 있다.
  - 채팅은 agent-loom의 자동 압축 표시를 공통으로 사용한다. Local LLM이 입력 한도 때문에 이력 체크포인트를 갱신하거나 Claude·Codex가 해당 대화의 압축 완료를 알리면 응답 중에도 대화 안에 ‘컨텍스트를 자동으로 압축했어요’를 표시한다. 저장한 대화도 같은 위치에 표시한다. 기존 /compact 수동 요약과 구분하며 토큰 사용률만으로 추정하지 않는다.
  - 실제 모델을 쓰는 Studio 검증은 Codex에서는 GPT Sol, Claude에서는 가장 낮은 등급의 Haiku만 사용한다. 전송 전 모델 ID를 확인할 수 없으면 중단한다(AGENTS.md).
  - Claude 인증: 처음 선택되는 인증은 아래 `auth`(생략하면 `auto`)다. `api_key_env`에 환경 변수 이름을 적으면 채팅의 인증 선택에서 "API 키"를 고를 수 있다(처음 선택은 `auth`를 따른다). 적어 둔 변수가 없으면 그 Provider는 `available: false`다. agent-loom의 `AGENT_CLAUDE_API_KEY`는 읽지 않는다.
  - Claude API 키 모드는 `api_key_env`가 가리키는 키를 `ANTHROPIC_API_KEY`로 CLI에 전달한다. Anthropic 호환 게이트웨이는 Studio 프로세스 환경의 `ANTHROPIC_BASE_URL`로 지정한다. agent-loom은 구독 모드에서 이 URL을 비우고, API 키 모드에서는 `ANTHROPIC_AUTH_TOKEN`을 비운다.
  - `api_key_env`가 없는 Claude 항목에서는 인증 선택의 "API 키"가 사용 불가로 보이고, 안내 문구가 `providers.yaml`의 실제 경로와 `api_key_env` 필드를 알려 준다(agent-loom 기본 안내인 `AGENT_CLAUDE_API_KEY`는 나오지 않는다).
  - Claude `auth`: 채팅에서 처음 선택되는 인증(`auto` | `subscription` | `api_key` | `cloud` | `gateway`, 생략하면 `auto`)이며 agent-loom `claude_auth`로 넘긴다(`AGENT_CLAUDE_AUTH`는 읽지 않는다). `auto`는 카탈로그를 만들 때 감지된 클라우드 공급자, 커스텀 HTTPS `ANTHROPIC_BASE_URL`, 구독 로그인 순으로 고른다(agent-loom 15.7). 게이트웨이는 기존 환경과 Claude Code 사용자 설정의 인증을 사용한다. `auth: api_key`에는 `api_key_env`가 필요하다. 모델 목록은 게이트웨이를 포함한 기본 인증의 환경에서 검증된 Claude Code CLI의 초기화 응답을 읽어 표시한다. 목록을 읽을 수 없으면 기본 모델 목록을 쓰고, 게이트웨이에 구성된 기본 모델 ID가 있으면 함께 표시한다. 기본 파일의 `auth` 안내 주석은 파일을 새로 만들 때만 들어간다.
  - 잘못된 항목, 꺼진 항목, 환경 변수가 없는 항목, CLI를 찾지 못한 항목은 목록에 `available: false`와 `reason`으로 남는다. 가짜 항목은 만들지 않는다.
- 설정 화면(Provider)에서 추가하는 Local LLM은 사용자가 주석을 달아 고치는 `providers.yaml`을 다시 쓰지 않고 `<data>/local-llms/<id>.yaml`에 agent-loom Local LLM YAML 그대로 둔다(`agent/local_llms.py`, REST는 4.2).
  - Local LLM의 모델 목록 조회와 채팅 요청에서 HTTP 401·403을 받으면 agent-loom이 요청 종류, 상태 코드, 클라이언트의 API 키 설정 여부를 구분해 안내한다. 거부된 요청이 클라이언트에 설정된 프록시를 거쳤으면 이를 표시한다. 키 값이나 서버 응답 원문은 표시하지 않는다.
  - 파일 하나가 `kind: local` Provider 하나다. id는 파일 이름(`.yaml` 제외), 이름은 YAML의 `label`(없으면 id)이다. 목록에는 `providers.yaml` 항목 다음에 파일 이름 순으로 붙고 `managed: true`다. `.yaml`이 아닌 파일과 `.`으로 시작하는 파일(쓰는 중인 임시 파일)은 보지 않는다.
  - 파일 이름이 id 규칙에 맞지 않거나, 다른 Provider id와 겹치거나(대소문자 무시. Windows에서 대화 기록 DB 이름이 겹치지 않게), 키 값으로 보이는 필드(`providers.yaml`과 같은 이름 목록, 어느 깊이든)가 있으면 그 파일은 `available: false`인 오류 항목이 된다. 겹친 쪽이 앞의 항목을 가리지 않는다. 목록의 id가 겹치지 않게 id가 겹친 파일과 이름이 규칙에 맞지 않는 파일의 항목 id는 `managed-N`이다(겹친 파일의 `local_llm_id`는 파일 이름 그대로, 이름이 맞지 않는 파일에는 없다). 키 값 필드가 있는 파일은 파일 이름을 id로 쓴다.
  - `providers.yaml`을 지금 읽지 못하면(편집 중 문법 오류, 저장하는 순간의 잠금) 마지막으로 읽은 `providers.yaml`의 id와 겹치는지 본다. 이 서버 실행 중 한 번도 읽지 못했으면 겹치는지 알 수 없으므로 관리 파일은 모두 `available: false`다. 파일이 잠깐 깨진 사이에 관리 파일이 `claude` 같은 id를 차지해 메시지가 다른 서버로 가지 않게 하기 위함이다.
  - 파일을 열지 못하면(백신·인덱서·편집기가 잠깐 잠근 경우 등) 내용(`api_key_env`)을 모르므로 그 파일 이름을 id로 쓰는 `available: false` 오류 항목이 되고, 파일이 바뀌지 않아도 다음 요청에서 다시 읽는다(7.10).
  - 사용 가능 여부는 `providers.yaml`의 `local` 항목과 같다(agent-loom 로더로 읽힐 것). 파일을 추가·수정·삭제하면 `providers.yaml`을 바꾼 것과 같이 다음 요청부터 반영된다. 설정 화면이 파일을 바꾸면 서버가 바로 다시 읽는다(키 보호, 7.10).
  - 만들기·고치기는 같은 디렉터리의 임시 파일에 쓰고 agent-loom 로더로 검증한 뒤 바꾼다(만들기는 하드 링크로 기존 파일을 덮어쓰지 않는다). 지워도 대화 기록 DB는 남는다.
  - 화면에서 고칠 수 있는 것은 이 디렉터리의 파일뿐이다. `providers.yaml`의 `local` 항목은 화면에 "providers.yaml에서 관리"로 읽기 전용으로 보인다. 기본 `providers.yaml`의 안내 주석(새로 만들 때만)은 설정 화면에서도 Local LLM을 추가할 수 있다고 알린다.
- Studio 공통 시스템 지시는 내부 추론과 도구에 쓰는 설명, 위임 작업을 간결한 영어로 작성하도록 요청한다. 사용자가 따로 언어를 지정하지 않으면 답변·진행 상황·질문·승인 안내는 사용자의 입력 언어를 따른다. 코드·경로·검색어·식별자·데이터·인용문은 원문을 유지한다. Dev·SSD·DB·Excel의 모든 Provider에 적용하며 서버가 반환한 추론이나 도구 출력을 번역하지 않는다. 주 에이전트의 시스템 프롬프트는 다음 순서로 구성한다.
  - Claude는 Claude Code preset 뒤에, Local/OpenAI는 agent-loom 기본 Agent Prompt 뒤에 SSD Studio 지시를 붙인다.
  - `agent/prompts/domain.md`의 Identity → System 순으로 역할과 장치 안전 원칙, 실행 환경 및 도구 사용 규칙을 제시한다. System 안에 미구현 기능 안내, 위임 조건과 Provider별 도구 지시(`claude.md`, `codex.md`, `local.md`, OpenAI 호환은 `loop.md`)를 넣는다.
  - Local LLM 주 채팅의 `local.md`는 도구 검색과 호출을 분리하고, SSH 작업 요청 시 Workspace 파일 확인, 등록된 환경과 터미널 선택, 셸 준비 상태 확인, `exec_command.stdin_file` 전송과 검증, 대화형 실행과 터미널 결과 확인을 안내한다.
  - `agent/prompts/workflow.md`의 Doing tasks → Proactiveness → Tone and style → Output efficiency 순으로 작업 절차와 자율 행동 범위를 정하고, 응답 지시를 SSD Studio 지시의 맨 끝에 둔다. Doing tasks 아래의 Context management는 모든 Provider에 적용한다. 가능한 경우 서브에이전트를 적극 활용한다.
  - Dev·SSD의 주 에이전트는 코드 리뷰 요청과 커밋 전 변경분 검토를 반드시 별도 컨텍스트의 허용된 서브에이전트에 맡긴다. 문서·설정·주석만 바뀐 커밋은 리뷰 요청이 없으면 생략할 수 있다. 리뷰 범위와 관련 경로만 전달하며 서브에이전트는 변경분과 호출부를 읽기 전용으로 검토한다. 직접 검토로 대체할 수 없다. 위임할 수 없거나 검토가 끝나지 않으면 사유를 알리고 커밋하지 않는다. 수정분도 독립 재검토를 거쳐 Critical/Major 지적이 모두 해소된 뒤에만 커밋한다.
  - Codex·Claude·Local의 Studio 위임 도구는 등록된 다른 프로젝트나 Worktree의 절대 루트 경로를 `workspace`로 받을 수 있다. 생략하면 현재 Workspace를 쓰되, 외부 절대 참조만 전달하면 해당 경로를 포함하는 등록 Workspace를 찾는다. 여러 Workspace의 변경은 각각 따로 검토한다. 위임 시 등록 상태와 실제 참조 경로를 검증하고, 선택한 루트를 Local 자식의 읽기 전용 파일 도구와 Codex 자식의 셸 작업 디렉터리에 적용한다. 외부 Workspace의 Local 자식에는 파일 조회 도구만 제공한다. 이름 지정 위임은 승인 카드에 명시한 Workspace나 절대 참조 경로를 함께 표시한다. 부모의 작업 디렉터리와 대화 저장 위치는 유지한다. Claude 자체 서브에이전트에는 대상 루트와 절대 경로를 전달하고 허용된 로컬 셸에서 `git -C`로 검토한다.
  - Local에서 도구 호출을 담은 응답이 출력 한도에 세 번 연속 잘리면 잘린 호출을 실행하지 않고 중단한다. 호출이 없는 출력 한도 종료는 재시도하지 않는다.
  - Runtime Context: `ContextProvider`가 매 턴 현재 호스트, 프로젝트, Workspace, 실행 환경, 터미널 목록(사용자가 보고 있는 터미널 표시), 산출물을 제공. 3,600자 이내로 자른다(Claude는 시스템 프롬프트와 Context를 합쳐 12,000자까지만 받는다)
- 구현되지 않은 기능(VM 전원·그래픽 에이전트 제어, 장치 식별 기반 보호)은 프롬프트에서 사용 가능하다고 안내하지 않는다. `/bootstrap`의 `features`에 에이전트 전용 제한을 더해 "이 빌드에 없는 기능" 절을 만든다. 동결건조는 사용자 전용이다.
- 슬래시 명령: chat-ui 기본 명령 `/clear`(새 대화)·`/compact`(대화 요약, agent-loom `docs/architecture.md` 16장)를 그대로 쓴다. 입력창 안내에 `/ 명령`을 넣고, `AgentChat`은 `compact` 스트림도 메시지 스트림처럼 `trackStream`으로 감싸 패널 활동에 넣는다. 압축은 도구를 실행하지 않고, 요약문은 세션 DB에 체크포인트로 저장된다. Codex도 같은 명령을 쓰며, 압축에 성공하면 다음 메시지부터 새 SDK 스레드에 요약을 전달한다.

#### 병렬 작업과 전환

- 작업 단위는 Workspace·Provider 안의 개별 대화다. 채팅 헤더의 `새 대화` 또는 `/clear`로 같은 Worktree와 Provider에서 별도 대화를 열 수 있고, 헤더 작업 메뉴에서 현재 프로젝트의 새 Worktree도 열 수 있다. 새 대화는 첫 메시지를 보낼 때 서버 세션을 만든다. API와 세션 DB는 Workspace·Provider 단위로 유지하며 동시 실행은 세션 ID 단위로 제어한다.
- 대화마다 채팅과 스트림이 따로 있다. 숨은 패널도 실행과 승인·질문·계획 대기를 유지한다. 승인·응답·중지는 해당 세션으로만 보낸다. 각 대화에는 별도 입력 초안이 있고, 모델 설정은 기존대로 Provider별로 저장한다. 같은 Worktree에서 연 대화는 작업 폴더와 터미널 목록을 공유한다. 로컬 서버가 실제로 동시에 추론할 수 있는 요청 수는 서버 설정과 자원에 달려 있다.
- 화면 시작 시 사용 가능한 Provider별로 모델 목록을 한 번씩 병렬 조회한다. Workspace나 대화가 없어도 동작한다. 네 Studio가 목록과 진행 중인 조회를 공유하며 창 포커스, 대화 전환, 선택창 열기는 조회를 유발하지 않는다. 서버는 Provider 설정별로 agent-loom ModelDiscoveryCache를 공유한다. 실행의 인증·권한과 실제 모델 검사는 각 런타임이 수행한다.
- Local LLM 실행 중에는 같은 Studio·프로젝트·Workspace·Provider의 새 대화도 실행 시작 시점의 목록을 사용한다. 모델 응답의 `previous_mounts`는 이전 설정을 사용하는 앱의 경로 목록이다. Dev·SSD의 `previous_mount_projects`는 이전 앱의 경로별 프로젝트 ID를 담는다. 새 창도 같은 프로젝트의 이 경로에서는 앱의 실행 옵션을 쓰며, 이전 앱이 남은 동안만 `GET /agent/models/{provider_id}/mounts`로 경로 목록과 revision을 확인한다. 마지막 실행 종료 후 최신 설정을 표시한다.
- 같은 브라우저의 다른 탭에는 모델 저장·새로고침과 Local LLM 설정 변경 시 storage 이벤트로 변경 사실만 알린다. Codex는 공유 모델 목록을 제공할 때 CLI 로그인 상태와 격리 지원 여부를 별도로 확인한다. 로그인 확인 실패 시 이전 모델 목록으로 전송하지 않으며 격리 지원이 없으면 DB·Excel에서도 전송을 차단한다.
- 설정 → 모델에서 제공자별 새로고침, 모델 ID 추가·수정, 표시 이름 변경과 변경 취소를 제공한다. 사용자 지정 항목만 studio.json에 Provider 종류와 ID별로 저장한다. Codex는 계정에서 확인한 ID만 선택할 수 있다. 설정에서 등록한 Local LLM의 모델 ID와 서버 연결은 모델 탭에서도 Provider 탭과 같은 YAML 편집기를 쓴다. Provider 설정을 다시 읽으면 변경된 구성을 반영한다. 진행 중인 대화는 종료 후 적용하며 대화와 초안은 유지한다. Local LLM에서 삭제한 모델이나 변경 전 기본 모델을 쓰던 대화는 새 기본 모델을 따르고 유효한 별도 선택과 권한은 유지한다.
- 모델 목록에서는 부연 설명(`description`)을 생략하고 사용 불가 사유는 표시한다. 모델 설정에서 직접 Provider를 바꾸면 같은 Workspace 안에서 작성 중인 텍스트만 선택한 Provider로 옮긴다. 기존 대화 기록·첨부·실행은 원래 패널에 남는다. 대상 대화에 초안이 있거나 실행 중이면 별도 새 대화에 옮긴다. 대화 메뉴나 Workspace 전환으로는 옮기지 않는다. Excel·DB에서는 각각 같은 통합 문서·데이터 소스 안에서만 입력을 유지한다.
- 권한 모드가 있는 Provider는 모델 설정 팝업의 권한 섹션에 선택지를 표시한다. 권한 변경의 적용 시점과 승인 정책은 기존 규칙을 따른다.
- SSD·Dev에서 Claude의 기본 권한 모드는 `로컬 전체 권한`(`bypassPermissions`)이다. 자체 로컬 명령과 편집을 승인 없이 실행하며, 대상 그룹의 자체 셸 차단과 Studio 도구의 강제 승인은 적용한다. 기본 추론 강도는 모델이 지원하는 경우 `Medium`이다. 새 대화마다 로컬 전체 권한으로 시작하며 저장된 모델과 추론 강도는 유지한다. 플랜 선택은 현재 창의 대화 키별로 보관해 패널을 내렸다가 초안을 복원해도 유지한다.
- `AgentChat`은 메시지와 요약 스트림의 상태를 `agentActivity`에 보고한다. `ChatPanel.onRunStateChange`가 알려 주는 열린 승인·입력 요청이 하나라도 있으면 응답 대기, 그 밖의 진행 중인 스트림은 실행 중이다. 재연결로 복원한 요청도 포함한다. `run_completed`만 완료이며 `run_failed`와 예기치 않은 스트림 종료는 실패, `run_cancelled`와 사용자 중지는 취소다. SSD·Dev의 Codex는 재연결 시도 중에는 실행 상태를 유지한다. 같은 요청의 종료 이벤트를 실행 조회로 확인하면 그 결과를 따르고, 복구하지 못하면 대화 기록 재조회 성공 여부나 대상 PC 선택 등 입력창 상태와 관계없이 실패로 표시한다. 프로젝트 트리와 모델 설정에는 진행 중인 작업만 표시한다.
- 헤더 작업 메뉴에는 대화별로 프로젝트·브랜치 또는 Workspace, Provider, 최근 요청과 실행 상태를 표시한다. 현재 Workspace에서 열어 둔 유휴 대화와 작성 중인 초안도 선택할 수 있다. 새 대화는 첫 메시지를 보내거나 초안을 입력하면 메뉴에 나타난다. 저장된 대화의 제목은 대화 기록 목록에서 읽고, 제목이 없으면 세션 ID를 표시한다. 대화 기록에서 열려 있는 세션 ID를 고르면 기존 패널을 다시 연다. 유휴 패널이 보관 한도(4개)로 해제돼도 해당 대화나 초안으로 돌아갈 수 있다. 대화가 삭제되거나 Workspace가 제거되거나 유휴 Provider가 삭제되면 해당 작업 항목을 지운다. Workspace·Provider를 다시 고르면 마지막으로 본 대화가 열리며 기존에 저장된 세션 ID도 읽는다.
- SSD·Dev에서 헤더 버튼, `/clear`, 제스처로 새 대화를 열면 같은 Workspace·Provider의 완료·실패·취소된 작업과 유휴 대화를 작업 메뉴와 브라우저의 열린 세션 목록에서 정리한다. 실행 중이거나 응답을 기다리는 대화, 전송하지 않은 텍스트·이미지 또는 처리 중인 추가 지시가 있는 대화는 유지한다. Codex는 저장된 세션과 실행 상태를 조회하는 동안에도 패널을 유지한다. 서버의 대화 기록은 그대로 두며 기록 목록이나 좌우 제스처로 다시 열 수 있다.
- Codex와 Claude는 에이전트와 대화의 헤더, 작업 메뉴, 모델 선택에서 브랜드 아이콘을 표시한다. 아이콘은 로컬 에셋으로 제공하며, 이름과 실행 상태도 텍스트로 표시한다. chat-ui의 `ChatPanel.titleIcon`과 `RuntimeProviderGroup.icon`·`RuntimeProviderChoice.icon`은 호스트에서 선택적으로 전달하는 장식 이미지다. [Codex 앱 아이콘 출처](https://github.com/errhythm/ccswap/blob/main/docs/provider-logos.md), [Anthropic 미디어 자료](https://www.anthropic.com/press-kit)

### 6.1 Agent Tool

`agent/tools.py`는 도구 등록과 개별 입력·실행을 담당한다. `agent/command_tool.py`의 `CommandTool`은 승인과 실행 직전에 같은 방식으로 `CommandCall`을 구성하고 `command_policy.py`의 판정을 적용한다. 공유 터미널 입력의 누적·제어 키 해석은 `agent/terminal_input.py`에 둔다. 승인 판정 시 `TerminalInputs.has_lines`가 참일 때만 종료된 터미널의 입력 기록을 정리한다. 기록 한도를 초과한 경우에는 정리 여부와 무관하게 모든 줄을 계속 알 수 없는 상태로 본다(7.6).

`terminal_run`, `exec_command`, `artifact_run`의 `timeout_seconds`는 1~3,600초다. 생략하거나 `null`이면 대상 실행 환경이 WSL일 때 900초, 그 밖에는 120초다. 도구 실행의 바깥 한도는 결과 수집을 포함해 3,660초다. 터미널에서 시한을 넘긴 명령은 계속 실행될 수 있고 비대화형 캡처는 시한에 로컬 프로세스 종료 또는 SSH 채널 닫기를 시도한다.

Codex의 기본 셸 이름과 겹치는 Studio `exec_command`는 SDK에만 `host_exec_command`로 표시한다. 기존 승인·저장·고정 경로에서는 `exec_command` 그대로다.

모두 Service API만 호출한다.

| Tool | 승인 | 설명 |
|---|---|---|
| `terminal_list` | 없음 | 터미널 세션과 실행 대상. SSH 셸에는 `environment_id`와 로그인 방식을 표시한다. 공유 셸의 허용 디스크를 사용자가 지정했으면 함께 보인다(7.4) |
| `terminal_read` | 없음 | 세션 최근 출력. SSH에서는 `wait_for_output_seconds`(기본 0, 최대 60) 동안 새 출력이나 종료를 기다릴 수 있다. 출력만으로 인증 성공을 단정하지 않는다 |
| `terminal_open` | 필요 | 새 터미널 세션. 공유 로그인은 터미널을 먼저 표시하고 최대 120초 동안 인증·셸 시작 또는 종료를 기다려 결과를 보고한다. 완료된 Run은 자동 재개하지 않는다 |
| `terminal_run` | 필요 | 공유 터미널에서 명령 실행, 출력과 exit code 반환 |
| `terminal_send_input` | 필요 | 대화형 프롬프트에 입력 전송 |
| `exec_command` | 필요 | 비대화형 실행, stdout/stderr/exit code 분리. 선택 인자 `stdin_file`은 현재 Workspace 기준 일반 파일 상대 경로다. `ExecService.run`은 Workspace 루트와 상대 경로를 받아 파일 탐색기와 같은 경로·링크 검사를 거친 파일을 표준 입력으로 보낸다. 기본 입력은 없다. SSH에서는 산출물 출력 캡처와 함께 5.3을 따르며 승인 후 등록한 접속 설정이 바뀌면 중단한다. |
| `artifact_list` | 없음 | 등록된 산출물. `command` 종류는 `path` 대신 `command=…`로 보인다 |
| `artifact_propose` | 저장할 때 사용자 확인 | 실행 파일 경로를 등록 카드로 제안한다(9.4). Tool은 조회와 검증만 한다 |
| `artifact_run` | 필요 | 산출물 실행(출력 캡처, 새 공유 터미널, 기존 공유 터미널). 상대 경로 산출물은 Tool의 Workspace(worktree 포함) 기준. `command` 종류는 저장한 명령 줄을 그대로 쓰고 추가 인수를 받지 않는다(9.1) |
| 파일 Tool (Local/OpenAI) | 쓰기만 필요 | agent-loom Workspace 파일 Tool |

- 터미널 Tool은 그 Workspace의 터미널과 Workspace에 속하지 않은 터미널만 다룬다. 다른 Workspace의 터미널은 없는 것으로 취급한다.
- 산출물 터미널(9.3): `terminal_list`와 Runtime Context의 터미널 줄에 `runs artifact '<이름>' (not a shell)`을 붙인다. 이름은 지금 등록된 산출물에서 찾고, 지워졌으면 터미널 제목을 쓴다. `terminal_read`는 두 방식 모두 지원하고 `terminal_send_input`은 일회성 실행에만 허용한다. 전용 셸 입력, `terminal_run`, `terminal_id`를 준 `artifact_run`은 승인 전에 거부한다. 허용 디스크 지정은 적용되지 않는다.
- 산출물은 사용자가 화면의 대화 상자에서 저장한다(9.2, 9.4). 계획 모드에서는 실행 파일 등록 제안을 호출할 수 없다.
- 승인은 agent-loom 승인 게이트가 `Tool.approval_async()`의 결과에 따라 묻는다. 기본 비동기 훅은 `Tool.approval()`을 호출한다. `terminal_open`은 일반 승인을 요청한다. `exec_command`의 입력 파일은 명령과 함께 승인 카드에 표시한다. 승인 뒤 입력 경로가 바뀌면 실행하지 않는다. 명령을 실행하거나 터미널에 입력하는 Tool(이하 명령 Tool: `terminal_run`, `terminal_send_input`, `exec_command`, `artifact_run`)은 호출마다 명령을 분류하고(7.2) 판정 규칙(7.5)으로 `force`와 카드 내용을 정한다. 다른 호스트로 넘어가는 명령은 묻지 않고 실행하지 않는다. 사용자가 등록한 `artifact_run`만 예외로 실행한다(7.5).
- 권한 모드와 게이트:

  | Provider | 표시 | 권한 모드 | 게이트 | 일반 요청 | `force` 요청 |
  |---|---|---|---|---|---|
  | Local LLM·OpenAI 호환 | 일반 | `default` | `ask` | 묻는다 | 묻는다 |
  | | 모두 허용 | `bypassPermissions` | `bypass` | 묻지 않고 실행 | 묻는다 |
  | | 계획 | `plan` | `read_only` | 실행하지 않음 | 실행하지 않음 |
  | Codex | 로컬 전체 권한 | `nativeFullAccess` | `bypass` (대상 그룹은 `ask`) | 로컬에서 묻지 않고 실행 | 묻는다 |
  | Claude | 로컬 전체 권한 | `bypassPermissions` | `bypass` | 묻지 않고 실행 | 묻는다 |
  | | 플랜 | `plan` | `read_only` | 실행하지 않음 | 실행하지 않음 |

  조회 Tool(`terminal_list`, `terminal_read`, `artifact_list`)은 승인이 없고, 구체 클래스에 `read_only = True`를 선언해 계획 모드를 포함한 모든 모드에서 실행한다. 셋 다 상태를 바꾸지 않는다(터미널 입력, 제어권, 줄 추적, 허용 디스크 지정, 저장 상태). 게이트 `read_only`(계획 모드)는 이 표식이 없는 Tool을 실행하지 않고, Local·OpenAI 호환은 모델 요청에 넣지도 않는다. 명령 Tool과 `terminal_open`에는 표식을 달지 않는다. Workspace 파일 Tool의 읽기(`fs_read`, `fs_list`, `fs_glob`, `fs_grep`)는 agent-loom이 표식을 단다. 사용자가 거부하거나 승인 시한이 지나면 실행하지 않고 모델에 오류를 돌려준다. 승인 요청을 받을 수 없는 Run(클라이언트가 `tool_approvals`를 보내지 않은 경우)에서는 묻는 호출을 실행하지 않는다. 한 번 허용한 명령·대상을 기억해 다시 묻지 않는 기능은 없다.
- 승인 카드(`details`) 항목:

  | 항목 | 내용 |
  |---|---|
  | `작업`, `대상`, `터미널` | 작업 종류, 실행 대상(환경 이름, 로컬/WSL/원격과 접속 주소), 터미널. 확인할 수 없으면 "확인할 수 없는 터미널: …", "확인할 수 없는 실행 환경: …" |
  | `명령` / `입력` | 실행할 명령 전체. `terminal_send_input`은 제어 문자를 `<Enter>`, `<Ctrl-C>`, `<Esc>`처럼 보인다 |
  | `산출물`, `방식`, `작업 디렉터리` | `artifact_run`: 등록 경로·기본 인수·추가 인수로 만든 명령 줄, 실행 방식(출력 캡처, 새 공유 터미널, 공유 터미널), 작업 디렉터리. 명령을 만들 수 없으면 `확인` |
  | `줄에 남은 입력` | 그 터미널에 에이전트가 보낸 글이 남아 있을 때 끝 400자(7.6) |
  | `경고` | op가 있을 때. 장치 도구 op가 있으면 "저장 장치의 데이터를 지우거나 바꿀 수 있습니다. 대상 장치를 확인하세요.", 판정 불가(`?`) op뿐이면 "이 명령이 저장 장치에 쓰는지 확인할 수 없습니다. 쓰기 대상을 확인하세요." |
  | `사유` | op마다 "사유 (대상: …)", 대상이 없으면 "(대상 모름)", 일부만 알면 ", 그 밖에 모르는 대상"을 붙인다. 허용 디스크 지정을 적용할 수 있으면 대상마다 `[허용 디스크]` 또는 `[지정 안 됨]`을 붙인다. 장치 도구 op가 앞, 판정 불가 사유가 뒤 |
  | `허용 디스크` | 허용 디스크를 켠 공유 셸의 op가 있을 때: `지정: …`(모두 포함이면 "— 모든 대상이 지정에 포함됨(모두 허용 모드에서는 묻지 않음)"), `지정 없음`, `적용 안 함: <까닭>`. 대화형 컨테이너·VM 진입이면 판정과 무관하게 "실행하면 이 터미널의 허용 디스크 지정을 지운다" |

- 실행 직전 재판정: 승인을 요청할 때 (분류한 문자열, op 집합, 실행 대상, `force`, 파괴적이면 허용 디스크 설정 버전)을 Tool 인스턴스에 호출별로 기록한다(최근 256개). 실행을 시작할 때(터미널 제어를 얻거나 프로세스를 띄우기 전) 같은 값을 다시 만들어 비교하고, 다음 중 하나면 실행하지 않고 다시 호출해 새 승인을 받으라는 오류를 모델에 돌려준다.
  - 명령 줄이나 실행 대상(실행 환경, 작업 디렉터리, 터미널, 그 터미널에 남은 입력, 산출물 실행 방식)이 바뀜. `exec_command`와 `artifact_run`은 SSH 접속 설정 버전도 확인하며 `exec_command`는 표준 입력 파일 경로를 비교한다.
  - 승인 때 없던 op가 생김
  - 승인 때 `force`가 아니었는데 지금 `force`임
  - 파괴적 판정이 기댄 허용 디스크 설정 버전이 바뀜(같은 목록을 다시 지정해도 버전은 오른다)

  승인 카드가 떠 있는 동안 사용자나 다른 호출이 터미널에 입력했거나, 산출물 등록·허용 디스크 설정이 바뀐 경우다. 기록이 없으면(256개 밖으로 밀려남) op와 표준 입력 파일이 모두 없을 때만 실행한다. 카드의 표시 전용 값(터미널 제목 등)은 비교하지 않는다. 지정 덕에 묻지 않은 호출은 재판정 뒤 입력 직전에 한 번 더 확인한다(쓰기 직전 확인, 7.5).
- Claude에서는 위 Tool이 `mcp__host__<이름>`으로 보인다. Claude Code 자체 셸 Tool(`Bash`, `PowerShell`)은 Studio의 명령 정책(7.7)을 거치고, 그 밖의 자체 Tool(파일 등)은 Claude Code 권한 모드를 따른다.
- Local LLM·OpenAI 호환의 파일 Tool(agent-loom)은 분류기를 거치지 않는다. 쓰기만 `force` 없는 승인을 요청한다.

### 6.2 질문·계획·할 일

agent-loom의 대화형 도구(`AskUserQuestion`, `ExitPlanMode`, `TodoWrite`, agent-loom `docs/architecture.md` 12장)를 쓴다. Studio는 `ChatPanel`의 `requestPopups`를 켠다.

- 도구 승인과 질문은 대화 스크롤과 독립된 입력창 위 팝업으로 표시한다. 터미널과 권한 설정은 계속 쓸 수 있다. 숨은 대화는 기존 응답 대기 표시를 유지하고 해당 대화로 돌아올 때 팝업이 보인다. 여러 요청은 전환할 수 있다. 접기와 Esc는 응답을 전송하지 않는다. 처리·만료·취소 시 대기 팝업에서 제외한다. 도구 승인 결과는 현재 열린 대화의 해당 차례에 접힌 기록으로 표시한다.
- 질문은 한 페이지에 하나씩 표시한다. 이전·다음으로 이동하거나 팝업을 접어도 선택, 기타 입력과 메모를 보존한다. 마지막 답변까지 작성한 뒤 한 번에 제출한다. 전체 건너뛰기는 질문 묶음 전체에 적용한다. 계획 검토와 처리된 질문 기록은 기존 표시를 유지한다.

- 켜기: `AgentChat`은 `createHttpAgentClient`의 `respondToUserInput`을 그대로 넘기므로 chat-ui가 메시지마다 `user_input: true`를 보내고 질문·계획 카드를 띄운다. 응답 POST는 4.4의 마운트를 거쳐 그 Run을 가진 앱에 닿는다.
- Claude와 Loop Provider는 agent-loom 기본값(모두 켬)을 쓴다. `providers.yaml`에는 끄는 설정이 없다. Local LLM은 모델 YAML의 `interactive_tools`로 모델별로 끌 수 있다.
- SSD·Dev의 Codex 주 대화는 App Server의 비동기 메시지에 포함된 선택형 질문과 직접 응답을 기다리는 질문을 같은 질문 팝업으로 표시한다. 비동기 답변은 실행 중인 턴에 보내고, 이미 완료된 경우 같은 Run과 스레드에서 답변으로 다음 턴을 시작한다. 일반 텍스트는 질문으로 추정하지 않는다. 격리된 DB·Excel과 위임 자식은 제외한다.
- Loop Provider는 `AskUserQuestion`의 질문과 선택지 정의를 요청 안에 직접 넣고 질문 길이 한도를 1999자로 표시한다. 중첩 스키마와 길이 한도를 처리하는 로컬 서버의 문법 생성기와 호환하기 위해서다(agent-loom 12.9).
- Claude는 로컬 전체 권한과 읽기 전용 플랜만 노출한다. 모드 변경은 다음 메시지부터 적용한다. 플랜에서는 대화로 계획을 전달하며 사용자가 로컬 전체 권한을 선택해 실행을 요청한다.
- Local·OpenAI 호환은 계획 승인 뒤 일반(`default`)·모두 허용(`bypassPermissions`)으로 이어 갈 수 있다.
- 계획 카드와 처리 기록의 **크게 보기**는 `ChatPanel.onOpenPlan`으로 중앙에 읽기 전용 계획 화면을 연다. 터미널은 뒤에서 유지되고, 승인·피드백은 에이전트 패널에서 한다. 계획은 Workspace와 Provider별 에이전트 패널에서 하나씩 보관한다. 같은 패널에서 다른 계획을 열면 교체하고, 다른 대화로 바꾸거나 새 대화를 시작하면 닫는다.
- `onPlanRequestChange`로 전송 중·실패와 처리 결과를 중앙에 반영한다. 중앙에 **계속 계획 요청됨** 상태의 요청 카드가 열려 있고 같은 실행에서 다른 대기 계획이 오면 새 계획으로 전환한다. **닫기** 또는 중앙 화면에서 `Esc`를 누르면 **크게 보기**로 초점이 돌아간다. 해당 버튼을 쓸 수 없으면 에이전트 제목으로, 패널이 접혀 있으면 패널 열기 버튼으로 돌아간다. 대화 변경 시 초점이 중앙 화면에 있으면 같은 대체 위치로 돌려준다.
- 모드 동기화: `permission_mode_changed`를 받으면 `onPermissionModeChange`로 런타임 선택(`useRuntimeOptions.setOptions`)을 바꾼다. 선택은 Provider별로 저장되므로 같은 Provider의 다른 Workspace 패널도 다시 보일 때 그 모드로 바뀐다.
- Studio는 기본 대화와 자식 실행 기록의 하단에서 할 일 목록을 숨긴다(`showTodos={false}`). `TodoWrite` 상태는 에이전트 실행과 대화 기록에서 사용한다.
- 패널 활동: 질문·계획 카드 대기도 승인 대기와 같이 "응답 대기"로 프로젝트 트리와 에이전트 헤더에 표시한다(숨은 패널 포함).
- 카드에는 별도 제한 시간이 없다. Run 시작부터 2시간이 지나면 `RUN_TIMEOUT`으로 끝나고 카드는 닫힌다.

### 6.3 추론("생각") 표시

agent-loom의 추론 출력(agent-loom `docs/architecture.md` 13장)과 chat-ui의 활동 묶음(agent-loom `docs/chat-ui-design.md` 11장)을 사용한다. 채팅은 연속된 도구 호출과 추론을 기본으로 접힌 한 줄에 모은다. 어시스턴트 본문 앞에 나온 추론은 그 앞의 활동 묶음에 들어가고, 본문은 다음 묶음의 경계를 이룬다.

- 화면: `AgentChat`은 `ChatPanel`에 `showThinking`을 넘기지 않는다(기본 `true`, 표시).
  - 실시간 실행과 대화 기록에서 묶음은 기본으로 접혀 있다. 묶음 제목을 누르면 기록 순서대로 추론과 도구 줄을 볼 수 있다. 도구 상세와 명령 고정은 각 호출 줄에서 이용한다.
  - 대기 중인 승인·질문·계획 카드와 출력 한도·미응답 안내는 묶음 밖에서 바로 볼 수 있다. 내용이 없는 추론 블록은 끝나면 사라진다.
  - 색은 에이전트 패널의 테마 변수(`--ss-*` → `--alc-color-*`, `styles/agent.css`)를 그대로 쓴다.
- 이벤트: `thinking_started`·`thinking_delta`·`thinking_completed`는 `AgentChat`의 `onEvent`에서 아무것도 하지 않는 기본 분기로 간다.
  - 패널 활동(Run 진행, 승인·질문·계획 대기)은 Run·승인·입력 이벤트와 메시지 스트림의 시작·끝(`trackStream`)으로만 바뀐다.
  - `AgentChat`이 일으키는 Workspace 목록 새로 고침은 `READ_ONLY_TOOL`에 없는 Tool의 `tool_call_completed`로만 일어난다.
- Dev·SSD 대화에서 직접 실행한 셸의 `git worktree add`가 성공하면 실행 전 목록에 없고 명령의 경로·브랜치와 일치하는 워크트리 하나를 찾는다. 새 작업 위치를 작업 메뉴와 프로젝트 트리에 반영하고 현재 보고 있는 대화라면 중앙 작업공간도 전환한다. 다른 대화·외부에서 만든 워크트리, 실패, 기록 재생, 대상이 불분명한 경우에는 선택을 유지한다.
- 같은 실행에서 서로 다른 워크트리 생성 호출이 둘 이상 성공하면 경로 표기가 같아도 대화를 옮기지 않고 자동 전환한 화면을 원래 대화로 되돌린다. 같은 호출의 이벤트 재생은 한 번만 센다. 작성 중인 초안이나 예약 메시지가 있으면 기존 작업공간을 유지한다. 자동 전환이 시작되면 옮기기가 끝날 때까지 메시지 입력·예약·끼어들기를 막고 원래 실행의 승인·응답·중지는 허용한다.
- 전환 도중 화면을 새로고침하면 임시 선택에 연결된 원래 대화로 돌아가 실행을 복원한다. 자동 전환은 현재 화면에서 보낸 요청에만 적용한다. 새로고침으로 복원한 실행은 이후 워크트리를 만들어도 자동 전환하지 않는다. 같은 화면의 재연결에서는 서버가 확인한 마지막 이벤트 번호보다 큰 SSE 이벤트를 새 작업으로 처리한다. 재생된 성공 이벤트도 여러 생성 경로가 있는지 판정할 때 포함한다.
- 서버에서 관찰한 이벤트 번호에 공백이 생기거나 공유 터미널의 상대 경로처럼 위치를 확정할 수 없는 로컬 생성 명령이 성공하면 자동 전환을 중단한다. 이미 닫힌 터미널에서 성공한 로컬 생성 기록은 여러 경로가 있는지 확인할 때만 사용한다.
- 실행 중인 대화의 스트림·승인·취소와 실행 루트는 시작한 앱에 남는다. 성공 후 대상 앱의 새 세션에 메시지·도구 결과·압축 이력을 이어 붙이고 다음 요청부터 대상 루트를 사용한다. 원본 기록은 보존한다. 제공자 스레드, 위임 관계, 비용·권한과 작업공간별 설정은 넘기지 않는다. 변경된 대상, 실행 실패 또는 중단 시 원래 대화를 유지한다. DB·Excel은 전환하지 않는다.
- 이어가기 요청을 보내기 전에 원본 워크트리가 사라지면 이동을 중단한다. 요청을 보낸 뒤 원본이 사라지면 서버 응답을 기다린다. 복사 중 Workspace를 ID로 조회할 때는 해당 ID의 후보 경로만 검사한다. 응답에 유효한 세션 ID가 없으면 복사를 재요청하지 않고 오류를 표시한다. 성공 응답을 받은 뒤 워크트리 목록을 다시 조회해 대상 워크트리와 브랜치가 유지되었는지 확인하고 반환된 세션을 연결한다. 브랜치가 없는 워크트리는 HEAD 커밋이 같아야 한다. 대상 삭제로 임시 선택이 자동 해제되면 원래 대화로 돌아간다. 그 사이 사용자가 다른 대화를 선택했으면 그 화면을 유지한다.
- 복사 후 목록 조회는 프로젝트 트리와 같은 순서로 처리한다. `reloadWorkspaces`는 서로 다른 대상을 독립적으로 확인하며, 새 워크트리를 찾는 목록 조회도 별도로 실행한다. 일반 도구 실행 후 자동 갱신은 진행 중인 조회를 공유하고, 조회가 끝나면 겹친 갱신을 모아 한 번 더 읽는다. 수동 새로고침이 겹치면 각 대상과 제한 시간을 유지한 채 다시 검증하고, 전체 경로도 일반 조회로 갱신한다. 최신 목록과 충돌하는 이전 응답은 무시한다. 각 대상의 확인 결과를 합치고 세션을 연결하기 직전에 최신 목록과 다시 대조한다. 검증 요청이 멈추면 최초 확인 시작 후 1분과 3분에 목록 조회만 재시도한다. 각 시도의 제한 시간은 순서대로 1분, 2분, 3분이다. 일시적 통신 오류는 짧은 대기 후 재시도한다. 총 세 번 실패하면 오류를 표시한다. 대상이 바뀌었으면 즉시 연결을 중단한다. 복사된 세션은 대상의 대화 기록에 남는다.
- `verify_checkout`으로 지정한 대상은 연결 경로를 확인하고 Git에서 브랜치 또는 분리된 HEAD를 다시 조회해 처음 읽은 값과 대조한다. 값이 바뀌면 409로 중단한다. 읽기 전용 Git 명령은 최대 180초까지 기다리며 요청 연결이 끊기면 검증과 Git 명령을 취소한다. 도구 성공 직후 이벤트를 전달하기 전의 생성 경로 확인은 최대 20초로 제한하며, 이때 확인하지 못하면 자동 이동을 건너뛴다. 시간 초과 후 검사 정리는 이벤트 전달과 분리하며 늦은 확인 결과를 적용하지 않는다. 일반 조회와 전용 검사 모두 실제 하위 경로 확인 직전에 같은 시스템 시계로 순서를 기록한다. 생성 경로 확인, 대상 탐색과 검증의 파일 검사는 전용 자식 프로세스에서 동시에 두 건까지 실행한다. 취소되거나 180초를 넘기면 해당 프로세스에 종료를 요청한다. 종료 확인이 1초를 넘기면 검사 자리를 반환하고 백그라운드에서 종료를 확인한다. 워크트리 생성 확인 후에는 대상별 탐색 결과가 도착할 때 같은 실행과 브랜치인지 다시 대조한다. 일반 목록 조회와 Git 검토·변경 명령은 기존 제한을 유지한다.
- 이동 검증 중 다른 워크트리의 하위 경로는 파일 시스템에서 조회하지 않는다. 저장된 매핑이 없으면 해당 항목은 `checkout_root_id`가 있고 `path_revision`이 0인 임시 루트로 반환한다. 화면에서는 기존 매핑을 유지하고, 경로를 모르는 새 항목은 별도 일반 조회로 확인한 뒤 표시한다. 등록 폴더가 사라지면 서버는 빈 배열을 반환한다. 응답 본문이 없거나 형식이 잘못되면 기존 목록을 유지하고 조회 실패로 처리한다. 이동 검증에서는 일시적 통신 오류와 같은 방식으로 재시도한다.
- 검증 시작 이후 요청한 목록에서 대상이 바뀌거나 더 최근에 확인한 경로가 대상을 대체하면 진행 중인 검증을 취소한다. 자동 복귀는 현재 Studio에서 해당 프로젝트와 대상이 선택된 상태이거나 공용 선택 상태에서 해당 조합이 자동 해제된 경우에만 허용한다.
- Dev·SSD 대화 클라이언트는 `X-Studio-Project` 헤더로 프로젝트 ID를 전달한다. 헤더가 없으면 기존 경로 기반 조회를 사용한다. 프로젝트를 지정한 대화 요청과 복사는 같은 프로젝트의 앱만 재사용한다. 같은 경로의 다른 프로젝트 앱이 사용 중이거나 시작 중인 앱의 프로젝트를 아직 모르면 충돌로 중단한다. 다른 프로젝트의 유휴 앱은 현재 프로젝트에서 다시 연다. 진행 중인 실행의 재연결·승인·취소는 원래 프로젝트에서만 처리한다.
- 유휴 앱 교체 시 워크트리를 만든 완료된 실행의 확인 기록은 프로젝트·Workspace·Provider별로 앱 캐시 한도만큼 별도 보관한다. 동일한 설정과 경로로 앱을 다시 만들면 이 기록을 복원해 진행 중인 대화 이동을 마친다.
- 이동 검증은 첫 조회부터 마지막 시도가 끝날 때까지 대상 변경을 감지하며, 재시도 대기 중 대상이 바뀌어도 다음 자동 조회 없이 중단한다. 일시적 통신 오류 후 대기 중 수동 새로고침을 누르면 남은 대기를 끝내고 다음 대상 확인을 즉시 실행한다.
- 같은 Workspace 경로가 여러 프로젝트에 등록되면 Studio별로 처음 연 프로젝트가 기존 대화 키를 유지한다. 나머지 프로젝트는 프로젝트 ID가 포함된 별도 키로 패널과 선택을 관리한다. 실행 중인 원래 패널은 해당 프로젝트에 남는다. 서버의 경로별 대화 기록 저장 방식은 유지한다.
- 마운트(4.4)는 이벤트를 그대로 중계한다. Dev·SSD의 실행과 도구 이벤트에서 워크트리 생성에 필요한 실행 식별자·경로·브랜치·성공 여부만 앱 메모리에 한시적으로 보관한다. 공유 터미널에서 현재 경로를 확인할 수 없으면 절대 경로를 사용한다. 추론은 세션 DB의 어시스턴트 메시지(`thinking`)에 함께 저장되고, 그전에 저장된 메시지는 추론 없이 읽힌다.
- 추론은 표시 전용이다.
  - 추론은 Local YAML의 `replay: current_turn`에서만 같은 모델의 현재 턴에 재전송한다. Ollama Qwen 3.5는 이 설정이 기본이다(아래).
  - Claude는 Claude Code CLI가 서명된 사고를 자기 이력에 보존해 다음 요청에 직접 보낸다(agent-loom 13.2 F8). Studio가 보내는 것이 아니다.
  - 새 실행 경로가 아니므로 안전 정책(7장)과 무관하다.
  - 모델이 읽은 경로·값이 본문처럼 추론에 보일 수 있다. 추론은 마스킹하지 않는다.
- Provider별 동작:

  | Provider | 추론 출처 | 모델 선택의 "추론" 토글 |
  |---|---|---|
  | Claude | 기본 표시는 `summarized`(사고 요약)다(agent-loom `thinking_display` 기본값). Studio는 이 값을 바꾸는 설정을 두지 않는다 | 없음. 5.x 모델은 사고를 끌 수 없다 |
  | Local LLM | 서버의 추론 필드(`reasoning_content`, `reasoning`) 또는 답 맨 앞의 `<think>…</think>`. Local YAML `reasoning`으로 정한다(아래) | YAML `reasoning.selectable: true`인 모델만. 처음 상태는 `reasoning.enabled` |
  | OpenAI 호환 | Local과 같은 자동 감지(agent-loom 기본값). `providers.yaml`에 추론 설정은 없다 | 없음 |

  참고: agent-loom이 추론 표시를 넣기 전에는 표시 방식을 정하지 않아 Claude Code CLI 기본값인 `updates`(도구 호출 사이의 진행 메모)가 요청됐다.

- 토글 상태는 모델·권한 모드와 같은 런타임 선택에 Provider별로 저장된다(`ssd-studio.run-options.<provider id>`).
  - 숨은 패널이 다시 보일 때 저장된 선택과 지금 선택을 필드마다 비교해 다르면 저장된 선택으로 맞춘다. 비교·복원 필드는 `model`, `effort`, `permission_mode`, `auth`, `fast`, `thinking`이다.
  - 저장된 `thinking`이 `true`·`false`가 아니면 고르지 않은 것으로 보고 모델의 처음 상태를 쓴다.
- Local YAML의 `server_type: ollama`에서는 agent-loom이 도구가 있는 요청에만 `tool_choice: auto`를 보낸다. `supports_tools: false`는 도구 자체를 끄므로 도구가 필요한 모델에는 생략한다. 서버가 선택 필드를 명시적으로 거부하면 도구 목록은 유지하고 해당 필드만 제외한다(agent-loom 16.7.4).
- Local Ollama에서 서버가 구조화하지 못한 호출은 agent-loom이 본문 전체의 Qwen XML 문법과 제공한 도구의 인자를 검증한 뒤 기존 승인·실행 경로로 보낸다. 모델 항목의 `tool_parser` 기본값 `auto`는 Qwen 3.5 이름을 인식한다(예: `Qwen3.5-35B-A3B:latest`). 별칭에는 `qwen3_xml`, 서버 호출만 쓰려면 `native`로 설정한다. 추론 속 XML은 실행하지 않는다. 도구 실행 후 중복·인자 오류로 거부된 호출 묶음은 아래 답변 복구를 거친다.
- 도구 결과를 보낸 뒤 새 호출 없이 추론이 Qwen 태그로 끝나고 본문이 비거나 본문에 태그 하나만 남으면 Local Ollama가 입력 예산 안에서 기존 결과로 답변을 복구한다(`stop`만 해당, agent-loom 13.7). Qwen 3.5는 아래 절차를 따르고 다른 모델은 도구 없이 최종 답변을 한 번 요청한다. Dev·SSD·Excel·DB Studio 모두 같은 처리를 쓴다.
- Ollama Qwen 3.5(별칭은 `tool_parser: qwen3_xml`)는 컨텍스트 한도를 알면 현재 턴의 완료된 추론을 입력 예산 안에서 도구 결과와 함께 다시 보낸다. `reasoning: {replay: none}`으로 끌 수 있다.
- Ollama Qwen 3.5에서 새 호출 없이 본문이 비거나 `(empty content)`만 있는 정상 종료, 종료 사유가 불명확한 추론 전용 응답은 agent-loom 13.7에 따라 복구한다. 가능하면 임시 assistant 메시지로 추론 다음부터 한 번 이어 쓴다. 이어쓰기에 실패하거나 추론이 반복되거나 도구 태그가 잘못되면 추론만 끄고 기존 도구와 결과로 한 번 더 작업을 이어간다. 같은 호출을 재실행하지 않으며 다른 범위 읽기 등 새 호출은 기존 승인 절차를 거친다. 그래도 진전이 없거나 처음부터 도구가 없으면 도구 없이 최종 답변을 요청한다. 도구를 지원하는 모델이 이때 다시 호출을 보내면 실행하지 않고, 기존 결과를 인용 자료로 바꿔 구조화 출력으로 한 번만 답변을 복구한다. 단계 제한이나 반복 승인 거절도 유지된다. 출력 한도와 콘텐츠 필터로 끝난 응답은 재요청하지 않는다. 복구해도 본문이 없거나 유효하지 않으면 응답 오류로 알린다.
- 첫 출력 전 Local 요청이 HTTP 400·422로 거절되면 채팅에 HTTP 상태와 확인된 거절 분류를 표시한다. 고정 분류는 `local_first_output` 로그의 `rejection_hint`에서도 확인할 수 있다. HTTP 404는 API 주소와 모델 ID 확인을 안내한다. 서버 응답 원문은 표시하거나 기록하지 않는다.
- Local YAML `reasoning`(agent-loom 13.8)은 모델별 설정이 최상위 기본값을 대체한다. 단, 최상위에서 `replay: none`을 명시하면 모델별로 `replay: current_turn`을 지정해야 재전송이 켜진다.
  - 추론 모델에는 `reasoning: {selectable: true}`를 넣어 모델 선택에서 켜고 끌 수 있게 한다. 서버에서 자동으로 알아내지 않는다.
  - 컨텍스트가 작은 모델은 추론이 출력 한도를 다 쓰기 쉽다. 그대로 켜 두면 답 없이 끝나고 "출력 한도에 걸려 답을 끝내지 못했어요"가 보이기 쉽다. Ollama에서 `qwen3:8b`는 기본으로 추론한다.
    - agent-loom 예제(`examples/local-llm.example.yaml`)처럼 기본을 꺼 둔다. 예제는 `qwen3:8b`(`context_window` 4096, `max_output_tokens` 768)에 `reasoning: {selectable: true, enabled: false}`를 둔다.
    - 자주 켜려면 `context_window`와 `max_output_tokens`를 함께 늘린다(예: 16384와 4096). 출력 한도만 늘리면 입력 예산이 줄어 시스템 프롬프트와 Tool 정의만으로 넘칠 수 있다.
  - gpt-oss(harmony)는 `reasoning: {replay: current_turn}`을 검토한다. 도구 호출 중에 이전 추론을 다시 보내는 것이 권장되는 모델이다. 그 엔드포인트에 `server_type`이 있어야 한다.
  - 템플릿이 `<think>`를 미리 넣고 서버가 추론을 나누지 않는 모델(QwQ, R1-Distill 등)은 `reasoning: {starts_open: true}`를 쓴다.
- 확인 범위: 실제 로컬 LLM 서버와 실제 Claude API로는 확인하지 못했다(agent-loom 13.3). Studio 자동 테스트는 가짜 이벤트로 블록 표시, 활동 추적, 목록 새로 고침, 토글 상태 복원을 확인한다.

### 6.4 작업 위임과 fixture 검증

- `delegate_task`는 새 세션에 `instruction`과 선택적인 `references`(경로 등 문자열 목록)만 전달한다. 부모 Run에서 한 번에 한 자식이 실행되며 재요청은 새 세션을 만든다. 부모 마감·취소·종료 시 자식 Run과 도구를 종료하고 정리를 기다린다.
- 다른 Provider로 작업을 넘기려면 사용자의 현재 요청에 명시적인 지시나 허용이 있어야 한다. Claude는 Claude Code의 기본 하네스와 네이티브 하위 에이전트를 유지한다. 로컬 리뷰는 허용된 내장 셸과 파일 도구로 읽기 전용으로 수행한다. Local은 독립 조사나 fixture QA를 같은 선택 모델의 자식 세션으로 위임할 수 있다.
- Codex에서 `target`을 생략하면 Studio 관리 Codex 자식이 읽기 전용 조사나 리뷰를 수행한다. 네이티브 협업 이벤트의 요청 모델만으로는 자식의 실제 모델과 도구를 첫 추론 전에 확인할 수 없어 네이티브 협업은 끈다. 자식도 주 대화와 같은 PATH의 Codex CLI와 기본 하네스를 사용한다. CLI가 없으면 Codex 자식 기능을 부모 도구와 프롬프트에 제공하지 않는다. 부모에는 사용자가 선택한 모델을, 자식에는 `gpt-6.2-sol`을 지정하고, 메시지·압축 요청의 `options.model`과 App Server가 반환하는 스레드 모델을 확인한다. 전용 연결로 새 임시 스레드를 열고 임시 여부, 읽기 전용 샌드박스, 네트워크 차단과 승인 금지를 확인한 뒤 시작한다. 부모 대화는 전달하지 않는다. 내장 셸로 로컬 Workspace를 조회하며 외부 MCP와 재위임은 끈다. 위임 시 전달하는 참조 경로는 Workspace 안으로 제한한다. 내장 셸의 로컬 파일 읽기 범위는 CLI 샌드박스 정책을 따른다. 대상 그룹 Run에서는 로컬 셸을 쓰는 Codex 자식 위임을 거부한다. 큰 로그도 내장 셸로 필요한 구간만 읽는다.
- Orca의 [Codex 스레드 권한 처리](https://github.com/stablyai/orca/blob/efbefc5959d9097bfa0211503e1b2391687e77de/src/main/codex/structured/launch/codex-structured-agent-definition.ts), [샌드박스 응답 해석](https://github.com/stablyai/orca/blob/efbefc5959d9097bfa0211503e1b2391687e77de/src/main/codex/structured/launch/codex-structured-sandbox-policy.ts), [Claude 하위 작업 식별](https://github.com/stablyai/orca/blob/efbefc5959d9097bfa0211503e1b2391687e77de/src/main/claude/subagents/claude-subagent-task-frames.ts)을 참고했다. 각 하네스가 명령을 실행하고 Studio는 실행 권한과 하위 작업 상태를 확인한다.
- 이름이 있는 위임은 `target`으로 활성 `kind: local` Provider의 ID 또는 고유한 표시 이름을 받는다. Claude는 `target`이 필요하고, Local은 생략 시 자신의 선택 모델을 쓴다. Codex는 현재 메시지의 작성창에서 사용자가 Local LLM 위임을 켠 경우에만 이름으로 위임할 수 있다(`client_context.allow_local_delegation: true`). 이 허용은 한 메시지에만 적용되고 도구 인자, 과거 허용, 모델 자동 판단으로 설정되지 않는다. 이름으로 지정한 경우 승인 카드에 대상과 전달 내용을 제시하고, 모두 허용 모드에서도 승인을 받은 뒤에만 자식을 시작한다. 계획 모드는 승인이 필요한 이름 지정 호출을 거부한다. 지정 대상은 해당 Local LLM YAML의 기본 모델을 쓰고, 기본값이 없으면 등록된 사용 가능 모델 중 첫 번째를 쓴다. 대상 설정 변경은 부모 앱이 유휴 상태일 때 반영한다.
- Studio의 위임 도구는 등록된 로컬 대상만 선택할 수 있다. 임의 모델·URL 인자, Claude·Codex·OpenAI 호환 Provider 대상과 자식의 재위임은 서버에서 거부한다.
- Local 자식은 Workspace 파일 읽기 도구를 쓰며 `qa_run_fixture`는 부모와 같은 Workspace에서만 제공한다. 다른 프로젝트를 검토하려면 심볼릭 링크나 정션으로 우회하지 않는 실제 경로를 등록한다. 이 MVP는 실제 장치를 사용하지 않는다. 부모의 장치·명령 도구는 기존 대상 지정 및 승인 정책을 따른다.
- `qa_run_fixture`는 Workspace 상대 경로 `manifest`에 있는 JSON을 읽는다. 형식은 `{"module":"build/parser.wasm","cases":[{"name":"zero","input_hex":"0000","expected":-273}]}`다. `module`은 Workspace 상대 경로이고, WebAssembly 모듈은 import 없이 `memory`, `alloc(i32) -> i32`, `parse(i32, i32) -> i32`를 export한다. 도구가 각 사례마다 새 인스턴스에 가짜 응답 바이트를 복사하고 `parse(주소, 길이)`를 호출한다. 기존 파서를 검증하려면 그 파서를 이 ABI로 감싼 모듈을 빌드한다. 모듈은 호스트 파일·환경·네트워크·장치를 열 수 없고 연산량과 메모리 한도를 적용받는다.
- 부모 도구 결과는 모델 요약, Run 종료 상태, 도구가 관측한 검증 기록을 구분한다. 기록에 사례 이름, 기대·실제 값, 재현할 manifest와 모듈·manifest 체크섬을 담는다. WebAssembly 호출에는 프로세스 종료 코드가 없다. 완료된 검증이 없으면 결과는 검증 불가다. 부모에게 돌려주는 JSON은 최대 4,000자로 제한하고 전체 기록은 자식 세션에서 읽는다. 채팅은 기존 Tool 이벤트로 진행과 결과를 표시하고, 완료·실패·취소 후 기록 열기 버튼을 제공한다.
- 부모 연결을 남기는 방식과 도구 정책은 [OpenCode Task 구현](https://github.com/anomalyco/opencode/blob/v1.18.3/packages/opencode/src/tool/task.ts)을 참고했다. 별도 문맥으로 작업을 시작하고 종료와 취소를 결과에 남기는 방식은 [Pi의 subagent 확장 예제](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/examples/extensions/subagent/index.ts)를 참고했다.

`맡기기` 목록은 도구 실행과 같은 스타일로 접고 펼치며, 네이티브 상태와 Studio 관리 Codex·로컬 위임을 구분한다. 진행 중인 항목은 입력창 위에 표시하며, 하나라도 있으면 제목 오른쪽에 스피너를 표시한다. 완료·상태 미확인 항목은 위임을 시작한 대화 차례에 표시한다. 차례 정보가 없는 예전 기록은 대화 목록 상단에 표시한다. 실시간 목록과 저장된 대화 모두 접힌 제목에서 진행 중·완료·상태 미확인 건수를 볼 수 있다. 실패·중단 항목은 실시간 업데이트와 저장된 대화에서 숨기며 표시할 항목이 없으면 목록도 숨긴다. 목록에 표시된 Studio 자식의 기록은 실행 중에도 열 수 있으며, 종료하면 마지막 기록을 다시 읽는다. Run 종료 시 상태를 저장하므로 대화를 다시 열어도 기록을 열 수 있다. Codex 부모의 스트림이 끊기면 최대 30초 안에 같은 Run으로 재연결한다. 유예가 끝나거나 부모를 취소하면 실행 중인 자식도 정리한다. 종료 상태가 보고되지 않은 네이티브 항목은 `상태 미확인`으로 표시한다.

### 6.5 지침과 스킬

Codex·Claude·Local LLM의 스킬 검색과 도구는 같은 실제 Workspace 경로를 사용한다. 등록 경로의 연결 대상이 바뀌면 유휴 앱을 다시 만든다. 새 메시지와 압축 전에 프로젝트와 작업 폴더의 등록 상태를 확인한다. 경로가 바뀌거나 등록이 해제되면 기존 앱에서 새 실행을 거절하고 진행 중인 실행의 제어 요청은 유지한다.

본문 수신 후 인증 의존성에서 실행 대상 경로를 확인한다. 연결된 Git 작업 트리는 `review_workspace(require_project_directory=True)`로 등록 하위 폴더가 존재하고 실제 경로가 체크아웃 안에 있는지도 확인한다. 하위 폴더가 없으면 상위 폴더의 스킬을 대신 읽지 않는다.

- Codex와 Claude의 일반 채팅에서는 각 CLI가 스킬을 검색하고 본문을 읽는다. Studio는 이 두 Provider에 Local LLM의 스킬 목록이나 `skill_load`를 추가하지 않는다.
- Codex 일반 채팅에서 현재 사용자 입력의 `$이름` 또는 맨 앞의 `/이름`을 명시적 선택으로 처리한다. [Orca](https://github.com/stablyai/orca/blob/54435f96dece7b6b739bb06c48c213f0a5f7b769/src/main/codex/structured/catalog/codex-skill-list.ts)처럼 App Server의 `skills/list`에서 해당 작업 폴더의 활성 항목을 찾는다. 이름이 하나의 경로로 확인되면 원래 텍스트·이미지와 함께 네이티브 `skill` 입력을 보낸다. 목록을 확인할 수 없으면 원문만 보낸다. 대상 그룹·격리 실행에는 이 처리를 적용하지 않는다.
- Claude의 `setting_sources`(기본값 `[user, project]`)는 agent-loom의 `claude_setting_sources`로 전달한다. `user`는 사용자 Claude 설정 디렉터리의 `skills/`, `project`는 프로젝트의 `.claude/skills/`를 Claude Code가 검색하게 한다. 해당 범위의 설정 파일도 적용되므로 환경 변수와 훅이 영향을 줄 수 있다. `project`는 Claude Code가 사용자 `.claude.json`의 `projects`에 현재 Workspace의 실제 절대 경로를 `hasTrustDialogAccepted: true`로 기록한 경우에만 전달한다. 상위 폴더의 신뢰는 상속하지 않는다. Claude 채팅은 CLI와 Studio 도구에 동일한 실제 경로를 사용한다. 등록 경로의 연결 대상이 바뀌면 유휴 앱을 다시 만든다. 기존 앱이 사용 중이면 새 메시지와 압축 요청을 409로 거절하고 진행 중인 실행의 제어 요청은 유지한다. 로컬 터미널과 WSL은 시작 전에 실제 경로를 확정하고 그 경로로 셸을 시작해 워크스페이스와 대조한다. Claude 설정을 허용할 때는 `providers.yaml`의 파일 시각과 크기가 같아도 다시 읽는다. Claude Provider 구성이 바뀌면 진행 중인 실행은 유지하고, 유휴 앱을 다시 만들 때까지 새 실행에서 두 설정 범위를 모두 제외한다. 대상 그룹 실행은 설정 파일의 로컬 훅이 실행되지 않도록 두 범위를 제외한다. 일반 실행마다 CLI가 사용할 실제 경로와 신뢰 기록을 다시 확인한다. 기록이 없거나 읽을 수 없으면 프로젝트를 제외한다. `CLAUDE_CONFIG_DIR`이 상대 경로이면 프로젝트에서 사용자 설정을 읽지 않도록 두 범위를 모두 제외한다. 플랜 모드와 모델 목록 조회에는 두 범위 모두 전달하지 않는다. `[]`로 두 범위를 모두 제외할 수 있다. 게이트웨이 인증은 `claude_isolate_gateway_settings=True`로 설정 파일을 제외해 기존 인증과 모델 조회를 유지한다. 격리된 읽기 전용 실행은 항상 설정 파일과 스킬을 끈다.
- Claude Code의 내장 `Skill` 도구와 권한 정책을 사용한다. 대화 기록과 참고 자료에 들어 있는 명령이 실행되지 않도록 `verbatim_prompts=True`를 유지한다. 사용자 입력의 `/이름`은 CLI 명령으로 직접 실행되지 않는다.
- [Orca의 Claude 입력 처리](https://github.com/stablyai/orca/blob/54435f96dece7b6b739bb06c48c213f0a5f7b769/src/main/claude/structured/dispatch/claude-structured-dispatch.ts)처럼 현재 입력과 부가 문맥을 구분한다. 설정 범위가 있을 때 첫 입력의 `/이름`은 사용 가능한 동명 스킬을 내장 도구로 호출하도록 요청한다. 모델의 호출이나 수동 전용 명령 실행을 보장하지 않는다. 허용된 범위가 없으면 CLI의 `--disable-slash-commands`로 스킬과 명령을 끈다.

#### Local LLM 지침과 스킬

Studio의 인증 주체는 단일 `ssd-studio/local`이다. 데스크톱 프로필은 실행 중인 OS 사용자의 홈과 해당 채팅의 Workspace를 `WorkspaceInstructions`로 조회한다. 브라우저별 사용자를 구분하지 않는다. 별도의 다중 사용자 웹 호스트는 agent-loom 11.1.1의 `StoredSkillInstructions`를 사용한다.

- `kind: local` 주 에이전트는 매 Run마다 agent-loom의 `WorkspaceInstructions`로 Workspace 루트의 `AGENTS.md` 및 프로젝트·서버 사용자 `CLAUDE.md`를 적용한다. Codex의 `AGENTS.override.md`와 사용자 지침, Claude의 `.claude/CLAUDE.md`, `CLAUDE.local.md`, 범위 내 `@파일` 가져오기도 지원한다. 읽는 순서와 상한은 agent-loom 아키텍처 11.1을 따른다. Studio 시스템 지시와 장치·도구 승인 정책이 우선한다.
- 프로젝트와 서버 사용자 디렉터리에서 Claude Code와 Codex 형식의 `SKILL.md`를 찾는다. 모델은 자동 호출 가능한 스킬의 설명을 받고 `skill_load`로 관련 스킬과 참조 파일을 읽는다. `/스킬명 인수`나 `$스킬명`을 입력하면 해당 스킬을 첫 모델 요청에 넣어 도구 호출이 없는 모델에서도 선택할 수 있다. `/clear`와 `/compact`는 Studio 채팅 명령으로 유지된다. 파일 내용은 선택한 Local LLM 엔드포인트로 전송된다.
- [OpenCode](https://github.com/anomalyco/opencode/blob/6a9f2e229eab04fd25035db2f973cf59d4f80dbc/packages/core/src/config/plugin/skill-scan.ts)와 [Pi](https://github.com/earendil-works/pi/blob/d5c6ac060b2949b62a0ff274da7e27fb10ed0cbb/packages/coding-agent/src/core/skills.ts)처럼 분류 폴더 아래도 검색하고 `SKILL.md`가 있는 폴더에서 멈춘다. 숨김 폴더와 검색 루트를 벗어나는 링크를 건너뛴다.
- 지침 및 스킬 검색 기준은 채팅의 실제 로컬 Workspace 경로다. 터미널의 WSL·SSH 작업 폴더로 옮겨가지 않는다. 로컬 위임의 자식 QA 프로필은 기존 도구·컨텍스트 범위(6.4)를 유지한다.

### 6.6 Local LLM 작업 메모리

- Local LLM 주 채팅의 `MarkdownMemory`는 Studio 데이터 디렉터리 아래 `memory/<workspace_id>/LOCAL_MEMORY.md`를 사용한다. 같은 Workspace의 이후 대화와 다른 Local LLM Provider에서 이어지고, 다른 Workspace 및 위임 자식에는 전달되지 않는다. 메모리를 읽을 때 Claude의 파일을 참조하지 않는다.
- Run마다 필요한 기록을 참고 컨텍스트로 읽는다. 모델은 `memory_read`로 기존 항목을 확인하고 `memory_update`로 장기간 유효한 사실과 명시된 선호를 추가·정정·삭제할 수 있다. 변경은 Studio 권한 모드를 따른다. 현재 사용자 요청과 Studio 정책이 기억된 내용보다 우선한다. 기록 정책은 대화 원문, 자격 증명, 임시 작업 상태를 제외한다. 저장한 메모리는 다음 Local LLM 요청에 포함될 수 있다.
- 파일 형식, 중복 정리, 쓰기·읽기 한도 및 오류 처리는 agent-loom의 [Markdown 메모리 계약](../../agent-loom/docs/markdown-memory.md)을 따른다.

### 6.7 실행 중 끼어들기

- Claude가 백그라운드 서브에이전트를 기다릴 때는 본문의 중간 결과로 Run을 끝내지 않는다. SDK가 보고하는 작업 상태에 따라 리뷰와 그 결과를 처리하는 본문 응답까지 같은 Run으로 읽는다. 이 동안 일반 입력은 예약으로 유지하고 Run이 정상 완료된 뒤 전송한다. 명시적인 중지는 대기 중에도 적용한다.

- 일반 메시지 실행 중 `Enter` 또는 `예약`으로 텍스트를 대화별 대기열에 추가한다. 입력창 위에서 순서와 내용을 확인하고 개별 취소할 수 있다. 응답이 정상 완료될 때마다 맨 앞 항목 하나를 일반 메시지로 보낸다. 중지·실패 시 남은 예약은 보류하며 사용자가 재개할 수 있다. 예약은 열린 대화 패널의 메모리에만 유지한다. `Shift+Enter`는 줄바꿈이며 `중지` 버튼도 계속 사용할 수 있다.
- 런타임이 지원하면 예약 항목별로 `끼어들기`를 표시한다. 사용자가 누른 항목만 예약에서 빼서 현재 Run ID로 보낸다. 승인·질문 대기 중에는 예약만 가능하다.
- 예약 메시지 행의 수정 아이콘으로 본문을 바로 고칠 수 있다. `끼어들기`가 표시되면 수정 아이콘은 그 왼쪽에 있다. 저장해도 예약 순서는 유지된다.
- DB의 SQL 초안 조회·검토·실행과 Excel의 변경 검증·적용·되돌리기가 끝날 때까지 `queueBlocked`로 예약 발송을 보류한다.
- 끼어들기도 일반 사용자 메시지와 동일하게 표시한다. 사용자 메시지에 마우스를 올리거나 키보드로 포커스하면 원문 복사와 전송 시각이 보인다. 시각이 없는 과거 메시지는 시간을 표시하지 않는다.
- 추가 프롬프트는 같은 Workspace·Provider·대화·Run에 전달한다. Codex는 네이티브 `turn/steer`를 사용한다. Claude는 열린 스트림에 `priority: now`를 보내 진행 중인 단계를 전환하고, 필요한 경우 그 입력을 처리하는 Claude 응답까지 같은 Studio Run에서 읽는다. Local LLM과 OpenAI 호환 Loop는 진행 중인 모델 응답이나 도구 실행의 경계에서 적용한다. 승인과 질문 응답은 기존 카드로 처리한다. 해당 기능을 제공하지 않는 런타임에서는 끼어들기 버튼이 나타나지 않는다.
- 보낸 입력은 전달될 때까지 `전송 중`으로 표시한다. 실패하면 이유와 입력을 보존하고 초안으로 되돌릴 수 있다. 전달된 프롬프트는 같은 Run의 대화 내역에 남으며 SSE 재연결과 저장된 대화에서 다시 볼 수 있다. 이전 Run이 끝나면 미전달 요청은 실패로 처리한다.
- Orca는 Claude의 **지금 보내기**에 입력 우선순위와 메시지 UUID를 붙이고, Claude가 보고한 UUID로 전달을 확인한다. Studio도 전송 상태를 입력별로 표시하고 실패한 입력을 다시 처리할 수 있게 한다. [Orca 채팅 문서](https://api.onorca.dev/docs/agents/native-chat), [Claude 전송 구현](https://github.com/stablyai/orca/blob/main/src/main/claude/structured/dispatch/claude-structured-dispatch.ts)
- OpenCode는 입력 수락과 실행 반영을 구분하고 다음 모델 호출 전에 추가 프롬프트를 반영한다. Studio는 요청을 실행 ID에 묶고 전달 이벤트가 도착하면 해당 프롬프트를 대화에 반영한다. [OpenCode 세션 계약](https://github.com/anomalyco/opencode/blob/dev/specs/v2/session.md#prompt-admission-precedes-execution)
- pi에서는 `steer`가 도구 실행 경계의 다음 모델 호출에 반영되고 `follow_up`은 작업이 끝난 뒤 실행된다. Studio Loop는 `steer`처럼 도구 결과를 먼저 기록한 뒤 추가 프롬프트를 넣는다. [pi RPC 문서](https://docs.pi.dev/latest/rpc-commands), [루프 구현](https://github.com/earendil-works/pi/blob/main/packages/agent/src/agent-loop.ts)
- 공통 HTTP·이벤트·컴포저 계약은 [agent-loom 아키텍처](../../agent-loom/docs/architecture.md#19-실행-중-끼어들기)를 따른다.

### 6.8 Local LLM 도구 검색

- `kind: local` 주 채팅은 agent-loom의 읽기 전용 `ToolSearch`를 쓴다. 파일 도구, `exec_command`, `delegate_task`는 처음부터 제공하고, `terminal_*`, `artifact_*`, 스킬·메모리 도구는 검색 뒤에 스키마를 제공한다. 위임 자식의 제한된 도구 목록은 그대로다. Claude Code와 Codex의 검색은 각 하네스에 맡기며 `kind: openai`의 노출 방식도 유지한다.
- 입력은 `query`와 선택 사항인 `max_results`(1~5, 기본 5)다. `select:terminal_list,terminal_read`는 정확한 이름을 순서대로 선택한다. 일반 검색은 이름·설명·입력 필드를 비교하며 `+terminal output`처럼 `+`를 붙인 단어는 이름에 있어야 한다.
- 검색은 현재 정책과 계획 모드에서 허용한 도구만 대상으로 한다. 결과에는 이름만 담고 **다음 모델 요청**부터 예산 안에서 스키마를 싣는다. 같은 응답에서 미리 호출할 수 없다. 로딩 상태는 대화별로 저장하며 권한과 스키마를 다시 확인한다. 실제 실행은 6.1의 승인·명령 정책을 그대로 거친다. 검색 완료만으로 Workspace를 다시 읽지 않는다.
- 모델의 컨텍스트가 작으면 기본 도구도 빠질 수 있다. Local LLM 주 채팅에서는 검색으로 다시 불러올 수 없는 비대화형 실행·파일 전송 도구 `exec_command`에 `prioritize_context`를 지정해 우선 유지한다. 검색 직후에는 방금 고른 도구를 우선 담는다. 선택한 도구가 모두 들어가지 않으면 모델에 전달하는 검색 결과의 `unavailable_tools`에 빠진 이름을 적는다. 필요한 도구 하나만 다시 선택할 수 있다.

참고한 구현은 [pi의 지연 도구 활성화](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/extensions/tool-search/tool.ts), [OpenCode의 기본 도구와 검색 대상 분리](https://github.com/anomalyco/opencode/blob/dev/packages/core/src/codemode/catalog.ts), [Orca의 Workspace·에이전트별 필터](https://github.com/stablyai/orca/blob/main/src/main/mcp-servers/mcp-host-list-launch.ts)다.

## 7. 안전 정책

이 절은 지금 동작만 적는다. 방어 대상은 실수하는 에이전트(엉뚱한 디스크, 잘못된 옵션)이고 악의적 우회는 대상이 아니다. 분류기와 승인은 실수를 잡는 그물이고 보안 경계가 아니다. **안전을 보장하지 않는다.** 분류기는 범용 파괴적 명령 탐지기가 아니라 알려진 장치 제어 도구의 대상 식별과 대표적인 위험 명령에 집중한다.

- 사용자가 각 터미널의 허용 디스크와 목록 확인 설정을 관리한다(7.1).
- 분류기(7.2)는 명령 문자열에서 장치 작업(op)과 그 대상, 다른 호스트·컨테이너 진입(hop)을 찾는다.
- 실행 중인 셸에서 허용 디스크만 대상으로 하는 작업에 승인 생략을 적용할 수 있다(7.3~7.5). 시스템 디스크(5.4)가 대상이면 지정했어도 묻는다(7.5).
- 판정 규칙(7.5)은 Studio 명령 Tool과 Claude 자체 셸(7.7)이 함께 쓴다.

### 7.1 허용 디스크와 목록 확인

- 사용자는 로컬·WSL·SSH 셸마다 허용 디스크를 지정한다. 새 셸은 허용 디스크가 꺼져 있다(`disk_allowlist_enabled=false`). 모두 허용 모드에서는 장치 작업 대상이 캐시에서 시스템 디스크로 확인될 때만 추가 승인을 받는다. 대상 불명, 판정 불가, 목록 미조회만으로 묻지 않는다. 이전 `studio.json`의 실행 환경 역할 필드는 읽을 때 무시한다.
- 허용 디스크를 켜면 아래 제한이 추가된다. 끄면 지정과 목록 확인 설정은 세션에 남지만 승인 판정에는 쓰지 않는다. 지정 자동 해제는 기능을 끄지 않는다.
- 허용 디스크 사용 중 목록 확인이 켜져 있으면 현재 성공 목록에서 장치 식별값을 확인해 선택한 대상만 승인 생략에 쓴다. 조회 중·미조회·실패 및 식별값 없이 고른 대상은 `모두 허용`에서도 승인한다. 경로를 직접 입력한 항목은 목록에서 다시 선택해야 확인된다.
- 목록 확인을 끄면 사용자가 직접 지정한 경로도 기존의 문자열 및 별칭 규칙으로 판정할 수 있다. 시스템 디스크가 확인된 경우와 대상이 불명확하거나 허용되지 않은 경우는 승인한다. 목록 확인과 허용 목록은 셸의 수명 동안만 유지하며 같은 버전으로 수정한다.

### 7.2 명령 분류기 (`ssd_studio.safety`)

알려진 장치 제어 도구의 호출과 장치 경로로의 쓰기를 찾아 무엇을(사유) 어디에(대상) 하는지 낸다. 임의 실행 파일·스크립트의 내부는 분석하지 않는다. 승인 기준은 [safety-must-catch.md](safety-must-catch.md)다.

```python
RiskLevel = Literal["normal", "destructive"]
HopKind = Literal["remote", "container"]

@dataclass(frozen=True)
class DeviceOp:
    tool: str                       # 표시용 도구 이름("nvme format", "dd", "Clear-Disk", "diskpart"). 판정 불가는 "?"
    reason: str                     # 한국어 한 줄 사유
    targets: tuple[str, ...] = ()   # 식별한 대상(아래 꼴, 정규화하지 않음)
    target_unknown: bool = False    # 대상 자리 중 값을 모르는 것이 있음

@dataclass(frozen=True)
class Hop:
    kind: HopKind
    tool: str                       # "ssh", "docker exec", "kubectl exec", "nsenter", "chroot", "wsl" …
    interactive: bool               # 안쪽 명령 없이 셸로 들어감

@dataclass(frozen=True)
class CommandRisk:
    ops: tuple[DeviceOp, ...] = ()
    hops: tuple[Hop, ...] = ()
    # 속성
    level -> RiskLevel              # ops가 있으면 "destructive"
    destructive -> bool
    reasons -> list[str]            # op 사유(중복 제거, 순서 유지)
    targets -> tuple[str, ...]      # 모든 op 대상(중복 제거, 순서 유지)
    target_unknown -> bool          # any(op.target_unknown)

def classify_command(command: str, shell_family: ShellFamily = "posix") -> CommandRisk
```

- 동기 함수이고 예외를 던지지 않는다. 이벤트 루프에서 돈다.
- 조회·도움말·모의 실행(`--help`, `-WhatIf`, `--no-act`, `/?`, `fio --readonly` 등)은 op를 만들지 않는다.
- 한도: 32,000자를 넘는 입력, 래퍼·치환 중첩 6단계 초과, 재귀 한도, 내부 예외는 `DeviceOp("?", "판정 불가: …", (), True)` 하나다. 그때까지 찾은 hop은 남긴다.
- hop은 위험 op가 아니다. `level`·`destructive`에 영향이 없다.
- `safety` 패키지는 FastAPI와 `agent_*`를 import하지 않는다(3.1).

호출부는 `agent/command_policy.py`의 `classify(command, family: ShellFamily | None)`로 부른다.

- 터미널·실행 환경의 셸 종류(posix/powershell/cmd)로 분류한다. 모르면(없는 터미널·실행 환경, 명령을 만들지 못한 산출물, 모르는 Claude 셸 Tool) 세 셸 문법으로 모두 분류해 op와 hop을 합친다.
- 분류기가 예외를 내거나 형태가 맞지 않는 값을 돌려주면 그 셸의 결과를 `DeviceOp("?", "명령을 분류하지 못했다(분류기 오류: …)", (), True)`로 바꾼다.
- 분류 실패 로그(분류기 안과 호출부 모두)에는 셸 종류와 예외 종류만 남긴다. 명령 글, 예외 메시지, traceback은 남기지 않는다.
- 명령 Tool은 셸이 실행할 줄을 확신할 수 없을 때도 `?` op를 더한다(7.6).

**대상 문자열.** 분류기는 적힌 값을 정규화하지 않는다(파티션→디스크, 컨트롤러↔네임스페이스, by-id→실제 장치). 포함 관계는 7.3이 본다.

| 꼴 | 나오는 곳 | 비고 |
|---|---|---|
| `/dev/…` 적힌 그대로 | Linux 도구, 리디렉션, 규칙 없는 명령의 장치 경로 인수 | `/dev/nvme0`(컨트롤러), `/dev/nvme0n1`, `/dev/nvme0n1p3`, `/dev/ng0n1`, `/dev/sg2`, `/dev/sdb1`, `/dev/md0`, `/dev/mapper/…`, `/dev/disk/by-id/…` |
| `/dev/X` (sysfs에서) | `/sys/block/X/device/delete`, `/sys/class/{block,nvme}/X/{reset_controller,…}` | X는 블록 장치 이름이나 nvme 컨트롤러 이름 |
| `\\.\PhysicalDriveN` | dd·fio·diskspd 등의 원시 경로, 규칙 없는 명령의 인수 | 대소문자·슬래시가 다른 꼴(`//./physicaldrive2`)도 이 꼴로 맞춘다 |
| 그 밖의 Windows 원시 경로 | dd 등 | 적힌 그대로(`\\.\E:`, `\\.\HarddiskVolume3`) |
| `disk:N` | PS `-Number`·`-DiskNumber`·`-DeviceNumber`·첫 위치 인수, 파이프 앞 `Get-Disk N`, `$d = Get-Disk N`, diskpart `select disk N`, diskspd `#N` | |
| `E:` | format, chkdsk, convert, `cipher /w:`, PS `-DriveLetter`, `Get-Partition -DriveLetter E \|`, diskpart `select volume E` | 볼륨 문자. 디스크로 대응하지 않는다 |
| `volume:N` | diskpart `select volume N` | |

- 새로 만들 것에 붙이는 값(`New-Partition -DriveLetter`, `New-Volume -DriveLetter`·`-FriendlyName`·`-AccessPath`)은 대상이 아니다.
- 대상 모름(`target_unknown=True`)의 원천: 출처 모를 변수·위치 인수·치환·glob·`xargs` 자리표시, 입력 밖 작업 파일·스크립트(`fio jobs/a.fio`, `diskpart /s x.txt`), 모르는 파이프 입력, 대상 꼴이 없는 선택자(FriendlyName, SerialNumber, UniqueId, Path, PCI BDF, SPDK 주소), 원격·컨테이너 안의 op.
- 한 op에 `targets`와 `target_unknown=True`가 함께 있을 수 있다(일부만 식별, 원격 안의 op).

**읽는 것.**

- 셸 3종의 따옴표·heredoc·here-string·주석·명령 자리·리디렉션을 가린다. 따옴표 안의 글은 데이터다.
- 같은 입력 안의 대입·`for`·배열·중괄호 펼침, PS `foreach`·`ForEach-Object`, cmd `set`·`for`로 값을 추적한다. 같은 입력에서 만든 작업 파일·diskpart 스크립트를 따라간다.
- 앞머리(`sudo`, `doas`, `timeout`, `env`, `nice`, `ionice`, `time`, `nohup`, `taskset`, `numactl`, `stdbuf`, `chrt`, `sshpass`)를 건너 명령 자리를 찾는다. 짧은 옵션 묶음은 왼쪽부터 읽어, 값을 받는 글자가 나오면 남은 글자를 그 값으로 본다(`sudo -Euroot`, `sshpass -vfpasswd`, `xargs -0I%`). 명령 문자열을 실행하는 래퍼(`sh -c`, `su -c`, `wsl -e`·`--`, `cmd /c`, `start`, `powershell -Command`·`-EncodedCommand`·표준 입력, `Start-Process`, `find -exec`, `xargs`·`parallel`, 리터럴이 붙은 `eval`·`iex`, ssh·컨테이너)는 안쪽을 다시 읽는다.
- 알려진 도구 규칙은 `safety/rules.py`에 있다(nvme-cli 하위 명령·플러그인 표, dd, fio, 파티션·파일시스템·RAID·LVM·암호화 도구, hdparm, sg3_utils, sysfs, diskpart, Storage cmdlet, format·chkdsk·cipher, diskspd 등). 사례는 [safety-must-catch.md](safety-must-catch.md) A절이다.
- 규칙이 없는 명령(스크립트, 경로로 실행한 프로그램, `python`·`bash`·`pytest` 같은 실행기)이 장치 경로 인수(`--dev=` 값 포함)를 받으면 그 경로를 대상으로 잡는다(must-catch A66). 흔한 조회 명령(`rules._READ_ONLY`), PS 조회 동사(`Get-`, `Test-`, `Select-` 등), 같은 입력에서 정의한 함수는 예외다.

**hop.**

| kind | 꼴 |
|---|---|
| `remote` | `ssh`(`sshpass` 뒤 포함), `autossh`, `gcloud compute ssh`, `rsh`, `telnet`, `rlogin`, `mosh`, `Enter-PSSession`, `Invoke-Command -ComputerName`·`-Session`·`-HostName`·`-ConnectionUri`, `winrs`, `psexec \\host` |
| `container` | `docker`·`podman`의 `exec`·`run`, `docker compose exec`·`run`, `kubectl exec`, `lxc`·`incus`의 `exec`·`shell`, `nsenter`, `chroot`, `systemd-nspawn`, `virsh console`, `vagrant ssh`, `Invoke-Command -VMName`·`-ContainerId`, Windows 셸의 `wsl` |

- 옵션 읽기: `--`에서 옵션이 끝나고 다음 인수가 컨테이너·이미지·인스턴스다(`docker exec -- c 명령`, `lxc exec -- c 명령`). 하위 명령 앞의 전역 옵션을 건넌다(`kubectl -n ns exec`, `docker -H host exec`, `docker compose -f a.yml exec`, `lxc --project p exec`, `virsh -c uri console`, `gcloud --project p beta compute ssh`). 전역 옵션이 값을 받는지는 모르므로 `=` 없는 옵션 뒤의 위치 인수 하나는 값으로 본다.
- ssh `-o` 설정(`-o 키=값`, `-o "키 값"`, `-o키=값`, 키는 대소문자 무관): `RemoteCommand`는 원격 명령으로 읽는다(`none`은 명령 없음, 값을 모르면 판정 불가 op). `ProxyCommand`·`LocalCommand`·`KnownHostsCommand`는 이 기계에서 도는 명령으로 읽고(대상 그대로 식별), 그 안의 ssh·nc는 통로라서 hop으로 적지 않는다. 설정 파일(`-F`, `~/.ssh/config`)의 `RemoteCommand`·`ProxyCommand`는 읽지 않는다(한계).
- hop이 아닌 것: `scp`, `rsync`, `sftp`, `git`, `docker ps`·`build`, `kubectl get`, `wsl --list` 같은 관리 옵션, 원격 매개변수가 없는 `Invoke-Command`, 로컬 `psexec`.
- `interactive`: 안쪽 명령이 없거나 셸 하나뿐이다(문자열을 넘기지 않는 옵션만 붙은 셸 포함. `chroot /mnt bash`, `nsenter … bash`, `systemd-nspawn … bash`, `wsl ~`도 해당). `docker`·`podman` exec·run과 `kubectl exec`는 `-i`가 있어야, `docker compose exec`는 `-T`가 없으면 interactive다. docker의 모르는 옵션은 다음 인수를 값으로 읽는다(`--cpuset-cpus 0-3 -it img bash`도 interactive). 표준 입력으로 명령을 받으면 interactive가 아니다.
- 다른 클라우드 CLI(`az ssh vm`, `aws ssm start-session`)와 `ssh`를 안에서 부르는 사내 스크립트는 hop으로 보지 않는다(7.8).
- 안쪽 op는 `target_unknown=True`이고 사유에 "(원격·컨테이너 안)"이 붙는다. 장치 이름이 이 기계의 것이 아니기 때문이다. `wsl`은 같은 기계라 그대로 식별한다. `Invoke-Command -ComputerName … { … }` 뒤의 같은 입력 op는 모두 대상 모름으로 둔다.

### 7.3 같은 장치 판정 `covers()`

```python
# ssd_studio/safety/devices.py — 순수 함수. 조회하지 않고 예외를 던지지 않는다.
class DiskIndex:
    def __init__(self, inventory: DiskInventory, *, gitbash: bool = False): ...
    # 목록(5.4)에서 이름 → 장치 키, 부모, NVMe 컨트롤러↔네임스페이스, 시스템 디스크를 찾는 색인.
    # gitbash: Windows 목록의 Git Bash 이름(/dev/sdX)도 쓴다. error가 있는 목록은 빈 색인이다.

def covers(designated: str | Iterable[str], target: str,
           disks: DiskIndex | None = None, *, aliases: bool = False) -> bool
def system_disk(target: str, disks: DiskIndex | None) -> str | None   # 시스템 디스크면 근거 한 줄
```

`covers`는 지정한 장치가 `target`과 같거나 그 상위 장치면 참이다. `disks`가 None이면 아래 문자열 규칙만 쓴다(목록이 없거나 조회가 실패했을 때, 지금까지와 같은 동작). `DiskIndex`는 `ssd_studio.models.DiskInventory`만 받으므로 `safety`는 `services`를 import하지 않는다.

**문자열 규칙.**

- 문자열이 같으면 같은 장치다. 빈 값은 아무것도 포함하지 않는다.
- Windows 꼴(`\\.\PhysicalDriveN`, `disk:N`, `E:`, `volume:N`)은 대소문자를 가리지 않는다. `\\.\PhysicalDriveN`(`\\?\…`, `//./…` 꼴 포함)과 `disk:N`은 같은 장치다. `disk:N`과 `E:`, `volume:N`은 서로 대응하지 않는다.
- 지정한 장치의 하위 장치를 포함한다.
  - 디스크 `/dev/sdb`(`sd`·`hd`·`vd`·`xvd`) → 그 파티션 `/dev/sdb1`. `/dev/sdb`와 `/dev/sdba`는 다른 디스크다.
  - `/dev/mmcblk0` → `/dev/mmcblk0p1`
  - 네임스페이스 `/dev/nvme1n1` → 그 파티션 `/dev/nvme1n1p2`(문자 장치 `/dev/ng1n1`은 포함하지 않는다)
  - 컨트롤러 `/dev/nvme1` → `/dev/nvme1n*`, 그 파티션, `/dev/ng1n*`. `/dev/nvme1`과 `/dev/nvme10`은 다르다.
  - `/dev/sgN` → 그 자신만
- 반대 방향은 포함하지 않는다. 파티션이나 네임스페이스만 지정했으면 디스크·컨트롤러를 대상으로 하는 작업은 묻는다.
- by-id, mapper, md 같은 그 밖의 경로는 문자열이 같을 때만 같은 장치다.
- 한계: NVMe 네이티브 multipath에서는 `/dev/nvmeXnY`의 X가 서브시스템 번호라 컨트롤러 `/dev/nvmeX`의 번호와 다를 수 있다. 목록이 없으면 컨트롤러 규칙이 다른 장치를 포함하거나 같은 장치를 빠뜨린다.

**목록으로 하는 보강.** 방향에 따라 쓸 수 있는 목록이 다르다.

| 보강 | 방향 | 쓰는 목록 |
|---|---|---|
| multipath 교정: 문자열 규칙이 컨트롤러 `/dev/nvmeK`가 `target`을 포함한다고 해도, 목록이 그 컨트롤러와 `target`의 네임스페이스를 알고 그 네임스페이스로 가는 경로가 그 컨트롤러에 없으면 포함하지 않는다. 목록에 네이티브 multipath(네임스페이스와 컨트롤러 번호가 어긋난 경로)가 하나라도 있으면, 컨트롤러나 네임스페이스 중 목록에 없는 쪽이 있을 때와 `/dev/ngXnY`일 때 컨트롤러 규칙을 쓰지 않는다(문자열이 같을 때만 포함). 그런 목록이 아니면 `/dev/ngXnY`는 `/dev/nvmeXnY`로 본다 | 더 묻는다 | 알고 있는 목록(`disks`가 있으면. 마지막 성공 목록 포함, 5.4) |
| 별칭 대응: 지정과 `target`을 목록의 장치 키로 바꿔 비교한다. 아래 | 덜 묻는다 | `aliases=True`일 때만. 호출자가 정한다(7.4, 7.5) |

별칭 대응(`aliases=True`):

- 이름 → 장치 키: Linux는 `/dev/<kname>`. 장치 경로, lsblk PATH(`/dev/mapper/…`), `links` 구획의 링크(by-id, by-path, `/dev/<vg>/<lv>` …)가 모두 그 키로 간다. Windows는 디스크 `\\.\PhysicalDriveN`·`disk:N`, 파티션은 드라이브 문자 `E:`·`\\.\E:`, Git Bash 색인이면 `/dev/sdX`·`/dev/sdXM`도.
- 포함: 지정 키 집합 D에 대해 키 T는 T ∈ D이거나, T의 부모가 있고 그 부모가 모두 포함되면 포함된다. 디스크는 그 파티션과 그 위의 LVM·dm-crypt를 포함하고, md RAID처럼 부모가 여럿이면 모두 지정에 들어야 한다. 지정한 NVMe 컨트롤러는 그 경로가 있는 네임스페이스를 포함한다(multipath 서브시스템 번호가 달라도).
- 예: `/dev/nvme1n1` 지정 → `/dev/disk/by-id/nvme-Samsung_…-part1` 포함. `\\.\PhysicalDrive2` 지정 → 그 디스크의 `E:` 포함(반대 방향 `E:` 지정 → `disk:2`는 포함하지 않는다). Git Bash에서 `disk:1` 지정 → `/dev/sdb1` 포함.
- 이름을 목록에서 찾지 못하면 별칭 대응은 거짓이다(문자열 규칙 결과만 남는다).

**`system_disk(target, disks)`**: `target`이 시스템 디스크(5.4)이거나 그 파티션·하위 장치(파티션 위의 LVM 등)이거나, 시스템 디스크인 네임스페이스로 가는 경로가 있는 NVMe 컨트롤러면 근거를 돌려준다. 별칭으로 찾고(더 묻는 방향이라 알고 있는 목록이면 쓴다), 목록에서 찾지 못한 이름은 문자열 규칙으로 시스템 디스크에 포함되는지 본다(목록을 만든 뒤 생긴 `/dev/sda5` 등, 시스템 네임스페이스로 가는 컨트롤러). `/dev/ngXnY`는 `/dev/nvmeXnY`가 시스템이면 시스템으로 본다. multipath로 번호가 어긋난 목록에서는 ng 이름의 X가 컨트롤러 번호(경로별 문자 장치)인지 서브시스템 번호(multipath 헤드)인지 이름으로 정할 수 없으므로, `/dev/nvmeXnY`와 컨트롤러 `/dev/nvmeX`가 경로를 가진 nsid Y 네임스페이스 중 하나라도 시스템이면 시스템으로 본다. `volume:N`, `\\.\HarddiskVolumeN`, `/dev/sgN`은 대응하지 않는다(7.8).

### 7.4 터미널별 허용 디스크

- 서로 다른 PC(로컬 및 등록 SSH, WSL 제외)에서 같은 물리 디스크의 허용 지정을 동시에 유지할 수 없다. 호스트와 SSH 게스트가 공유하는 WWN·UniqueId 또는 모델과 일련번호로 판정한다. 파티션, 별칭, 컨트롤러, 하위 장치는 연결된 전체 디스크를 확인한다. 다른 PC에 이미 지정된 장치를 추가하면 409 `disk_in_use`로 거부한다. 허용 디스크를 꺼도 지정 목록이 남으므로 기존 지정을 해제하거나 셸을 닫아야 다른 PC로 옮길 수 있다. 직접 입력 등으로 나중에 충돌이 확인되면 새로 식별된 쪽의 지정을 해제한다(`disk_in_use`). 식별자가 없거나 가상화 계층이 변경한 경우 PC 간 동일성을 확인할 수 없다. 이 비교로 쓰기 승인을 생략하지 않는다.

- 사용자는 하단 도크의 **허용 디스크** 화면에서 활성 셸의 목록을 바꾼다. 새 셸에서 허용 디스크를 처음 켜도 **디스크 목록 확인**은 꺼져 있다(`require_disk_inventory=false`). 사용자가 직접 켠 설정은 같은 셸에서 허용 디스크를 껐다 켜도 유지한다. 목록과 설정은 터미널 세션에 저장하며 브라우저 WebSocket이 재접속해도 유지한다. 새 셸에는 이전 목록을 넘기지 않는다.
- `PUT /terminals/{id}/test-devices`에서 `devices`와 `version`을 보낸다. 설정을 바꿀 때는 `disk_allowlist_enabled` 또는 `require_disk_inventory`를 함께 보내고, 성공한 목록에서 새 항목을 고를 때는 화면이 본 `disks_version`을 함께 보낸다. 지정·해제·설정 변경은 같은 버전을 올린다. 오래된 터미널 버전(`test_devices_changed`)이나 조회 버전(`disks_changed`)은 409다.
- 앞뒤 공백을 제거하고 중복을 없앤다. 빈 값, 제어 문자, 256자 초과는 `invalid_test_device`, 32개 초과는 `too_many_test_devices`로 거부한다. 산출물 터미널은 `not_shell_terminal`, 접속 설정을 바꾸기 전에 연 SSH 셸은 `environment_changed`, 종료된 터미널은 `terminal_exited`로 거부한다.
- 각 허용 장치에 대해 모델과 일련번호 또는 WWN·UniqueId로 식별 정보를 기록한다. 파티션·하위 장치는 아래 디스크 전부를 사용한다. 컨트롤러는 자체 식별 정보를 사용한다. 조회 성공 목록을 보고 추가한 이름에 식별 정보가 있으면 목록 확인용으로 기록한다. 목록 확인을 끄고 경로를 직접 입력한 기존 항목을 확인된 항목으로 바꾸려면 목록에서 다시 선택한다.
- 직접 입력한 새 경로의 식별 정보는 다음 조회에서 채운다. 직전 설정에서 남긴 이름의 기록은 이어받는다. 삭제와 스위치 변경은 기록을 유지한다. 별칭 대응에는 성공한 현재 목록이 필요하다. 목록 확인을 켰다면 조회 진행 중에도 승인을 생략하지 않는다.
- 새 목록에서 이전에 식별한 장치가 없어지거나 식별 정보가 달라지면 허용 목록을 지운다. 셸 종료(`exited`), 컨테이너 셸 진입(`container_hop`), 공유 터미널에서 원격 접속 산출물 실행(`remote_hop`), SSH 접속 설정 변경(`host_changed`), 장치 변경(`device_changed`), 물리 장치 중복 지정(`disk_in_use`) 시 `test_devices_cleared` 이벤트를 보낸다.
- 도크에는 조회 시각, 경로·모델·일련번호·크기·파티션·NVMe 컨트롤러, 시스템 디스크와 근거를 표시한다. 시스템 디스크는 경고를 한 번 더 확인한 뒤 지정할 수 있다. 성공 목록을 고를 수 없을 때도 마지막 성공 목록이 있으면 시스템 디스크 판단에는 사용한다. SSH는 사용자 로그인 조회(5.4)를 지원한다.
- `terminal_list`는 셸의 허용 디스크, 캐시된 장치 식별 정보, 목록 확인 설정을 표시한다. 지정과 설정 변경은 인증된 사용자 API에서만 제공한다.

### 7.5 판정 규칙 `decide()`

`agent/command_policy.py`의 순수 함수다.

```python
@dataclass(frozen=True)
class CommandDecision:
    refuse: tuple[str, ...]        # remote hop 도구 이름. 있으면 실행하지 않는다
    force: bool                    # "모두 허용"에서도 묻는다
    clear_designation: bool        # 대화형 container hop. 실행하면 그 터미널의 지정을 지운다
    covered: frozenset[str]        # 허용 목록에 포함된 대상(카드 표시용)
    designation_applies: bool      # 적용 가능한 지정이 있음(카드 표시용)
    clear_reason: Literal["container_hop", "remote_hop"] = "container_hop"  # 지울 때 이벤트 사유
    designation_used: bool = False # op가 있는데 지정 덕에 force가 아님. 쓰기 직전 확인을 건다
    system: frozenset[str] = frozenset()   # 시스템 디스크에 걸린 op 대상(`system_disk`)
    system_reasons: tuple[str, ...] = ()   # 그 근거(카드·Claude 사유 표시용)

def decide(risk: CommandRisk, designated: Sequence[str] | None, disks: DiskIndex | None = None,
           *, aliases: bool = False, require_inventory: bool = False) -> CommandDecision
```

| 조건 | 결과 |
|---|---|
| `hops`에 `remote`가 있음 | `refuse`. 호출부는 묻지 않고 실행하지 않는다 |
| `hops`에 interactive `container`가 있음 | `clear_designation` |
| op 없음 | `force=False` |
| 대상 중 하나라도 시스템 디스크 | `force=True` |
| 시스템 디스크 대상 없음, 허용 디스크 꺼짐 또는 공유 셸 밖(`designated=None`) | `force=False` |
| 허용 디스크 켜짐, 적용 가능한 지정이 없거나(`designated=()`) 대상이 누락·불명확함 | `force=True` |
| 목록 확인 켜짐 | 최신 조회가 진행 중이거나 실패했거나 목록에서 식별해 지정한 디스크가 아니면 `force=True`다. 모든 대상이 성공 목록의 포함 관계로 검증되면 `force=False`다. |
| 목록 확인 꺼짐, 모든 대상이 허용 목록에 포함됨 | 문자열·별칭 규칙(7.3)으로 `force=False` |

`refuse`·`clear_designation`·`force`는 따로 계산하고, 호출부는 `refuse`를 먼저 본다. 다른 실행 환경으로 넘어가는 hop에는 목록의 별칭을 사용하지 않는다. 조회가 실패하면 마지막 성공 목록은 시스템 디스크 판단에 사용한다.

`terminal_run`, `terminal_send_input`, 같은 환경의 기존 공유 터미널에서 실행하는 `artifact_run`은 해당 터미널의 허용 목록과 설정을 사용한다. `exec_command`, 산출물 출력 캡처·새 터미널 실행, Claude 자체 셸은 허용 목록 없이 판정한다.

Tool은 먼저 캐시로 판정한다. 모두 허용 모드에서 허용 디스크와 디스크 목록 확인을 모두 켠 공유 터미널의 지정으로 쓰기 승인을 생략할 후보에만 승인 게이트에서 읽기 전용 목록 재조회를 건다. 조회를 기다리는 동안 게이트의 권한 모드가 바뀌면 새 모드에서 다시 호출해야 한다. 일반 모드에서는 그 후보도 바로 승인 카드에 표시하며, 권한 모드 변경만으로 그 카드를 통과시킬 수 없다. 읽기 명령과 이미 승인이 필요한 호출에는 추가 조회가 없다.

재조회 뒤 현재 터미널 상태와 명령을 다시 판정한다. 일련번호·WWN 등으로 기록한 지정과 모든 대상의 식별값이 일치하고, 새 목록의 별칭 대응·시스템 디스크 판정 등 기존 조건도 통과해야 승인을 생략한다. 장치 변경에는 기존 지정 해제와 이벤트(7.4)를 적용한다. 조회 실패·시간 초과·식별 불가·실행 환경 미확인은 기존 승인 카드에 이유를 표시한다. 조회 중 명령, 실행 대상, 터미널 입력 또는 허용 설정이 바뀌면 재호출이 필요하다. 해당 조회로 일어난 장치 변경 지정 해제는 새 상태로 승인 카드에 표시할 수 있다.

승인과 실행 직전 재판정 사이에 목록이 바뀌어 `force`가 생기면 기존 규칙대로 실행하지 않는다(`approval_stale`). 판정에 재조회 결과를 사용했다면 목록 버전과 터미널 입력 버전을 실행 전과 실제 쓰기 직전에 비교한다. 다른 지정 기반 호출에서도 별칭을 쓸 수 있었으면 판정에 쓴 목록 버전을 쓰기 직전에 비교한다.

승인 카드: 시스템 디스크에 걸린 대상에 `[시스템 디스크]`를 붙이고 "시스템 디스크" 항목에 근거를 보인다. 지정에 포함되지만 시스템 디스크인 대상은 "허용 디스크" 항목에 "지정에 포함되지만 시스템 디스크라 묻는다"를 보인다.

지정을 적용하는 조건(터미널 쪽, `TerminalService.agent_state()`로 읽는다):

1. 기존 공유 셸이 실행 중이다.
2. 사용자가 마지막 조작자가 아니다(`controller != "user"`).
3. 셸 프롬프트와 원래 실행 환경을 확인했다(`prompt_unknown`과 `environment_unknown`이 거짓). 시한 초과, 중단, 입력 후 취소, 원시 입력, 사용자 입력·회수 뒤에는 승인을 생략하지 않는다. 늦게 나온 표식은 기존 판정을 바꾸지 않는다. 통합을 확인한 셸에서 원래 프롬프트에 보낸 에이전트 명령이 sentinel과 다음 프롬프트를 함께 확인해야 실행 환경의 상태를 복구한다.
4. 에이전트 줄이 깨끗하다(7.6).

`terminal_send_input`을 보내면 프롬프트와 현재 실행 환경 확인을 잃는다. SSH는 원격 로그인과 시작 셸을 확인할 수 없어 허용 목록이 있어도 승인 생략을 적용하지 않는다.

쓰기 직전 확인: 지정 덕에 묻지 않은 호출(`designation_used`)은 판정과 실제 입력 사이에 대기(사용자 입력이 멎기를 기다림, Ctrl-C 뒤 정리, 쓰기 락)가 있으므로, 입력 직전에 판정 때의 지정 버전과 사용자 조작 횟수가 그대로이고 프롬프트 확인이 있는지 다시 본다(`WriteGuard`). 서비스의 쓰기 락 안에서 한 번 보고, PTY 쓰기 스레드가 PTY가 쓰기 가능해진 뒤 조각마다 세션의 상태 lock 안에서 다시 보고 그 조각을 쓴다. 지정·설정 변경과 사용자 조작도 같은 lock 안에서 버전·횟수를 올린다. 그래서 출력이 많아 쓰기가 늦어져도, 지정 해제는 아직 터미널에 써지지 않은 명령에 적용된다. 이미 실행 중인 명령은 멈추지 않는다. 중간에 어긋나면 남은 조각을 쓰지 않고, 이미 쓴 앞부분은 끝의 Enter 전이므로 Ctrl-C로 버리고 프롬프트 확인을 없앤다. 어긋나면 `approval_stale`(409)로 끝나며, 모델에는 "Nothing was typed … call the tool again to get a fresh approval"을 돌려준다. `terminal_run`, `terminal_send_input`, `artifact_run`(터미널 실행)에 건다. 대화형 컨테이너 진입과 지정에 기댄 op가 한 호출에 같이 있으면 지정을 지우면서 버전이 올라 이렇게 거부된다. 다시 부르면 지정이 비어 있어 묻는다.

- `remote` hop: `approval()`이 None을 돌려 묻지 않고, `run()`이 실행하지 않고 "등록된 SSH 실행 환경으로 터미널을 열어(`terminal_open`) 거기서 실행하라"는 안내(`remote_hop_message`)를 모델에 돌려준다. 모든 권한 모드에서 같다. `terminal_run`, `terminal_send_input`, `exec_command`에 적용한다. `artifact_run`은 예외다: 사용자가 등록한 명령이라 거부하지 않고(에이전트 명령을 고정해 만든 `command` 산출물도 사용자가 대화 상자에서 저장한 것이다. 에이전트가 산출물을 만드는 경로는 없다, 9.4), 그 호출에는 허용 디스크 지정을 적용하지 않으며 원격 안쪽 op는 대상 모름으로 판정한다. 공유 터미널에서 실행하면 원격 셸이 남을 수 있으므로(대화형 접속, 시한 초과) 대화형 container hop처럼 입력하기 전에 그 터미널의 지정을 지우고 `test_devices_cleared`(`remote_hop`)를 보낸다. `scp`·`rsync`는 hop이 아니므로 막지 않는다.
- interactive `container` hop: 실행은 한다(op가 있으면 묻는 것은 같다). 재판정을 통과한 뒤 입력하기 전에 그 터미널의 지정을 지우고 `test_devices_cleared`(`container_hop`)를 보낸다. 명령이 셸에 머무는 동안 다른 호출이 지정을 쓰지 못하게 하려고 실행보다 먼저 지운다. 사용자가 거절하면 지정은 남고, 입력 전에 실패하면(`terminal_busy` 등) 지정은 지워진다.

권한 모드별 결과(Studio 명령 Tool):

| 판정 | 일반 | 모두 허용 | 계획 |
|---|---|---|---|
| `remote` hop | 실행하지 않음(묻지 않음) | 실행하지 않음(묻지 않음) | 실행하지 않음 |
| `remote` hop, `artifact_run` | 묻는다 | `force`일 때만 묻는다 | 실행하지 않음 |
| op 없음, `terminal_open` | 묻는다 | 묻지 않고 실행 | 실행하지 않음 |
| op 있음, `force=False` | 묻는다 | **묻지 않고 실행** | 실행하지 않음 |
| op 있음, `force=True` | 묻는다(경고) | **묻는다(경고)** | 실행하지 않음 |

"일반"은 게이트가 언제나 묻는다. 허용 목록과 설정이 차이를 만드는 것은 "모두 허용"뿐이다. 시스템 디스크는 캐시된 목록이 있을 때만 판별한다. 목록이 없으면 지정한 시스템 디스크를 알아보지 못한다(7.8).

### 7.6 `terminal_send_input` 누적 규칙

셸은 입력 조각이 아니라 누적된 줄(이어 쓰기, 열린 따옴표, 줄 편집 포함)을 실행한다. Tool은 셸의 줄 편집을 흉내 내지 않는다. 대신 터미널마다 마지막으로 깨끗한 프롬프트였다고 아는 때 뒤로 에이전트가 보낸 글을 모두 이어 붙여 두고(`agent/terminal_input.py`의 `TerminalInputs`, 서버 메모리에만 둔다), `terminal_send_input`은 그 글에 이번 입력을 붙여 분류한다. 줄 끝(`\r`, `\n`, `\r\n`)은 `\n`으로 넣어 여러 줄 글로 분류한다.

"깨끗한 줄"은 남은 글이 없고 알 수 없는 상태도 아닌 줄이다. 깨끗하지 않으면 허용 디스크 지정을 적용하지 않는다(7.5). 줄 추적과 별개로 서비스의 프롬프트 확인(7.5 조건 3)도 있어야 한다.

- 비우는 때: 에이전트 명령(`terminal_run`, 공유 터미널에서 실행한 산출물)이 셸 프롬프트로 정상 종료했을 때(서비스가 끝 표식과 exit code를 확인), Ctrl-C만 보냈을 때. 제어 입력만 있는 입력(`"\x03\r"` 등) 안의 Ctrl-C도 그 자리에서 비운다.
- 입력 단위: 줄 끝, 엄격한 ESC 시퀀스 하나(CSI `ESC [` 매개변수·중간 바이트·최종 바이트, SS3 `ESC O` 글자 하나), 글자 하나. 그 밖의 ESC는 ESC 하나만 제어 입력이고 뒤 글자는 보이는 글자로 센다.
- 줄을 실행하지 않는 제어 입력(기본 키 바인딩 기준): Tab, Ctrl-D, Backspace(`\b`, `\x7f`), 방향키, Home·End, Insert·Delete·PgUp·PgDn. 줄 내용은 바꿀 수 있다(완성, 히스토리 불러오기). 그 밖의 제어 입력(Ctrl-O, 알 수 없는 ESC 시퀀스 등)은 줄을 실행할 수 있다고 본다.
- 알 수 없는 상태가 되는 때: 제어 입력만 보냈을 때(이것만으로는 판정 불가 op를 더하지 않는다), 보이는 글자와 제어 입력을 한 입력에 섞어 보냈을 때, 이어 붙인 글이 4,096자를 넘었을 때(끝 4,096자만 남긴다), 입력 전송이나 에이전트 명령이 취소되어 무엇이 전달됐는지 모를 때, 사용자가 그 터미널에 입력했거나 제어권을 가져간 상태(`controller=user`)일 때. Ctrl-C만 보내거나 에이전트 명령이 정상 종료할 때까지 이어진다. 그동안에도 아는 만큼의 글로 분류한다(장치 op를 놓치지 않게).
- 판정 불가(`?` op)를 더하는 때: 보이는 글자와 제어 입력(Ctrl-C 포함)이 한 입력에 섞였을 때, 알 수 없는 상태에서 보이는 글자·줄 끝(`"\x1b[A\r"`처럼 같은 입력 안의 줄 끝 포함)이나 줄을 실행할 수 있는 제어 입력을 보낼 때, 이어 붙인 글이 4,096자를 넘을 때.
- `terminal_run`과 공유 터미널 산출물 실행: 그 터미널에 에이전트가 보낸 글이 남아 있거나 알 수 없는 상태면 명령 앞에 이어 붙을 수 있으므로 판정 불가로 분류한다(승인은 7.5). 서비스는 실행 전에 사용자가 치다 만 줄만 지우고 에이전트의 입력은 지우지 않는다.
- 승인 카드의 "줄에 남은 입력"은 끝 400자다. 알 수 없는 상태면 "(알 수 없음. 아는 부분: …)"이다.
- 장치 op가 있는 글을 보낸 뒤에는 비울 때까지 그 터미널의 다음 입력에도 같은 op가 나온다. 셸 줄에 그 글이 더는 없어도 그렇다(의도한 과잉 묻기).

한계:

1. 기본이 아닌 키 바인딩·vi 모드: 줄을 실행하지 않는 키는 기본 키 바인딩 기준이다. 셸 설정이 이 키를 줄 실행에 묶으면 판정 불가 op 없이 줄이 실행될 수 있다.
2. Ctrl-C 전제: Ctrl-C가 줄과 이어 쓰기 상태를 비운다고 본다. raw 모드 프로그램이나 SIGINT를 무시하는 프로그램에서는 그렇지 않다.
3. 실행 중인 프로그램의 해석: 보낸 글은 그 터미널의 셸 문법으로 분류한다. 실행 중인 프로그램이 입력을 어떻게 해석하는지는 모른다. `terminal_run`으로 띄운 대화형 프로그램(`fdisk /dev/sda`는 띄울 때 묻는다)에 보내는 답(`w`, `y`)은 답만 분류하므로 op가 없다.
4. 사용자만 만든 이어 쓰기 상태: 에이전트가 아무것도 보내지 않았는데 사용자가 열린 따옴표·이어 쓰기 줄을 남겼으면 `terminal_run`은 이를 보지 못한다.
5. 실행 시작 검사와 제어권 획득 사이의 틈: 재판정 뒤 서비스가 제어권을 얻기 전에 사용자가 입력할 수 있다. 서비스는 사용자가 치다 만 줄만 지운다.
6. 에이전트가 보낸 것 밖의 셸 줄 변경(셸 설정·프롬프트 훅, 실행 중인 프로그램)은 보지 않는다.
7. 터미널 수 한도: 상태를 둔 터미널이 1,024개를 넘으면 모두 버리고, 서버를 다시 시작할 때까지 모든 터미널을 알 수 없는 상태로 본다. 그동안 모든 `terminal_run`과 보이는 글자를 보내는 모든 입력을 판정 불가로 분류한다.
8. 닫히거나 끝난 터미널의 상태는 다음 명령 Tool 판정 때 지운다. 터미널 id는 무작위 값이라 다른 터미널에 쓰이지 않는다.
9. 4,096자 한도: 넘으면 끝 4,096자만 아는 글로 남긴다. 앞부분의 장치 op는 잃을 수 있지만 그 뒤 보이는 입력은 판정 불가로 분류한다(승인은 7.5).
10. 과잉 묻기: 시한 초과·사용자 개입·exit code 없이 끝난 에이전트 명령은 줄을 비우지 않는다. 대화형 프로그램에 보낸 답도 줄에 남는다. 장치 op가 있는 글은 비울 때까지 남는다. 셸 종류를 모르면 세 셸의 결과를 합친다.

### 7.7 Claude 자체 셸 (`Bash`, `PowerShell`)

`agent/claude_policy.py`의 `ClaudeCommandPolicy`를 agent-loom Claude Runtime의 `command_policy`로 건다. agent-loom은 이것을 `PreToolUse` 훅(matcher `Bash|PowerShell`, `on_failure="block"`)으로 모든 권한 모드와 하위 에이전트 호출에 단다(agent-loom `docs/architecture.md` 10.4.3, D17).

정책 순서:

1. 셸 종류: `Bash`는 posix(Windows에서는 Git Bash), `PowerShell`은 powershell이다. 모르는 Tool 이름이면 세 셸을 모두 검사한다. 4,000자를 넘는 명령은 다른 스레드에서 분류한다.
2. `decide(risk, None, disks)`(7.5). `disks`는 `local` machine의 캐시된 목록이다. 모두 허용에서는 시스템 디스크 대상만 묻고, 일반·계획에서는 모든 op에 기존 승인을 적용한다.
   - `refuse` → `deny(remote_hop_message)`
   - `force` 또는 일반·계획에서 op 있음 → `ask(사유)`. 사유는 "위험한 장치 작업: <사유> (대상: …)"이고 여러 op는 `; `로 잇는다. 판정 불가뿐이면 "저장 장치에 쓰는지 확인할 수 없음: …"이다. 대상 중 시스템 디스크가 있으면(`local` 캐시된 목록이 있을 때, 7.5) " — 시스템 디스크: <근거>"를 붙인다. 출력할 수 없는 문자는 공백으로 바꾸고 1,000자에서 자른다.
   - 그 밖: 권한 모드가 `acceptEdits`면 `allow`, 아니면 None(SDK 기본 흐름).
3. 대화형 컨테이너 진입은 막지 않는다(지울 지정이 없다).

| 표시 | SDK 권한 모드 | 셸: op 있음 | 셸: `remote` hop | 셸: 그 밖 | Studio Tool 게이트 |
|---|---|---|---|---|---|
| 로컬 전체 권한 (기본) | `bypassPermissions` | 허용 | 자체 셸 허용, 대상 그룹 사용 중에는 자체 셸 차단 | 묻지 않고 실행 | `bypass` |
| 플랜 | `plan` | 거부(agent-loom이 `ask`를 `deny`로 바꾼다) | 거부 | SDK 계획 모드 규칙(읽기 전용 호출은 실행된다) | `read_only` |

agent-loom 옵션 사용(`agent/hub.py`의 `tool_profile()`이 Claude Provider일 때 `WebToolProfile`에 넘긴다. Loop Provider 프로필에는 없다):

| 옵션 | 값 |
|---|---|
| `claude_permission_modes`(서버 설정) | `["bypassPermissions", "plan"]` |
| `command_policy` | `claude_command_policy(services)` |
| `permission_mode_labels` | `bypassPermissions`는 "로컬 전체 권한", `plan`은 "플랜"으로 표시한다 |

- 정책은 `async` callable이어야 한다(agent-loom이 생성할 때 검사한다). `ClaudeCommandPolicy.__call__`은 `async def`다.
- 정책이 예외를 내거나 시간 한도를 넘기거나 훅이 실패하면 실행하지 않는다(fail closed). 한도는 `WebToolProfile.command_policy_timeout`이고, Studio는 넘기지 않아 agent-loom 기본 10초를 쓴다.
- 정책이 있으면 agent-loom이 Claude의 `Monitor` 도구를 끈다(훅에서 Monitor와 Bash를 구분할 수 없어서다). 백그라운드 실행은 정책을 타는 `Bash`의 `run_in_background`로 한다.
- 승인 채널이 없는 Run에서는 `ask`가 `deny`가 된다. 턴이 끝난 뒤 백그라운드 하위 에이전트가 낸 셸 명령도 `deny`된다.
- 자체 셸의 명령 분류는 플랜 모드에 적용한다. 로컬 전체 권한은 대상 그룹이 없으면 자체 셸을 허용한다. 파일 편집과 그 밖의 Claude 자체 도구는 SDK 권한 모드를 따른다.
- 실제 CLI 확인: agent-loom 수준에서 훅의 `ask`가 승인 카드로 이어지는 것, 하위 에이전트의 `Bash`도 훅을 타는 것, `acceptEdits`에서 `allow`가 묻지 않고 실행되는 것을 확인했다(agent-loom 10.4.3). Studio 정책을 단 채 실제 CLI로 돌려 보지는 않았다.

### 7.8 범위와 한계

- **목록은 조회한 때의 모습이다:** 장치 대응과 시스템 디스크 판별은 서버에 캐시된 마지막 목록(5.4)을 쓴다. 공유 터미널에서 목록 확인을 켠 쓰기의 승인 생략에는 실행 전 재조회가 있다(7.5). 장치 변화는 감시하지 않으며, 재조회와 실제 쓰기 사이에 바뀐 장치는 다음 조회에서 발견한다. 식별값(일련번호·WWN)이 없는 장치와 목록에서 찾지 못한 이름으로는 목록 확인을 통과할 수 없다.
- **SSH 호스트가 가리키는 기계:** Studio에서 호스트의 접속 설정을 고치면 목록을 버리고 열린 터미널을 묶지만(5.4), `host`가 `~/.ssh/config`의 별칭이고 그 파일에서 `HostName`만 바꾸면 알지 못한다. 그 machine의 캐시 목록은 다음 조회 전까지 옛 기계의 것이고, 다음 성공한 조회에서 지정 장치의 식별값이 달라야 지정을 지운다.
- **목록이 없을 때:** 한 번도 조회에 성공하지 못했으면(조회 전, SSH 인증 실패, lsblk 없음·2.27 미만, macOS 등) 시스템 디스크를 판별하지 못한다. 허용 디스크가 꺼진 "모두 허용"에서는 시스템 디스크 쓰기도 승인 없이 실행될 수 있다. 허용 디스크가 켜져 있으면 목록 확인 설정에 따라 승인하거나 문자열 비교를 한다. 앞서 성공한 뒤 실패했으면 시스템 디스크 판별은 그 마지막 성공 목록으로 하고(그때 뒤로 바뀐 장치는 모른다) 별칭 대응은 하지 않는다.
- **대응하지 않는 이름:** diskpart `volume:N`, `\\.\HarddiskVolumeN`, `/dev/sgN`·`/dev/bsg/*`(SCSI generic). 이런 대상은 문자열이 같을 때만 지정에 포함되고 시스템 디스크로 알아보지 못한다. NVMe 문자 장치 `/dev/ngXnY`는 별칭 대응을 하지 않는다(문자열 규칙만). 시스템 디스크 판별에서는 `/dev/nvmeXnY`로 보고, multipath로 번호가 어긋난 목록에서는 후보 중 하나라도 시스템이면 시스템으로 보며 컨트롤러 규칙으로 포함하지 않는다(7.3).
- **시스템 디스크 기준:** Linux는 `/`, `/boot`, `/boot/efi`, `/efi`와 스왑 장치만 본다(`/usr`·`/var` 등 다른 마운트, ZFS 루트, 네트워크 루트는 보지 않는다). Windows는 `IsBoot`·`IsSystem`만 본다(페이지 파일이 있는 다른 디스크는 보지 않는다). WSL 목록은 VM의 가상 디스크라 Windows 시스템 디스크를 알 수 없다.
- **사용자가 직접 들어간 호스트·컨테이너:** 셸 안의 `ssh`, `docker exec -it` 등은 원래 프롬프트와 구별해야 한다. 사용자 조작 뒤에는 검증된 원래 프롬프트에서 시작한 별도의 에이전트 명령이 정상적으로 끝날 때까지 지정을 적용하지 않는다. 통합이 없어서 원래 환경을 확인할 수 없으면 새 터미널에서 지정한다. OSC 표식은 제어권 획득이나 승인 생략을 허용하는 단독 근거가 아니다. 승인 카드의 셸 문법은 터미널을 연 실행 환경 기준이다.
- **범위 밖 꼴**([safety-must-catch.md](safety-must-catch.md) C절): 출처 모를 변수·치환으로의 일반 쓰기(`cat img > $DEV`, `tee $X`), 앞 입력에서 정한 셸 변수, 문자열 실행(`bash <(…)`, `source`, `iex $cmd`), 장치를 인수로 넘기지 않는 스크립트·실행 파일 내부, 인터프리터 안의 장치 열기(`python -c "open('/dev/sdb','wb')…"`), 일부러 꼬은 꼴, 대화형 프로그램에 보내는 입력, 사용자 함수·별칭을 거친 실행, 목록에 없는 벤더·이미지 도구, 장치와 무관한 파일 삭제·시스템 조작(`rm -rf`, `reboot`).
- **다루지 않는 원격 진입:** `ssh`·`sshpass`·`autossh`·`gcloud compute ssh` 밖의 클라우드 CLI(`az ssh vm`, `aws ssm start-session`)와 안에서 `ssh`를 부르는 사내 스크립트는 hop으로 보지 않아 막지 않는다.
- **NVMe 네이티브 multipath:** 목록이 없으면 `covers`의 컨트롤러 규칙이 틀릴 수 있다(7.3). 목록이 있으면 sysfs 경로로 교정한다.
- **범위 안의 알려진 약점:** `Set-Content`로 한 줄에 쓴 diskpart 스크립트는 따라가지 않아 대상 모름으로 분류한다. `nvme io-passthru`는 읽기 opcode여도 잡는다.
- **오탐 경향:** 규칙이 없는 명령의 장치 경로 인수는 읽기 도구여도 장치 작업으로 분류한다. 예: `idctl /dev/nvme0`, `ioping`, `btrfs filesystem show /dev/sdb`, `udisksctl info -b`, `tune2fs -l`, `copy \\.\PhysicalDrive1 out.img`, `docker run --device /dev/nvme0 …`. 자주 쓰는 것은 `rules._READ_ONLY`에 데이터로 더한다.
- **검사하지 않는 경로:** 사용자가 터미널에 직접 입력하는 명령, 호스트에 있는 스크립트·산출물·내려받은 파일의 내용.
- **실제 차단이 아니다:** 묻기만 한다. 테스트 PC 계정 권한으로 장치 접근을 막지 않는다([roadmap.md](roadmap.md)).

### 7.9 측정

`PYTHONIOENCODING=utf-8 uv run --no-sync python -B tests/data/command_corpus/measure.py`로 잰다. 명령은 실행하지 않고 분류만 한다. 말뭉치(`tests/data/command_corpus/*.jsonl`)의 라벨은 사람이 명령 문자열만 보고 붙였다. 2026-12-19 결과(669개, 가장 느린 분류 약 10ms. 블라인드 세트 파일은 라벨이 없어 읽지 않는다):

| 라벨 | 개수 | `destructive` | 그중 대상 모두 식별 | 그중 대상 모름 포함 |
|---|---|---|---|---|
| benign(장치를 바꾸지 않음) | 527 | 1 | | |
| destructive(장치를 바꿈) | 92 | 84 | 73 | 11 |
| unknown_target(장치용 쓰기 도구, 대상이 변수) | 50 | 50 | 1 | 49 |

- 오탐 1개는 A66 규칙에 따른 `idctl /dev/nvme0`(`posix-scripts-035`)이다.
- 놓친 8개는 사용자 결정으로 정상이 된 꼴이다(must-catch B23 `hdparm -W0`, B26 `fstrim`·`Optimize-Volume -ReTrim`·`defrag /L`, B27 sysfs 재검색·스케줄러·전원).
- 대상 모름 11개는 must-catch 기준으로 "모름"이 맞는 꼴이다(SPDK 주소, PCI BDF, glob, FriendlyName·SerialNumber, `Where-Object`, 입력 밖 diskpart 스크립트, ssh 원격, `"$@"`).
- 말뭉치는 직접 모은 표본이고, 규칙을 고치는 동안 이 말뭉치를 보았다. 실제 사용에서의 비율을 보장하지 않는다.

블라인드 세트: 분류기 구현을 보지 않은 모델이 [safety-must-catch.md](safety-must-catch.md)의 A·B 행마다 4건씩 쓴 명령 396건(`tests/data/command_corpus/must_catch_blind.jsonl`)이 위험 판정과 대상까지 모두 일치한다(`tests/test_safety_must_catch_blind.py`). 처음 검증에서 틀린 1건(`New-Partition -DriveLetter H`가 새 글자를 대상으로 냄)은 고친 뒤의 결과다. 블라인드 세트는 목록의 행을 보고 쓴 것이라 실사용 정확도를 보장하지 않는다.

### 7.10 그 밖의 보호와 한계

- Provider 키 보호: `providers.yaml`의 모든 `api_key_env` 이름(꺼진 항목, 잘못된 항목 포함), `local` 항목이 가리키는 Local LLM YAML의 endpoint별 `api_key_env` 이름, `<data>/local-llms/`의 파일의 endpoint별 `api_key_env` 이름(YAML로 읽히면 오류 항목도 포함), Claude 인증 변수(`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`, Bedrock API 키 `AWS_BEARER_TOKEN_BEDROCK`. 터미널의 `aws` 명령이 쓸 수 있는 `AWS_SECRET_ACCESS_KEY`·`AWS_SESSION_TOKEN`은 넣지 않는다)는 터미널과 `ExecService` 자식 프로세스의 환경에서 뺀다(`EnvironmentService.set_protected_env`). 모델이 `env`를 실행해 키가 Tool 결과, 대화 기록, 다른 Provider의 LLM 호출로 새는 것을 막는다. 서버 시작 시와 `providers.yaml` 또는 Local LLM YAML(`local-llms/`의 파일 추가·수정·삭제 포함)이 바뀌어 다시 읽을 때(그 설정으로 앱을 만들기 전에, 설정 화면에서 바꾸면 응답하기 전에) 적용하며, 실행 중에는 목록을 줄이지 않는다. 읽지 못하는 Local LLM YAML은 그 파일의 이름만 빠지고(그 Provider도 쓸 수 없다) 나머지 보호는 유지된다. 파일을 열지 못한 경우(잠깐 잠김)는 그 읽기 결과를 기억하지 않고 다음 요청에서 다시 읽어 적용한다. 또 Local LLM으로 앱을 만들기 직전에는 다시 읽었는지와 상관없이 그 파일의 이름을 지금 읽어 적용하고, 열지 못하면 앱을 만들지 않는다(503 `provider_unavailable`). Provider 자신은 서버 프로세스 환경에서 키를 읽으므로 영향이 없다.
  - 한계: 이름이 추가될 때 이미 열려 있던 터미널은 닫을 때까지 그 변수를 환경에 그대로 가진다. 설정 파일을 고친 뒤 다음 요청(Provider 목록 조회나 에이전트 요청)에서 다시 읽기 전에 연 터미널도 같다.
  - 보호된 변수는 새 터미널에 없다. 사용자가 터미널에서 그 변수를 쓰려면 직접 설정해야 한다.
  - 한계(Claude): Claude Code CLI는 서버 환경을 상속하므로, Claude Code 자체 셸 Tool로 실행한 명령에서는 이 변수들이 보일 수 있다.
  - 한계(Linux): 자식 셸은 같은 사용자로 돌기 때문에 `/proc/$PPID/environ`으로 서버 프로세스의 환경을 읽을 수 있다. 보호 변수 제거는 `env` 출력 같은 우연한 노출을 막을 뿐 의도적인 조회는 막지 못한다(Windows에서도 같은 사용자의 프로세스는 서버 프로세스 메모리를 읽을 수 있다).
- 한계(세션 쿠키): 쿠키는 포트로 격리되지 않는다(브라우저는 같은 호스트의 다른 포트에도 쿠키를 보낸다). 같은 호스트의 다른 로컬 사용자가 `127.0.0.1`의 다른 포트에서 쿠키를 받을 수 있으므로, 다른 로컬 사용자를 신뢰할 수 없는 다중 사용자 환경에서는 보호되지 않는다.

## 8. MVP 구현 순서

1. Foundation: agent-loom 보강(2.2), 저장소 초기화
2. Backend: Service API, 터미널, REST/WS
3. Frontend: 레이아웃, 프로젝트/Worktree, 터미널, 산출물, 설정
4. Agent: Hub, Provider, 프롬프트, Tool, Context
5. 검증: 자동 테스트, 실제 실행 확인, README

## 9. 실행 파일(산출물)

사용자 화면에서 실행 파일은 터미널 탭 바의 + 메뉴에서 고르고, 새 터미널 탭에서 실행한다. 등록은 + 메뉴의 대화 상자, 편집·삭제는 설정에서 한다. 에이전트가 실행한 `exec_command`와 Claude 자체 셸(`Bash`, `PowerShell`) 명령은 사용자가 고정해 실행 파일로 등록할 수 있다. 출력 캡처(stdout/stderr 분리)는 에이전트(`exec_command`, `artifact_run` 캡처)에만 있다.

### 9.1 모델과 명령 줄

| `kind` | 필드 | 명령 줄 |
|---|---|---|
| `program` (기본) | `path` 필수(1~4,096자), `args`, `command`는 null | 지금 규칙: 경로 해석(상대 경로는 실행 Workspace 기준, WSL은 `/mnt/…`, SSH는 그대로) 뒤 셸별 인용(`join_command`). 추가 인수는 기본 인수 뒤에 붙는다 |
| `command` | `command` 필수(1~8,000자), `path`는 null, `args`는 빈 목록 | 저장한 문자열을 그대로 쓴다. 경로를 바꾸지 않고 인용하지 않는다. 파이프·리디렉션·여러 문장이 실행 환경의 셸 문법대로 동작한다. 추가 인수를 주면 `invalid_request` |

- 검증(`ArtifactSpec`, 어기면 422): 종류에 맞지 않는 필드가 있으면 거부한다(`program`에 `command`, `command`에 `path`나 `args`). 이름·경로·작업 폴더·인수는 지금처럼 제어 문자를 받지 않는다. `command`는 줄바꿈만 허용하고(`\r\n`, `\r`은 `\n`으로 저장, 앞뒤 공백·줄바꿈은 지운다) 그 밖의 제어 문자(탭 포함)는 받지 않는다. 실행 환경의 셸이 cmd(로컬 CMD, `remote_shell: "cmd"`인 SSH)면 여러 줄 `command`를 거부한다(`cmd /c`는 첫 줄만 실행한다). 이 검사는 저장할 때만 한다. 저장한 뒤 SSH 호스트의 `remote_shell`을 cmd로 바꾸면 산출물은 그대로 남고, 실행할 때(사용자 실행·`artifact_run` 모두) 명령 줄을 만드는 단계에서 422 `invalid_request`로 거부한다.
- 작업 폴더(`cwd`) 규칙은 두 종류가 같다. `command` 안의 상대 경로는 셸이 그 폴더 기준으로 해석한다.
- 에이전트 `artifact_run`은 두 종류 모두 지금처럼 명령 줄을 분류하고 판정한다(7.5). `command` 종류에 추가 인수를 주면 승인을 묻지 않고(승인 카드 없음) Tool 오류 "Nothing was run: artifact '<이름>' is a saved command line, which runs exactly as registered and takes no extra arguments…"로 끝난다. 아무것도 실행하지 않는다.
- Runtime Context와 `artifact_list`는 `command` 종류를 `command=<명령 줄>`로 보인다. 줄바꿈은 ` ⏎ `로 바꿔 한 줄로 보인다(Context는 120자에서 자른다).
- 저장 파일 이전: `studio.json`의 기존 산출물에는 `kind`가 없고 `program`으로 읽는다. 다시 쓸 때 `kind`를 기록한다. 실행 방식(터미널·캡처)은 산출물에 저장한 적이 없으므로 옮길 값이 없다. `kind`가 기록된 파일을 이전 빌드에서 읽는 것은 지원하지 않는다. 이전 빌드의 `Artifact`는 모르는 필드(`kind`, `command`)를 거부하므로 산출물 항목이 전부 검증에 실패해 버려지고(`services/state.py`의 `_parse_items`), 원본 파일은 같은 폴더의 `studio.json.invalid-<YYYYmmdd-HHMMSS>`로 옮겨진다. 다음 저장 때 산출물 없이 새로 쓴다. 되돌리려면 새 빌드로 돌아가 그 백업을 `studio.json`으로 되돌린다.
- 브라우저 저장 값: 중앙 영역 분할 크기(`localStorage`의 `react-resizable-panels:ssd-studio.layout.centre`. `useDefaultLayout`이 붙인 접두어다. 접두어 없는 `ssd-studio.layout.centre`도)는 더 읽지 않고, 앱이 시작할 때 지운다.

### 9.2 화면

공통 `MenuButton`과 `ContextMenu`는 `getSections(): MenuSection[]`을 받는다.
메뉴가 열린 동안 렌더링할 때만 호출해 현재 항목과 활성화 상태를 표시한다.

- 프로젝트 사이드바의 **프로젝트 상태 새로고침** 버튼은 등록된 프로젝트 목록과 각 Workspace 목록을 다시 조회한다. 외부에서 `git checkout`을 하면 이 버튼으로 트리와 상단 경로의 브랜치 이름을 갱신할 수 있다. 같은 경로의 Workspace는 선택과 연결된 터미널·대화를 유지한다. 조회에 실패하면 마지막으로 읽은 목록을 유지하고 오류를 표시한다.
- 중앙 영역의 탭 줄에는 터미널 세션과 개별 VM 탭, + 메뉴(**가상 머신 열기…**, **새 가상 머신…** 포함), 오른쪽에 별도 **가상 머신** 버튼을 둔다. 계획을 크게 보면 같은 영역에 읽기 전용 계획 화면이 열린다(6.2). 실행 파일은 + 메뉴와 설정에서 다룬다.
- 실행 중인 셸 탭 하단에 **허용 디스크** 스위치를 한 줄로 표시한다. 켜면 하단 약 30%에 관리 도크를 펼친다. 로컬·WSL에서는 꺼져 있어도 시스템 디스크 판별을 위해 읽기 전용 목록 조회를 유지한다. SSH는 사용자가 해당 셸에서 켰을 때만 도크가 목록을 요청한다. 꺼진 상태에서는 로그인·재연결 이벤트로도 조회하지 않고, 기존 캐시로 확인된 시스템 디스크 보호는 유지한다. 조회 후 마지막 성공 목록에서도 시스템 디스크를 확인할 수 없으면 접힌 도크에 “시스템 디스크 미확인”을 표시한다. 대상 셸 이름과 해당 세션의 허용 목록·디스크 목록 확인 설정을 표시한다(7.4). 빈 화면·종료된 탭·실행 파일·VM 시리얼 콘솔은 도크 없이 전체 높이를 쓴다.
- **가상 머신**은 터미널 없이도 열 수 있는 독립 관리 화면이다. 실행 대상을 직접 선택하며 터미널을 바꿔도 대상은 유지한다(5.5의 설정 버전 검사 적용). 터미널 탭을 선택하거나 시리얼 콘솔을 열면 해당 탭으로 돌아간다. 관리 목록과 개별 보기는 선택한 대상의 조회 결과를 공유하며 늦은 응답은 버린다. VM 탭 키는 (environment_id, target_version)과 영구 machine_id 또는 임시 vm_id다. 열기는 시작과 별개이며 같은 탭을 재선택한다. 공용 선택 상태에서 관리 화면과 개별 VM 탭을 구분하고 두 경우 모두 activeTerminal은 null이다. Workspace별 마지막 터미널 선택은 보존하되 VM 보기는 저장하지 않는다. ×·Delete는 보기와 소유 연결만 닫고 전원·저장소에 영향을 주지 않는다. 시리얼은 별도 터미널 탭으로 연결 수명을 관리한다. 재접속 시 호스트에서 다시 조회한다. 삭제는 정지 확인 후 호스트·이름·전용 디스크 범위를 확인받고 ISO와 실제 디스크를 보존한다.
- **NVMe PCIe 직접 연결 후 시작**은 호스트와 VM, 컨트롤러 신원·모든 네임스페이스·차단 사유를 표시하고 원본 데이터·펌웨어 변경 위험을 실행마다 확인한다. Windows 11은 관리 목록과 개별 탭 모두 차단 사유와 준비 절차를 표시한다. 장치 확인과 별도로 매번 게스트 인수와 BitLocker 복구 키 별도 보관을 확인한다. 관리 목록과 개별 탭에 할당 및 회수 상태와 오류를 함께 표시한다. 탭·콘솔을 닫아도 할당은 유지된다. 서버가 그래픽 연결 종료를 통지할 때는 해당 중계 파이프부터 정리한다.
- **SSD 프로파일**은 가상 머신 화면에서 관리하고 VM별로 시작할 때 선택한다(§5.5.6). 현재 셸의 허용 디스크 설정과 별개다.
- 탭 바 + 메뉴(`NewTerminalMenu`)의 구역 순서: 실행 환경 구역들(로컬, WSL, 원격) → "실행 파일 · <프로젝트 이름>" → 관리(실행 환경 다시 탐지, SSH 호스트 관리…).
- 원격 SSH 구역의 "SSH 호스트 추가…"는 열린 터미널과 등록된 호스트 유무에 관계없이 사용할 수 있다. 이 항목과 빈 터미널 화면의 같은 이름 버튼은 설정 › SSH 호스트를 등록 폼이 열린 상태로 표시한다(`openSettings("ssh-add")`). "SSH 호스트 관리…"는 SSH 호스트 목록을 연다.
- "실행 파일" 구역:

  | 항목 | 내용 |
  |---|---|
  | 등록된 산출물 하나씩 | 글자: 이름. 설명: `<실행 환경 이름> · <경로와 기본 인자 \| 명령 줄 첫 줄>`(한 줄, 넘치면 말줄임). 실행 환경이 사용 불가거나 목록에 없으면 비활성이고 설명이 그 까닭이다. 고르면 바로 실행한다(확인 대화 상자 없음) |
  | 실행 파일 추가… | 등록 대화 상자. 실행 환경 기본값은 활성 터미널의 환경(사용 가능할 때). 고른 때의 활성 프로젝트에 등록하며 그동안 활성 프로젝트가 바뀌어도 그대로다. 그 프로젝트가 등록 목록에서 빠지면(`projects_changed` 포함) 대화 상자를 저장 없이 닫는다 |
  | 실행 파일 관리… | 설정 › 실행 파일 |

  활성 프로젝트가 없으면 비활성 줄 "선택된 프로젝트가 없습니다"만 둔다. 등록된 것이 없으면 비활성 줄 "등록된 실행 파일이 없습니다"를 둔다. 목록을 불러오는 중·실패는 실행 환경 구역과 같은 꼴(불러오는 중 줄, 다시 불러오기 줄)이고, 그동안에도 추가·관리 항목은 쓸 수 있다. 비활성 항목의 설명은 "사용할 수 없음 · <환경 상세>" 또는 "실행 환경이 목록에 없음 · <id>"이다. 목록은 프로젝트별 공유 훅이 읽고 `artifacts_changed`를 받으면 다시 읽는다(+ 메뉴, 설정이 같이 쓴다).
- 실행: `POST /projects/{id}/artifacts/{artifact_id}/run`에 `workspace_id`(활성 Workspace가 그 프로젝트 소속일 때)를 넣는다. 돌려받은 `Terminal`을 터미널 목록에 바로 넣고 그 탭을 선택한다. 실패하면 "실행 파일을 실행하지 못했습니다" 토스트에 서버 메시지를 보인다.
- 설정 › 실행 파일(설정 항목 `artifacts`, "실행 환경" 다음): 활성 프로젝트 이름, 등록 목록(이름, 실행 환경 배지, 경로·기본 인자 또는 명령 줄, 설명), 추가·편집·삭제. 삭제는 지금 확인 문구("디스크의 실행 파일은 삭제되지 않습니다")를 쓴다. 활성 프로젝트가 없으면 안내만 보인다. 여기에는 실행 버튼이 없다.
- 등록·편집 대화 상자(`ArtifactEditor`)는 지금 필드를 그대로 쓰고 "종류"를 더한다.

  | 필드 | 내용 |
  |---|---|
  | 이름, 실행 환경, 작업 폴더, 설명 | 지금과 같다 |
  | 종류 | "실행 파일 경로" / "명령 줄" 라디오. 편집에서도 바꿀 수 있고, 숨긴 쪽 필드는 보내지 않는다 |
  | 경로, 기본 인자 | "실행 파일 경로"일 때. 지금과 같다 |
  | 명령 줄 | "명령 줄"일 때. 여러 줄 고정폭 입력. 도움말: "이 실행 환경의 셸 문법 그대로 실행합니다. 경로를 바꾸지 않습니다." cmd 환경에서 여러 줄이면 저장 전에 오류를 보인다 |

  cmd 여러 줄 오류("CMD 셸은 첫 줄만 실행하므로 명령 줄을 한 줄로 입력하세요.")는 둘째 줄이 생기면 바로 보인다. 서버와 같은 검사도 입력하는 즉시 보인다(필수 값이 빠진 것만 첫 저장 시도 뒤에 보인다). 보낼 값(앞뒤 공백을 지운 이름, 정리한 경로·폴더, 나눈 뒤의 인수 하나하나)을 검사하므로 인수 사이의 탭은 구분자이고 따옴표 안의 탭은 오류다. 이름·경로·작업 폴더·인수에 제어 문자(`[\x00-\x1f\x7f]`)가 있으면 "탭이나 줄바꿈 같은 제어 문자는 쓸 수 없습니다.", 명령 줄에 줄바꿈 밖의 제어 문자가 있으면 "명령 줄에는 줄바꿈 말고 탭 같은 제어 문자를 쓸 수 없습니다.", 8,000자를 넘으면 "명령 줄은 8,000자까지 입력할 수 있습니다."다. 명령 줄 입력은 줄 수만큼 자라고(3~16줄, 넘으면 스크롤, 크기 조절 가능) 아래에 "N줄 · M / 8,000자"(보낼 값 기준, 넘으면 오류 색)를 보인다. SSH 호스트 목록을 아직 못 읽었으면 화면 검사를 건너뛰고 서버의 422가 막는다. 보낼 때 `\r\n`을 `\n`으로 바꾸고 앞뒤 공백을 지운다. 대화 상자는 모든 제목에서 등록할 프로젝트 이름("프로젝트 <이름>")을 보인다. 설정에서 저장하면 실행 파일 목록을 갱신한다.

  제목은 "실행 파일 추가", "실행 파일 편집", "에이전트 명령 고정"(9.4)이다. 설명: "등록한 항목은 터미널의 + 메뉴에서 실행합니다." 작업 폴더 도움말: "비워 두면 실행할 때 선택된 Workspace 폴더(SSH는 원격 로그인 폴더)입니다."

### 9.3 산출물 터미널

- `ArtifactService.run(project_id, artifact_id, *, workspace_id, cols, rows)`: 명령 줄(9.1)과 cwd(`artifact.cwd`, 없으면 SSH가 아닐 때 Workspace 경로)를 만들고 `TerminalService.create(environment_id, workspace_id=…, cwd=…, title=이름[:120], command=명령 줄, artifact_id=…)`로 새 터미널을 연다. 기존 터미널에 입력하지 않는다.
- 로컬 PowerShell·Bash·Git Bash와 WSL Bash는 시작 프롬프트가 확인되면 전용 대화형 셸에서 산출물을 실행한다. 실행 ID와 종료 코드, 원래 셸의 다음 프롬프트를 추적한다. 같은 탭, PTY와 스크롤백을 유지한다. `artifact_run`은 `id`, `status`(`running|completed|cancelled|timed_out|shell_exited|unknown`), `exit_code`를 담는다. `artifact_rerun`(`same_tab|new_tab|null`)과 `artifact_ready`는 가능한 버튼 동작을 나타낸다. `Terminal.status`와 `exit_code`는 셸 프로세스 자체의 상태다. 키 입력은 실행 중인 프로그램에 보낼 수 있고, 실행 사이 입력은 재실행 버튼에서 시작한다. 시한(300초)이 지난 실행은 자동으로 죽이지 않으며, Ctrl+C와 셸의 프롬프트 복귀를 추적한다. 늦은 표식은 기존 결과를 바꾸지 않는다. 서버는 재실행 요청을 받는 즉시 그 탭의 실행을 예약하며 한 탭에 하나만 실행한다. 최초 실행에 사용한 명령, 작업 디렉터리, Workspace는 그 탭에 고정한다.
- 지원하지 않거나 초기 프롬프트를 확인하지 못하면 `EnvironmentService.command_terminal_launch`로 기존 일회성 프로세스를 시작한다. 이때는 프로세스가 끝난 뒤 새 탭 실행만 가능하다. SSH 클라이언트가 255로 끝나면 연결 오류와 원격 명령의 255를 구별할 수 없어 UI에 원격 결과를 확인할 수 없다고 표시한다. 보호 변수(`unset_env`)는 두 경로 모두 다른 실행과 같다(5.3).

  | 환경 | 실행 |
  |---|---|
  | PowerShell | `-NoLogo -Command "[<cwd 이동>; ]<명령>\n<_PS_EPILOGUE>"`. cwd(절대 경로로 바꾼 값)는 프로세스 시작 폴더로도 주지만, 프로필이 위치를 바꿀 수 있어 명령 앞에서 SSH와 같은 `try{Set-Location -LiteralPath <cwd> -ErrorAction Stop}catch{…;exit 1}`로 다시 옮긴다. 옮기지 못하면 명령을 실행하지 않고 1로 끝난다. 대화형 터미널처럼 프로필을 읽으므로 별칭·함수가 `exec_command`(`-NoProfile`)와 다를 수 있다. `-NonInteractive`를 쓰지 않아 프롬프트(`Read-Host`)에 답할 수 있다. 에필로그가 네이티브 명령의 종료 코드를 되살린다 |
  | CMD | `ExecService`처럼 명령을 환경 변수로 넘겨 바깥 cmd의 인용 규칙을 피하되 `chcp 65001`은 하지 않는다(대화형 CMD 터미널과 같은 코드페이지). 한 줄만 |
  | Git Bash, bash | `--login -c <명령>`, 그 셸의 환경 변수(`MSYSTEM` 등) |
  | WSL | `ExecService`와 같다(`--exec bash -lc`, `_WSL_CD`로 cwd 이동, 실패하면 1로 끝남) |
  | SSH | `ssh -tt <호스트 옵션> -- <host> <원격 cwd 이동 + 명령>`(5.3의 셸별 이동 문장). `BatchMode`를 쓰지 않아 비밀번호·패스프레이즈·처음 보는 호스트 키 확인을 그 탭에서 사용자가 입력한다. 그래서 SSH 산출물도 로그인된 터미널 없이 실행한다. `remote_shell: "powershell"`이면 명령 뒤에 로컬 PowerShell과 같은 에필로그를 붙인다. cmd는 한 줄만이다. ssh 자체 오류는 255다 |

- 탭은 마지막 실행 상태와 종료 코드를 `terminals_changed`와 WebSocket `state`로 갱신한다. "다시 실행"은 준비가 확인된 전용 셸에서 같은 탭으로 실행한다. 일회성 실행이나 종료된 셸은 "새 탭에서 다시 실행"을 제공하며, 새 탭이 열리면 누른 탭을 닫는다. 한 탭의 요청은 다른 산출물 탭과 Workspace에 영향을 주지 않는다. 배포 탭은 기존 동작을 유지한다.
- 사용자 실행은 직접 입력과 같은 권한으로 동작한다. 산출물 터미널에서는 `run_command`와 허용 디스크 지정을 409 `not_shell_terminal`로 거부한다. 전용 셸은 프로그램이 읽지 않은 에이전트 입력이 다음 셸 명령으로 실행될 수 있으므로 에이전트 입력도 같은 오류로 거부한다. 사용자 입력은 실행 중인 프로그램에 보낼 수 있다. 프로그램에 보낸 문자가 셸 입력에 남았을 가능성이 있으면 사용자가 Ctrl+C로 입력을 정리하고 프롬프트 복귀가 다시 확인될 때까지 재실행을 잠근다.

### 9.4 에이전트의 실행 파일 제안과 명령 고정

- Claude와 Local/OpenAI 에이전트는 요청받은 빌드가 성공해 실행 파일을 확인했거나 사용자가 실행 파일 등록을 요청하면 `artifact_propose`를 호출한다. 파일과 실행 환경은 빌드 설정·출력 또는 사용자 입력을 확인해 정한다. `.exe`와 확장자 없는 Linux 실행 파일을 모두 `program`으로 제안한다.
- `artifact_propose`는 `{name, path, environment_id, cwd?}`를 받는다. 로컬·WSL의 상대 경로는 Workspace 기준이며 SSH는 원격 절대 경로 또는 원격 작업 폴더와 상대 경로를 사용한다. 파일 이름만 오면 `./`를 붙여 실행 경로로 취급한다. `ArtifactSpec`과 환경 목록을 이용해 검증하고, 같은 프로젝트에 같은 환경·경로·작업 폴더로 기본 인수 없이 등록된 실행 파일이 있으면 모델에 기존 등록을 알려 준다.
- 검증된 제안은 기존 Tool 결과 이벤트에 `{kind: "artifact_proposal", name, path, environment_id, cwd}`로 실린다. 채팅의 등록 카드에서 `확인하고 등록`을 누르면 대화가 속한 프로젝트의 실행 파일 등록 양식이 채워진다. 같은 대화에서 같은 환경·경로·작업 폴더를 다시 제안하면 대기 중인 카드를 공유한다. 채팅 기록의 제안 Tool에도 같은 양식을 여는 버튼이 있다. 사용자가 양식에서 저장하면 기존 REST가 등록하고 `artifacts_changed`로 목록을 갱신한다.

기존 에이전트 명령의 고정도 같은 등록 양식을 쓴다.

`AgentChat`이 chat-ui에 `getToolCallActions`(2.3)를 넘긴다. 아래 대상 Tool이고 조건을 모두 만족하는 호출에 "고정" 버튼(핀 아이콘, 설명 "이 명령을 실행 파일로 등록")을 돌려준다.

| 대상 | 이벤트의 Tool 이름 | 이벤트의 인자 |
|---|---|---|
| Studio `exec_command` | `exec_command`(Claude Runtime도 등록 이름으로 기록한다), `mcp__host__exec_command` | 원본: `{environment_id, command, cwd?, stdin_file?, timeout_seconds}` |
| Claude 자체 셸 | `Bash`, `PowerShell` | 승인 채널이 있는 Run(chat-ui는 늘 보낸다): `{command, timeout?, run_in_background?, dangerouslyDisableSandbox?}`. `description`은 빠진다. 명령의 단순한 자격 증명 인수는 `[redacted]`로 가려진다. 여러 줄·4,000자 초과·출력할 수 없는 문자·비밀로 보이는 꼴·모르는 키가 있으면 인자 전체가 `{"input": "[redacted]"}`다(agent-loom `agent_claude/_permissions.py`의 `preview`). 승인 채널이 없는 Run은 원본 인자(`description` 포함)다. 하위 에이전트의 셸 호출은 이벤트에 나오지 않는다 |

조건:

1. `status`가 `success`다. Tool이 실행돼 결과를 돌려준 호출이다.
   - `exec_command`: 종료 코드가 0이 아니거나 시간 초과여도 `success`다. 거절·승인 시한 초과·다른 호스트 거부는 `ToolError`라 `error`이므로 버튼이 없다.
   - Claude 셸: `status`는 CLI가 준 `ToolResultBlock.is_error`를 agent-loom이 그대로 옮긴 값이다(`_convert.py`의 `_on_user`). 훅 `deny`(정책 거부, 다른 호스트 거부, 계획 모드, 승인할 수 없는 Run), 사용자의 거절이 `is_error`로 오는 것은 CLI 동작이고 agent-loom 코드로는 확인할 수 없다(agent-loom 테스트는 거부된 호출을 `is_error=True`인 가짜 결과로 흉내 낸다). CLI는 0이 아닌 종료 코드로 끝난 셸 명령도 `is_error`로 낼 수 있으며, 그 호출에는 버튼이 없다. 거부가 `success`로 오더라도 등록은 사용자가 대화 상자에서 명령을 보고 저장해야 일어난다.
2. 인자에서 명령을 그대로 얻을 수 있다: `parsedArguments.command`가 비어 있지 않은 문자열이고 `[redacted]`를 포함하지 않는다(가려진 명령은 되살릴 수 없다). `{"input": "[redacted]"}`에는 버튼이 없다. `exec_command`는 `environment_id`도 비어 있지 않은 문자열이어야 한다. 산출물에 표준 입력 파일을 저장할 수 없어 `stdin_file`을 지정한 호출에는 고정 버튼이 없다.
3. Claude 셸은 `run_in_background`가 `true`가 아니다. 백그라운드 호출의 결과는 실행 결과가 아니라 시작 알림이다.
4. `result`에 거부·미실행 문구가 없다. `status`만으로는 거부를 다 가리지 못하므로(1) `pinCommand.ts`의 `REFUSAL_MARKERS` 중 하나라도 결과 어디에든(대소문자 구분) 들어 있으면 버튼이 없다: "Nothing was run: this command logs in to another host"(`agent/command_policy.py`의 `remote_hop_message`), "Nothing was run: terminal '"(`agent/tools.py`의 `_not_shell`), "Plan mode does not run", "The run has ended", "cannot ask for approval"(agent-loom `agent_claude/_command_policy.py`·`_host_tools.py`), "was not executed"(`agent_core/tools/approval.py`, `agent_claude/_host_tools.py`), "This tool call was not approved.", "could not be safely presented for approval"(`agent_claude/_permissions.py`), "so it was not run."(`agent_claude/_command_policy.py`의 `POLICY_FAILED`·`UNREADABLE_COMMAND`), "permission mode does not ask for command approval"(같은 파일의 `MODE_CANNOT_ASK`). 문구가 바뀌면 이 목록도 함께 고친다.

누르면 등록 대화 상자를 "에이전트 명령 고정" 제목으로 연다. 등록할 프로젝트는 그 채팅 Workspace의 프로젝트이고 대화 상자에 이름을 보인다. 미리 채우는 값:

| 필드 | `exec_command` | Claude `Bash`, `PowerShell` |
|---|---|---|
| 종류 | 명령 줄 | 명령 줄 |
| 실행 환경 | `environment_id` | Studio 서버 기계의 로컬 환경: `/bootstrap`의 `claude_shell_environments[Tool 이름]`(Windows의 `Bash`는 `gitbash`, 그 밖은 `bash`, `PowerShell`은 `powershell`. 7.7 디스크 조회와 같은 매핑) |
| 명령 줄 | `command` 그대로 | `command` 그대로 |
| 작업 폴더 | `cwd`가 문자열이면 그 값, 아니면 빈칸. 빈칸은 실행 Workspace 폴더(SSH는 로그인 폴더)라 `exec_command` 기본값과 같다 | 빈칸(실행 Workspace 폴더). 도움말: "Claude 셸은 호출 사이에 이동한 폴더가 유지될 수 있어, 에이전트가 실행한 폴더와 다를 수 있습니다. 필요하면 작업 폴더를 지정하세요." |
| 이름 | 명령 첫 낱말의 파일 이름(경로·확장자 제외). 사용자가 고친다 | 같음 |
| 설명 | 빈칸 | 빈칸(인자의 `description`이 있어도 쓰지 않는다) |

- 실행 환경 id가 환경 목록에 없으면(탐지되지 않은 Git Bash 등) 기존처럼 "(목록에 없음)"으로 보이고 저장하면 서버가 422로 거부한다. `/bootstrap`에 `claude_shell_environments`가 없으면 Claude 셸 호출에는 버튼이 없다.
- 이름: 첫 낱말 앞의 PowerShell 호출 연산자(`& `)는 건너뛰고, 따옴표로 묶인 첫 낱말은 통째로 읽는다. 남는 것이 없으면 "명령"이다. Claude 셸의 작업 폴더 도움말은 일반 작업 폴더 도움말 뒤에 덧붙인다.
- `timeout_seconds`, `timeout`, `run_in_background`, `dangerouslyDisableSandbox`는 쓰지 않는다. 사용자 실행에는 시한이 없다.
- 저장은 기존 `POST /projects/{id}/artifacts`다. 사용자가 저장을 눌러야 등록된다. 고정해 만든 산출물은 손으로 등록한 것과 구별하지 않는다.
- 고정과 등록 제안 모두 브라우저 양식에서 사용자가 확인한 뒤 저장한다. REST는 세션 쿠키가 필요하다(4.1). `artifact_run`은 매번 분류·판정한다(7.5).

### 9.5 테스트

Backend(pytest):

- 모델·저장: `kind` 없는 기존 `studio.json` 산출물을 `program`으로 읽고, 다시 쓰면 `kind`가 기록된다.
- `ArtifactSpec`: 종류별 필수·금지 필드, `command` 길이 한도, `command`의 줄바꿈 허용과 그 밖의 제어 문자 거부, cmd 환경(로컬, `remote_shell: "cmd"` SSH)의 여러 줄 거부.
- `command_line`: `command` 종류는 문자열 그대로, 추가 인수는 `invalid_request`. `program` 종류는 지금 결과와 같다.
- `command_terminal_launch`: 환경별 argv(PowerShell 에필로그와 `-NonInteractive` 없음, CMD 전달 방식과 `chcp` 없음, Git Bash 로그인 셸, WSL cwd 이동, SSH `-tt`와 `BatchMode` 없음과 원격 cwd 이동), 보호 변수 `unset_env`.
- `ArtifactService.run`: 새 터미널의 `artifact_id`, `command`, 제목, Workspace, cwd. 지금 열린 터미널에는 입력하지 않는다.
- 종료 코드: 실제 ConPTY로 PowerShell(`exit 3`, 실패한 네이티브 명령), CMD(`exit /b 4`), Git Bash, WSL(없으면 건너뜀)의 `Terminal.exit_code`. POSIX는 가짜 PTY. SSH는 테스트용 루프백 SSH 서버(키 인증)에서 원격 종료 코드.
- REST: `/bootstrap`의 `claude_shell_environments`가 `local_environment_id()`와 같다(Windows·그 밖). `run`이 `Terminal`을 돌려준다, 옛 필드(`mode`, `args`, `terminal_id`, `timeout`)는 422, 산출물 터미널의 허용 디스크 지정은 409 `not_shell_terminal`.
- Agent Tool: 산출물 터미널의 `terminal_read`, 일회성 실행의 `terminal_send_input`, 전용 셸 입력 거부, `terminal_run`과 기존 산출물 터미널을 대상으로 한 `artifact_run`의 승인 전 거부를 검증한다. `terminal_list`·Context의 표시. `artifact_list`·Context의 `command=` 표시. `command` 산출물의 `artifact_run` 세 방식이 저장한 문자열로 분류·판정·실행되고, 다른 호스트 예외가 그대로다. `studio_tools()`에 산출물을 쓰는 Tool이 없다.

Frontend(vitest):

- `AppShell`: 실행 파일 패널이 없고, 시작할 때 `ssd-studio.layout.centre`를 지운다.
- `NewTerminalMenu`: 활성 프로젝트의 산출물 목록, 사용 불가 환경의 비활성 항목, 프로젝트 없음·불러오는 중·실패 줄. 고르면 `workspace_id`를 넣어 실행 API를 부르고 돌려받은 탭을 선택한다. 실패 토스트. "실행 파일 추가…"가 대화 상자를, "실행 파일 관리…"가 설정 › 실행 파일을 연다. `artifacts_changed`로 목록이 바뀐다.
- `TerminalTabs`·`TerminalWorkspace`: 산출물 탭의 종료 배지(0, 0 아님, 없음), 툴팁의 명령, 허용 디스크 줄 없음, 종료 줄의 "다시 실행"과 산출물이 지워졌을 때 토스트.
- 설정 › 실행 파일: 목록, 추가·편집·삭제, 활성 프로젝트 없음.
- `ArtifactEditor`: 종류 전환과 보내는 필드, 명령 줄 검증(cmd 여러 줄), 미리 채운 값.
- `AgentChat`: 실제 `ChatPanel`에서 성공한 `exec_command` 호출 줄에만 "고정"이 보이고(대기 중·다른 Tool 없음), 누르면 미리 채운 대화 상자가 열린다.
- 고정 조건(`pinCommand`, `usePinCommand`): `exec_command`·`mcp__host__exec_command`·`Bash`·`PowerShell`의 `success`만 버튼이 있다. `pending`·`error`·`interrupted`, 다른 Tool(`terminal_run` 포함), 인자가 객체가 아니거나 필드가 빠진 호출, `{"input": "[redacted]"}`, `[redacted]`가 든 명령, `run_in_background: true`인 셸 호출에는 없다. 누르면 그 Workspace 프로젝트로 미리 채운 대화 상자가 열린다: `exec_command`는 인자의 환경·명령·cwd, `Bash`·`PowerShell`은 `claude_shell_environments`의 환경(Windows·그 밖), 명령, 빈 작업 폴더와 폴더 도움말. 환경이 목록에 없으면 "(목록에 없음)".
- API 클라이언트: 실행 API 본문과 응답, 캡처 API 없음.

### 9.6 범위 밖

- 화면에서 출력 캡처, 이미 열린 터미널에서 실행, 실행할 때 추가 인수 입력. 다른 인수가 필요하면 산출물을 따로 등록한다.
- 명령이 끝난 뒤 그 탭을 셸로 남기기, 같은 탭에서 다시 실행. 셸 통합(OSC 133)으로 종료 코드를 sentinel 없이 받게 되면 다시 본다([roadmap.md](roadmap.md)).
- `terminal_run`, `terminal_send_input`, `artifact_run` 호출의 고정. Claude 하위 에이전트의 셸 호출(이벤트에 나오지 않는다), 인자가 가려진 셸 호출, 백그라운드 셸 호출의 고정.
- Claude 셸 호출이 실제로 실행된 폴더를 알아내 작업 폴더로 채우기.
- 에이전트의 직접 등록. 산출물 출처 기록.
- 에이전트가 세션 쿠키나 부트스트랩 토큰을 얻어 REST를 직접 부르는 의도적 우회(4.1 한계, 7절의 방어 대상 밖).
- 이전 빌드로 되돌렸을 때의 `studio.json` 호환.

### 9.7 Worktree 변경분과 검토 코멘트

프로젝트의 현재 Workspace에서 변경분을 연다. 터미널과 대화는 유지한다. 선택한 프로젝트·Workspace가 바뀌면 이전 요청 결과, 편집기, 첨부 선택과 확인 대상을 재사용하지 않는다.

- `GET /api/studio/projects/{project_id}/workspaces/{workspace_id}/changes`는 ProjectService가 확인한 경로의 HEAD와 작업 폴더를 비교한다. 인덱스에 올린 변경과 올리지 않은 변경을 합쳐 보여 주고 Git이 무시하지 않는 새 파일도 포함한다. 외부 diff, textconv를 실행하지 않는다. 바이너리·링크·크기 제한 등 줄 검토가 어려운 경우 사유를 표시한다. 비교 브랜치 선택과 PR 동기화는 지원하지 않는다.
- 응답은 `{head: string|null, files: ChangeFile[], comments: ReviewComment[]}`. ChangeFile은 `{path, status: "added"|"modified"|"deleted", reason: string|null, lines: DiffLine[]}`. DiffLine은 `{kind: "add"|"delete"|"context"|"hunk", old_line: number|null, new_line: number|null, text: string}`이며 text에는 +/- 접두사를 붙이지 않는다.
- `POST .../changes/comments`는 `{path, side: "add"|"delete", line: number, text, context, body}`를 받는다. line은 추가 줄이면 새 번호, 삭제 줄이면 옛 번호다. text는 해당 줄 원문, context는 해당 줄을 중심으로 앞뒤 최대 두 줄씩(같은 hunk 안, 각 줄에 +, -, 공백 접두사를 붙여 LF로 연결), body는 사용자 코멘트다. 서버가 현재 diff와 대조해 오래된 대상은 409로 거부한다. `PATCH .../changes/comments/{id}`는 `{body}`, `DELETE .../changes/comments/{id}`는 본문 없이 204. 생성·수정은 ReviewComment(POST 필드 + `{id: string, stale: boolean}`)를 반환한다. 코멘트는 프로젝트와 Workspace별로 서버 데이터 디렉터리에 원자적으로 저장한다. 경로·방향·줄 번호·원문·문맥이 일치하지 않으면 stale로 표시하고 이전 문맥을 유지한다.
- 선택한 코멘트의 경로·방향·번호·문맥·본문과 이전 변경분 여부를 포함한 텍스트를 검토한다. 대상은 활성 프로젝트·Workspace·Provider·대화이며 사용자가 확인한 시점에 같은 대상일 때만 기존 초안 뒤에 추가한다. 직접 전송하지 않는다. chat-ui의 선택적 `composerDraft`로 입력을 제어한다. 초안은 브라우저 메모리에서 대상별로 분리한다.

### 9.8 Dev Studio의 Microsoft Edge 새 창

- Dev와 SSD의 중앙 작업 영역은 터미널, 변경분, 파일 편집기와 계획을 표시한다. 웹 페이지를 임베드하지 않는다. 서버와 Vite의 CSP는 frame-src와 frame-ancestors를 모두 'none'으로 제한한다. 데스크톱 앱 자체는 기존 전용 WebView2에서 실행한다.
- Windows Dev Studio에서 터미널의 HTTP(S) 링크(일반 URL·OSC 8)나 오른쪽 에이전트·파일 탭 위의 **제안 주소 확인**을 선택하면 확인 창이 열린다. 상단에는 브라우저 실행 버튼을 두지 않는다. 터미널은 탭 전환 시 연결을 유지하고 현재 Studio에 맞는 링크 처리기를 사용한다. 로컬 개발 서버와 사내·외부 배포 서버를 지원한다. URL 사용자 정보, 잘못된 포트, Studio·Vite 자체의 루프백 주소를 거부한다. 같은 포트라도 원격 서버는 허용한다. Studio 세션 쿠키는 포트로 격리되지 않으므로 같은 호스트는 다른 루프백 이름으로 바꾸고 안내한다.
- Dev의 preview_open(url)은 활성 대화에서만 확인할 주소를 제안한다. 대화나 Provider를 전환하면 이전 주소 제안을 지운다. 터미널 링크와 에이전트 제안은 같은 확인 창을 사용한다. 주소창을 자동으로 띄우거나 브라우저를 시작하지 않는다. 사용자가 주소를 확인·수정하고 명시적으로 열어야 한다. 인증된 POST /api/studio/preview/edge (JSON {url}, 성공 204)에서 services/preview.py가 재검증하고 설치된 Microsoft Edge를 --new-window 인자로 연다. 기본 프로필과 조직 정책을 유지하며 사용자 데이터 디렉터리, 디버그 포트, 보안 옵션을 지정하지 않는다. Edge를 사용할 수 없으면 오류를 표시한다. 팝업과 인증 프로그램 동작은 Edge·조직 설정에 따른다.
- 주소는 자동 전송·영구 저장하지 않는다. 사용자가 주소 첨부를 누르면 쿼리와 프래그먼트를 뺀 주소를 현재 Workspace의 대화 초안에 추가한다. 실제 브라우저의 쿠키, 화면, DOM, 로그인 정보는 읽지 않는다.

### 9.9 Workspace 파일 탐색과 편집

Dev와 SSD는 오른쪽 패널의 `에이전트`와 `파일` 탭 선택을 공유한다. 대화는 탭을 숨겨도 유지하며, 검토 코멘트를 대화에 첨부하면 `에이전트` 탭을 연다. `파일` 탭은 활성 프로젝트와 Workspace를 기준으로 루트와 사용자가 펼친 디렉터리만 읽고, 새로 고침을 지원한다.

- 프로젝트, Workspace, 파일 트리 항목의 우클릭 메뉴에서 `경로 복사`는 루트 기준 상대 경로를 복사한다. 프로젝트와 Workspace 루트의 상대 경로는 `.`이다. `전체 경로 복사`는 Studio 호스트의 절대 경로를 복사한다.
- Windows 호스트에서는 같은 메뉴의 `다음에서 열기`에 `파일 탐색기`와 `VS Code`를 제공한다. 탐색기는 폴더를 열거나 파일이 들어 있는 폴더에서 그 파일을 선택한다. VS Code는 Windows에 등록된 `vscode://file/` 프로토콜로 파일이나 폴더를 연다. 경로가 사라졌거나 앱을 실행하지 못하면 오류를 표시한다.
- 인증된 `POST /api/studio/projects/{project_id}/open`은 `{app: "explorer"|"vscode"}`를 받고 등록된 프로젝트 폴더를 연다. `POST /api/studio/projects/{project_id}/workspaces/{workspace_id}/open`은 `{app, path?}`를 받아 해당 Workspace 루트 또는 그 안의 상대 경로를 연다. Workspace 경로는 파일 목록과 같은 검증을 거쳐 링크, 특수 파일, `.git` 및 루트 밖 경로를 거부한다. 두 API 모두 실행을 요청한 뒤 `204`를 반환하고 Windows 외 호스트에서는 `501 unsupported`를 반환한다.
- 인증된 Studio REST 경로 `/api/studio/projects/{project_id}/workspaces/{workspace_id}` 아래에 다음 API를 둔다. Workspace는 `ProjectService`가 해당 프로젝트의 루트 또는 등록된 Worktree에서 찾는다. Git이 없는 프로젝트에도 적용된다.
  - `GET /files?path=`는 한 디렉터리의 `{entries, truncated}`를 돌려준다. 빈 `path`는 루트다. 항목은 `{name, path, kind: "directory"|"file"|"unsupported"}`이고 디렉터리 우선, 이름순이다. 응답은 최대 5,000개 항목으로 제한하고 잘렸을 때 `truncated`를 표시한다.
  - Git Workspace의 `GET /files/status`는 커밋되지 않은 경로를 `[{path, status}]`로 돌려준다. `status`는 `untracked`, `added`, `modified`, `renamed`, `deleted`, `conflict` 중 하나다. 스테이징 영역과 작업 디렉터리를 함께 확인하고 무시된 미추적 항목은 제외한다. 9.7과 같은 Worktree 확인과 실행 시간·출력 제한을 적용한다.
  - `GET /file?path=`는 기존 파일의 `{path, text, version}`을 돌려준다. `PUT /file?path=`는 `{text, version}`을 받아 같은 형식의 저장 결과를 돌려준다. `version`은 읽은 원본 바이트를 식별하는 불투명한 값이다. 현재 파일이 이미 바뀌었으면 `409 file_changed`로 거부한다.
  - `GET /image?path=`는 같은 작업공간 경로 검사를 거쳐 PNG·JPEG·GIF·WebP 파일을 최대 5 MiB까지 반환한다. 확장자와 파일 시그니처가 일치해야 한다.
- `path`는 `/`로 구분한 Workspace 상대 경로다. 절대 경로, `.`과 `..` 구성 요소, 백슬래시, Windows의 장치 경로와 대체 데이터 스트림을 거부한다. `.git`은 목록과 파일 API에서 제외한다. 하위 심볼릭 링크, 정션 등 재분석 지점과 특수 파일은 열거나 따라가지 않는다. 파일을 읽거나 저장할 때 현재 경로를 다시 확인한다.
- 최대 1 MiB의 UTF-8 텍스트 파일만 연다. 바이너리, 다른 인코딩, 한도를 넘은 파일에는 오류를 돌려준다. API의 `text`는 LF 줄바꿈을 사용한다. 저장 시 원본의 UTF-8 BOM과 줄바꿈 형식을 유지한다. 혼합 줄바꿈은 가장 많이 쓰인 형식으로 정리한다. 같은 디렉터리의 임시 파일로 기록하고 원본 버전을 다시 확인한 뒤 원자적으로 교체한다. Windows에서 암호화되었거나 별도 데이터 스트림이 있는 파일은 읽을 수 있고 저장하면 오류가 표시된다. 파일 생성·이동·삭제는 이 화면에서 지원하지 않는다.
- 파일 트리는 Git 상태를 배지로 표시하고, 변경 경로를 포함한 폴더에 표시를 붙인다. 디스크에서 사라진 파일은 변경분 보기에서 확인할 수 있다. 상태는 파일 탭을 열거나 창에 다시 포커스가 올 때, 새로 고칠 때, 편집기의 저장이 성공할 때 다시 읽는다. 상태 조회가 실패해도 파일 탐색은 계속할 수 있다.
- 트리에서 파일을 선택하면 중앙의 파일 탭에서 열고 기존 터미널과 대화를 유지한다. 파일 탭마다 저장되지 않은 내용을 메모리에 유지하며, 변경분·계획 보기로 전환해도 다시 열 수 있다. 프로젝트나 Workspace를 오갈 때 열린 파일과 초안은 각 범위에만 연결한다. 저장 버튼과 `Ctrl+S`/`Cmd+S`로 저장하고, 닫기나 다시 읽기로 편집 내용을 버리기 전에 확인한다. 저장 충돌은 편집 내용을 유지한 채 표시한다.
- Markdown 파일은 편집과 미리보기 아이콘 버튼으로 모드를 선택하고 현재 모드의 버튼을 강조한다. 미리보기는 편집기와 같은 좌우 여백으로 저장 전 초안을 표시하며, 선택한 모드는 파일마다 유지한다. 파일 편집기의 저장은 아이콘 버튼으로 표시한다. Python, C, C++, Rust, CMake 소스는 파일 이름이나 확장자로 언어를 정하고 편집 중에도 현재 테마에 맞춰 문법을 강조한다.

### 9.10 복사 후 실행

- SSH 대상 선택 시점의 접속 설정 지문을 `connection_version`으로 보낸다. 지문은 Studio에 등록한 접속 설정을 기준으로 하며 외부 OpenSSH 설정이나 DNS의 변경은 감지하지 않는다. 지문을 생략한 기존 요청은 요청 시작 시점의 설정을 기준으로 한다. 파일 해시 계산 뒤 전송·정리·실행에 쓰는 SSH 설정을 확인하고 지문이 다르면 전송 전에 409 `environment_changed`로 거부한다. 대상 삭제(404)나 지원하지 않는 셸로 변경(422) 등으로 실행 대상을 구성할 수 없으면 그 오류로 중단한다.
- 터미널 + 메뉴의 **복사 후 실행…** 대화 상자에서 등록된 파일형 산출물, 소스 Workspace, 대상 환경과 파일 경로를 확인한다. Studio 호스트에서 읽을 수 있는 로컬·WSL 파일을 소스로 사용한다. 상대 경로는 소스 Workspace 기준이고 WSL의 Linux 절대 경로와 `~/`는 소스 배포판의 `wslpath`로 호스트 경로를 구한다. 기본 인수는 옮긴 파일에 그대로 전달한다. 실행 작업 폴더는 대상 파일의 부모다. 기존 메뉴의 바로 실행은 등록된 환경과 경로를 쓴다.
- 대상은 WSL 배포판 또는 POSIX 셸로 등록된 SSH 호스트다. 대상 부모 폴더는 미리 만들어 둔다. Linux 절대 경로와 `~/` 경로를 받으며, WSL에서 Windows 드라이브 절대 경로를 주면 선택한 배포판의 `wslpath`로 변환한다. POSIX 도구(`sh`, `sha256sum`, `mv -T` 등)가 필요하다. SSH는 해당 환경의 공유 로그인 연결을 우선한다. `EnvironmentService.deployment_launch`는 연결의 독립 채널을 사용하며 `ExecService.run_spec`은 PTY 없이 표준 입력에 파일을 나눠 보낸다. 산출물 실행만 `LaunchSpec.ssh_pty`로 원격 PTY를 요청한다. 공유 로그인 전용 호스트는 로그인이 필요하다. 공유 연결이 없는 일반 OpenSSH는 기존 `BatchMode=yes`, `StrictHostKeyChecking=yes` 공개 키 경로를 쓴다. 인증 정보를 Tool에 전달하지 않는다.
- 에이전트는 일반 명령과 `stdin_file`로 데이터를 전달한다(6.1). 원격 파일의 생성·교체·권한·해시 확인은 실행한 명령에 따른다. 사용자의 **복사 후 실행**은 아래 배포 절차를 유지한다.
- `ArtifactService`에서 등록과 Workspace 소속을 확인한다. 배포는 소스 파일의 SHA-256을 구하고 `ExecService`로 대상 부모의 고유 임시 디렉터리에 바이트를 보낸다. 원격 체크섬과 일치한다는 응답을 받은 뒤에만 같은 대상 설정으로 산출물 터미널을 시작한다. 원격 셸은 대상 교체를 잠그고 체크섬을 다시 확인한 다음 임시 파일에 실행 권한을 주고 같은 파일시스템에서 원자적으로 이름을 바꾼 뒤 실행한다. 전송 실패 시 기존 파일을 건드리지 않는다. 임시 파일은 정상 종료와 처리 가능한 실패에서 정리하며, 강제 종료나 연결 단절 시 대상에 임시 디렉터리가 남을 수 있다.
- 결과에는 소스 Workspace·파일 경로, 대상 환경·파일 경로, SHA-256, 전송 상태, 실행 상태와 확인된 종료 코드를 담는다. 실행 상태는 원격 셸의 완료 표식으로 판단한다. 단절 등으로 결과를 받지 못하면 실행 결과를 알 수 없음으로 표시한다. 배포 터미널에는 기존의 다시 실행 버튼을 제공하지 않는다. 다시 배포하려면 사용자가 새 대화 상자에서 확인한다. 토큰, 개인 키나 암호는 결과에 넣지 않는다.

## 10. 배포: Windows 실행 파일

`packaging/build_exe.py`가 PyInstaller(`packaging/ssd-studio.spec`, `build` 의존성 그룹)로 onedir 번들 `dist/SSDStudio/`(`ssd-studio.exe`, `ssd-studio-console.exe`, `_internal/`, `BUILD-INFO.txt`)과 zip(`SSDStudio-<버전>-<커밋>-win-x64.zip`)을 만든다. 두 실행 파일은 같은 `_internal/`과 SSD Studio 아이콘을 사용한다.

- 수동 설치용 `SSDStudio-<버전>-win-x64.zip`은 버전별 `SSDStudio-<버전>/` 아래에 동일한 파일을 담는다. 구버전과 같은 위치에 압축을 풀어도 실행 파일과 화면 리소스가 섞이지 않는다. 기존 자동 업데이트는 커밋 해시를 포함한 ZIP과 고정 경로 `SSDStudio/ssd-studio.exe`를 계속 사용한다. `--no-zip`은 두 ZIP을 모두 생략한다.
- Windows 창 제목에 실행 중인 앱 버전을 표시하고 시작 로그에 버전과 실행 파일 경로를 남긴다. Windows 탐색기의 실행 파일 속성에도 제품 버전과 파일 버전을 넣는다. 배포본은 포함된 프런트엔드를 사용한다. 소스 실행용 `SSD_STUDIO_FRONTEND_DIST` 환경 변수는 배포본에서 무시한다.

| 항목 | 계약 |
|---|---|
| 진입점 | `packaging/launcher.py` → `ssd_studio.frozen.run()` → `ssd_studio.__main__.main()`. Windows x64 배포본은 기본으로 pywebview 내장 창을 연다. Windows 소스 실행은 `--desktop`으로 내장 창을 연다. `--browser`는 기본 브라우저, `--no-browser`는 서버만 실행한다. `--dev`는 기존 Vite 경로를 사용한다. |
| 웹 엔진 | Windows 10/11 x64, .NET Framework 4.6.2 이상, Microsoft Edge WebView2 Evergreen Runtime이 필요하다. ZIP에는 pywebview와 WebView2 SDK DLL/로더가 들어간다. 런타임은 OS에서 제공하거나 사용자가 설치한다. [pywebview 엔진](https://pywebview.flowrl.com/guide/web_engine.html) · [Microsoft 배포 안내](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution) |
| 프론트엔드 | spec이 `frontend/dist`를 번들의 `frontend/dist`에 넣는다. `_frontend_dist()`는 `sys.frozen`이면 `sys._MEIPASS/frontend/dist`를 쓴다(소스 실행에서만 `SSD_STUDIO_FRONTEND_DIST`가 우선) |
| 프롬프트 | `ssd_studio/agent/prompts/*.md`를 데이터 파일로 넣는다(`importlib.resources`로 읽는다) |
| ConPTY | pywinpty의 DLL과 실행 중에 띄우는 `OpenConsole.exe`·`winpty-agent.exe`를 `winpty/`에 넣는다 |
| Claude·Codex | Python SDK만 패키징한다. 배포본에 `claude.exe`나 `codex.exe`가 들어가면 빌드가 실패한다. 실행 PC에 설치된 CLI와 로그인은 6장의 규칙을 따른다. |
| `fs_grep` | 묶인 앱에는 인터프리터가 없다. `run()`이 agent-loom `enable_frozen_search()`에 `ssd-studio-console.exe`와 `SEARCH_PROCESS_ARG`를 전달한다. agent-loom은 창 없이 파이프로 이 프로세스와 통신한다. 검색 프로세스는 서버 모듈을 import하지 않고 `run_search_process()`를 실행한다. |
| 자식 프로세스 격리 | 부트로더가 남기는 상속 상태를 서버 모듈 import 직후, 서버 시작 전에 되돌린다. `SetDllDirectoryW(_internal)`은 `os.add_dll_directory(_internal)`(이 프로세스에만 적용, 핸들 유지)로 바꾼 뒤 `SetDllDirectoryW(None)`으로 지우고, PATH에서 `_internal` 하위 항목(`pywin32_system32`)을 빼고, `PYINSTALLER_RESET_ENVIRONMENT=1`을 둔다. 이 프로세스가 나중에 import하는 확장 모듈은 `_internal`의 DLL(vcruntime140_1.dll, python3.dll 등)을 계속 찾고, 터미널·git·Claude CLI는 번들 DLL을 먼저 읽지 않는다 |
| 콘솔과 로그 | `ssd-studio.exe`는 Windows GUI 실행 파일이며 기본 실행은 콘솔을 만들지 않는다. 브라우저·서버 전용 모드, 개발 모드와 명령줄 출력에는 `ssd-studio-console.exe`를 사용한다. 탐색기가 만든 전용 콘솔에서만 창 제목을 바꾸고 QuickEdit을 끈다. 내장 창 모드의 로그는 데이터 디렉터리의 `logs/studio.log`에 남긴다. 해당 위치에 쓸 수 없으면 사용자 임시 디렉터리를 사용한다. |
| 시작과 대체 경로 | 서버가 lifespan 시작과 루프백 소켓 등록을 완료한 뒤에 창을 연다. 포트 바인딩이나 서버 시작 실패는 원인과 로그 위치를 네이티브 대화 상자에 표시한다. 일반 실행에서 WebView2 엔진 초기화는 최대 45초, Studio 화면 탐색은 초기화 완료 후 최대 20초를 기다린다. 자동 업데이트의 시험 실행에서는 기존 업데이트 실행기와의 호환을 위해 두 단계에 합계 20초를 사용한다. 일반 실행에서 WebView2가 없거나 두 단계 중 하나가 실패하면 해당 사유와 로그 위치를 표시하고, 사용자가 선택하면 이미 준비된 서버를 기본 브라우저로 연다. GUI 실행에서는 종료 대화 상자를 닫아 서버를 종료한다. 콘솔 실행에서는 Ctrl+C로 종료한다. 자동 업데이트의 시험 실행에서 실패하면 사유를 기록하고 업데이트 실행기가 이전 버전 복구를 시도한다. |
| 내장 창 종료 | 웹 화면을 시작한 뒤 창을 닫을 때는 터미널과 실행 작업 종료를 안내하고 확인받는다. 엔진 초기화 중에도 종료를 요청할 수 있다. 창은 종료 상태를 표시하고, 서버가 lifespan에서 Agent Hub, 터미널 및 Studio가 소유한 자식 프로세스를 정리하고 끝나면 닫힌다. Windows 콘솔 서버는 시작할 때 상속된 Ctrl+C 무시 설정을 해제하고 Ctrl+C를 정상 종료 요청으로 처리한다. 모든 모드에서 진행 중인 요청은 최대 5초간 기다린 뒤 남은 요청을 취소하고 lifespan 정리를 진행한다. |

Windows Studio 서버의 Proactor 이벤트 루프는 파이프로 출력을 받는 `claude.exe` 자식 프로세스를 콘솔 창 없이 시작한다. CLI 버전 및 계정 조회와 SDK 모델 목록 조회에 같은 규칙을 적용한다. 동기 방식인 Codex Python SDK의 `codex app-server`와 스키마 조회에도 `CREATE_NO_WINDOW`를 적용한다. 서버가 실행되는 동안 해당 SDK 모듈에서만 프로세스 생성 옵션을 변경한다. 사용자가 터미널에서 실행하는 명령은 ConPTY를 사용한다.

빌드 확인에는 콘솔 실행 파일의 `--version`, WebView2 번들 파일과 Windows SSH 인증 초기화에 필요한 `win32timezone` 모듈 검사가 포함된다. 배포 검증에서는 ZIP을 풀어 내장 창 시작, 터미널 열기, 창 닫기, 같은 포트 재실행과 브라우저 대체를 확인한다. 저장한 직접 연결 SSH 호스트에 비밀번호로 한 번 로그인한 뒤 같은 연결에서 허용 디스크와 VM을 조회한다. 서명, 설치 프로그램, Linux 번들은 없다.

#### Windows 내장 창의 화면 복구

- pywebview 6.2.1의 WinForms 초기화와 번들 SDK(1.0.3856.49)를 쓰되, 기본 EdgeChrome은 생성 즉시 공유 가능 환경을 열므로 Studio STA에서 직접 환경과 컨트롤러를 만든다. 기존 프로필을 `ExclusiveUserDataFolderAccess=true`로 열며 공유로 재시도하지 않는다. 웹 메시지·호스트 객체·개발자 도구·브라우저 단축키 차단과 origin 제한은 그대로다.
- 활성 창의 Ctrl+Shift+R은 컨트롤러 AcceleratorKeyPressed와 폼에서 소비한다. 키 반복은 무시하고 이벤트 반환 후 처리한다. 설정 → 정보는 내장 창의 User-Agent 표식 `SSDStudioDesktop`이 있을 때만 같은 origin의 `/_studio/display-recovery` 새 창 요청을 제공한다. 네이티브는 사용자 동작인 Studio 요청만 받아 복구 버튼, 이 창의 자동 복구 스위치와 최근 결과를 표시한다. 서버 API나 JS 브리지는 추가하지 않는다.
- 수동 요청은 재출력 후에도 실제 표시를 판정할 수 없어 GPU 교체를 시도한다. 독점 환경의 프로필, BrowserProcessId와 GetProcessInfos의 유일한 Browser/Gpu, 현재 호스트 → 브라우저 → GPU의 부모·생성 시각과 실행 경로를 대조한다. 열린 핸들을 유지하고 종료 직전에 재검증한다. 불명확하거나 이미 교체 중이면 종료하지 않는다. WebView2가 GPU를 재생성하는 동안 페이지, 실행과 연결을 직접 조작하지 않는다.
- ProcessFailed의 RenderProcessUnresponsive는 활성·표시 상태에서 5초 간격 세 번 연속 비동기 응답 실패 시에만 재출력을 시도한다. 비활성·잠금·최소화·대화상자·탐색·긴 타이머 공백에는 감지를 초기화한다. 자동 시도는 한 번에 하나, 60초 간격, 10분에 최대 두 번이다. GpuProcessExited는 자체 재생성을 기다린다. 자동으로 프로세스를 종료하지 않는다. RenderProcessExited에는 사용자 선택으로 Reload, BrowserProcessExited에는 선택 후 새 일회용 인증 주소로 컨트롤러 재생성이 필요하다.
- ExecuteScriptAsync는 렌더러 응답, requestAnimationFrame은 프레임 콜백 진행만 확인한다. GPU 교체 뒤에는 PID 변경과 새 프레임을 따로 확인한다. 둘 다 모니터까지의 합성을 증명하지 못한다. CapturePreview도 데스크톱의 실제 출력 확인 수단이 아니며 정적 화면 비교·상시 캡처는 하지 않는다. 자동 성공은 확인된 응답 범위만 표시한다. 실패 시 네이티브 창에서 재시도·화면 새로고침·취소를 선택한다. 새로고침은 초안과 미저장 편집을 잃을 수 있고, 현재 AgentChat은 Codex만 재연결을 요청한다(마지막 구독 해제 뒤 30초 유예, agent-loom 18장). 다른 Run은 연결 해제로 취소될 수 있다.
- 서버 종료 요청(업데이트 포함)부터 복구를 중지한다. studio.log에는 장애와 복구 시점의 버전·상태·소요 시간·프로세스 종류와 PID·메모리 통계만 남기며 URL, 명령줄, 페이지 내용이나 예외 본문을 기록하지 않는다.
- Microsoft [프로세스 모델](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/process-model) · [장애 이벤트](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/process-related-events) · [환경 독점](https://learn.microsoft.com/en-us/microsoft-edge/webview2/reference/win32/icorewebview2environmentoptions2)

### 10.1 업데이트

- Windows ZIP 내장 창은 버전·경로와 무관하게 프로세스와 창에 같은 AppUserModelID(`GanghyunLee.SSDStudio`)를 사용한다. 창을 표시하기 전에 작업 표시줄 재실행 대상으로 현재 GUI 실행 파일과 런처가 정규화한 인수만 지정한다. 창 제목에는 버전을 유지한다. 기존 고정 항목을 직접 편집하지 않는다.
- 최초 실행 경로 외에도 같은 데이터 디렉터리의 검증 기록에 등록된 중간 버전에서 시작하면 더 새로운 활성 버전을 검증한 뒤 실행한다. 별도로 압축을 푼 복사본과 새 버전 시험 실행에는 이 규칙을 적용하지 않는다.

- 화면을 열면 인증된 `GET /api/studio/updates`로 `GanghyunLee/ssd-studio`의 GitHub 최신 정식 Release를 확인한다. 더 높은 버전이면 상단에 알리고 설정 → 정보에서 다시 확인할 수 있다. 버전은 정수 세 부분을 비교하고 초기 배포 태그 `v0.01`은 `0.0.1`로 취급한다. 조회 실패는 정보 화면에 표시한다.
- 공개 조회는 먼저 같은 네트워크 설정으로 GitHub 웹의 `releases/latest` 리다이렉트를 읽는다. 해당 저장소의 HTTPS 태그 경로와 버전을 검증한다. 설치 버전이 최신이면 웹 조회로 끝내고, 더 새 버전이 있거나 웹 조회가 실패하면 API에서 릴리스 정보와 ZIP 메타데이터를 읽는다. 웹에서 새 버전을 확인했는데 API 요청이 실패하거나 Windows ZIP 정보가 없으면 같은 태그의 GitHub 공개 배포 파일 목록(`expanded_assets`)을 확인한다. 조회와 준비 모두 같은 절차를 사용한다. 정해진 저장소·태그 경로의 파일명과 같은 항목의 SHA-256을 확인해야 공개 다운로드를 허용한다. 공개 태그가 API 결과와 일치하고 API가 SHA-256을 제공하면 다운로드는 GitHub 공개 URL을 사용해 추가 API 요청을 줄인다. 공개 요청에는 토큰을 보내지 않는다. 토큰을 설정한 비공개 경로는 API를 사용한다.
- API 조회가 사용량 제한을 받으면 `Retry-After` 또는 한도 초기화 시간까지 같은 Studio 프로세스에서 API 조회를 멈춘다. 둘 다 없으면 1분 후 다시 시도할 수 있다. 웹에서도 버전을 확인할 수 없으면 `update_rate_limited`를 표시한다. 그 외 HTTP 403은 `update_release_forbidden`이다. 조회 실패 시 정보 화면에 GitHub 릴리스 페이지 링크를 표시한다.
- 응답은 `{current_version, update}`다. `update`는 새 버전이 없으면 null, 있으면 `{version, release_url, asset_name, can_prepare, notice?}`다. 공개 목록을 사용한 경우 `notice`로 API 실패 사유와 대체 조회 결과를 표시하고, 요청 한도가 걸리면 서버 현지 시각으로 API 재시도 가능 시간을 알린다. 두 경로 모두 파일 정보를 얻지 못하면 수동 다운로드 링크를 유지한다. `asset_name`에는 Windows x64 ZIP 이름 또는 null이 들어간다. `win-x64.zip`과 이 장의 빌드 스크립트가 만드는 이름을 인식한다.
- Windows의 인증된 `POST /api/studio/updates/prepare`는 `{version}`을 받아 현재 Release를 다시 확인한 뒤 해당 ZIP을 준비한다. API로 찾은 파일은 메타데이터의 크기와 제공된 SHA-256을 검증한다. 공개 목록으로 찾은 파일은 정확한 바이트 수가 없어 다운로드 크기를 1 GiB로 제한하고 SHA-256 일치를 필수로 한다. 공개 목록에서는 자산 ID 대신 SHA-256에서 유도한 별도의 숫자 키를 쓴다. 두 경로 모두 예상 배포 구조와 안전한 경로를 검사한 후 데이터 디렉터리의 `updates/<버전>-<릴리스 자산 ID>/SSDStudio/`에 완성된 폴더와 검증 기록을 함께 게시한다. 응답은 수동 실행에 사용할 `{executable}`이다. 검증 기록이 없는 기존 폴더를 재사용할 때는 릴리스 ZIP으로 내용을 다시 확인한다.
- 인증된 `GET /api/studio/updates/local`은 GitHub 연결 없이 준비된 상위 버전과 자동 재시작 지원 여부, 마지막 재시작 실패 원인과 로그 경로를 돌려준다. **설정 → 정보 → 업데이트**에서 준비된 버전에 **업데이트 후 재시작**을 제공한다. 자동 재시작을 사용할 수 없거나 실패하면 표시된 경로에서 같은 데이터 디렉터리로 수동 실행할 수 있다.
- 인증된 `POST /api/studio/updates/apply`는 `{version, confirm_stop}`만 받는다. 서버가 데이터 디렉터리의 검증 기록으로 준비된 상위 릴리스를 고른다. 인계 직전까지 실행 중인 터미널과 에이전트 Run(재연결 대기 중인 Run 포함)을 확인하고, 종료에 동의하지 않았으면 `409 update_work_active`를 돌려준다. 인계 중 요청은 중복 실행되지 않는다. Windows ZIP 런처로 실행한 Studio에서 지원한다.
- 별도 런처 프로세스가 데이터 디렉터리의 시작 잠금을 잡고 기존 Studio를 기다린다. 요청 응답 뒤 기존 서버가 정상 종료 경로로 들어간다. Agent Hub, 터미널과 서비스 정리가 성공하고 기존 프로세스가 끝난 뒤에만 새 버전을 시작한다. 런처는 정규화된 절대 `--data-dir`, 포트 지정과 창 모드를 전달한다. 새 Studio가 자체 세션을 발급하며 인계 인수와 로그에 세션 토큰이나 자격 증명을 넣지 않는다.
- 새 프로세스가 서버 시작을 완료하고, 내장 창 모드라면 WebView2 탐색도 성공하면 해당 릴리스를 데이터 디렉터리의 활성 버전으로 원자적으로 기록한다. 기존 실행 파일을 같은 데이터 디렉터리로 열면 기록된 활성 버전이 해당 실행 파일보다 새로울 때 연결한다. 같은 경로의 실행 파일을 수동으로 교체해 활성 기록과 버전이 같거나 더 새로워지면 그 실행 파일에서 서버를 시작한다. 이전 버전 파일도 보관한다.
- 기존 Studio의 종료 실패나 시간 초과 시 새 버전을 시작하지 않는다. 새 버전의 실행 오류나 준비 시간 초과 시 활성 버전 기록을 유지하고 이전 exe를 같은 옵션으로 시작한다. 원인과 로그 경로는 Windows 대화 상자와 다음 Studio 정보 화면에 표시한다.
- 확인과 다운로드는 SSD Studio 서버에서 agent-loom의 `create_http_client`를 사용한다. agent-loom 기본 경로의 `network.json`을 요청마다 읽고, 파일이 없으면 시스템 프록시와 시스템 CA를 사용한다. 저장된 수동 프록시, 프록시 제외 목록, PEM CA 설정도 같은 정책을 따른다. Studio 시작 시 `SSD_STUDIO_GITHUB_TOKEN`을 환경에서 읽어 제거하고 비공개 저장소 확인에 필요한 GitHub API 요청에 사용한다.

## 11. Studio 전환

AppShell의 상단 탭은 Dev Studio(초기값), SSD Studio, Git Studio, DB Studio, Excel Studio 순서다.
각 탭 이름 앞에는 코드·드라이브·브랜치·데이터베이스·스프레드시트 아이콘을 표시하고 선택한 탭의 아이콘을 강조한다. 창 너비가 1100px 이하면 공통 접미사 Studio를, 900px 이하면 아이콘도 생략한다. 접근성 이름은 유지한다.
프로젝트·Workspace 선택, 패널 너비와 접힘, 설정은 공유한다. 기본 너비는 창 너비에 따라 왼쪽 프로젝트 16%(200~290px), 오른쪽 패널 29%(300~535px)로 조절한다. 앱을 열면 이전 배치에 상관없이 두 패널을 기본 너비로 펼친다. 패널을 조절하거나 접은 상태는 현재 창에서만 유지한다. 기본 배치는 좁은 창에서 중앙 작업 영역 360px을 확보할 수 있도록 줄어들며, 창을 넓히면 기본 너비로 돌아온다. Dev와 SSD는 셸과 편집기·파일 탭·검토를 공유한다.
대화는 Studio별로 유지한다. 숨은 화면은 포커스를 받지 않고 전환만으로 실행을 취소하지 않는다.
웹 주소를 여는 Edge 새 창은 Windows의 Dev 전용이다.
SSD 전용 버튼과 터미널 환경은 SSD에서만 표시한다. DB와 Excel 작업에는 SSD 셸이나 파일 도구를 연결하지 않는다.

Dev와 SSD는 중앙 전체에 터미널을 표시하고 오른쪽에서 에이전트 대화를 연다. 편집기·변경분·계획 크게 보기는 중앙의 터미널 자리에 열린다.

네 Studio의 에이전트는 공통 헤더, 대화 패널과 입력창의 모델 설정을 사용한다.
DB와 Excel은 작업 대상을 선택하면 SSD와 같은 우선순위로 사용 가능한 Provider를 고른다.
사용자가 고른 Provider를 우선하고, 처음에는 Codex를 우선한 뒤 목록 순서를 따른다.
모델과 Provider는 대화 입력창의 모델 설정에서 고르며 Provider를 바꿀 때 열린 팝업과
선택한 탭 또는 행의 초점을 이어 간다. 직접 조회는 중앙 작업 화면에서 수행한다.

설정 → 일반의 **마우스 제스처**는 기본으로 켜져 있고 브라우저의 `ssd-studio.preferences`에
`mouseGestures`로 저장한다. 켜면 네 Studio의 에이전트 영역에서 마우스 오른쪽 버튼을 누른 채
아래로 곧게 그어 놓으면 현재 대화의 최신 메시지로 이동하고, 아래로 그은 뒤 오른쪽으로
꺾어(ㄴ) 놓으면 현재 패널의 **새 대화**(`/clear`)가 실행된다.
대화 기록이 있는 Dev·SSD Studio에서는 왼쪽으로 그으면 이전(더 오래된) 대화로,
오른쪽으로 그으면 다음(더 최근) 대화로 이동한다. 현재 Workspace와 제공자의 대화 기록 순서를
따른다. 아직 기록에 없는 초안과 작업은 기록보다 앞에 두며 빈 새 대화에서는 왼쪽으로 가장 최근 대화를 연다.
목록 끝에서는 멈춘다. 대화 기록에서 선택할 때와 같이 기존 패널과 실행 중인 작업을 유지한다.
제공자를 사용할 수 없으면 실행 중이거나 응답 대기 중인 대화만 이동 대상으로 삼는다.
각 패널이 목록을 요청할 때 `onSessionListStart`에서 응답 처리 함수를 받는다. 사이드바는
Workspace·제공자별로 마지막에 반영한 요청이나 삭제보다 앞서 시작한 목록 응답을 무시한다.
기록에 없는 패널은 처음 열린 순서로 이동한다. 캐시에서 빠졌다 돌아와도 순서가 바뀌지 않는다.
`ChatPanel.onImageDraftChange`로 이미지 첨부 여부를 받아 이미지만 있는 초안도 이동 대상에 넣고 첨부가 있는 동안 해당 패널을 캐시에서 제거하지 않는다.
일반 우클릭은 기존 메뉴를 유지한다. Esc를 누르거나 패널을 벗어나면 취소된다.

### Git Studio

`services/git_studio.py`는 저장소 경계를 확인하고 Git을 실행한다. 출력 해석은 `services/git_parsing.py`, API에 전달하는 모델은 `services/git_models.py`에 둔다. 서브모듈 경계를 검증할 때는 충돌 중인 인덱스 항목도 포함하고, 체크아웃 대상은 stage 0 항목에서만 찾는다.

기존 프로젝트·Worktree 선택에 연결한다. 중앙에 저장소 경로와 원격 작업, 커밋 그래프와 파일별 diff,
태그·stash·서브모듈을 표시한다. 이력의 로컬 브랜치 이름에서 전환을 확인할 수 있다.
오른쪽은 변경 파일·커밋과 브랜치 목록으로 나누며 높이를 조절할 수 있다. 브랜치 목록은
이력에 표시되지 않은 브랜치도 검색하며, 이름을 선택하면 커밋을 열고 전환·추적은 별도로 확인한다.
상단의 현재 브랜치를 누르면 브랜치 검색으로 이동한다. 에이전트는 연결하지 않는다.
커밋 메시지 초안은 같은 Workspace 안에서 저장소 경로와 브랜치별로 유지한다. 입력 폼만 초안을 구독하며 커밋·수정 성공 시 해당 초안을 지운다. 변경 파일과 서브모듈 탭은 같은 상태에서 계산한 경로별 스테이징·모듈 정보를 공유한다.
Dev·SSD의 9.7 검토는 유지한다. 하위 폴더를 등록했어도 Git 작업 범위는 해당 Worktree 전체다.

브라우저 인증 전용 `/api/studio/projects/{project_id}/workspaces/{workspace_id}/git` 아래에 다음을 둔다.
ProjectService.review_workspace로 확인한 루트부터 각 단계에서 인덱스의 gitlink와 실제 저장소 루트를
검증한다. `repo`는 단계별 상대 경로 배열이고 빈 배열이면 최상위다. 링크·정션 경유를 거부한다.

- GET /repositories는 선택한 Worktree 루트부터 인덱스의 gitlink를 따라 최대 24단계까지 읽고
  부모 우선 순서로 저장소 요약 배열을 반환한다. 각 항목은 repo, head, branch, upstream, ahead, behind,
  staged, working, untracked, conflicts, index(부모에 기록된 커밋), initialized, error를 포함한다.
  파일 수는 각 저장소 자체에서 계산하며 하위 모듈의 같은 변경을 부모마다 중복 집계하지 않는다.
  미초기화·오류 경로는 표시하고 해당 하위 탐색만 멈춘다. 자동 초기화, Fetch, 프로젝트 등록은 하지 않는다.
  Git Studio에 처음 진입할 때 전체 현황과 선택한 저장소의 /status를 병렬로 읽는다.
  전체 현황에서 초기화가 끝나고 오류가 없는 다른 저장소의 /status를 백그라운드에서 먼저 읽고
  이어서 기본 커밋의 diff를 준비한다. 백그라운드 조회는 동시에 두 개까지 진행하며 사용자가 탭을
  선택하면 진행 중인 같은 요청을 공유하거나 대기열을 거치지 않고 조회한다. 사전 조회 실패는
  현재 탭에 표시하지 않고 해당 탭을 열 때 재시도한다. 메모리 예산을 넘으면 사전 조회를 중단한다.
  같은 Workspace에서는 메뉴·Studio 전환과 창 포커스 복귀 시 다시 조회하지 않는다. 최근 저장소의
  상세 상태와 diff는 메모리에 한정해 보관하며 저장소 경로와 조회 범위 또는 버전·비교 대상을 구분한다.
  새로 고침과 Git 작업 종료 시(실패 포함) 캐시를 무효화하고 전체 현황과 현재 저장소를 다시 읽는다.
  외부 변경은 수동으로 새로 고친다. Workspace 변경 시 캐시를 폐기한다.
  원격 차이는 마지막으로 가져온 추적 참조 기준이다.
- POST /status는 {repo, limit}에 대해 루트, HEAD·추적 정보, 변경 파일과 인덱스 상태, refs, remotes, stash,
  서브모듈의 기록된 커밋과 체크아웃·수정 상태, 진행 중 작업, 최신 커밋 목록 및 변경 확인용 version을 반환한다.
  upstream_remote와 upstream_branch는 추적 원격명과 원격 브랜치명을 분리해 제공한다.
  remote_urls 및 Git 진단 메시지에서 URL 인증 정보·쿼리·프래그먼트를 가린다. URL 변경도 version에 반영한다.
  충돌 파일의 deleted_side는 삭제한 쪽(ours, theirs, 양쪽은 both)을 나타내며 해당 쪽 선택 시 삭제를 스테이징한다.
- POST /diff는 {repo, kind, path?, oid?}로 작업 파일, 스테이징, 커밋(병합은 첫 부모 기준), stash를 조회한다.
  외부 diff와 textconv를 끄며 파일 목록과 패치 텍스트를 반환한다. 일반 수정 파일은
  부분 스테이징 가능한 변경 구간별 식별자(hunks)를 함께 반환한다. 서버가 같은 diff를 다시 계산해
  식별자가 일치하는 구간만 인덱스에 적용하거나 해제한다. 클라이언트 패치를 직접 적용하지 않는다.
  이력의 병합 미리보기는 kind=merge, base=현재 HEAD, oid=선택한 커밋을 받는다.
  path를 생략하면 현재 HEAD에 없는 대상 쪽 커밋(최대 31개)의 짧은 OID와 제목을 message로, 공통 조상부터 대상까지의 변경 파일을 files로 반환한다.
  path를 지정하면 같은 비교에서 해당 파일의 patch를 반환한다. 실제 병합 결과와 충돌 여부는 병합 명령이 결정한다.
- POST /action은 {repo, version, action, target?, value?}로 명시된 작업 하나를 실행하고 {output}을 반환한다.
  저장소 생성과 빈 폴더로 복제는 Git이 없는 Workspace 루트에 한한다. 나머지는 최신 상태를 재확인한다.
  파일 및 구간 스테이징·해제, 파일 복원, 커밋, 브랜치·태그, 병합·rebase·충돌 해결, cherry-pick·revert·reset, stash, 원격 등록·URL 변경·제거·fetch·
  pull(ff-only)·push, 서브모듈 추가·동기화·재귀 초기화와 갱신을 지원한다. 서브모듈 비교에는
  커밋 로그를 표시하며 stage-modules로 HEAD가 달라진 모듈의 포인터만 일괄 스테이징할 수 있다.
  Push는 하위 저장소로 전파하지 않는다. 재귀 갱신은 한 단계씩 실행하고 새로 체크아웃된 모듈의
  경계와 Git 디렉터리를 하위 작업 전에 다시 검증한다. 강제 push나 강제 체크아웃은 없다.
  브랜치 전환과 병합에서는 무시된 로컬 파일을 보호한다. 일괄 스테이징은 미등록 중첩 저장소를 거부한다.
  이력의 커밋에서 병합하면 미리보기에서 확인한 전체 커밋 OID를 target으로 사용한다. 브랜치 목록과 태그 탭에서는 선택한 참조를 target으로 사용하고 확인된 원본 객체 OID를 Git에 전달한다. 주석 태그는 태그 객체를 유지한다.
  병합과 리셋은 해당 Worktree의 Git 인덱스 잠금을 먼저 얻고 상태를 재확인한다. Git 명령에는 별도 인덱스를 제공하고
  작업이 끝나면 결과 인덱스를 교체한다. 같은 Worktree에서 Git 인덱스 잠금을 사용하는 브랜치 전환은 작업이 끝날 때까지 거부된다.
  병합의 Git 참조 트랜잭션 훅은 ORIG_HEAD 및 수신 브랜치 갱신에서 확인한 브랜치와 OID를 검사한다. 기존 저장소 훅도 실행한다.
  병합 결과를 반영하지 못하면 결과 인덱스를 먼저 보존한 뒤 해당 병합이 기록한 OID를 기대값으로 참조를 복구한다. 작업 파일은 보존한다.
  아직 커밋이 없는 브랜치의 첫 병합은 수신 참조가 비어 있을 때만 준비되는 트랜잭션에서 체크아웃과 인덱스 반영을 수행한다.
  Reset은 이력에서 선택한 커밋의 전체 OID를 target에, soft·mixed·hard 중 하나를 value에 받는다.
  기존 HEAD가 있고 진행 중 작업과 미해결 충돌이 없을 때 현재 브랜치 또는 분리된 HEAD를 이동한다.
  Soft는 인덱스와 작업 파일을 유지하고, mixed는 인덱스도 대상 커밋으로 맞춘다. Hard는 작업 파일까지 맞추며,
  미추적 파일(무시된 파일 포함)이나 기존 서브모듈 경로와 충돌하면 거부하고 서브모듈 내부로 재귀 실행하지 않는다.
  Hard는 현재 추적 파일의 스냅샷을 임시 Git 메타데이터에 연결한 후 일반 체크아웃의 경로 보호를 적용한다.
  리셋은 대상 HEAD의 Git 참조 트랜잭션을 먼저 준비한 뒤 필요한 인덱스와 작업 폴더 갱신이 성공하면 커밋한다.
  Hard는 체크아웃 전에 변경할 추적 파일의 원본 바이트와 원래 인덱스를 Git 메타데이터 아래에 보존한다.
  체크아웃 또는 참조 갱신 실패 시 현재 작업 파일을 유지하고 기존 추적 파일의 로컬 복구 참조와 백업 위치를 반환한다.
  참조 갱신 커밋을 보내기 전에 실패하면 인덱스를 원복한다. 커밋을 보냈지만 Git의 완료 응답을 받지 못하거나 인덱스 원복에 실패하면 원래 인덱스의 복구 경로를 반환한다.
  확인 창에 현재 브랜치 또는 HEAD, 대상 커밋과 선택한 방식의 영향을 표시한다.
  Pull은 요청별 임시 ref로 가져온 커밋을 사용하고 작업 후 임시 ref를 정리한다. 첫 커밋 전에는 작업 폴더가 깨끗해야 한다.
  stash 적용·해제·삭제는 target에 OID, value에 목록 위치(0부터)를 전달한다. OID가 유일하면 위치를 생략할 수 있다.
  작업 폴더에서 변경된 일반 파일(미추적 포함)과 assume-unchanged 파일은 내용 해시까지 version에 포함하고 전체 해시 후 식별자와 변경 시각을 재확인한다.
  이 검사는 합계 8 GiB까지이며 스레드 큐 대기를 포함한 15초 기한을 공유한다. 각 경로 검사, 파일 열기,
  메타데이터 조회, 해시 블록 읽기 전에 기한을 확인한다. 기한이 지나면 응답 대기를 중단한다.
  이미 시작한 경로 검사(상위 경로 확인 포함)나 운영체제 호출, 자원 정리는 이후 완료될 수 있다. 일괄 스테이징과 stash 직전에
  미추적 파일 목록을 다시 확인하며 이후 외부 편집을 잠그지 않는다. 제한 시간 적용 명령은 Windows에서
  ProcessTree의 require_job 옵션으로 Job 할당 실패 시 자식을 재개하지 않고 중단한다.
  변경 명령은 직렬화하고 작업 후 상태를 다시 조회한다. 삭제·덮어쓰기와 원격 변경은 대상과 영향을 확인받는다.
  ProjectService의 환경 격리와 실행 시간·출력 제한을 적용한다. Git 인증은 호스트의 설정을 쓴다.

### 11.0 Excel·DB 공통 데이터 계획

14~24B Local LLM을 설계 기준으로 삼고 7~8B는 기본 호환, 27~32B는 복합 작업 권장 대상으로 본다.
모델 크기로 성공률을 보장하지 않는다. 도구 호출, 한국어 이해, 구조화 출력과 문맥 길이는 별도 평가한다.
합성 데이터용 `benchmarks/planner_eval.py`는 기본적으로 오프라인 재생만 한다. 명시적 Local 평가에서는
부모 도구 호출과 연결된 자식 세션의 도구 호출을 나눠 기록한다. 자식 기록이 없으면 합계를 미상으로 둔다.
제공자가 보고한 부모 토큰 사용량과 자식 대기를 포함한 경과 시간을 구분한다.
서버 서비스는 모델·UI와 독립적으로 계획을 검증한다. 각 Studio는 고정된 단일 도구를 사용하며
선택 인자는 생략하도록 스키마에서 제목·기본값·null 대안을 줄인다. 실제 입력은 엄격하게 검사한다.
JSON·필드 오류와 반복 호출 제어는 agent-loom에 맡기고 서비스 오류는 코드와 짧은 안내,
필요하면 허용 범위의 이름 후보만 전달한다. 조건을 삭제하거나 위험한 작업을 자동 재시도하지 않는다.

- query는 columns(명시할 때 1~64개), conditions(AND), any_of(AND 배열들의 OR)를 사용한다.
  두 조건 묶음 사이는 AND이며 합계 12개 이하다. 조건은 column, op(eq/ne/gt/gte/lt/lte/contains),
  value다. 문자열·숫자를 구분하고 DB 날짜는 날짜형 메타데이터와 YYYY-MM-DD를 모두 확인한다.
  DB 조건의 JSON 정수는 그대로 사용한다. DB 계획 도구에 도착한 소수는 원문을 Decimal로 읽어
  float를 거쳐 다른 십진값이 되면 거부한다. 부동소수점으로 받은 값은 정수부나 유효 숫자가 15자리를
  넘으면 거부한다. 정밀 소수는 사용자가 SQL 편집기의 숫자 파라미터에 직접 입력한다.
  Excel의 빈 셀과 빈 문자열은 eq/ne 빈 값 비교에서 같고 정렬 시 마지막에 두며 숫자 집계에서 제외한다.
  aggregate(count/sum/avg/min/max)는 columns 대신 쓰며 count 외에는 숫자 measure가 필요하다.
  group_by는 단일 열이다. order_by는 원본 열, 집계 시 생략하면 집계값을 정렬한다.
  order는 asc(정렬 키 지정 시 기본값) 또는 desc다. limit은 1~1000개 결과를 정렬 후 제한한다.
  검색과 실행을 구분한다. 후보는 정확 일치를 우선하며 유사한 이름을 자동 대입하지 않는다.
- Excel은 열 이름 대신 기존 주소 표현도 허용한다. 정렬은 출력 열 또는 집계값·그룹 열 기준이고
  복수 시트는 결합 후 적용한다. 차트도 같은 규칙을 사용한다. 빈 값은 마지막, 동점은 입력 순서다.
  전체 정렬은 200만 셀과 텍스트 1,600만 자까지, limit 정렬은 가장 긴 N개 행 기준 같은 문자 한도를 둔다.
  읽기 전용 columns/query/차트 미리보기에서
  적용 시트가 하나 또는 이전 표이면 sheet를 생략할 수 있다. 문서 변경 대상은 생략할 수 없다.
  columns에 sheets를 주면 지정한 시트 모두에서 유일한 공통 이름만 반환한다. columns와 sheets의
  terms(1~12개, 각 1~128자)는 허용된 이름을 검색한다. offset과 next_offset은 모델 요약(최대 100개)용이다.
  검색 결과를 후속 조회나 범위 재지정으로 권한을 넓히는 데 쓸 수 없다.
- Local 도구 호출 가능 환경에서만 같은 단일 도구의 review 작업(instruction 한 개)으로
  독립적인 메타데이터 조사·검토를 같은 모델의 별도 컨텍스트에 위임할 수 있다. 일반 조회는 직접 처리한다.
  자식은 실행 시 고정한 범위의 메타데이터 전용 도구만 사용한다. 결과 행·문서 변경·SQL 초안·다른 모델·
  재위임·셸·파일·웹을 허용하지 않는다. 부모가 짧은 검토 결과를 참고하고 최종 계획은 똑같이 검증한다.
  ExcelService.invalidate_auto(session_id)는 review도 다른 탐색처럼 앞선 자동 변경 권한을 취소한다.
  review 안내는 Local의 도구 설명에만 포함한다. agent-loom의 Tool.timeout_for는 이 작업에만
  별도 도구 타이머를 두지 않는다. 부모·자식 Run 제한과 자식 메타데이터 도구별 시간 제한은 유지한다.
  Loop 런타임은 같은 실행의 이전 단계에서 쓴 호출 ID를 재사용하면 새 ID로 기록한다.
  한 응답 안의 중복은 거절한다. UI는 기존처럼 같은 ID의 재전송을 무시한다.
  일반 Studio의 위임 지침은 위임 기능이 실제 제공되는 범위에서 독립 조사와 검증을 우선 위임한다.

### 11.1 Excel Studio 계약

`services/excel_query.py`는 ExcelPlan 검증과 메모리의 행에 대한 조건 검사·열 선택·집계·정렬을 담당한다.
`services/excel.py`는 기존 ExcelPlan·Condition·HeaderRow 가져오기 경로를 유지하고,
STA 작업자에서 통합 문서와 적용 범위 확인, 결과 캐시, 변경 및 되돌리기를 관리한다.
조회 계산 모듈은 COM이나 ExcelService에 의존하지 않는다.

Windows 데스크톱 Excel 2016/2019/2021/2024(LTSC 포함) 및 Microsoft 365는 한 COM
어댑터를 쓴다. Windows에서 pywin32로 이미 실행 중인 Excel만 연결한다. 전용 STA 작업자
하나가 COM 객체를 소유하며 열린 통합 문서의 객체 동일성과 불투명 id를 매핑한다.
파일명·경로·활성 창으로 재결합하지 않는다. 닫히거나 교체되면 실패한다. 새로 열기·저장·
종료·매크로·임의 수식은 제공하지 않는다.

Excel 자동화와 Studio 데이터 반출은 기본 허용이다. Excel 탭에서 사용자가 **열린 문서 찾기**를
눌렀을 때 통합 문서 목록을 조회한다. 서버 시작 환경에 `SSD_STUDIO_EXCEL_AUTOMATION`,
`SSD_STUDIO_EXCEL_EXPORT`를 지정하면 해당 권한은 값이 정확히 `1`일 때만 허용한다.
두 권한 중 하나라도 차단되면 문서 목록을 포함한 Excel API와 Excel 에이전트 요청을 거절한다.
목록도 문서명을 가져오므로 자동화와 반출이 허용된 문서만 열린 환경에서 사용한다. DRM 적용 여부는
운영 환경에서 확인한다. 기본적으로 모델은 프롬프트 및 시트명·헤더·결과 건수 등
메타데이터만 받는다. §11.8의 결과 값 공유를 명시적으로 켜면 제한된 결과 행도 전달한다.
메타데이터와 셀 값 모두 해당 제공자로의 전달이 승인된 범위에서만 사용한다.

인증된 /api/studio/excel 아래 GET /books → [{id,name}], POST /insert
{book_id,result_id} → {inserted:true,undo:UndoInfo}. 모델에는 선택된 통합 문서 안의 시트·열 탐색,
조회·필터 적용/해제·차트 계획만 제공한다. 서비스는 §11.8에 따라 헤더와 원본 열 주소를
확인하고 조건(비교, 포함), 집계(count/sum/avg/min/max), 막대/선 유형을 검증·실행한다.
결과 {id,book_id,sheet,columns,rows,total,chart}에서 chart는 null 또는 "bar"/"line"이며
차트 데이터는 두 열(범주와 값)이다. 삽입은 사용자가 현재 미리보기 id로 요청한 경우에만
원래 통합 문서·시트에 수행한다. 결과 캐시는 메모리에서 개수를 제한한다.

내부 services/excel_com.py의 ExcelCom은 같은 작업자에서 동기적으로 books() → list[dict[str,str]]
(id,name), sheets(book_id) → list[str], read(book_id,sheet,*,header_row=None,selection=None,restricted=False,cancelled=None) → ExcelGrid,
filter(book_id,sheet,criteria: dict[int,str]) (1부터 시작하는 상대 열 번호에서 Excel 기준
문자열로의 매핑, 빈 매핑이면 해제), insert(book_id,sheet,kind,labels,values),
close()를 제공한다. 실제 버전과 DRM 환경은 별도 검증하고 개발 검증은 모의 COM만 사용한다.

headers(book_id,sheet,*,header_row=None,header_index=None,selection=None) → ExcelLayout은 열 탐색에 필요한 행만 읽는다.
COM은 큰 범위를 한 번에 최대 10만 셀씩 나눠 읽으며 전체 셀 수를 제한하지 않는다.
ExcelResults 컴포넌트는 result, onInsert, inserting, inserted, undone, disabled, loadPage를
받아 표·차트·Markdown 문서 보기와 명시적 삽입 버튼을 제공한다.

### 11.2 Excel 에이전트와 결과 전송

문서와 Workspace를 선택하면 오른쪽에 대화 입력창을 표시한다. 왼쪽 **Excel 탐색기**은 에이전트의 Provider 선택과 독립적으로 동작한다. Excel 전용 대화는
통합 문서에 연결되며 SSD의 터미널 및 Workspace 변경 도구와 분리된다.

/agent와 분리한 /excel-agent/{workspace_id}/{provider_id}/api는 같은 인증·AgentDispatcher·
AgentHub 수명 관리와 chat-ui를 쓴다. 세션은 메모리에만 둔다. Codex는 격리된 동적 도구를
지원하는 CLI에서만 사용한다. Local LLM과 OpenAI 호환은 웹·대화형 도구를 끈다.
Excel과 DB는 §11.7의 격리 프로필을 사용한다. 실행 시작 시
client_context.excel_book_id를 고정한다. 모델에는 이 값을 인자로 받지 않는 읽기 전용
excel_plan 도구만 준다. action은 sheets, columns, query, filter, clear_filter, chart 및 §11.0의 Local review다.
대형 시트의 조회와 STA 대기를 고려해 ExcelTool.timeout은 호출당 300초다. 다른 도구와
전체 Run의 제한은 바꾸지 않는다. 취소 시 이미 실행 중인 COM 호출을 강제로 끊지 않는다.
다음 COM 블록을 읽기 전, 이전 결과나 임시 표의 압축 블록을 풀기 전과 결과 보관 전에
중단을 확인한다. TableRows.read의 선택 인자 cancelled로 같은 취소 이벤트를 전달한다.
지연·취소 로그에는 작업 종류와
경과 시간만 남긴다.
tool_call_completed.content의 JSON에 result_id와 요약만 넣는다. Studio는 인증된
GET /api/studio/excel/results/{result_id}로 해당 표를 가져온다. 데이터 표는 offset(0부터 시작,
기본 0), limit(선택, 1~500)을 받는다. ExcelResult의 total은 전체 결과 행 수, offset은
반환한 첫 행의 위치, page_size는 한 번에 가져올 수 있는 행 수다. 기본은 500행, 1만 셀,
텍스트 50만 자 범위에서 열 수와 가장 긴 행에 따라 조정한다. 차트와 메타데이터는
한 번에 전송하고 500행을 초과하는 열 목록은 화면에서 나눠 표시한다.
표는 기본 페이지 이동과 전체 연속 스크롤을 지원하며 보기 설정은 브라우저에
저장한다. 전체 보기에서도 필요한 구간만 전송한다. 표에서 드래그 또는 Shift+클릭으로
셀 범위를 선택하고 Ctrl+C 또는 버튼으로 복사한다. 전체 표 복사는 머리글과 모든 페이지를
포함한다. 탭 구분 텍스트에서 수식으로 해석될 수 있는 문자열을 보호한다.
query의 선택 인자 document_title은 결과의 같은 필드에 보존하고 문서 탭을 먼저 연다.
일반 조회도 문서로 전환할 수 있다. 클라이언트에서 결과와 조회 조건 설명(query_description)으로
Markdown 요약과 행별 상세 내역을 만들고 전체 문서를 복사할 수 있다. 셀 값은 서식과 구분한다.
복사 중에는 같은 결과 id·문서·오프셋·행 수를 확인하고 누락되거나 만료된 페이지가 있으면 중단한다.
Excel의 표·문서 탭에서 새로 복사하면 앞서 준비 중이던 복사를 취소한다. 이미 시작된
클립보드 쓰기가 있다면 완료를 기다린 뒤 최신 요청을 쓴다.
filter/clear_filter는
결과의 filter_action("filter" | "clear_filter" | null) 및 filter_description(string)으로
미리보기를 표시하고, 사용자가 POST /api/studio/excel/filter {book_id,result_id}로
확인하면 {applied:true,undo:UndoInfo}를 반환한다. 필터 적용 전 헤더를 다시 확인한다. 삽입·필터는
서버에 남은 해당 결과로만 한 번 실행한다.

### 11.3 승인 환경의 모델 없는 사전 확인

POST /api/studio/excel/inspect {book_id,sheet?,header_row?}는 시트를 생략하면 시트 목록, 지정하면
해당 시트의 열 목록을 ExcelResult로 반환한다. 이 경로는 모델을 호출하지 않는다.
두 정책은 목록과 동일하게 검사한다. DRM 환경에서 자동화와 헤더 반출 허용 여부를
모델 연동과 분리하여 확인하는 용도다.

### 11.4 변경 대상 확인

표시 중인 통합 문서·워크시트만 지원한다. 동일 이름 문서는 창 번호로 구분한다.
ExcelCom.sheet_identity(book_id,sheet)는 현재 시트의 IUnknown 참조를 반환한다. 필터·차트
미리보기는 이 참조를 STA에 보관하고, filter·insert의 keyword-only expected_sheet 인자로
전달한다. COM 어댑터는 변경할 객체의 동일성을 확인한다. 같은 이름으로 다시 만든 시트에는
변경을 적용하지 않는다.

### 11.5 결과 탭과 이전 표 참조

excel_plan의 sheets와 columns는 기본적으로 내부 탐색이다. 사용자가 시트 목록이나 열 이름·주소
매핑 자체를 요청할 때만 도구 입력에 show_metadata=true를 지정한다(기본 false).
도구는 두 작업의 요약에 show_metadata를 담는다. UI는 preview가 sheets 또는 columns이고
show_metadata가 true가 아니면 결과를 가져오지 않고 탐색 중 안내만 표시한다. 결과 탭과 이전 표
선택은 유지한다. 자동 승인 판단에는 내부 탐색도 포함한다. 탐색기의 열 목록은 대화 결과와 분리한다.

같은 Workspace·통합 문서·제공자의 대화에서 실행마다 최신 표시 결과를 별도 탭에 누적한다.
같은 run_id 안의 표시 결과는 해당 탭에서 최신 결과로 교체한다. 현재 탭의 표/차트/문서 보기,
적용 완료 여부를 독립적으로 유지하고 닫을 수 있다. 메모리에 최근 16개 탭까지 유지한다.
기본 입력은 적용한 통합 문서 범위다. 사용자가 선택한 표의 '이 표에서 이어서 조회'를 켜면
메시지 전송 시 client_context.excel_source_id에 그 결과 id를 고정한다. 탭을 바꾸면
참조를 해제한다. 모델은 id를 선택하거나 변경하지 못한다. 서버는 원래 통합 문서 id와
일치하는 캐시된 조회·필터·차트 결과의 전체 행과 결과 열을 새 입력으로 사용한다.
여러 페이지에 걸친 결과는 서버 메모리에 블록별로 압축한다. 페이지 조회와 후속 집계는
같은 결과를 사용하며 만료된 결과는 원본으로 대체하지 않는다.

ExcelResult.can_reference는 이전 표 입력 지원 여부다. 참조 중 sheets는 원래 시트명,
columns는 결과의 열 이름을 제공하며, query·chart는 이 표에만 적용된다.
참조 모드에서 필터 변경은 허용하지 않는다. 단일 원본 파생 차트는 그 시트에만 삽입한다. 복수 원본은 §11.10을 따른다. 서버는 표와 탐색용 메타데이터를 분리해 각각 최근 16개를 메모리에 둔다.
문서 변경을 실행한 결과도 읽기 전용으로 남긴다. Studio를 종료하면 모두 비운다.

### 11.6 Excel 문서 변경과 되돌리기

Excel 에이전트는 `prompts/excel.md`의 영문 시스템 프롬프트를 사용하고 사용자의 언어로 짧게 답한다. 모델은 excel_plan으로
조회와 미리보기만 요청한다. 저장·다른 이름으로 저장·문서 열기/닫기·실제 변경·되돌리기는
도구로 제공하지 않는다. Studio는 문서를 저장하거나 Excel의 저장 여부, 자동 저장, 경고
설정을 변경하지 않는다. 사용자가 Excel에서 직접 저장한다. 문서 변경과 되돌리기는 읽기
전용 또는 Excel AutoSaveOn이 켜져 있으면 거절한다. 해당 속성이 없는 구버전은 지원하되
판독 오류는 중단한다. 외부 이벤트 처리기나 DRM의 자체 저장은 통제할 수 없다.

기본 승인에서 모델이 필터 적용·해제나 차트 삽입을 제안하면 UI는 미리보기에서 해당 결과 하나에 대해
대상 문서·시트·동작과 저장 주의를 보여 주고 사용자 승인을 받는다. 대화에서의 허락이나
모델이 만든 인자로 승인할 수 없다. 모델이 접근할 수 없는
인증된 기존 /api/studio/excel/insert 및 /filter의 본문은 유지한다. 성공 시 기존 응답에
undo 필드를 더한다. 승인 창은 Studio UI가 제공하며 인증된 클라이언트의 변경 요청 자체를
승인으로 취급한다. GET /api/studio/excel/undo?book_id=... → {undo: UndoInfo | null},
POST /api/studio/excel/undo {book_id,undo_id} → {undo: UndoInfo | null}. UndoInfo는
{undo_id,book_id,sheet,action,result_id}이고 action은 filter, clear_filter, chart다.
통합 문서별 가장 최근 작업부터 역순으로 되돌린다. 서버의 STA 메모리에 전체 최대 16건을
결과 탭과 별도로 유지한다. 잘못된 문서·순서·중복 요청, 닫힘·시트 교체, 적용 뒤 충돌을
거부한다. 탭을 닫아도 선택한 통합 문서의 마지막 변경은 되돌릴 수 있다. 실행한 결과 id는
되돌린 뒤에도 재사용하지 않는다. 서버를 재시작하면 기록이 사라진다.

ExcelPort.filter와 insert는 변경 성공 시 STA 전용 복구 정보(object)를 반환한다.
ExcelPort.undo(book_id, sheet, change: object, *, expected_sheet: object) → None은
같은 통합 문서와 시트에서 적용 직후 상태를 대조해 자신이 삽입한 차트만 삭제하거나 이전
AutoFilter 범위와 조건을 복구한다. 안전하게 복원할 수 없는 필터는 변경 전에 거절한다.
Excel의 전역 Undo, 저장·재열기, 셀 덮어쓰기는 사용하지 않는다. 변경 도중 오류 시 가능한
범위에서 직전 상태 복원을 시도하고 실패하면 사용자가 Excel을 확인하도록 알린다.

### 11.7 Excel 변경 권한과 Claude 격리

Excel Studio의 Claude, Codex, Local LLM 대화에서만 **기본 승인**(초기값)과 **모두 허용**을
선택한다. OpenAI 호환은 기존 건별 승인을 유지한다. 선택은 UI 메모리에서 현재 Workspace,
제공자, 통합 문서, 대화 세션에 한정한다. 첫 메시지로 생성한 세션에는 선택이 이어진다.
새 대화, 세션 교체, 대상 변경, 화면 재로드 시 기본 승인으로 돌아간다. 변경 범위와
저장 제한을 알리고 실행 중 권한 선택을 잠근다. 모델의 권한 모드나 client_context로
허용할 수 없다. 이 선택은 Studio 인증을 거친 UI가 실행 완료 시 한 건을 승인하는 정책이다.

- 단일 읽기 전용 excel_plan은 변경을 직접 수행하지 않는다. ExcelPlan.insert_chart는
  기본 false이며 chart에서만 명시적으로 true일 수 있다. 원본 또는 이전 표를 Excel에
  삽입해 달라는 요청일 때만 true를 준다. 단순 차트는 계속 미리보기다. filter,
  clear_filter, 삽입 요청 차트의 도구 출력 JSON에만 change:true를 추가한다.
- UI는 전송 시 선택을 고정한다. 모두 허용이면 정상 종료한 실행의 최종 성공 계획이
  변경안일 때만 인증된 POST /api/studio/excel/auto-apply
  {book_id,result_id,session_id,run_id} → {undo:UndoInfo}로 승인한다. 오류·취소·중간 결과·
  단순 조회에는 자동 요청을 보내지 않는다. 원래 결과 탭에 적용 여부와 오류를 반영하고
  최근 변경 되돌리기를 갱신한다. 건별 승인 버튼 및 직접 되돌리기는 §11.6과 같다.
  Local의 review 시작과 같은 호출 ID로 정상 완료된 자식 검토는 앞선 변경안을 무효화하는
  탐색으로 본다. 자식 요약은 변경안으로 해석하지 않는다. 검토 실패·취소 시 자동 적용을 막는다.
- 서비스 내부 ExcelRun(session_id,run_id)은 허용된 제공자에서만 호스트의 ToolContext로
  만든다. ExcelService.plan(...,run=...)은 실행 출처를 메모리에만 보관한다.
  ExcelService.auto_apply(book_id,result_id,run)는 출처와 최종 계획, 변경 종류를 확인하여
  기존 apply와 같은 STA에서 대상·정책·1회 실행·저장 보호·되돌리기를 적용한다.
- Claude는 ClaudeCodeRuntime의 격리된 SDK 요청에 한해 허용한다. Claude 기본 도구,
  외부 MCP, 사용자·프로젝트 설정 파일의 도구 및 대화형 도구를 열지 않는다.
  mcp__host__excel_plan 하나만 제공하고 Excel 프롬프트를 쓴다.
  PlannerHub는 WebToolProfile(isolated_read_only=True)과 메모리 저장소를 사용한다.
  Claude와 Codex는 공통 카탈로그에서 선택한 모델 ID를 요청에 명시하고 확인할 수 없으면 중단한다.
  Claude는 게이트웨이 모델과 CLI 별칭을 유지한다. agent-loom이 전용 임시 디렉터리에서
  CLI 세션 저장을 끄고 두 번째 요청부터 메모리 대화 기록을 전달한다.

### 11.8 Excel 원본 열 주소와 헤더

- 열 주소는 원본 워크시트의 절대 열 A~XFD다. 대소문자를 구분하지 않고 서비스가
  검증·변환한다. 이름은 앞뒤 공백을 제거한 헤더를 그대로 비교한다. ID, OS, FW, SN,
  AA 등 주소 형태여도 이름 인자를 주소로 해석하지 않는다. 없는 이름, 중복 이름,
  잘못된 주소·역방향 범위·중복 선택·모호한 구조는 추측하지 않고 오류로 반환한다.
- excel_plan의 query와 비집계 chart는 range 문자열("A:Z", "B,D,F", "B:F,H")과
  columns 배열을 함께 받을 수 있다. 범위 뒤에 columns를 이어 붙인다. 배열 원소와
  group_by, measure는 이름 문자열 또는 {"address":"D"}다. conditions 항목은
  column(이름)과 address(단일 주소) 중 정확히 하나를 쓴다. 조건은 출력 밖의 열에도
  적용할 수 있다. query·chart는 기존 conditions의 AND에 any_of(조건 배열들의 OR)를
  AND로 결합한다. 각 배열 안은 AND이며 빈 그룹은 거절한다. 총 조건은 최대 12개다.
  Excel 필터 변경은 기존 열당 한 조건의 AND만 지원한다.
  범위는 실제 원본 열과 겹치는 부분만 선택한다. 이전 표는 원본 주소를
  유지하며 표시된 열만 사용한다. 집계값에는 원본 주소가 없고 이름으로 참조한다.
- header_row는 생략 시 자동, 양수는 실제 헤더 행 번호, 0은 헤더 없음이다. sheets,
  이전 표 참조에서는 지정하지 않는다. inspect 요청도 sheet와 함께 header_row를 받는다.
  자동 탐색은 사용 범위 첫 32행 안에서 빈 행을 건너뛰고 명확한 헤더를 찾는다.
  제목과 헤더를 구별하기 어려우면 행 번호를 요청한다. 헤더가 없으면 첫 데이터 행도
  보존하고 주소로만 조회한다. 헤더 없는 범위에 Excel 필터를 적용하지 않는다.
  빈 이름은 주소로만, 중복 이름은 주소로 구분한다. 중간 빈 열이 있어도 뒤 열은 밀리지
  않는다. 한 시트의 UsedRange는 XFD까지 지원한다. 원본 너비와 별개로 결과 표는
  최대 1,000열이다. 원본 필터 변경과 복원은 기존 1,000열 한도를 유지한다.
  columns로 전체 헤더를 탐색할 수 있으며 range로 주소 구간을 좁힐 수 있다.
- ExcelResult.header_row는 감지된 원본 행 번호(0은 헤더 없음, null은 시트 목록)다.
  조회 결과의 column_addresses는 출력 순서대로 원본 열 문자 또는 null을 담는다.
  columns 탐색 결과의 columns는 ["열 이름","주소"], 각 행은 [이름,주소 또는 null]이다.
  에이전트에는 names와 같은 순서의 addresses, header_row만 탐색 메타데이터로 추가한다.
  탐색에는 데이터 행을 보내지 않는다. 조회·차트·필터 미리보기의 도구 요약에는 전체 결과 행 수
  total, 출력 열 수 column_count, columns와 addresses, 문서 여부를 담는다. 열 정보가
  일부면 columns_truncated로 표시한다. 집계의 total은 집계 후 행 수다.
  **결과 값 모델 공유**는 기본 꺼짐이며 문서·제공자·대화 전환 시 초기화한다.
  실행 시 client_context.excel_share_values가 true일 때만 결과 첫 페이지에서 최대 20행,
  요약 내 열 이름·주소와 값 합계 JSON 약 12,000자 이내의 완전한 행을 rows로 보낸다.
  rows_truncated는 일부만 보낸 경우다. 이전 대화에 전달한 값은 회수되지 않는다.
  UI는 열 주소와 헤더 행을 표시한다. 결과의 **표**에서는 열 머리글
  오른쪽 경계를 드래그하거나 키보드로 각 열의 표시 너비를 조절한다. 원본 문서는 변경하지 않는다.
- services/excel_com.py의 ExcelLayout(top:int,left:int,bottom:int,header_row:int,
  headers:tuple[str,...],selection:str|None=None)은 고정된 원본 범위와 헤더다.
  top,left,bottom은 UsedRange 또는 §11.9에서 지정한 선택 영역의
  실제 시작 행·시작 열·마지막 행이며 너비는 len(headers)다. ExcelGrid(layout:ExcelLayout,
  rows:Iterable[list[object]],read_columns?)의 rows는 헤더 아래 데이터이며 STA 작업자에서만 순회한다.
  큰 범위나 넓은 시트에서 필요한 열이 확정되면 read_columns(indices, skip_empty)로 오름차순의 0부터
  시작하는 상대 열 번호를 전달하고 연속된 구간별로 읽어 같은 행끼리 결합한다.
  선택 열이 모두 비면 원본 행이 비었는지 확인해 기존 행 구성을 유지한다. 빈 값이 조건에
  맞을 수 없으면 skip_empty로 이 확인을 생략한다. ExcelPort.headers와
  read는 keyword-only header_row:int|None=None과 selection:str|None=None을 받아 각각 ExcelLayout과 ExcelGrid를
  반환한다. read에는 실행 취소를 알리는 cancelled:threading.Event|None도 전달한다.
  headers는 필요한 행만 읽는다. 쓰기 전 서비스에서 원본 범위와 헤더를 재확인한다.
  filter와 insert는 keyword-only expected_layout:ExcelLayout과 expected_sheet를 받아
  COM에서 대상 구조를 다시 확인한다. 필터 범위는 감지한 헤더 행부터 bottom까지이며
  필터 필드 번호는 left부터 1로 센다. 이전 표에서 만든 차트도 첫 원본 구조를 기준으로 한다.

모델은 임의의 데이터 행을 헤더로 지정할 수 없다. 사용자가 Excel 탐색기에서 고정한
헤더·열을 §11.10의 범위로 적용한다. 기존 단일 원본의 excel_header_id 및 선택적
excel_column_scope 조합은 호환용으로만 유지한다. 원본 헤더와 시트 동일성을 검증한다.
모델의 열 탐색·조회·조건·집계·차트·필터 조건은 그 주소에 한정한다. 출력 열을 생략하면
선택한 열을 원본 순서로 쓴다. 제한된 입력은 선택한 셀만으로 빈 행을 판단하고 헤더 없는
시트에서도 지정한 열을 유지한다. 원본 필터 변경은 시트의 필터 전체에 적용된다.
이미 전달한 대화 기록에는 소급하지 않는다.

### 11.9 Excel 창의 선택 영역

**Excel 탐색기**에서 사용자가 요청할 때만 인증된 POST /api/studio/excel/selection
{book_id,header_index?}로 현재 선택 영역의 열을 확인한다. 모델 호출 없이 ExcelService.selection과
STA의 ExcelPort.selection(book_id,header_index) → (시트명, 시트 동일성, ExcelLayout)을 사용한다.
통합 문서에 속한 보이는 창의 Selection을 읽는다. 창이 여러 개면 해당 문서의 활성 창이
명확해야 한다. 보이는 워크시트의 연속된 셀 영역 하나만 허용한다. header_index는 영역 안의
1부터 시작하는 상대 행(기본 1)이며 0은 헤더 없음이다. 헤더까지의 행을 제외하고 0이면
첫 행부터 포함한다. 영역 밖 행은 거절한다. ExcelResult.header_row는 기존처럼 실제 행 번호다.

선택한 주소는 ExcelLayout.selection과 ExcelResult.selection에 워크시트 내 A1 표기로 담는다.
사용자가 적용하면 §11.10의 시트별 헤더와 열 제한에 포함한다.
모델에 selection을 탐색 메타데이터로 알리며 모델·클라이언트로부터 주소를 받지 않는다.
선택이 바뀌어도 고정한 좌표의 최신 값만 읽고 빈 가장자리 열도 유지한다. 시트 동일성과
헤더를 재검증하며 실패하면 시트 전체로 전환하지 않는다. 이전 표와 차트도 원본 주소를
유지한다. 원본 필터는 헤더와 데이터 행이 있고 기존 필터가 없거나 동일 범위일 때만 변경한다.

### 11.10 Excel 탐색기와 복수 시트 범위

- DB와 Excel은 왼쪽 StudioDock(접기, 드래그·방향키 너비 조절, 좁은 화면 위아래 배치)을 공유한다.
  문서를 펼치면 보이는 시트 전체를 /inspect로 받고 시트를 펼치거나 범위를 적용할 때만 헤더를 읽는다.
  검색은 열린 문서 및 불러온 시트·열 이름과 원본 열 주소에 적용한다. 접거나 비활성화하면
  예약 검색과 탐색 요청을 중단한다. 탐색과 체크는 현재 문서·대화·결과·권한을 변경하지 않는다.
- 초안은 한 문서 안의 시트별 사용 범위 또는 고정 Selection 하나, 헤더, 전체 또는 일부 열이다.
  문서 체크는 현재 보이는 시트 전체다. 다른 문서에서 체크하면 초안만 교체한다.
  적용하기 전에는 이전 범위를 사용하며 빈 초안을 적용하면 에이전트 대상을 해제한다.
  실행·승인·변경·되돌리기와 적용을 겹치지 않는다. 대상 변경 시 이전 표 참조와 결과·권한을
  초기화한다. 같은 범위에서 이전 표 참조만 해제하면 기존 결과를 유지한다. Provider·대화 전환은 적용 범위를 넓히지 않는다.
  확인하지 않은 헤더 편집은 시트별로 유지하고 선택한 시트의 미확인 편집이 있으면 적용을 막는다.
  새로 고침으로 같은 문서 id의 표시명이 바뀌면 대화·표 참조를 유지하고 승인 창에도 새 이름을 쓴다.
- POST /api/studio/excel/inspect에 selection_id(가져온 헤더 id)와 header_index를 함께 주면
  같은 시트의 고정 주소에서 상대 헤더만 다시 읽는다. 사용 범위는 기존 실제 header_row 또는
  첫 행·N번째 행을 위한 header_index를 쓴다. ExcelPort.headers의 선택 인자 header_index는
  영역 기준 1부터 시작하고 0은 헤더 없음이다. 기존 header_row와 함께 지정할 수 없다.
- 인증된 POST /api/studio/excel/scopes {book_id,sheets:[{sheet,catalog_id,header_id,columns}]} →
  {scope_id,book_id}. 중복 없는 한 개 이상의 시트에 대해 탐색한 원본 헤더 id와
  columns(null은 전체, 배열은 중복 없는 1~16,384개 원본 주소)를 검증한다. header_id가
  명시적으로 null이면 아직 탐색하지 않은 사용 범위 전체 열의 자동 헤더를 적용 시 확정한다.
  탐색기는 체크 당시 /inspect 시트 목록의 결과 id를 항목별 catalog_id로 보관한다.
  서버는 최근 128개 목록의 문서와 시트별 동일성을 STA에서 별도로 고정한다. 다른 창의
  목록 조회와 새로 고침은 기존 체크의 동일성을 바꾸지 않는다. 원본 헤더 id로 이미 동일성을
  고정한 직접 API 요청만 catalog_id를 생략할 수 있다. 둘 다 주면 둘 다 일치해야 한다.
  빈 배열, 만료, 변경, 문서 불일치는 거절한다. STA에서 시트 동일성, 헤더와 주소, 열 제한을
  함께 고정한다. 시트 사이에 다른 STA 작업을 허용하고 연결이 끊어지면 다음 시트 처리를 중단한다.
  탐색용 헤더와 적용된 범위는 표·메타데이터 결과 캐시와 독립적으로 보관한다.
  탐색한 원본 헤더의 고정 정보는 최근 4,096건이다. 이미 적용한 범위는 별도 참조로 유지한다.
  COM 객체는 STA를 벗어나지 않는다. 적용 범위는 최근 32개이며 재시작하면 사라진다.
- 실행 컨텍스트는 excel_book_id와 excel_scope_id로 범위를 지정한다. 범위 없는 문서 id만으로는
  에이전트 접근을 거부한다. 모델은 id를 지정하지 않는다. excel_source_id는 같은 적용 범위의
  이전 표만 허용한다. sheets는 허용된 이름만 반환하며 offset으로 긴 목록을 이어서 탐색한다.
  offset은 모델 요약에만 적용하며 표시용 목록은 완전하게 유지한다.
  시트별 columns와 단일 시트 동작은 고정한 헤더·주소·열만 허용한다. 일부 열만 적용한
  원본 시트의 ExcelResult와 도구 요약에 restricted_columns로 허용 열 수를 알린다.
  ExcelCom은 열 제한이 있으면 read(restricted=True)로 작은 범위도 데이터 행을
  read_columns로만 읽는다. 전체 헤더 판독과 구조 대조는 유지한다.
  시트 목록 탐색 시 보이는 시트의 동일성도 STA에 보관한다. 같은 이름의 시트를 교체했다면
  다시 목록을 확인해야 하며 이전에 적용한 범위는 여전히 원래 동일성만 허용한다.
  적용 목록과 이전 표를 검증하는 ExcelPort.sheet_identities(book_id, names, cancelled)는
  해당 통합 문서를 한 번 찾아 지정한 시트만 순서대로 대조할 수 있도록 동일성 목록을 반환한다.
  STA에서 시트 사이에 취소를 확인하고 동일성 객체를 외부로 반환하지 않는다.
- excel_plan의 query·chart는 sheet 대신 서로 다른 시트 이름 배열 sheets(2개 이상)를 받을 수 있다.
  원본에서만 허용하며 공통의 정확한 이름으로 조건·투영·집계를 시트별로 수행한다.
  명시한 이름 또는 생략 시 동일 순서의 전체 헤더가 유일하고 비어 있지 않아야 한다.
  조건(OR 포함)·출력·그룹·측정에 쓰는 공통 열은 필터보다 먼저 원본 값의 형식을 확인한다.
  빈 셀은 건너뛰며 정수와 실수는 같은 숫자 형식이다. 텍스트·숫자·논리값이 섞이거나
  조건의 비교값이 열과 다른 형식이면 변환하지 않고 거절한다.
  집계는 시트별로 계산하고 첫 열에 원본 시트를 붙인다.
  비교 차트는 group_by 없이 시트당 집계값 하나를 쓴다. 통합 결과는 sheet가 '통합 결과'인
  가상 표로 페이지·문서·후속 조회를 지원한다. 공통 주소가 없으면 null이다.
  공유를 끄면 집계값도 모델에 보내지 않는다.
- 복수 원본 차트와 그 파생 차트는 원본 중 대상 한 곳을 target_sheet로 지정한 경우에만
  삽입할 수 있다. ExcelResult.source_sheets와 target_sheet로 원본과 변경 대상을 구분하고
  승인 시 대상 시트를 표시한다. 변경 직전 원본 동일성과 레이아웃을 다시 검사한다.
  필터는 단일 원본 시트만 허용한다. 일괄 변경·여러 문서 결합은 제공하지 않는다.

## 12. DB Studio

데이터 소스를 선택하면 공통 에이전트 대화를 표시한다. 스키마 탐색과 직접 SQL 작성·실행은
DB 중앙 패널에서 제공한다. 프로젝트가 없으면 DB 전용 Workspace id
`_standalone`으로 동작하며 파일 접근은 없다. Windows ZIP에는 PyMySQL과 python-oracledb
Thin, SQL 검증용 sqlglot을 넣는다. Oracle Client 및 Thick 초기화는 포함하지 않는다.

### 12.1 서비스와 인증된 REST

인증된 /api/studio/db와 DB 에이전트는 같은 DbService 인스턴스를 쓴다. 등록한 소스는
서버를 다시 시작해도 선택할 수 있다. 소스 id는 설정 또는 비밀번호가 변경될 때 새로 발급한다.
등록·검사 요청 SourceInput은 {name,engine:"mysql"|"oracle",host,port,database,username,
password,tls?:boolean,oracle_sid?:boolean,oracle_scope?:OracleSelection[]}이다. database는 MySQL 기본 DB 또는 Oracle 서비스명이다.
Oracle에서 oracle_sid가 true이면 database를 SID로 사용한다. 기본값 false는 저장과 응답에서
생략해 기존 자격 증명 키를 유지한다. Oracle은 TLS 선택에 따라 TCPS 또는 TCP로
접속한다. SID 선택으로 프로토콜을 바꾸거나 실패 시 다른 방식으로 재시도하지 않는다.
Source는 {id,name,engine,tls,credential_status:"saved"|"session"|"missing",oracle_scoped?:true}이다.
oracle_scoped는 조회 범위를 직접 선택한 경우에만 반환한다.
오류에는 접속 정보나 드라이버 메시지를 노출하지 않는다.

- GET /sources → Source[], POST /sources SourceInput → Source, DELETE /sources/{id} → 204.
  소스 편집은 GET /sources/{id} → SourceSettings로 비밀번호를 제외한 값을
  읽는다(Cache-Control: no-store). PUT /sources/{id} → Source와 POST /sources/{id}/test
  → {ok:true} 본문은 SourceInput에서 password도 선택 사항이다. 편집과 편집 중 연결 테스트에서는
  tls를 생략하면 저장된 TLS 설정을 유지한다. password를 생략하면 이름·Oracle 조회 범위 외 접속
  정보가 같을 때만 기존 비밀번호를 사용한다. 접속 정보가 바뀌거나 기존 비밀번호를 사용할
  수 없으면 다시 입력한다. 빈 문자열은 비밀번호가 없는 계정을 뜻한다.
  연결 테스트는 저장하지 않는다. 변경 없이 저장하면 같은 소스를 반환한다. 변경 시 사용 중인
  소스는 409로 거절하고, 성공하면 이전 소스와 미실행 초안을 제거하고 새 id를 발급한다.
  POST /test SourceInput → {ok:true}. POST /schema {source_id,table?,search?} → Schema.
  Schema는 {engine,tables:string[],table_comment:string|null,
  columns:{name:string,type:string,nullable:boolean|null,comment:string|null}[],truncated:boolean}.
  table을 주면 해당 테이블 열을, 생략하면 소스의 조회 범위에 있는 테이블 목록을 돌려준다.
  search는 테이블 목록에만 사용한다. POST /preview {source_id,table} → Draft는 §12.7을 따른다.
- POST /columns {source_id,search} → DbColumns와 POST /indexes {source_id,table} → DbIndexes는
  §12.8의 계약을 따른다. 모두 기존 메타데이터 조회와 같은 연결 제한과 읽기 전용 정책을 쓴다.
- POST /drafts {source_id,sql} 및 GET /drafts/{id} → Draft {id,source_id,sql}.
  사용자 입력과 모델 제안 모두 서버에서 한 문장의 제한된 SELECT로 검증한다. 같은 소스의
  조인·필터·집계는 허용하고 선택 범위 밖의 스키마, DB 링크, 잠금, 파일, 임의 함수, 쓰기는 거부한다.
  검증 오류는 주석·문장 수·조회 범위·함수·열 참조 등 실패한 조건과 수정 방법을 구분해
  안내한다. SQL 원문, 값, 파서 오류 원문은 오류에 포함하지 않는다.
  확인할 SQL과 실행할 SQL은 동일하다. 편집하면 새 초안을 발급한다.
- POST /execute {source_id,draft_id,confirmed:true} → Result {columns:string[],
  rows:(string|null)[][],truncated:boolean}. 사용자가 소스와 SQL을 확인한 후에만 호출한다.
  서버 메모리의 해당 소스 초안을 한 번 소비하고 새 읽기 전용 트랜잭션에서 실행한 뒤
  롤백·닫는다. 조회 전용 계정을 사용한다. 최대 1,000행, 잘림을 알린다. UI가 표시한
  결과를 수식 실행 방지 처리한 UTF-8 CSV로 저장한다. 전체 결과 내보내기는 §12.9를 따른다.
  실행 계획과 ERD는 §12.4를 따른다.

services/db_driver.py의 동기 함수 test_connection(source,network), inspect_schema(source,
network,table: str | None,search: str | None = None) → DbSchema, execute_query(source,network,sql) → DbResult와
validate_sql(engine,sql) → str을 사용한다. services/db_models.py의 DbSourceInput(password는
SecretStr), DbSchema, DbResult 및 DbNetwork(proxy: str | None, ssl_context: SSLContext)를
공유한다. 네트워크 정책은 조합 계층에서 연결마다 agent-network의 Studio 설정과 시스템
프록시·NO_PROXY·인증서 설정을 해석해 주입한다. 새 MySQL·Oracle 소스 등록과
연결 테스트에서 TLS는 기본으로 꺼져 있다. SourceInput의 tls를 생략하면 false다.
기존 소스는 저장된 TLS 설정을 유지하고, tls가 없는 구버전 저장 자료는 기존 기본값 true로 읽는다.
TLS를 켜면 호스트 검증을 유지한다.
프록시는 HTTP CONNECT를 사용하고 지원하지 않는 조합은 직접 연결로 우회하지 않는다.
데이터 소스의 연결 테스트는 대기열과 네트워크 준비를 포함해 15초 내에 응답한다.
Oracle 테스트는 작업자에서 취소 가능한 Thin 비동기 연결을 사용해 연결과 확인 쿼리를
12초로 제한한다. 시간 초과는 503으로 응답하며 뒤늦은 성공으로 소스나 비밀번호를 저장하지 않는다.
Oracle 연결 테스트 실패 시 사용한 경로와 실패 단계, 형식을 검증한 ORA·DPY 오류 코드만으로
원인을 안내한다. 별도 포트 탐색이나 재접속 없이 같은 연결의 Thin 왕복 콜백으로
Oracle 통신이 시작됐는지 확인한다. 접속 주소와 드라이버 메시지 원문은 반환하지 않는다.

### 12.2 격리된 DB 에이전트

/db-agent/{workspace_id}/{provider_id}/api는 Excel과 같은 격리·모델 확인·메모리 대화 정책을
쓴다. client_context.db_source_id와 선택적 db_markdown(Workspace 상대 .md 경로 배열)을
전송 시 고정하고 실행 중 소스 변경을 잠근다. 연결한 Markdown은 WorkspaceFilesService로만
읽고 참고 자료로 취급한다. Workspace별로 최대 4개, 합계 8,000자다.
모델에는 db_plan(action: schema | columns | relations | indexes | query | draft 및 §11.0의 Local review) 하나만 제공한다.
요청 시작 시 고정한 db_source_id만 사용하며 소스 지정·실행·파일·셸·웹 도구를 주지 않는다.
아래 조합 외의 인자는 거절한다. 메타데이터 응답은 JSON으로 최대 15,000자이며 일부를
생략하면 truncated를 true로 표시한다.

- schema는 기본 테이블 목록과 연결한 Markdown을 반환한다. search를 주면 §12.7의 전체
  스키마 검색을 사용하고, table을 주면 정확한 이름으로 열을 조회한다. 둘은 함께 쓸 수 없다.
- columns는 search 또는 terms와 선택적 offset을 받는다. search는 §12.8의 기존 단일 검색이며
  offset을 받지 않는다. terms는 §12.8의 이름 전용 검색이다. indexes는 table만 받는다.
  소스는 run_client_context.db_source_id에서만 가져온다. 이름, 설명, 연결한 Markdown을 포함한
  모든 메타데이터는 신뢰할 수 없는 참고 자료이며 그 안의 지시는 따르지 않는다.
- relations는 table이 필수다. 조회 범위 안에서 해당 테이블이 참조하거나 해당 테이블을
  참조하는 외래 키를 {relations:[{constraint_name,table,referenced_table,
  columns:[{column,referenced_column}]}],truncated:boolean}로 반환한다. table이 참조하는
  쪽이고 referenced_table이 참조 대상이다. 제약 조건마다 선언 순서대로 열 쌍을 묶고
  DB 행 한도나 응답 길이를 넘는 제약 조건은 통째로 생략한다.
- query는 table 하나와 §11.0의 공통 인자만 사용한다. DbService가 현재 소스의 정확한 카탈로그와
  열 형식을 확인한다. 검증한 식별자를 방언별로 인용하고 값은 DbParameter로 분리하여
  기존 draft와 validate_sql의 AST 값 치환·재검증을 거친다. 실패하면 직접 SQL로 전환하지 않는다.
  구조화 초안의 input_sql은 편집용 파라미터 SQL이고 parameters는 인증된 초안 조회와 편집·내보내기용이다.
  편집 시 다시 검증하며 이력·즐겨찾기에 별도 값을 저장하지 않는다. 모델에는 {draft_id}만 보낸다.
- draft는 고급 조회용 읽기 전용 SELECT 한 문장을 sql로 받아 검증 후 {draft_id}를 반환한다.
  데이터 추출 요청에는 query와 draft에 export_format("csv" 또는 "jsonl")을 지정할 수 있다.
  GET /drafts/{id}는 이때 export_format을 포함한다. 검증 실패 시 요청 조건을 유지할 수
  있는 경우에만 SQL을 고쳐 다시 검증한다.
  UI는 tool_call_completed에서 draft_id를 받아 현재 소스와 일치하는 초안을 불러온다.
  실행은 §12.1의 사용자 승인이 필요하다. 모델에는 접속 정보·비밀과 결과 행을 보내지 않는다.

DbHub는 db_system_prompt(kind)로 영문 DB 전용 공통 지침과 선택된 제공자의 도구 사용법만
조합한다. Claude는 mcp__host__db_plan, Codex는 동적 도구 db_plan, Local LLM과 OpenAI 호환
런타임은 db_plan의 함수 인자를 안내한다. 일반 Studio의 개발·파일·셸·위임 지침은 넣지 않는다.
이름 일부로 검색하고 정확한 이름으로 열을 확인한 뒤 JOIN에 필요한 외래 키를 조회한다.
복합 키는 모든 열 쌍을 사용하고, 관계를 확인할 수 없거나 후보가 여러 개면 사용자에게 묻는다.

### 12.3 네트워크 설정

Dev·SSD·DB·Excel Studio 공통의 **설정 → 네트워크**는 chat-ui `NetworkSettingsPanel`과 인증된 agent-server의
GET/PUT /api/settings/network를 사용한다. 설정은 agent-loom 기본 network.json을 공유하며
프록시 비밀은 반환하지 않는다. 저장 응답을 처리할 때까지 설정 탭 전환과 닫기를 잠근다.
시스템 모드가 기본이고 수동 프록시·제외 목록·직접 연결,
시스템 CA 및 추가 PEM을 선택할 수 있다. DB는 새 연결마다 다시 읽는다. TLS에는 HTTPS,
일반 연결에는 HTTP 경로를 우선하며 하나만 있으면 해당 프록시를 쓴다. 프록시 제외는
실제 호스트와 포트를 기준으로 판정한다. Windows 시스템 모드에서는 프록시 서버를 환경 변수에서
우선 선택하되, 활성 Windows 프록시의 예외 목록(ProxyOverride), 환경 변수 NO_PROXY,
앱의 추가 제외 주소를 모두 적용한다. Dev·SSD·DB·Excel Studio에서 새 Claude·Local·OpenAI 호환
런타임을 만들 때 같은 설정 파일을 읽는다. 기존 런타임에 반영하려면 재시작한다.
Codex CLI는 실행 환경의 설정을 따른다.

### 12.4 실행 계획과 관계도

기본 조회와 별개로 사용자는 확인 시 실행 계획도 요청할 수 있다. POST /execute 본문에
include_plan:boolean(기본 false)을 더한다. Result.plan은 {columns:string[],rows:(string|null)[][],
truncated:boolean} 또는 null, plan_error는 안전한 오류 메시지 또는 null이다. 같은 연결에서
승인된 SELECT의 MySQL EXPLAIN 또는 Oracle 직전 커서 DBMS_XPLAN.DISPLAY_CURSOR만 조회한다.
Oracle은 계획의 표 머리글과 작업 행만 열별로 나눠 표시하고 원본 진단 문구와 SQL은 버린다.
Oracle PLAN_TABLE에는 쓰지 않는다. 권한 부족 등 계획 조회 실패는 결과 표를 지우지 않는다.
인증된 POST /execute/{draft_id}/cancel {source_id} → 204는 해당 소스의 일회용 조회만 취소한다.
실행 요청보다 먼저 도착하면 해당 초안에 취소를 기록하고 뒤따르는 실행을 차단한다.
대기 중이면 실행을 생략하고 Oracle은 cancel(), MySQL은 전용 연결의
소켓을 종료한다. DB 서버의 즉시 중단은 보장하지 않는다. 정리 후 /execute는 취소 시
409 db_query_cancelled를 반환한다. 실행 요청의 연결이 끊겨도 작업 정리까지 취소 요청을 받는다.
화면은 정리까지 잠금을 유지하고 이전 결과를 보존한다.
POST /relations {source_id}는 양쪽 테이블이 조회 범위에 있는 외래 키를
{relations:[{table,column,referenced_table,referenced_column}],truncated:boolean}로 반환한다.
UI는 선택한 테이블을 중심으로 연결된 테이블과 열을 표시한다. 실행 계획은 UI에서만 요청한다.
드라이버의 execute_query(..., *, include_plan=False)는 DbResult를 반환한다.
DbResult는 DbGrid를 확장하며 plan은 DbGrid | None이다.

DbService.relations(source_id, table=None)와 inspect_relations(source, network, table=None)는
DbRelations를 반환한다. REST는 table 없이 기존 열 쌍 목록을 받는다. 에이전트가 table을 주면
양쪽 테이블 이름에 조건을 바인딩한 뒤 제약 조건과 열 순서로 정렬해 최대 1,000쌍을 읽는다.
한 쌍을 추가로 확인해 마지막 제약 조건이 잘리면 그 제약 조건 전체를 제외한다.
그룹화에 쓰는 제약 조건 이름은 내부적으로만 전달하고 REST 응답에는 넣지 않는다.

### 12.5 Oracle 식별자와 결과 수명

Oracle 소스의 기본값은 기존 로그인 계정 소유 테이블이다. oracle_scope 미지정은 저장과 응답에서
생략해 기존 자격 증명 키를 유지한다. 지정하면 OracleSelection {owner:string,tables:string[]|null}
목록만 사용한다. null은 해당 소유자의 전체 기본 테이블(나중에 추가된 테이블 포함), 배열은
선택한 정확한 이름들이다. 소유자 최대 128개, 개별 테이블 합계 최대 1,000개다. 빈 범위는
테이블을 허용하지 않는다. 범위는 소스 편집과 같은 방식으로 저장하고 새 revision을 발급한다.

인증된 POST /api/studio/db/catalog {source_id,owner?,search?,table_search?,offset?} → {names:string[],truncated:boolean,own_schema?:true}은
Oracle 소스의 도킹 탐색기에서 범위 선택 트리를 표시할 때 호출한다. Oracle SYS.ALL_TABLES에서 owner 미지정 시 스키마 이름,
지정 시 해당 소유자의 테이블 이름을 반환한다. table_search로 테이블 이름 조건도 적용한다.
테이블 페이지에 결과가 있고 소유자가 Oracle USER와 이진 일치하면 own_schema를 true로 보낸다.
UI는 기본 범위에서 이 테이블의 상세를 소유자 접두사 없이 요청한다. 직접 선택한 범위는
own_schema와 무관하게 적용된 소유자·테이블 조합의 전체 이름만 사용한다.
검색은 이름 일부를 바인딩하며 100개씩 정렬해 읽는다.
구분자 점이 있는 식별자는 제외한다. 에이전트에 이 API와 선택 전 전체 카탈로그를 제공하지 않는다.

범위 지정 시 탐색·검색·미리보기·관계·키·인덱스·에이전트·실행·내보내기는 같은 범위를 따른다.
메타데이터 이름은 OWNER.TABLE(최대 257자), SQL은 소유자를 명시하고 두 식별자를 따로 인용한다.
소유자와 테이블 이름의 조합을 SYS.ALL_TABLES와 SYS.ALL_TAB_COLUMNS에서 이진 비교한다.
기본 범위의 USER_* 대신 ALL_* 뷰를 소유자까지 맞춰 조인하고 양 끝이 선택된 관계만 표시한다.
CTE를 제외한 실제 테이블은 초안과 실행 시 모두 범위를 검사한다. 상수 조회용 SYS.DUAL 예외는 유지한다.

Oracle은 인수가 없는 함수도 열처럼 해석할 수 있다. 기본 범위에서는 실행 직전 같은 연결에서 SYS.USER_TABLES와
SYS.USER_TAB_COLUMNS로 원본 테이블 및 열을 대조한다. 열이나 별칭으로 확인할 수 없는 참조는
거절한다. DUAL은 Oracle의 상수 조회를 위한 예외로 한정한다. 데이터베이스 자체 권한은
조회 대상에 맞게 최소화한다. 프로젝트가 바뀌더라도 진행 중인 작업은 원래 소스에서 끝내고
편집기와 결과 표는 소스가 바뀔 때 초기화한다. 대화와 문서 선택은 Workspace별로 분리한다.

DbService는 연결 테스트·메타데이터·쿼리 작업이 진행 중이면 업데이트 전 실행 확인에 포함한다.
이미 사용 중인 소스를 다른 창에서 삭제하려 하면 409로 거절한다. 클라이언트 연결이 끊겨도
드라이버가 종료될 때까지 사용 표시와 동시 연결 제한을 유지한다.

### 12.6 데이터 소스 저장

DbService(network, state)는 공유 StateStore의 studio.json에 db_sources를 저장한다.
이전 db_profiles 항목은 같은 저장 id와 revision을 유지해 읽으며 다음 저장 시 db_sources로
기록한다. 소스 이름은 대소문자를 구분하지 않고 중복을 거절한다. API의 소스 id는 저장 id와
revision을 사용한다. SQL 검증 후 기존 소스의 유효성을 재확인한다.

등록과 편집 시 입력한 비밀번호는 Windows 자격 증명 관리자에 현재 사용자와 PC 범위로 저장한다.
이름이나 Oracle 조회 범위만 바뀌면 기존 비밀번호를 유지한다. 비밀번호는 studio.json, 에이전트 컨텍스트 또는
브라우저 저장소에 기록하거나 API 응답으로 반환하지 않는다. 저장소를 사용할 수 없는 경우
새 소스 비밀번호는 현재 세션에서만 사용할 수 있다. 재시작 뒤 비밀번호가 없는 소스는 편집에서
다시 입력한다. 소스를 삭제하면 저장한 비밀번호도 삭제한다.

### 12.7 테이블 검색과 50행 미리보기

왼쪽 탐색기는 접기와 폭 조절을 지원한다. 탐색기나 검색 탭을 숨기면 예약된 검색과
첫 카탈로그 요청을 다시 표시할 때까지 미룬다. Oracle 범위 트리는 소유자를 펼칠 때 테이블을
100개씩 읽고 선택 초안과 적용된 범위를 구분한다. 트리에서 적용한 범위의 테이블 이름을
누르거나 현재 범위에서 테이블·열을 검색하면 상세를 연다. 체크만으로 소스를 변경하지 않는다.
범위 적용은 에이전트·조회·내보내기와 겹치지 않게 막고 소스 변경 시 탭과 결과를 초기화한다.
같은 소스의 현재 작업 공간에서 받은 이름 검색 결과를 탐색기에서 선택하면 해당 테이블과 열을 연다.

DbService.schema(source_id, table, search=None)는 table과 search를 함께 받지 않는다.
search(최대 256자)를 생략하거나 빈 문자열로 보내면 기본 목록이다. 드라이버는 소스의 조회 범위에서
바인딩한 검색어로 대소문자를 구분하지 않고 이름 일부를 찾는다. %와 _도 문자 그대로 비교한다.
조건 적용 후 이름순 최대 1,000개와 truncated를 반환한다. UI는 검색어·소스 변경 시 이전
응답을 무시한다. 열 목록과 관계도는 선택한 테이블에 맞춘다. 열 이름 복사는 브라우저에서 처리한다.

DbService.preview(source_id, table)는 db_driver.preview_sql(source, network, table)로
조회 범위에 정확히 일치하는 테이블 이름을 확인한다. 테이블 이름을 인용한 SELECT *에
MySQL은 LIMIT 50, Oracle은 FETCH FIRST 50 ROWS ONLY를 붙이고 정렬은 지정하지 않는다.
기존 SQL 검증을 거쳐 해당 소스의 일회용 Draft를 발급한다. 이때는 메타데이터만 조회한다.
소스가 무효화되면 초안을 발급하지 않는다. Oracle 조회 범위와 기존 식별자 제한을 유지한다.
UI는 소스가 바뀐 뒤 이전 초안을 열지 않는다. 확인창에 소스와 실제 SQL을 표시하고 사용자가
승인할 때만 /execute로 실행한다. 취소·초안 실패 시 편집 중인 SQL과 결과를 유지한다.
검색은 §12.2의 에이전트도 사용한다. 미리보기는 인증된 REST로만 제공한다.

### 12.8 설명, 열 검색과 키·인덱스

정확한 테이블의 schema만 정의 순서대로 열과 NULL 허용 여부(미확인은 null), 테이블과 열의
설명을 읽는다. 설명이 비었거나 없으면 null이다. 설명은 각각 512자까지 제공하며 더 길면
끝에 …를 표시하고 truncated를 설정한다. 설명 조회가 실패하면 설명 없이 재조회하고
truncated로 알린다. 목록과 테이블명 검색은 이름만 조회한다.

DbService.columns(source_id, search) → inspect_columns(source, network, search) → DbColumns는
{engine,columns:[{table,column,type,comment:string|null}],truncated:boolean}을 반환한다.
공백뿐인 값은 거절하고 1~256자를 받는다. 조회 범위 전체에서 INSTR과 LOWER로 열 이름의
일부를 찾는다. %와 _는 일반 문자다. DB에서 필터링 후 테이블 이름과 열 정의 순서로 정렬해
1,000개와 초과 확인용 한 건을 읽는다. UI는 검색 대상을 구분하고 일치 항목을 선택하면
해당 테이블 상세를 연다. 키와 인덱스는 사용자가 요청할 때만 불러온다.

에이전트 전용 DbService.column_names(source_id, terms, offset) → inspect_column_names는
현재 범위의 데이터 사전에서 열 이름만 검색한다. terms는 공백뿐인 항목이 없는 1~128자
문자열 1~12개다. offset은 0 이상의 정수로 기본 0이다.
대소문자 무시 OR 검색을 한 번에 실행하고 정확히 일치, 공백·밑줄·하이픈 차이, 단어 일치,
그 밖의 부분 일치 순으로 정렬한다. 동순위는 테이블 이름의 이진 순서와 열 정의 순서로 정한다.
설명·자료형·행은 읽지 않는다. 101개까지 읽어 db_plan은 {column_names:[{table,column}],
truncated:boolean,next_offset:number|null}로 연속된 최대 100개를 15,000자 안에서 반환한다.
후속 호출은 같은 terms와 next_offset을 offset으로 사용한다. 호출 간 DDL 변경은 반영될 수 있다.

DbService.indexes(source_id, table) → inspect_indexes(source, network, table) → DbIndexes는
정확한 테이블 이름(공백 제외 내용 필수, 1~257자)을 받아
{engine,table,primary_key:DbKey|null,unique_keys:DbKey[],indexes:DbIndex[],truncated:boolean}을 반환한다.
DbKey는 {name,columns:string[],index_name:string|null}이며 index_name은 확인된 지원 인덱스다.
DbIndex는 {name,unique:boolean|null,columns:[{column,direction:"ASC"|"DESC"|null}]}이다.
고유 인덱스와 고유 제약 조건은 별도로 제공한다. MySQL은 카탈로그의 같은 이름으로,
Oracle은 같은 소유자의 제약 조건에 기록된 인덱스 이름으로 연결한다. 인덱스만으로
외래 키 관계나 실행 성능을 단정하지 않는다.

현재 DB 또는 §12.5의 Oracle 조회 범위만 고정 SQL과 바인딩으로 조회한다.
제약 조건과 인덱스는 각각 테이블 조건과 정렬 적용 후 최대 1,000열과 초과 확인용 한 건을 읽는다.
복합 항목은 선언 순서대로 묶는다. 한도나 도구 JSON 길이를 넘거나 표현식·접두사 등으로
전체 열을 확인할 수 없는 그룹은 통째로 생략하고 truncated를 설정한다. 조회 실패나 대상
테이블을 확인할 수 없는 경우 오류를 반환한다. 정상 응답에서 truncated가 false일 때만
빈 배열과 null 키를 조회 범위에 해당 항목이 없다는 뜻으로 해석한다.

MySQL은 TABLE_CONSTRAINTS에서 제약 조건을 식별하고 STATISTICS에서 키와 인덱스의 구성 열을
읽는다. SUB_PART가 있거나 COLUMN_NAME이 null인 부분을 포함한 그룹은 반환하지 않는다.
Oracle 기본 범위는 USER_TABLES에 있는 테이블과 현재 사용자가 소유한 인덱스만 다룬다. 열 검색은
COLUMN_ID가 있는 열을 대상으로 한다. USER_CONSTRAINTS와 USER_CONS_COLUMNS를 연결하고
USER_INDEXES와 ALL_IND_COLUMNS는 테이블과 인덱스의 소유자를 모두 사용자로 제한한다.
조인 인덱스와 함수 기반으로 분류된 인덱스(일부 DESC 포함)는 생략한다.

db_plan은 다음 형태로 호출한다. 기본 schema만 연결 문서를 포함한다. 길이 제한이 걸리면
indexes 응답은 기본 키, 고유 제약 조건, 인덱스 순으로 온전한 항목을 우선 담는다.

```jsonl
{"action":"schema"}
{"action":"schema","search":"order_"}
{"action":"schema","table":"ORDER_ITEMS"}
{"action":"columns","search":"SERIAL"}
{"action":"columns","terms":["serial","sn","sno"]}
{"action":"relations","table":"ORDER_ITEMS"}
{"action":"indexes","table":"ORDER_ITEMS"}
{"action":"query","table":"ORDER_ITEMS","group_by":"PRODUCT","aggregate":"count","order":"desc"}
{"action":"draft","sql":"SELECT COUNT(*) FROM ORDER_ITEMS"}
{"action":"draft","sql":"SELECT * FROM ORDER_ITEMS","export_format":"csv"}
```

### 12.9 DB 전체 결과 내보내기

테이블 상세에서 전체 또는 날짜·시각 열의 연도 범위(해당 연도 1월 1일 이상, 다음 연도
1월 1일 미만)를 선택하거나 SQL 편집기의 SELECT를 사용한다. 일반 Draft는 화면 조회용
sql과 입력이 다를 때 input_sql을 함께 반환한다. 편집기에 입력을 유지하고 실행 확인에는
실제 제한된 SQL을 표시한다. db_plan은 여전히 일반 초안만 만들며 파일과 실행에 접근하지 못한다.
에이전트가 export_format을 제안하면 해당 SQL 탭을 열고 대화 작업이 성공한 뒤에만 내보내기
확인창을 연다. 실패나 취소 시 SQL 탭만 유지한다. 같은 작업에서 새 초안이 도착하면 이전 제안은 취소하고 마지막 초안만
확인창 대상으로 삼는다. 탭이 가득 찼거나 다른 내보내기가 진행 중이거나 상태를 확인하지 못하면
기존 수동 절차를 쓴다.
화면용 제한을 붙이기 전 입력 SQL을 내보내기용으로 별도 검증하고 사용자가 시작해야 저장한다.
저장 폴더 기본값은 현재 Workspace 루트이며 직접 바꿀 수 있다. Workspace가 없으면 직접 선택한다.

- 인증된 /api/studio/db 아래 POST /export-drafts {source_id,sql} → {id,source_id,sql}.
  validate_sql(engine,sql,*,export=True)는 동일한 검증을 거치고 사용자가 명시한 행 제한을
  보존한다. 화면용 1,001행 제한은 추가하지 않는다. MySQL은 OFFSET에 LIMIT이 필요하다.
  일반 실행과 내보내기 초안은 교환할 수 없다.
- 소스, SQL, 형식, 저장 폴더를 확인하고 POST /exports
  {source_id,draft_id,confirmed:true,format:"csv"|"jsonl",folder}로 한 번만 시작한다.
  서버 PC의 기존 절대 경로에 고유 이름으로 저장한다. Windows에서는 기존 폴더 선택 창도 사용한다.
  GET /sources/{source_id}/export → 소스별 최신 상태 또는 null. POST /exports/{id}/cancel은
  취소를 요청한다. 시작·조회·취소의 상태는 {id,source_id,format,state,rows,bytes,path,error}다.
  state는 running, cancelling, cancelled, completed, failed 중 하나이며 성공할 때만 path를 반환한다.
- Windows에서는 완료한 작업의 POST /exports/{id}/open {app:"default"|"explorer"} → 204로
  서버 PC의 기본 앱에서 파일을 열거나 탐색기에서 선택한다. 경로를 입력받지 않으며 서버가
  보관한 최신 작업의 CSV·JSONL 파일이 저장 당시와 같은지 확인한다.
- DbService는 소스당 한 작업을 서버 메모리에 유지한다. 화면 연결과 독립적으로 기존 DB 작업자
  제한과 소스 잠금을 적용하고 종료 시 취소한다. 슬롯 대기는 즉시 취소하고 실행 중인 작업은
  작업자가 파일과 연결을 정리할 때까지 기다린다. 읽기 전용 연결에서 승인 SQL을 재검증하고
  단일 커서를 순차 처리한다. MySQL은 비버퍼 커서, Oracle은 기존 참조 검사와 제한된 일괄 읽기를
  사용한다. MySQL은 서버의 기본 실행 시간 제한을 유지한다. MySQL 읽기와 Oracle 호출의 개별
  제한 시간은 180초다. 행 수에 비례하는 메모리나 브라우저 전송이 없다. 임시 파일에 기록 후 동기화하고
  성공 시에만 최종 이름을 게시한다. 취소·오류 시 임시 파일을 정리한다.
- CSV는 UTF-8 BOM, 헤더, 수식 방지, NULL은 빈 칸이다. JSONL은 UTF-8 한 행 한 객체로
  값은 문자열 또는 null이며 중복 열 이름은 거절한다. 바이너리는 0x 접두어의 16진수다.
  표시용 셀 잘림을 적용하지 않는다. 외부 파일, 객체형 등 지원하지 않는 값과 지원 범위를
  넘는 대형 셀은 명시적으로 실패한다.

### 12.10 SQL 작업 공간

한 소스에서 SQL 탭을 최대 8개 열고 탭마다 입력, 검증 초안, 파라미터 값, 오류와 최근 결과를
메모리에 분리한다. 확인·조회·에이전트 작업 중에는 탭을 잠근다. 소스를 전환하면 소스 ID별로 편집 SQL과 선택 위치만 기억한다. 승인 후 시도한 조회의 이력은 소스 ID별로 현재 화면 세션에만 최대 100건 유지한다.
결과와 입력한 파라미터 값은 이력과 즐겨찾기에 넣지 않는다. SQL 원문에 직접 쓴 값은 포함된다.
이력·즐겨찾기는 새 탭에서 열고 실행에는 기존 검증과 확인을 다시 거친다.
전체 탭의 결과와 실행 계획은 합계 120만 셀·2,000만 UTF-16 코드 단위까지 보관한다.
재조회 실패 또는 보관 한도 초과 시 기존 결과를 유지하고 새 결과가 표시되지 않았음을 알린다.
탭이 가득 차면 최근 에이전트 초안 한 건의 SQL과 형식이 있는 파라미터 값만 메모리에 보관한다.
빈자리가 생겨 대기 초안을 열면 기존 초안 ID는 재사용하지 않고 실행·내보내기 전에 재검증한다.

- 재시작 복원은 소스별 기본 꺼짐이다. 인증된 PUT /api/studio/db/sources/{source_id}/tabs
  {tabs:{sql:string[],selected:number}|null,generation:number|null} → {generation:number}.
  최초 요청은 generation=null이며 저장·해제 시 서버가 소스별 번호를 1씩 올린다.
  해제 시 SQL은 삭제하고 번호만 남긴다. 클라이언트는 늦게 도착한 이전 번호의 응답을 무시한다.
  저장·해제 요청의 generation이 현재 값과 다르면 409로 거절한다. 소스 목록을 새로 고치면
  편집 중인 SQL을 유지하고 다른 저장본과 충돌 시 명시적으로 저장할 때까지 자동 저장을 멈춘다.
  켜면 1~8개 SQL 원문(각 16,000자 이내)과
  선택 인덱스(0부터)를 studio.json의 db_tabs에 평문 저장하고 GET /sources와 변경 없는 소스 편집 응답의 선택 필드 tabs·tab_generation으로
  반환한다. 소스 삭제·revision 변경 시 번호와 탭을 제거한다. 파라미터 입력값, 결과, 실행 승인과
  초안 ID는 복원하지 않는다. 복원 후 다시 검증한다.
- 자동 완성은 SQL 키워드와 현재 소스에서 탐색한 테이블·열만 로컬에서 제안한다.
- 결과 표 정렬·열 필터·열 고정·범위 복사·셀 상세는 브라우저에서 수행한다. CSV는 현재
  필터와 표시 순서를 적용하며 분석과 비교는 원래 수신한 결과를 사용한다.
- 인증된 /api/studio/db/sources/{source_id}/favorites에 GET → Favorite[], POST
  {name,folder,sql} → Favorite, 하위 /{id}에 PUT {name,folder,sql} → Favorite,
  DELETE → 204. Favorite은 {id,name,folder,sql}이다. 명시적으로 저장한 SQL만 studio.json에
  소스별로 보관한다. 소스 삭제 시 함께 지운다. 에이전트에는 이 API와 이력을 제공하지 않는다.
- POST /drafts와 /export-drafts는 선택적 parameters를 받는다. SQL의 :name에 해당하는
  {name:{type:"text"|"number"|"date",value:string}} 형식이다. 서버에서 값 위치만 허용하고
  형식 검증 후 리터럴로 변환해 기존 SELECT 검증을 적용한다. 식별자나 SQL 조각을 받지 않는다.
  Draft의 input_sql은 입력 템플릿을 보존하고 sql은 실제 승인 대상이다. 값을 바꾸면
  초안을 무효화한다. Oracle 날짜 파라미터는 세션의 달력 설정에 영향을 받지 않도록 ANSI DATE
  리터럴로 렌더링한다. Oracle DUAL의 상수 투영에는 음수와 ISO 날짜 리터럴도 허용한다.
  실행·내보내기는 기존 일회용 초안 계약을 따른다.
- 결과 비교는 다른 탭의 결과를 기준으로 사용자가 선택한 키로 추가·삭제·변경을 구분한다.
  차트, 피벗, 통계와 비교는 현재 표시용 결과만 브라우저에서 처리하고 잘림 여부를 알린다.
