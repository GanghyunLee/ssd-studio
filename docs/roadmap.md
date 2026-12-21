# SSD Studio Roadmap

1~2단계의 구현을 완료했다. 3단계와 5단계의 구현 현황과 남은 작업은 아래에 정리한다.

| 단계 | 내용 | 상태 |
|---|---|---|
| 1. Foundation | agent-loom 패키지 의존, 저장소 분리, 범용 Agent UI 재사용 | 구현 완료 |
| 2. SSD Studio MVP | 프로젝트, Worktree, 터미널, SSH, 모델 선택, 에이전트 연동 | 구현 완료 |
| 3. Agent Integration | 에이전트 실행 정책과 허용 디스크 관리, 산출물 배포, `sds` 조회, 공유 터미널 안정화, Windows 내장 창 | 일부 구현 |
| 4. SSD Freeze-Dry | 실제 SSD 응답 수집, 프로파일 관리, QEMU 정적 응답 재현 | 예정 |
| 5. Virtual Machine Integration | 격리된 QEMU 가상 머신과 사용자 시리얼 콘솔, 후속 에이전트 제어 | 일부 구현 |
| 6. Advanced Emulation | 상태 머신, 동적 SMART, 오류 주입, Windows/Linux Guest 검증 | 예정 |
| 7. Automated QA | Build → Deploy → Test → Analyze → Fix → Retest | 예정 |

## 3. Agent Integration

### 구현 현황

