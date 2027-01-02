# §5–5.4 터미널, 명령 실행, 디스크 목록

[아키텍처와 전체 계약 목록](architecture.md)

- [탭과 PC](#터미널-탐색) · [입력 중재](#51-입력-중재) · [공유 명령](#52-공유-명령-실행) · [비대화형 명령](#53-execservice)
- [디스크 조회](#54-디스크-목록-diskservice) · [화면](#디스크-화면) · [모델](#디스크-모델) · [수집](#운영체제별-수집) · [승인 정책](architecture-safety.md)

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
- `terminal/_output.py`는 PTY 읽기와 구독자별 이벤트 큐를 담당한다. 세션은 구독자가 없어도 상태 버전과 화면, 재생 버퍼를 갱신한다. 재접속 시 최신 상태와 버퍼를 보내고 에이전트는 ANSI를 제거한 텍스트를 읽는다.
- 대량 출력 중에도 Ctrl+C 등 입력이 처리되도록 이벤트 루프에 한 번에 넘기는 출력 크기를 제한한다. 화면 폭 이내의 일반 ASCII 줄은 일괄 처리할 수 있다. 원본 출력, 화면 줄 번호와 명령 표식 순서는 유지한다.

#### 터미널 탐색

- `TerminalWorkspace`는 새 출력과 재연결 표시가 필요한 세션 ID만 보관하고 세션이 목록에서 빠지면 지운다. 다른 Workspace로 이동해도 열려 있는 세션의 표시는 유지한다. `TerminalTabs`와 `TerminalResult`는 SSH 종료 코드 255를 원격 결과 미확인으로 표시한다.

- WSL 셸 생성 요청 중에는 현재 Workspace와 배포판에 대해 열기 진행 상태를 표시한다. 빠른 시작, + 메뉴와 종료된 탭에서 같은 요청을 중복 전송하지 않는다. 다른 Workspace나 배포판은 독립적이고, 성공하거나 실패하면 다시 열 수 있다. 기다리던 중 다른 탭이나 보기로 이동했으면 완료 시 현재 선택을 유지한다.
- Dev Studio는 탭 줄과 + 메뉴만, SSD Studio는 PC 목록과 해당 PC의 세션 탭만 제공한다. 보기 전환 버튼은 없다. SSD Studio의 **이 PC**에는 로컬과 WSL을 모은다. 등록된 SSH 호스트는 환경 ID별로 나누고, 등록이 사라진 세션도 닫을 수 있게 유지한다. VM 관리와 실행 파일 메뉴는 SSD Studio에서 유지한다.
- SSD Studio의 터미널 하단 패널 탭은 **가상 머신**, **SSD 동결건조**, **허용 디스크** 순이다. VM 관리와 SSD 프로파일 목록은 터미널과 함께 표시하며 상세 편집은 대화상자에서 한다. 여러 탭이 있는 패널은 처음에는 접혀 있고 펼칠 때 기본 높이는 30%다. 드래그와 키보드 크기 조절, 접기, 최대화와 복원을 지원한다. 최대화 중 PC나 터미널을 선택하면 패널을 원래 높이로 복원한다. 접거나 다른 하단 탭을 선택해도 허용 디스크 상태와 경고를 헤더에 유지한다. VM 상세와 콘솔은 상단 탭에 연다.
- 두 Studio 모두 `terminalsForWorkspace`로 범위를 정하고 종료 후 닫지 않은 탭도 포함한다. `SelectionProvider`는 Dev 탭과 별도로 Workspace별 마지막 PC와 PC별 마지막 세션을 화면이 열린 동안 기억한다. `activeTerminal`은 상단에서 선택한 터미널이며 빈 PC와 VM 상세 화면에서는 null이다. 하단 패널 전환은 터미널 선택을 바꾸지 않는다.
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

`EnvironmentService`는 실행 환경 선택, SSH 연결 방식과 보호 변수를 관리한다. `services/shell_launch.py`의 `LocalShell`이 로컬 셸·WSL 실행 명세를 만들고, `remote_command`가 원격 셸에 전달할 명령을 구성한다. 산출물 터미널과 비대화형 실행은 명령·경로 검증을 공유한다. 대화형 프로필, 코드 페이지, 원격 PTY와 인증 옵션은 각 실행 방식에 맞춘다.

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

#### 디스크 화면

- `TerminalDiskDock`이 활성 셸의 디스크 목록과 허용 설정을 관리한다. 목록 버전과 수동 새로고침 중의 선택 잠금은 위 표의 `machine` 단위로 공유한다. 터미널과 PC 대시보드는 같은 연결에서 겹친 조회 중 더 높은 서버 버전을 우선한다. 재연결 후에는 버전을 새로 비교한다.
- 터미널에서 수동 조회 중 해당 PC를 표시하면 `refresh=true`로 결과를 기다린 후 선택을 허용한다. 응답을 받지 못한 경우 일반 캐시 응답으로 선택을 다시 열지 않는다. 사용자 SSH 조회가 끝나면 [캐시만 읽는다](architecture-rest.md#실행-환경과-터미널).

**PC 통합 대시보드.** SSD Studio의 PC 목록에서 열면 로컬 셸 하나와 등록된 SSH 환경별로 위 목록을 읽는다. WSL 가상 디스크와 등록이 해제된 세션은 제외한다. 터미널이나 에이전트 대상 선택과 독립적이며, 조회 시각을 표시하고 전체 또는 PC별로 새로고침한다. 실패한 PC에는 이전 목록을 현재 장치로 표시하지 않는다. SSH 로그인 조회는 기존 사용자 전용 소켓을 사용한다.

- 같은 PC에서 NVMe 서브시스템·컨트롤러, Linux multipath 부모 경로, WWN 또는 모델과 일련번호가 같은 항목을 묶어 표시한다. 모델·일련번호 일치는 추정으로 구분한다. 각 디스크 경로를 유지하고 네임스페이스와 컨트롤러 경로는 최대 한 단계 들여쓴다. 이 묶음은 화면 표시 전용이며 장치 동일성이나 쓰기 승인에 사용하지 않는다.
- 각 `system` 행에 시스템 디스크 배지를 붙이고 해당 그룹에도 포함 사실을 표시한다. 조회 경고를 유지하고 디스크가 있는데 시스템 디스크를 찾지 못했으면 판별 불가를 표시한다.
- 서버 세션 메모리에 machine별로 서로 다른 version의 최근 성공 목록 두 건만 유지한다. 최초 성공은 기준만 만든다. 대시보드를 닫아도 다른 화면과 SSH 로그인 조회 등의 성공을 반영한다. 캐시 재조회, 실패, 공유 SSH 로그인에 따른 캐시 무효화는 기준을 바꾸지 않는다. SSH 접속 설정 변경·삭제 시 해당 기록도 폐기한다. `previous_success`는 요청한 성공 버전 바로 전의 성공 목록 한 단계만 담으며 실패 응답의 `last_good`과 독립적이다. 대시보드는 기존 이벤트로 캐시를 다시 읽고 낮은 버전으로 되돌아가지 않는다.
- 변경 건수는 OS 디스크 경로 단위다. 양쪽 전체에서 유일한 WWN(Windows UniqueId 포함)을 먼저 대응시키고 WWN이 부족하면 유일한 모델·일련번호 쌍으로 추정한다. 경로 맞교환도 각각 경로 변경이다. 남은 같은 경로에서 비교 가능한 식별자가 달라지면 교체다. 중복·식별 불가 시 교체나 이동을 단정하지 않는다. 네임스페이스와 multipath 경로를 그룹·컨트롤러만으로 대응시키지 않는다. 남은 새 경로는 신규, 사라진 경로는 제거로 별도 표시한다. PC별 요약과 변경 내용만 보기는 표시 전용이며 허용 디스크·쓰기 승인·VM 충돌 판정에 쓰지 않는다.

#### 디스크 모델

```
DiskInventory { environment_id, machine, platform: "linux"|"windows"|null, version: int,
              fetched_at?, disks: Disk[], stacked: StackedDevice[], warnings: string[],
              error?, note?, last_good?: DiskInventory, previous_success?: DiskInventory } (5.4)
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

`version`은 서버 시작 시 0부터 센다. 조회 실패 시 `disks`와 `stacked`는 비어 있다. `last_good`은 중첩하지 않는다.

#### 운영체제별 수집

`services/disk_parsers.py`는 Linux와 Windows의 수집 결과를 디스크·쌓인 장치·경고 목록으로 변환한다. 명령 실행과 캐시, 장치 지정은 `services/disks.py`가 담당한다.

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
