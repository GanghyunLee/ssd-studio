from __future__ import annotations

import base64
import time

import pytest

from ssd_studio.models import ShellFamily
from ssd_studio.safety import classify_command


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
    ("sedutil-cli --yesIreallywanttoERASEALLmydatausingthePSID PSID /dev/nvme0", "posix"),
    # 연결·래퍼
    ("ls && nvme format /dev/nvme0n1", "posix"),
    ("cd /tmp; wipefs -a /dev/sdb", "posix"),
    ('bash -c "nvme format /dev/nvme0n1"', "posix"),
    ("ssh lab 'sudo nvme format /dev/nvme0n1'", "posix"),
    ("wsl -d Ubuntu -- sudo blkdiscard /dev/sdb", "posix"),
    ("echo /dev/sdb | xargs wipefs -a", "posix"),
    ("docker exec c nvme format /dev/nvme0n1", "posix"),
    ('echo "nvme format /dev/nvme0n1" | sh', "posix"),
    ('echo "a; nvme format"', "posix"),  # 문서화된 보수적 분류
    ("x=$(nvme format /dev/nvme0n1)", "posix"),
    # Windows
    ("dd if=x of=\\\\.\\PhysicalDrive1", "posix"),
    ("Format-Volume -DriveLetter E", "powershell"),
    ("Get-Disk 1 | Clear-Disk -RemoveData -Confirm:$false", "powershell"),
    ("Initialize-Disk -Number 2 -PartitionStyle GPT", "powershell"),
    ("Remove-Partition -DiskNumber 1 -PartitionNumber 2", "powershell"),
    ("New-Partition -DiskNumber 1 -UseMaximumSize", "powershell"),
    ("Update-StorageFirmware -FriendlyName X -ImagePath fw.bin -SlotNumber 1", "powershell"),
    ("[System.IO.File]::OpenWrite('\\\\.\\PhysicalDrive2')", "powershell"),
    (f"powershell -NoProfile -EncodedCommand {_encoded('Clear-Disk -Number 1')}", "powershell"),
    ("format E: /FS:NTFS /Q /Y", "cmd"),
    ("diskpart /s wipe.txt", "cmd"),
    ("type script.txt | diskpart", "cmd"),
    ('cmd /c "diskpart /s x.txt"', "cmd"),
    # 변수 대상(값을 알 수 없으므로 장치일 수 있다)
    ("DEV=/dev/nvme0n1; dd if=fw.img of=$DEV", "posix"),
    ('dd if=fw.img of="${DEV}" bs=1M', "posix"),
    ("cat img > $DEV", "posix"),
    ('cat img >"${DISK}"', "posix"),
    ("shred $DEV", "posix"),
    ("shred -n 3 -z ${DISK}p1", "posix"),
    ("echo x | tee $TARGET", "posix"),
    ("cp image.bin $DEV", "posix"),
    ("ddrescue -f /dev/sda $DST map.log", "posix"),
    ("ddrescue -f -b 4096 /dev/sda /dev/sdb map.log", "posix"),
    ("dd if=x of=/dev/$DISK", "posix"),
    ("$d='\\\\.\\PhysicalDrive1'; Get-Content img -Raw > $d", "powershell"),
    ("Get-Content img > $env:DISK", "powershell"),
    ("type img > %DISK%", "cmd"),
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
    ("fio --filename=/dev/nvme0n1 --name=pre --rw=write --name=rd --rw=randread", "posix"),
    ("for rw in read randwrite; do fio --rw=$rw --filename=/dev/nvme0n1; done", "posix"),
    ("fio --rw=$RW --filename=$DEV", "posix"),
    ("fio -rw=write -filename=/dev/nvme0n1 -name=x", "posix"),
    ("fio --readwrite=write --filename=/dev/nvme0n1", "posix"),
    ("fio --rw randwrite --filename /dev/nvme0n1", "posix"),
    ("fio --rw=trimwrite --filename=/dev/sda", "posix"),
    ("pipx run fio --rw=write --filename=/dev/sda", "posix"),
    ("apt install fio && fio job.fio", "posix"),
    # sysfs·sysrq 쓰기
    ("echo 1 > /sys/class/nvme/nvme0/reset_controller", "posix"),
    ("echo 1 > /sys/class/nvme/nvme0/rescan_controller", "posix"),
    ("echo 1 > /sys/bus/pci/rescan", "posix"),
    ("echo 1 > /sys/block/sdb/device/delete", "posix"),
    ("echo 1 > /sys/bus/pci/devices/0000:01:00.0/remove", "posix"),
    ("echo 1 > /sys/bus/pci/devices/0000:01:00.0/reset", "posix"),
    ("echo 1 | sudo tee /sys/bus/pci/devices/0000:01:00.0/remove", "posix"),
    ("sudo sh -c 'echo 1 > /sys/bus/pci/rescan'", "posix"),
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
    ("Set-Disk -Number 1 -IsReadOnly $false", "powershell"),
    ("Set-Partition -DriveLetter E -NewDriveLetter F", "powershell"),
    ("Resize-Partition -DriveLetter E -Size 10GB", "powershell"),
    ("Reset-PhysicalDisk -FriendlyName X", "powershell"),
    # 오탐 예외가 실제 쓰기를 놓치지 않는다
    ("awk '{print > \"/dev/sda\"}' file", "posix"),
    ("bash -c 'cat img > $DEV'", "posix"),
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
    ("echo x | sudo tee $(cat target)", "posix"),
    ("echo $(nvme format /dev/nvme0n1)", "posix"),
    ("dd if=$(cat src) of=/dev/sda", "posix"),
    ("cp image.bin `cat target`", "posix"),
    ("ddrescue -f /dev/sda $(cat dst) map.log", "posix"),
    ("fio --rw=write --filename=$(cat dev)", "posix"),
    ("dd if=x of=${DEV:-/dev/sda}", "posix"),
    ("dd if=x of=\\\\.\\PhysicalDrive$(n)", "posix"),
    ("dd if=x of=\\\\.\\Volume{1234-5678}", "posix"),
    ("Get-Content img -Raw > $($env:DISK)", "powershell"),
    ("ls /dev/sd? | xargs shred -n1", "posix"),
    ("ls /dev/sd? | xargs -I % dd if=/dev/zero of=%", "posix"),
    ("ls /dev/sd? | xargs -d '\\n' -P 4 -I % dd if=/dev/zero of=%", "posix"),
    ("ls | xargs -I dev dd if=/dev/zero of=/dev/sda", "posix"),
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
    ("Write-Output 'Clear-Disk -Number 1' | ForEach-Object { iex $_ }", "powershell"),
    # /dev·/sys로 이동한 뒤의 상대 경로 대상
    ("cd /dev && dd if=x of=sda", "posix"),
    ("cd /dev; echo x > nvme0n1", "posix"),
    ("cd /sys/block/sdb/device && echo 1 > delete", "posix"),
    ("cd /dev/disk/by-id/usb-Foo\\x20Bar && dd if=x of=sda", "posix"),
    # 치환 안에 괄호가 있어도 대상이 사라지지 않는다. 중첩 한도를 넘으면 판정 불가
    ("shred $(jq -r '.d[] | select(.t==\"nvme\") | .path' x.json)", "posix"),
    ("cat img | tee $(findmnt -no SOURCE / | sed 's/\\(p\\)\\?[0-9]*$//')", "posix"),
    ("cp image.bin $(awk '{print substr($1,1)}' f)", "posix"),
    ("echo 0 > $(python3 -c 'print(\"/dev/sda\")')", "posix"),
    ("cat img > $(printf '/dev/%s' sd$((0+1)))", "posix"),
    ("shred $( (echo /dev/sda) )", "posix"),
    ("dd if=$(ls -1 | head -n $((1+0))) of=/dev/sda", "posix"),
    ("shred " + "$(" * 40 + "echo /dev/sda" + ")" * 40, "posix"),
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
    ("lsblk -dno NAME | xargs -I % sudo sh -c 'cat img > %'", "posix"),
    ("echo /dev/sda | xargs shred -n1 /tmp/$(hostname).bin", "posix"),
    ("ls /dev/sd? | xargs tee /tmp/$(date +%s).log", "posix"),
    ("echo /dev/sda | xargs shred /tmp/{a,b}", "posix"),
    # 도구 이름에 붙은 빈 치환
    ("wipefs$() -a /dev/sda", "posix"),
    ("wipefs`` -a /dev/sda", "posix"),
    ("blkdiscard$(true) /dev/sda", "posix"),
    # 치환·프로세스 치환의 결과를 명령으로 실행, 괄호·중괄호 안의 셸로 파이프
    ("echo 'Clear-Disk -Number 1' | ForEach-Object {iex $_}", "powershell"),
    ("echo 'Clear-Disk -Number 1' |%{iex $_}", "powershell"),
    ('eval "$(echo nvme format /dev/nvme0n1)"', "posix"),
    ('bash -c "$(echo nvme format /dev/nvme0n1)"', "posix"),
    ("bash <(echo nvme format /dev/nvme0n1)", "posix"),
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
    ("bash < <(echo nvme format /dev/nvme0n1)", "posix"),
    ('tee ">" /dev/sda', "posix"),
    ("cp img \\\\.\\PhysicalDrive1>log", "powershell"),
    # 앞 세그먼트의 짝 없는 따옴표(here-document 본문, 따옴표 밖 `\'`)가 리디렉션을 가리지 않는다
    ("cat <<EOF > notes.txt\ndon't\nEOF\necho x > $DEV", "posix"),
    ("echo it\\'s; cp img /dev/sdb 2>/dev/null", "posix"),
    ("echo it\\'s; echo x > $DEV", "posix"),
    ("echo 'it''s' > /dev/sda", "posix"),
    # 래퍼에 넘긴 따옴표 문자열의 둘째 문장 이후 리디렉션(따옴표는 세그먼트 안에서 센다)
    ('sudo sh -c "sync; cat img > $DEV"', "posix"),
    ('sudo sh -c "umount $DISK*; zcat img.gz > $DISK; sync"', "posix"),
    ('sudo bash -c "cd /tmp && zcat fw.img.gz > $DISK"', "posix"),
    ('su -c "sync; echo x > $DEV"', "posix"),
    ('eval "sync; cat img > $DEV"', "posix"),
    ('echo "sync; cat img > $DEV" | sh', "posix"),
    ('bash <<< "sync; cat img > $DEV"', "posix"),
    ("ssh root@host 'cd /tmp && cat img > $DEV && sync'", "posix"),
    # 따옴표 안의 구분자 뒤에 오는 따옴표 밖 리디렉션(줄 전체 따옴표 상태도 함께 본다)
    ('cat "fw (1).img" > $DEV', "posix"),
    ('zcat "a&b.img.gz" > $DISK', "posix"),
    ('xz -dc "image (final).img.xz" > $DISK', "posix"),
    ('echo "sync; done" > $DEV', "posix"),
    ('sudo sh -c "sync; echo done" > $DEV', "posix"),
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
        "fio --name=r --filename=/dev/nvme0n1 --rw=randread --output-format=json > result.json",
        "posix",
    ),
    (
        "sudo fio --name=r --filename=/dev/nvme0n1 --rw=read --bs=1M --direct=1 2>&1 | tee fio.log",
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
]

