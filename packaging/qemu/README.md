# 동결건조용 QEMU

Linux x86-64 실행 대상에서 일반 QEMU와 별도로 쓰는 NVMe 확장이다. WSL2와 SSH에서는 **VM을 실행할 배포판 또는 원격 호스트**에 준비한다. 일반 VM 관리에는 기존 `qemu-system-x86_64`와 `qemu-img`가 계속 필요하다.

## 빌드

Linux에서 C 빌드 도구와 Python 3의 venv, Ninja, pkg-config, GLib·pixman·zlib 개발 헤더, curl, xz, patch를 준비한다. Ubuntu 패키지 이름은 `build-essential python3-venv ninja-build pkg-config libglib2.0-dev libpixman-1-dev zlib1g-dev curl xz-utils patch`다. 아래 명령은 저장소 루트에서 실행하며 새 대상 디렉터리가 필요하다.

```bash
bash packaging/qemu/build.sh "$HOME/qemu-ssd-10.2.1"
export PATH="$HOME/qemu-ssd-10.2.1/bin:$PATH"
qemu-system-x86_64-ssd -device nvme,help | grep 'ssd-profile-v3=<bool>'
```

`build.sh`는 QEMU 10.2.1 배포 소스의 SHA-256을 확인하고 패치 적용, x86-64 빌드, 실제 NVMe 명령 검증을 수행한다. 두 번째 인수로 미리 받은 `qemu-10.2.1.tar.xz`를 지정할 수 있다. 병렬 컴파일 기본값은 4이며 `JOBS`로 바꾼다. 시스템 설치나 실행 파일 교체는 하지 않는다. 빌드 디렉터리와 소스의 펌웨어 파일을 유지한다.

실행 대상에서 Studio가 여는 **비대화형 셸**의 PATH에도 위 `bin` 디렉터리가 필요하다. 일반 VM의 바이너리를 가리지 않도록 `build` 디렉터리는 넣지 않는다. Studio는 읽기 전용 속성 `ssd-profile-v2-1m`과 `ssd-profile-v3`을 모두 확인한다. 기존 빌드가 있으면 새 디렉터리에 다시 빌드하고 새 bin 경로를 앞에 둔다.

## 동작과 한계

