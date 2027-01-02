# §6 도구와 위임, 지침과 메모리

[전체 계약](architecture.md) · [Agent 연동과 Provider](architecture-agent.md) · [대화와 워크트리 이동](architecture-agent-chat.md)

- [§6.1 도구와 승인](#61-agent-tool) · [§6.4 위임](#64-작업-위임과-fixture-검증) · [안전 정책](architecture-safety.md)
- [§6.5 지침과 스킬](#65-지침과-스킬) · [§6.6 메모리](#66-local-llm-작업-메모리) · [§6.8 도구 검색](#68-local-llm-도구-검색)

## 6.1 Agent Tool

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

## 6.4 작업 위임과 fixture 검증

### 에이전트 팀

팀 메뉴는 첫 줄의 `@team [작업 방식 이름 · 안내 문장]`과 그 뒤의 빈 줄을 작업 방식 표시용으로 예약한다. 방식을 다시 고르면 대괄호 안의 안내 문장을 편집했더라도 이 형식의 첫 줄만 교체한다. 빈 줄이 사라졌거나 일반 요청으로 바뀌면 본문을 보존한다.

팀은 사용자가 명시한 한 요청에만 적용한다. 작성창의 팀 메뉴는 초안 맨 앞에 `@team`을 넣는다. 직접 `@team 작업 내용`을 입력해도 된다. 지원되는 일반 대화에서 전송할 본문의 첫 단어가 `@team`일 때만 `client_context.agent_team: true`를 보낸다. 예약 메시지도 실제 본문별로 판정한다. `@team`으로 시작하는 예약 메시지는 기존 Run에 끼어들지 않고 새 Run으로 전송한다. 사용자가 일반 예약 메시지에 **끼어들기**를 선택한 경우는 현재 Run에 대한 추가 지시이므로 그 Run의 팀 설정을 유지한다. 이 값은 작업 방식만 선택하며 권한·모델·대상에는 영향을 주지 않는다. 과거 대화, 서브에이전트 상한이나 자동 위임 설정으로 팀을 시작하지 않는다. 일반 요청에서는 기존의 적극적인 서브에이전트 위임, 병렬 조사와 필수 리뷰를 유지한다. Claude의 추가 역할과 Local의 역할 지정·순차 실행은 팀 요청으로 제한한다. 진행 표시의 묶음은 실행 방식에 영향을 주지 않는다. 팀 요청인 경우에만 서버가 현재 Provider의 고정된 역할·전달 지침을 `InstructionContextItem`으로 추가한다. 요청 본문이나 클라이언트가 보낸 문자열은 지침으로 삽입하지 않는다.

SSD·Dev 일반 채팅의 팀 작업은 [Pi의 역할과 세 가지 작업 템플릿](https://github.com/earendil-works/pi/tree/d5c6ac060b2949b62a0ff274da7e27fb10ed0cbb/packages/coding-agent/examples/extensions/subagent)과 [OpenCode의 조사 전용 에이전트](https://github.com/anomalyco/opencode/blob/v1.18.3/packages/opencode/src/agent/agent.ts)를 따른다. 자동 위임이 켜진 Codex·Claude·Local에서 작성창의 팀 메뉴로 요청문을 넣고 편집한 뒤 보낸다. 작업 방식을 다시 선택하면 이전에 넣은 방식을 교체한다. 병렬 조사, 조사 → 계획, 조사 → 계획 → 구현, 구현 → 독립 리뷰 → 수정 중에서 선택한다. 계획 모드에서는 읽기 전용 선택지만 제공한다. 대상 그룹과 격리 화면에는 제공하지 않는다. 선택 자체로 실행하거나 권한을 바꾸지 않는다. 리더가 현재 요청에 맞게 하네스 도구를 호출하며 앞 단계가 실패하면 중단하고 보고한다.

- Codex 팀은 조사와 구현 모두 네이티브 `spawn_agent`와 `wait_agent`로 실행한다. 별도의 병렬 Codex 도구를 등록하지 않는다. 기존 격리된 단건 검토와 사용자가 허용한 다른 모델로의 위임은 별도 기능이다.
- Claude 팀은 네이티브 `Agent`의 `studio-scout`, `studio-planner`, `studio-reviewer`, `studio-worker`를 쓴다. 앞의 세 역할은 파일 조회만 허용한다. 모든 역할은 부모 모델을 상속한다.
- Local은 선택 모델의 읽기 전용 자식에게 조사·계획·리뷰를 맡기고 리더가 구현한다. `delegate_parallel.tasks`는 기존 문자열과 Pi 형식의 `{agent, task}`를 지원한다. `delegate_chain.chain`은 역할을 지정한 1~8단계이며 `{previous}`로 직전 결과 요약을 전달한다. agent-loom의 `DelegationBatch(chain=True)`가 순서대로 실행하고 실패·출력 누락·취소 시 후속 단계를 실행하지 않는다. 구현 후 리뷰는 reviewer 한 단계로 요청한다. 역할은 scout, planner, reviewer로 제한한다. 자식에게는 현재 Workspace 파일 조회 도구만 제공한다.
- Pi의 병렬 진행 표시처럼 같은 차례의 팀원을 시작 순으로 묶어 진행 상황을 표시한다. 실패와 중단도 남긴다. 기록 열기는 Studio가 실제로 세션을 보유한 자식에만 제공한다.

`맡기기`를 펼치면 자식의 모델명(`model`)과 맡긴 지시문(`instruction`)을 표시한다. 줄바꿈은 유지하고 일반 텍스트로 표시한다. 실행 중과 저장된 대화에 같은 규칙을 적용한다. 모델명이 없으면 기존 출처를 표시하고, 기록에 없는 지시문은 생략한다. Studio 자식의 실행 기록은 별도로 열 수 있다.

- 일반 채팅 앱을 만들 때 자동 위임 설정을 한 번 확정한다. 이 설정만 바뀌면 다음 실행을 시작할 때 유휴 앱을 다시 만든다. 재접속과 이벤트 조회에는 기존 앱을 유지한다. 다른 대화가 먼저 시작되면 같은 프로젝트와 Workspace 경로를 확인한 뒤 기존 앱의 재생 기록과 워크트리 추적 상태를 새 앱에 넘긴다. 기록 만료 시각과 DB·Excel의 격리 앱 수명은 바뀌지 않는다.

- 개발 검증 시 `AGENTS.md`의 비용 제한을 따른다. 네이티브 자식 요청은 Studio가 첫 추론 전에 런타임 모델과 요청 본문의 `options.model`을 모두 확인할 수 없으므로 실제 추론으로 검증하지 않는다. Codex App Server의 설정 확인과 Claude SDK 초기화까지만 실제 CLI로 확인하고, 분담·완료·취소 테스트는 모의 전송으로 수행한다. 사용자 대화에서 선택 가능한 모델은 §6.1을 따른다.
- SSD·Dev 일반 채팅에서 `auto_delegate`가 켜져 있으면 리더는 독립된 작업을 먼저 분리해 같은 Provider 안에서 병렬 위임한다. 단순하거나 선행 작업에 의존하는 경우, 사용자 거부, 대상 그룹은 제외한다. 파일 소유 범위를 나눠 충돌을 피하고 결과를 모아 검증한다. Local은 읽기 전용 조사와 구현안을 맡긴다. 끄면 자동 위임 지침과 Studio가 추가한 작업자 구성을 제외한다. 명시적 위임과 필수 리뷰는 유지한다. 기존 앱은 유휴 시 설정을 갱신한다.
- SSD·Dev 일반 채팅의 모델 선택창에서 동시 실행 상한을 정한다. 브라우저에서 대화 ID별로 기억하고 Provider를 바꿔도 유지한다. 새 대화는 3개다. 전송 전에는 초안과 함께 상한을 보관하고 첫 메시지에 세션 ID가 발급되면 그 ID로 저장한다. 다음 요청의 `client_context.max_subagents`에 1~8의 정수를 보내며 생략하면 서버에서도 3을 쓴다. 자동 위임 해제, 대상 그룹, DB·Excel 등 위임이 제한된 화면에서는 슬라이더를 숨긴다.
- 네이티브 위임의 동시 실행 상한은 Claude Code의 `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`와 Codex 스레드의 `agents.max_concurrent_threads_per_session`으로 지정한다. Local 병렬 작업의 초과분은 대기한다.
- Codex는 로컬 전체 권한의 주 대화에서 MultiAgent V2의 `multi_agent_mode_hint_text`를 설정해 리더가 `spawn_agent`로 병렬 작업을 시작하고 `wait_agent`로 결과를 기다리도록 한다. 사용자 추론 강도는 유지한다. 기본 자식 모델은 Sol로 지정하고 모델 선택 인자와 동적 호스트 도구 상속은 끈다. 네이티브 자식의 실행과 권한은 CLI가 관리한다. 자식의 실제 모델과 도구를 Studio가 첫 추론 전에 독립적으로 확인할 수는 없다. 격리 실행·대상 그룹·압축에는 적용하지 않는다.
- Claude는 한 응답에서 여러 `Agent` 호출로 독립 작업을 병렬 실행한다. 플랜에서는 모든 역할에 파일 조회만 허용한다. 그룹과 격리 실행에는 작업자를 등록하지 않는다. 셸 정책과 백그라운드 대기는 기존 경로를 사용한다.
- `delegate_parallel`은 자동 위임을 켠 Local 주 대화에만 등록한다. `tasks`는 현재 Workspace의 독립적인 읽기 전용 목표로 2~8개다. 다른 Provider나 Workspace를 지정할 수 없고 Local은 파일 조회만 허용한다. 한 번에 한 묶음을 실행하고 입력 순서대로 자식별 결과를 JSON 배열로 반환한다. 개별 실패도 기록한다.
- Local 병렬 실행은 [Pi의 작업 수와 동시성 제한, 순서 보존](https://github.com/earendil-works/pi/blob/d5c6ac060b2949b62a0ff274da7e27fb10ed0cbb/packages/coding-agent/examples/extensions/subagent/index.ts#L768-L851)을 Python의 세마포어와 자식 세션으로 옮겼다. [OpenCode의 부모 관계와 자식 권한](https://github.com/anomalyco/opencode/blob/v1.18.3/packages/opencode/src/tool/task.ts#L136-L173) 및 [취소 전파](https://github.com/anomalyco/opencode/blob/v1.18.3/packages/opencode/src/tool/task.ts#L310-L346)를 따라 대기 중인 자식까지 취소한다. 한 도구 호출에서도 각 세션 ID로 대기·실행·종료를 구분한다.
- `delegate_task`는 새 세션에 `instruction`과 선택적인 `references`(경로 등 문자열 목록)만 전달한다. 한 번에 한 건을 실행하며 재요청은 새 세션을 만든다. 부모 마감·취소·종료 시 모든 자식 Run과 도구를 종료하고 정리를 기다린다.
- Codex·Claude·Local의 Studio 위임 도구는 등록된 다른 프로젝트나 Worktree의 절대 루트 경로를 `workspace`로 받을 수 있다. 생략하면 현재 Workspace를 쓰되, 외부 절대 참조만 전달하면 해당 경로를 포함하는 등록 Workspace를 찾는다. 여러 Workspace의 변경은 각각 따로 검토한다. 위임 시 등록 상태와 실제 참조 경로를 검증하고, 선택한 루트를 Local 자식의 읽기 전용 파일 도구와 Codex 자식의 셸 작업 디렉터리에 적용한다. 외부 Workspace의 Local 자식에는 파일 조회 도구만 제공한다. 이름 지정 위임은 승인 카드에 명시한 Workspace나 절대 참조 경로를 함께 표시한다. 부모의 작업 디렉터리와 대화 저장 위치는 유지한다. Claude 자체 서브에이전트에는 대상 루트와 절대 경로를 전달하고 허용된 로컬 셸에서 `git -C`로 검토한다.
- 다른 Provider로 작업을 넘기려면 사용자의 현재 요청에 명시적인 지시나 허용이 있어야 한다. Claude는 Claude Code의 기본 하네스와 네이티브 하위 에이전트를 유지한다. 로컬 리뷰는 허용된 내장 셸과 파일 도구로 읽기 전용으로 수행한다. Local은 독립 조사나 fixture QA를 같은 선택 모델의 자식 세션으로 위임할 수 있다.
- Codex에서 `target`을 생략하면 Studio 관리 Codex 자식이 읽기 전용 조사나 리뷰를 수행한다. 자식도 주 대화와 같은 PATH의 Codex CLI와 기본 하네스를 사용한다. CLI가 없으면 Codex 자식 기능을 부모 도구와 프롬프트에 제공하지 않는다. 부모에는 사용자가 선택한 모델을, 자식에는 `gpt-6.2-sol`을 지정하고, 메시지·압축 요청의 `options.model`과 App Server가 반환하는 스레드 모델을 확인한다. 전용 연결로 새 임시 스레드를 열고 임시 여부, 읽기 전용 샌드박스, 네트워크 차단과 승인 금지를 확인한 뒤 시작한다. 부모 대화는 전달하지 않는다. 내장 셸로 로컬 Workspace를 조회하며 외부 MCP와 재위임은 끈다. 위임 시 전달하는 참조 경로는 Workspace 안으로 제한한다. 내장 셸의 로컬 파일 읽기 범위는 CLI 샌드박스 정책을 따른다. 대상 그룹 Run에서는 로컬 셸을 쓰는 Codex 자식 위임을 거부한다. 큰 로그도 내장 셸로 필요한 구간만 읽는다.
- 이름이 있는 위임은 `target`으로 활성 `kind: local` Provider의 ID 또는 고유한 표시 이름을 받는다. Claude는 `target`이 필요하고, Local은 생략 시 자신의 선택 모델을 쓴다. Codex는 현재 메시지의 작성창에서 사용자가 Local LLM 위임을 켠 경우에만 이름으로 위임할 수 있다(`client_context.allow_local_delegation: true`). 이 허용은 한 메시지에만 적용되고 도구 인자, 과거 허용, 모델 자동 판단으로 설정되지 않는다. 이름으로 지정한 경우 승인 카드에 대상과 전달 내용을 제시하고, 모두 허용 모드에서도 승인을 받은 뒤에만 자식을 시작한다. 계획 모드는 승인이 필요한 이름 지정 호출을 거부한다. 지정 대상은 해당 Local LLM YAML의 기본 모델을 쓰고, 기본값이 없으면 등록된 사용 가능 모델 중 첫 번째를 쓴다. 대상 설정 변경은 부모 앱이 유휴 상태일 때 반영한다.
- Studio의 위임 도구는 등록된 로컬 대상만 선택할 수 있다. 임의 모델·URL 인자, Claude·Codex·OpenAI 호환 Provider 대상과 자식의 재위임은 서버에서 거부한다.
- Local 자식은 Workspace 파일 읽기 도구를 쓰며 `qa_run_fixture`는 부모와 같은 Workspace에서만 제공한다. 다른 프로젝트를 검토하려면 심볼릭 링크나 정션으로 우회하지 않는 실제 경로를 등록한다. 이 MVP는 실제 장치를 사용하지 않는다. 부모의 장치·명령 도구는 기존 대상 지정 및 승인 정책을 따른다.
- `qa_run_fixture`는 Workspace 상대 경로 `manifest`에 있는 JSON을 읽는다. 형식은 `{"module":"build/parser.wasm","cases":[{"name":"zero","input_hex":"0000","expected":-273}]}`다. `module`은 Workspace 상대 경로이고, WebAssembly 모듈은 import 없이 `memory`, `alloc(i32) -> i32`, `parse(i32, i32) -> i32`를 export한다. 도구가 각 사례마다 새 인스턴스에 가짜 응답 바이트를 복사하고 `parse(주소, 길이)`를 호출한다. 기존 파서를 검증하려면 그 파서를 이 ABI로 감싼 모듈을 빌드한다. 모듈은 호스트 파일·환경·네트워크·장치를 열 수 없고 연산량과 메모리 한도를 적용받는다.
- 부모 도구 결과는 모델 요약, Run 종료 상태, 도구가 관측한 검증 기록을 구분한다. 기록에 사례 이름, 기대·실제 값, 재현할 manifest와 모듈·manifest 체크섬을 담는다. WebAssembly 호출에는 프로세스 종료 코드가 없다. 완료된 검증이 없으면 결과는 검증 불가다. 부모에게 돌려주는 JSON은 최대 4,000자로 제한하고 전체 기록은 자식 세션에서 읽는다. 채팅은 기존 Tool 이벤트로 진행과 결과를 표시하고, 완료·실패·취소 후 기록 열기 버튼을 제공한다.
- 부모 연결을 남기는 방식과 도구 정책은 [OpenCode Task 구현](https://github.com/anomalyco/opencode/blob/v1.18.3/packages/opencode/src/tool/task.ts)을 참고했다. 별도 문맥으로 작업을 시작하고 종료와 취소를 결과에 남기는 방식은 [Pi의 subagent 확장 예제](https://github.com/badlogic/pi-mono/blob/main/packages/coding-agent/examples/extensions/subagent/index.ts)를 참고했다.

`맡기기`는 네이티브와 Studio 관리 Codex·로컬 위임을 구분하고, 같은 차례의 팀원은 첫 팀원의 위치에 표시한다. 처음 관측한 위치에서 상태를 갱신한다. 다른 도구와 같이 오른쪽에 실행 중에는 스피너만, 완료 후에는 체크 표시만 보여 주며 아이콘에 상태 이름을 제공한다. 시작 대기와 일시 정지는 스피너 옆에 상태를 적는다. 다른 도구는 연속된 호출을 묶는다. 저장된 기록은 `turn_id`, `after_id`, `start_order`로 위치를 복원한다. 위치 정보가 없는 예전 기록은 해당 차례 끝에, 차례도 없으면 대화 목록 상단에 표시한다. Studio 자식의 기록은 실행 중에도 열 수 있으며, 종료하면 마지막 기록을 다시 읽는다. Run 종료 시 상태를 저장하므로 대화를 다시 열어도 기록을 열 수 있다. Codex 부모의 스트림이 끊기면 최대 30초 안에 같은 Run으로 재연결한다. 유예가 끝나거나 부모를 취소하면 실행 중인 자식도 정리한다. 종료 상태가 보고되지 않은 네이티브 항목은 `상태 미확인`으로 표시한다.

### 이전 버전의 위임 기록 점검

부모와 자식을 별도로 저장하던 버전에서 강제 종료됐다면 Studio 데이터 디렉터리의 `sessions/<workspace_id>/`(Dev는 `sessions/dev-<workspace_id>/`) 아래 관련 `*.sqlite3` 파일을 SQLite 백업 API로 각각 보존한다. Provider 전환 전후에 부모와 자식이 다른 파일에 저장됐을 수 있다. 같은 Studio·Workspace에서 쓰기를 멈춘 동안 만든 Provider별 사본을 Agent Loom 저장소에서 함께 검사한다. 원본이나 시점이 다른 사본을 섞지 않는다.

```sh
uv run --package agent-loom-core python -I scripts/check_delegated_history.py a.sqlite3 b.sqlite3 --all --conservative
```

백업을 만들 때 제거된 Provider까지 포함한 동일 범위의 전체 파일명과 SHA-256을 `{"version":1,"files":{"a.sqlite3":"<64자리 해시>","b.sqlite3":"<64자리 해시>"}}` 형식으로 별도 보관한다. 위 명령에 `--manifest backups.json`을 붙이면 검증한 임시 사본에서 조회한다. 원본과 임시 디렉터리의 접근 권한을 제한한다. 해시 불일치는 검사 오류다. 사본 누락(`incomplete_backup`), 목록과 일치한 사본에서 부모 부재(`missing_parent_complete`), 같은 소유자의 부모 삭제(`parent_deleted`), 삭제 증거 충돌(`conflicting_deletion`)은 모두 판정 불가이며 추출을 거부한다. 목록 자체의 누락이나 구버전 삭제는 확인할 수 없다.

결과 행의 `db_count`는 검사한 파일 수다. 결과가 0건이면 이 값도 출력되지 않는다. `child_db`와 `parent_db`는 사본의 입력 순번(1부터)이다. `linked`는 같은 소유자의 부모에 연결 근거가 있는 정상 기록이다. `--all`을 생략하면 정상 기록은 출력하지 않는다.

목록과 삭제 근거가 없는 경우 `--conservative`를 쓰면 부모가 없는 경우(`missing_parent`)와 연결 확인 없이 호출 ID만 일치하는 경우(`partial_call`)를 `unknown`으로 분류한다. 전자는 부모 삭제와 사본 누락을 구분할 수 없다. 후자는 `parent_evidence`의 요청·응답·중단 여부를 확인한다. 소유자를 검증한 부모에 연결과 호출 흔적이 모두 없을 때만 `suspected_orphan`이 된다. 이 옵션을 생략하는 기존 명령은 부모 누락과 일부 호출 흔적도 고아 의심에 포함하므로 결과를 비교할 때 판정 옵션을 맞춘다.

위임을 실행한 Provider가 남아 있으면 인증된 세션 상세 조회로 자식 기록을 확인한다. 원래 Provider가 제거되면 다른 Provider의 조회가 404를 반환할 수 있다. 소유자를 확인한 관리자는 위 명령에 `--export-child <자식 세션 ID> --output <새 파일.json>`을 추가해 고아 의심 한 건을 추출할 수 있다. 대화와 도구 결과를 포함한 스냅샷이므로 접근을 제한한 별도 경로에 보관한다. 부모 복원이 필요하면 별도 경로에서 백업을 검증한다. 자식 기록만으로 저장되지 않은 부모의 요청과 응답을 재구성할 수 없다. 후보를 삭제하거나 강제로 재연결하거나 일반 대화로 바꾸지 않는다. 판정 기준과 종료 코드는 Agent Loom `docs/architecture-service.md`의 ‘이전 버전의 위임 이력 확인과 복구’를 따른다.

### 강제 종료 후 체크포인트 확인

메시지 실행 전과 위임 결과 반환 직전, 도구 호출 없는 메시지가 완료될 때 부모의 원래 SQLite 파일에 복구용 기록을 남긴다. 전환 후에도 자식의 Provider 정보와 접근 범위를 유지한다. 최종 저장은 부모·자식을 함께 커밋하며 복구용 기록을 정리한다. 부모를 삭제하면 복구용 기록도 제거하고 본문을 제외한 ID·소유자만 삭제 증거로 보관한다. 이미 커밋된 자식은 유지한다.

강제 종료되면 같은 부모의 다음 실행이나 저장 전에 쓰기를 멈추고 위와 같이 백업한다. Agent Loom에서 `uv run --package agent-loom-core python -I scripts/recover_turn.py a.sqlite3`로 후보 ID를 확인한다. 관리자 확인 뒤 같은 명령에 `--run-id <Run ID> --output recovered.sqlite3`를 붙여 **Studio 이력 디렉터리 밖의 새 사본**으로만 복구한다. 원본 교체나 자동 재연결은 하지 않는다. 마지막 체크포인트 이후 내용은 없을 수 있다. 상세 검증과 한계는 Agent Loom `docs/architecture-service.md`의 ‘중단된 메시지 Run의 복구 경계’를 따른다.

## 6.5 지침과 스킬

Codex·Claude·Local LLM의 스킬 검색과 도구는 같은 실제 Workspace 경로를 사용한다. 등록 경로의 연결 대상이 바뀌면 유휴 앱을 다시 만든다. 새 메시지와 압축 전에 프로젝트와 작업 폴더의 등록 상태를 확인한다. 경로가 바뀌거나 등록이 해제되면 기존 앱에서 새 실행을 거절하고 진행 중인 실행의 제어 요청은 유지한다.

본문 수신 후 인증 의존성에서 실행 대상 경로를 확인한다. 연결된 Git 작업 트리는 `review_workspace(require_project_directory=True)`로 등록 하위 폴더가 존재하고 실제 경로가 체크아웃 안에 있는지도 확인한다. 하위 폴더가 없으면 상위 폴더의 스킬을 대신 읽지 않는다.

- Codex와 Claude의 일반 채팅에서는 각 CLI가 스킬을 검색하고 본문을 읽는다. Studio는 이 두 Provider에 Local LLM의 스킬 목록이나 `skill_load`를 추가하지 않는다.
- Codex 일반 채팅에서 현재 사용자 입력의 `$이름` 또는 맨 앞의 `/이름`을 명시적 선택으로 처리한다. [Orca](https://github.com/stablyai/orca/blob/54435f96dece7b6b739bb06c48c213f0a5f7b769/src/main/codex/structured/catalog/codex-skill-list.ts)처럼 App Server의 `skills/list`에서 해당 작업 폴더의 활성 항목을 찾는다. 이름이 하나의 경로로 확인되면 원래 텍스트·이미지와 함께 네이티브 `skill` 입력을 보낸다. 목록을 확인할 수 없으면 원문만 보낸다. 대상 그룹·격리 실행에는 이 처리를 적용하지 않는다.
- Claude의 `setting_sources`(기본값 `[user, project]`)는 agent-loom의 `claude_setting_sources`로 전달한다. `user`는 사용자 Claude 설정 디렉터리의 `skills/`, `project`는 프로젝트의 `.claude/skills/`를 Claude Code가 검색하게 한다. 해당 범위의 설정 파일도 적용되므로 환경 변수와 훅이 영향을 줄 수 있다. `project`는 Claude Code가 사용자 `.claude.json`의 `projects`에 현재 Workspace의 실제 절대 경로를 `hasTrustDialogAccepted: true`로 기록한 경우에만 전달한다. 상위 폴더의 신뢰는 상속하지 않는다. Claude 채팅은 CLI와 Studio 도구에 동일한 실제 경로를 사용한다. 등록 경로의 연결 대상이 바뀌면 유휴 앱을 다시 만든다. 기존 앱이 사용 중이면 새 메시지와 압축 요청을 409로 거절하고 진행 중인 실행의 제어 요청은 유지한다. 로컬 터미널과 WSL은 시작 전에 실제 경로를 확정하고 그 경로로 셸을 시작해 워크스페이스와 대조한다. Claude 설정을 허용할 때는 `providers.yaml`의 파일 시각과 크기가 같아도 다시 읽는다. Claude Provider 구성이 바뀌면 진행 중인 실행은 유지하고, 유휴 앱을 다시 만들 때까지 새 실행에서 두 설정 범위를 모두 제외한다. 대상 그룹 실행은 설정 파일의 로컬 훅이 실행되지 않도록 두 범위를 제외한다. 일반 실행마다 CLI가 사용할 실제 경로와 신뢰 기록을 다시 확인한다. 기록이 없거나 읽을 수 없으면 프로젝트를 제외한다. `CLAUDE_CONFIG_DIR`이 상대 경로이면 프로젝트에서 사용자 설정을 읽지 않도록 두 범위를 모두 제외한다. 플랜 모드와 모델 목록 조회에는 두 범위 모두 전달하지 않는다. `[]`로 두 범위를 모두 제외할 수 있다. 게이트웨이 인증은 `claude_isolate_gateway_settings=True`로 설정 파일을 제외해 기존 인증과 모델 조회를 유지한다. 격리된 읽기 전용 실행은 항상 설정 파일과 스킬을 끈다.
- Claude Code의 내장 `Skill` 도구와 권한 정책을 사용한다. 대화 기록과 참고 자료에 들어 있는 명령이 실행되지 않도록 `verbatim_prompts=True`를 유지한다. 사용자 입력의 `/이름`은 CLI 명령으로 직접 실행되지 않는다.
- [Orca의 Claude 입력 처리](https://github.com/stablyai/orca/blob/54435f96dece7b6b739bb06c48c213f0a5f7b769/src/main/claude/structured/dispatch/claude-structured-dispatch.ts)처럼 현재 입력과 부가 문맥을 구분한다. 설정 범위가 있을 때 첫 입력의 `/이름`은 사용 가능한 동명 스킬을 내장 도구로 호출하도록 요청한다. 모델의 호출이나 수동 전용 명령 실행을 보장하지 않는다. 허용된 범위가 없으면 CLI의 `--disable-slash-commands`로 스킬과 명령을 끈다.

### Local LLM 지침과 스킬

Studio의 인증 주체는 단일 `ssd-studio/local`이다. 데스크톱 프로필은 실행 중인 OS 사용자의 홈과 해당 채팅의 Workspace를 `WorkspaceInstructions`로 조회한다. 브라우저별 사용자를 구분하지 않는다. 별도의 다중 사용자 웹 호스트는 agent-loom 11.1.1의 `StoredSkillInstructions`를 사용한다.

- `kind: local` 주 에이전트는 매 Run마다 agent-loom의 `WorkspaceInstructions`로 Workspace 루트의 `AGENTS.md` 및 프로젝트·서버 사용자 `CLAUDE.md`를 적용한다. Codex의 `AGENTS.override.md`와 사용자 지침, Claude의 `.claude/CLAUDE.md`, `CLAUDE.local.md`, 범위 내 `@파일` 가져오기도 지원한다. 읽는 순서와 상한은 agent-loom 아키텍처 11.1을 따른다. Studio 시스템 지시와 장치·도구 승인 정책이 우선한다.
- 프로젝트와 서버 사용자 디렉터리에서 Claude Code와 Codex 형식의 `SKILL.md`를 찾는다. 모델은 자동 호출 가능한 스킬의 설명을 받고 `skill_load`로 관련 스킬과 참조 파일을 읽는다. `/스킬명 인수`나 `$스킬명`을 입력하면 해당 스킬을 첫 모델 요청에 넣어 도구 호출이 없는 모델에서도 선택할 수 있다. `/clear`와 `/compact`는 Studio 채팅 명령으로 유지된다. 파일 내용은 선택한 Local LLM 엔드포인트로 전송된다.
- [OpenCode](https://github.com/anomalyco/opencode/blob/6a9f2e229eab04fd25035db2f973cf59d4f80dbc/packages/core/src/config/plugin/skill-scan.ts)와 [Pi](https://github.com/earendil-works/pi/blob/d5c6ac060b2949b62a0ff274da7e27fb10ed0cbb/packages/coding-agent/src/core/skills.ts)처럼 분류 폴더 아래도 검색하고 `SKILL.md`가 있는 폴더에서 멈춘다. 숨김 폴더와 검색 루트를 벗어나는 링크를 건너뛴다.
- 지침 및 스킬 검색 기준은 채팅의 실제 로컬 Workspace 경로다. 터미널의 WSL·SSH 작업 폴더로 옮겨가지 않는다. 로컬 위임의 자식 QA 프로필은 기존 도구·컨텍스트 범위(6.4)를 유지한다.

## 6.6 Local LLM 작업 메모리

- Local LLM 주 채팅의 `MarkdownMemory`는 Studio 데이터 디렉터리 아래 `memory/<workspace_id>/LOCAL_MEMORY.md`를 사용한다. 같은 Workspace의 이후 대화와 다른 Local LLM Provider에서 이어지고, 다른 Workspace 및 위임 자식에는 전달되지 않는다. 메모리를 읽을 때 Claude의 파일을 참조하지 않는다.
- Run마다 필요한 기록을 참고 컨텍스트로 읽는다. 모델은 `memory_read`로 기존 항목을 확인하고 `memory_update`로 장기간 유효한 사실과 명시된 선호를 추가·정정·삭제할 수 있다. 변경은 Studio 권한 모드를 따른다. 현재 사용자 요청과 Studio 정책이 기억된 내용보다 우선한다. 기록 정책은 대화 원문, 자격 증명, 임시 작업 상태를 제외한다. 저장한 메모리는 다음 Local LLM 요청에 포함될 수 있다.
- 파일 형식, 중복 정리, 쓰기·읽기 한도 및 오류 처리는 agent-loom의 [Markdown 메모리 계약](../../agent-loom/docs/markdown-memory.md)을 따른다.

## 6.8 Local LLM 도구 검색

- `kind: local` 주 채팅은 agent-loom의 읽기 전용 `ToolSearch`를 쓴다. 파일 도구, `exec_command`, `delegate_task`는 처음부터 제공하고, `delegate_parallel`, `delegate_chain`, `terminal_*`, `artifact_*`, 스킬·메모리 도구는 검색 뒤에 스키마를 제공한다. 위임 자식의 제한된 도구 목록은 그대로다. Claude Code와 Codex의 검색은 각 하네스에 맡기며 `kind: openai`의 노출 방식도 유지한다.
- 입력은 `query`와 선택 사항인 `max_results`(1~5, 기본 5)다. `select:terminal_list,terminal_read`는 정확한 이름을 순서대로 선택한다. 일반 검색은 이름·설명·입력 필드를 비교하며 `+terminal output`처럼 `+`를 붙인 단어는 이름에 있어야 한다.
- 검색은 현재 정책과 계획 모드에서 허용한 도구만 대상으로 한다. 결과에는 이름만 담고 **다음 모델 요청**부터 예산 안에서 스키마를 싣는다. 같은 응답에서 미리 호출할 수 없다. 로딩 상태는 대화별로 저장하며 권한과 스키마를 다시 확인한다. 실제 실행은 6.1의 승인·명령 정책을 그대로 거친다. 검색 완료만으로 Workspace를 다시 읽지 않는다.
- 모델의 컨텍스트가 작으면 기본 도구도 빠질 수 있다. Local LLM 주 채팅에서는 검색으로 다시 불러올 수 없는 비대화형 실행·파일 전송 도구 `exec_command`에 `prioritize_context`를 지정해 우선 유지한다. 검색 직후에는 방금 고른 도구를 우선 담는다. 선택한 도구가 모두 들어가지 않으면 모델에 전달하는 검색 결과의 `unavailable_tools`에 빠진 이름을 적는다. 필요한 도구 하나만 다시 선택할 수 있다.

참고한 구현은 [pi의 지연 도구 활성화](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/extensions/tool-search/tool.ts), [OpenCode의 기본 도구와 검색 대상 분리](https://github.com/anomalyco/opencode/blob/dev/packages/core/src/codemode/catalog.ts), [Orca의 Workspace·에이전트별 필터](https://github.com/stablyai/orca/blob/main/src/main/mcp-servers/mcp-host-list-launch.ts)다.
