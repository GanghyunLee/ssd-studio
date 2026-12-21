# SSD Studio Roadmap

1~2단계의 MVP 구현을 완료했다. 3단계의 구현 현황과 남은 작업은 아래에 정리한다.

| 단계 | 내용 | 상태 |
|---|---|---|
| 1. Foundation | agent-loom 패키지 의존, 저장소 분리, 범용 Agent UI 재사용 | 완료 |
| 2. SSD Studio MVP | 프로젝트, Worktree, 터미널, SSH, 모델 선택, 에이전트 연동 | 완료 |
| 3. Agent Integration | 에이전트 실행 정책과 테스트 SSD 관리, 산출물 배포, 공유 터미널 안정화 | 일부 구현 |
| 4. SSD Freeze-Dry | 실제 SSD 응답 수집, 프로파일 관리, QEMU 정적 응답 재현 | 예정 |
| 5. Virtual Machine Integration | QEMU VM 관리, Guest OS 터미널 통합, 에이전트 제어 | 예정 |
| 6. Advanced Emulation | 상태 머신, 동적 SMART, 오류 주입, Windows/Linux Guest 검증 | 예정 |
| 7. Automated QA | Build → Deploy → Test → Analyze → Fix → Retest | 예정 |

## 3. Agent Integration

### 구현 현황

