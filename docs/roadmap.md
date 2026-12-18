# SSD Studio Roadmap

MVP(1~2단계) 이후의 계획이다. 아래 항목은 **구현되지 않았다.**

| 단계 | 내용 | 상태 |
|---|---|---|
| 1. Foundation | agent-loom 패키지 의존, 저장소 분리, 범용 Agent UI 재사용 | MVP |
| 2. SSD Studio MVP | 프로젝트, Worktree, 터미널, SSH, 모델 선택, 에이전트 연동 | MVP |
| 3. Agent Integration | 공유 터미널 안정화, `sds` CLI, 장치 보호 정책, Codex 런타임 | 예정 |
| 4. SSD Freeze-Dry | 실제 SSD 응답 수집, 프로파일 관리, QEMU 정적 응답 재현 | 예정 |
| 5. Virtual Machine Integration | QEMU VM 관리, Guest OS 터미널 통합, 에이전트 제어 | 예정 |
| 6. Advanced Emulation | 상태 머신, 동적 SMART, 오류 주입, Windows/Linux Guest 검증 | 예정 |
| 7. Automated QA | Build → Deploy → Test → Analyze → Fix → Retest | 예정 |

## 3. Agent Integration

- **Codex 런타임**: agent-loom에 `agent-codex` 패키지를 추가한다. Codex의 자체 하네스와 프롬프트를 유지하고 호스트 Tool은 MCP로 노출한다. 현재 agent-loom에는 Codex 런타임이 없다.
- **`sds` CLI**: 실행 중인 SSD Studio 서버의 REST API를 호출한다. `sds help`, `sds help <명령>`. GUI와 같은 Service API를 쓴다.
- **장치 보호 정책**: 장치 식별(경로, Serial, Model, Controller, Namespace), OS 디스크와 보호 장치 등록, 장치별 상태 변경 잠금, 실행 직전 대상 재확인. GUI, CLI, 에이전트, 원격 실행에 공통 적용.
- **Claude 내장 Tool 통제**: Claude Code 내장 Bash/PowerShell 호출에도 명령 분류기를 적용하고, CLI 프로세스 환경에서 보호 대상 변수를 제거한다. agent-loom `ClaudeRuntimeConfig`에 훅이 필요하다. 그 전까지 Claude Provider는 "모두 허용" 모드를 제공하지 않는다.
- **산출물 배포**: SSH/WSL 대상으로 산출물 복사 후 실행.
- **공유 터미널 안정화**: 셸 통합(OSC 133)으로 명령 경계와 exit code를 sentinel 없이 수집.
- 데스크톱 셸(pywebview) 패키징.

## 4. SSD Freeze-Dry

- 실제 NVMe SSD의 Identify, SMART, Get Log Page, Security Send/Receive 응답 수집과 프로파일 저장. SATA/SAS는 이후.
- 프로파일 스키마: 명령 파라미터, Offset, Length, Payload 기준 응답. 수집 응답과 인위 정의 응답을 구분하는 출처 표시.
- 선언형 응답 규칙, Completion Status 재현, 미정의 명령 Abort(드라이버 필수 명령은 정상 에뮬레이션).
- UI: 좌측 사이드바의 "SSD 프로파일" 영역.

## 5. Virtual Machine Integration

- QEMU VM 생성·실행·종료·재시작, QMP 통신, 가상 SSD 연결·해제, 초기 상태 복원.
- Guest OS 터미널을 `PtyBackend` 구현(Serial Console/SSH)으로 추가해 중앙 터미널 영역에 통합. `Environment.kind = "qemu"`, `location = "vm"`.
- 저수준 NVMe 장치 에뮬레이션은 QEMU 확장으로 구현.

## 6. Advanced Emulation

- 사용자 정의 상태 변수와 전이, I/O·명령 횟수·시간·Reset·Power Cycle에 따른 SMART/Error Log 변화.
- 조건부 오류 주입. 원본 프로파일과 실행 중 상태의 분리.
- Linux Guest 우선, 이후 Windows Guest(기본 NVMe 드라이버).

## 7. Automated QA

- 테스트 시나리오 정의, 실행 기록(명령, 입력, 예상/실제 결과, exit code, 로그, 환경, 실행 파일 버전, 대상 장치).
- 반복 실행, 결과 비교, 회귀 테스트, 실패 분석 후 재검증.