- 터미널별 허용 디스크와 목록 확인, 하단 도크, Claude 자체 셸의 명령 정책과 ‘모두 허용’ 모드를 구현했다. [아키텍처 7절](architecture.md#7-안전-정책)
- 로컬·WSL·SSH에서 디스크 목록을 조회하고 허용 디스크를 고를 수 있다. SSH는 키로 자동 조회하거나 계정 로그인으로 직접 조회한다. 장치 이름 대응(by-id·mapper, Windows 디스크 번호·드라이브 문자, Git Bash 이름, NVMe multipath)과 시스템 디스크 판별을 지원한다. 새 조회에서 지정 장치가 바뀐 것을 확인하면 지정을 해제한다. [아키텍처 5.4절](architecture.md#54-디스크-목록-diskservice)
- Codex SDK 런타임, Worktree 변경분 검토·초안 첨부, 로컬 주소를 직접 입력하는 브라우저 미리보기를 0.0.2에 추가했다.
- **Windows 데스크톱 내장 창.** Windows x64 ZIP 배포본은 서버 준비 후 pywebview와 WebView2로 Studio를 연다. 창을 닫으면 Studio가 터미널과 자식 프로세스를 정리한다. `--browser`나 엔진 시작 실패 대화 상자에서 기본 브라우저를 선택할 수 있다. [Windows 배포 방법](../README.md#windows-실행-파일배포용)
- 파일형 산출물을 POSIX SSH 호스트와 WSL 배포판에 복사해 검증한 뒤 실행한다. 배포 결과에 소스와 대상, SHA-256, 전송 상태와 종료 코드를 표시한다. 실행 상태를 확인할 수 없는 연결 단절은 별도로 표시한다. [산출물 배포](architecture.md#910-복사-후-실행)
- `sds help`와 프로젝트·터미널·실행 환경·디스크 조회를 제공한다. 조회 토큰은 브라우저 설정에서 발급하고 폐기하며, 실행 중인 Studio의 REST API에서 지정된 조회에만 쓸 수 있다. [CLI 사용법](../README.md#sds-cli)
- **공유 터미널 안정화.** PowerShell, Bash·Git Bash, WSL Bash에서 OSC 133으로 프롬프트와 명령 경계를 추적한다. CMD·SSH와 통합 초기화 실패에는 sentinel을 사용한다. 지원 셸의 산출물 탭은 출력과 셸을 유지하고 프롬프트 복귀 뒤 같은 탭에서 다시 실행한다. [셸별 지원 범위](architecture.md#52-공유-명령-실행) · [산출물 터미널](architecture.md#93-산출물-터미널)
- 검증은 Windows PowerShell·CMD·Git Bash, WSL Ubuntu, WSL 내부의 네이티브 Bash PTY와 Windows OpenSSH 클라이언트의 루프백 연결에서 수행했다. Chrome에서 같은 탭의 이전 출력과 최신 종료 코드를 확인했다. 표식 분할·누락, 초기화 실패, 대기 중 쓰기 회수, 시간 초과 뒤 늦은 이벤트는 모의 PTY로 재현했다. 루프백 SSH는 AsyncSSH 테스트 서버를 사용했으며 외부 OpenSSH 서버와 PowerShell 7은 검증 범위에 포함하지 않았다.

### 남은 작업

1. **실제 테스트 PC와 SSD에서 검증.** 로컬 Windows·WSL과 루프백 SSH에는 검증 기록이 있다. 실제 원격 `sshd` 접속과 디스크 조회, SSD 재연결 후 지정 해제, 시스템 디스크 승인 표시, Studio 정책을 단 Claude 자체 셸의 승인 흐름을 확인하고 결과를 기록한다. [현재 검증 범위](../README.md#검증하지-못한-범위)
2. **테스트 PC의 OS 권한 적용.** 에이전트 실행 계정에 필요한 장치 접근만 부여하고, 미지정 장치와 시스템 디스크에 대한 접근 거부를 운영체제 수준에서 확인한다. 장치 재연결과 SSH 재접속 뒤에도 권한이 올바른 대상에 적용되는지 검증한다. [아키텍처 7.8절](architecture.md#78-범위와-한계)
3. **게스트 에이전트 제어.** 5단계 콘솔은 사용자 전용이다. 에이전트 권한과 게스트 격리 검증 기준을 별도로 마련하고, 호스트 셸에 적용하는 기존 안전 정책은 유지한다.

### 개선 후보

- **디스크 목록의 최신성과 식별 신뢰도.** 장치 정기 감시 또는 실행 전 재조회를 검토한다. 목록 확인이 켜져 있으면 조회 실패나 식별 불가 상태에서 승인을 요청한다. 목록 패널에 표시하는 조회 시각과 함께 터미널의 지정 표시에서도 현재 승인 조건과 그 이유를 확인할 수 있게 한다. [아키텍처 7.8절](architecture.md#78-범위와-한계)
- **원격 셸의 실행 환경 확인.** SSH 로그인·프롬프트와 접속한 환경을 확인하는 원격 통합을 검토한다. 기존 SSH 경로에서는 알 수 없는 실행 환경을 근거로 승인을 생략하지 않는다. [아키텍처 7.8절](architecture.md#78-범위와-한계)
- **디스크 조회 범위 확장.** Windows의 diskpart `volume:N`·`\\.\HarddiskVolumeN`, Linux의 SCSI generic(`/dev/sgN`, `/dev/bsg/*`) 대응과 SATA/SAS 상세 정보를 보강한다. 페이지 파일이나 별도 시스템 마운트가 있는 디스크도 보호 대상으로 볼지 검토한다. [아키텍처 7.8절](architecture.md#78-범위와-한계)
- **변경 검토와 미리보기 확장.** 브랜치 간 비교, GitHub PR 동기화, 개발 서버 자동 탐지, SSH 포워딩, 에이전트 브라우저 제어를 후속 범위로 검토한다.

## 4. SSD Freeze-Dry (동결건조)

- 실제 NVMe SSD의 Identify, SMART, Get Log Page, Security Send/Receive 응답 수집과 프로파일 저장. SATA/SAS는 이후.
- 프로파일 스키마: 명령 파라미터, Offset, Length, Payload 기준 응답. 수집 응답과 인위 정의 응답을 구분하는 출처 표시.
- 선언형 응답 규칙, Completion Status 재현, 미정의 명령 Abort(드라이버 필수 명령은 정상 에뮬레이션).
- UI: 좌측 사이드바의 "SSD 프로파일" 영역.

## 5. Virtual Machine Integration

하단 도크에서 로컬 Linux·WSL2·등록한 Linux SSH 호스트와 게스트 이미지를 선택하고 QEMU를 시작·조회·중지한다. KVM과 TCG 초기화를 확인한다. 전용 raw 디스크의 임시 스냅샷만 연결하며 장치 passthrough, 폴더 공유, 게스트 네트워크를 사용하지 않는다. 기존 터미널에서 사용자 전용 시리얼 콘솔을 열고 다시 연결할 수 있다. [사용법](../README.md#격리된-qemu-가상-머신) · [호스트 잠금과 QMP 계약](architecture.md#55-격리된-qemu-가상-머신)

### 검증 환경

| 실행 경로 | 실제 확인한 동작 |
|---|---|
| WSL2 Ubuntu 내부에서 Studio 서비스의 로컬 Linux 경로 실행 | 게스트 부팅, 시리얼 입출력·재연결, 중복 시작 차단, 중지 |
| Windows → WSL2 Ubuntu | 이미지 선택, 부팅, 시리얼 입출력·재연결, 중복 시작 차단, 중지. Chrome에서도 도크에서 시작하고 터미널에서 커널 버전을 조회한 뒤 전원을 껐다. |
| Windows OpenSSH → Studio에 임시 등록한 같은 WSL2 Ubuntu의 OpenSSH 서버 | 부팅과 콘솔, 단절 시 상태 확인 불가, 재접속 후 같은 UUID 조회·콘솔 재연결, 중지 |

QEMU 10.2.1에서 실행 계정에 KVM 권한이 없어 TCG를 사용했다. 자동 테스트는 직접 만든 x86 BIOS 시리얼 응답 이미지를 사용한다. 별도로 Ubuntu 커널 7.0.0-38과 BusyBox를 넣은 Linux 이미지에서 셸 응답과 루프백만 있는 네트워크를 확인했다. Studio의 실제 모델 요청은 사용하지 않았다.

### 남은 작업

- 별도 물리 Linux 호스트, 외부망 SSH, KVM 가속 환경에서 검증한다.
- 게스트 에이전트 제어, 가상 SSD 연결·해제, 저수준 NVMe 에뮬레이션을 검토한다. 실제 SSD 응답 수집과 재현은 4단계 후속 작업이다.

## 6. Advanced Emulation

- 사용자 정의 상태 변수와 전이, I/O·명령 횟수·시간·Reset·Power Cycle에 따른 SMART/Error Log 변화.
- 조건부 오류 주입. 원본 프로파일과 실행 중 상태의 분리.
- Linux Guest 우선, 이후 Windows Guest(기본 NVMe 드라이버).

## 7. Automated QA

- 테스트 시나리오 정의, 실행 기록(명령, 입력, 예상/실제 결과, exit code, 로그, 환경, 실행 파일 버전, 대상 장치).
- 반복 실행, 결과 비교, 회귀 테스트, 실패 분석 후 재검증.
