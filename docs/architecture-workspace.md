# §9 산출물, Worktree 검토, 파일 편집과 배포

[아키텍처와 전체 계약 목록](architecture.md)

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
- Dev는 활성 대화의 `tool_call_completed` 스트림에서 성공한 `preview_open(url)`의 JSON 결과(`url`)만 제안한다. 다른 대화나 기록 재생은 제외한다. 대화나 Provider를 전환하면 이전 주소 제안을 지운다. 터미널 링크와 에이전트 제안은 같은 확인 창을 사용한다. 주소창을 자동으로 띄우거나 브라우저를 시작하지 않는다. 사용자가 주소를 확인·수정하고 명시적으로 열어야 한다. 인증된 POST /api/studio/preview/edge (JSON {url}, 성공 204)에서 services/preview.py가 재검증하고 설치된 Microsoft Edge를 --new-window 인자로 연다. 기본 프로필과 조직 정책을 유지하며 사용자 데이터 디렉터리, 디버그 포트, 보안 옵션을 지정하지 않는다. Edge를 사용할 수 없으면 오류를 표시한다. 팝업과 인증 프로그램 동작은 Edge·조직 설정에 따른다.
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