# 변형을 만들기 전의 사전 작업(cd 변형, 셸 파이프 검사)도 작업량 한도 안에서 끝난다.
_PREWORK_INPUTS = {
    "긴 cd 접두": "cd /dev/" + "a" * 5000 + "|" + "a " * 2490,
    "긴 cd 접두(이모지)": "cd /dev/" + "\U0001f600" * 5000 + "|" + "a " * 2490,
    "cd 옵션 반복": "cd -;" * 2000,
    "cd 4곳 + 이어쓰기": "cd /dev;cd /sys;cd /proc;cd /dev/x|" + "a " * 4970 + "\\\n`\n^\n",
}

# format이 많으면 명령 자리 판정(앞 토큰 훑기)이 토큰 목록마다 한 번이어야 한다.
_MANY_FORMATS = {
    "대입 + format 60": "a= " * 3190 + "format " * 60,
    "대입 + format 200": "a= " * 2860 + "format " * 200,
    "이어쓰기 + 대입 + format 120": "\\\n`\n^\n" + "a= " * 3051 + "format\t" * 120,
}


@pytest.mark.parametrize("command", _MANY_FORMATS.values(), ids=_MANY_FORMATS.keys())
def test_format_command_position_is_computed_once(command: str) -> None:
    assert len(command) <= 10_000
    started = time.perf_counter()
    _classify_all_families(command)
    assert time.perf_counter() - started < 1.5


