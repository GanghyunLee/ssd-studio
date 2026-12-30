# §4.2 Studio REST 경로

[전체 계약](architecture.md) · [인증](architecture.md#41-인증) · [도메인 모델](architecture.md#33-도메인-모델) · [WebSocket](architecture.md#43-websocket)

아래 경로는 `/api/studio` 기준이다. 기능별 추가 경로는 [§4.2](architecture.md#42-rest-apistudio)에서 찾는다.

## 프로젝트와 워크트리

| Method | Path | 설명 |
|---|---|---|
| GET | `/projects` | `Project[]` |
| POST | `/projects` | `{path, name?}` → `Project` |
| PATCH | `/projects/{id}` | `{name}` |
| DELETE | `/projects/{id}` | 등록만 해제. 파일은 지우지 않는다 |
| GET | `/projects/{id}/workspaces` | `Workspace[]` (Git이 없거나 Git 저장소가 아니면 root 하나). `discovery=true`인 새 워크트리 탐색에서 `discover_checkout=<workspace_id>`를 지정하면 해당 대상의 경로만 다시 확인하고, 다른 미확인 경로는 임시 루트로 돌려준다. 대상 탐색 중에는 원래 대화 패널을 유지한다. 탐색 응답과 최신 목록에서 같은 대상을 확인한 경우에만 전환한다. 대상 탐색 도중 다른 워크트리를 추가하거나 제거하면 기존 제한 시간 안에 대상을 다시 확인한다. 탐색이 실패하면 일반 목록을 갱신한다. 새 워크트리 탐색과 이동 검증에서는 다른 워크트리의 하위 경로 매핑을 이전 목록에서 재사용할 수 있다. 하위 경로가 있으면 `checkout_root_id`는 워크트리 루트 경로의 ID이고 `path_revision`은 루트별 경로 확인 순서다. 재사용한 경로는 이전 순서를 유지한다. 일반 조회는 다시 확인하며, 겹친 조회에서는 루트별로 더 최근에 확인한 경로를 우선한다. `verify_checkout=<workspace_id>`이면 해당 워크트리의 `.git`과 등록된 저장소의 관리 디렉터리가 서로 가리키는지 확인해 `checkout_available`에 담는다. 따로 확인하지 않은 항목은 null이다. Git 저장소인데 `git worktree list`가 실패하면 root만 돌려주지 않고 503 `unavailable`(git stderr 포함) |
| POST | `/projects/{id}/worktrees` | `{branch, new_branch, base?, path?}` → `Workspace` |
| POST | `/agent/worktree-target` | 인증된 Dev·SSD 요청 `{dev, project_id, workspace_id, provider_id, session_id, run_id}` → `{target_id:string, branch:string|null, fresh:boolean}`. 서버는 요청 직전 Git 목록에서 대상이 없었는지 확인하고 로컬 도구가 성공한 시점에 체크아웃 루트와 브랜치를 확인한다. 재연결로 서버의 초기 목록이 누락되면 요청 직전 화면 목록을 사용한다. |
| POST | `/agent/worktree-session` | 위 요청에 `{target_id, branch}` 추가 → `{session_id}`. 같은 프로젝트의 등록된 새 워크트리와 브랜치를 다시 검증하고 같은 Provider에서 완료된 대화를 이어 간다. 이때 앱을 처음 열어도 검증한 프로젝트 안에서만 Workspace를 조회한다. |
| DELETE | `/projects/{id}/worktrees/{workspace_id}` | `?force=&close_terminals=` → `{removed, already_removed, leftover_path}`. main worktree는 거부(409 `main_worktree`). 실행 중인 터미널이 있으면 409 `worktree_in_use`(`close_terminals=true`면 그 Workspace의 터미널을 닫고 진행). Git 등록이 지워졌으면 폴더 삭제에 실패해도 성공으로 보고 남은 폴더를 `leftover_path`로 알린다(빈 폴더만 지우고 재귀 삭제하지 않음). 이미 제거한 Workspace 재요청은 `already_removed: true` |

## 실행 환경과 터미널

| Method | Path | 설명 |
|---|---|---|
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
| POST | `/exec` | `{environment_id, command, cwd?, timeout?}` → `ExecResult` |

## 산출물

| Method | Path | 설명 |
|---|---|---|
| GET | `/projects/{id}/artifacts` | `Artifact[]` |
| POST | `/projects/{id}/artifacts` | `{name, kind?, path?, command?, environment_id, args?, cwd?, description?}` → `Artifact`. 검증은 9.1 |
| PUT/DELETE | `/projects/{id}/artifacts/{artifact_id}` | 수정(본문은 등록과 같다) / 삭제 |
| POST | `/projects/{id}/artifacts/{artifact_id}/run` | `{workspace_id?, cols?, rows?}` → `Terminal`. 산출물을 새 산출물 터미널에서 실행한다(9.3). `workspace_id`(이 프로젝트 소속, 아니면 422)가 있으면 새 터미널을 그 Workspace에 두고 cwd 기본값과 상대 경로 산출물의 기준을 그 경로로 한다(`artifact.cwd`가 우선). 없으면 루트 Workspace. 그 밖의 필드(`mode`, `args`, `terminal_id`, `timeout`)는 422다. 출력 캡처와 기존 터미널 실행은 에이전트 `artifact_run`에만 있다 |
| POST | `/projects/{id}/artifacts/{artifact_id}/deploy` | `{workspace_id, environment_id, connection_version?, path, cols?, rows?}` → `{deployment, terminal}`. 전송 실패 시 `terminal`은 null이다. 사용자 세션 전용(9.10) |

## Provider와 모델

| Method | Path | 설명 |
|---|---|---|
| GET/POST/PUT | `/agent/models/{provider_id}` | 사용자 세션 전용. GET은 Provider별 실행 옵션, POST는 명시적 새로고침, PUT은 `{kind, revision, expected, models: [{id, label, added}]}`로 사용자 지정 항목을 저장한다. 응답은 `{catalog, steering, models, revision, isolated_available}`다. models는 사용자가 추가한 ID와 표시 이름 변경분이다. 편집 시작 시점의 Provider 구성 revision과 models(expected)를 보내며 저장된 값이 다르면 409로 거절한다. DB·Excel은 isolated_available로 Codex 격리 지원을 확인한다. |
| GET | `/agent/providers` | `{providers: [{id, label, kind, available, reason?, managed, local_llm_id?}], config_path, error?}`. `config_path`는 사용자가 편집할 `providers.yaml`의 절대 경로, `error`는 파일 전체를 읽지 못한 이유. `managed`는 설정 화면에서 관리하는 Local LLM(`<data>/local-llms/`의 파일, 6)이면 true. `local_llm_id`는 그 파일을 가리키는 아래 `/agent/local-llms/{id}`의 id다(파일 이름이 id 규칙에 맞을 때만. 정상 항목에서는 `id`와 같다) |
| POST | `/agent/local-llms` | `{label, id?, server_type: "ollama"\|"llama.cpp"\|"openai", base_url, models: string[], context_window?, api_key_env?}` → `{id, path, text}`. 주석이 달린 agent-loom Local LLM YAML을 만들어 agent-loom 로더로 검증한 뒤 `<data>/local-llms/<id>.yaml`로 새로 만든다(덮어쓰지 않는다). `models`의 첫 모델이 `default_model`, `context_window`는 모든 모델에 적용한다. `id`를 생략하면 `label`의 영문자·숫자로 만들고(겹치면 `-2`, `-3`…), 남는 것이 없으면 `local-N`이다. 이때 대화 기록 DB(`<data>/sessions/*/<id>.sqlite3`)가 남은 id(지운 Local LLM)도 겹치는 것으로 본다. 같은 이름으로 다시 추가한 다른 서버가 이전 대화를 이어받아 그 내용을 받지 않게 하기 위함이며, `id`를 직접 적으면 그대로 써서 그 기록을 이어 간다. Windows 장치 이름(`con`, `nul`, `com1` 등)은 id로 쓰지 않는다. `api_key_env`에 시스템 환경 변수(`PATH`, `USERPROFILE` 등. 키 보호가 터미널에서 빼 버린다, 7.10)는 받지 않는다. 다른 Provider id와 겹치면(대소문자 무시) 409 `provider_exists`, `providers.yaml`을 읽지 못하고 이 서버 실행 중 한 번도 읽은 적이 없으면(겹치는지 알 수 없다) 503 `providers_unreadable`, 그 밖의 검증 실패는 422 |
| GET | `/agent/local-llms/{id}` | `{id, path, text}`(파일 원문). 없으면 404 `local_llm_not_found`. `{id}`는 파일 이름과 대소문자까지 같아야 한다(GET/PUT/DELETE 모두. Windows에서 대소문자만 다른 이름으로 고쳐 Provider id가 바뀌지 않게) |
| PUT | `/agent/local-llms/{id}` | `{text, expected_text?}` → `{id, path, text}`(64KB 이하). 편집기는 열 때 읽은 원문을 expected_text로 보내고 원문이 달라지면 409다. YAML 문법, 키 값 필드 금지(6), 시스템 환경 변수인 `api_key_env` 금지, agent-loom 로더 순으로 검증한 뒤 원자적으로 바꾼다. 실패하면 422 `invalid_request`(짧은 이유, 입력 값은 싣지 않는다)이고 파일은 그대로다 |
| DELETE | `/agent/local-llms/{id}` | 파일을 지운다(204). 그 Provider의 대화 기록 DB는 남긴다(같은 `id`를 직접 적어 다시 만들면 이어진다. 삭제 확인 화면이 알린다) |

## 초기화와 기타 요청

| Method | Path | 설명 |
|---|---|---|
| GET | `/bootstrap` | `{ user: {name}, host: {os, hostname}, version, features: {freeze_dry, vm, sds_cli, codex}, claude_shell_environments: {Bash, PowerShell} }` (미구현 기능은 `false`). `claude_shell_environments`는 Claude 자체 셸 Tool이 도는 로컬 실행 환경 id로, 7.7의 목록 색인 조회와 같은 `claude_policy.local_environment_id()` 값이다(9.4). 둘 다 `services.environments.claude_shell_environment_id()`를 부른다(API 계층이 `agent` 패키지를 import하지 않게) |
| GET/POST/PUT/DELETE | `/ssd-profiles` 및 하위 경로 | 사용자 전용 NVMe 수집, 기록 변환, 프로파일 관리와 재생 검사(5.5.6) |
| GET/POST/DELETE | `/cli-token` | 설정의 조회 자격 증명. GET은 `{active, port}`, POST는 발급/교체 후 `{token, port}`, DELETE는 폐기(204). 사용자 세션 전용 |
| POST | `/dialogs/folder` | `{initial?}` → `{path: string \| null}`. [폴더 선택 창의 취소·오류 처리](architecture-distribution.md#폴더-선택-창) |
