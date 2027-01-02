# 환경별 검증 기록

[자동 테스트 실행](../README.md#테스트) · [운영 환경에서 확인할 항목](roadmap.md#운영-환경에서-확인할-항목)

## 검증한 범위

| 범위 | 방법 |
|---|---|
| 대화 종료와 이력 조회 | `tests/agent/test_hub.py`에서 임시 SQLite 초기화 중 Hub 종료와 호출자 취소가 겹쳐도 초기화 완료를 기다리는지 확인한다. 프런트엔드의 `src/state/useResource.test.ts`가 화면 전환으로 폐기한 응답과 현재 조회 실패를 구분한다. |
| Windows 데스크톱 내장 창 | Windows 10 x64에서 소스와 PyInstaller ZIP 확인. 콘솔과 앱 창, PowerShell 입력·출력·크기 조절, 네이티브 폴더 선택 창, 설정 저장, `sds` 조회, 미리보기 격리와 외부 열기, 터미널 자식 종료와 같은 포트 재실행을 확인. WebView2 초기화 실패는 잘못된 런타임 경로로 유도해 브라우저 대체를 확인. 에이전트 승인과 업데이트 확인·준비 UI에는 모의 응답을 사용했고, 준비된 경로에서는 실제 ZIP 실행 파일을 실행 |
| Windows 업데이트 후 재시작 | 로컬에서 빌드한 0.0.5·0.0.6 Windows ZIP으로 내장 창의 업데이트 버튼, 기존 바로가기, 터미널 종료 확인, 지정 포트와 한글 사용자 데이터 경로의 프로젝트 유지, 시작 실패와 시간 초과 후 복구를 확인했다. ZIP은 로컬에서 준비했고 GitHub 내려받기·검증은 모의 릴리스 응답으로 테스트했다. |
| PowerShell 5.1, CMD, Git Bash, WSL(Ubuntu) 터미널 | 실제 ConPTY 자동 테스트 + 브라우저에서 수동 확인 |
| 에이전트 명령의 exit code 수집, 입력 중재, 제어권 회수 | 자동 테스트 |
| SSH 대화형 터미널, 에이전트 명령, 비대화형 실행 | 테스트가 띄우는 루프백 SSH 서버(asyncssh, 키 인증 및 비밀번호 공유 로그인) 대상 자동 테스트 |
| QEMU VM | [로드맵 5단계의 검증 환경](roadmap.md#5-virtual-machine-integration). Windows PowerShell에서 `$env:SSD_STUDIO_VM_LIVE = "1"`을 설정한 뒤 `uv run pytest tests/integration/test_vm_live.py`로 실제 부팅 테스트를 실행한다. Ubuntu WSL2, QEMU, qemu-img, GNU binutils, OpenSSH 클라이언트가 필요하다. 영구 설치 테스트는 `$env:SSD_STUDIO_VM_ALPINE_ISO`에 [Alpine Extended 3.25.1 x86_64](https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/x86_64/) ISO의 로컬 경로도 지정한다. SSH 검증은 Ubuntu의 apt 패키지를 임시로 풀어 bubblewrap 안에서 루프백 서버를 띄운다. |
| 산출물 배포 | 루프백 OpenSSH 클라이언트·asyncssh 서버와 실제 WSL Ubuntu에서 복사 후 실행, 전송 실패·체크섬 불일치 시 미실행, 실행 실패의 종료 코드 전달을 테스트. SSH 호스트 키 불일치와 실행 중 연결 단절도 확인 |
| `sds` 조회와 권한 | 루프백 REST API에서 조회 네 가지, 토큰 교체·폐기, 사용자 전용 HTTP·WebSocket 접근 거부를 자동 테스트 |
| Claude Provider 대화, Tool 승인, 공유 터미널 실행 | 실제 Claude 호출로 브라우저에서 확인 |
| 인증(쿠키, Host, Origin) | 자동 테스트 + 실제 서버에 요청 |
| 명령 분류기, 허용 디스크 판정 규칙, Claude 셸 정책 | 자동 테스트. 장치 명령은 실행하지 않고 문자열로 분류만 한다. 터미널 쪽은 가짜 PTY로 돈다 |
| 디스크 목록 조회, 시스템 디스크 판별, 이름 대응 | 로컬 Windows(`Get-Disk`, 관리자 아님)와 WSL Ubuntu(lsblk 2.41)에서 실제 조회, 루프백 SSH 서버의 PowerShell 원격으로 실제 `Get-Disk` 조회. Git Bash `/dev/sdX`와 디스크 번호·파티션·드라이브 문자의 대응은 Git Bash `/proc/partitions`로 확인. Linux 실기 구성(NVMe·LVM·md RAID1·dm-crypt·NVMe multipath·bcache·옛 lsblk)은 직접 만든 표본으로 자동 테스트. 목록 고르기와 시스템 디스크 경고는 브라우저에서 확인. 실제 Claude(Haiku 5.5) 에이전트로 '모두 허용'에서 확인: WSL에서 목록으로 지정한 가상 디스크의 by-id 경로 대상 `nvme format`(echo만 하는 가짜 셸 함수)은 카드 없이 실행, 지정한 시스템 디스크와 지정하지 않은 디스크의 by-id는 카드. PowerShell에서 지정한 `\\.\PhysicalDriveN`의 `E:` 대상 `Format-Volume`(가짜 함수)은 카드 없이 실행 |
| Windows 폴더 선택 창(프로젝트 추가의 "찾아보기…") | 이 PC(Windows 10, 모니터 2대)에서 `pick_folder`로 실제 창을 띄워 창 메시지·UI Automation·실제 키 입력으로 확인: 탐색기 형식 화면(주소 표시줄, 검색, 탐색 창), 처음 폴더, 폴더 칸 입력과 주소 표시줄 입력 뒤 선택, Esc·취소 단추·취소 신호는 None(창이 띄운 오류 상자가 열려 있어도 닫힌다), 마우스 포인터가 있는 모니터 가운데 배치, 실제 uvicorn에서 HTTP 연결을 끊으면 열린 창이 1초 안에 닫힘. 포그라운드 권한이 없는 프로세스(WMI로 시작)에서 Chromium 앱이 포그라운드이고 방금 입력을 받은 상태로 열어 최상위·포커스를 확인했다(소유자 창이 최상위가 아니면 그 앱 뒤에 열린다). REST와 화면은 자동 테스트(창은 대역) |

## Agent Loom 2차 리팩터링 후속 검증

2027-01-02, Windows 10, Agent Loom `e7cce9c`, Studio `10025ca`의 실행 코드로 검증했다. 임시 SQLite와 모의 런타임, 루프백 HTTP를 사용했다.

- **위임 이력**. 자식을 먼저 저장하던 Agent Loom `e03c807`에서 강제 종료한 16개 시점의 사본을 검사했다. 자식만 새로 저장된 4건을 모두 보고했고 다른 12건은 보고하지 않았다. 검사 전후 사본의 바이트가 같았고 해당 자식의 대화를 다시 읽었다. 운영 DB에 적용할 때는 [이전 버전의 위임 기록 점검](architecture-agent-tools.md#이전-버전의-위임-기록-점검)을 따른다.
- **Provider 전환 후 교차 검사와 추출**. `e7cce9c` 이후 보강한 Agent Loom `tests/test_check_delegated_history.py`에서 임시 SQLite 두 개에 나눠 저장한 위임 목록·병렬 결과·보관 원문으로 정상 연결을 확인했다. 부모 누락과 연결 누락은 고아 의심으로, 소유자 불일치·중복 ID·빈 부모 ID는 판정 불가로 구분했다. 선택한 자식 한 건의 JSON이 원래 스냅샷과 일치했고 두 DB의 바이트는 그대로였다. 정상·판정 불가 기록 추출, 손상 행을 건너뛴 검사의 추출, 기존 파일 덮어쓰기는 거부됐다. 실제 사용자 이력은 검사하지 않았다.
- **FastAPI 0.168.1**. 메시지 길이 제한을 34가지로 바꿔 라우터 캐시 용량(32개)을 넘긴 뒤에도 엔드포인트 함수가 같고 각 앱의 검증과 OpenAPI 제한이 유지됐다. Studio 앱을 10,000회 교체하며 재연결·취소·재생을 검사했다. 보조 앱을 합쳐 12,001개를 생성·종료했고 남은 서비스는 0개였다. 250회부터 종료까지 경로 메타데이터 41개 표본이 모두 9건이었다. 이 수는 사용한 경로에 따른 관측값이다. 다른 앱의 동적 엔드포인트와 향후 라이브러리 변경에도 상한을 보장하지는 않는다.

### 위임 판정과 빌드 경고 추가 검증

2027-01-02, Agent Loom `ac71273`과 Studio `c5c41ac`을 기준으로 변경 전후를 비교했다.

- Agent Loom의 임시 SQLite에서 `--conservative`로 자식 사본만 지정하면 6건 모두 판정 불가였다. 부모 사본을 더하면 연결 1건, 고아 의심 1건, 판정 불가 4건(부모 부재·소유자 불일치·요청만 남은 호출·중단 응답)이었다. 고아 의심 건만 추출했고 두 사본은 바이트 단위로 동일했다.
- 모의 위임 실행 중 부모 쓰기를 SQLite 트리거로 생략하거나 자식 쓰기를 거부하면 실행이 실패했다. 별도 연결에서 기존 부모가 유지되고 새 자식이 커밋되지 않았음을 확인했다.
- Studio의 `npm --prefix frontend run build`에서 진입 청크가 1,403.64 kB에서 850.12 kB로 줄었다. React 런타임(217.84 kB)과 xterm(333.90 kB)은 HTML의 `modulepreload`에 포함됐다. 900 kB 경고 기준은 유지했다. 초기 전송량 감소를 뜻하지 않는다.

### 삭제 증거와 중단된 부모 턴

Agent Loom `28ced44`와 Studio `6c3d9d7` 이후의 변경을 임시 SQLite와 모의 Runtime으로 검증했다. 실제 사용자 이력과 모델은 사용하지 않았다.

- `tests/agent/test_history.py`에서 Provider를 바꾼 뒤 위임 전후 모두 원래 DB에 체크포인트가 남았다. 삭제 후 늦은 체크포인트는 부모를 복원하지 않았다.
- Agent Loom `test_turn_crash.py`에서 위임 결과를 받은 도구가 `os._exit`로 종료됐다. 기존 부모는 이전 커밋과 같았고, 별도 백업을 바이트 단위로 보존하면서 새 DB에 중단된 부모 턴과 자식 하나를 함께 복구했다.
- Agent Loom `test_recover_turn.py`와 `test_check_delegated_history.py`에서 소비한 Run 재복구, 삭제 증거가 있는 부모 복구, 기존 출력 덮어쓰기, 백업 누락·해시 불일치·삭제 증거 충돌 시 자식 추출을 거부했다.

### Node 채팅 클라이언트 메모리

Node 24.13.0에서 한 주기마다 두 세션을 만들고 메시지 전송, 스트림 단절, 재연결과 순번 재생, 이력 확인, 삭제를 반복했다. 약 2초 주기로 3시간 45분간 6,640주기(HTTP 요청 101,260건)를 실행했다. GC 직후 표본에서 RSS는 최대 65.5 MiB, 마지막 사용 힙은 8.5 MiB였고 이전의 58→122 MiB 급증은 재현되지 않았다. 별도 기본 설정과 제한 대조군도 각각 160분간 실행해 RSS가 두 경우 모두 68 MiB 미만이었다.

재시도 대기와 응답 간격을 줄인 가속 시험에서 V8의 새 객체 영역(`new_space`)이 최대 128 MiB로 커졌다. 3,000주기 후 RSS는 123.4 MiB였다. 진단용으로만 `--max-semi-space-size=4`를 적용하면 이 영역은 최대 8 MiB, RSS는 70.6 MiB였다. 가속 750주기와 저속 150주기를 5회 교대로 실행한 뒤에는 두 쪽 모두 새 객체 영역이 1 MiB로 줄었지만 RSS는 156.2와 70.6 MiB였다. Windows 작업 집합에서 256 KiB 단위의 전용 읽기·쓰기 영역이 차이의 약 83 MiB를 차지했다.

가속 480주기와 저속 60주기를 15회 반복했을 때 저속 구간의 같은 지점에서 RSS가 첫 6회까지 약 188 MiB로 올라갔고 이후 9회는 187.6~188.3 MiB였다. 마지막 GC 후 사용 힙은 8.6 MiB였다. 대조 시험 결과는 V8 새 객체 영역 확장 뒤에도 메모리가 남는 패턴과 일치했다. Windows의 영역 크기만으로 할당 주체를 식별할 수 없고, 이전 실행은 영역별 계측이 없어 당시 원인을 확정할 수 없다. 장시간 회귀를 확인할 때는 같은 부하 구간의 RSS, `heapUsed`, `heapTotal`, `external`, `v8.getHeapSpaceStatistics()`를 함께 비교한다. 브라우저 렌더링과 실제 모델은 이번 측정에서 제외했다.

## 검증하지 못한 범위

- 실제 테스트 PC와 SSD에서 허용 디스크 지정 흐름: 실제 Linux 장비의 디스크 목록(NVMe multipath, LVM·md·LUKS 루트, util-linux 2.27~2.32), 실제 원격 sshd로 하는 조회(원격 cmd 셸 포함), 장치를 다시 꽂았을 때의 지정 해제, 실제 SSD의 by-id 대상 "모두 허용" 무승인 실행(WSL 가상 디스크와 가짜 셸 함수로만 확인)
- Studio 정책을 단 Claude "모두 허용"의 실제 CLI 실행 (훅이 승인 카드로 이어지는 것은 agent-loom에서 실제 CLI로 확인)
- 실제 원격 sshd 접속: 비밀번호·패스프레이즈 프롬프트, 처음 보는 호스트 키 확인, 원격 PTY 동작
- Local LLM, OpenAI 호환 Provider의 실제 모델 호출 (구성과 Tool 경로, 질문·계획 카드의 HTTP 흐름은 Mock LLM으로 테스트)
- 질문·계획·할 일 도구의 실제 Claude·로컬 모델 호출
- 추론("생각") 표시의 실제 Claude·로컬 모델 호출 (블록 표시와 패널 동작은 가짜 이벤트로 자동 테스트)
- Claude API 키 인증
- Windows 폴더 선택 창: ZIP 배포본을 외부 브라우저 모드로 실행했을 때의 포커스, 회사 PC(그룹 정책)에서의 포커스
- WebView2가 설치되지 않은 새 Windows 환경. 브라우저 대체는 설치된 WebView2의 초기화 실패를 유도해 확인했다.
- Linux/macOS 호스트, PowerShell 7(`pwsh`)
