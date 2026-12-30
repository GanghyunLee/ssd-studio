# SSD Studio Roadmap

1~3단계의 구현을 완료했다. 3단계의 운영 환경 확인 항목과 4~5단계의 구현 현황은 아래에 정리한다.

| 단계 | 내용 | 상태 |
|---|---|---|
| 1. Foundation | agent-loom 패키지 의존, 저장소 분리, 범용 Agent UI 재사용 | 구현 완료 |
| 2. SSD Studio MVP | 프로젝트, Worktree, 터미널, SSH, 모델 선택, 에이전트 연동 | 구현 완료 |
| 3. Agent Integration | 에이전트 실행 정책과 허용 디스크 관리, 산출물 배포, `sds` 조회, 공유 터미널 안정화, Windows 내장 창 및 업데이트 | 구현 완료 |
| 4. SSD Freeze-Dry | 로컬·SSH NVMe 조회, Linux 실호스트 수집기, 외부 기록 변환과 QEMU 재생 | 구현, 실장치 검증 대기 |
| 5. Virtual Machine Integration | QEMU ISO 설치·영구 VM, 임시 이미지, 사용자 그래픽·시리얼 콘솔 | 일부 구현 |
| 6. Advanced Emulation | Vendor 상태 규칙, 가상 Format 및 동적 SMART, Windows/Linux Guest 검증 | 일부 구현 |
| 7. Automated QA | Build → Deploy → Test → Analyze → Fix → Retest | 예정 |

## 3. Agent Integration

### 구현 현황