@pytest.mark.parametrize("command", _PREWORK_INPUTS.values(), ids=_PREWORK_INPUTS.keys())
def test_variant_prework_is_bounded(command: str) -> None:
    assert len(command) <= 10_000
    started = time.perf_counter()
    _classify_all_families(command)
    assert time.perf_counter() - started < 1.0


def _classify_all_families(command: str) -> None:
    for family in ("posix", "powershell", "cmd"):
        classify_command(command, family)


# 분류는 이벤트 루프에서 동기로 돈다. 큰 입력은 예산을 넘으면 멈추고 파괴적으로 본다.
_LARGE_INPUTS = {
    "tee 반복": "tee " * 2000,
    "tee 반복 + 이어쓰기": "tee " * 2000 + "\\\n",
    "xargs + tee 반복": "xargs " + "tee " * 2000,
    "cd 700개": "".join(f"cd /dev/a{n};" for n in range(700)),
    "cd 350개 + tee 반복": "".join(f"cd /dev/a{n};" for n in range(350)) + "tee " * 1000,
    "40,000자": "tee " * 10_000,
    "치환 중첩": "$(" * 3000 + ")" * 3000,
    "중괄호": "{" * 8000,
}


@pytest.mark.parametrize("command", _LARGE_INPUTS.values(), ids=_LARGE_INPUTS.keys())
def test_large_inputs_finish_quickly(command: str) -> None:
    started = time.perf_counter()
    _classify_all_families(command)
    assert time.perf_counter() - started < 2.0