- 실행 환경 역할(`dev`/`test`), 터미널별 테스트 SSD 지정, Claude 자체 셸의 명령 정책과 ‘모두 허용’ 모드를 구현했다. [아키텍처 7절](architecture.md#7-안전-정책)
- 로컬·WSL·SSH에서 디스크 목록을 조회하고 테스트 SSD를 고를 수 있다. SSH는 키로 자동 조회하거나 계정 로그인으로 직접 조회한다. 장치 이름 대응(by-id·mapper, Windows 디스크 번호·드라이브 문자, Git Bash 이름, NVMe multipath)과 시스템 디스크 판별을 지원한다. 새 조회에서 지정 장치가 바뀐 것을 확인하면 지정을 해제한다. [아키텍처 5.4절](architecture.md#54-디스크-목록-diskservice)
- Codex SDK 런타임, Worktree 변경분 검토·초안 첨부, 로컬 주소를 직접 입력하는 브라우저 미리보기를 0.0.2에 추가했다. Windows 배포본은 PyInstaller로 빌드하며 실행하면 브라우저를 연다. [Windows 배포 방법](../README.md#windows-실행-파일배포용)

### 남은 작업

1. **실제 테스트 PC와 SSD에서 검증.** 로컬 Windows·WSL과 루프백 SSH에는 검증 기록이 있다. 실제 원격 `sshd` 접속과 디스크 조회, SSD 재연결 후 지정 해제, 시스템 디스크 승인 표시, Studio 정책을 단 Claude 자체 셸의 승인 흐름을 확인하고 결과를 기록한다. [현재 검증 범위](../README.md#검증하지-못한-범위)
2. **테스트 PC의 OS 권한 적용.** 에이전트 실행 계정에 필요한 장치 접근만 부여하고, 미지정 장치와 시스템 디스크에 대한 접근 거부를 운영체제 수준에서 확인한다. 장치 재연결과 SSH 재접속 뒤에도 권한이 올바른 대상에 적용되는지 검증한다. [아키텍처 7.8절](architecture.md#78-범위와-한계)
3. **공유 터미널 안정화.** OSC 133 셸 통합으로 명령 시작·종료와 종료 코드를 수집한다. 명령이 끝나도 실행 파일 탭의 셸을 유지하고 같은 탭에서 다시 실행할 수 있게 한다. 셸별 지원 범위, 명령 취소, 사용자 제어권 회수를 함께 검증한다. [아키텍처 9.3절](architecture.md#93-산출물-터미널)
4. **산출물 배포.** SSH·WSL 대상으로 산출물 복사와 실행을 연결한다. 대상 호스트·경로, 전송 결과, 실행 종료 코드를 남기고 전송이 실패하면 실행을 시작하지 않는다. 재시도 시 같은 버전을 식별할 수 있도록 체크섬을 기록한다.
5. **`sds` CLI.** 실행 중인 Studio 서버의 REST API를 호출해 GUI와 같은 서비스를 사용한다. 프로젝트·터미널·테스트 환경·장치 조회와 `sds help`부터 제공하고 관리 기능은 배포·동결건조·QA 구현에 맞춰 확장한다. 테스트 SSD 지정·승인·산출물 등록은 사용자 전용 권한으로 둔다. 등록된 산출물에 허용하는 원격 실행 예외는 이 권한 구분을 전제로 한다. [아키텍처 7.5절](architecture.md#75-판정-규칙-decide)
6. **격리된 QEMU 환경 역할.** 사용자가 등록 시 선택하는 세 번째 역할이다. 실제 장치 passthrough와 호스트 중요 자원 접근이 차단된 환경에서 높은 자율성을 허용한다. 역할 검증과 실제 사용은 5단계 VM 관리에 의존한다.
7. **데스크톱 셸 패키징.** pywebview로 내장 창을 제공하고 배포 환경에서 시작과 종료를 검증한다.

### 개선 후보

- **디스크 목록의 최신성과 식별 신뢰도.** 장치 정기 감시 또는 실행 전 재조회를 검토한다. 목록을 조회하지 않았거나 갱신에 실패했거나 장치 식별값이 없으면, 지정된 장치라도 승인으로 돌리는 방향을 우선 검토한다. 목록 패널에 표시하는 조회 시각과 함께 터미널의 지정 표시에서도 현재 승인 조건과 그 이유를 확인할 수 있게 한다. [아키텍처 7.8절](architecture.md#78-범위와-한계)
- **터미널의 현재 실행 환경 확인.** 사용자가 공유 터미널에서 직접 원격 셸이나 컨테이너에 들어가면 원래 환경의 테스트 SSD 지정이 다시 적용될 수 있다. 시작 환경으로 돌아왔음을 확인한 뒤 지정을 재활성화하는 방안을 공유 터미널 안정화와 함께 검토한다. [아키텍처 7.8절](architecture.md#78-범위와-한계)
- **디스크 조회 범위 확장.** Windows의 diskpart `volume:N`·`\\.\HarddiskVolumeN`, Linux의 SCSI generic(`/dev/sgN`, `/dev/bsg/*`) 대응과 SATA/SAS 상세 정보를 보강한다. 페이지 파일이나 별도 시스템 마운트가 있는 디스크도 보호 대상으로 볼지 검토한다. [아키텍처 7.8절](architecture.md#78-범위와-한계)
- **변경 검토와 미리보기 확장.** 브랜치 간 비교, GitHub PR 동기화, 개발 서버 자동 탐지, SSH 포워딩, 에이전트 브라우저 제어를 후속 범위로 검토한다.

## 4. SSD Freeze-Dry (동결건조)

- 실제 NVMe SSD의 Identify, SMART, Get Log Page, Security Send/Receive 응답 수집과 프로파일 저장. SATA/SAS는 이후.
- 프로파일 스키마: 명령 파라미터, Offset, Length, Payload 기준 응답. 수집 응답과 인위 정의 응답을 구분하는 출처 표시.
- 선언형 응답 규칙, Completion Status 재현, 미정의 명령 Abort(드라이버 필수 명령은 정상 에뮬레이션).
- UI: 좌측 사이드바의 "SSD 프로파일" 영역.

## 5. Virtual Machine Integration

- QEMU VM 생성·실행·종료·재시작, QMP 통신, 가상 SSD 연결·해제, 초기 상태 복원.
- Guest OS 터미널을 `PtyBackend` 구현(Serial Console/SSH)으로 추가해 중앙 터미널 영역에 통합. `Environment.kind = "qemu"`, `location = "vm"`, 역할은 격리된 QEMU(3단계).
- 저수준 NVMe 장치 에뮬레이션은 QEMU 확장으로 구현.

## 6. Advanced Emulation

- 사용자 정의 상태 변수와 전이, I/O·명령 횟수·시간·Reset·Power Cycle에 따른 SMART/Error Log 변화.
- 조건부 오류 주입. 원본 프로파일과 실행 중 상태의 분리.
- Linux Guest 우선, 이후 Windows Guest(기본 NVMe 드라이버).

## 7. Automated QA

- 테스트 시나리오 정의, 실행 기록(명령, 입력, 예상/실제 결과, exit code, 로그, 환경, 실행 파일 버전, 대상 장치).
- 반복 실행, 결과 비교, 회귀 테스트, 실패 분석 후 재검증.
