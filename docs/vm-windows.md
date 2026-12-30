# Windows 호스트와 Windows 10·11·Server 2025 게스트

[VM 계약 §5.5](architecture-vm.md#55-격리된-qemu-가상-머신) · [사용법](../README.md#격리된-qemu-가상-머신) · [검증 기록](roadmap.md#5-virtual-machine-integration)

## 실행 호스트 준비

| 호스트 | 준비 사항 | 기본 가속기 |
|---|---|---|
| Windows x64 | Python 3.12 이상, Windows PowerShell과 로컬 WMI 프로세스 생성 권한, 고정 로컬 NTFS, Unix 소켓을 지원하는 [Windows QEMU](https://www.qemu.org/download/#windows)와 qemu-img | [WHPX](https://www.qemu.org/docs/master/system/whpx.html), 초기화 불가 시 TCG |
| Linux x86-64·WSL2 | Python 3, qemu-system-x86_64, qemu-img, /proc 및 Unix 소켓 | KVM, 초기화 불가 시 TCG |

Windows 검증 빌드는 [Weilnetz 20261218](https://qemu.weilnetz.de/w64/)의 QEMU 11.2.0 x64다. 이 빌드의 실행 파일과 DLL, BIOS, VGA BIOS, keymaps를 포함한 share 폴더를 함께 설치한다. 실행 파일 검색 순서는 `%LOCALAPPDATA%\ssd-studio\qemu`, `%ProgramFiles%\qemu`, PATH의 절대 경로다. Studio 소스 실행에서는 현재 Python, 패키지 실행과 SSH에서는 PATH의 `python.exe`를 사용한다. WHPX를 사용하려면 Windows 기능에서 Windows 하이퍼바이저 플랫폼을 활성화한다. Studio가 OS 기능을 변경하지 않는다.

원격 호스트는 SSH 설정에 Windows의 경우 PowerShell 또는 CMD, Linux의 경우 POSIX 셸로 등록한다. 신뢰한 호스트 키와 공개 키 인증을 준비하거나 공유 로그인 터미널을 열어 둔다. 홈과 실행 환경은 접속 계정 기준이다. 비대화형 로그인에서도 Python과 QEMU를 찾을 수 있어야 한다. 실행 대상에 따라 ISO와 VM 목록이 달라진다.

## 설치와 재사용

1. 터미널 탭 줄 오른쪽의 **가상 머신**에서 호스트를 선택하고 QEMU 버전, 가속기, 여유 공간을 확인한다. Windows에는 영구 VM만 표시된다. 새 디스크에 qemu-img가 필요하다.
2. [Microsoft Windows Server 2025 x64 ISO](https://www.microsoft.com/en-us/evalcenter/download-windows-server-2025)를 받아 **ISO 관리**에서 업로드한다. Windows QEMU가 비ASCII 파일명을 열지 못하는 경우가 있어 해당 이름은 대상 사본에만 ASCII 이름과 해시를 부여한다. 이름은 업로드 완료 화면에서 확인한다.
3. **VM 만들기**에서 **Windows Server 2025**와 ISO 우선을 선택한다. Windows 호스트의 검증 설정은 1 vCPU, 4096 MiB RAM, 64 GiB qcow2다. **시작 → 그래픽 콘솔 열기**에서 설치한다. DVD 부팅 메시지가 표시되면 키를 누른다. 설치 프로그램이 재부팅할 때는 디스크가 우선이다.
4. 설치 완료 후 **ISO 분리**를 선택한다. 게스트가 매체를 잠근 경우 정상 종료 후 설정에서 ISO를 분리한다. 로그인에 보안 키 조합이 필요하면 그래픽 콘솔의 **Ctrl+Alt+Del 보내기**를 사용한다. 같은 VM을 시작하면 같은 디스크를 사용한다.
5. WHPX로 부팅이 멈추거나 게스트 오류가 발생하면 종료 후 VM 설정에서 **TCG 강제 사용**을 선택한다. 느린 소프트웨어 에뮬레이션이므로 설치와 초기 부팅에 시간이 오래 걸릴 수 있다. 전원 복구가 필요한 경우에는 상태를 먼저 다시 조회한다. 강제 종료와 리셋에는 데이터 손실 위험이 있다.

공식 평가판은 180일 기한이다. [Microsoft 설치 안내](https://www.microsoft.com/en-us/evalcenter/download-windows-server-2025)에 따르면 자동 종료를 피하려면 첫 10일 안에 인터넷으로 활성화해야 한다. Studio는 게스트 네트워크를 제공하지 않는다. 이 구성에서는 평가판의 무인 장기 운영을 보장할 수 없다.

## Windows 11 x64

이 절은 로컬 또는 SSH의 **네이티브 Linux x86-64 KVM**에 새로 만드는 Windows 11 영구 VM에 적용한다. 위의 Windows 호스트, WSL, BIOS·TCG 안내는 적용되지 않는다. 기존 프로필과 디스크를 변환하지 않는다. 현재 모의 검증 단계이며 ISO 부팅, 설치, 초기 설정, 설치된 Windows의 디스크 부팅은 각각 실환경 인수가 필요하다.

### 관리자 준비

1. 일반 계정이 /dev/kvm, /proc, memfd와 Unix 소켓을 사용할 수 있어야 한다. Python 3.10 이상, qemu-system-x86_64와 qemu-img, q35 SMM·VGA/VNC·tpm-tis·emulator, [swtpm socket](https://manpages.debian.org/testing/swtpm/swtpm.8.en.html)의 TPM 2.0과 파일 저장·잠금·제어 연결 종료 옵션을 준비한다. Studio는 설치나 권한 변경을 수행하지 않는다. [QEMU의 TPM 예시](https://www.qemu.org/docs/master/specs/tpm.html)에 따라 소프트웨어 TPM만 사용한다.
2. [Windows 11 VM 요구 사항](https://learn.microsoft.com/en-us/windows/whats-new/windows-11-requirements#virtual-machine-support)과 [릴리스별 지원 CPU 목록](https://learn.microsoft.com/en-us/windows-hardware/design/minimum/windows-processor-requirements)을 기준으로 CPU 제품명·세대·필요 명령어를 확인하고 릴리스·빌드·에디션과 함께 기록한다. Studio는 /proc/cpuinfo의 model name과 관리자 기록의 일치, KVM host CPU 초기화만 확인한다. 사용 권한과 공식 체크섬이 확인된 x64 ISO를 준비한다. [Home과 개인용 Pro](https://www.microsoft.com/en-us/windows/windows-11-specifications)는 초기 설정에 인터넷과 Microsoft 계정이 필요하다. 네트워크 없이 정식 배포할 수 있는 에디션과 절차가 확인되지 않으면 승인하지 않는다.
3. /etc/qemu/firmware 또는 /usr/share/qemu/firmware의 시스템 JSON 기술자에서 x86_64 pc-q35-* 또는 q35에 맞는 split raw CODE와 VARS를 고른다. secure-boot, enrolled-keys, requires-smm 특성과 [SMM 변수 보호](https://www.qemu.org/docs/master/devel/uefi-vars.html), [실제 키 등록](https://libvirt.org/kbase/secureboot.html)을 확인한다. 기술자·템플릿·CODE·승인 파일과 상위 폴더는 root 소유, 그룹·기타 쓰기 금지, 심볼릭 링크 없는 경로를 사용한다. 관리자는 읽기 전용 변수 조회 도구로 Secure Boot 활성화, PK·KEK·db 및 dbx를 조사하고 ISO의 x64 EFI 부트로더 서명 체인이 등록된 Microsoft Windows CA로 검증되며 해지되지 않았는지 확인한다. 실제 호스트 UEFI나 물리 TPM은 사용하지 않는다.
4. 검토한 한 조합을 root 소유 /etc/ssd-studio-win11.json에 기록한다. 아래 예시의 문자열은 실제 검토 결과와 소문자 64자리 SHA-256으로 교체한다. 키 원문은 넣지 않는다. Studio의 검증은 관리자가 확인한 조합과의 해시 대조다. 서명 체인이나 Microsoft 인증 여부를 직접 판정하지 않는다. 승인 파일은 읽기 전용 호스트 정책이며 API에서 지정할 수 없다.

```json
{
  "release": "Windows 11 릴리스, 빌드, 에디션",
  "cpu": "/proc/cpuinfo의 정확한 model name",
  "code": "CODE의 SHA-256",
  "vars": "초기 VARS의 SHA-256",
  "iso": "승인한 설치 ISO의 SHA-256",
  "microsoft_secure_boot": true,
  "offline": true
}
```

### 설치와 최종 인수

1. **영구 VM → ISO 관리**에서 승인한 ISO를 업로드한다. **VM 만들기 → Windows 11 x64**에서 CPU·릴리스와 차단 사유를 확인한다. 최소 2 vCPU, 4096 MiB, 64 GiB, 그래픽과 ISO 우선을 선택한다. 시작 시에도 연결할 ISO 전체를 다시 해시하므로 시간이 걸릴 수 있다.
2. **시작 → 그래픽 콘솔 열기**에서 첫 DVD 부팅 안내에만 키를 누른다. q35 SATA의 전용 qcow2에 설치한다. UEFI는 장치 우선순위와 저장된 부팅 항목을 사용한다. 설치 재부팅 때 키를 누르지 않는다. 설치 프로그램이 다시 시작되면 UEFI 부팅 메뉴에서 Windows Boot Manager를 선택한다. 초기 설정은 승인한 정식 방식으로 완료한다. 설치 미디어 사용이 끝나면 ISO를 분리한다. 게스트가 잠갔다면 정상 종료 후 설정에서 분리한다.
3. 호스트 CPU·커널·QEMU·OVMF·swtpm 버전, 게스트 에디션과 빌드를 기록한다. msinfo32에서 BIOS 모드 UEFI, 보안 부팅 켜짐을 확인하고 게스트 관리자 PowerShell에서 `Confirm-SecureBootUEFI`가 True인지 확인한다. tpm.msc의 사양 버전 2.0과 `Get-Tpm`의 TpmPresent·TpmReady를 대조한다. 결과를 기록할 때 키와 TPM 비밀을 제외한다.
4. 그래픽 탭·SSH·Studio 재연결 뒤 같은 실행인지 확인한다. 완전히 종료한 뒤 ISO 없이 다시 시작해 Windows Boot Manager, 로그인과 위 검사 결과가 유지되는지 확인한다. 실행 UUID는 바뀌고 SMBIOS 시스템 UUID와 디스크는 유지되어야 한다. 실제 블록 디스크 연결은 금지한다. NVMe 직접 할당은 아래 별도 승인과 StorNVMe 인수가 필요하다.

### 복구와 삭제

BitLocker 복구 키를 VM 밖의 안전한 장소에 보관한다. 종료 후 machines/<UUID>/ 전체(machine.json, disk.qcow2, vars.fd, tpm.bin, state.json)와 승인한 구성·펌웨어 버전을 한 단위로 보호한다. 백업에 TPM 비밀이 포함된다. VM 삭제는 위 전용 파일만 지운다. 실행별 소켓은 재사용하지 않는다. 파일 교체·손실, 관리자 프로세스 중단, 호스트 전원 손실이나 펌웨어 변경 시 재시작이 차단될 수 있다. 다른 inode에 단순 복사한 백업을 자동 수용하지 않는다. 관리자가 일관된 원본과 복구 가능성을 확인해야 한다. 승인 기록이나 상태 파일을 임의로 지우거나 초기화하지 않는다.

## BIOS 프로필의 가상 하드웨어

- [Microsoft 요구 사항](https://learn.microsoft.com/en-us/windows-server/get-started/hardware-requirements)의 x64, NX/DEP, CMPXCHG16b, LAHF/SAHF, PrefetchW, SSE4.2, POPCNT와 SLAT를 검토했다. Windows 프로필은 [QEMU CPU 모델](https://www.qemu.org/docs/master/system/qemu-cpu-models.html) 중 KVM에서 host, TCG에서 max, WHPX에서 Westmere를 요청한다. 가속기 초기화 성공만으로 모든 CPU 기능이나 보안 기능의 동작을 보장하지 않는다. 중첩 가상화는 검증 범위에서 제외한다.
- BIOS와 q35의 ICH9 AHCI에 시스템 디스크와 읽기 전용 CD-ROM을 연결한다. QEMU의 `ide-hd,bus=ide.0`은 q35의 SATA 포트에 연결된다. Windows 기본 드라이버를 사용하므로 별도 VirtIO 드라이버 ISO를 연결할 필요가 없다. Linux 프로필은 기존 virtio-blk 구성을 유지한다. 프로필은 생성 후 고정한다.
- 시스템 디스크는 최소 32 GiB, 메모리는 Studio에서 4096 MiB 이상을 요구한다. 기본 오프라인 설치는 [레거시 BIOS 부팅](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/plan/should-i-create-a-generation-1-or-2-virtual-machine-in-hyper-v) 경로를 이용한다. UEFI·Secure Boot·TPM을 요구하는 기능과 두 번째 드라이버 ISO는 제공하지 않는다.

## 수명과 접근 제어

- `vm_host.py`는 장치 구성, qcow2 검사, 전송 검증, QMP 협상과 상태 전이를 공유한다. `vm_linux.py`는 fdset과 flock을 사용하고 Windows는 `vm_win_storage.py`와 `vm_windows.py`를 사용한다. 대상에는 표준 라이브러리만 쓰는 독립 코드를 보낸다.
- Windows SSH 명령은 Python을 격리 모드로 시작하고 길이가 제한된 표준 입력을 읽는다. 사용자 요청은 고정 폭의 인코딩된 데이터로 전달한다. ISO 바이트 또는 콘솔 데이터가 뒤따른다. 비대화형 SSH는 호스트 키 검증, 포워딩 금지, 보호 환경 변수 제거와 설정 버전 검사를 적용한다.
- Windows는 `%LOCALAPPDATA%\ssd-studio\vm` 아래 iso, machines, run 폴더에 소유자 SID만 허용한다. 경로 구성 요소의 재분석 지점과 장치·UNC·ADS·하드 링크를 거부한다. 삭제 공유를 거부한 파일·디렉터리 핸들로 경로를 고정하고 볼륨 및 파일 ID를 확인한다. Windows QEMU에는 고정된 run 기준 상대 경로만 전달한다. qcow2는 외부 참조를 거부하고 ISO는 raw 읽기 전용으로 연다.
- 요청 잠금과 별도로 [WMI 프로세스 생성](https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/create-method-in-class-win32-process)을 통해 실행 관리자를 시작한다. WMI는 요청의 Job과 독립적이다. 관리자는 계정 SID와 실행 UUID별 전역 뮤텍스와 파일 핸들을 유지한다. 관리자가 죽으면 전용 Job의 QEMU도 종료되므로 비정상 종료 시 파일시스템 손상 가능성이 있다. 호스트 재부팅 후에는 사용자가 VM을 다시 시작한다.
- QMP·시리얼·VNC는 run 아래 실행별 전용 폴더의 AF_UNIX만 사용한다. QMP UUID 협상, 시리얼 연결과 RFB 인사말까지 확인한다. 재접속하면 실행 잠금, QMP UUID, 디스크와 ISO의 실제 경로·식별자·형식·쓰기 권한을 대조한다. 확인할 수 없으면 변경을 차단한다. 네트워크 리스너와 호스트 폴더 공유가 없다. VM 제어는 인증한 Studio 사용자에게만 제공한다. 호스트 계정과 운영체제 관리자 및 QEMU 자체는 신뢰 경계 안에 있다.
- [실제 데이터 디스크 연결](../README.md#실제-데이터-디스크-연결)을 선택한 경우에만 전용 파일과 별개로 오프라인 상태의 전체 디스크를 추가한다. [Windows 원시 디스크 접근](https://learn.microsoft.com/windows/win32/api/fileapi/nf-fileapi-createfilew#physical-disks-and-volumes)에 필요한 권한이 로컬 또는 원격 실행 계정에 있어야 한다. QEMU는 게스트가 정지된 상태에서 장치를 열고, 실행 관리자가 QMP와 Windows 저장소 정보를 검증한 뒤 게스트를 실행한다. Windows Server에서는 디스크 관리에서 크기와 장치 정보를 확인한다. 초기화 요청이 떠도 기존 데이터가 있는 디스크를 초기화하지 않는다.

## NVMe PCIe 직접 연결

이 기능은 네이티브 Linux KVM 호스트에서 Windows 10·11 게스트에 실제 PCI 함수를 할당한다. Windows 호스트와 WSL에서는 사용할 수 없다. **실제 디스크 연결 후 시작**은 개별 블록 장치를 가상 컨트롤러에 연결하므로 실제 NVMe 구성을 시험하는 용도에는 맞지 않는다.

- 호스트에서 확인한 컨트롤러 경로, PCI 주소, 서브시스템 NQN, CNTLID와 각 NSID·용량을 대조한다. 같은 일련번호가 보여도 PCI 함수별로 구분한다. 같은 NQN의 컨트롤러를 모두 선택한다. 각 PCI 함수는 아래 격리 조건을 개별적으로 충족해야 한다. 한 브리지나 IOMMU 그룹을 공유하는 장치, 다기능 PCI 장치, 호스트 NVMe 멀티패스는 지원하지 않는다.
- 호스트에 이번 버전의 브로커를 설치하고 승인 파일 devices 배열에 컨트롤러별 항목을 추가한다. 한 실행에서 최대 16개 컨트롤러를 한 임대로 관리한다. 각 컨트롤러에 연결된 활성 네임스페이스 1~64개를 대조한다. 공유 NSID는 컨트롤러마다 보일 수 있다. 개별 네임스페이스를 가상 디스크로 복제하지 않는다.
- [Microsoft StorNVMe 명령 지원표](https://learn.microsoft.com/en-us/windows-hardware/drivers/storage/stornvme-command-set-support)에서 Namespace Management와 Namespace Attachment는 WinPE 전용이다. 게스트에서 드라이버가 노출하는 경로 수와 실제 컨트롤러·네임스페이스 구성을 별도로 확인한다. 실행 화면은 시작 시점의 구성을 보여 준다. 종료 후 NSID나 용량이 달라지면 자동 복구 완료로 처리하지 않는다.

### 게스트 설치

- Windows 10 x64는 위의 Server와 같은 BIOS·q35·AHCI 구성을 쓴다. 사용 권한이 있는 Windows 10 설치 ISO와 **Windows 10 x64** 프로필을 선택한다. 실제 장치 없이 설치하고 가상 디스크 단독 부팅을 확인한다. 그래픽 콘솔에서 Ctrl+Alt+Del을 보낼 수 있다.
- Windows 10에서만 테스트 도구를 정지 중 **설정**에서 설치 ISO 대신 사용자가 만든 데이터 ISO를 선택한 뒤 디스크 우선으로 일반 시작해 복사할 수 있다. CD-ROM은 읽기 전용이다. 복사 후 ISO를 분리하고 정상 종료한다. 게스트 네트워크와 폴더 공유는 열지 않는다.
- [Windows 11의 공식 요구 사항](https://www.microsoft.com/en-us/windows/windows-11-specifications)에는 Secure Boot를 지원하는 UEFI와 TPM 2.0 등이 있다. Windows 10 프로필은 해당 펌웨어와 vTPM을 제공하지 않는다.

### Windows 11 직접 할당 승인

기본적으로 직접 연결을 차단한다. 관리자는 아래 조건을 **모두 확인한 경우에만** 기존 /etc/ssd-studio-win11.json의 다른 필드를 유지한 채 다음 vfio 항목을 추가한다. 예시는 형식만 보여 준다. 이 저장소는 조건을 만족하는 펌웨어를 공급하지 않으며 검증된 배포판이나 해시도 아직 없다.

```json
{
  "vfio": {
    "boot_policy": "sata0-windows-only-v1",
    "code": "이미 승인한 CODE의 SHA-256",
    "machines": ["설치 인수를 마친 machine_id"]
  }
}
```

1. 관리자 검토 대상은 해당 CODE와 VARS 조합의 실제 동작이다. ISO 없는 실행에서 q35 내장 SATA 포트 0의 Windows Boot Manager만 실행하고 실패하면 중단해야 한다. NVMe 부팅 드라이버·외부 EFI 드라이버·옵션 ROM과 셸을 통한 우회, BootNext·BootOrder·이동식 경로·복구·메뉴·리셋을 통한 시험 SSD 접근이나 대체 부팅이 불가능해야 한다. 부팅 실패와 시험 SSD의 유효한 EFI 항목까지 포함해 별도 장비에서 검증한다. 일반 OVMF, Secure Boot, bootindex, rombar=0만으로 이 속성을 인정하지 않는다. Studio는 관리자 증명과 해시를 대조한다. 기존 VM에 펌웨어를 덮어쓰지 않는다. 기존 조합을 승인할 수 없으면 일반 시작만 사용한다.
2. 장치 없이 위의 설치와 최종 인수를 마친 VM의 UUID만 등록한다. 승인 후 기존 VM도 ISO 없이 **시작**하고 Windows 부팅과 로그인, UEFI·Secure Boot·TPM 2.0을 다시 확인한다. 절전·최대 절전·빠른 시작 대신 완전 종료한다. 호스트는 기존 TPM 상태, 정지 상태의 QMP 검증, 게스트 종료 요청 이벤트와 QEMU·swtpm의 성공 종료만 관찰한다. 이벤트는 Windows 설치나 완전 종료의 증명이 아니다. 호스트 계정과 관리자, 승인된 게스트 부팅 체인을 신뢰한다.
3. 종료 증거는 호스트 부팅 세션·UID, 승인 파일, VM 설정·시스템 디스크 신원 및 변경 시각, 펌웨어 정책, VARS·TPM 종료 기록과 실행 UUID에 연계된다. 설정 저장·ISO 재연결, 호스트 재부팅, 승인 갱신, 비정상 종료나 이벤트 누락 후에는 장치 없는 일반 시작부터 다시 확인한다. 상태 손상은 먼저 복구해야 한다. 정상 종료한 직접 실행은 기존 확인을 갱신한다. VM 전체를 백업하고 BitLocker 복구 키를 별도 보관한다. 키나 TPM 내용을 Studio에 입력하지 않는다.
4. 아래 호스트 준비 후 **NVMe PCIe 직접 연결 후 시작**에서 모든 네임스페이스와 장치 신원을 대조한다. 설치 및 보안 상태 인수와 원본 변경 위험을 매번 따로 확인한다. Windows 11에는 임의 데이터 ISO를 연결할 수 없다. SW 전달은 승인된 설치 매체와 오프라인 배포 정책을 보존하는 별도 배포 검토가 끝날 때까지 보류한다. 공유 폴더·포트 전달·게스트 네트워크를 열지 않는다.

### 전용 Linux 호스트 준비

이 경로는 실장비 인수 전 단계다. 아래 항목은 관리자가 별도 승인한 장비에서만 수행한다. Studio가 자동 설치하거나 권한을 변경하지 않는다.

1. x86-64 네이티브 Linux, systemd, Python 3.12 이상, util-linux lsblk, QEMU의 KVM·q35·vfio-pci와 레거시 VFIO 그룹 인터페이스를 준비한다. 하드웨어 IOMMU와 인터럽트 재매핑을 확인한다. [VFIO 그룹 격리](https://docs.kernel.org/driver-api/vfio.html)를 준수한다. ACS 우회 커널, no-IOMMU, unsafe interrupts, 멀티패스, SR-IOV, 장치 교체, 공유 스토리지, 자동 마운트 및 백그라운드 디스크 도구를 허용하지 않는다. 호스트의 모든 PID·마운트·장치가 보이고 루트 장치 번호를 확인할 수 있어야 한다.
2. 단일 PCI 브리지 아래 유일한 물리 함수(.0), 단독 IOMMU 그룹, reset_method가 flr 하나인 전용 NVMe를 선택한다. vfio, vfio-pci, vfio_iommu_type1 모듈과 안전 설정을 미리 준비한다. 원래 nvme에 연결되어 있고 driver_override는 비어 있거나 nvme여야 한다. 사전 VFIO 연결은 대상에서 제외한다. 시스템·호스트 부팅 기록·fstab·스왑·Studio 저장소·이미지와 무관한 전용 장치여야 한다. 빈 장치나 기본 데이터 GPT 파티션만 대상으로 하며 인식된 파일시스템은 NTFS·exFAT로 한정한다. 비활성·숨은 네임스페이스가 없고 실제 전체 NSID 목록과 용량이 sysfs와 일치하는지 독립적으로 확인한다.
3. 전용 일반 계정 하나에 KVM과 VFIO 제어 노드, 해당 장치의 그룹 노드만 허용한다. 그룹 번호는 바뀔 수 있다. 관리자가 장치 신원을 대조하는 udev 정책을 준비한다. 모든 그룹에 대한 접근, disk 그룹이나 sudo 권한을 주지 않는다. VFIO 메모리 고정 한도를 VM에 맞게 준비한다. 이 계정에 로그인하거나 코드를 실행할 수 있는 주체는 장치를 제어할 수 있다. 신뢰할 수 없는 작업과 계정을 공유하지 않는다.
4. [관리자 구성 파일](../packaging/vfio/)의 broker.py는 root 소유 /usr/local/libexec/ssd-studio-vfio.py로 별도 설치한다. 서비스는 SSH로 전송되지 않는다. 관리자만 쓰는 로컬 영구 디렉터리 /var/lib/ssd-studio-vfio (root, 0755)와 /etc/ssd-studio-vfio.json (root, 0600)을 준비한다. 디렉터리는 모든 계정의 블록 연결과 공용으로 잠근다. 구버전 Studio와 외부 할당 도구의 동시 사용은 금지한다. 아래 예시의 UID와 장치 정보, NSID별 바이트 수는 검증한 값으로 교체한다.

```json
{
  "uid": 1001,
  "devices": [{
    "bdf": "0000:03:00.0", "vendor": "0x1234", "device": "0xabcd",
    "model": "EXAMPLE", "serial": "LAB-001",
    "namespaces": {"1": 256000000000, "2": 256000000000}
  }]
}
```

5. Windows 11은 파티션 변경을 검사하고 현재 임대의 컨트롤러 정보를 반환하는 이 버전의 브로커가 필요하다. 구형 브로커에서는 직접 할당을 차단한다. ssd-vfio 그룹에는 해당 UID만 넣는다. 두 systemd 유닛 파일을 /etc/systemd/system에 관리자 소유로 설치하고 유닛을 다시 읽은 다음 ssd-studio-vfio.socket을 활성화한다. 서비스는 소켓의 UID를 대조하고 조회·할당·회수 상태만 처리한다. 그룹 노드 접근은 전환 직후 다시 확인한다. 설치가 불완전하거나 판정할 수 없으면 원인을 확인하고 재조회한다.

### 수명과 복구

실행마다 호스트 전체에서 한 번만 직접 할당한다. 활성 임대 동안 다른 Studio 블록 연결도 차단한다. 설치된 서비스가 active.json에 전환 의도와 신원을 동기화하고 QEMU가 인수한 소켓의 마지막 연결이 닫힐 때까지 기다린다. 시작 중 연결이 끊기면 같은 대상에서 상태를 먼저 확인한다. 종료 요청, 탭 닫기 또는 SSH 단절만으로 회수하지 않는다. QEMU가 비정상 종료해도 실행 UUID와 그룹 해제를 검사하고 같은 PCI 객체에만 원래 드라이버와 override를 복원한다. 일부 컨트롤러의 할당에 실패하면 이미 전환한 장치를 역순으로 복원한다. 모든 장치가 복원되기 전까지 새 임대를 차단한다.

**복구 실패**가 표시되면 장치를 호스트에서 사용하지 않는다. 관리자가 서비스 로그와 active.json의 실행 UUID·부팅 ID·장치 신원·단계·오류를 대조한다. 시작 프로세스와 QEMU 종료, 그룹 해제, 동일 하드웨어와 기존 바인딩을 확인하고 원인을 해결한 뒤 관리자가 설치한 /usr/bin/python3 -I /usr/local/libexec/ssd-studio-vfio.py recover 를 실행한다. 소켓으로 복구 명령을 받지 않는다. 다시 조회해 복원된 호스트 장치와 전체 네임스페이스를 대조한다. 재부팅·교체·소유권 불명 시 자동 복구를 중단한다. 기록을 지워 차단을 우회하지 말고 장비 관리자가 별도 점검한다.

### 승인된 장비에서의 인수

1. Windows 11은 전용 qcow2의 Windows Boot Manager로 부팅했는지, Secure Boot와 TPM이 유지되는지 다시 확인한다. Windows 빌드, 호스트 BDF와 PCI Vendor/Device ID, 모델·일련번호·펌웨어와 전체 네임스페이스를 기록한다. 게스트 주소는 달라질 수 있다. 장치 관리자에서 **동일한 컨트롤러**의 하드웨어 ID, Microsoft 공급자, 서비스 stornvme와 파일 stornvme.sys를 대조한다.
2. 해당 컨트롤러 아래의 디스크에서 기존 SW로 읽기 전용 Identify와 지원 로그를 확인한다. PhysicalDrive 번호는 고정하지 않는다. [StorNVMe 기능](https://learn.microsoft.com/en-us/windows-hardware/drivers/storage/nvme-features-supported-by-stornvme)과 [명령 지원 표](https://learn.microsoft.com/en-us/windows-hardware/drivers/storage/stornvme-command-set-support)를 참고하여 실제 IOCTL·Opcode·빌드별 결과를 별도 기록한다. IOCTL_STORAGE_PROTOCOL_COMMAND라면 Command Supported and Effects Log의 해당 CSUPP를 확인한다. 벤더 명령·원본 쓰기·펌웨어 변경은 각각 별도 승인이 필요하다. 장치 할당, Microsoft 드라이버 연결, SW 명령 성공을 따로 판정한다.
3. 정상 종료 후 드라이버·override·네임스페이스 복원과 다음 일반 시작의 장치 미연결 및 Windows 11 UEFI·TPM 상태 유지를 확인한다. 물리 전원 제어, 리셋, 성능의 실물 PC 동등성은 보장하지 않는다.

## 검증 방법

### Windows 11과 VFIO 모의 검사

실장비 opt-in 환경 변수를 설정하지 않고 다음을 실행한다. 가짜 sysfs와 임시 파일을 사용하며 실제 드라이버를 전환하지 않는다. Windows 11 실행 관리자의 검사는 모의 swtpm 준비부터 QMP 사전 검사, 임대 대조, 종료와 상태 기록까지 연결한다. 공유 SSH 테스트는 루프백 모의 서버를 사용한다.

```powershell
uv run pytest tests/test_vm_win11.py tests/test_vm_vfio.py tests/test_vm_linux_disks.py tests/test_vms.py tests/integration/test_shared_ssh.py
npm --prefix frontend test -- VmDock
```

### 별도 승인된 Windows 호스트의 실제 QEMU 검사

아래 검사는 Linux의 Windows 11 VFIO 인수와 별개다. PowerShell에서 두 테스트를 순차 실행한다. 새 실행은 임시 저장소와 전용 실행 UUID를 사용한다. 구버전 실행 잠금이 남아 있으면 시작을 차단한다.

```powershell
$env:SSD_STUDIO_VM_WINDOWS_LIVE = "1"
uv run pytest tests/integration/test_vm_windows_live.py tests/integration/test_vm_windows_ssh.py
```

임시 LOCALAPPDATA에서 작은 더미 ISO와 실제 QEMU, WMI를 사용한다. 로컬 테스트는 프로세스 수명, 장치 구성과 전원을 검증한다. SSH 테스트는 Windows OpenSSH 클라이언트와 같은 PC의 임시 AsyncSSH 서버를 사용해 CMD 및 PowerShell로 VM을 시작하고, SSH 단절과 복구 전후의 실행 UUID와 그래픽 연결을 확인한다. 별도 Windows PC에서의 검증은 남아 있다. 실제 OS 설치와 키 입력 검증은 [별도 기록](roadmap.md#5-virtual-machine-integration)을 참고한다.