def _nested_bash(command: str, levels: int) -> str:
    for _ in range(levels):
        command = 'bash -c "' + command.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return command


def test_undecidable_inputs_are_destructive() -> None:
    for command in (
        "tee " * 10_000,
        "".join(f"cd /dev/a{n};" for n in range(700)),
        "shred " + "$(" * 40 + "echo x" + ")" * 40,
        _nested_bash("echo a b", 8),
    ):
        risk = classify_command(command)
        assert risk.destructive, command[:80]
        assert any(reason.startswith("판정 불가") for reason in risk.reasons), risk.reasons


@pytest.mark.parametrize(("command", "family"), DESTRUCTIVE)
def test_destructive(command: str, family: ShellFamily) -> None:
    risk = classify_command(command, family)
    assert risk.destructive, command
    assert risk.reasons


@pytest.mark.parametrize(("command", "family"), NORMAL)
def test_normal(command: str, family: ShellFamily) -> None:
    risk = classify_command(command, family)
    assert not risk.destructive, (command, risk.reasons)
    assert risk.reasons == []


def test_reasons_are_specific_and_unique() -> None:
    assert classify_command("nvme format /dev/nvme0n1").reasons == [
        "nvme format: 미디어 포맷(데이터 삭제)"
    ]
    # 같은 이유가 여러 번 나와도 한 번만 남긴다.
    risk = classify_command("wipefs -a /dev/sdb; wipefs -a /dev/sdb")
    assert risk.reasons == ["wipefs: 파일 시스템/파티션 시그니처 삭제"]