- 터미널별 허용 디스크와 목록 확인, 하단 도크, Claude 자체 셸의 명령 정책과 ‘모두 허용’ 모드를 구현했다. [아키텍처 7절](architecture-safety.md#7-안전-정책)
- 로컬·WSL·SSH에서 디스크 목록을 조회하고 허용 디스크를 고를 수 있다. SSH는 키로 자동 조회하거나 계정 로그인으로 직접 조회한다. 장치 이름 대응(by-id·mapper, Windows 디스크 번호·드라이브 문자, Git Bash 이름, NVMe multipath)과 시스템 디스크 판별을 지원한다. 새 조회에서 지정 장치가 바뀐 것을 확인하면 지정을 해제한다. [아키텍처 5.4절](architecture-terminal.md#54-디스크-목록-diskservice)
- Codex SDK 런타임, Worktree 변경분 검토·초안 첨부, 로컬 주소를 직접 입력하는 브라우저 미리보기를 0.0.2에 추가했다.
- **Windows 데스크톱 내장 창.** Windows x64 ZIP 배포본은 서버 준비 후 pywebview와 WebView2로 Studio를 연다. 창을 닫으면 Studio가 터미널과 자식 프로세스를 정리한다. `--browser`나 엔진 시작 실패 대화 상자에서 기본 브라우저를 선택할 수 있다. [Windows 배포 방법](../README.md#windows-실행-파일배포용)
- **Windows 업데이트 후 재시작.** 검증된 ZIP으로 전환하고 시작이 확인된 버전을 기존 바로가기로도 연다. 재시작에는 사용자 지정 데이터 디렉터리와 실행 옵션이 유지된다. 시작 실패 시 이전 버전으로 복구한다. [업데이트 계약](architecture-distribution.md#101-업데이트)
- 파일형 산출물을 POSIX SSH 호스트와 WSL 배포판에 복사해 검증한 뒤 실행한다. 배포 결과에 소스와 대상, SHA-256, 전송 상태와 종료 코드를 표시한다. 실행 상태를 확인할 수 없는 연결 단절은 별도로 표시한다. [산출물 배포](architecture-workspace.md#910-복사-후-실행)
- `sds help`와 프로젝트·터미널·실행 환경·디스크 조회를 제공한다. 조회 토큰은 브라우저 설정에서 발급하고 폐기하며, 실행 중인 Studio의 REST API에서 지정된 조회에만 쓸 수 있다. [CLI 사용법](../README.md#sds-cli)
- **공유 터미널 안정화.** PowerShell, Bash·Git Bash, WSL Bash에서 OSC 133으로 프롬프트와 명령 경계를 추적한다. CMD·SSH와 통합 초기화 실패에는 sentinel을 사용한다. 지원 셸의 산출물 탭은 출력과 셸을 유지하고 프롬프트 복귀 뒤 같은 탭에서 다시 실행한다. [셸별 지원 범위](architecture-terminal.md#52-공유-명령-실행) · [산출물 터미널](architecture-workspace.md#93-산출물-터미널)
- 검증은 Windows PowerShell·CMD·Git Bash, WSL Ubuntu, WSL 내부의 네이티브 Bash PTY와 Windows OpenSSH 클라이언트의 루프백 연결에서 수행했다. Chrome에서 같은 탭의 이전 출력과 최신 종료 코드를 확인했다. 표식 분할·누락, 초기화 실패, 대기 중 쓰기 회수, 시간 초과 뒤 늦은 이벤트는 모의 PTY로 재현했다. 루프백 SSH는 AsyncSSH 테스트 서버를 사용했으며 외부 OpenSSH 서버와 PowerShell 7은 검증 범위에 포함하지 않았다.
- **게스트 에이전트 명령.** 사용자가 환경 그룹에 넣은 POSIX 게스트의 시리얼에서 로그인한 뒤 에이전트 명령을 개별 승인할 수 있다. 승인 요청과 명령 실행 사이에 사용자가 콘솔을 조작하면 승인이 무효화된다. 실행 결과는 해당 명령의 출력으로 한정한다. 대상 제한, 승인과 출력 범위는 모의 콘솔로 검증했다. [환경 그룹 사용법](../README.md#에이전트에-환경-그룹으로-요청하기) · [시리얼 콘솔 계약](architecture-vm.md#55-격리된-qemu-가상-머신)

### 운영 환경에서 확인할 항목

실제 사용에서 아래 항목을 확인하고, 문제가 발견되면 재현 조건을 기록해 수정한다.

1. **실제 테스트 PC와 SSD.** 원격 `sshd` 접속과 디스크 조회, SSD 재연결 후 목록 갱신과 지정 해제, 시스템 디스크 승인 표시, Studio 정책을 단 Claude 자체 셸의 승인 흐름을 확인한다. [현재 검증 범위](verification.md#검증하지-못한-범위)
2. **테스트 PC 계정의 장치 권한.** 운영체제에서 에이전트 실행 계정에 필요한 장치 접근만 부여한다. 미지정 장치와 시스템 디스크에 대한 접근이 거부되는지 확인하고, 장치 재연결과 SSH 재접속 뒤에도 권한이 올바른 대상에 적용되는지 확인한다. [아키텍처 7.8절](architecture-safety.md#78-범위와-한계)
3. **실제 VM의 게스트 명령.** POSIX 게스트 시리얼에서 개별 승인, 사용자 조작 뒤 승인 무효화, 실행 중 제어권 회수를 확인한다. 게스트만 선택한 그룹에서는 명령이 호스트나 다른 콘솔에 전달되지 않는지 확인한다.

### 개선 후보

- **디스크 목록의 최신성과 식별 신뢰도.** 공유 터미널에서 목록 확인을 켠 쓰기의 승인 생략 후보는 실행 전에 재조회한다. 장치 정기 감시와 터미널 지정 표시에서 현재 승인 조건과 이유를 확인하는 방법을 검토한다. [아키텍처 7.8절](architecture-safety.md#78-범위와-한계)
- **원격 셸의 실행 환경 확인.** SSH 로그인·프롬프트와 접속한 환경을 확인하는 원격 통합을 검토한다. 기존 SSH 경로에서는 알 수 없는 실행 환경을 근거로 승인을 생략하지 않는다. [아키텍처 7.8절](architecture-safety.md#78-범위와-한계)
- **디스크 조회 범위 확장.** Windows의 diskpart `volume:N`·`\\.\HarddiskVolumeN`, Linux의 SCSI generic(`/dev/sgN`, `/dev/bsg/*`) 대응과 SATA/SAS 상세 정보를 보강한다. 페이지 파일이나 별도 시스템 마운트가 있는 디스크도 보호 대상으로 볼지 검토한다. [아키텍처 7.8절](architecture-safety.md#78-범위와-한계)
- **변경 검토와 미리보기 확장.** 브랜치 간 비교, GitHub PR 동기화, 개발 서버 자동 탐지, SSH 포워딩, 에이전트 브라우저 제어를 후속 범위로 검토한다.

## 4. SSD Freeze-Dry (동결건조)

- [사용 방법](virtual-machines.md#ssd-동결건조) · [계약](architecture-vm.md#556-ssd-동결건조) · [QEMU 빌드](../packaging/qemu/README.md)
- Windows와 Linux 로컬 NVMe의 Identify Controller, SMART/Health 및 선택적 Firmware Slot 로그 수집을 구현했다. Security Send/Receive는 외부에서 기록한 명령과 결과를 가져온다. 자동 발행하지 않는다. 수집과 직접 정의를 구분하고, 위치·길이·입력까지 일치하는 규칙으로 완료 상태와 응답을 재현한다.
- WSL2 Ubuntu의 QEMU 10.2.1 확장으로 [관리 큐 명령](../packaging/qemu/verify.py)과 [Studio 시작·재접속](../tests/integration/test_vm_live.py)을 확인했다. 후자는 `SSD_STUDIO_VM_LIVE=1`, `SSD_STUDIO_QEMU_SSD_DIR`에 WSL 빌드의 bin 경로를 지정하고 `test_freeze_dry_wsl`을 실행한다. [Alpine 커널 게스트](../tests/integration/verify_ssd_guest.py)에서는 합성 Identify, 1 GiB 네임스페이스, 두 번의 SMART 응답 일치와 미정의 로그 Abort를 검증했다.
- 장치 조회는 모의 테스트로 검증했다. 실제 SSD 및 Windows 게스트 호환성, 별도 물리 호스트의 KVM과 SSH 조합은 추가 검증 대상이다. [Linux 6.12 수집기](../packaging/nvme-collector/README.md)는 관리자가 테스트 호스트에 설치하고 Studio에서 한 세션씩 가져온다. 커널 객체를 빌드했으며 실장치 검증은 남아 있다.
- 전용 QEMU에서 가상 Format에 따른 LBA 크기 변경, Set/Get Features, Vendor 명령 상태 변화와 대량 Telemetry를 qtest로 검증했다. Alpine 게스트에서 가상 읽기 전후의 SMART 증가를 확인했다. SATA/SAS와 임의의 펌웨어 동작은 지원하지 않는다.

## 5. Virtual Machine Integration

터미널 탭 줄 오른쪽의 **가상 머신**에서 로컬 Windows·Linux, WSL2 또는 SSH로 등록한 Windows·Linux 호스트를 선택한다. 설치 ISO를 전송하고 Linux 또는 Windows Server 2025 프로필로 전용 qcow2 디스크를 만든다. 대상 계정별로 여러 VM을 보관하고 동시에 실행한다. 개별 탭을 닫아도 관리 목록에서 다시 열 수 있다. 임시 raw 스냅샷은 Linux 호스트에서 제공한다. 사용자는 그래픽·시리얼 콘솔에 다시 연결할 수 있다. 실제 데이터 디스크는 실행별로 선택하며 게스트 네트워크와 폴더 공유는 비활성화한다. [사용법](virtual-machines.md) · [호스트 잠금과 QMP 계약](architecture-vm.md#55-격리된-qemu-가상-머신)

### 검증 환경

로컬 Windows 10 x64에서는 Windows용 QEMU 11.2.0의 WHPX·TCG를 사용했다. WSL2 Ubuntu에서는 QEMU 10.2.1과 TCG를 사용했다. 실행 계정에 KVM 권한이 없었다. Studio에서 실제 AI 모델에 요청하지 않았다.

| 실행 경로 | 실제 확인한 동작 |
|---|---|
| Windows → 네이티브 Windows QEMU | Microsoft Server 2025 Standard Evaluation x64 영문 ISO 8,152,356,864바이트 전송, WHPX·Westmere·1 vCPU·4096 MiB·64 GiB AHCI 설치, QMP ISO 분리, ACPI 종료, 디스크 단독 재시작과 첫 관리자 암호 설정 화면, RFB 1024×768 수신, 종료 후 qemu-img 검사 |
| Windows·WSL2 → 격리된 다중 VM | 서로 다른 영구 VM 동시 실행, Windows에서 한 VM을 리셋·정지·재시작·삭제하는 동안 다른 VM의 RFB 연결 유지, WSL2에서 중복 시작 경합과 일부 기록 손상 시 다른 VM의 시리얼 연결 및 ISO 분리 |
| Windows → 임시 Windows 저장소 | 자동 가속과 TCG 강제 사용, 더미 ISO, 경로 교체 차단, Studio 서비스 재생성 후 중복 실행 거절, 시리얼 연결, RFB 인사말, 실행 중 매체 분리·삭제와 디스크 재시작 |
| WSL2 Ubuntu → Windows Server 2025 | 같은 Microsoft ISO의 SHA-256 대조, TCG·max·2 vCPU·4096 MiB·64 GiB SATA VM에서 Windows Server Setup 언어 선택 화면까지 부팅 |
| Windows OpenSSH 클라이언트 → Windows의 루프백 AsyncSSH 시험 서버 | CMD·PowerShell에서 [임시 VM 시작](../tests/integration/test_vm_windows_ssh.py)과 상태 조회, 그래픽 단절과 unknown, 시험 서버 재시작 후 같은 실행 UUID·디스크·ISO·가속기 확인과 RFB 재연결 |
| WSL2 Ubuntu 안에서 Studio 서비스의 로컬 Linux 경로 실행 | Alpine virt ISO 전송, 영구 VM 생성, 그래픽 연결, 시리얼 로그인과 커널 버전 확인, 게스트 종료 |
| Windows → WSL2 Ubuntu | 설치 ISO 업로드와 SHA-256 검증, 희소 qcow2 생성, Alpine Extended 오프라인 설치, ISO 분리, 디스크 단독 부팅과 파일 저장, 임시 raw 시리얼 회귀 검증 |
| Chrome → Studio → WSL2 Ubuntu | Alpine virt ISO 업로드, VM 생성·시작, noVNC 입력·화면 확대·재접속, 로그인과 커널 버전 확인, 시리얼 콘솔 열기 |
| Windows OpenSSH → 같은 WSL2 Ubuntu의 임시 OpenSSH 서버 | Studio 재시작 후 실행 UUID와 디스크 복구, 단절 시 상태 확인 불가와 중복 실행 차단, 콘솔 재연결, ACPI 정상 종료와 재시작 후 파일 보존 |

[실제 VM 테스트](../tests/integration/test_vm_live.py)는 격리된 임시 홈과 자체 BIOS 시리얼 응답 이미지를 사용한다. 설치 시나리오는 [Alpine Extended 3.25.1 x86_64](https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/x86_64/alpine-extended-3.25.1-x86_64.iso.sha256)의 공식 SHA-256을 확인한다. 게스트는 네트워크 인터페이스가 루프백뿐이고 9p·virtiofs 공유가 없음을 검사한다. 기본 테스트의 모의 응답·전송 검증과 구분해 [별도 실행](verification.md#검증한-범위)한다.

네이티브 Windows 자동 검증은 [실행 방법](vm-windows.md#검증-방법)과 [테스트](../tests/integration/test_vm_windows_live.py)를 참고한다. 이 PC에서 WHPX와 max CPU 조합은 2 vCPU 부팅 정지, 1 vCPU 설치 중 게스트 오류가 발생했다. WHPX는 Westmere로 변경해 1 vCPU로 설치했다. Windows 첫 관리자 암호는 설정하지 않았다. Windows 설치 데이터의 보존은 설치 매체 없는 재부팅으로 확인했고 게스트 로그인 후 사용자 파일 검증은 하지 않았다.

### 남은 작업

- 별도 PC의 Windows OpenSSH 서버에서 원격 시작과 SSH 강제 단절, 사용자 세션 변경, 대용량 ISO 취소를 검증한다. 다른 Windows 계정에서 소켓 접근 거절도 별도로 확인한다.
- Windows Server 2025의 Linux·WSL2·TCG 전체 설치와 로그인 후 사용자 파일 보존, Windows WHPX 다중 vCPU 호환성을 검증한다.
- 별도 물리 Linux 호스트, 외부망 SSH, KVM 가속 환경에서 검증한다.
- 실행 중 가상 SSD 연결·해제를 검토한다. 시작 시 정적 프로파일 적용은 4단계에서 지원한다. 게스트 에이전트 명령의 실기 확인은 [3단계 운영 확인 항목](#운영-환경에서-확인할-항목)에 따른다.

### VM별 실제 데이터 디스크 연결

- [영구 VM 시작 시 선택](virtual-machines.md#실제-데이터-디스크-연결)한 호스트 디스크를 전용 qcow2와 함께 사용한다. [연결 한도](architecture-vm.md#553-실행별-실제-데이터-디스크) 안에서 여러 개를 선택할 수 있다. 로컬과 SSH에서 같은 검사를 수행한다. 호스트·VM·장치와 쓰기 위험을 매번 확인하며 전원을 끄면 선택이 해제된다. 콘솔 재접속은 기존 실행의 연결을 유지한다. WSL 대상, ESXi, PCI 컨트롤러 전달은 제외한다.
- **기능 검증**에는 폐기 가능한 임시 저장소만 사용했다. Ubuntu의 QEMU 10.2.1은 루프 장치, Windows QEMU 11.2.0은 파일을 `host_device`로 열었다. 두 호스트에서 32 GiB 가상 부팅 디스크와 512 MiB 추가 디스크, ISO를 함께 연결했다. Alpine Linux 3.23.8에서 `vda`·`vdb`와 추가 장치 일련번호를 확인했다. Windows Server 2025 설치 ISO로 부팅하는 동안 두 호스트 모두 QMP `query-blockstats`에서 추가 디스크의 읽기 2,048바이트와 쓰기 512바이트를 확인했다. 별도 BIOS 부팅 코드로 virtio와 SATA 각각 두 번째 디스크의 쓰기 결과도 대조했다.
- [Linux 블록 장치 테스트](../tests/integration/test_vm_linux_block.py)는 격리된 Linux 시험 환경에서 `SSD_STUDIO_VM_LINUX_BLOCK_LIVE=1`을 설정하고 루프 장치 생성 권한으로 실행한다. 새 파일을 연결한 루프 장치만 후보가 되도록 테스트용 sysfs 경로를 설정한다. 실제 QEMU의 fd 점유, QMP 검증, 시작 후 중복 점유 거절, 종료 후 해제를 확인했다. WSL2 안에서 이 어댑터를 따로 시험했으며 제품의 WSL 실행 대상에서는 실제 디스크 선택을 차단한다.
- [Windows SSH 테스트](../tests/integration/test_vm_windows_ssh.py)는 임시 파일 한 개만 반환하는 모의 장치 목록으로 실제 WMI 관리자와 QEMU를 시작한다. SSH 단절·복구 이후 같은 디스크와 VM을 재확인한다. 물리 SSD, Windows의 오프라인 `PhysicalDrive` 핸들, 별도 물리 PC 간 SSH 연결은 추가 검증 대상이다.

## 6. Advanced Emulation

- 사용자 정의 상태 변수와 전이, I/O·명령 횟수·시간·Reset·Power Cycle에 따른 SMART/Error Log 변화.
- 조건부 오류 주입. 원본 프로파일과 실행 중 상태의 분리.
- Linux Guest 우선, 이후 Windows Guest(기본 NVMe 드라이버).

## 7. Automated QA

- 테스트 시나리오 정의, 실행 기록(명령, 입력, 예상/실제 결과, exit code, 로그, 환경, 실행 파일 버전, 대상 장치).
- 반복 실행, 결과 비교, 회귀 테스트, 실패 분석 후 재검증.
