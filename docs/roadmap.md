# SSD Studio Roadmap

MVP(1~2단계) 이후의 계획이다. 3단계의 "구현한 것"을 빼면 아래 항목은 **구현되지 않았다.**

| 단계 | 내용 | 상태 |
|---|---|---|
| 1. Foundation | agent-loom 패키지 의존, 저장소 분리, 범용 Agent UI 재사용 | MVP |
| 2. SSD Studio MVP | 프로젝트, Worktree, 터미널, SSH, 모델 선택, 에이전트 연동 | MVP |
| 3. Agent Integration | 실행 환경 역할(개발 PC·테스트 PC), 터미널별 테스트 SSD 지정, Claude 자체 셸 명령 정책, 디스크 목록·시스템 디스크 판별 | 일부 구현([architecture.md](architecture.md) 5.4, 7절) |
| | Codex SDK 런타임, Worktree 변경분 검토·초안 첨부, 로컬 브라우저 미리보기 | 0.0.2 |
| | QEMU 환경 역할, 계정 권한 차단, `sds` CLI, 공유 터미널 안정화 | 예정 |
| 4. SSD Freeze-Dry | 실제 SSD 응답 수집, 프로파일 관리, QEMU 정적 응답 재현 | 예정 |
| 5. Virtual Machine Integration | QEMU VM 관리, Guest OS 터미널 통합, 에이전트 제어 | 예정 |
| 6. Advanced Emulation | 상태 머신, 동적 SMART, 오류 주입, Windows/Linux Guest 검증 | 예정 |
| 7. Automated QA | Build → Deploy → Test → Analyze → Fix → Retest | 예정 |

## 3. Agent Integration

구현한 것: 실행 환경 역할(`dev`/`test`), 터미널별 테스트 SSD 지정, 명령 분류기의 대상 식별과 판정 규칙, Claude 자체 셸의 명령 정책과 "모두 허용" 모드, 디스크 목록 조회(로컬·WSL·키 인증 SSH)와 목록에서 고르는 지정, 목록으로 하는 같은 장치 판정 보강(by-id·mapper, 디스크 번호와 드라이브 문자, Git Bash 이름, NVMe 네이티브 multipath), 시스템 디스크 판별(지정해도 묻는다), 다시 조회했을 때 바뀐 장치의 지정 해제([architecture.md](architecture.md) 5.4, 7절). 실제 테스트 PC와 SSD에서는 아직 확인하지 않았다. 아래는 설계만 하고 구현하지 않았다.

- **격리된 QEMU 환경 역할**: 세 번째 역할. 실제 장치 passthrough가 없고 호스트의 중요 자원에 접근할 수 없는 VM이다. 높은 자율성을 허용한다(분류하지 않거나 결과를 묻는 데 쓰지 않는다). 역할은 사용자가 등록할 때 고르고 Studio는 추측하지 않는다. VM 관리는 5단계다.
- **디스크 목록 후속**(범위 밖으로 남긴 것): 장치 정기 감시(지금은 사용자가 조회할 때만 바뀜을 안다), diskpart `volume:N`·`\\.\HarddiskVolumeN` 대응, SCSI generic(`/dev/sgN`)과 SATA/SAS 세부 정보, 비밀번호 인증 SSH 호스트의 목록 조회.
- **테스트 PC 계정 권한으로 하는 실제 차단**: 지금 정책은 묻기만 한다. 테스트 PC에서 에이전트가 쓰는 계정의 장치 접근 권한(udev 규칙, 그룹 등)으로 지정하지 않은 장치를 실제로 막는다.
- **후속 검토**. 변경분의 브랜치 간 비교와 GitHub PR 동기화, 미리보기의 개발 서버 자동 탐지, SSH 포워딩, 에이전트 브라우저 제어는 이후 범위다.
- **`sds` CLI**: 프로젝트, 터미널, 테스트 환경, 장치, 산출물 배포, 동결건조, QA를 관리하는 인터페이스다. 장치 명령을 중계하는 도구가 아니다. 실행 중인 SSD Studio 서버의 REST API를 호출하고 GUI와 같은 Service API를 쓴다(`sds help`, `sds help <명령>`). 테스트 SSD 지정, 승인, 산출물 등록은 사용자만 하므로, 에이전트가 `sds`로 스스로 지정·승인하거나 산출물을 등록할 수 없어야 한다(`artifact_run`의 다른 호스트 예외가 이 전제에 기댄다, [architecture.md](architecture.md) 7.5).
- **산출물 배포**: SSH/WSL 대상으로 산출물 복사 후 실행.
- **공유 터미널 안정화**: 셸 통합(OSC 133)으로 명령 경계와 exit code를 sentinel 없이 수집. 그러면 실행 파일 탭이 명령 뒤에 셸로 남고 같은 탭에서 다시 실행할 수 있다(지금은 명령 프로세스가 끝나면 탭도 끝난다, [architecture.md](architecture.md) 9.3).
- 데스크톱 셸(pywebview) 패키징.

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
