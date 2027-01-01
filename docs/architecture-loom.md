# §1–2 agent-loom 의존성과 chat-ui 확장

[아키텍처와 전체 계약 목록](architecture.md)

## 1. agent-loom 연동 범위

| 영역 | SSD Studio의 사용 범위 |
|---|---|
| Python | uv workspace의 `agent-loom-core/openai/claude/mcp/network`, `agent-loom-server`(FastAPI REST+SSE), `agent-loom-desktop` |
| Provider | Codex(`CodexRuntime`), Claude(`ClaudeCodeRuntime`), Local LLM(`LocalLLMRuntime`), OpenAI 호환(`OpenAICompatibleProvider`+`LoopAgentRuntime`). [설정과 수명](architecture-agent.md#6-agent-연동) |
| FastAPI | `create_app(ComposedService, Authenticator, ServerSettings)`, `create_api_router`와 [마운트 계약](architecture.md#44-agent) |
| React | `@agent-loom/chat-ui`의 `ChatPanel`, `RuntimePicker`, `createHttpAgentClient`. 전역 CSS 없이 컨테이너 크기에 맞춘다. |
| 테스트 | Mock은 테스트 전용이다. `agent_server`의 날씨 도구·용어집과 `frontend/apps/web` 데모를 가져오지 않는다. |

## 2. Repository 분리

### 2.1 의존 규칙

- `ssd-studio → agent-loom` 단방향. agent-loom은 SSD/스토리지/터미널 개념을 알지 못한다.
- Python: `pyproject.toml`의 `[tool.uv.sources]`에서 `../agent-loom/packages/*`, `../agent-loom/apps/server`를 `editable = true` path source로 참조한다.
- React: `frontend/package.json`에서 `"@agent-loom/chat-ui": "file:../../agent-loom/frontend/packages/chat-ui"`. Vite에 `resolve.dedupe: ["react","react-dom"]`와 `server.fs.allow`를 설정한다. agent-loom `frontend/`에서 `npm install`이 선행되어야 한다.
- agent-loom 코드를 복사하지 않는다. 범용으로 쓸 수 있는 기능이 부족하면 agent-loom에 추가한다.

### 2.2 agent-loom의 범용 기능

| 항목 | 내용 |
|---|---|
| 호스트 Tool 승인 | `Tool`·`ToolRegistry`·`ToolPolicy` 기반. `Tool.approval(args, ctx)` 훅. Loop/Local 런타임과 Claude 런타임이 같은 승인 게이트를 사용. `force` 승인은 bypass 모드에서도 요청 |
| Claude 호스트 Tool | `ClaudeRuntimeConfig.tools/tool_policy` → in-process SDK MCP 서버로 노출 |
| 프롬프트 계층화 | 기본 Agent Prompt + 호스트 도메인 지시 조합 헬퍼(Loop/Local). Claude는 `claude_code` preset에 추가한다. |
| Workspace 파일 Tool | 루트 디렉터리에 갇힌 read/write/edit/list/search Tool (Loop/Local용 범용 코딩 Tool) |
| 세션 목록 | `SessionStore.list`(메모리/SQLite), `GET /api/sessions`, chat-ui 대화 기록 UI |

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
- `open`·`onOpenChange`: 호스트가 팝업 열림을 제어한다. Provider 전환 시 같은 패널에서 팝업을 열린 채로 두고 새 저장 키로 모델 목록과 선택을 읽는다.
- `focusOnOpen`: 열릴 때 포커스 대상이다(`"model"` | `"provider"` | `"provider-row"`). 전환한 뒤에는 사용자가 누른 탭이나 Provider 행에 포커스를 둔다.
- `catalog: null`과 `status`·`error`·`onRetry`: 모델 설정을 불러오는 중이거나 실패했거나 없을 때도 팝업이 열려서 다른 Provider로 바꿀 수 있다.
