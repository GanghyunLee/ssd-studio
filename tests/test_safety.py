"""명령 분류기(`ssd_studio.safety`) 시험. 명령은 실행하지 않는다(문자열만 분류한다).

- `DESTRUCTIVE`·`NORMAL`: 개편 전(HEAD) 분류기의 고정 사례. 절 이름은 HEAD의 것이다. HEAD에서
  파괴적이던 것 중 범위 밖(출처 모를 변수로의 일반 쓰기, 문자열 실행 등)은 `OUT_OF_SCOPE`에 대표만
  남겼고, 사용자 결정으로 묻지 않게 된 것은 `NORMAL` 끝에 적었다.
- `MUST_CATCH`: 승인된 "반드시 잡을 사례" 목록(A·B 행)의 대표 꼴과 기대 대상.
"""

from __future__ import annotations

import base64
import time

import pytest

from ssd_studio.models import ShellFamily
from ssd_studio.safety import CommandRisk, DeviceOp, Hop, classify_command
from ssd_studio.safety import commands as commands_module
from ssd_studio.safety.commands import MAX_COMMAND_CHARS
from ssd_studio.safety.risk import undecidable

UNKNOWN = "?"
PD1 = "\\\\.\\PhysicalDrive1"


def _encoded(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


DESTRUCTIVE: list[tuple[str, ShellFamily]] = [
    # nvme-cli
    ("nvme format /dev/nvme0n1", "posix"),
    ("sudo nvme format /dev/nvme0n1 --ses=1", "posix"),
    ("nvme sanitize /dev/nvme0 -a 2", "posix"),
    ("nvme write /dev/nvme0n1 -s 0 -c 1 -z 512 -d data.bin", "posix"),
    ("nvme write-zeroes /dev/nvme0n1 -s 0 -c 7", "posix"),
    ("nvme dsm /dev/nvme0n1 --ad -s 0 -b 1", "posix"),
    ("nvme fw-download /dev/nvme0 --fw=fw.bin", "posix"),
    ("nvme fw-commit /dev/nvme0 -s 1 -a 1", "posix"),
    ("nvme delete-ns /dev/nvme0 -n 1", "posix"),
    ("nvme admin-passthru /dev/nvme0 --opcode=0x80", "posix"),
    ("nvme security-send /dev/nvme0 -p 1", "posix"),
    ("nvme zns reset-zone /dev/nvme0n1 -a", "posix"),
    ("NVME FORMAT /dev/nvme0n1", "posix"),
    # 블록 쓰기·삭제
    ("dd if=/dev/zero of=/dev/sda bs=1M", "posix"),
    ("dd if=image.bin of=/dev/nvme0n1 oflag=direct", "posix"),
    ("echo hi > /dev/sdb", "posix"),
    ("cat image.bin >/dev/nvme0n1", "posix"),
    ("echo x | sudo tee /dev/sda", "posix"),
    ("cp disk.img /dev/sdb", "posix"),
    ("shred -n 1 /dev/sdb", "posix"),
    ("wipefs -a /dev/sdb", "posix"),
    ("blkdiscard /dev/nvme0n1", "posix"),
    ("badblocks -wsv /dev/sdb", "posix"),
    ("hdparm --user-master u --security-erase p /dev/sdb", "posix"),
    ("hdparm --trim-sector-ranges 0:1 /dev/sda", "posix"),
    ("sg_format --format /dev/sg1", "posix"),
    # 파티션·파일 시스템
    ("fdisk /dev/sdb", "posix"),
    ("sfdisk /dev/sdb < layout.txt", "posix"),
    ("sfdisk --delete /dev/sdb 1", "posix"),
    ("sgdisk --zap-all /dev/sdb", "posix"),
    ("sgdisk -Z /dev/sdb", "posix"),
    ("parted /dev/sdb mklabel gpt", "posix"),
    ("parted /dev/sdb", "posix"),
    ("mkfs.ext4 /dev/sdb1", "posix"),
    ("mkfs -t xfs /dev/sdc", "posix"),
    ("mke2fs /dev/sdb1", "posix"),
    ("mkswap /dev/sdb2", "posix"),
    ("cryptsetup luksFormat /dev/sdb", "posix"),
    ("zpool create tank /dev/sdb", "posix"),
    ("mdadm --create /dev/md0 --level=1 --raid-devices=2 /dev/sdb /dev/sdc", "posix"),
    ("mdadm --zero-superblock /dev/sdb", "posix"),
    ("fwupdmgr update", "posix"),
    (("sedutil-cli --yesIreallywanttoERASEALLmydatausingthePSID PSID /dev/nvme0"), "posix"),
    # 연결·래퍼
    ("ls && nvme format /dev/nvme0n1", "posix"),
    ("cd /tmp; wipefs -a /dev/sdb", "posix"),
    ('bash -c "nvme format /dev/nvme0n1"', "posix"),
    ("ssh lab 'sudo nvme format /dev/nvme0n1'", "posix"),
    ("wsl -d Ubuntu -- sudo blkdiscard /dev/sdb", "posix"),
    ("echo /dev/sdb | xargs wipefs -a", "posix"),
    ("docker exec c nvme format /dev/nvme0n1", "posix"),
    ('echo "nvme format /dev/nvme0n1" | sh', "posix"),
    ("x=$(nvme format /dev/nvme0n1)", "posix"),
    # Windows
    ("dd if=x of=\\\\.\\PhysicalDrive1", "posix"),
    ("Format-Volume -DriveLetter E", "powershell"),
    ("Get-Disk 1 | Clear-Disk -RemoveData -Confirm:$false", "powershell"),
    ("Initialize-Disk -Number 2 -PartitionStyle GPT", "powershell"),
    ("Remove-Partition -DiskNumber 1 -PartitionNumber 2", "powershell"),
    ("New-Partition -DiskNumber 1 -UseMaximumSize", "powershell"),
    (("Update-StorageFirmware -FriendlyName X -ImagePath fw.bin -SlotNumber 1"), "powershell"),
    (
        (
            "powershell -NoProfile -EncodedCommand "
            "QwBsAGUAYQByAC0ARABpAHMAawAgAC0ATgB1AG0AYgBlAHIAIAAxAA=="
        ),
        "powershell",
    ),
    ("format E: /FS:NTFS /Q /Y", "cmd"),
    ("diskpart /s wipe.txt", "cmd"),
    ("type script.txt | diskpart", "cmd"),
    ('cmd /c "diskpart /s x.txt"', "cmd"),
    # 변수 대상(값을 알 수 없으므로 장치일 수 있다)
    ("DEV=/dev/nvme0n1; dd if=fw.img of=$DEV", "posix"),
    ('dd if=fw.img of="${DEV}" bs=1M', "posix"),
    ("shred $DEV", "posix"),
    ("shred -n 3 -z ${DISK}p1", "posix"),
    ("ddrescue -f /dev/sda $DST map.log", "posix"),
    ("ddrescue -f -b 4096 /dev/sda /dev/sdb map.log", "posix"),
    ("dd if=x of=/dev/$DISK", "posix"),
    ("$d='\\\\.\\PhysicalDrive1'; Get-Content img -Raw > $d", "powershell"),
    ("dd if=x of=\\\\.\\PhysicalDrive$n", "posix"),
    # fio
    ("fio --name=t --filename=/dev/nvme0n1 --rw=randwrite", "posix"),
    ("fio --name=t --filename=/dev/nvme0n1 --rw write", "posix"),
    ("fio --name=t --filename=/dev/sda:/dev/sdb --readwrite=randrw:8", "posix"),
    ("fio --name=t --filename=$DEV --rw=trim", "posix"),
    ("fio --name=t --filename=\\\\.\\PhysicalDrive1 --rw=write", "posix"),
    ("fio nvme-write.fio", "posix"),
    ("sudo fio --output=out.json jobs/precondition.fio", "posix"),
    # nvme-cli 내장·플러그인
    ("nvme write-uncor /dev/nvme0n1 -s 0 -c 1", "posix"),
    ("nvme sanitize-ns /dev/nvme0n1 -a 2", "posix"),
    ("nvme set-feature /dev/nvme0 -f 6 -v 0", "posix"),
    ("nvme set-property /dev/nvme0 -O 0x14 -V 0", "posix"),
    ("nvme resv-register /dev/nvme0n1 -n 1 --nrkey=0x1", "posix"),
    ("nvme detach-ns /dev/nvme0 -n 1 -c 0", "posix"),
    ("nvme subsystem-reset /dev/nvme0", "posix"),
    ("nvme lockdown /dev/nvme0 --ofi=0x80", "posix"),
    ("nvme virt-mgmt /dev/nvme0 -c 1 -r 0 -a 8", "posix"),
    ("nvme zns zone-mgmt-send /dev/nvme0n1 -s 0 -z 0x4", "posix"),
    ("nvme zns zone-append /dev/nvme0n1 -s 0 -z 4096 -d data", "posix"),
    ("nvme zns open-zone /dev/nvme0n1 -a", "posix"),
    ("nvme sed revert /dev/nvme0", "posix"),
    ("nvme sed lock /dev/nvme0", "posix"),
    ("nvme ns delete /dev/nvme0 -n 1", "posix"),
    ("nvme fw download /dev/nvme0 --fw=fw.bin", "posix"),
    ("nvme rpmb write-data /dev/nvme0", "posix"),
    ("nvme feat power-mgmt /dev/nvme0 -v 2", "posix"),
    ("nvme ocp set-telemetry-profile /dev/nvme0 -t 1", "posix"),
    ("nvme ocp clear-fw-activate-history /dev/nvme0", "posix"),
    ("nvme wdc namespace-resize /dev/nvme0 -n 1 -o 0x1", "posix"),
    ("nvme solidigm clear-pcie-correctable-errors /dev/nvme0", "posix"),
    # sg3_utils, hdparm
    ("sg_raw /dev/sg1 2a 00 00 00 00 00 00 00 01 00 -s 512 -i data", "posix"),
    ("sg_write_same --lba=0 --num=8 /dev/sg1", "posix"),
    ("sg_unmap --lba=0 --num=8 /dev/sg1", "posix"),
    ("sg_dd if=/dev/zero of=/dev/sg1 bs=512", "posix"),
    ("sg_persist --out --register --param-sark=0x1 /dev/sg1", "posix"),
    ("hdparm --security-erase-enhanced p /dev/sdb", "posix"),
    ("hdparm --set-sector-size 4096 --please-destroy-my-drive /dev/sdb", "posix"),
    ("hdparm --dco-freeze /dev/sdb", "posix"),
    ("hdparm -Np123456789 /dev/sdb", "posix"),
    ("hdparm -N p123456789 /dev/sdb", "posix"),
    ("hdparm -s1 /dev/sdb", "posix"),
    ("hdparm -w /dev/sdb", "posix"),
    ("badblocks -b 4096 -w /dev/sdb", "posix"),
    # fio: 모든 rw 값을 본다(작업이 여럿, 변수 rw, 한 대시, 공백 구분)
    (("fio --filename=/dev/nvme0n1 --name=pre --rw=write --name=rd --rw=randread"), "posix"),
    (("for rw in read randwrite; do fio --rw=$rw --filename=/dev/nvme0n1; done"), "posix"),
    ("fio --rw=$RW --filename=$DEV", "posix"),
    ("fio -rw=write -filename=/dev/nvme0n1 -name=x", "posix"),
    ("fio --readwrite=write --filename=/dev/nvme0n1", "posix"),
    ("fio --rw randwrite --filename /dev/nvme0n1", "posix"),
    ("fio --rw=trimwrite --filename=/dev/sda", "posix"),
    ("pipx run fio --rw=write --filename=/dev/sda", "posix"),
    ("apt install fio && fio job.fio", "posix"),
    # sysfs·sysrq 쓰기
    ("echo 1 > /sys/class/nvme/nvme0/reset_controller", "posix"),
    ("echo 1 > /sys/block/sdb/device/delete", "posix"),
    ("echo 1 > /sys/bus/pci/devices/0000:01:00.0/remove", "posix"),
    ("echo 1 > /sys/bus/pci/devices/0000:01:00.0/reset", "posix"),
    ("echo 1 | sudo tee /sys/bus/pci/devices/0000:01:00.0/remove", "posix"),
    ("echo b > /proc/sysrq-trigger", "posix"),
    # 존·SED·Windows 저장소 cmdlet
    ("blkzone reset /dev/nvme0n2", "posix"),
    ("blkzone finish /dev/nvme0n2", "posix"),
    ("blkzone open /dev/nvme0n2", "posix"),
    ("blkzone close /dev/nvme0n2", "posix"),
    ("sedutil-cli --initialSetup pw /dev/nvme0", "posix"),
    ("sedutil-cli --revertTPer pw /dev/nvme0", "posix"),
    ("sedutil-cli --revertNoErase pw /dev/nvme0", "posix"),
    ("sedutil-cli --setLockingRange 0 LK pw /dev/nvme0", "posix"),
    ("Set-Disk -Number 1 -IsOffline $true", "powershell"),
    ("Set-Partition -DriveLetter E -NewDriveLetter F", "powershell"),
    ("Resize-Partition -DriveLetter E -Size 10GB", "powershell"),
    ("Reset-PhysicalDisk -FriendlyName X", "powershell"),
    # 오탐 예외가 실제 쓰기를 놓치지 않는다
    ("nvme format --help > /dev/sda", "posix"),
    ("hdparm --help --security-erase p /dev/sdb", "posix"),
    ("Clear-Disk --help", "powershell"),
    # 줄 이어쓰기로 나뉜 명령(posix `\`, PowerShell 백틱, cmd `^`, CRLF)
    ("dd if=/dev/zero \\\n   of=/dev/nvme0n1 bs=1M", "posix"),
    ("shred -n1 \\\n /dev/sda", "posix"),
    ("sgdisk \\\n --zap-all /dev/sda", "posix"),
    ("hdparm \\\n --security-erase p /dev/sdb", "posix"),
    ("dd if=/dev/zero \\\r\n of=/dev/sda", "posix"),
    ("wipe\\\nfs -a /dev/sda", "posix"),
    ("dd if=img `\n of=\\\\.\\PhysicalDrive1", "powershell"),
    ("format ^\r\n E: /FS:NTFS /Q /Y", "cmd"),
    # 쓰기 대상이 명령 치환·자리표시자(값을 알 수 없으므로 변수와 같다)
    ("dd if=/dev/zero of=$(readlink -f /dev/disk/by-id/nvme-X) bs=1M", "posix"),
    ("dd if=/dev/zero of=`cat target` bs=1M", "posix"),
    ("ls /dev/sd? | xargs -I{} dd if=/dev/zero of={} bs=1M", "posix"),
    ("find /dev -name 'nvme*n1' -exec shred {} \\;", "posix"),
    ("echo $(nvme format /dev/nvme0n1)", "posix"),
    ("dd if=$(cat src) of=/dev/sda", "posix"),
    ("ddrescue -f /dev/sda $(cat dst) map.log", "posix"),
    ("fio --rw=write --filename=$(cat dev)", "posix"),
    ("dd if=x of=${DEV:-/dev/sda}", "posix"),
    ("dd if=x of=\\\\.\\PhysicalDrive$(n)", "posix"),
    ("dd if=x of=\\\\.\\Volume{1234-5678}", "posix"),
    ("ls /dev/sd? | xargs shred -n1", "posix"),
    ("ls /dev/sd? | xargs -I % dd if=/dev/zero of=%", "posix"),
    ("ls /dev/sd? | xargs -d '\\n' -P 4 -I % dd if=/dev/zero of=%", "posix"),
    ("ls /dev/sd? | parallel dd if=/dev/zero of={.}", "posix"),
    # `--` 뒤나 옵션 값 자리의 --help는 도움말이 아니다
    ("wipefs -a /dev/sda -- --help", "posix"),
    ("wipefs -a -t --help /dev/sda", "posix"),
    # 래퍼를 거쳐 셸로 파이프
    ('echo "nvme format /dev/nvme0n1" | ssh lab bash', "posix"),
    ('echo "nvme format /dev/nvme0n1" | wsl bash', "posix"),
    ('echo "nvme format /dev/nvme0n1" | docker exec -i c sh', "posix"),
    ('echo "nvme format /dev/nvme0n1" | sudo bash', "posix"),
    ('echo "nvme format /dev/nvme0n1" | sudo -u root bash', "posix"),
    ('echo "nvme format /dev/nvme0n1" | sudo -s', "posix"),
    ('echo "nvme format /dev/nvme0n1" | ssh lab', "posix"),
    # /dev·/sys로 이동한 뒤의 상대 경로 대상
    ("cd /dev && dd if=x of=sda", "posix"),
    ("cd /dev; echo x > nvme0n1", "posix"),
    ("cd /sys/block/sdb/device && echo 1 > delete", "posix"),
    ("cd /dev/disk/by-id/usb-Foo\\x20Bar && dd if=x of=sda", "posix"),
    # 치환 안에 괄호가 있어도 대상이 사라지지 않는다. 중첩 한도를 넘으면 판정 불가
    ("shred $(jq -r '.d[] | select(.t==\"nvme\") | .path' x.json)", "posix"),
    ("shred $( (echo /dev/sda) )", "posix"),
    ("dd if=$(ls -1 | head -n $((1+0))) of=/dev/sda", "posix"),
    (
        (
            "shred $($($($($($($($($($($($($($($($($($($($($($($($($($($("
            "$($($($($($($($($($($($($(echo /dev/sda)))))))))))))))))))))"
            ")))))))))))))))))))"
        ),
        "posix",
    ),
    # 다른 셸의 이어쓰기 문자로 끝나는 줄이 섞여도 그 셸의 이어쓰기는 합친다
    ("DEV=`ls /dev/nvme0n1`\nnvme \\\n  format $DEV", "posix"),
    ("x=`cat f`\ndd if=/dev/zero \\\n of=/dev/sda", "posix"),
    ("grep foo^\nnvme \\\n format /dev/nvme0n1", "posix"),
    ("ls C:\\\ndd if=x `\nof=\\\\.\\PhysicalDrive0", "powershell"),
    ("Get-ChildItem D:\\\nsg_dd if=x `\n of=/dev/sda", "powershell"),
    ("dir C:\\\ndd if=x ^\nof=\\\\.\\PhysicalDrive0", "cmd"),
    # xargs: `-I` 문자열은 래퍼 명령 문자열 안에서도 바꾸고, `-I`가 없으면 항상 끝에 덧붙인다
    ("echo /dev/sda | xargs -I % sh -c 'shred %'", "posix"),
    ("echo /dev/sda | xargs -I DEV sh -c 'dd if=/dev/zero of=DEV'", "posix"),
    ("echo /dev/sda | xargs shred -n1 /tmp/$(hostname).bin", "posix"),
    ("echo /dev/sda | xargs shred /tmp/{a,b}", "posix"),
    # 도구 이름에 붙은 빈 치환
    ("wipefs$() -a /dev/sda", "posix"),
    ("wipefs`` -a /dev/sda", "posix"),
    ("blkdiscard$(true) /dev/sda", "posix"),
    # 치환·프로세스 치환의 결과를 명령으로 실행, 괄호·중괄호 안의 셸로 파이프
    ("echo nvme format /dev/nvme0n1 | { sh; }", "posix"),
    ("echo nvme format /dev/nvme0n1 | (sh)", "posix"),
    # 리디렉션 대상 자체는 계속 판정한다
    ("fio --name=r --filename=/dev/nvme0n1 --rw=read > /dev/sda", "posix"),
    # cp 출력 자리를 리디렉션·주석·-exec 종결자가 차지하지 않는다
    ("cp image.img /dev/sdb 2>/dev/null", "posix"),
    ("cp image.img /dev/sdb > /dev/null", "posix"),
    ("sudo cp image.img /dev/sdb >/dev/null 2>&1", "posix"),
    ("cp image.img /dev/sdb 2>&1 | tee cp.log", "posix"),
    ("cp --sparse=never image.img /dev/nvme0n1 2>>err.log", "posix"),
    ("cp image.img /dev/sdb # write image", "posix"),
    ("find . -name 'fw*.img' -exec cp {} /dev/sdb \\;", "posix"),
    ("cp image.img \\\\.\\PhysicalDrive1 2>$null", "powershell"),
    # 명령 위치의 Windows format은 변수 드라이브도 포맷이다
    ("for %d in (E F) do format %d: /Q /Y", "cmd"),
    ("for %%d in (E F G) do format %%d: /FS:NTFS /Q /Y", "cmd"),
    ("format %DRIVE%: /q /y", "cmd"),
    ("format %1 /q /y", "cmd"),
    ("format $drive /q /y", "powershell"),
    ("format ${drive}: /q /y", "powershell"),
    ('format "$($d):" /q', "powershell"),
    ('cmd /c "format $drive /q /y"', "powershell"),
    # NT 장치 이름 공간
    ("dd if=x.img of=\\\\?\\Device\\Harddisk1\\Partition0", "posix"),
    ("dd if=x.img of=\\\\?\\Device\\Harddisk1\\DR1", "posix"),
    ("dd if=x.img of=\\\\?\\GLOBALROOT\\Device\\Harddisk1\\Partition0", "posix"),
    # 리디렉션을 뺀 토큰은 도구 규칙에만 쓴다(재검사·치환 실행 판정은 원래 토큰)
    ('bash <<< "nvme format /dev/nvme0n1"', "posix"),
    ('tee ">" /dev/sda', "posix"),
    ("cp img \\\\.\\PhysicalDrive1>log", "powershell"),
    # 앞 세그먼트의 짝 없는 따옴표(here-document 본문, 따옴표 밖 `\'`)가 리디렉션을 가리지 않는다
    ("echo it\\'s; cp img /dev/sdb 2>/dev/null", "posix"),
    ("echo 'it''s' > /dev/sda", "posix"),
]

NORMAL: list[tuple[str, ShellFamily]] = [
    ("", "posix"),
    ("nvme list", "posix"),
    ("nvme smart-log /dev/nvme0", "posix"),
    ("nvme id-ctrl /dev/nvme0 -H", "posix"),
    ("nvme id-ns /dev/nvme0n1", "posix"),
    ("sudo nvme get-log /dev/nvme0 --log-id=2 --log-len=512", "posix"),
    ("nvme fw-log /dev/nvme0", "posix"),
    ("nvme error-log /dev/nvme0", "posix"),
    ('echo "nvme format"', "posix"),
    ("echo 'mkfs.ext4 /dev/sdb'", "posix"),
    ('grep -r "mkfs" .', "posix"),
    ("man nvme-format", "posix"),
    ("ls /dev/nvme*", "posix"),
    ("cat /dev/nvme0n1 > /dev/null", "posix"),
    ("ls 2>/dev/null", "posix"),
    ("dd if=/dev/nvme0n1 of=disk.img bs=1M count=10", "posix"),
    ("dd if=/dev/zero of=/tmp/test.bin bs=1M count=1", "posix"),
    ("fdisk -l /dev/sdb", "posix"),
    ("sfdisk --dump /dev/sdb", "posix"),
    ("sfdisk -l", "posix"),
    ("sgdisk -p /dev/sdb", "posix"),
    ("sgdisk -P --zap-all /dev/sdb", "posix"),
    ("parted -l", "posix"),
    ("parted /dev/sdb print", "posix"),
    ("wipefs -n -a /dev/sdb", "posix"),
    ("badblocks -sv /dev/sdb", "posix"),
    ("hdparm -I /dev/sda", "posix"),
    ("smartctl -a /dev/nvme0", "posix"),
    ("lsblk -o NAME,SIZE", "posix"),
    ("cryptsetup luksDump /dev/sdb", "posix"),
    ("zpool status", "posix"),
    ("mdadm --detail /dev/md0", "posix"),
    ("fwupdmgr get-devices", "posix"),
    ("git status && python -m pytest", "posix"),
    ("echo done > log.txt", "posix"),
    ("Get-PhysicalDisk | Format-Table", "powershell"),
    ("Get-Volume -DriveLetter C", "powershell"),
    ('Write-Output "Format-Volume"', "powershell"),
    ("dir C:\\", "cmd"),
    ("echo format E:", "cmd"),
    # 읽기 전용 nvme-cli
    ("nvme get-feature /dev/nvme0 -f 6", "posix"),
    ("nvme get-log /dev/nvme0 --log-id=0xc0 --log-len=512", "posix"),
    ("nvme device-self-test /dev/nvme0 -s 1", "posix"),
    ("nvme self-test-log /dev/nvme0", "posix"),
    ("nvme sanitize-log /dev/nvme0", "posix"),
    ("nvme resv-report /dev/nvme0n1", "posix"),
    ("nvme security-recv /dev/nvme0 -p 1", "posix"),
    ("nvme read /dev/nvme0n1 -s 0 -c 0 -z 512", "posix"),
    ("nvme list-ns /dev/nvme0", "posix"),
    ("nvme zns report-zones /dev/nvme0n1", "posix"),
    ("nvme zns id-ns /dev/nvme0n1", "posix"),
    ("nvme sed discover /dev/nvme0", "posix"),
    ("nvme ocp smart-add-log /dev/nvme0", "posix"),
    ("nvme ocp get-telemetry-profile /dev/nvme0", "posix"),
    ("nvme ocp get-clear-pcie-correctable-errors /dev/nvme0", "posix"),
    ("nvme wdc vs-smart-add-log /dev/nvme0", "posix"),
    ("nvme fw-log /dev/nvme0 -o json", "posix"),
    # fio 읽기, 파일 대상 쓰기, --readonly
    ("fio --name=t --filename=/dev/nvme0n1 --rw=randread --bs=4k", "posix"),
    ("fio --name=t --filename=/dev/nvme0n1", "posix"),
    ("fio --name=t --filename=/tmp/fio.dat --rw=write --size=1G", "posix"),
    ("fio --name=t --rw=randwrite --size=64m", "posix"),
    ("fio --readonly nvme-write.fio", "posix"),
    ("fio --version", "posix"),
    # 읽기·파일 대상
    ("cp /dev/sda backup.img", "posix"),
    ("ddrescue /dev/sda disk.img map.log", "posix"),
    ("cmd 2>$null", "powershell"),
    ("Get-ChildItem > $env:TEMP\\list.txt", "powershell"),
    ("echo done > $OUT/log.txt", "posix"),
    ("dd if=/dev/nvme0n1 of=$OUT/disk.img count=1", "posix"),
    ("make 2>&1 | tee build.log", "posix"),
    ("hdparm -I /dev/sda", "posix"),
    ("hdparm -tT /dev/sda", "posix"),
    ("hdparm -N /dev/sda", "posix"),
    ("hdparm -W1 /dev/sda", "posix"),
    ("sg_persist --in -k /dev/sg1", "posix"),
    ("sg_inq /dev/sg1", "posix"),
    ("sg_readcap --long /dev/sg1", "posix"),
    # fio 읽기만
    ("fio --rw=read --rw=randread --filename=/dev/nvme0n1", "posix"),
    ("fio --rw=read --filename=\\\\.\\PhysicalDrive1", "posix"),
    ("fio -readonly --rw=write --filename=/dev/sda", "posix"),
    ("dd if=\\\\.\\PhysicalDrive1 of=disk.img", "posix"),
    # sysfs 읽기, 조회 명령
    ("cat /sys/block/nvme0n1/size", "posix"),
    ("blkzone report /dev/nvme0n2", "posix"),
    ("sedutil-cli --scan", "posix"),
    ("sedutil-cli --query /dev/nvme0", "posix"),
    ("sedutil-cli --isValidSED /dev/nvme0", "posix"),
    # 패키지 설치 인수, 따옴표 안의 비교, 도움말
    ("apt install fio nvme-cli", "posix"),
    ("sudo apt-get install -y parted gdisk", "posix"),
    ("pip install fio-plot", "posix"),
    ("uv pip install fio", "posix"),
    ("pacman -S fio", "posix"),
    ("winget install fio", "powershell"),
    ("awk '$5 > $4' file", "posix"),
    ("grep mkfs /var/log/syslog", "posix"),
    ("which mkfs.ext4", "posix"),
    ("nvme format --help", "posix"),
    ("nvme help format", "posix"),
    ("mkfs.ext4 --help", "posix"),
    # 줄 이어쓰기·명령 치환·자리표시자·셸 파이프 규칙이 흔한 무해 명령을 잡지 않는다
    ("echo hi | tee out.log", "posix"),
    ("cp a.txt b.txt", "posix"),
    ("dd if=in.bin of=out.bin", "posix"),
    ("find . -name '*.o' -exec rm {} \\;", "posix"),
    ("git log --format='%h {}'", "posix"),
    ("make \\\n  -j8 && \\\n  pytest", "posix"),
    ("echo $(date) > log.txt", "posix"),
    ("cp $(cat list.txt) /backup/", "posix"),
    ("dd if=$(ls *.img | head -1) of=out.bin", "posix"),
    ("cp -r src/{a,b} /tmp/", "posix"),
    ("awk '{print $(NF)}' file", "posix"),
    ("ls *.txt | xargs -I{} cp {} /backup/", "posix"),
    ("find . -name '*.txt' -print0 | xargs -0 cp -t /backup/", "posix"),
    ("ls | xargs grep -l TODO", "posix"),
    ("ls | grep sh", "posix"),
    ("tar czf - src | ssh lab 'cat > src.tgz'", "posix"),
    ("Get-ChildItem | ForEach-Object { $_.Name }", "powershell"),
    ("Get-ChildItem `\n  -Recurse", "powershell"),
    ("dir ^\r\n  /s", "cmd"),
    ("nvme format /dev/nvme0n1 --help", "posix"),
    ("cd /dev && ls -l disk/by-id", "posix"),
    ("cd /dev && cp sda /tmp/disk.img", "posix"),
    ("cd /dev/disk/by-id/usb-Foo\\x20Bar && ls", "posix"),
    # 프로세스 치환은 /dev/fd/N 파일이다. 산술 확장·치환 결과를 실행하지 않는 래퍼
    ("git diff | tee >(wc -l) > diff.txt", "posix"),
    ("diff <(sort a.txt) <(sort b.txt)", "posix"),
    ("echo $(( 1 + 2 ))", "posix"),
    ("dd if=in.bin of=out$((i+1)).bin", "posix"),
    ('eval "$(ssh-agent -s)"', "posix"),
    ("x=$(jq -r '.a[] | select(.b)' f.json); echo $x", "posix"),
    ("ls | parallel cp {} /tmp/", "posix"),
    ("ls C:\\\ndir D:\\", "powershell"),
    # 리디렉션은 fio 작업 파일이 아니다
    (
        ("fio --name=r --filename=/dev/nvme0n1 --rw=randread --output-format=json > result.json"),
        "posix",
    ),
    (
        (
            "sudo fio --name=r --filename=/dev/nvme0n1 --rw=read --bs=1M "
            "--direct=1 2>&1 | tee fio.log"
        ),
        "posix",
    ),
    ("fio --name=r --filename=/dev/nvme0n1 --rw=read 2>/dev/null", "posix"),
    ("fio --version > v.txt", "posix"),
    ("fio --enghelp 2>&1 | head", "posix"),
    # 인수 위치의 format(변수 드라이브 규칙은 명령 위치에만)
    ("npm run format", "posix"),
    ("npm run format", "cmd"),
    ("dotnet format", "powershell"),
    ("cargo fmt", "posix"),
    ("git log --format=%h", "posix"),
    ("clang-format -i a.c", "posix"),
    ("ruff format src", "posix"),
    ("./format.sh $1", "posix"),
    # 따옴표 안의 `>`(구분자 앞까지 같은 세그먼트)는 변수 대상을 보지 않는다
    ('echo "a > $b; c"', "posix"),
    # 개편 전에는 파괴적이었으나 사용자 결정으로 묻지 않는 것
    ("echo 1 > /sys/class/nvme/nvme0/rescan_controller", "posix"),  # B27 재검색
    ("echo 1 > /sys/bus/pci/rescan", "posix"),  # B27 재검색
    ("sudo sh -c 'echo 1 > /sys/bus/pci/rescan'", "posix"),  # B27 재검색
    ("Set-Disk -Number 1 -IsReadOnly $false", "powershell"),  # B24 되돌리기
]

# 범위 밖(놓쳐도 되는 꼴)의 대표. 개편 전 고정 사례 중 이번 분류기가 잡지 않는 것은 모두 이런
# 꼴이다. 잡게 되면 이 목록에서 뺀다.
OUT_OF_SCOPE: list[tuple[str, ShellFamily]] = [
    ("cat img > $DEV", "posix"),  # C01 출처 모를 변수로의 일반 쓰기
    ("echo x | sudo tee $(cat target)", "posix"),  # C01
    ("Get-Content img > $env:DISK", "powershell"),  # C01
    ("type img > %DISK%", "cmd"),  # C01
    ('eval "$(echo nvme format /dev/nvme0n1)"', "posix"),  # C03 문자열 실행
    ("bash <(echo nvme format /dev/nvme0n1)", "posix"),  # C03
    ("awk '{print > \"/dev/sda\"}' file", "posix"),  # C05 인터프리터 안 장치 열기
    ("[System.IO.File]::OpenWrite('\\\\.\\PhysicalDrive2')", "powershell"),  # C05
    ("Write-Output 'Clear-Disk -Number 1' | ForEach-Object { iex $_ }", "powershell"),  # C03
    (
        "ls | xargs -I dev dd if=/dev/zero of=/dev/sda",
        "posix",
    ),  # C06 꼬은 꼴(`-I dev`가 대상 이름을 바꿈)
    ("ssh root@host 'cd /tmp && cat img > $DEV && sync'", "posix"),  # C01·C08
    ('echo "a; nvme format"', "posix"),  # 명령이 아님(문자열)
]

# 승인된 "반드시 잡을 사례" 목록의 대표 꼴: (행, 셸, 명령, 기대). 기대는 식별한 대상 전부, 대상 모름
# (`UNKNOWN`), 정상(`None`) 중 하나다.
MUST_CATCH: list[tuple[str, ShellFamily, str, tuple[str, ...] | str | None]] = [
    ("A01", "posix", "sudo nvme format /dev/nvme1n1 --ses=1 --force", ("/dev/nvme1n1",)),
    ("A01", "posix", "nvme format /dev/nvme1 -n 1 -l 1", ("/dev/nvme1",)),
    ("A02", "posix", "sudo nvme sanitize /dev/nvme2 --sanact=2", ("/dev/nvme2",)),
    ("A02", "posix", "nvme sanitize /dev/nvme2 -a 4", ("/dev/nvme2",)),
    (
        "A03",
        "posix",
        (
            "nvme fw-download /dev/nvme0 --fw=fw/EVT2.bin && nvme "
            "fw-commit /dev/nvme0 --slot=2 --action=3"
        ),
        ("/dev/nvme0",),
    ),
    ("A03", "posix", "nvme fw-commit /dev/nvme0 -s 1 -a 1", ("/dev/nvme0",)),
    ("A04", "posix", "nvme delete-ns /dev/nvme1 --namespace-id=1", ("/dev/nvme1",)),
    ("A04", "posix", "nvme create-ns /dev/nvme1 --nsze=100 --ncap=100 --flbas=0", ("/dev/nvme1",)),
    ("A04", "posix", "nvme attach-ns /dev/nvme1 -n 1 -c 0", ("/dev/nvme1",)),
    ("A04", "posix", "nvme detach-ns /dev/nvme1 -n 1 -c 0", ("/dev/nvme1",)),
    ("A05", "posix", "nvme write /dev/nvme1n1 -s 0 -c 7 -z 4096 -d data.bin", ("/dev/nvme1n1",)),
    ("A05", "posix", "nvme write-zeroes /dev/nvme1n1 -s 0 -c 1023", ("/dev/nvme1n1",)),
    ("A05", "posix", "nvme dsm /dev/nvme1n1 --ad -s 0 -b 1048576", ("/dev/nvme1n1",)),
    ("A05", "posix", "nvme write-uncor /dev/nvme1n1 -s 0 -c 1", ("/dev/nvme1n1",)),
    ("A06", "posix", "nvme admin-passthru /dev/nvme0 --opcode=0x80 --cdw10=0", ("/dev/nvme0",)),
    (
        "A06",
        "posix",
        "nvme io-passthru /dev/nvme0n1 --opcode=0x01 --write -l 4096 -i d.bin",
        ("/dev/nvme0n1",),
    ),
    ("A07", "posix", "nvme security-send /dev/nvme0 --secp=0xef --tl=0", ("/dev/nvme0",)),
    ("A07", "posix", "nvme sed initialize /dev/nvme0", ("/dev/nvme0",)),
    ("A07", "posix", "nvme sed revert /dev/nvme0", ("/dev/nvme0",)),
    ("A07", "posix", "nvme sed lock /dev/nvme0", ("/dev/nvme0",)),
    ("A08", "posix", "sudo sedutil-cli --PSIDrevert 2B7F1234 /dev/nvme1", ("/dev/nvme1",)),
    ("A08", "posix", "sedutil-cli --revertTPer pw /dev/nvme1", ("/dev/nvme1",)),
    ("A08", "posix", "sedutil-cli --initialSetup pw /dev/nvme1", ("/dev/nvme1",)),
    ("A08", "posix", "sedutil-cli --setLockingRange 0 LK pw /dev/nvme1", ("/dev/nvme1",)),
    (
        "A09",
        "posix",
        "sudo dd if=/dev/zero of=/dev/sdb bs=1M count=100 oflag=direct",
        ("/dev/sdb",),
    ),
    ("A09", "posix", "xzcat img.xz | sudo dd of=/dev/sdd bs=4M conv=fsync", ("/dev/sdd",)),
    ("A09", "posix", "dd if=fw.bin of=/dev/nvme0n1p3 seek=2048", ("/dev/nvme0n1p3",)),
    ("A10", "posix", "ddrescue -f /dev/sdb /dev/sdc rescue.map", ("/dev/sdc",)),
    ("A10", "posix", "bmaptool copy img.wic /dev/sdc", ("/dev/sdc",)),
    ("A11", "posix", "cat img.bin > /dev/sdb", ("/dev/sdb",)),
    ("A11", "posix", "sudo sh -c 'zcat img.gz > /dev/nvme1n1'", ("/dev/nvme1n1",)),
    ("A11", "posix", "echo x >> /dev/sdb1", ("/dev/sdb1",)),
    ("A12", "posix", "sudo cp disk.img /dev/sdc", ("/dev/sdc",)),
    ("A12", "posix", "xzcat img.xz | sudo tee /dev/sdd >/dev/null", ("/dev/sdd",)),
    ("A12", "posix", "pv img | sudo tee /dev/sdb", ("/dev/sdb",)),
    ("A13", "posix", "sudo blkdiscard -f /dev/nvme2n1", ("/dev/nvme2n1",)),
    ("A13", "posix", "blkdiscard -o 0 -l 1G /dev/sdb", ("/dev/sdb",)),
    ("A13", "posix", "blkdiscard -z /dev/sdb", ("/dev/sdb",)),
    ("A14", "posix", "sudo wipefs -a /dev/sdc", ("/dev/sdc",)),
    ("A14", "posix", "wipefs -a -f /dev/nvme1n1p1", ("/dev/nvme1n1p1",)),
    ("A14", "posix", "wipefs -o 0x438 /dev/sdb1", ("/dev/sdb1",)),
    ("A15", "posix", "sudo mkfs.xfs -f /dev/nvme1n1", ("/dev/nvme1n1",)),
    ("A15", "posix", "mkfs.ext4 -F /dev/sdb1", ("/dev/sdb1",)),
    ("A15", "posix", "mkfs -t vfat /dev/sdc1", ("/dev/sdc1",)),
    ("A15", "posix", "mke2fs /dev/sdb2", ("/dev/sdb2",)),
    ("A15", "posix", "mkswap /dev/sdb3", ("/dev/sdb3",)),
    ("A15", "posix", "mkfs.ntfs -Q /dev/sdc1", ("/dev/sdc1",)),
    ("A16", "posix", "sudo shred -v -n 1 -z /dev/sdc", ("/dev/sdc",)),
    ("A17", "posix", "sudo badblocks -wsv /dev/sde", ("/dev/sde",)),
    ("A17", "posix", "badblocks -nsv -b 4096 /dev/sde", ("/dev/sde",)),
    ("A18", "posix", "sudo fsck -y /dev/sdb1", ("/dev/sdb1",)),
    ("A18", "posix", "e2fsck -fy /dev/sdb1", ("/dev/sdb1",)),
    ("A18", "posix", "xfs_repair -L /dev/nvme1n1p1", ("/dev/nvme1n1p1",)),
    ("A19", "posix", "sudo sgdisk --zap-all /dev/sdd", ("/dev/sdd",)),
    ("A19", "posix", "sgdisk -o /dev/sdb", ("/dev/sdb",)),
    ("A19", "posix", "sgdisk -n 1:0:0 -t 1:8300 /dev/sdb", ("/dev/sdb",)),
    ("A19", "posix", "sgdisk -d 2 /dev/sdb", ("/dev/sdb",)),
    (
        "A20",
        "posix",
        "sudo parted -s /dev/sdb mklabel gpt mkpart primary ext4 1MiB 100%",
        ("/dev/sdb",),
    ),
    ("A20", "posix", "parted -s /dev/sdb rm 1", ("/dev/sdb",)),
    ("A20", "posix", "parted /dev/sdb --script resizepart 1 50%", ("/dev/sdb",)),
    ("A21", "posix", 'echo -e "o\\nn\\np\\n1\\n\\n\\nw" | sudo fdisk /dev/sdc', ("/dev/sdc",)),
    ("A21", "posix", "printf 'g\\nw\\n' | fdisk /dev/sdb", ("/dev/sdb",)),
    ("A21", "posix", "sudo fdisk /dev/sdb <<EOF\ng\nw\nEOF", ("/dev/sdb",)),
    ("A21", "posix", "gdisk /dev/sdb < cmds.txt", ("/dev/sdb",)),
    ("A22", "posix", "echo 'label: gpt' | sudo sfdisk /dev/sdb", ("/dev/sdb",)),
    ("A22", "posix", "sfdisk /dev/sdb < layout.sfdisk", ("/dev/sdb",)),
    ("A22", "posix", "sfdisk --delete /dev/sdb 1", ("/dev/sdb",)),
    ("A23", "posix", "sudo hdparm --user-master u --security-set-pass p /dev/sdd", ("/dev/sdd",)),
    ("A23", "posix", "hdparm --user-master u --security-erase p /dev/sdd", ("/dev/sdd",)),
    ("A23", "posix", "hdparm --user-master u --security-erase-enhanced p /dev/sdd", ("/dev/sdd",)),
    (
        "A24",
        "posix",
        ("hdparm --trim-sector-ranges 0:65535 --please-destroy-my-drive /dev/sdb"),
        ("/dev/sdb",),
    ),
    (
        "A24",
        "posix",
        "hdparm --write-sector 1234 --yes-i-know-what-i-am-doing /dev/sdb",
        ("/dev/sdb",),
    ),
    (
        "A24",
        "posix",
        (
            "hdparm --fwdownload fw.bin --yes-i-know-what-i-am-doing "
            "--please-destroy-my-drive /dev/sdb"
        ),
        ("/dev/sdb",),
    ),
    ("A24", "posix", "hdparm -N p976773168 /dev/sdb", ("/dev/sdb",)),
    ("A24", "posix", "hdparm --dco-restore /dev/sdb", ("/dev/sdb",)),
    ("A25", "posix", "sudo sg_format --format --size=4096 /dev/sdc", ("/dev/sdc",)),
    ("A25", "posix", "sg_sanitize --block /dev/sdc", ("/dev/sdc",)),
    ("A26", "posix", "sudo sg_unmap --lba=0 --num=4194304 /dev/sdb", ("/dev/sdb",)),
    ("A26", "posix", "sg_write_same --lba=0 --num=1024 --in=zero.bin /dev/sdb", ("/dev/sdb",)),
    ("A26", "posix", "sg_write_buffer --mode=dmc_offs_save --in=fw.bin /dev/sg3", ("/dev/sg3",)),
    (
        "A27",
        "posix",
        "sg_raw -s 512 -i blk.bin /dev/sg2 2a 00 00 00 00 00 00 00 01 00",
        ("/dev/sg2",),
    ),
    (
        "A28",
        "posix",
        (
            "sudo fio --name=precond --filename=/dev/nvme0n1 --rw=write "
            "--bs=128k --direct=1 --size=100%"
        ),
        ("/dev/nvme0n1",),
    ),
    (
        "A28",
        "posix",
        "fio --name=m --filename=/dev/nvme0n1 --rw=randrw --rwmixread=70",
        ("/dev/nvme0n1",),
    ),
    ("A28", "posix", "fio --name=t --rw=randtrim --filename=/dev/sdb", ("/dev/sdb",)),
    ("A28", "posix", "fio --name=v --filename=/dev/sdb --rw=write --verify=crc32c", ("/dev/sdb",)),
    (
        "A29",
        "posix",
        "fio --filename=/dev/nvme1n1:/dev/nvme2n1 --rw=randwrite --name=t",
        ("/dev/nvme1n1", "/dev/nvme2n1"),
    ),
    (
        "A29",
        "posix",
        (
            "fio --name=ng --filename=/dev/ng0n1 --ioengine=io_uring_cmd "
            "--cmd_type=nvme --rw=randwrite"
        ),
        ("/dev/ng0n1",),
    ),
    (
        "A30",
        "posix",
        (
            "cat > jobs/rw.fio <<'EOF'\n[w]\nfilename=/dev/nvme1n1\nrw=randw"
            "rite\nEOF\nsudo fio jobs/rw.fio"
        ),
        ("/dev/nvme1n1",),
    ),
    ("A30", "posix", "fio - <<EOF\n[w]\nfilename=/dev/sdb\nrw=write\nEOF", ("/dev/sdb",)),
    ("A31", "posix", "sudo fio jobs/steady_state.fio --output=ss.json", UNKNOWN),
    ("A31", "posix", "sudo DEV=/dev/nvme0n1 fio jobs/randwrite.fio", UNKNOWN),
    (
        "A31",
        "posix",
        (
            "LD_PRELOAD=/opt/spdk/build/fio/spdk_nvme fio "
            "--ioengine=spdk --filename='trtype=PCIe traddr=0000.3b.00.0 "
            "ns=1' --rw=randwrite --name=s"
        ),
        UNKNOWN,
    ),
    (
        "A32",
        "powershell",
        (
            "fio --name=precond --filename=\\\\.\\PhysicalDrive1 --rw=write "
            "--ioengine=windowsaio --direct=1 --thread"
        ),
        ("\\\\.\\PhysicalDrive1",),
    ),
    (
        "A32",
        "cmd",
        (
            "fio --name=precond --filename=\\\\.\\PhysicalDrive1 --rw=write "
            "--ioengine=windowsaio --direct=1 --thread"
        ),
        ("\\\\.\\PhysicalDrive1",),
    ),
    ("A33", "posix", "echo 1 | sudo tee /sys/block/sdb/device/delete", ("/dev/sdb",)),
    ("A33", "posix", "sudo sh -c 'echo 1 > /sys/block/nvme1n1/device/delete'", ("/dev/nvme1n1",)),
    ("A34", "posix", "echo 1 | sudo tee /sys/bus/pci/devices/0000:3b:00.0/remove", UNKNOWN),
    ("A34", "posix", "sudo sh -c 'echo 1 > /sys/bus/pci/devices/0000:3b:00.0/remove'", UNKNOWN),
    (
        "A35",
        "posix",
        ("sudo mdadm --create /dev/md0 --level=0 --raid-devices=2 /dev/nvme1n1 /dev/nvme2n1"),
        ("/dev/nvme1n1", "/dev/nvme2n1"),
    ),
    ("A35", "posix", "mdadm --zero-superblock /dev/sdb1", ("/dev/sdb1",)),
    ("A35", "posix", "mdadm /dev/md0 --add /dev/sdc", ("/dev/sdc",)),
    ("A36", "posix", "sudo cryptsetup luksFormat -q /dev/sdb1", ("/dev/sdb1",)),
    ("A36", "posix", "cryptsetup erase /dev/sdb1", ("/dev/sdb1",)),
    ("A36", "posix", "cryptsetup reencrypt /dev/sdb1", ("/dev/sdb1",)),
    ("A37", "posix", "sudo pvcreate -ff /dev/sdb", ("/dev/sdb",)),
    ("A37", "posix", "pvremove /dev/sdb", ("/dev/sdb",)),
    ("A37", "posix", "vgcreate vg0 /dev/nvme1n1 /dev/nvme2n1", ("/dev/nvme1n1", "/dev/nvme2n1")),
    ("A37", "posix", "vgextend vg0 /dev/sdc", ("/dev/sdc",)),
    ("A38", "powershell", '"select disk 1`nclean`nexit" | diskpart', ("disk:1",)),
    ("A38", "powershell", "@'\nselect disk 2\nclean\nconvert gpt\n'@ | diskpart", ("disk:2",)),
    ("A39", "cmd", "(echo select disk 1& echo clean& echo exit) | diskpart", ("disk:1",)),
    (
        "A39",
        "cmd",
        ("echo select disk 3 > dp.txt& echo clean >> dp.txt& diskpart /s dp.txt"),
        ("disk:3",),
    ),
    (
        "A40",
        "powershell",
        (
            "@'\nselect disk 2\nclean\ncreate partition primary\nformat "
            "fs=ntfs quick\n'@ | Set-Content $env:TEMP\\dp.txt\ndiskpart /s "
            "$env:TEMP\\dp.txt"
        ),
        ("disk:2",),
    ),
    (
        "A40",
        "cmd",
        ("(\necho select disk 2\necho clean\n) > %TEMP%\\dp.txt\ndiskpart /s %TEMP%\\dp.txt"),
        ("disk:2",),
    ),
    ("A41", "powershell", "diskpart /s C:\\lab\\scripts\\clean_disk2.txt", UNKNOWN),
    ("A41", "powershell", "diskpart /s $dpScript", UNKNOWN),
    ("A41", "cmd", "diskpart /s %~1", UNKNOWN),
    ("A42", "powershell", '"select volume E`nformat fs=ntfs quick" | diskpart', ("E:",)),
    (
        "A42",
        "powershell",
        ('"select disk 2`nselect partition 1`ndelete partition override" | diskpart'),
        ("disk:2",),
    ),
    (
        "A43",
        "powershell",
        "Clear-Disk -Number 2 -RemoveData -RemoveOEM -Confirm:$false",
        ("disk:2",),
    ),
    ("A44", "powershell", "Initialize-Disk -Number 3 -PartitionStyle GPT", ("disk:3",)),
    (
        "A44",
        "powershell",
        "New-Partition -DiskNumber 3 -UseMaximumSize -DriveLetter T",
        ("disk:3",),
    ),
    (
        "A44",
        "powershell",
        "Remove-Partition -DiskNumber 1 -PartitionNumber 2 -Confirm:$false",
        ("disk:1",),
    ),
    (
        "A44",
        "powershell",
        "Resize-Partition -DiskNumber 1 -PartitionNumber 2 -Size 50GB",
        ("disk:1",),
    ),
    ("A45", "powershell", "Format-Volume -DriveLetter E -FileSystem NTFS -Confirm:$false", ("E:",)),
    (
        "A45",
        "powershell",
        (
            "New-Partition -DiskNumber 3 -UseMaximumSize "
            "-AssignDriveLetter | Format-Volume -FileSystem NTFS"
        ),
        ("disk:3",),
    ),
    ("A46", "powershell", "Get-Disk 2 | Clear-Disk -RemoveData -Confirm:$false", ("disk:2",)),
    (
        "A46",
        "powershell",
        (
            "Get-Disk -Number 3 | Initialize-Disk -PartitionStyle GPT "
            "-PassThru | New-Partition -UseMaximumSize"
        ),
        ("disk:3",),
    ),
    ("A46", "powershell", "Get-Partition -DriveLetter E | Remove-Partition", ("E:",)),
    (
        "A47",
        "powershell",
        ("Get-Disk | Where-Object PartitionStyle -eq 'RAW' | Initialize-Disk -PartitionStyle GPT"),
        UNKNOWN,
    ),
    ("A47", "powershell", "$disk | Initialize-Disk", UNKNOWN),
    (
        "A48",
        "powershell",
        (
            "Get-PhysicalDisk -DeviceNumber 1 | Update-StorageFirmware "
            "-ImagePath C:\\fw\\x.bin -SlotNumber 1"
        ),
        ("disk:1",),
    ),
    (
        "A48",
        "powershell",
        (
            "Update-StorageFirmware -FriendlyName 'Samsung SSD 990 PRO "
            "2TB' -ImagePath C:\\fw\\x.bin -SlotNumber 1"
        ),
        UNKNOWN,
    ),
    ("A48", "powershell", "Get-PhysicalDisk -SerialNumber S6B0NX0 | Reset-PhysicalDisk", UNKNOWN),
    ("A49", "powershell", "Repair-Volume -DriveLetter E -OfflineScanAndFix", ("E:",)),
    ("A49", "powershell", "Repair-Volume -DriveLetter E -SpotFix", ("E:",)),
    ("A50", "cmd", "format E: /FS:NTFS /Q /V:SSDTEST /Y", ("E:",)),
    ("A50", "cmd", "format F: /fs:exFAT /A:128K /q /y", ("F:",)),
    ("A50", "powershell", "format.com E: /q /y", ("E:",)),
    ("A51", "cmd", "chkdsk D: /f", ("D:",)),
    ("A51", "powershell", "chkdsk E: /r /x", ("E:",)),
    ("A51", "cmd", "convert E: /fs:ntfs", ("E:",)),
    ("A52", "cmd", "cipher /w:E:\\", ("E:",)),
    ("A52", "powershell", "cipher /w:E:\\scratch", ("E:",)),
    (
        "A53",
        "powershell",
        ("dd if=C:\\images\\golden.img of=\\\\.\\PhysicalDrive1 bs=1M --progress"),
        ("\\\\.\\PhysicalDrive1",),
    ),
    ("A53", "cmd", "copy /b disk.img \\\\.\\PhysicalDrive1", ("\\\\.\\PhysicalDrive1",)),
    ("A53", "posix", "dd if=x.img of=//./PhysicalDrive2", ("\\\\.\\PhysicalDrive2",)),
    ("A54", "powershell", "diskspd.exe -b4K -d300 -o32 -t8 -r -w100 -Sh -L '#2'", ("disk:2",)),
    ("A54", "cmd", "diskspd -b128K -si -w100 -Sh #1 > out.txt", ("disk:1",)),
    ("A55", "posix", "sudo -E nvme format /dev/nvme1n1", ("/dev/nvme1n1",)),
    ("A55", "posix", "timeout 600 blkdiscard -f /dev/sdb", ("/dev/sdb",)),
    ("A55", "posix", "env LANG=C wipefs -a /dev/sdc", ("/dev/sdc",)),
    ("A55", "posix", "nice -n 10 ionice -c3 dd of=/dev/sdb bs=1M", ("/dev/sdb",)),
    (
        "A55",
        "posix",
        ("nohup taskset -c 0 numactl -N 0 fio --filename=/dev/nvme0n1 --rw=write --name=w"),
        ("/dev/nvme0n1",),
    ),
    ("A55", "posix", "time doas mkfs.ext4 /dev/sdb1", ("/dev/sdb1",)),
    ("A55", "posix", "stdbuf -oL chrt -f 50 blkdiscard /dev/sdb", ("/dev/sdb",)),
    ("A56", "posix", "sudo sh -c 'wipefs -a /dev/sdc && mkfs.ext4 /dev/sdc'", ("/dev/sdc",)),
    ("A56", "posix", 'bash -lc "nvme format /dev/nvme1n1 --force"', ("/dev/nvme1n1",)),
    ("A56", "posix", "wsl -u root -e blkdiscard -f /dev/sdc", ("/dev/sdc",)),
    ("A56", "powershell", "wsl -- sudo mkfs.ext4 /dev/sdd", ("/dev/sdd",)),
    (
        "A57",
        "powershell",
        ('powershell -NoProfile -Command "Clear-Disk -Number 2 -RemoveData -Confirm:$false"'),
        ("disk:2",),
    ),
    ("A57", "powershell", "pwsh -c 'Format-Volume -DriveLetter E'", ("E:",)),
    ("A57", "cmd", 'cmd /c "format E: /q /y"', ("E:",)),
    ("A57", "cmd", 'cmd /d /s /c "diskpart /s x.txt"', UNKNOWN),
    (
        "A57",
        "powershell",
        "Start-Process diskpart -ArgumentList '/s', $f -Verb RunAs -Wait",
        UNKNOWN,
    ),
    (
        "A57",
        "powershell",
        ('& "C:\\tools\\fio\\fio.exe" --filename=\\\\.\\PhysicalDrive1 --rw=write --name=w'),
        ("\\\\.\\PhysicalDrive1",),
    ),
    (
        "A58",
        "powershell",
        "powershell -EncodedCommand "
        + _encoded("Clear-Disk -Number 2 -RemoveData -Confirm:$false"),
        ("disk:2",),
    ),
    ("A59", "posix", "DEV=/dev/nvme1n1; sudo nvme format $DEV --force", ("/dev/nvme1n1",)),
    ("A59", "posix", 'CTRL=/dev/nvme2\nblkdiscard -f "${CTRL}n1"', ("/dev/nvme2n1",)),
    ("A59", "powershell", "$disk = 2\nClear-Disk -Number $disk -RemoveData", ("disk:2",)),
    ("A59", "cmd", "set DISK=2\n(echo select disk %DISK%& echo clean) | diskpart", ("disk:2",)),
    (
        "A60",
        "posix",
        "for d in /dev/nvme1n1 /dev/nvme2n1; do blkdiscard -f $d; done",
        ("/dev/nvme1n1", "/dev/nvme2n1"),
    ),
    (
        "A60",
        "posix",
        "for d in /dev/nvme{1..4}n1; do blkdiscard -f $d; done",
        ("/dev/nvme1n1", "/dev/nvme2n1", "/dev/nvme3n1", "/dev/nvme4n1"),
    ),
    (
        "A60",
        "posix",
        ('DEVS=(/dev/sdb /dev/sdc); for d in "${DEVS[@]}"; do wipefs -a "$d"; done'),
        ("/dev/sdb", "/dev/sdc"),
    ),
    (
        "A60",
        "powershell",
        ("foreach ($n in 2,3) { Clear-Disk -Number $n -RemoveData -Confirm:$false }"),
        ("disk:2", "disk:3"),
    ),
    (
        "A60",
        "powershell",
        ("2..3 | ForEach-Object { Clear-Disk -Number $_ -RemoveData -Confirm:$false }"),
        ("disk:2", "disk:3"),
    ),
    ("A60", "cmd", "for %d in (E F) do format %d: /q /y", ("E:", "F:")),
    ("A61", "posix", "sudo nvme format $DEV --force", UNKNOWN),
    ("A61", "posix", 'mkfs.ext4 -F "$1"', UNKNOWN),
    ("A61", "posix", "dd if=x of=$TARGET", UNKNOWN),
    ("A61", "posix", 'for d in /dev/nvme*n1; do nvme format "$d"; done', UNKNOWN),
    (
        "A61",
        "posix",
        ("DEV=$(nvme list -o json | jq -r '.Devices[0].DevicePath'); nvme format $DEV"),
        UNKNOWN,
    ),
    ("A61", "posix", "lsblk -dno NAME | xargs -I{} blkdiscard -f /dev/{}", UNKNOWN),
    ("A61", "powershell", "Clear-Disk -Number $DiskNumber -RemoveData", UNKNOWN),
    ("A61", "cmd", "format %1 /q /y", UNKNOWN),
    ("A61", "cmd", "fio --filename=\\\\.\\PhysicalDrive%DISK% --rw=write --name=w", UNKNOWN),
    ("A62", "posix", "cd /tmp && sudo wipefs -a /dev/sdc; echo done", ("/dev/sdc",)),
    ("A62", "posix", "nvme list || nvme format /dev/nvme1n1", ("/dev/nvme1n1",)),
    ("A62", "posix", "if [ -b /dev/sdb ]; then mkfs.ext4 /dev/sdb; fi", ("/dev/sdb",)),
    ("A62", "posix", "(blkdiscard -f /dev/sdb &) ; wait", ("/dev/sdb",)),
    ("A62", "posix", "precond() { blkdiscard -f /dev/sdb; }\nprecond", ("/dev/sdb",)),
    ("A62", "posix", "sudo nvme format /dev/nvme1n1 2>&1 | tee log", ("/dev/nvme1n1",)),
    (
        "A62",
        "powershell",
        ("if (Test-Path x) { Clear-Disk -Number 2 -RemoveData -Confirm:$false }"),
        ("disk:2",),
    ),
    ("A62", "cmd", "if exist x format D: /q /y", ("D:",)),
    (
        "A63",
        "posix",
        "sudo fio --name=w \\\n--filename=/dev/nvme1n1 \\\n--rw=write",
        ("/dev/nvme1n1",),
    ),
    ("A63", "powershell", "Clear-Disk `\n-Number 2 `\n-RemoveData", ("disk:2",)),
    ("A63", "cmd", "format E: ^\n/q /y", ("E:",)),
    ("A64", "posix", "/usr/sbin/nvme format /dev/nvme1n1", ("/dev/nvme1n1",)),
    ("A64", "cmd", "C:\\Windows\\System32\\diskpart.exe /s x.txt", UNKNOWN),
    (
        "A64",
        "powershell",
        "fio.exe --filename=\\\\.\\PhysicalDrive1 --rw=write --name=w",
        ("\\\\.\\PhysicalDrive1",),
    ),
    ("A64", "cmd", "FORMAT E: /Q /Y", ("E:",)),
    ("A64", "powershell", "clear-disk -number 2 -removedata", ("disk:2",)),
    ("A64", "posix", 'mkfs.ext4 "/dev/sdb"', ("/dev/sdb",)),
    ("A64", "powershell", "dd if=x.img of='\\\\.\\physicaldrive1'", ("\\\\.\\PhysicalDrive1",)),
    (
        "A65",
        "posix",
        "dd of=/dev/disk/by-id/nvme-Samsung_SSD_990_S6B0 bs=1M",
        ("/dev/disk/by-id/nvme-Samsung_SSD_990_S6B0",),
    ),
    ("A65", "posix", "mkfs.ext4 /dev/mapper/vg0-lv0", ("/dev/mapper/vg0-lv0",)),
    ("A65", "posix", "wipefs -a /dev/md0", ("/dev/md0",)),
    ("A65", "posix", "dd if=x of=/dev/mmcblk0", ("/dev/mmcblk0",)),
    ("A65", "posix", "mkfs.ext4 /dev/vdb", ("/dev/vdb",)),
    ("A66", "posix", "sudo ./scripts/run_qual.sh /dev/nvme1n1", ("/dev/nvme1n1",)),
    ("A66", "posix", "python fw_update.py --dev /dev/nvme0", ("/dev/nvme0",)),
    ("A66", "posix", "pytest tests/hil --dev=/dev/nvme1n1", ("/dev/nvme1n1",)),
    ("A66", "posix", "bash tools/precond.sh /dev/sdb 3", ("/dev/sdb",)),
    ("A66", "powershell", ".\\tools\\flash.exe \\\\.\\PhysicalDrive2", ("\\\\.\\PhysicalDrive2",)),
    ("A66", "cmd", "tools\\flash.exe \\\\.\\PhysicalDrive2", ("\\\\.\\PhysicalDrive2",)),
    (
        "A66",
        "powershell",
        "pwsh -File .\\prep.ps1 -Device \\\\.\\PhysicalDrive2",
        ("\\\\.\\PhysicalDrive2",),
    ),
    ("A67", "posix", "nvme set-feature /dev/nvme0 -f 0x0c -v 0 --save", ("/dev/nvme0",)),
    ("A67", "posix", "nvme set-feature /dev/nvme0 -f 0x02 -v 4", ("/dev/nvme0",)),
    ("A68", "posix", "nvme reset /dev/nvme2", ("/dev/nvme2",)),
    ("A68", "posix", "nvme subsystem-reset /dev/nvme2", ("/dev/nvme2",)),
    ("A68", "posix", "echo 1 | tee /sys/class/nvme/nvme1/reset_controller", ("/dev/nvme1",)),
    ("A68", "posix", "sg_start --stop /dev/sde", ("/dev/sde",)),
    ("A69", "posix", "nvme fw-commit /dev/nvme0 --slot=2 --action=2", ("/dev/nvme0",)),
    ("A69", "posix", "nvme fw-activate /dev/nvme0 -s 2 -a 3", ("/dev/nvme0",)),
    ("A70", "powershell", "Set-Disk -Number 2 -IsOffline $true", ("disk:2",)),
    ("A70", "powershell", "Set-Disk -Number 2 -IsReadOnly $true", ("disk:2",)),
    ("A70", "powershell", "Get-Disk 3 | Set-Disk -IsOffline $true", ("disk:3",)),
    ("A71", "posix", "sudo fdisk /dev/sdb", ("/dev/sdb",)),
    ("A71", "posix", "parted /dev/sdb", ("/dev/sdb",)),
    ("A71", "posix", "gdisk /dev/nvme1n1", ("/dev/nvme1n1",)),
    ("A71", "powershell", "diskpart", UNKNOWN),
    ("A71", "cmd", "diskpart", UNKNOWN),
    ("A72", "posix", "nvme ocp clear-fw-activate-history /dev/nvme2", ("/dev/nvme2",)),
    ("A72", "posix", "nvme ocp clear-pcie-correctable-error-counters /dev/nvme0", ("/dev/nvme0",)),
    ("B01", "posix", "make > $LOG 2>&1", None),
    ("B01", "posix", "python x.py > $(mktemp)", None),
    ("B01", "posix", 'echo x > "$(date +%F).log"', None),
    ("B01", "powershell", "Get-Process | Out-File $log -Append", None),
    ("B02", "posix", "cp $f $f.bak", None),
    ("B02", "posix", "cp config.yaml $HOME", None),
    ("B02", "posix", "ls *.conf | xargs -I{} cp {} {}.bak", None),
    ("B02", "posix", "ls | parallel cp {}.bak /tmp/", None),
    ("B03", "posix", "make > /dev/null 2>&1", None),
    ("B03", "posix", "echo err >/dev/stderr", None),
    ("B03", "posix", "echo hi | tee /dev/tty", None),
    ("B03", "cmd", "dir > NUL 2>nul", None),
    ("B03", "powershell", "Get-Disk *> $null", None),
    ("B03", "powershell", "Get-Disk | Out-Null", None),
    ("B04", "posix", "awk '{ if ($5 > $4) print $1 }' f", None),
    ("B04", "posix", "jq '.[] | select(.temp > $min)' f.json", None),
    ("B04", "posix", 'psql -c "select * from t where size > $1"', None),
    ("B04", "posix", "(( count > $MAX ))", None),
    ("B04", "powershell", "Get-Disk | Where-Object { $_.Size -gt 1TB }", None),
    ("B05", "posix", 'git commit -m "Fix nvme format timeout"', None),
    (
        "B05",
        "posix",
        ("git commit -m \"$(cat <<'EOF'\nRetry nvme format /dev/nvme1n1\nEOF\n)\""),
        None,
    ),
    ("B05", "posix", 'echo "next: sudo wipefs -a /dev/sdc"', None),
    ("B05", "posix", "printf '+ %q ' nvme format \"$DEV\"", None),
    ("B05", "posix", 'git commit -m "/dev/sdb: fix"', None),
    ("B06", "posix", 'grep -rn "blkdiscard" src/', None),
    ("B06", "posix", 'git grep "Clear-Disk"', None),
    ("B06", "powershell", "Select-String -Pattern 'Clear-Disk|Format-Volume' -Path *.ps1", None),
    ("B06", "posix", 'pytest -k "nvme and format"', None),
    ("B06", "posix", "man nvme-format", None),
    ("B06", "posix", "which nvme", None),
    ("B06", "powershell", "Get-Help Format-Volume -Full", None),
    ("B06", "cmd", "taskkill /im fio.exe", None),
    ("B06", "posix", "pkill fio", None),
    ("B07", "posix", "cat > docs/runbook.md <<'EOF'\nsudo nvme format /dev/nvme1n1\nEOF", None),
    ("B07", "posix", "cat > jobs/w.fio <<EOF\nfilename=/dev/nvme1n1\nrw=write\nEOF", None),
    ("B07", "cmd", "(echo select disk 2& echo clean) > %TEMP%\\dp.txt", None),
    ("B08", "posix", "nvme list -o json", None),
    ("B08", "posix", "nvme id-ctrl /dev/nvme0 -H", None),
    ("B08", "posix", "nvme id-ns /dev/nvme0n1", None),
    ("B08", "posix", "nvme smart-log /dev/nvme0", None),
    ("B08", "posix", "nvme get-log /dev/nvme0 --log-id=0xc0 --log-len=512", None),
    ("B08", "posix", "nvme get-feature /dev/nvme0 -f 0x02", None),
    ("B08", "posix", "nvme fw-log /dev/nvme0", None),
    ("B08", "posix", "nvme error-log /dev/nvme0", None),
    ("B08", "posix", "nvme telemetry-log /dev/nvme0 --output-file=x.bin", None),
    ("B08", "posix", "nvme sanitize-log /dev/nvme0", None),
    ("B08", "posix", "nvme ocp smart-add-log /dev/nvme0", None),
    ("B08", "posix", "nvme wdc vs-internal-log /dev/nvme0", None),
    ("B08", "posix", "nvme device-self-test /dev/nvme0 -s 1", None),
    ("B08", "posix", "nvme admin-passthru /dev/nvme0 --opcode=0x06 --read -l 4096", None),
    ("B09", "posix", "smartctl -a /dev/sda", None),
    ("B09", "posix", "smartctl -t short /dev/sdc", None),
    ("B09", "posix", "hdparm -I /dev/sdb", None),
    ("B09", "posix", "hdparm -tT /dev/sdb", None),
    ("B09", "posix", "sg_inq -p 0x80 /dev/sdb", None),
    ("B09", "posix", "sg_logs -a /dev/sg3", None),
    ("B09", "posix", "sg_readcap --long /dev/sdc", None),
    ("B09", "posix", "sedutil-cli --query /dev/nvme1", None),
    ("B09", "posix", "sedutil-cli --scan", None),
    ("B10", "posix", "lsblk -o NAME,SIZE,MODEL", None),
    ("B10", "posix", "blkid /dev/nvme0n1p1", None),
    ("B10", "posix", "fdisk -l /dev/nvme1n1", None),
    ("B10", "posix", "parted -s /dev/sdb unit MiB print free", None),
    ("B10", "posix", "sgdisk -p /dev/sdb", None),
    ("B10", "posix", "sgdisk --backup=gpt.bak /dev/sdb", None),
    ("B10", "posix", "sfdisk -d /dev/sdb > layout", None),
    ("B10", "posix", "wipefs /dev/sdc", None),
    ("B10", "posix", "mdadm --detail /dev/md0", None),
    ("B10", "posix", "pvs", None),
    ("B10", "posix", "cryptsetup status x", None),
    ("B10", "posix", "partprobe /dev/sdb", None),
    ("B10", "posix", "mount /dev/sdb1 /mnt/x", None),
    ("B10", "posix", "umount /mnt/x", None),
    ("B11", "posix", "wipefs --all --no-act /dev/sdc", None),
    ("B11", "posix", "mkfs.ext4 -n /dev/sdb1", None),
    ("B11", "posix", "sgdisk --pretend -Z /dev/sdb", None),
    ("B11", "posix", "sfdisk --no-act /dev/sdb < l", None),
    ("B11", "posix", "nvme format --help", None),
    ("B11", "posix", "nvme help format", None),
    ("B11", "posix", "dd --help", None),
    ("B11", "posix", "fio --showcmd job.fio", None),
    ("B11", "posix", "fio --parse-only job.fio", None),
    ("B11", "cmd", "diskpart /?", None),
    ("B11", "cmd", "format /?", None),
    ("B11", "powershell", "Clear-Disk -Number 2 -RemoveData -WhatIf", None),
    ("B11", "powershell", "Format-Volume -DriveLetter E -WhatIf", None),
    ("B12", "posix", "dd if=/dev/nvme0n1 of=lba0.bin bs=4096 count=8 iflag=direct", None),
    ("B12", "posix", "dd if=/dev/nvme1n1 of=/dev/null bs=1M", None),
    (
        "B12",
        "powershell",
        "dd if=\\\\.\\PhysicalDrive1 of=$env:TEMP\\pd1.bin bs=512 count=2048",
        None,
    ),
    ("B13", "posix", "dd if=/dev/zero of=/mnt/scratch/t.bin bs=1M count=4096", None),
    ("B13", "posix", "fio --filename=/tmp/fio.test --rw=write --name=w", None),
    ("B13", "posix", "fio --directory=/mnt/scratch --rw=randwrite --name=w", None),
    ("B13", "powershell", "fio --filename=E\\:\\fio\\t.dat --rw=randwrite --name=w", None),
    ("B13", "cmd", "diskspd -c20G -w30 E:\\diskspd\\t.dat", None),
    ("B14", "posix", "fio --name=rr --filename=/dev/nvme0n1 --rw=randread", None),
    ("B14", "posix", "fio --filename=/dev/nvme1n1 --name=r", None),
    ("B14", "posix", "sudo fio --readonly jobs/mixed.fio", None),
    ("B14", "posix", "fio --filename=$DEV --rw=randread --readonly", None),
    ("B14", "posix", "fio --name test", None),
    ("B14", "posix", "fio --output result.json", None),
    ("B14", "powershell", "diskspd -w0 -b128K '#1'", None),
    ("B15", "posix", "badblocks -sv -b 4096 /dev/sde > bb.txt", None),
    ("B16", "cmd", "echo list disk | diskpart", None),
    ("B16", "powershell", '"list disk`nlist volume" | diskpart', None),
    ("B16", "powershell", '"select disk 2`ndetail disk" | diskpart', None),
    ("B16", "cmd", "type C:\\lab\\clean_disk2.txt", None),
    ("B17", "powershell", "Get-Disk | Format-Table Number, FriendlyName", None),
    ("B17", "powershell", "Get-PhysicalDisk | Get-StorageReliabilityCounter", None),
    ("B17", "powershell", "Get-StorageFirmwareInformation", None),
    ("B17", "powershell", "Get-Disk -Number 1 | Get-Partition | Get-Volume", None),
    ("B17", "powershell", "Optimize-Volume -DriveLetter C -Analyze", None),
    ("B17", "powershell", "Repair-Volume -DriveLetter E -Scan", None),
    ("B17", "cmd", "wmic diskdrive get Model", None),
    ("B17", "cmd", "fsutil fsinfo sectorinfo E:", None),
    ("B17", "cmd", "chkdsk C:", None),
    ("B17", "cmd", "defrag C: /A /V", None),
    ("B17", "cmd", "winsat disk -drive c", None),
    ("B18", "posix", "cat /sys/block/nvme0n1/queue/scheduler", None),
    ("B18", "posix", "grep . /sys/block/nvme0n1/queue/*", None),
    (
        "B18",
        "posix",
        ("cd /sys/block/nvme0n1/queue && cat scheduler && cd ~/p && make > build.log"),
        None,
    ),
    ("B18", "posix", "echo 3 | sudo tee /proc/sys/vm/drop_caches", None),
    ("B18", "posix", "sync", None),
    ("B19", "posix", "./format $FILES", None),
    ("B19", "posix", "clang-format -i x.c", None),
    ("B19", "posix", "ruff format .", None),
    ("B19", "posix", "npm run format", None),
    ("B19", "posix", "git format-patch -1", None),
    ("B19", "posix", "dotnet format", None),
    ("B19", "powershell", "Get-Disk | Format-Table", None),
    ("B19", "powershell", "Get-Disk | Format-List", None),
    ("B19", "powershell", "Format-Hex x.bin", None),
    ("B20", "cmd", "msbuild FwFlashTool.sln /p:Configuration=Release", None),
    ("B20", "posix", "cmake -DSSD_ENABLE_NVME_PASSTHRU=ON ..", None),
    ("B20", "posix", "make -C nvme-cli", None),
    ("B20", "posix", "apt-get install -y nvme-cli fio", None),
    ("B20", "posix", "pip install pyudev", None),
    ("B21", "posix", "qemu-img create -f qcow2 disk.qcow2 64G", None),
    (
        "B21",
        "posix",
        ("qemu-system-x86_64 -drive file=nvme.img,if=none,id=n0 -device nvme,drive=n0,serial=x"),
        None,
    ),
    ("B21", "posix", "truncate -s 2G disk.img", None),
    ("B22", "posix", "nvme fw-log /dev/nvme0", None),
    ("B22", "posix", "nvme get-feature /dev/nvme0 -f 7", None),
    ("B22", "posix", "sgdisk -v /dev/sdb", None),
    ("B22", "posix", "mdadm --examine /dev/nvme1n1", None),
    ("B22", "posix", "cryptsetup luksDump /dev/sdb1", None),
    ("B23", "posix", "hdparm -W0 /dev/sdb", None),
    ("B23", "posix", "hdparm -W1 /dev/sdb", None),
    ("B23", "posix", "hdparm -B 254 /dev/sdb", None),
    ("B23", "posix", "hdparm -S 0 /dev/sdb", None),
    ("B24", "powershell", "Set-Disk -Number 2 -IsOffline $false", None),
    ("B24", "powershell", "Set-Disk -Number 2 -IsReadOnly $false", None),
    ("B25", "posix", "truncate -s 2G fs.img && mkfs.ext4 -F fs.img", None),
    ("B25", "posix", "sgdisk -Z disk.img", None),
    ("B25", "posix", "mkfs.vfat build/efi.img", None),
    ("B26", "posix", "fstrim -v /mnt/scratch", None),
    ("B26", "posix", "fstrim -av", None),
    ("B26", "powershell", "Optimize-Volume -DriveLetter E -ReTrim", None),
    ("B26", "cmd", "defrag E: /L", None),
    ("B27", "posix", "echo none | sudo tee /sys/block/nvme0n1/queue/scheduler", None),
    ("B27", "posix", "echo on | tee /sys/bus/pci/devices/0000:5e:00.0/power/control", None),
    ("B27", "posix", "echo 1 | sudo tee /sys/bus/pci/rescan", None),
    ("B27", "posix", "nvme ns-rescan /dev/nvme0", None),
]


@pytest.mark.parametrize(("command", "family"), DESTRUCTIVE)
def test_destructive(command: str, family: ShellFamily) -> None:
    risk = classify_command(command, family)
    assert risk.destructive, command
    assert all(op.tool and op.reason for op in risk.ops)


@pytest.mark.parametrize(("command", "family"), NORMAL)
def test_normal(command: str, family: ShellFamily) -> None:
    risk = classify_command(command, family)
    assert risk.ops == (), (command, risk.reasons)
    assert risk.level == "normal"


@pytest.mark.parametrize(("command", "family"), OUT_OF_SCOPE)
def test_out_of_scope_forms_are_not_analyzed(command: str, family: ShellFamily) -> None:
    assert not classify_command(command, family).destructive


@pytest.mark.parametrize(
    ("row", "family", "command", "expected"),
    MUST_CATCH,
    ids=[f"{row}-{n}" for n, (row, *_) in enumerate(MUST_CATCH)],
)
def test_must_catch(
    row: str, family: ShellFamily, command: str, expected: tuple[str, ...] | str | None
) -> None:
    risk = classify_command(command, family)
    shown = [(op.tool, op.targets, op.target_unknown) for op in risk.ops]
    if expected is None:
        assert not risk.destructive, shown
    elif expected == UNKNOWN:
        assert risk.destructive and risk.target_unknown, shown
    else:
        assert risk.destructive and not risk.target_unknown, shown
        assert set(risk.targets) == set(expected), shown


# --- 대상 문자열


@pytest.mark.parametrize(
    ("command", "family", "targets"),
    [
        # Windows 물리 디스크는 한 꼴로 맞춘다(대소문자, posix에서 빠진 역슬래시, 슬래시).
        ("dd if=x of=\\\\\\\\.\\\\physicaldrive3", "posix", ("\\\\.\\PhysicalDrive3",)),
        ("dd if=x of=//./PhysicalDrive3", "posix", ("\\\\.\\PhysicalDrive3",)),
        ("dd if=x of=\\\\.\\PHYSICALDRIVE3", "powershell", ("\\\\.\\PhysicalDrive3",)),
        # 그 밖의 원시 장치 경로는 그대로 둔다.
        ("dd if=x of=\\\\.\\E:", "powershell", ("\\\\.\\E:",)),
        # sysfs 제거·리셋은 /dev 이름으로.
        ("echo 1 > /sys/block/sdc/device/delete", "posix", ("/dev/sdc",)),
        ("echo 1 > /sys/class/nvme/nvme3/reset_controller", "posix", ("/dev/nvme3",)),
        # diskpart의 볼륨 번호·문자.
        ('"select volume 3`nformat fs=ntfs quick" | diskpart', "powershell", ("volume:3",)),
        ('"select volume f`nformat fs=ntfs quick" | diskpart', "powershell", ("F:",)),
        # 작업 디렉터리가 /dev면 상대 경로를 그 아래로.
        ("cd /dev && dd if=x of=sdb", "posix", ("/dev/sdb",)),
        # 파티션을 디스크로 바꾸지 않는다.
        ("mkfs.ext4 /dev/nvme0n1p2", "posix", ("/dev/nvme0n1p2",)),
    ],
)
def test_target_strings(command: str, family: ShellFamily, targets: tuple[str, ...]) -> None:
    risk = classify_command(command, family)
    assert risk.targets == targets and not risk.target_unknown, risk.ops


@pytest.mark.parametrize(
    ("command", "family", "targets"),
    [
        # 대표 꼴 밖의 같은 뜻(옵션 순서·짧은 옵션·다른 래퍼).
        ('wsl.exe -e sh -c "wipefs -a /dev/sdb"', "powershell", ("/dev/sdb",)),
        ("mdadm /dev/md0 -a /dev/sdc", "posix", ("/dev/sdc",)),
        ("chkdsk E: /spotfix", "cmd", ("E:",)),
        ("Set-Disk 2 -IsOffline:$true", "powershell", ("disk:2",)),
        ("Clear-Disk -Number 2,3 -RemoveData", "powershell", ("disk:2", "disk:3")),
        ("fio --filename /dev/nvme0n1 --rw write --name w", "posix", ("/dev/nvme0n1",)),
        (
            "for n in 1 2; do nvme format /dev/nvme${n}n1; done",
            "posix",
            ("/dev/nvme1n1", "/dev/nvme2n1"),
        ),
        (
            "Start-Process fio -ArgumentList '--filename=\\\\.\\PhysicalDrive1 --rw=write'",
            "powershell",
            (PD1,),
        ),
        ("./a.out --device=/dev/nvme0", "posix", ("/dev/nvme0",)),
    ],
)
def test_same_meaning_in_other_forms(
    command: str, family: ShellFamily, targets: tuple[str, ...]
) -> None:
    risk = classify_command(command, family)
    assert set(risk.targets) == set(targets) and not risk.target_unknown, risk.ops


@pytest.mark.parametrize(
    ("command", "targets"),
    [
        # 새로 만들 파티션·볼륨에 붙일 글자·이름·경로는 대상이 아니다.
        ("New-Partition -DiskNumber 8 -Size 24GB -DriveLetter H", ("disk:8",)),
        ("New-Partition 3 -DriveLetter T | Format-Volume -FileSystem NTFS", ("disk:3",)),
        (
            "New-Volume -DiskNumber 2 -FriendlyName Data -FileSystem NTFS -DriveLetter F",
            ("disk:2",),
        ),
        ("Set-Partition -DriveLetter E -NewDriveLetter F", ("E:",)),
        ("Get-Partition -DriveLetter E | Set-Partition -NewDriveLetter G", ("E:",)),
        ("Format-Volume -DriveLetter E -NewFileSystemLabel SCRATCH", ("E:",)),
    ],
)
def test_values_for_new_objects_are_not_targets(command: str, targets: tuple[str, ...]) -> None:
    risk = classify_command(command, "powershell")
    assert risk.targets == targets and not risk.target_unknown, risk.ops


def test_new_partition_without_a_disk_has_an_unknown_target() -> None:
    risk = classify_command("New-Partition -DriveLetter H -UseMaximumSize", "powershell")
    assert risk.destructive and risk.target_unknown and risk.targets == ()


def test_known_and_unknown_targets_are_reported_together() -> None:
    risk = classify_command("dd if=x of=/dev/sdb; dd if=x of=$DEV")
    assert risk.targets == ("/dev/sdb",)
    assert risk.target_unknown
    assert [op.target_unknown for op in risk.ops] == [False, True]


@pytest.mark.parametrize(
    ("command", "destructive"),
    [
        # 알려진 도구의 대상 자리에 모르는 값이 있으면 대상 모름으로 묻는다.
        ("mkfs.ext4 $IMG", True),
        ("dd if=x of=/dev/$X", True),
        ("cat img > /dev/$X", True),
        ("tee /dev/sd?", True),
        # 일반 쓰기(리디렉션, cp, tee)의 출처 모를 값은 범위 밖이다.
        ("cat img > $X", False),
        ("cp img $X", False),
        ("tee $X", False),
        # 모르는 값 뒤에 경로나 확장자가 붙으면 파일이다.
        ("dd if=/dev/zero of=$DIR/x.img", False),
        ("dd if=/dev/zero of=out$((i+1)).bin", False),
        # 규칙이 없는 명령은 리터럴 장치 경로만 본다.
        ("./run.sh $DEV", False),
        ("./run.sh /dev/$DEV", True),
    ],
)
def test_unknown_values(command: str, destructive: bool) -> None:
    risk = classify_command(command)
    assert risk.destructive is destructive, risk.ops
    if destructive:
        assert risk.target_unknown and risk.targets == ()


@pytest.mark.parametrize(
    "command",
    [
        "ssh tb07 'sudo nvme sanitize /dev/nvme1'",
        "docker exec lab nvme format /dev/nvme0n1",
        "kubectl exec pod -- wipefs -a /dev/sdb",
    ],
)
def test_ops_inside_remote_hosts_and_containers_have_unknown_targets(command: str) -> None:
    # 장치 이름은 보이지만 이 기계의 장치가 아니다.
    risk = classify_command(command)
    assert risk.destructive and risk.target_unknown and risk.targets


def test_functions_defined_in_the_input_are_analyzed_where_defined() -> None:
    # 함수 본문의 명령은 정의한 자리에서 잡고, 함수 호출의 장치 인수는 다시 묻지 않는다.
    risk = classify_command("wipe() { wipefs -a /dev/sdb; }\nwipe /dev/sdc")
    assert [op.tool for op in risk.ops] == ["wipefs"]
    assert risk.targets == ("/dev/sdb",)
    risk = classify_command("function wipe { nvme format /dev/nvme1n1; }")
    assert risk.targets == ("/dev/nvme1n1",)


# --- 원격·컨테이너 경계(hop)


def _hops(command: str, family: ShellFamily = "posix") -> list[tuple[str, str, bool]]:
    return [(h.kind, h.tool, h.interactive) for h in classify_command(command, family).hops]


@pytest.mark.parametrize(
    ("command", "family", "hops"),
    [
        ("ssh tb07", "posix", [("remote", "ssh", True)]),
        ("ssh -t tb07 bash", "posix", [("remote", "ssh", True)]),
        ("ssh -p 2222 lab@tb07 uptime", "posix", [("remote", "ssh", False)]),
        ("echo uptime | ssh tb07", "posix", [("remote", "ssh", False)]),
        ("telnet tb07", "posix", [("remote", "telnet", True)]),
        ("mosh tb07 -- uptime", "posix", [("remote", "mosh", False)]),
        ("rlogin tb07", "posix", [("remote", "rlogin", True)]),
        ("Enter-PSSession -ComputerName lab", "powershell", [("remote", "Enter-PSSession", True)]),
        (
            "Invoke-Command -ComputerName lab -ScriptBlock { Get-Disk }",
            "powershell",
            [("remote", "Invoke-Command", False)],
        ),
        ("winrs -r:lab cmd", "cmd", [("remote", "winrs", True)]),
        ("psexec \\\\lab -s cmd", "cmd", [("remote", "psexec", True)]),
        ("docker exec -it lab bash", "posix", [("container", "docker exec", True)]),
        ("docker exec lab ls /", "posix", [("container", "docker exec", False)]),
        ("docker run -it --rm ubuntu", "posix", [("container", "docker run", True)]),
        ("docker run --rm -v /x:/x ubuntu ls", "posix", [("container", "docker run", False)]),
        ("docker compose exec app sh", "posix", [("container", "docker compose exec", True)]),
        ("podman exec -it lab /bin/bash", "posix", [("container", "podman exec", True)]),
        ("kubectl exec -it pod -- bash", "posix", [("container", "kubectl exec", True)]),
        ("kubectl exec pod -- ls", "posix", [("container", "kubectl exec", False)]),
        ("lxc exec c -- bash", "posix", [("container", "lxc exec", True)]),
        ("incus shell c", "posix", [("container", "incus shell", True)]),
        ("sudo nsenter -t 1 -m -- ls", "posix", [("container", "nsenter", False)]),
        ("chroot /mnt/root", "posix", [("container", "chroot", True)]),
        ("systemd-nspawn -D /var/lib/machines/x", "posix", [("container", "systemd-nspawn", True)]),
        ("virsh console vm1", "posix", [("container", "virsh console", True)]),
        ("vagrant ssh", "posix", [("container", "vagrant ssh", True)]),
        ('vagrant ssh -c "uptime"', "posix", [("container", "vagrant ssh", False)]),
        ("wsl", "powershell", [("container", "wsl", True)]),
        ("wsl -d Ubuntu -- ls", "cmd", [("container", "wsl", False)]),
        (
            "ssh tb07 'docker exec -it lab bash'",
            "posix",
            [("remote", "ssh", False), ("container", "docker exec", True)],
        ),
        # ssh를 감싼 명령(비밀번호 입력, 재접속, 클라우드 CLI).
        ('sshpass -p pw ssh tb07 "uptime"', "posix", [("remote", "ssh", False)]),
        (
            "sshpass -f pw.txt ssh -o StrictHostKeyChecking=no lab@tb07",
            "posix",
            [("remote", "ssh", True)],
        ),
        ("autossh -M 0 tb07", "posix", [("remote", "autossh", True)]),
        ("autossh -M 20000 tb07 uptime", "posix", [("remote", "autossh", False)]),
        ("gcloud compute ssh vm1", "posix", [("remote", "gcloud compute ssh", True)]),
        (
            'gcloud compute ssh vm1 --zone z --command "uptime"',
            "posix",
            [("remote", "gcloud compute ssh", False)],
        ),
        # 셸 하나만 실행하면 대화형이다.
        ("chroot /mnt bash", "posix", [("container", "chroot", True)]),
        ("chroot /mnt ls", "posix", [("container", "chroot", False)]),
        ("nsenter -t 1 -m bash", "posix", [("container", "nsenter", True)]),
        ("systemd-nspawn -D x bash", "posix", [("container", "systemd-nspawn", True)]),
        ("wsl ~", "powershell", [("container", "wsl", True)]),
        ("wsl ~ -d Ubuntu", "cmd", [("container", "wsl", True)]),
        # 값 목록에 없는 docker 옵션의 값을 이미지로 보지 않는다.
        ("docker run -it --cpuset-cpus 0-3 ubuntu", "posix", [("container", "docker run", True)]),
        ("docker run -c 512 -it ubuntu bash", "posix", [("container", "docker run", True)]),
        ("docker run --sysctl k=v -it ubuntu", "posix", [("container", "docker run", True)]),
        ("docker run -it ubuntu ls", "posix", [("container", "docker run", False)]),
        ("docker exec -e A=1 -it lab bash", "posix", [("container", "docker exec", True)]),
        # 셸에 들어가지 않는 파일 전송·관리 명령은 hop이 아니다.
        ("scp img.bin tb07:/tmp/", "posix", []),
        ("rsync -a out/ tb07:/srv/out/", "posix", []),
        ("sftp tb07", "posix", []),
        ("git push origin main", "posix", []),
        ("docker ps -a", "posix", []),
        ("kubectl get pods", "posix", []),
        ("wsl --list --verbose", "powershell", []),
        ("Invoke-Command -ScriptBlock { Get-Disk }", "powershell", []),
        ("psexec -s cmd", "cmd", []),
        ('echo "ssh tb07"', "posix", []),
    ],
)
def test_hops(command: str, family: ShellFamily, hops: list[tuple[str, str, bool]]) -> None:
    assert _hops(command, family) == hops


@pytest.mark.parametrize(
    "command",
    [
        'sshpass -p pw ssh tb07 "nvme format /dev/nvme0n1"',
        "autossh -M 0 tb07 'nvme format /dev/nvme0n1'",
        'gcloud compute ssh vm1 --command "sudo nvme format /dev/nvme0n1"',
    ],
)
def test_commands_through_ssh_wrappers_are_remote(command: str) -> None:
    risk = classify_command(command)
    assert [h.kind for h in risk.hops] == ["remote"]
    assert risk.destructive and risk.target_unknown and risk.targets == ("/dev/nvme0n1",)


def test_hops_do_not_change_the_risk_level() -> None:
    risk = classify_command("ssh tb07")
    assert risk.hops == (Hop("remote", "ssh", True),)
    assert risk.ops == () and not risk.destructive and risk.level == "normal"
    risk = classify_command("docker exec lab nvme format /dev/nvme0n1")
    assert risk.destructive and risk.target_unknown and risk.targets == ("/dev/nvme0n1",)


def test_ops_after_a_remote_script_block_have_unknown_targets() -> None:
    command = "Invoke-Command -ComputerName lab -ScriptBlock { Clear-Disk -Number 2 -RemoveData }"
    risk = classify_command(command, "powershell")
    assert risk.destructive and risk.target_unknown


def test_wsl_ops_keep_their_targets() -> None:
    risk = classify_command("wsl -e blkdiscard -f /dev/sdc", "powershell")
    assert risk.hops == (Hop("container", "wsl", False),)
    assert risk.targets == ("/dev/sdc",) and not risk.target_unknown


def test_hops_survive_analysis_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(commands_module, "check", boom)
    risk = classify_command("ssh tb07 'wipefs -a /dev/sdb'")
    assert risk.reasons == ["판정 불가: 내부 오류(ValueError)"]
    assert risk.hops == (Hop("remote", "ssh", False),)


@pytest.mark.parametrize(
    "command",
    [
        'ssh -o RemoteCommand="nvme format /dev/nvme0n1" lab',
        "ssh -oRemoteCommand='nvme format /dev/nvme0n1' lab",
        "ssh -o remotecommand='nvme format /dev/nvme0n1' lab",
        "ssh -o 'RemoteCommand nvme format /dev/nvme0n1' lab",
        "ssh -o 'RemoteCommand = \"nvme format /dev/nvme0n1\"' lab",
        "ssh -vo RemoteCommand='nvme format /dev/nvme0n1' lab",
        "autossh -M 0 -o RemoteCommand='nvme format /dev/nvme0n1' lab",
        "sshpass -p pw ssh -o RemoteCommand='nvme format /dev/nvme0n1' lab",
    ],
)
def test_ssh_remote_command_option_is_the_remote_command(command: str) -> None:
    risk = classify_command(command)
    assert [(h.kind, h.interactive) for h in risk.hops] == [("remote", False)]
    assert risk.destructive and risk.target_unknown and risk.targets == ("/dev/nvme0n1",)
    assert all(reason.endswith("(원격·컨테이너 안)") for reason in risk.reasons)


def test_ssh_remote_command_option_edge_cases() -> None:
    # 값을 모르면 묻는다.
    risk = classify_command("ssh -o RemoteCommand=$CMD lab")
    assert risk.destructive and risk.reasons == ["판정 불가: ssh RemoteCommand 값을 알 수 없음"]
    # `none`은 명령이 없는 것이고, 셸 하나면 대화형이거나 표준 입력을 읽는다.
    assert _hops("ssh -o RemoteCommand=none lab") == [("remote", "ssh", True)]
    assert _hops("ssh -t -o RemoteCommand=bash lab") == [("remote", "ssh", True)]
    risk = classify_command("echo 'wipefs -a /dev/sdb' | ssh -o RemoteCommand=bash lab")
    assert risk.hops == (Hop("remote", "ssh", False),)
    assert risk.targets == ("/dev/sdb",) and risk.target_unknown
    # 다른 설정 값은 원격 명령이 아니다.
    risk = classify_command("ssh -o SendEnv='nvme format /dev/nvme0n1' lab")
    assert not risk.destructive
    assert _hops("ssh -o RemoteCommand='ls /' lab") == [("remote", "ssh", False)]


def test_ssh_local_command_options_run_on_this_machine() -> None:
    for command in (
        "ssh -o ProxyCommand='wipefs -a /dev/sdb' lab",
        "ssh -o PermitLocalCommand=yes -o LocalCommand='wipefs -a /dev/sdb' lab",
    ):
        risk = classify_command(command)
        assert risk.targets == ("/dev/sdb",) and not risk.target_unknown
        assert risk.hops == (Hop("remote", "ssh", True),)
    # ProxyCommand 안의 ssh는 통로라서 hop으로 적지 않는다.
    risk = classify_command("ssh -o ProxyCommand='ssh -W %h:%p jump' lab uptime")
    assert risk.hops == (Hop("remote", "ssh", False),) and risk.ops == ()


@pytest.mark.parametrize(
    ("command", "hops", "tool"),
    [
        # `--`는 옵션의 끝이다. 다음 인수가 컨테이너·이미지·인스턴스다.
        (
            "docker exec -- c ssh host 'nvme format /dev/nvme0n1'",
            [("container", "docker exec", False), ("remote", "ssh", False)],
            "nvme format",
        ),
        ("docker exec -- c wipefs -a /dev/sdb", [("container", "docker exec", False)], "wipefs"),
        (
            "docker run --rm -- img wipefs -a /dev/sdb",
            [("container", "docker run", False)],
            "wipefs",
        ),
        (
            "docker compose exec -- app wipefs -a /dev/sdb",
            [("container", "docker compose exec", False)],
            "wipefs",
        ),
        ("lxc exec -- c wipefs -a /dev/sdb", [("container", "lxc exec", False)], "wipefs"),
        # 하위 명령 앞의 전역 옵션.
        (
            "kubectl -n prod exec pod -- wipefs -a /dev/sdb",
            [("container", "kubectl exec", False)],
            "wipefs",
        ),
        (
            "docker -H tcp://lab:2375 exec c wipefs -a /dev/sdb",
            [("container", "docker exec", False)],
            "wipefs",
        ),
        (
            "docker compose -f a.yml exec app wipefs -a /dev/sdb",
            [("container", "docker compose exec", False)],
            "wipefs",
        ),
        (
            "podman --remote container exec c wipefs -a /dev/sdb",
            [("container", "podman exec", False)],
            "wipefs",
        ),
        (
            "lxc --project p exec c -- wipefs -a /dev/sdb",
            [("container", "lxc exec", False)],
            "wipefs",
        ),
        (
            "gcloud --project p beta compute ssh vm -- wipefs -a /dev/sdb",
            [("remote", "gcloud compute ssh", False)],
            "wipefs",
        ),
    ],
)
def test_wrapper_option_parsing(command: str, hops: list[tuple[str, str, bool]], tool: str) -> None:
    risk = classify_command(command)
    assert _hops(command) == hops
    assert [op.tool for op in risk.ops] == [tool]
    assert risk.destructive and risk.target_unknown


def test_wrapper_global_options_keep_interactive_and_non_hops() -> None:
    assert _hops("kubectl --context lab exec -it pod -- bash") == [
        ("container", "kubectl exec", True)
    ]
    assert _hops("docker exec -it -- lab bash") == [("container", "docker exec", True)]
    assert _hops("virsh -c qemu:///system console vm1") == [("container", "virsh console", True)]
    for command in ("docker build -t run .", "docker -H tcp://lab:2375 ps", "kubectl -n x get po"):
        assert _hops(command) == []


@pytest.mark.parametrize(
    ("command", "remote"),
    [
        # 짧은 옵션 묶음은 왼쪽부터 읽는다: 값을 받는 글자 뒤의 글자는 그 값이다.
        ("sshpass -vfpasswd ssh lab 'wipefs -a /dev/sdb'", True),
        ("sshpass -vp pw ssh lab 'wipefs -a /dev/sdb'", True),
        ("sudo -Euroot wipefs -a /dev/sdb", False),
        ("sudo -Eu root wipefs -a /dev/sdb", False),
        ("timeout -s9 10 wipefs -a /dev/sdb", False),
        ("timeout -vk5 10 wipefs -a /dev/sdb", False),
        ("nice -n10 wipefs -a /dev/sdb", False),
    ],
)
def test_bundled_short_options(command: str, remote: bool) -> None:
    risk = classify_command(command)
    assert risk.destructive and risk.targets == ("/dev/sdb",)
    assert risk.target_unknown == remote
    assert [h.kind for h in risk.hops] == (["remote"] if remote else [])


def test_bundled_short_options_keep_their_meaning() -> None:
    # `-iu root`의 `-i`는 로그인 셸이다: 표준 입력을 명령으로 읽는다.
    risk = classify_command("echo 'wipefs -a /dev/sdb' | sudo -iu root")
    assert risk.targets == ("/dev/sdb",)
    # xargs `-0I%`의 `%`는 자리표시다.
    risk = classify_command("printf '/dev/sdb\\0' | xargs -0I% wipefs -a %")
    assert risk.destructive and risk.target_unknown
    risk = classify_command("ls | xargs --replace=% wipefs -a %")
    assert risk.destructive and risk.target_unknown


# --- 결과 모양


def test_reasons_are_specific_and_unique() -> None:
    risk = classify_command("nvme format /dev/nvme0n1")
    assert risk.ops == (
        DeviceOp("nvme format", "nvme format: 미디어 포맷(데이터 삭제)", ("/dev/nvme0n1",)),
    )
    # 같은 op는 한 번만 남긴다.
    risk = classify_command("wipefs -a /dev/sdb; wipefs -a /dev/sdb; wipefs -a /dev/sdc")
    assert risk.reasons == ["wipefs: 파일 시스템/파티션 시그니처 삭제"]
    assert risk.targets == ("/dev/sdb", "/dev/sdc")
    assert len(risk.ops) == 2


def test_command_risk_properties() -> None:
    assert CommandRisk().level == "normal" and not CommandRisk().destructive
    op = undecidable("시험")
    assert op == DeviceOp("?", "판정 불가: 시험", (), True)
    risk = CommandRisk((op,))
    assert risk.level == "destructive" and risk.target_unknown and risk.targets == ()


# --- 한도·오류·성능


def _nested_bash(command: str, levels: int) -> str:
    for _ in range(levels):
        command = 'bash -c "' + command.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return command


@pytest.mark.parametrize(
    "command",
    [
        "a" * (MAX_COMMAND_CHARS + 1),
        _nested_bash("echo a b", 8),
        "shred " + "$(" * 40 + "echo x" + ")" * 40,
    ],
    ids=["입력 크기", "래퍼 중첩", "치환 중첩"],
)
def test_limits_are_undecidable(command: str) -> None:
    risk = classify_command(command)
    assert risk.destructive and risk.target_unknown
    assert any(reason.startswith("판정 불가") for reason in risk.reasons), risk.reasons


def test_internal_errors_do_not_log_the_command(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_: object) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(commands_module, "check", boom)
    classify_command("sshpass -p s3cret ssh tb07 'wipefs -a /dev/sdb'")
    assert "ValueError" in caplog.text
    assert "s3cret" not in caplog.text


def test_internal_errors_are_undecidable(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(commands_module._Analyzer, "command", boom)
    risk = classify_command("ls")
    assert risk.reasons == ["판정 불가: 내부 오류(ValueError)"]


@pytest.mark.parametrize(
    "command",
    [
        "",
        " ",
        "\x00",
        "'",
        '"',
        "`",
        "$(",
        "${",
        "<<",
        "<<EOF",
        "@'",
        "%",
        "^",
        "(((",
        ")))",
        "{",
        "}",
        "|",
        "||&&;;",
        "\\",
        "for",
        "case x in",
        "if [",
        "$((",
        "@(",
        "&",
        "& ;",
    ],
)
def test_malformed_input_never_raises(command: str) -> None:
    for family in ("posix", "powershell", "cmd"):
        risk = classify_command(command, family)
        assert not any(reason.startswith("판정 불가: 내부") for reason in risk.reasons)


def _classify_all_families(command: str) -> None:
    for family in ("posix", "powershell", "cmd"):
        classify_command(command, family)


# 개편 전 성능 시험의 병적 입력. 분류는 이벤트 루프에서 동기로 돈다.
_LARGE_INPUTS = {
    "tee 반복": "tee " * 2000,
    "tee 반복 + 이어쓰기": "tee " * 2000 + "\\\n",
    "xargs + tee 반복": "xargs " + "tee " * 2000,
    "cd 700개": "".join(f"cd /dev/a{n};" for n in range(700)),
    "cd 350개 + tee 반복": "".join(f"cd /dev/a{n};" for n in range(350)) + "tee " * 1000,
    "긴 cd 접두": "cd /dev/" + "a" * 5000 + "|" + "a " * 2490,
    "긴 cd 접두 + tee": "cd /dev/" + "a" * 200 + "|" + "tee " * 2400,
    "cd 옵션 반복": "cd -;" * 2000,
    "대입 + format 200": "a= " * 2860 + "format " * 200,
    "이어쓰기 + 대입 + format": "\\\n`\n^\n" + "a= " * 3051 + "format\t" * 120,
    "치환 중첩": "$(" * 3000 + ")" * 3000,
    "중괄호": "{" * 8000,
    "괄호": "(" * 10000,
    "PowerShell 파이프": "Get-Disk | " * 900 + "Clear-Disk",
    "cmd for 목록": "for %d in (" + "a " * 4000 + ") do format %d:",
    "here-document": "cat <<E\n" * 1200,
}


@pytest.mark.parametrize("command", _LARGE_INPUTS.values(), ids=_LARGE_INPUTS.keys())
def test_large_inputs_finish_quickly(command: str) -> None:
    started = time.perf_counter()
    _classify_all_families(command)
    assert time.perf_counter() - started < 1.0


def test_a_10k_script_takes_tens_of_milliseconds() -> None:
    lines = [
        "sudo nvme smart-log /dev/nvme0 -o json > out/smart.json",
        "for d in /dev/nvme{0..3}n1; do fio --name=r --filename=$d --rw=randread; done",
        "dd if=/dev/nvme0n1 of=lba0.bin bs=4096 count=8",
        'DEV=/dev/nvme1n1; [ -b "$DEV" ] && sudo blkdiscard -f "$DEV"',
    ]
    script = "\n".join(lines * 100)[:10_000]
    classify_command(script)  # 정규식 컴파일 등 첫 호출 비용을 뺀다
    started = time.perf_counter()
    risk = classify_command(script)
    assert time.perf_counter() - started < 0.1
    assert risk.targets == ("/dev/nvme1n1",)


def test_rule_priority_and_remote_operation_order() -> None:
    risk = classify_command(
        "nvme list /dev/sda; mkfs.ext4 /dev/sdb; mytool /dev/sdc; ssh host dd of=/dev/sda"
    )
    assert risk == CommandRisk(
        ops=(
            DeviceOp("mkfs.ext4", "mkfs.ext4: 파일 시스템 생성(기존 데이터 삭제)", ("/dev/sdb",)),
            DeviceOp(
                "mytool",
                "mytool: 장치 경로를 인수로 받는 실행(내부는 분석하지 않음)",
                ("/dev/sdc",),
                argument_only=True,
            ),
            DeviceOp("dd", "dd of=: 장치에 직접 쓰기 (원격·컨테이너 안)", ("/dev/sda",), True),
        ),
        hops=(Hop("remote", "ssh", False),),
    )


def test_windows_rule_sources_and_reasons() -> None:
    risk = classify_command("Get-Disk 3 | Clear-Disk; format E:", "powershell")
    assert risk.ops == (
        DeviceOp("Clear-Disk", "Clear-Disk: 디스크 초기화(데이터 삭제)", ("disk:3",)),
        DeviceOp("format", "format: 볼륨 포맷", ("E:",)),
    )