- [아키텍처 5.5.6](../../docs/architecture-vm.md#556-ssd-동결건조)의 `SSDFDR01`, `SSDFDR02`, `SSDFDR03` 규칙 파일을 `nvme,ssd-profile=/proc/self/fd/N`으로 읽는다. 컨트롤러 초기화 시 형식과 크기, 중복을 검사하고 메모리에 보관한다. 일련번호를 지정하면 SSDFDR02 형식의 규칙 수 뒤에 ASCII 20바이트를 추가한 SSDFDR03을 사용한다. Identify Controller 성공 응답에만 적용하며 원본을 익명화하지 않는다.
- `SSDFDR01`은 최대 128개 규칙, 입력·응답 합계 1 MiB, 명령당 64 KiB를 지원한다. `SSDFDR02`는 최대 16,384개 규칙, 합계 64 MiB, 명령당 1 MiB를 지원한다. Studio는 기존 한도를 넘거나 Vendor 명령 또는 0이 아닌 DW0을 포함하면 새 형식을 선택한다. 시작할 때 정렬한 색인에서 이진 검색으로 명령 후보를 찾고 입력 데이터와 상태를 비교한다.
- 프로파일에 512 KiB 초과 명령이 있으면 가상 컨트롤러와 QEMU가 생성하는 Identify Controller의 MDTS를 최소 8(4 KiB 페이지 기준 1 MiB)로 맞춘다. 직접 수집한 Identify Controller의 MDTS는 유지한다. 게스트가 그 값에 맞춰 명령을 분할하면 각 위치·길이와 일치하는 규칙이 필요하다.
- 프로파일은 관리 명령의 응답, 완료 상태와 결과 DW0을 재현한다. 일치하지 않은 Identify와 필수 관리 명령은 QEMU가 처리하며, 나머지 미정의 관리 명령에는 상태 7을 반환한다. 게스트 PRP와 실제 전송은 기존 NVMe DMA 경로로 처리한다. Vendor 명령은 전송 길이 필드가 표준화되지 않아 같은 opcode·NSID·CDW10~15에 한 길이만 허용한다. 양방향 전송은 지원하지 않는다.
- 프로파일 재생 중 물리 SSD로 전달하는 명령은 없다. Studio가 추가하는 1 GiB 가상 장치는 블록 쓰기를 버린다. 규칙에 담긴 장치 식별 정보와 보안 응답은 호스트와 게스트에 노출될 수 있다. 신뢰하는 프로파일과 격리된 테스트용 게스트만 사용한다.
- Identify Controller(CNS 1) 성공 응답은 수집값을 바탕으로 관리 명령 지원(OACS), CNTLID, 로그 속성(LPA), 총 용량과 미할당 용량, NN, FNA를 가상 장치에 맞춘다. 나머지 CNS의 성공 응답은 QEMU가 생성한다. 명시적으로 기록된 오류 응답은 유지한다. 수집한 큐와 선택 기능이 가상 하드웨어와 충돌하면 게스트 드라이버가 장치를 인식하지 못할 수 있다. 펌웨어 동작, 보안 프로토콜 상태 전이는 지원하지 않는다.

### 실행 중 바뀌는 장치 상태

Set/Get Features, 큐 생성·삭제, Abort, 비동기 이벤트 요청, 일반 I/O는 QEMU의 기본 구현을 따른다. 지원하는 기능과 필드는 해당 QEMU 버전의 범위에 한정된다.

Namespace Management(0x0d)로 NSID 1을 삭제하고 다시 만들 수 있다. 삭제하면 연결도 해제된다. 생성 시 NSZE와 NCAP은 같은 양수이며 1 GiB 이내여야 한다. 생성 결과 DW0은 1이다. Namespace Attachment(0x15)는 Identify Controller의 CNTLID 하나를 받는다. 생성 직후 또는 분리 후에는 할당 목록(CNS 0x10)에만 표시되고 연결하면 활성 목록(CNS 2)과 I/O에 반영된다. 포맷·연결·분리·삭제는 Changed Namespace List(LID 4)에 반영된다.

Format NVM은 Studio의 단일 가상 디스크에서만 허용한다. 컨트롤러의 내장 NSID 1에 직접 연결한 `null-co` 장치이고 QEMU 단일 블록 요청의 최대 크기 이하여야 한다. raw 래퍼나 다른 네임스페이스가 있으면 거부한다. NSID 1과 전체 지정 모두 같은 가상 장치 하나에만 적용한다. LBAF 0(512바이트)과 4(4,096바이트)를 지원하며, 진행 중인 I/O, 메타데이터, 보호 정보와 보안 삭제를 허용하지 않는다.

포맷이 완료되면 Identify Namespace에 새 LBA 크기와 블록 수가 표시된다. 기존 SMART 통계는 유지되며, VM을 종료하면 포맷과 실행 중 설정은 사라진다. 가상 디스크 쓰기는 보존되지 않는다.

Vendor 명령의 선택적 `state`와 `next_state`는 컨트롤러 하나에서 공유하는 상태 번호(0~65,535)다. VM 시작 시 0이며 `state`가 있으면 현재 상태와 같아야 일치한다. `next_state`가 있는 명령은 성공한 경우만 상태를 바꾼다. 같은 명령과 입력에 조건 없는 규칙과 상태별 규칙을 섞거나 오류 응답에 다음 상태를 지정하면 기동을 거절한다. 실제 장치의 내부 동작과 상태 전이를 자동으로 추론하지 않는다.

### SMART 증가량

SMART/Health 전체 512바이트 성공 규칙이 있으면 가상 컨트롤러에서 성공한 Read·Compare와 Write 횟수, 각 방향의 누적 바이트를 512,000으로 나눠 올림한 값, 가상 시계의 경과 시간을 원본 카운터에 더한다. NSID 1에 기준값이 없으면 전체 로그를 사용한다. 수집값이 없는 표준 조회는 카운터 0에서 시작한다. 운영체제의 파티션 검사도 포함한다. VM 종료 시 증가량은 사라진다.

같은 NSID·명령 파라미터의 RAE 변형과 범위 안의 부분 조회도 같은 전체 로그를 사용한다. 전체 기준값 없이 부분 규칙만 일치하면 그 범위에 증가량을 더한다. 정확히 일치하는 오류 응답이 우선한다. 전체 SMART 재조회가 실패하면 `SSDFDR02`와 `SSDFDR03`은 해당 오류 규칙의 payload 영역에 마지막 성공 데이터 512바이트를 보존할 수 있다. 이 값은 명령 중복 판정에 쓰지 않는다. 전체 성공 응답과 보존한 값 중 파일에서 마지막에 있는 기준값에 실행 통계를 더한다. 이전 성공 데이터로 응답할 때는 실패 명령의 DW0을 사용하지 않는다.

## 재검증

```bash
python3 packaging/qemu/verify.py qemu-system-x86_64-ssd
python3 packaging/qemu/verify_vendor.py qemu-system-x86_64-ssd
```

`verify.py`는 운영체제 이미지나 물리 디스크 없이 qtest로 QEMU의 PCI 레지스터와 게스트 메모리를 조작한다. 관리 큐와 I/O 큐에서 Identify, SMART 증가량과 부분 조회, Vendor 명령·결과, 64비트 로그 위치, 최대 1 MiB PRP 목록 전송, Security Send의 입력 일치와 오류 상태, Receive, 미정의 명령, 기본 컨트롤러를 검사한다. Set/Get Features, 512→4,096→512바이트 포맷과 네임스페이스 용량 변경, raw 래퍼 및 지원하지 않는 포맷의 거부, 잘못된 규칙 파일의 기동 거절도 확인한다.

대용량 검사는 4 KiB씩 총 64 MiB인 Vendor 읽기 8,192개와 텔레메트리 로그 8,192개를 섞어 로드하고 여러 위치의 응답과 한도 초과 거절을 확인한다. 별도 1 MiB 텔레메트리 명령은 CDW10·11에 나뉜 NUMD와 PRP 목록으로 받은 256개 페이지 전체를 검증한다. `verify_vendor.py`는 상태 전환, 입력 불일치, 초기 상태 복귀와 충돌 규칙 거절을 검사한다. `build.sh`가 두 검사를 모두 실행한다.

### Alpine 게스트 재생

일반 사용자로 Linux x86-64 또는 WSL2에서 실행한다. `gcc`, 정적 libc, Linux UAPI 헤더와 `unsquashfs`가 필요하다. Alpine 3.23.8 x86_64 [netboot 릴리스](https://dl-cdn.alpinelinux.org/alpine/v3.23/releases/x86_64/)의 `alpine-netboot-3.23.8-x86_64.tar.gz`에서 `boot/vmlinuz-virt`와 `boot/modloop-virt`를 꺼낸다. 검증기는 두 파일의 SHA-256을 확인한다.

```bash
python3 tests/integration/verify_ssd_guest.py "$(command -v qemu-system-x86_64-ssd)" \
    /path/to/boot/vmlinuz-virt /path/to/boot/modloop-virt
```

같은 initramfs로 합성 프로파일 `synthetic-a`(SSDFDR01), `synthetic-b`(SSDFDR03 일련번호 대체)를 각각 부팅한다. 매 실행에서 1 GiB 네임스페이스를 확인하고 Identify Controller 4,096바이트와 SMART/Health 512바이트를 선택한 프로파일의 예상 응답과 비교한다. SMART를 세 번 읽어 4 KiB NVMe Read 한 건이 카운터를 한 번만 증가시키는지 확인한다. 미정의 Get Log Page(LID `0x03`)의 완료 상태는 `Abort`(7)여야 한다. 가상 디스크를 4 KiB로 포맷하고 Identify로 확인한 후 네임스페이스를 삭제하고 활성 목록이 비었는지 검증한다.

### Studio에서 WSL2 프로파일 선택

Windows PowerShell에서 아래 명령으로 실행한다. WSL2 Ubuntu에 일반 QEMU와 전용 QEMU가 필요하다. Studio가 같은 VM을 두 프로파일로 각각 시작하고, 저장된 프로파일을 삭제한 뒤에도 실행 시점의 프로파일 참조가 유지되는지 확인한다.

```powershell
$env:SSD_STUDIO_VM_LIVE = '1'
$env:SSD_STUDIO_QEMU_SSD_DIR = '/home/<user>/qemu-ssd-10.2.1/bin'
uv run pytest tests/integration/test_vm_live.py -k test_freeze_dry_wsl
```
