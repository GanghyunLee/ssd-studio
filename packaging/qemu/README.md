# 동결건조용 QEMU

Linux x86-64 실행 대상에서 일반 QEMU와 별도로 쓰는 NVMe 확장이다. WSL2와 SSH에서는 **VM을 실행할 배포판 또는 원격 호스트**에 준비한다. 일반 VM 관리에는 기존 `qemu-system-x86_64`와 `qemu-img`가 계속 필요하다.

## 빌드

Linux에서 C 빌드 도구와 Python 3의 venv, Ninja, pkg-config, GLib·pixman·zlib 개발 헤더, curl, xz, patch를 준비한다. Ubuntu 패키지 이름은 `build-essential python3-venv ninja-build pkg-config libglib2.0-dev libpixman-1-dev zlib1g-dev curl xz-utils patch`다. 아래 명령은 저장소 루트에서 실행하며 새 대상 디렉터리가 필요하다.

```bash
bash packaging/qemu/build.sh "$HOME/qemu-ssd-10.2.1"
export PATH="$HOME/qemu-ssd-10.2.1/bin:$PATH"
qemu-system-x86_64-ssd -device nvme,help | grep ssd-profile
```

`build.sh`는 QEMU 10.2.1 배포 소스의 SHA-256을 확인하고 패치 적용, x86-64 빌드, 실제 NVMe 명령 검증을 수행한다. 두 번째 인수로 미리 받은 `qemu-10.2.1.tar.xz`를 지정할 수 있다. 병렬 컴파일 기본값은 4이며 `JOBS`로 바꾼다. 시스템 설치나 실행 파일 교체는 하지 않는다. 빌드 디렉터리와 소스의 펌웨어 파일을 유지한다.

실행 대상에서 Studio가 여는 **비대화형 셸**의 PATH에도 위 `bin` 디렉터리가 필요하다. 일반 VM의 바이너리를 가리지 않도록 `build` 디렉터리는 넣지 않는다. 지원되는 실행 환경에서는 가상 머신 시작 시 SSD 프로파일을 선택할 수 있다.

## 동작과 한계

- [아키텍처 5.5.6](../../docs/architecture.md#556-ssd-동결건조)의 `SSDFDR01` 규칙 파일을 `nvme,ssd-profile=/proc/self/fd/N`으로 읽는다. 컨트롤러 초기화 시 형식과 크기, 중복을 검사하고 메모리에 보관한다. 프로파일이 없으면 기존 컨트롤러 동작을 유지한다.
- 프로파일은 관리 명령의 응답과 완료 상태만 바꾼다. 일치하지 않은 Identify와 필수 관리 명령은 QEMU가 처리하며, 나머지 미정의 관리 명령에는 상태 7을 반환한다. 게스트 PRP와 실제 전송은 기존 NVMe DMA 경로로 처리한다.
- 실제 SSD로 전달하는 명령은 없다. Studio가 추가하는 1 GiB 가상 장치는 블록 쓰기를 버린다. 규칙에 담긴 장치 식별 정보와 보안 응답은 호스트와 게스트에 노출될 수 있다. 신뢰하는 프로파일과 격리된 테스트용 게스트만 사용한다.
- Identify 데이터는 원문 그대로 반환한다. 응답에 적힌 용량, 큐와 선택 기능이 가상 하드웨어와 충돌하면 게스트 드라이버가 장치를 인식하지 못할 수 있다. 동적 상태 변화, 펌웨어 동작, 보안 프로토콜 상태 전이는 지원하지 않는다.

## 재검증

```bash
python3 packaging/qemu/verify.py qemu-system-x86_64-ssd
```

`verify.py`는 운영체제 이미지나 물리 디스크 없이 qtest로 QEMU의 PCI 레지스터와 게스트 메모리를 조작한다. 관리 큐에 명령을 제출해 Identify, SMART, 64비트 로그 위치, 최대 64 KiB PRP 목록 전송, Security Send의 입력 일치와 오류 상태, Receive, 미정의 명령, 기본 컨트롤러를 검사한다. 잘못된 규칙 파일의 기동 거절도 확인한다. 개별 게스트 OS 드라이버와의 호환성은 별도 검증 대상이다.

### Alpine 게스트 정적 재생

일반 사용자로 Linux x86-64 또는 WSL2에서 실행한다. `gcc`, 정적 libc, Linux UAPI 헤더와 `unsquashfs`가 필요하다. Alpine 3.23.8 x86_64 [netboot 릴리스](https://dl-cdn.alpinelinux.org/alpine/v3.23/releases/x86_64/)의 `alpine-netboot-3.23.8-x86_64.tar.gz`에서 `boot/vmlinuz-virt`와 `boot/modloop-virt`를 꺼낸다. 검증기는 두 파일의 SHA-256을 확인한다.

```bash
python3 tests/integration/verify_ssd_guest.py "$(command -v qemu-system-x86_64-ssd)" \
    /path/to/boot/vmlinuz-virt /path/to/boot/modloop-virt
```

같은 initramfs로 합성 프로파일 `synthetic-a`, `synthetic-b`를 각각 부팅한다. 매 실행에서 1 GiB 네임스페이스를 확인하고 Identify Controller 4,096바이트와 SMART/Health 512바이트를 선택한 프로파일의 예상 응답과 비교한다. SMART/Health는 두 번 읽으며 미정의 Get Log Page(LID `0x03`)의 완료 상태는 `Abort`(7)여야 한다.

### Studio에서 WSL2 프로파일 선택

Windows PowerShell에서 아래 명령으로 실행한다. WSL2 Ubuntu에 일반 QEMU와 전용 QEMU가 필요하다. Studio가 같은 VM을 두 프로파일로 각각 시작하고, 저장된 프로파일을 삭제한 뒤에도 실행 시점의 프로파일 참조가 유지되는지 확인한다.

```powershell
$env:SSD_STUDIO_VM_LIVE = '1'
$env:SSD_STUDIO_QEMU_SSD_DIR = '/home/<user>/qemu-ssd-10.2.1/bin'
uv run pytest tests/integration/test_vm_live.py -k test_freeze_dry_wsl
```
