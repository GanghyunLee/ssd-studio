# §7 승인 정책, 장치 판정, 입력 중재와 한계

[아키텍처와 전체 계약 목록](architecture.md)

- [허용 디스크](#71-허용-디스크와-목록-확인) · [명령 분류](#72-명령-분류기-ssd_studiosafety) · [장치 판정](#73-같은-장치-판정-covers) · [터미널별 지정](#74-터미널별-허용-디스크) · [승인 판정](#75-판정-규칙-decide)
- [입력 누적](#76-terminal_send_input-누적-규칙) · [Claude 셸](#77-claude-자체-셸-bash-powershell) · [한계](#78-범위와-한계) · [측정](#79-측정) · [검증 사례](safety-must-catch.md)

## 7. 안전 정책

이 절은 지금 동작만 적는다. 방어 대상은 실수하는 에이전트(엉뚱한 디스크, 잘못된 옵션)이고 악의적 우회는 대상이 아니다. 분류기와 승인은 실수를 잡는 그물이고 보안 경계가 아니다. **안전을 보장하지 않는다.** 분류기는 범용 파괴적 명령 탐지기가 아니라 알려진 장치 제어 도구의 대상 식별과 대표적인 위험 명령에 집중한다.

- 사용자가 각 터미널의 허용 디스크와 목록 확인 설정을 관리한다(7.1).
- 분류기(7.2)는 명령 문자열에서 장치 작업(op)과 그 대상, 다른 호스트·컨테이너 진입(hop)을 찾는다.
- 실행 중인 셸에서 허용 디스크만 대상으로 하는 작업에 승인 생략을 적용할 수 있다(7.3~7.5). 시스템 디스크(5.4)가 대상이면 지정했어도 묻는다(7.5).
- 판정 규칙(7.5)은 Studio 명령 Tool과 Claude 자체 셸(7.7)이 함께 쓴다.

### 7.1 허용 디스크와 목록 확인

- 사용자는 로컬·WSL·SSH 셸마다 허용 디스크를 지정한다. 새 셸은 허용 디스크가 꺼져 있다(`disk_allowlist_enabled=false`). 모두 허용 모드에서는 장치 작업 대상이 캐시에서 시스템 디스크로 확인될 때만 추가 승인을 받는다. 대상 불명, 판정 불가, 목록 미조회만으로 묻지 않는다. 이전 `studio.json`의 실행 환경 역할 필드는 읽을 때 무시한다.
- 허용 디스크를 켜면 아래 제한이 추가된다. 끄면 지정과 목록 확인 설정은 세션에 남지만 승인 판정에는 쓰지 않는다. 지정 자동 해제는 기능을 끄지 않는다.
- 허용 디스크 사용 중 목록 확인이 켜져 있으면 현재 성공 목록에서 장치 식별값을 확인해 선택한 대상만 승인 생략에 쓴다. 조회 중·미조회·실패 및 식별값 없이 고른 대상은 `모두 허용`에서도 승인한다. 경로를 직접 입력한 항목은 목록에서 다시 선택해야 확인된다.
- 목록 확인을 끄면 사용자가 직접 지정한 경로도 기존의 문자열 및 별칭 규칙으로 판정할 수 있다. 시스템 디스크가 확인된 경우와 대상이 불명확하거나 허용되지 않은 경우는 승인한다. 목록 확인과 허용 목록은 셸의 수명 동안만 유지하며 같은 버전으로 수정한다.

### 7.2 명령 분류기 (`ssd_studio.safety`)

알려진 장치 제어 도구의 호출과 장치 경로로의 쓰기를 찾아 무엇을(사유) 어디에(대상) 하는지 낸다. 임의 실행 파일·스크립트의 내부는 분석하지 않는다. 판정 사례는 [검증 기준](safety-must-catch.md)에 둔다. 실제 승인은 [§7.5](#75-판정-규칙-decide)와 [Dev Studio](architecture.md#dev-studio)에서 구분한다.

```python
RiskLevel = Literal["normal", "destructive"]
HopKind = Literal["remote", "container"]

@dataclass(frozen=True)
class DeviceOp:
    tool: str                       # 표시용 도구 이름("nvme format", "dd", "Clear-Disk", "diskpart"). 판정 불가는 "?"
    reason: str                     # 한국어 한 줄 사유
    targets: tuple[str, ...] = ()   # 식별한 대상(아래 꼴, 정규화하지 않음)
    target_unknown: bool = False    # 대상 자리 중 값을 모르는 것이 있음
    argument_only: bool = False     # 미등록 명령의 장치 경로 인수만으로 분류함

@dataclass(frozen=True)
class Hop:
    kind: HopKind
    tool: str                       # "ssh", "docker exec", "kubectl exec", "nsenter", "chroot", "wsl" …
    interactive: bool               # 안쪽 명령 없이 셸로 들어감

@dataclass(frozen=True)
class CommandRisk:
    ops: tuple[DeviceOp, ...] = ()
    hops: tuple[Hop, ...] = ()
    # 속성
    level -> RiskLevel              # ops가 있으면 "destructive"
    destructive -> bool
    reasons -> list[str]            # op 사유(중복 제거, 순서 유지)
    targets -> tuple[str, ...]      # 모든 op 대상(중복 제거, 순서 유지)
    target_unknown -> bool          # any(op.target_unknown)

def classify_command(command: str, shell_family: ShellFamily = "posix") -> CommandRisk
```

- 동기 함수이고 예외를 던지지 않는다. 이벤트 루프에서 돈다.
- 도구별 규칙에서 구분하는 조회·도움말·모의 실행(`--help`, `-WhatIf`, `--no-act`, `/?`, `fio --readonly` 등)은 op를 만들지 않는다.
- 32,000자를 넘는 입력이나 재귀 한도 오류·내부 예외는 `DeviceOp("?", "판정 불가: …", (), True)` 하나로 처리한다. 그때까지 찾은 hop은 남긴다.
- 명령 문자열을 다시 분석하는 래퍼·치환은 최초 입력을 포함해 6단계까지 분석한다. 다음 단계에서는 판정 불가 op를 추가하고 나머지 분석을 계속한다. 이미 나눈 인수에서 하위 명령을 찾는 처리는 이 깊이를 늘리지 않는다.
- 같은 op와 같은 hop은 각각 처음 나온 순서로 한 번씩만 반환한다.
- hop은 위험 op가 아니다. `level`·`destructive`에 영향이 없다.
- `safety` 패키지는 FastAPI와 `agent_*`를 import하지 않는다(3.1).

호출부는 `agent/command_policy.py`의 `classify(command, family: ShellFamily | None)`로 부른다.

- 터미널·실행 환경의 셸 종류(posix/powershell/cmd)로 분류한다. 모르면(없는 터미널·실행 환경, 명령을 만들지 못한 산출물, 모르는 Claude 셸 Tool) 세 셸 문법으로 모두 분류해 op와 hop을 합친다.
- 분류기가 예외를 내거나 형태가 맞지 않는 값을 돌려주면 그 셸의 결과를 `DeviceOp("?", "명령을 분류하지 못했다(분류기 오류: …)", (), True)`로 바꾼다.
- 분류 실패 로그(분류기 안과 호출부 모두)에는 셸 종류와 예외 종류만 남긴다. 명령 글, 예외 메시지, traceback은 남기지 않는다.
- 명령 Tool은 셸이 실행할 줄을 확신할 수 없을 때도 `?` op를 더한다(7.6).

**대상 문자열.** 분류기는 적힌 값을 정규화하지 않는다(파티션→디스크, 컨트롤러↔네임스페이스, by-id→실제 장치). 포함 관계는 7.3이 본다.

| 꼴 | 나오는 곳 | 비고 |
|---|---|---|
| `/dev/…` 적힌 그대로 | Linux 도구, 리디렉션, 규칙 없는 명령의 장치 경로 인수 | `/dev/nvme0`(컨트롤러), `/dev/nvme0n1`, `/dev/nvme0n1p3`, `/dev/ng0n1`, `/dev/sg2`, `/dev/sdb1`, `/dev/md0`, `/dev/mapper/…`, `/dev/disk/by-id/…` |
| `/dev/X` (sysfs에서) | `/sys/block/X/device/delete`, `/sys/class/{block,nvme}/X/{reset_controller,…}` | X는 블록 장치 이름이나 nvme 컨트롤러 이름 |
| `\\.\PhysicalDriveN` | dd·fio·diskspd 등의 원시 경로, 규칙 없는 명령의 인수 | 대소문자·슬래시가 다른 꼴(`//./physicaldrive2`)도 이 꼴로 맞춘다 |
| 그 밖의 Windows 원시 경로 | dd 등 | 적힌 그대로(`\\.\E:`, `\\.\HarddiskVolume3`) |
| `disk:N` | PS `-Number`·`-DiskNumber`·`-DeviceNumber`·첫 위치 인수, 파이프 앞 `Get-Disk N`, `$d = Get-Disk N`, diskpart `select disk N`, diskspd `#N` | |
| `E:` | format, chkdsk, convert, `cipher /w:`, PS `-DriveLetter`, `Get-Partition -DriveLetter E \|`, diskpart `select volume E` | 볼륨 문자. 디스크로 대응하지 않는다 |
| `volume:N` | diskpart `select volume N` | |

- 새로 만들 것에 붙이는 값(`New-Partition -DriveLetter`, `New-Volume -DriveLetter`·`-FriendlyName`·`-AccessPath`)은 대상이 아니다.
- 대상 모름(`target_unknown=True`)의 원천: 출처 모를 변수·위치 인수·치환·glob·`xargs` 자리표시, 입력 밖 작업 파일·스크립트(`fio jobs/a.fio`, `diskpart /s x.txt`), 모르는 파이프 입력, 대상 꼴이 없는 선택자(FriendlyName, SerialNumber, UniqueId, Path, PCI BDF, SPDK 주소), 원격·컨테이너 안의 op.
- 한 op에 `targets`와 `target_unknown=True`가 함께 있을 수 있다(일부만 식별, 원격 안의 op).

**읽는 것.**

- 셸 3종의 따옴표·heredoc·here-string·주석·명령 자리·리디렉션을 가린다. 따옴표 안의 글은 데이터다.
- 같은 입력 안의 대입·`for`·배열·중괄호 펼침, PS `foreach`·`ForEach-Object`, cmd `set`·`for`로 값을 추적한다. 같은 입력에서 만든 작업 파일·diskpart 스크립트를 따라간다.
- 앞머리(`sudo`, `doas`, `timeout`, `env`, `nice`, `ionice`, `time`, `nohup`, `taskset`, `numactl`, `stdbuf`, `chrt`, `sshpass`)를 건너 명령 자리를 찾는다. 짧은 옵션 묶음은 왼쪽부터 읽어, 값을 받는 글자가 나오면 남은 글자를 그 값으로 본다(`sudo -Euroot`, `sshpass -vfpasswd`, `xargs -0I%`). 명령 문자열을 실행하는 래퍼(`sh -c`, `su -c`, `wsl -e`·`--`, `cmd /c`, `start`, `powershell -Command`·`-EncodedCommand`·표준 입력, `Start-Process`, `find -exec`, `xargs`·`parallel`, 리터럴이 붙은 `eval`·`iex`, ssh·컨테이너)는 안쪽을 다시 읽는다.
- `commands.py`가 명령 자리를 찾고 `rule_inputs.py`의 `Call`에 인수와 셸 문맥을 담는다. 장치 경로와 표준 입력 해석은 이 모듈에서 공유한다. 허용 디스크와의 포함 관계는 [§7.3](#73-같은-장치-판정-covers)에서 따로 판정한다.
- `rules.py`는 정확한 이름, 파일시스템 도구 패턴, 미등록 명령 순으로 규칙을 찾고 도구별 도움말 예외를 적용한다. 등록된 규칙이 조회로 판단하면 미등록 명령 규칙을 다시 적용하지 않는다. NVMe는 `rule_nvme.py`, 파일 쓰기와 파일시스템은 `rule_files.py`, 블록·파티션·스토리지 관리는 `rule_block.py`, Windows는 `rule_windows.py`에 둔다.
- 규칙이 없는 명령(스크립트, 경로로 실행한 프로그램, `python`·`bash`·`pytest` 같은 실행기)이 장치 경로 인수(`--dev=` 값 포함)를 받으면 그 경로를 대상으로 잡는다(must-catch A66). 흔한 조회 명령(`rules._READ_ONLY`), PS 조회 동사(`Get-`, `Test-`, `Select-` 등), 같은 입력에서 정의한 함수는 예외다.

**hop.**

| kind | 꼴 |
|---|---|
| `remote` | `ssh`(`sshpass` 뒤 포함), `autossh`, `gcloud compute ssh`, `rsh`, `telnet`, `rlogin`, `mosh`, `Enter-PSSession`, `Invoke-Command -ComputerName`·`-Session`·`-HostName`·`-ConnectionUri`, `winrs`, `psexec \\host` |
| `container` | `docker`·`podman`의 `exec`·`run`, `docker compose exec`·`run`, `kubectl exec`, `lxc`·`incus`의 `exec`·`shell`, `nsenter`, `chroot`, `systemd-nspawn`, `virsh console`, `vagrant ssh`, `Invoke-Command -VMName`·`-ContainerId`, Windows 셸의 `wsl` |

- 옵션 읽기: `--`에서 옵션이 끝나고 다음 인수가 컨테이너·이미지·인스턴스다(`docker exec -- c 명령`, `lxc exec -- c 명령`). 하위 명령 앞의 전역 옵션을 건넌다(`kubectl -n ns exec`, `docker -H host exec`, `docker compose -f a.yml exec`, `lxc --project p exec`, `virsh -c uri console`, `gcloud --project p beta compute ssh`). 전역 옵션이 값을 받는지는 모르므로 `=` 없는 옵션 뒤의 위치 인수 하나는 값으로 본다.
- ssh `-o` 설정(`-o 키=값`, `-o "키 값"`, `-o키=값`, 키는 대소문자 무관): `RemoteCommand`는 원격 명령으로 읽는다(`none`은 명령 없음, 값을 모르면 판정 불가 op). `ProxyCommand`·`LocalCommand`·`KnownHostsCommand`는 이 기계에서 도는 명령으로 읽고(대상 그대로 식별), 그 안의 ssh·nc는 통로라서 hop으로 적지 않는다. 설정 파일(`-F`, `~/.ssh/config`)의 `RemoteCommand`·`ProxyCommand`는 읽지 않는다(한계).
- hop이 아닌 것: `scp`, `rsync`, `sftp`, `git`, `docker ps`·`build`, `kubectl get`, `wsl --list` 같은 관리 옵션, 원격 매개변수가 없는 `Invoke-Command`, 로컬 `psexec`.
- `interactive`: 안쪽 명령이 없거나 셸 하나뿐이다(문자열을 넘기지 않는 옵션만 붙은 셸 포함. `chroot /mnt bash`, `nsenter … bash`, `systemd-nspawn … bash`, `wsl ~`도 해당). `docker`·`podman` exec·run과 `kubectl exec`는 `-i`가 있어야, `docker compose exec`는 `-T`가 없으면 interactive다. docker의 모르는 옵션은 다음 인수를 값으로 읽는다(`--cpuset-cpus 0-3 -it img bash`도 interactive). 표준 입력으로 명령을 받으면 interactive가 아니다.
- 다른 클라우드 CLI(`az ssh vm`, `aws ssm start-session`)와 `ssh`를 안에서 부르는 사내 스크립트는 hop으로 보지 않는다(7.8).
- 안쪽 op는 `target_unknown=True`이고 사유에 "(원격·컨테이너 안)"이 붙는다. 장치 이름이 이 기계의 것이 아니기 때문이다. `wsl`은 같은 기계라 그대로 식별한다. `Invoke-Command -ComputerName … { … }` 뒤의 같은 입력 op는 모두 대상 모름으로 둔다.

### 7.3 같은 장치 판정 `covers()`

```python
# ssd_studio/safety/devices.py — 순수 함수. 조회하지 않고 예외를 던지지 않는다.
class DiskIndex:
    def __init__(self, inventory: DiskInventory, *, gitbash: bool = False): ...
    # 목록(5.4)에서 이름 → 장치 키, 부모, NVMe 컨트롤러↔네임스페이스, 시스템 디스크를 찾는 색인.
    # gitbash: Windows 목록의 Git Bash 이름(/dev/sdX)도 쓴다. error가 있는 목록은 빈 색인이다.

def covers(designated: str | Iterable[str], target: str,
           disks: DiskIndex | None = None, *, aliases: bool = False) -> bool
def system_disk(target: str, disks: DiskIndex | None) -> str | None   # 시스템 디스크면 근거 한 줄
```

`covers`는 지정한 장치가 `target`과 같거나 그 상위 장치면 참이다. `disks`가 None이면 아래 문자열 규칙만 쓴다(목록이 없거나 조회가 실패했을 때, 지금까지와 같은 동작). `DiskIndex`는 `ssd_studio.models.DiskInventory`만 받으므로 `safety`는 `services`를 import하지 않는다.

**문자열 규칙.**

- 문자열이 같으면 같은 장치다. 빈 값은 아무것도 포함하지 않는다.
- Windows 꼴(`\\.\PhysicalDriveN`, `disk:N`, `E:`, `volume:N`)은 대소문자를 가리지 않는다. `\\.\PhysicalDriveN`(`\\?\…`, `//./…` 꼴 포함)과 `disk:N`은 같은 장치다. `disk:N`과 `E:`, `volume:N`은 서로 대응하지 않는다.
- 지정한 장치의 하위 장치를 포함한다.
  - 디스크 `/dev/sdb`(`sd`·`hd`·`vd`·`xvd`) → 그 파티션 `/dev/sdb1`. `/dev/sdb`와 `/dev/sdba`는 다른 디스크다.
  - `/dev/mmcblk0` → `/dev/mmcblk0p1`
  - 네임스페이스 `/dev/nvme1n1` → 그 파티션 `/dev/nvme1n1p2`(문자 장치 `/dev/ng1n1`은 포함하지 않는다)
  - 컨트롤러 `/dev/nvme1` → `/dev/nvme1n*`, 그 파티션, `/dev/ng1n*`. `/dev/nvme1`과 `/dev/nvme10`은 다르다.
  - `/dev/sgN` → 그 자신만
- 반대 방향은 포함하지 않는다. 파티션이나 네임스페이스만 지정했으면 디스크·컨트롤러를 대상으로 하는 작업은 묻는다.
- by-id, mapper, md 같은 그 밖의 경로는 문자열이 같을 때만 같은 장치다.
- 한계: NVMe 네이티브 multipath에서는 `/dev/nvmeXnY`의 X가 서브시스템 번호라 컨트롤러 `/dev/nvmeX`의 번호와 다를 수 있다. 목록이 없으면 컨트롤러 규칙이 다른 장치를 포함하거나 같은 장치를 빠뜨린다.

**목록으로 하는 보강.** 방향에 따라 쓸 수 있는 목록이 다르다.

| 보강 | 방향 | 쓰는 목록 |
|---|---|---|
| multipath 교정: 문자열 규칙이 컨트롤러 `/dev/nvmeK`가 `target`을 포함한다고 해도, 목록이 그 컨트롤러와 `target`의 네임스페이스를 알고 그 네임스페이스로 가는 경로가 그 컨트롤러에 없으면 포함하지 않는다. 목록에 네이티브 multipath(네임스페이스와 컨트롤러 번호가 어긋난 경로)가 하나라도 있으면, 컨트롤러나 네임스페이스 중 목록에 없는 쪽이 있을 때와 `/dev/ngXnY`일 때 컨트롤러 규칙을 쓰지 않는다(문자열이 같을 때만 포함). 그런 목록이 아니면 `/dev/ngXnY`는 `/dev/nvmeXnY`로 본다 | 더 묻는다 | 알고 있는 목록(`disks`가 있으면. 마지막 성공 목록 포함, 5.4) |
| 별칭 대응: 지정과 `target`을 목록의 장치 키로 바꿔 비교한다. 아래 | 덜 묻는다 | `aliases=True`일 때만. 호출자가 정한다(7.4, 7.5) |

별칭 대응(`aliases=True`):

- 이름 → 장치 키: Linux는 `/dev/<kname>`. 장치 경로, lsblk PATH(`/dev/mapper/…`), `links` 구획의 링크(by-id, by-path, `/dev/<vg>/<lv>` …)가 모두 그 키로 간다. Windows는 디스크 `\\.\PhysicalDriveN`·`disk:N`, 파티션은 드라이브 문자 `E:`·`\\.\E:`, Git Bash 색인이면 `/dev/sdX`·`/dev/sdXM`도.
- 포함: 지정 키 집합 D에 대해 키 T는 T ∈ D이거나, T의 부모가 있고 그 부모가 모두 포함되면 포함된다. 디스크는 그 파티션과 그 위의 LVM·dm-crypt를 포함하고, md RAID처럼 부모가 여럿이면 모두 지정에 들어야 한다. 지정한 NVMe 컨트롤러는 그 경로가 있는 네임스페이스를 포함한다(multipath 서브시스템 번호가 달라도).
- 예: `/dev/nvme1n1` 지정 → `/dev/disk/by-id/nvme-Samsung_…-part1` 포함. `\\.\PhysicalDrive2` 지정 → 그 디스크의 `E:` 포함(반대 방향 `E:` 지정 → `disk:2`는 포함하지 않는다). Git Bash에서 `disk:1` 지정 → `/dev/sdb1` 포함.
- 이름을 목록에서 찾지 못하면 별칭 대응은 거짓이다(문자열 규칙 결과만 남는다).

**`system_disk(target, disks)`**: `target`이 시스템 디스크(5.4)이거나 그 파티션·하위 장치(파티션 위의 LVM 등)이거나, 시스템 디스크인 네임스페이스로 가는 경로가 있는 NVMe 컨트롤러면 근거를 돌려준다. 별칭으로 찾고(더 묻는 방향이라 알고 있는 목록이면 쓴다), 목록에서 찾지 못한 이름은 문자열 규칙으로 시스템 디스크에 포함되는지 본다(목록을 만든 뒤 생긴 `/dev/sda5` 등, 시스템 네임스페이스로 가는 컨트롤러). `/dev/ngXnY`는 `/dev/nvmeXnY`가 시스템이면 시스템으로 본다. multipath로 번호가 어긋난 목록에서는 ng 이름의 X가 컨트롤러 번호(경로별 문자 장치)인지 서브시스템 번호(multipath 헤드)인지 이름으로 정할 수 없으므로, `/dev/nvmeXnY`와 컨트롤러 `/dev/nvmeX`가 경로를 가진 nsid Y 네임스페이스 중 하나라도 시스템이면 시스템으로 본다. `volume:N`, `\\.\HarddiskVolumeN`, `/dev/sgN`은 대응하지 않는다(7.8).

### 7.4 터미널별 허용 디스크

- 서로 다른 PC(로컬 및 등록 SSH, WSL 제외)에서 같은 물리 디스크의 허용 지정을 동시에 유지할 수 없다. 호스트와 SSH 게스트가 공유하는 WWN·UniqueId 또는 모델과 일련번호로 판정한다. 파티션, 별칭, 컨트롤러, 하위 장치는 연결된 전체 디스크를 확인한다. 다른 PC에 이미 지정된 장치를 추가하면 409 `disk_in_use`로 거부한다. 허용 디스크를 꺼도 지정 목록이 남으므로 기존 지정을 해제하거나 셸을 닫아야 다른 PC로 옮길 수 있다. 직접 입력 등으로 나중에 충돌이 확인되면 새로 식별된 쪽의 지정을 해제한다(`disk_in_use`). 식별자가 없거나 가상화 계층이 변경한 경우 PC 간 동일성을 확인할 수 없다. 이 비교로 쓰기 승인을 생략하지 않는다.

- 사용자는 하단 도크의 **허용 디스크** 화면에서 활성 셸의 목록을 바꾼다. 새 셸에서 허용 디스크를 처음 켜도 **디스크 목록 확인**은 꺼져 있다(`require_disk_inventory=false`). 사용자가 직접 켠 설정은 같은 셸에서 허용 디스크를 껐다 켜도 유지한다. 목록과 설정은 터미널 세션에 저장하며 브라우저 WebSocket이 재접속해도 유지한다. 새 셸에는 이전 목록을 넘기지 않는다.
- `PUT /terminals/{id}/test-devices`에서 `devices`와 `version`을 보낸다. 설정을 바꿀 때는 `disk_allowlist_enabled` 또는 `require_disk_inventory`를 함께 보내고, 성공한 목록에서 새 항목을 고를 때는 화면이 본 `disks_version`을 함께 보낸다. 지정·해제·설정 변경은 같은 버전을 올린다. 오래된 터미널 버전(`test_devices_changed`)이나 조회 버전(`disks_changed`)은 409다.
- 앞뒤 공백을 제거하고 중복을 없앤다. 빈 값, 제어 문자, 256자 초과는 `invalid_test_device`, 32개 초과는 `too_many_test_devices`로 거부한다. 산출물 터미널은 `not_shell_terminal`, 접속 설정을 바꾸기 전에 연 SSH 셸은 `environment_changed`, 종료된 터미널은 `terminal_exited`로 거부한다.
- 각 허용 장치에 대해 모델과 일련번호 또는 WWN·UniqueId로 식별 정보를 기록한다. 파티션·하위 장치는 아래 디스크 전부를 사용한다. 컨트롤러는 자체 식별 정보를 사용한다. 조회 성공 목록을 보고 추가한 이름에 식별 정보가 있으면 목록 확인용으로 기록한다. 목록 확인을 끄고 경로를 직접 입력한 기존 항목을 확인된 항목으로 바꾸려면 목록에서 다시 선택한다.
- 직접 입력한 새 경로의 식별 정보는 다음 조회에서 채운다. 직전 설정에서 남긴 이름의 기록은 이어받는다. 삭제와 스위치 변경은 기록을 유지한다. 별칭 대응에는 성공한 현재 목록이 필요하다. 목록 확인을 켰다면 조회 진행 중에도 승인을 생략하지 않는다.
- 새 목록에서 이전에 식별한 장치가 없어지거나 식별 정보가 달라지면 허용 목록을 지운다. 셸 종료(`exited`), 컨테이너 셸 진입(`container_hop`), 공유 터미널에서 원격 접속 산출물 실행(`remote_hop`), SSH 접속 설정 변경(`host_changed`), 장치 변경(`device_changed`), 물리 장치 중복 지정(`disk_in_use`) 시 `test_devices_cleared` 이벤트를 보낸다.
- 도크에는 조회 시각, 경로·모델·일련번호·크기·파티션·NVMe 컨트롤러, 시스템 디스크와 근거를 표시한다. 시스템 디스크는 경고를 한 번 더 확인한 뒤 지정할 수 있다. 성공 목록을 고를 수 없을 때도 마지막 성공 목록이 있으면 시스템 디스크 판단에는 사용한다. SSH는 사용자 로그인 조회(5.4)를 지원한다.
- `terminal_list`는 셸의 허용 디스크, 캐시된 장치 식별 정보, 목록 확인 설정을 표시한다. 지정과 설정 변경은 인증된 사용자 API에서만 제공한다.

### 7.5 판정 규칙 `decide()`

`agent/command_policy.py`의 순수 함수다.

```python
@dataclass(frozen=True)
class CommandDecision:
    refuse: tuple[str, ...]        # remote hop 도구 이름. 있으면 실행하지 않는다
    force: bool                    # "모두 허용"에서도 묻는다
    clear_designation: bool        # 대화형 container hop. 실행하면 그 터미널의 지정을 지운다
    covered: frozenset[str]        # 허용 목록에 포함된 대상(카드 표시용)
    designation_applies: bool      # 적용 가능한 지정이 있음(카드 표시용)
    clear_reason: Literal["container_hop", "remote_hop"] = "container_hop"  # 지울 때 이벤트 사유
    designation_used: bool = False # op가 있는데 지정 덕에 force가 아님. 쓰기 직전 확인을 건다
    system: frozenset[str] = frozenset()   # 시스템 디스크에 걸린 op 대상(`system_disk`)
    system_reasons: tuple[str, ...] = ()   # 그 근거(카드·Claude 사유 표시용)

def decide(risk: CommandRisk, designated: Sequence[str] | None, disks: DiskIndex | None = None,
           *, aliases: bool = False, require_inventory: bool = False) -> CommandDecision
```

| 조건 | 결과 |
|---|---|
| `hops`에 `remote`가 있음 | `refuse`. 호출부는 묻지 않고 실행하지 않는다 |
| `hops`에 interactive `container`가 있음 | `clear_designation` |
| op 없음 | `force=False` |
| 대상 중 하나라도 시스템 디스크 | `force=True` |
| 시스템 디스크 대상 없음, 허용 디스크 꺼짐 또는 공유 셸 밖(`designated=None`) | `force=False` |
| 허용 디스크 켜짐, 적용 가능한 지정이 없거나(`designated=()`) 대상이 누락·불명확함 | `force=True` |
| 목록 확인 켜짐 | 최신 조회가 진행 중이거나 실패했거나 목록에서 식별해 지정한 디스크가 아니면 `force=True`다. 모든 대상이 성공 목록의 포함 관계로 검증되면 `force=False`다. |
| 목록 확인 꺼짐, 모든 대상이 허용 목록에 포함됨 | 문자열·별칭 규칙(7.3)으로 `force=False` |

`refuse`·`clear_designation`·`force`는 따로 계산하고, 호출부는 `refuse`를 먼저 본다. 다른 실행 환경으로 넘어가는 hop에는 목록의 별칭을 사용하지 않는다. 조회가 실패하면 마지막 성공 목록은 시스템 디스크 판단에 사용한다.

`terminal_run`, `terminal_send_input`, 같은 환경의 기존 공유 터미널에서 실행하는 `artifact_run`은 해당 터미널의 허용 목록과 설정을 사용한다. `exec_command`, 산출물 출력 캡처·새 터미널 실행, Claude 자체 셸은 허용 목록 없이 판정한다.

Tool은 먼저 캐시로 판정한다. 모두 허용 모드에서 허용 디스크와 디스크 목록 확인을 모두 켠 공유 터미널의 지정으로 쓰기 승인을 생략할 후보에만 승인 게이트에서 읽기 전용 목록 재조회를 건다. 조회를 기다리는 동안 게이트의 권한 모드가 바뀌면 새 모드에서 다시 호출해야 한다. 일반 모드에서는 그 후보도 바로 승인 카드에 표시하며, 권한 모드 변경만으로 그 카드를 통과시킬 수 없다. 읽기 명령과 이미 승인이 필요한 호출에는 추가 조회가 없다.

재조회 뒤 현재 터미널 상태와 명령을 다시 판정한다. 일련번호·WWN 등으로 기록한 지정과 모든 대상의 식별값이 일치하고, 새 목록의 별칭 대응·시스템 디스크 판정 등 기존 조건도 통과해야 승인을 생략한다. 장치 변경에는 기존 지정 해제와 이벤트(7.4)를 적용한다. 조회 실패·시간 초과·식별 불가·실행 환경 미확인은 기존 승인 카드에 이유를 표시한다. 조회 중 명령, 실행 대상, 터미널 입력 또는 허용 설정이 바뀌면 재호출이 필요하다. 해당 조회로 일어난 장치 변경 지정 해제는 새 상태로 승인 카드에 표시할 수 있다.

승인과 실행 직전 재판정 사이에 목록이 바뀌어 `force`가 생기면 기존 규칙대로 실행하지 않는다(`approval_stale`). 판정에 재조회 결과를 사용했다면 목록 버전과 터미널 입력 버전을 실행 전과 실제 쓰기 직전에 비교한다. 다른 지정 기반 호출에서도 별칭을 쓸 수 있었으면 판정에 쓴 목록 버전을 쓰기 직전에 비교한다.

승인 카드: 시스템 디스크에 걸린 대상에 `[시스템 디스크]`를 붙이고 "시스템 디스크" 항목에 근거를 보인다. 지정에 포함되지만 시스템 디스크인 대상은 "허용 디스크" 항목에 "지정에 포함되지만 시스템 디스크라 묻는다"를 보인다.

지정을 적용하는 조건(터미널 쪽, `TerminalService.agent_state()`로 읽는다):

1. 기존 공유 셸이 실행 중이다.
2. 사용자가 마지막 조작자가 아니다(`controller != "user"`).
3. 셸 프롬프트와 원래 실행 환경을 확인했다(`prompt_unknown`과 `environment_unknown`이 거짓). 시한 초과, 중단, 입력 후 취소, 원시 입력, 사용자 입력·회수 뒤에는 승인을 생략하지 않는다. 늦게 나온 표식은 기존 판정을 바꾸지 않는다. 통합을 확인한 셸에서 원래 프롬프트에 보낸 에이전트 명령이 sentinel과 다음 프롬프트를 함께 확인해야 실행 환경의 상태를 복구한다.
4. 에이전트 줄이 깨끗하다(7.6).

`terminal_send_input`을 보내면 프롬프트와 현재 실행 환경 확인을 잃는다. SSH는 원격 로그인과 시작 셸을 확인할 수 없어 허용 목록이 있어도 승인 생략을 적용하지 않는다.

쓰기 직전 확인: 지정 덕에 묻지 않은 호출(`designation_used`)은 판정과 실제 입력 사이에 대기(사용자 입력이 멎기를 기다림, Ctrl-C 뒤 정리, 쓰기 락)가 있으므로, 입력 직전에 판정 때의 지정 버전과 사용자 조작 횟수가 그대로이고 프롬프트 확인이 있는지 다시 본다(`WriteGuard`). 서비스의 쓰기 락 안에서 한 번 보고, PTY 쓰기 스레드가 PTY가 쓰기 가능해진 뒤 조각마다 세션의 상태 lock 안에서 다시 보고 그 조각을 쓴다. 지정·설정 변경과 사용자 조작도 같은 lock 안에서 버전·횟수를 올린다. 그래서 출력이 많아 쓰기가 늦어져도, 지정 해제는 아직 터미널에 써지지 않은 명령에 적용된다. 이미 실행 중인 명령은 멈추지 않는다. 중간에 어긋나면 남은 조각을 쓰지 않고, 이미 쓴 앞부분은 끝의 Enter 전이므로 Ctrl-C로 버리고 프롬프트 확인을 없앤다. 어긋나면 `approval_stale`(409)로 끝나며, 모델에는 "Nothing was typed … call the tool again to get a fresh approval"을 돌려준다. `terminal_run`, `terminal_send_input`, `artifact_run`(터미널 실행)에 건다. 대화형 컨테이너 진입과 지정에 기댄 op가 한 호출에 같이 있으면 지정을 지우면서 버전이 올라 이렇게 거부된다. 다시 부르면 지정이 비어 있어 묻는다.

- `remote` hop: `approval()`이 None을 돌려 묻지 않고, `run()`이 실행하지 않고 "등록된 SSH 실행 환경으로 터미널을 열어(`terminal_open`) 거기서 실행하라"는 안내(`remote_hop_message`)를 모델에 돌려준다. 모든 권한 모드에서 같다. `terminal_run`, `terminal_send_input`, `exec_command`에 적용한다. `artifact_run`은 예외다: 사용자가 등록한 명령이라 거부하지 않고(에이전트 명령을 고정해 만든 `command` 산출물도 사용자가 대화 상자에서 저장한 것이다. 에이전트가 산출물을 만드는 경로는 없다, 9.4), 그 호출에는 허용 디스크 지정을 적용하지 않으며 원격 안쪽 op는 대상 모름으로 판정한다. 공유 터미널에서 실행하면 원격 셸이 남을 수 있으므로(대화형 접속, 시한 초과) 대화형 container hop처럼 입력하기 전에 그 터미널의 지정을 지우고 `test_devices_cleared`(`remote_hop`)를 보낸다. `scp`·`rsync`는 hop이 아니므로 막지 않는다.
- interactive `container` hop: 실행은 한다(op가 있으면 묻는 것은 같다). 재판정을 통과한 뒤 입력하기 전에 그 터미널의 지정을 지우고 `test_devices_cleared`(`container_hop`)를 보낸다. 명령이 셸에 머무는 동안 다른 호출이 지정을 쓰지 못하게 하려고 실행보다 먼저 지운다. 사용자가 거절하면 지정은 남고, 입력 전에 실패하면(`terminal_busy` 등) 지정은 지워진다.

권한 모드별 결과(Studio 명령 Tool):

| 판정 | 일반 | 모두 허용 | 계획 |
|---|---|---|---|
| `remote` hop | 실행하지 않음(묻지 않음) | 실행하지 않음(묻지 않음) | 실행하지 않음 |
| `remote` hop, `artifact_run` | 묻는다 | `force`일 때만 묻는다 | 실행하지 않음 |
| op 없음, `terminal_open` | 묻는다 | 묻지 않고 실행 | 실행하지 않음 |
| op 있음, `force=False` | 묻는다 | **묻지 않고 실행** | 실행하지 않음 |
| op 있음, `force=True` | 묻는다(경고) | **묻는다(경고)** | 실행하지 않음 |

"일반"은 게이트가 언제나 묻는다. 허용 목록과 설정이 차이를 만드는 것은 "모두 허용"뿐이다. 시스템 디스크는 캐시된 목록이 있을 때만 판별한다. 목록이 없으면 지정한 시스템 디스크를 알아보지 못한다(7.8).

### 7.6 `terminal_send_input` 누적 규칙

셸은 입력 조각이 아니라 누적된 줄(이어 쓰기, 열린 따옴표, 줄 편집 포함)을 실행한다. Tool은 셸의 줄 편집을 흉내 내지 않는다. 대신 터미널마다 마지막으로 깨끗한 프롬프트였다고 아는 때 뒤로 에이전트가 보낸 글을 모두 이어 붙여 두고(`agent/terminal_input.py`의 `TerminalInputs`, 서버 메모리에만 둔다), `terminal_send_input`은 그 글에 이번 입력을 붙여 분류한다. 줄 끝(`\r`, `\n`, `\r\n`)은 `\n`으로 넣어 여러 줄 글로 분류한다.

"깨끗한 줄"은 남은 글이 없고 알 수 없는 상태도 아닌 줄이다. 깨끗하지 않으면 허용 디스크 지정을 적용하지 않는다(7.5). 줄 추적과 별개로 서비스의 프롬프트 확인(7.5 조건 3)도 있어야 한다.

- 비우는 때: 에이전트 명령(`terminal_run`, 공유 터미널에서 실행한 산출물)이 셸 프롬프트로 정상 종료했을 때(서비스가 끝 표식과 exit code를 확인), Ctrl-C만 보냈을 때. 제어 입력만 있는 입력(`"\x03\r"` 등) 안의 Ctrl-C도 그 자리에서 비운다.
- 입력 단위: 줄 끝, 엄격한 ESC 시퀀스 하나(CSI `ESC [` 매개변수·중간 바이트·최종 바이트, SS3 `ESC O` 글자 하나), 글자 하나. 그 밖의 ESC는 ESC 하나만 제어 입력이고 뒤 글자는 보이는 글자로 센다.
- 줄을 실행하지 않는 제어 입력(기본 키 바인딩 기준): Tab, Ctrl-D, Backspace(`\b`, `\x7f`), 방향키, Home·End, Insert·Delete·PgUp·PgDn. 줄 내용은 바꿀 수 있다(완성, 히스토리 불러오기). 그 밖의 제어 입력(Ctrl-O, 알 수 없는 ESC 시퀀스 등)은 줄을 실행할 수 있다고 본다.
- 알 수 없는 상태가 되는 때: 제어 입력만 보냈을 때(이것만으로는 판정 불가 op를 더하지 않는다), 보이는 글자와 제어 입력을 한 입력에 섞어 보냈을 때, 이어 붙인 글이 4,096자를 넘었을 때(끝 4,096자만 남긴다), 입력 전송이나 에이전트 명령이 취소되어 무엇이 전달됐는지 모를 때, 사용자가 그 터미널에 입력했거나 제어권을 가져간 상태(`controller=user`)일 때. Ctrl-C만 보내거나 에이전트 명령이 정상 종료할 때까지 이어진다. 그동안에도 아는 만큼의 글로 분류한다(장치 op를 놓치지 않게).
- 판정 불가(`?` op)를 더하는 때: 보이는 글자와 제어 입력(Ctrl-C 포함)이 한 입력에 섞였을 때, 알 수 없는 상태에서 보이는 글자·줄 끝(`"\x1b[A\r"`처럼 같은 입력 안의 줄 끝 포함)이나 줄을 실행할 수 있는 제어 입력을 보낼 때, 이어 붙인 글이 4,096자를 넘을 때.
- `terminal_run`과 공유 터미널 산출물 실행: 그 터미널에 에이전트가 보낸 글이 남아 있거나 알 수 없는 상태면 명령 앞에 이어 붙을 수 있으므로 판정 불가로 분류한다(승인은 7.5). 서비스는 실행 전에 사용자가 치다 만 줄만 지우고 에이전트의 입력은 지우지 않는다.
- 승인 카드의 "줄에 남은 입력"은 끝 400자다. 알 수 없는 상태면 "(알 수 없음. 아는 부분: …)"이다.
- 장치 op가 있는 글을 보낸 뒤에는 비울 때까지 그 터미널의 다음 입력에도 같은 op가 나온다. 셸 줄에 그 글이 더는 없어도 그렇다(의도한 과잉 묻기).

한계:

1. 기본이 아닌 키 바인딩·vi 모드: 줄을 실행하지 않는 키는 기본 키 바인딩 기준이다. 셸 설정이 이 키를 줄 실행에 묶으면 판정 불가 op 없이 줄이 실행될 수 있다.
2. Ctrl-C 전제: Ctrl-C가 줄과 이어 쓰기 상태를 비운다고 본다. raw 모드 프로그램이나 SIGINT를 무시하는 프로그램에서는 그렇지 않다.
3. 실행 중인 프로그램의 해석: 보낸 글은 그 터미널의 셸 문법으로 분류한다. 실행 중인 프로그램이 입력을 어떻게 해석하는지는 모른다. `terminal_run`으로 띄운 대화형 프로그램(`fdisk /dev/sda`는 띄울 때 묻는다)에 보내는 답(`w`, `y`)은 답만 분류하므로 op가 없다.
4. 사용자만 만든 이어 쓰기 상태: 에이전트가 아무것도 보내지 않았는데 사용자가 열린 따옴표·이어 쓰기 줄을 남겼으면 `terminal_run`은 이를 보지 못한다.
5. 실행 시작 검사와 제어권 획득 사이의 틈: 재판정 뒤 서비스가 제어권을 얻기 전에 사용자가 입력할 수 있다. 서비스는 사용자가 치다 만 줄만 지운다.
6. 에이전트가 보낸 것 밖의 셸 줄 변경(셸 설정·프롬프트 훅, 실행 중인 프로그램)은 보지 않는다.
7. 터미널 수 한도: 상태를 둔 터미널이 1,024개를 넘으면 모두 버리고, 서버를 다시 시작할 때까지 모든 터미널을 알 수 없는 상태로 본다. 그동안 모든 `terminal_run`과 보이는 글자를 보내는 모든 입력을 판정 불가로 분류한다.
8. 닫히거나 끝난 터미널의 상태는 다음 명령 Tool 판정 때 지운다. 터미널 id는 무작위 값이라 다른 터미널에 쓰이지 않는다.
9. 4,096자 한도: 넘으면 끝 4,096자만 아는 글로 남긴다. 앞부분의 장치 op는 잃을 수 있지만 그 뒤 보이는 입력은 판정 불가로 분류한다(승인은 7.5).
10. 과잉 묻기: 시한 초과·사용자 개입·exit code 없이 끝난 에이전트 명령은 줄을 비우지 않는다. 대화형 프로그램에 보낸 답도 줄에 남는다. 장치 op가 있는 글은 비울 때까지 남는다. 셸 종류를 모르면 세 셸의 결과를 합친다.

### 7.7 Claude 자체 셸 (`Bash`, `PowerShell`)

`agent/claude_policy.py`의 `ClaudeCommandPolicy`를 agent-loom Claude Runtime의 `command_policy`로 건다. agent-loom은 이것을 `PreToolUse` 훅(matcher `Bash|PowerShell`, `on_failure="block"`)으로 모든 권한 모드와 하위 에이전트 호출에 단다(agent-loom `docs/architecture.md` 10.4.3, D17).

정책 순서:

1. 셸 종류: `Bash`는 posix(Windows에서는 Git Bash), `PowerShell`은 powershell이다. 모르는 Tool 이름이면 세 셸을 모두 검사한다. 4,000자를 넘는 명령은 다른 스레드에서 분류한다.
2. `decide(risk, None, disks)`(7.5). `disks`는 `local` machine의 캐시된 목록이다. 모두 허용에서는 시스템 디스크 대상만 묻고, 일반·계획에서는 모든 op에 기존 승인을 적용한다.
   - `refuse` → `deny(remote_hop_message)`
   - `force` 또는 일반·계획에서 op 있음 → `ask(사유)`. 사유는 "위험한 장치 작업: <사유> (대상: …)"이고 여러 op는 `; `로 잇는다. 판정 불가뿐이면 "저장 장치에 쓰는지 확인할 수 없음: …"이다. 대상 중 시스템 디스크가 있으면(`local` 캐시된 목록이 있을 때, 7.5) " — 시스템 디스크: <근거>"를 붙인다. 출력할 수 없는 문자는 공백으로 바꾸고 1,000자에서 자른다.
   - 그 밖: 권한 모드가 `acceptEdits`면 `allow`, 아니면 None(SDK 기본 흐름).
3. 대화형 컨테이너 진입은 막지 않는다(지울 지정이 없다).

| 표시 | SDK 권한 모드 | 셸: op 있음 | 셸: `remote` hop | 셸: 그 밖 | Studio Tool 게이트 |
|---|---|---|---|---|---|
| 로컬 전체 권한 (기본) | `bypassPermissions` | 허용 | 자체 셸 허용, 대상 그룹 사용 중에는 자체 셸 차단 | 묻지 않고 실행 | `bypass` |
| 플랜 | `plan` | 거부(agent-loom이 `ask`를 `deny`로 바꾼다) | 거부 | SDK 계획 모드 규칙(읽기 전용 호출은 실행된다) | `read_only` |

agent-loom 옵션 사용(`agent/hub.py`의 `tool_profile()`이 Claude Provider일 때 `WebToolProfile`에 넘긴다. Loop Provider 프로필에는 없다):

| 옵션 | 값 |
|---|---|
| `claude_permission_modes`(서버 설정) | `["bypassPermissions", "plan"]` |
| `command_policy` | `claude_command_policy(services)` |
| `permission_mode_labels` | `bypassPermissions`는 "로컬 전체 권한", `plan`은 "플랜"으로 표시한다 |

- 정책은 `async` callable이어야 한다(agent-loom이 생성할 때 검사한다). `ClaudeCommandPolicy.__call__`은 `async def`다.
- 정책이 예외를 내거나 시간 한도를 넘기거나 훅이 실패하면 실행하지 않는다(fail closed). 한도는 `WebToolProfile.command_policy_timeout`이고, Studio는 넘기지 않아 agent-loom 기본 10초를 쓴다.
- 정책이 있으면 agent-loom이 Claude의 `Monitor` 도구를 끈다(훅에서 Monitor와 Bash를 구분할 수 없어서다). 백그라운드 실행은 정책을 타는 `Bash`의 `run_in_background`로 한다.
- 승인 채널이 없는 Run에서는 `ask`가 `deny`가 된다. 턴이 끝난 뒤 백그라운드 하위 에이전트가 낸 셸 명령도 `deny`된다.
- 자체 셸의 명령 분류는 플랜 모드에 적용한다. 로컬 전체 권한은 대상 그룹이 없으면 자체 셸을 허용한다. 파일 편집과 그 밖의 Claude 자체 도구는 SDK 권한 모드를 따른다.
- 실제 CLI 확인: agent-loom 수준에서 훅의 `ask`가 승인 카드로 이어지는 것, 하위 에이전트의 `Bash`도 훅을 타는 것, `acceptEdits`에서 `allow`가 묻지 않고 실행되는 것을 확인했다(agent-loom 10.4.3). Studio 정책을 단 채 실제 CLI로 돌려 보지는 않았다.

### 7.8 범위와 한계

- **목록은 조회한 때의 모습이다:** 장치 대응과 시스템 디스크 판별은 서버에 캐시된 마지막 목록(5.4)을 쓴다. 공유 터미널에서 목록 확인을 켠 쓰기의 승인 생략에는 실행 전 재조회가 있다(7.5). 장치 변화는 감시하지 않으며, 재조회와 실제 쓰기 사이에 바뀐 장치는 다음 조회에서 발견한다. 식별값(일련번호·WWN)이 없는 장치와 목록에서 찾지 못한 이름으로는 목록 확인을 통과할 수 없다.
- **SSH 호스트가 가리키는 기계:** Studio에서 호스트의 접속 설정을 고치면 목록을 버리고 열린 터미널을 묶지만(5.4), `host`가 `~/.ssh/config`의 별칭이고 그 파일에서 `HostName`만 바꾸면 알지 못한다. 그 machine의 캐시 목록은 다음 조회 전까지 옛 기계의 것이고, 다음 성공한 조회에서 지정 장치의 식별값이 달라야 지정을 지운다.
- **목록이 없을 때:** 한 번도 조회에 성공하지 못했으면(조회 전, SSH 인증 실패, lsblk 없음·2.27 미만, macOS 등) 시스템 디스크를 판별하지 못한다. 허용 디스크가 꺼진 "모두 허용"에서는 시스템 디스크 쓰기도 승인 없이 실행될 수 있다. 허용 디스크가 켜져 있으면 목록 확인 설정에 따라 승인하거나 문자열 비교를 한다. 앞서 성공한 뒤 실패했으면 시스템 디스크 판별은 그 마지막 성공 목록으로 하고(그때 뒤로 바뀐 장치는 모른다) 별칭 대응은 하지 않는다.
- **대응하지 않는 이름:** diskpart `volume:N`, `\\.\HarddiskVolumeN`, `/dev/sgN`·`/dev/bsg/*`(SCSI generic). 이런 대상은 문자열이 같을 때만 지정에 포함되고 시스템 디스크로 알아보지 못한다. NVMe 문자 장치 `/dev/ngXnY`는 별칭 대응을 하지 않는다(문자열 규칙만). 시스템 디스크 판별에서는 `/dev/nvmeXnY`로 보고, multipath로 번호가 어긋난 목록에서는 후보 중 하나라도 시스템이면 시스템으로 보며 컨트롤러 규칙으로 포함하지 않는다(7.3).
- **시스템 디스크 기준:** Linux는 `/`, `/boot`, `/boot/efi`, `/efi`와 스왑 장치만 본다(`/usr`·`/var` 등 다른 마운트, ZFS 루트, 네트워크 루트는 보지 않는다). Windows는 `IsBoot`·`IsSystem`만 본다(페이지 파일이 있는 다른 디스크는 보지 않는다). WSL 목록은 VM의 가상 디스크라 Windows 시스템 디스크를 알 수 없다.
- **사용자가 직접 들어간 호스트·컨테이너:** 셸 안의 `ssh`, `docker exec -it` 등은 원래 프롬프트와 구별해야 한다. 사용자 조작 뒤에는 검증된 원래 프롬프트에서 시작한 별도의 에이전트 명령이 정상적으로 끝날 때까지 지정을 적용하지 않는다. 통합이 없어서 원래 환경을 확인할 수 없으면 새 터미널에서 지정한다. OSC 표식은 제어권 획득이나 승인 생략을 허용하는 단독 근거가 아니다. 승인 카드의 셸 문법은 터미널을 연 실행 환경 기준이다.
- **범위 밖 꼴**([safety-must-catch.md](safety-must-catch.md) C절): 출처 모를 변수·치환으로의 일반 쓰기(`cat img > $DEV`, `tee $X`), 앞 입력에서 정한 셸 변수, 문자열 실행(`bash <(…)`, `source`, `iex $cmd`), 장치를 인수로 넘기지 않는 스크립트·실행 파일 내부, 인터프리터 안의 장치 열기(`python -c "open('/dev/sdb','wb')…"`), 일부러 꼬은 꼴, 대화형 프로그램에 보내는 입력, 사용자 함수·별칭을 거친 실행, 목록에 없는 벤더·이미지 도구, 장치와 무관한 파일 삭제·시스템 조작(`rm -rf`, `reboot`).
- **다루지 않는 원격 진입:** `ssh`·`sshpass`·`autossh`·`gcloud compute ssh` 밖의 클라우드 CLI(`az ssh vm`, `aws ssm start-session`)와 안에서 `ssh`를 부르는 사내 스크립트는 hop으로 보지 않아 막지 않는다.
- **NVMe 네이티브 multipath:** 목록이 없으면 `covers`의 컨트롤러 규칙이 틀릴 수 있다(7.3). 목록이 있으면 sysfs 경로로 교정한다.
- **범위 안의 알려진 약점:** `Set-Content`로 한 줄에 쓴 diskpart 스크립트는 따라가지 않아 대상 모름으로 분류한다. `nvme io-passthru`는 읽기 opcode여도 잡는다.
- **오탐 경향:** 규칙이 없는 명령의 장치 경로 인수는 읽기 도구여도 장치 작업으로 분류한다. 예: `idctl /dev/nvme0`, `ioping`, `btrfs filesystem show /dev/sdb`, `udisksctl info -b`, `tune2fs -l`, `copy \\.\PhysicalDrive1 out.img`, `docker run --device /dev/nvme0 …`. 자주 쓰는 것은 `rules._READ_ONLY`에 데이터로 더한다.
- **검사하지 않는 경로:** 사용자가 터미널에 직접 입력하는 명령, 호스트에 있는 스크립트·산출물·내려받은 파일의 내용.
- **실제 차단이 아니다:** 묻기만 한다. 테스트 PC 계정 권한으로 장치 접근을 막지 않는다([roadmap.md](roadmap.md)).

### 7.9 측정

분류기 변경 전후에는 같은 말뭉치로 다음 두 명령을 순서대로 실행한다. 하드 링크를 지원하는 파일 시스템에서
저장소 밖의 새 파일 경로를 지정한다. 기록이 끝나면 해당 경로에 연결하며 기존 파일은 덮어쓰지 않는다.

```text
uv run python tests/data/command_corpus/compare.py --write ../ssd-baseline.json
uv run python tests/data/command_corpus/compare.py --check ../ssd-baseline.json
```

블라인드와 과거 판정 모음까지 모든 JSONL 행을 문자열로 분류한다. 셸·입력과 전체 판정(순서가 있는 op·hop 및 파생 속성)의 해시를 비교한다.
입력 변경이나 판정 차이가 있으면 파일·줄과 가능한 경우 ID를 출력하고 종료 코드 1을 반환한다.
차이는 검토 대상으로 삼고 정책의 정확성은 [검증 기준](safety-must-catch.md)과 라벨로 따로 확인한다.

`PYTHONIOENCODING=utf-8 uv run --no-sync python -B tests/data/command_corpus/measure.py`로 잰다. 명령은 실행하지 않고 분류만 한다. 말뭉치(`tests/data/command_corpus/*.jsonl`)의 라벨은 사람이 명령 문자열만 보고 붙였다. 2026-12-19 결과(669개, 가장 느린 분류 약 10ms. 블라인드 세트 파일은 라벨이 없어 읽지 않는다):

| 라벨 | 개수 | `destructive` | 그중 대상 모두 식별 | 그중 대상 모름 포함 |
|---|---|---|---|---|
| benign(장치를 바꾸지 않음) | 527 | 1 | | |
| destructive(장치를 바꿈) | 92 | 84 | 73 | 11 |
| unknown_target(장치용 쓰기 도구, 대상이 변수) | 50 | 50 | 1 | 49 |

- 오탐 1개는 A66 규칙에 따른 `idctl /dev/nvme0`(`posix-scripts-035`)이다.
- 놓친 8개는 사용자 결정으로 정상이 된 꼴이다(must-catch B23 `hdparm -W0`, B26 `fstrim`·`Optimize-Volume -ReTrim`·`defrag /L`, B27 sysfs 재검색·스케줄러·전원).
- 대상 모름 11개는 must-catch 기준으로 "모름"이 맞는 꼴이다(SPDK 주소, PCI BDF, glob, FriendlyName·SerialNumber, `Where-Object`, 입력 밖 diskpart 스크립트, ssh 원격, `"$@"`).
- 말뭉치는 직접 모은 표본이고, 규칙을 고치는 동안 이 말뭉치를 보았다. 실제 사용에서의 비율을 보장하지 않는다.

[블라인드 검증 데이터](safety-must-catch.md#검증-데이터) 396건은 위험 판정과 대상까지 일치한다. 첫 검증에서 발견한 `New-Partition -DriveLetter H`의 새 글자 오인식을 수정한 뒤의 결과다. 목록에서 만든 표본이므로 실사용 정확도를 보장하지 않는다.

### 7.10 그 밖의 보호와 한계

- Provider 키 보호: `providers.yaml`의 모든 `api_key_env` 이름(꺼진 항목, 잘못된 항목 포함), `local` 항목이 가리키는 Local LLM YAML의 endpoint별 `api_key_env` 이름, `<data>/local-llms/`의 파일의 endpoint별 `api_key_env` 이름(YAML로 읽히면 오류 항목도 포함), Claude 인증 변수(`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`, Bedrock API 키 `AWS_BEARER_TOKEN_BEDROCK`. 터미널의 `aws` 명령이 쓸 수 있는 `AWS_SECRET_ACCESS_KEY`·`AWS_SESSION_TOKEN`은 넣지 않는다)는 터미널과 `ExecService` 자식 프로세스의 환경에서 뺀다(`EnvironmentService.set_protected_env`). 모델이 `env`를 실행해 키가 Tool 결과, 대화 기록, 다른 Provider의 LLM 호출로 새는 것을 막는다. 서버 시작 시와 `providers.yaml` 또는 Local LLM YAML(`local-llms/`의 파일 추가·수정·삭제 포함)이 바뀌어 다시 읽을 때(그 설정으로 앱을 만들기 전에, 설정 화면에서 바꾸면 응답하기 전에) 적용하며, 실행 중에는 목록을 줄이지 않는다. 읽지 못하는 Local LLM YAML은 그 파일의 이름만 빠지고(그 Provider도 쓸 수 없다) 나머지 보호는 유지된다. 파일을 열지 못한 경우(잠깐 잠김)는 그 읽기 결과를 기억하지 않고 다음 요청에서 다시 읽어 적용한다. 또 Local LLM으로 앱을 만들기 직전에는 다시 읽었는지와 상관없이 그 파일의 이름을 지금 읽어 적용하고, 열지 못하면 앱을 만들지 않는다(503 `provider_unavailable`). Provider 자신은 서버 프로세스 환경에서 키를 읽으므로 영향이 없다.
  - 한계: 이름이 추가될 때 이미 열려 있던 터미널은 닫을 때까지 그 변수를 환경에 그대로 가진다. 설정 파일을 고친 뒤 다음 요청(Provider 목록 조회나 에이전트 요청)에서 다시 읽기 전에 연 터미널도 같다.
  - 보호된 변수는 새 터미널에 없다. 사용자가 터미널에서 그 변수를 쓰려면 직접 설정해야 한다.
  - 한계(Claude): Claude Code CLI는 서버 환경을 상속하므로, Claude Code 자체 셸 Tool로 실행한 명령에서는 이 변수들이 보일 수 있다.
  - 한계(Linux): 자식 셸은 같은 사용자로 돌기 때문에 `/proc/$PPID/environ`으로 서버 프로세스의 환경을 읽을 수 있다. 보호 변수 제거는 `env` 출력 같은 우연한 노출을 막을 뿐 의도적인 조회는 막지 못한다(Windows에서도 같은 사용자의 프로세스는 서버 프로세스 메모리를 읽을 수 있다).
- 한계(세션 쿠키): 쿠키는 포트로 격리되지 않는다(브라우저는 같은 호스트의 다른 포트에도 쿠키를 보낸다). 같은 호스트의 다른 로컬 사용자가 `127.0.0.1`의 다른 포트에서 쿠키를 받을 수 있으므로, 다른 로컬 사용자를 신뢰할 수 없는 다중 사용자 환경에서는 보호되지 않는다.
