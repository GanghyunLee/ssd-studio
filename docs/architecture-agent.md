# §6 Provider, 대화, 도구, 위임, Local LLM

[아키텍처와 전체 계약 목록](architecture.md)

- [사용량과 비용](#사용량과-비용) · [Provider 설정](#agenthub와-provider-설정) · [Local LLM](#local-llm-설정-파일) · [시스템 지시](#시스템-지시와-슬래시-명령) · [병렬 작업과 전환](#병렬-작업과-전환) · [프로젝트 트리](architecture.md#34-프로젝트-트리)
- [도구와 위임](architecture-agent-tools.md) · [지침과 스킬](architecture-agent-tools.md#65-지침과-스킬) · [메모리](architecture-agent-tools.md#66-local-llm-작업-메모리) · [도구 검색](architecture-agent-tools.md#68-local-llm-도구-검색)
- [질문·계획](architecture-agent-chat.md#62-질문계획할-일) · [추론 표시](architecture-agent-chat.md#63-추론생각-표시) · [끼어들기](architecture-agent-chat.md#67-실행-중-끼어들기) · [워크트리 이동](architecture-agent-chat.md#새-워크트리로-대화-이동)

## 6. Agent 연동

`frontend/src/components/agent/AgentChat.tsx`는 대화 패널을 구성한다. 같은 디렉터리의 `useAgentChatClient.ts`는 HTTP 요청과 실행 이벤트를 처리하고, `useAgentRuntime.tsx`는 제공자별 모델 목록과 저장된 실행 옵션을 동기화한다.

### 사용량과 비용

- `이번 대화 $`는 같은 워크스페이스의 같은 대화에서 agent-loom이 보고한 비용을 누적한다. SQLite에 비용 이벤트를 먼저 저장해 재시작 후 복원하고, 재연결 시 이미 저장된 비용은 다시 더하지 않는다. 비용을 보고하지 않는 실행은 기존 합계를 유지한다.
- Claude 채팅에는 대화 비용과 별도로 GatewayCLI 사용액과 한도를 `$12.34/$50.00(25%)` 형식으로 표시한다. 인증된 `GET /api/studio/agent/gateway-budget`는 Windows Studio 서버에 설치된 `C:\Program Files\GatewayCLI\statusline.exe`에 빈 JSON 객체를 보내고, 상태줄에서 이 형식으로 단독 표시된 필드만 읽어 `{used_usd, limit_usd, used_percent}`로 돌려준다. 파일이 없거나 해당 필드를 읽지 못하면 `null`이며 화면에는 표시하지 않는다. 실행 경로와 입력은 고정이며 상태줄 원문은 노출하지 않는다. 조회 결과는 서버 프로세스에서 15초 재사용하며, 활성 Claude 채팅은 열릴 때와 30초 간격으로 조회한다.
- 채팅 입력창 위의 컨텍스트 표시에는 agent-loom의 공통 미터를 사용한다. 주 모델의 최근 호출 사용량과 한도(`context_usage` 또는 모델 설정), Local LLM의 입력 예산이 있으면 해당 기준의 사용 비율을 막대와 백분율로 표시한다. 마우스를 올리면 `컨텍스트 35.7k 토큰`처럼 사용량을 보여 준다. 한도를 알 수 없으면 토큰 수만 표시한다. Codex는 SDK가 보고한 한도를 쓰며 보조 요약 호출은 반영하지 않는다. Claude는 SDK 결과에 주 모델의 한도가 없으면 같은 턴의 `Stop` 훅에 실린 한도를 쓴다.
- Codex와 Claude 구독 사용 중에는 채팅 입력창 위 컨텍스트 표시 왼쪽에 같은 막대와 백분율 형식으로 주간 사용량을 표시한다. 열린 패널에서 agent-loom의 `/api/runtime/subscription-usage`를 조회한다. Codex는 계정의 7일 한도를 읽고, Claude는 같은 Runtime의 구독 실행에서 받은 전체 모델 7일 한도 이벤트를 사용한다. 공급자가 값을 제공하지 않으면 표시를 숨긴다.

### AgentHub와 Provider 설정

위임이 끝난 자식은 부모의 원래 SQLite 파일에서 부모의 최종 상태와 함께 한 트랜잭션으로 저장한다. 저장 전에는 같은 WorkspaceHistory에서 ID로 읽을 수 있다. Provider 전환 후 다른 마운트에서 위임하면 자식의 `delegation_origin`에 실행 마운트의 파일 이름을 기록한다. 이 값은 조회 범위를 비교할 때만 쓴다. 기존 자식의 조회 범위는 파일 위치로 판단한다. 실행 마운트 외부에서 자식을 읽으려면 실제 부모 ID와 일치하는 `X-Studio-Parent-Session`이 필요하다.

- `AgentHub`: (workspace_id, provider_id)별로 런타임, `AgentService`, FastAPI 앱을 지연 생성한다. 세션은 [§3.2의 SQLite 경로](architecture.md#32-service-api)에 저장한다. Provider 전환 후에도 `ProviderSessions.consume_continuation`은 원래 세션 파일에서 agent-loom의 재개 지점만 비운다. 이후 저장이 실패하면 다음 실행은 마지막으로 저장된 대화에서 시작한다.
  - 종료 호출은 같은 정리 작업을 기다린다. 호출 하나가 취소되어도 런타임 정리와 진행 중이던 SQLite 초기화가 끝난 뒤 취소를 전달한다. 그래야 앱 종료 스택이 터미널과 데이터 서비스를 먼저 닫지 않는다.
  - 네 종류 모두 agent-loom의 `build_agent_service`와 `create_app`으로 조립한다. 설정은 `providers.yaml`(과 아래 `local-llms/` 디렉터리)에서만 오며 `AGENT_*` 환경 변수와 `.env`는 읽지 않는다.
  - 앱은 최대 8개를 유지하고, 넘으면 열린 HTTP 요청이 없고 `AgentService.has_pending_work()`가 거짓인 앱부터 닫는다. 요청이 끊긴 뒤에도 Run과 세션 삭제가 끝날 때까지 앱 교체와 재생 기록 이전을 보류한다. 빌드를 기다리던 요청이 모두 취소되어도, 빌드가 끝나면 유지 한도를 적용한다. `providers.yaml`(또는 Local LLM YAML, `local-llms/`의 파일)이 바뀌면 해당 앱을 유휴일 때 다시 만들고, 항목이 없어졌으면 유휴 앱을 닫고 404다. Provider가 바뀌거나 지워져도 재연결 유예 중인 Run의 상태 조회·재연결·승인·취소 요청은 기존 앱에 닿는다.
  - Run 한도는 6시간이고 공통 `max_steps`는 50이다. SSD·Dev의 Codex 주 대화와 Studio 관리 Codex 자식은 자체 셸·파일 변경(`codex_max_native_calls="unlimited"`)과 각 프로필에 등록된 모든 호스트 도구(`codex_unlimited_tools`)의 호출 횟수를 제한하지 않는다. 도구별 권한과 승인 정책은 유지한다. 자식은 별도 임시 세션에서 호스트 도구 없이 Codex 자체 셸을 읽기 전용으로 쓴다. 이 설정은 Local LLM 위임과 대화 압축에는 적용하지 않는다.
  - Local LLM 대화(Dev·SSD·DB·Excel)와 Local 위임은 agent-loom 3.9의 `use_local_steps` 또는 `use_config_steps`를 켠다. [Pi](https://github.com/earendil-works/pi/blob/d5c6ac060b2949b62a0ff274da7e27fb10ed0cbb/packages/agent/src/agent-loop.ts#L188-L327)처럼 도구 호출이나 추가 지시가 있으면 50단계 이후에도 계속한다. [OpenCode](https://opencode.ai/docs/agents/#steps)처럼 Local YAML 최상위에 양의 정수 `steps`를 지정하면 마지막 단계는 도구 없는 답변 전용이고 새 사용자 지시를 반영하면 처음부터 센다. 같은 도구와 인자가 세 번 연속 나오면 실행 전에 별도로 확인한다. 거절·만료·승인 채널 부재 시 남은 호출을 실행하지 않고 결과를 요약한다. Run 시간과 수동 압축 한도는 유지한다.
  - Codex는 App Server의 `turn/completed` 상태로 성공과 실패를 구분한다. 사용자 중지나 시간 만료 시 진행 중인 턴에 `turn/interrupt`를 요청하고 응답이 없으면 연결을 닫는다. 승인·질문·계획 카드 대기도 6시간에 들어간다(6.2). 스트림은 작업 출력이 없는 동안에도 SSE keepalive를 보낸다.
- Provider는 `providers.yaml`에서 읽는다. `codex`(Codex SDK), `claude`(CLI 존재 시 사용 가능), `local`(Local LLM YAML), `openai`(base_url, model, API 키 환경 변수 이름). API 키 값은 파일에 저장하지 않는다.
  - 파일이 없으면 주석이 달린 기본 파일(`codex`, `claude` 순)을 만든다. 항목: `id`, `kind`, `label?`, `enabled?`와 종류별 필드(`claude`: `cli_path?`, `api_key_env?`, `auth?`, `setting_sources?` / `local`: `config` / `openai`: `base_url`, `model`, `models?`, `api_key_env` 또는 `no_api_key: true`).
  - Codex는 기존 기본 파일에도 보이도록 이전 버전의 기본 파일만 읽을 때 메모리에서 앞에 추가한다. 사용자가 편집한 파일에는 `- {id: codex, kind: codex}`를 직접 추가한다. 기존 선택과 세션은 유지한다. PATH의 Codex CLI와 그 CLI의 ChatGPT 로그인을 쓴다. Windows에서는 PATH의 `codex.exe` 또는 PATH의 `codex.cmd`와 함께 설치된 공식 npm 패키지의 `codex.exe`를 실행한다. 인증되지 않은 경우 `codex login`을 안내하고 API 키로 전환하지 않는다.
  - Claude는 `cli_path`가 있으면 지정한 CLI를, 생략하면 PATH 또는 Claude Code 기본 설치 위치에서 찾은 CLI를 쓴다. 계정 조회와 모델 조회, Run은 검증한 CLI 경로를 사용한다. Studio는 소스 실행과 Windows 배포 모두 agent-loom의 시스템 CLI 전용 모드를 사용한다. 설치된 CLI를 찾을 수 없으면 Provider에서 그 이유를 표시한다.
  - Claude의 모델 선택에서 agent-loom은 CLI가 알려 준 계열 이름에 확인된 버전을 표시한다. [Opus 5.6·Sonnet 5.6](https://code.claude.com/docs/en/model-config)은 Claude Code 2.1.354 이상과 지원 계정이 필요하다. CLI가 목록을 반환하면 해당 목록의 모델과 옵션만 사용하고, 목록을 읽지 못할 때 쓰는 기본 목록에는 두 모델과 기존 5.5 모델을 함께 둔다. 구버전 CLI에서는 이 기본 목록의 5.6을 비활성화하고 업데이트를 안내한다. 모델 설정에서 직접 추가하거나 이름을 바꾼 항목은 유지한다.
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

### Local LLM 설정 파일

- 설정 화면(Provider)에서 추가하는 Local LLM은 사용자가 주석을 달아 고치는 `providers.yaml`을 다시 쓰지 않고 `<data>/local-llms/<id>.yaml`에 agent-loom Local LLM YAML 그대로 둔다(`agent/local_llms.py`, REST는 4.2).
  - Local LLM의 모델 목록 조회와 채팅 요청에서 HTTP 401·403을 받으면 agent-loom이 요청 종류, 상태 코드, 클라이언트의 API 키 설정 여부를 구분해 안내한다. 거부된 요청이 클라이언트에 설정된 프록시를 거쳤으면 이를 표시한다. 키 값이나 서버 응답 원문은 표시하지 않는다.
  - 파일 하나가 `kind: local` Provider 하나다. id는 파일 이름(`.yaml` 제외), 이름은 YAML의 `label`(없으면 id)이다. 목록에는 `providers.yaml` 항목 다음에 파일 이름 순으로 붙고 `managed: true`다. `.yaml`이 아닌 파일과 `.`으로 시작하는 파일(쓰는 중인 임시 파일)은 보지 않는다.
  - 파일 이름이 id 규칙에 맞지 않거나, 다른 Provider id와 겹치거나(대소문자 무시. Windows에서 대화 기록 DB 이름이 겹치지 않게), 키 값으로 보이는 필드(`providers.yaml`과 같은 이름 목록, 어느 깊이든)가 있으면 그 파일은 `available: false`인 오류 항목이 된다. 겹친 쪽이 앞의 항목을 가리지 않는다. 목록의 id가 겹치지 않게 id가 겹친 파일과 이름이 규칙에 맞지 않는 파일의 항목 id는 `managed-N`이다(겹친 파일의 `local_llm_id`는 파일 이름 그대로, 이름이 맞지 않는 파일에는 없다). 키 값 필드가 있는 파일은 파일 이름을 id로 쓴다.
  - `providers.yaml`을 지금 읽지 못하면(편집 중 문법 오류, 저장하는 순간의 잠금) 마지막으로 읽은 `providers.yaml`의 id와 겹치는지 본다. 이 서버 실행 중 한 번도 읽지 못했으면 겹치는지 알 수 없으므로 관리 파일은 모두 `available: false`다. 파일이 잠깐 깨진 사이에 관리 파일이 `claude` 같은 id를 차지해 메시지가 다른 서버로 가지 않게 하기 위함이다.
  - 파일을 열지 못하면(백신·인덱서·편집기가 잠깐 잠근 경우 등) 내용(`api_key_env`)을 모르므로 그 파일 이름을 id로 쓰는 `available: false` 오류 항목이 되고, 파일이 바뀌지 않아도 다음 요청에서 다시 읽는다(7.10).
  - 사용 가능 여부는 `providers.yaml`의 `local` 항목과 같다(agent-loom 로더로 읽힐 것). 파일을 추가·수정·삭제하면 `providers.yaml`을 바꾼 것과 같이 다음 요청부터 반영된다. 설정 화면이 파일을 바꾸면 서버가 바로 다시 읽는다(키 보호, 7.10).
  - 만들기·고치기는 같은 디렉터리의 임시 파일에 쓰고 agent-loom 로더로 검증한 뒤 바꾼다(만들기는 하드 링크로 기존 파일을 덮어쓰지 않는다). 지워도 대화 기록 DB는 남는다.
  - 화면에서 고칠 수 있는 것은 이 디렉터리의 파일뿐이다. `providers.yaml`의 `local` 항목은 화면에 "providers.yaml에서 관리"로 읽기 전용으로 보인다. 기본 `providers.yaml`의 안내 주석(새로 만들 때만)은 설정 화면에서도 Local LLM을 추가할 수 있다고 알린다.

### 시스템 지시와 슬래시 명령

- Studio 공통 시스템 지시는 내부 추론과 도구에 쓰는 설명, 위임 작업을 간결한 영어로 작성하도록 요청한다. 사용자가 따로 언어를 지정하지 않으면 답변·진행 상황·질문·승인 안내는 사용자의 입력 언어를 따른다. 코드·경로·검색어·식별자·데이터·인용문은 원문을 유지한다. Dev·SSD·DB·Excel의 모든 Provider에 적용하며 서버가 반환한 추론이나 도구 출력을 번역하지 않는다. 주 에이전트의 시스템 프롬프트는 다음 순서로 구성한다.
  - Claude는 Claude Code preset 뒤에, Local/OpenAI는 agent-loom 기본 Agent Prompt 뒤에 SSD Studio 지시를 붙인다.
  - `agent/prompts/domain.md`의 Identity → System 순으로 역할과 장치 안전 원칙, 실행 환경 및 도구 사용 규칙을 제시한다. System 안에 미구현 기능 안내, 위임 조건과 Provider별 도구 지시(`claude.md`, `codex.md`, `local.md`, OpenAI 호환은 `loop.md`)를 넣는다.
  - Local LLM 주 채팅의 `local.md`는 도구 검색과 호출을 분리하고, SSH 작업 요청 시 Workspace 파일 확인, 등록된 환경과 터미널 선택, 셸 준비 상태 확인, `exec_command.stdin_file` 전송과 검증, 대화형 실행과 터미널 결과 확인을 안내한다.
  - `agent/prompts/workflow.md`의 Doing tasks → Proactiveness → Tone and style → Output efficiency 순으로 작업 절차와 자율 행동 범위를 정하고, 응답 지시를 SSD Studio 지시의 맨 끝에 둔다. 리뷰 지침은 모델에 따라 review.md 또는 review_local.md를 workflow.md의 {review} 위치에 넣는다. 자동 위임 지침은 System의 Delegation에 실제 제공 도구에 맞춰 넣는다.
  - Dev·SSD의 주 에이전트는 코드 리뷰 요청과 커밋 전 변경분 검토를 반드시 별도 컨텍스트의 허용된 서브에이전트에 맡긴다. 문서·설정·주석만 바뀐 커밋은 리뷰 요청이 없으면 생략할 수 있다. 리뷰 범위와 관련 경로만 전달하며 서브에이전트는 변경분과 호출부를 읽기 전용으로 검토한다. 직접 검토로 대체할 수 없다. 위임할 수 없거나 검토가 끝나지 않으면 사유를 알리고 커밋하지 않는다. 수정분도 독립 재검토를 거쳐 Critical/Major 지적이 모두 해소된 뒤에만 커밋한다.
  - [위임 대상과 Workspace 선택](architecture-agent-tools.md#64-작업-위임과-fixture-검증)은 Studio 도구와 Claude 자체 서브에이전트를 구분한다.
  - Local에서 도구 호출을 담은 응답이 출력 한도에 세 번 연속 잘리면 잘린 호출을 실행하지 않고 중단한다. 호출이 없는 출력 한도 종료는 재시도하지 않는다.
  - Runtime Context: `ContextProvider`가 매 턴 현재 호스트, 프로젝트, Workspace, 실행 환경, 터미널 목록(사용자가 보고 있는 터미널 표시), 산출물을 제공. 3,600자 이내로 자른다(Claude는 시스템 프롬프트와 Context를 합쳐 12,000자까지만 받는다)
- 구현되지 않은 기능(VM 전원·그래픽 에이전트 제어, 장치 식별 기반 보호)은 프롬프트에서 사용 가능하다고 안내하지 않는다. `/bootstrap`의 `features`에 에이전트 전용 제한을 더해 "이 빌드에 없는 기능" 절을 만든다. 동결건조는 사용자 전용이다.
- 슬래시 명령: chat-ui 기본 명령 `/clear`(새 대화)·`/compact`(대화 요약, agent-loom `docs/architecture.md` 16장)를 그대로 쓴다. 입력창 안내에 `/ 명령`을 넣고, `AgentChat`은 `compact` 스트림도 메시지 스트림처럼 `trackStream`으로 감싸 패널 활동에 넣는다.
  - Claude Code는 기존 세션의 `/compact`, Codex는 기존 스레드의 `thread/compact/start`를 사용한다. 재개할 수 없으면 별도 요약 요청을 보내지 않는다. 자동 압축 시점도 각 제공자가 결정한다.
  - Local LLM은 OpenCode와 Pi의 방식에 따라 수동·자동 압축 모두 최근 이력을 보존하고 그 앞부분을 도구 없이 한 번 요약한다. SQLite에는 요약과 경계를 기록하며 화면의 원문은 유지한다.

### 병렬 작업과 전환

- 작업 단위는 Workspace 안의 개별 대화다. 채팅 헤더의 `새 대화` 또는 `/clear`로 같은 Worktree와 Provider에서 별도 대화를 열 수 있고, 헤더 작업 메뉴에서 현재 프로젝트의 새 Worktree도 열 수 있다. 새 대화는 첫 메시지를 보낼 때 서버 세션을 만든다. API와 런타임은 Workspace·Provider별로 유지한다. 세션 조회·기록·동시 실행 제어는 같은 Studio의 Workspace 안에서 공유한다.
- 대화마다 채팅과 스트림이 따로 있다. 숨은 패널도 실행과 승인·질문·계획 대기를 유지한다. 승인·응답·중지는 해당 세션으로만 보낸다. 각 대화에는 별도 입력 초안이 있고, 모델 설정은 기존대로 Provider별로 저장한다. 같은 Worktree에서 연 대화는 작업 폴더와 터미널 목록을 공유한다. 로컬 서버가 실제로 동시에 추론할 수 있는 요청 수는 서버 설정과 자원에 달려 있다.
- 화면 시작 시 사용 가능한 Provider별로 모델 목록을 한 번씩 병렬 조회한다. Workspace나 대화가 없어도 동작한다. 네 Studio가 목록과 진행 중인 조회를 공유하며 창 포커스, 대화 전환, 선택창 열기는 조회를 유발하지 않는다. 서버는 Provider 설정별로 agent-loom ModelDiscoveryCache를 공유한다. 실행의 인증·권한과 실제 모델 검사는 각 런타임이 수행한다.
- Local LLM 실행 중에는 같은 Studio·프로젝트·Workspace·Provider의 새 대화도 실행 시작 시점의 목록을 사용한다. 모델 응답의 `previous_mounts`는 이전 설정을 사용하는 앱의 경로 목록이다. Dev·SSD의 `previous_mount_projects`는 이전 앱의 경로별 프로젝트 ID를 담는다. 새 창도 같은 프로젝트의 이 경로에서는 앱의 실행 옵션을 쓰며, 이전 앱이 남은 동안만 `GET /agent/models/{provider_id}/mounts`로 경로 목록과 revision을 확인한다. 같은 창에서 이 경로를 확인하는 활성 패널들은 Provider별로 3초 주기 타이머 하나를 공유한다. 조회 중에는 다음 주기를 건너뛴다. 경로 조회와 버전 변경에 따른 모델 목록 자동 조회는 각각 30초 안에 끝나지 않으면 취소하고 다음 주기에 경로를 다시 확인한다. 마지막 구독이 끝나면 타이머와 경로 조회를 취소한다. 마지막 실행 종료 후 최신 설정을 표시한다.
- 같은 브라우저의 다른 탭에는 모델 저장·새로고침과 Local LLM 설정 변경 시 storage 이벤트로 변경 사실만 알린다. Codex는 공유 모델 목록을 제공할 때 CLI 로그인 상태와 격리 지원 여부를 별도로 확인한다. 로그인 확인 실패 시 이전 모델 목록으로 전송하지 않으며 격리 지원이 없으면 DB·Excel에서도 전송을 차단한다.
- 설정 → 모델에서 제공자별 새로고침, 모델 ID 추가·수정, 표시 이름 변경과 변경 취소를 제공한다. 사용자 지정 항목만 studio.json에 Provider 종류와 ID별로 저장한다. Codex는 계정에서 확인한 ID만 선택할 수 있다. 설정에서 등록한 Local LLM의 모델 ID와 서버 연결은 모델 탭에서도 Provider 탭과 같은 YAML 편집기를 쓴다. Provider 설정을 다시 읽으면 변경된 구성을 반영한다. 진행 중인 대화는 종료 후 적용하며 대화와 초안은 유지한다. Local LLM에서 삭제한 모델이나 변경 전 기본 모델을 쓰던 대화는 새 기본 모델을 따르고 유효한 별도 선택과 권한은 유지한다.
- 모델 설정에서 모델이나 Provider를 바꿔도 현재 대화와 작성 중인 텍스트·이미지, 대상 그룹을 유지한다. 다음 메시지부터 선택한 모델이 저장된 대화와 요약을 참고한다. 제공자별 모델 설정은 따로 읽는다. 실행·승인 대기·복구·워크트리 이동 중에는 Provider 전환을 잠근다. 모델 목록에서는 부연 설명(`description`)을 생략하고 사용 불가 사유는 표시한다.
- 권한 모드가 있는 Provider는 모델 설정 팝업의 권한 섹션에 선택지를 표시한다. 권한 변경의 적용 시점과 승인 정책은 기존 규칙을 따른다.
- SSD·Dev에서 Claude의 기본 권한 모드는 `로컬 전체 권한`(`bypassPermissions`)이다. 자체 로컬 명령과 편집을 승인 없이 실행하며, 대상 그룹의 자체 셸 차단과 Studio 도구의 강제 승인은 적용한다. 기본 추론 강도는 모델이 지원하는 경우 `Medium`이다. 새 대화마다 로컬 전체 권한으로 시작하며 저장된 모델과 추론 강도는 유지한다. 플랜 선택은 현재 창의 대화 키별로 보관해 패널을 내렸다가 초안을 복원해도 유지한다.
- `AgentChat`은 메시지와 요약 스트림의 상태를 `agentActivity`에 보고한다. `ChatPanel.onRunStateChange`가 알려 주는 열린 승인·입력 요청이 하나라도 있으면 응답 대기, 그 밖의 진행 중인 스트림은 실행 중이다. 재연결로 복원한 요청도 포함한다. `run_completed`만 완료이며 `run_failed`와 예기치 않은 스트림 종료는 실패, `run_cancelled`와 사용자 중지는 취소다. SSD·Dev의 Codex는 재연결 시도 중에는 실행 상태를 유지한다. 같은 요청의 종료 이벤트를 실행 조회로 확인하면 그 결과를 따르고, 복구하지 못하면 대화 기록 재조회 성공 여부나 대상 PC 선택 등 입력창 상태와 관계없이 실패로 표시한다. 프로젝트 트리와 모델 설정에는 진행 중인 작업만 표시한다.
- 헤더 작업 메뉴에는 대화별로 프로젝트·브랜치 또는 Workspace, Provider, 최근 요청과 실행 상태를 표시한다. 현재 Workspace에서 열어 둔 유휴 대화와 작성 중인 초안도 선택할 수 있다. 새 대화는 첫 메시지를 보내거나 초안을 입력하면 메뉴에 나타난다. 저장된 대화의 제목은 대화 기록 목록에서 읽고, 제목이 없으면 세션 ID를 표시한다. 대화 기록에서 열려 있는 세션 ID를 고르면 기존 패널을 다시 연다. 유휴 패널이 보관 한도(4개)로 해제돼도 해당 대화나 초안으로 돌아갈 수 있다. 대화가 삭제되거나 Workspace가 제거되거나 유휴 Provider가 삭제되면 해당 작업 항목을 지운다. Workspace를 다시 고르면 마지막으로 본 대화가 열리며 기존에 저장된 세션 ID도 읽는다.
- SSD·Dev에서 헤더 버튼, `/clear`, 제스처로 새 대화를 열면 같은 Workspace·Provider의 완료·실패·취소된 작업과 유휴 대화를 작업 메뉴와 브라우저의 열린 세션 목록에서 정리한다. 실행 중이거나 응답을 기다리는 대화, 전송하지 않은 텍스트·이미지 또는 처리 중인 추가 지시가 있는 대화는 유지한다. Codex는 저장된 세션과 실행 상태를 조회하는 동안에도 패널을 유지한다. 서버의 대화 기록은 그대로 두며 기록 목록이나 좌우 제스처로 다시 열 수 있다.
- Codex와 Claude는 에이전트와 대화의 헤더, 작업 메뉴, 모델 선택에서 브랜드 아이콘을 표시한다. 아이콘은 로컬 에셋으로 제공하며, 이름과 실행 상태도 텍스트로 표시한다. chat-ui의 `ChatPanel.titleIcon`과 `RuntimeProviderGroup.icon`·`RuntimeProviderChoice.icon`은 호스트에서 선택적으로 전달하는 장식 이미지다. [Codex 앱 아이콘 출처](https://github.com/errhythm/ccswap/blob/main/docs/provider-logos.md), [Anthropic 미디어 자료](https://www.anthropic.com/press-kit)
