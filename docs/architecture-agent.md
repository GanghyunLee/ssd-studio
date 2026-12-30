# §6 Provider, 대화, 도구, 위임, Local LLM

[아키텍처와 전체 계약 목록](architecture.md)

- [연동과 Provider](#6-agent-연동) · [도구](#61-agent-tool) · [질문·계획](#62-질문계획할-일) · [추론 표시](#63-추론생각-표시) · [위임](#64-작업-위임과-fixture-검증)
- [지침과 스킬](#65-지침과-스킬) · [Local LLM 메모리](#66-local-llm-작업-메모리) · [끼어들기](#67-실행-중-끼어들기) · [도구 검색](#68-local-llm-도구-검색)

## 6. Agent 연동

`frontend/src/components/agent/AgentChat.tsx`는 대화 패널을 구성한다. 같은 디렉터리의 `useAgentChatClient.ts`는 HTTP 요청과 실행 이벤트를 처리하고, `useAgentRuntime.tsx`는 제공자별 모델 목록과 저장된 실행 옵션을 동기화한다.

- `이번 대화 $`는 같은 워크스페이스·제공자의 같은 대화에서 agent-loom이 보고한 비용을 누적한다. SQLite에 비용 이벤트를 먼저 저장해 재시작 후 복원하고, 재연결 시 이미 저장된 비용은 다시 더하지 않는다. 비용을 보고하지 않는 실행은 기존 합계를 유지한다.
- Claude 채팅에는 대화 비용과 별도로 GatewayCLI 사용액과 한도를 `$12.34/$50.00(25%)` 형식으로 표시한다. 인증된 `GET /api/studio/agent/gateway-budget`는 Windows Studio 서버에 설치된 `C:\Program Files\GatewayCLI\statusline.exe`에 빈 JSON 객체를 보내고, 상태줄에서 이 형식으로 단독 표시된 필드만 읽어 `{used_usd, limit_usd, used_percent}`로 돌려준다. 파일이 없거나 해당 필드를 읽지 못하면 `null`이며 화면에는 표시하지 않는다. 실행 경로와 입력은 고정이며 상태줄 원문은 노출하지 않는다. 조회 결과는 서버 프로세스에서 15초 재사용하며, 활성 Claude 채팅은 열릴 때와 30초 간격으로 조회한다.
- 채팅 입력창 위의 컨텍스트 표시에는 agent-loom의 공통 미터를 사용한다. 주 모델의 최근 호출 사용량과 한도(`context_usage` 또는 모델 설정), Local LLM의 입력 예산이 있으면 해당 기준의 사용 비율을 막대와 백분율로 표시한다. 마우스를 올리면 `컨텍스트 35.7k 토큰`처럼 사용량을 보여 준다. 한도를 알 수 없으면 토큰 수만 표시한다. Codex는 SDK가 보고한 한도를 쓰며 보조 요약 호출은 반영하지 않는다. Claude는 SDK 결과에 주 모델의 한도가 없으면 같은 턴의 `Stop` 훅에 실린 한도를 쓴다.
- Codex와 Claude 구독 사용 중에는 채팅 입력창 위 컨텍스트 표시 왼쪽에 같은 막대와 백분율 형식으로 주간 사용량을 표시한다. 열린 패널에서 agent-loom의 `/api/runtime/subscription-usage`를 조회한다. Codex는 계정의 7일 한도를 읽고, Claude는 같은 Runtime의 구독 실행에서 받은 전체 모델 7일 한도 이벤트를 사용한다. 공급자가 값을 제공하지 않으면 표시를 숨긴다.
- `AgentHub`: (workspace_id, provider_id)별로 런타임, `AgentService`, FastAPI 앱을 지연 생성한다. 세션은 [§3.2의 SQLite 경로](architecture.md#32-service-api)에 저장한다.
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

`agent/tools.py`는 도구 등록과 개별 입력·실행을 담당한다. `agent/tool_output.py`는 승인 카드의 표시 문자열, 명령 결과와 오류 안내를 만든다.
모델 조회와 데이터 계획도 쓰는 `policy_for`는 `agent/capabilities.py`에서 등록된 도구의 권한만 모은다. 이 함수는 셸과 산출물 도구 구현을 불러오지 않는다.

`agent/command_tool.py`의 `CommandTool`은 승인과 실행 직전에 같은 방식으로 `CommandCall`을 구성하고 `command_policy.py`의 판정을 적용한다. 공유 터미널 입력의 누적·제어 키 해석은 `agent/terminal_input.py`에 둔다. 승인 판정 시 `TerminalInputs.has_lines`가 참일 때만 종료된 터미널의 입력 기록을 정리한다. 기록 한도를 초과한 경우에는 정리 여부와 무관하게 모든 줄을 계속 알 수 없는 상태로 본다(7.6).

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
