# Linux NVMe 실시간 수집기 (실험용)

SSH로 연결한 Linux 테스트 PC에서 **한 PCIe 컨트롤러**의 관리 명령과 완료 응답을 관찰해 [동결건조 규칙](../../docs/architecture-vm.md#556-ssd-동결건조)으로 가져온다. 다른 프로세스나 Linux 드라이버가 이미 보내는 요청을 기록한다. 모듈과 변환기는 SSD에 명령을 보내지 않는다. Studio의 SSH 기본 정보 조회와 독립적으로, 관리자가 테스트 PC에서 직접 모듈을 로드하고 제거한다.

## 수집 범위

- 기본 재생 후보는 Identify(CNS 0~3), SMART/Health(LID 2), Firmware Slot(LID 3)이다. **장치 일련번호, 네임스페이스 식별자와 제조사 데이터가 포함될 수 있다.** Security Send/Receive, 일반 블록 데이터는 기록하지 않는다. I/O 큐는 Read, Write, 나머지 명령의 완료 횟수만 센다. 재시도와 오류 완료도 포함되므로 SMART 카운터와 다를 수 있다.
- Format NVM(0x80), Sanitize(0x84), Set/Get Features, Firmware Download·Commit 등 나머지 관리 명령은 관측 정보만 남긴다. 데이터 버퍼와 펌웨어 이미지는 복사하지 않는다. `observations`에는 opcode·NSID·CDW10~15별로 횟수와 마지막 완료의 status·result(DW0)를 저장한다. 성공 응답을 재생하는 규칙으로 바꾸지 않는다. **실제 호스트에서 다른 도구가 수행한 포맷·삭제의 효과는 그대로 발생한다.** 수집 시험을 위해 이 명령을 실행할 필요는 없다.
- 필요할 때만 모듈 로드 시 `vendor=1`을 추가한다. Host·Controller Telemetry(LID 7·8), Vendor 로그(LID 0xc0 이상), Vendor 관리 명령(opcode 0xc0 이상)의 **Send 입력, Receive 응답과 무전송 결과**를 포함한다. 양방향 Vendor 명령과 Vendor Feature(FID 0xc0 이상)는 관측 정보만 기록한다. 입력과 로그에 비밀 정보나 사용자 데이터가 섞일 수 있으므로 격리된 시험 환경에서만 사용한다.
- Linux 6.12 [PCI 드라이버](https://github.com/torvalds/linux/blob/v6.12/drivers/nvme/host/pci.c)의 DMA 매핑 해제 후 호출되는 [코어](https://github.com/torvalds/linux/blob/v6.12/drivers/nvme/host/core.c)의 `nvme_complete_rq`와 `nvme_complete_batch_req`에 Kprobe를 설치한다. 완료 시 요청 객체에서 명령·결과와 수신 데이터를 읽는다. SQE의 DMA 주소는 지운다. CQE는 드라이버가 보관한 result와 status, 명령의 CID로 재구성하며 SQID·SQ Head·phase는 0이다. Studio는 result의 DW0만 재생한다. PCIe 원본 패킷, AER 전용 경로, VFIO, SPDK, NVMe-oF는 관찰하지 못한다.
- `vendor=1`이면 `nvme_setup_cmd` 진입 시 DMA 매핑 전 단방향 Vendor Send(하위 두 비트 01) 입력을 관리 큐 태그별 임시 버퍼에 복사한다. 같은 컨트롤러의 관리 큐 태그·요청 객체·예상 CID·opcode·NSID·CDW10~15·길이가 일치한 완료와 연결한다. 제출 준비 이후 호출자가 입력을 바꾸면 실제 전송 바이트와 다를 수 있다. 완료가 없는 시도와 불완전한 입력은 내보내지 않는다. DMA 매핑 실패로 인한 `nvme_cleanup_cmd`를 수집 종료 전에 확인하면 임시 기록을 무효화한다. 이 시도는 세션 용량이나 누락 횟수에 포함하지 않으며, 재시도 시 새 입력을 복사한다. 종료 시점까지 완료 또는 정리가 확인되지 않은 Send는 누락으로 집계한다. 테스트 프로그램의 명령이 모두 끝난 뒤 수집을 종료한다.
- Kprobe는 다른 컨트롤러의 요청 경로에도 호출되므로 성능에 영향을 줄 수 있다. 로드할 때 선택한 PCI 장치 객체와 처음 관찰한 NVMe 컨트롤러에 고정한다. 같은 PCI 장치가 드라이버 재연결로 다른 컨트롤러가 되면 새 명령을 기록하지 않고 누락으로 표시한다. 테스트 중에는 장치를 교체하거나 드라이버를 분리하지 않는다. 실제 SSD·운영 커널에서 모듈 로드는 별도 검증이 필요하다.

## 준비

Linux 6.12 x86-64, nvme-pci, 모듈 로드·제거 지원, CONFIG_KPROBES, CONFIG_DEBUG_FS, 마운트된 debugfs가 필요하다. 커널 내부 구조에 의존한다. **실행 중인 커널과 정확히 일치하는 소스·설정·빌드 결과(Module.symvers 포함)** 를 사용한다. 헤더 패키지에 `drivers/nvme/host/nvme.h`가 없으면 아래처럼 전체 소스 경로를 지정한다. 모듈 서명이나 시스템 보안 정책에 의해 사용이 차단되면 중단한다.

```sh
cd packaging/nvme-collector
make -C "/lib/modules/$(uname -r)/build" M="$PWD" NVME_SRC=/path/to/matching/linux modules
```

## 수집

1. SSH 테스트 PC에서 장치를 확인한다. 아래 `nvme0`과 `0000:01:00.0`은 예시다. 시스템 디스크를 피하고 모델·일련번호와 PCI 주소를 대조한다.

   ```sh
   cat /sys/class/nvme/nvme0/{model,serial,transport}
   readlink -f /sys/class/nvme/nvme0/device
   ```

2. 권한이 있는 관리자가 검증한 모듈을 로드하고, 관찰할 프로그램을 실행한다. 예를 들어 같은 컨트롤러에서 평소 사용하는 읽기 전용 SMART 조회를 두 번 수행한다.

   ```sh
   sudo insmod ./ssd_capture.ko bdf=0000:01:00.0
   sudo cat /sys/module/ssd_capture/parameters/{session_id,stopped}
   ```

3. debugfs 스냅샷의 최초 읽기가 수집을 종료한다. 위의 매개변수 조회는 수집을 종료하지 않는다. 매번 새 32자리 소문자 16진수 `session_id`가 발급되며 `stopped`는 실행 중 N, 정지 후 Y다. Studio의 SSH 계정에 이미 debugfs 파일 읽기 권한과 CAP_SYS_ADMIN이 있으면 `POST /api/studio/ssd-profiles/collector`로 세션을 종료하고 가져올 수 있다. 로드한 주소, 세션 ID와 Vendor 설정이 일치해야 한다. Studio가 원격 권한을 높이지 않는다. 파일로 전달할 때는 아래처럼 일반 계정의 Python 3.10 이상으로 변환한다. 변환기는 저장소의 [공용 판독기](../../src/ssd_studio/services/nvme_snapshot.py)를 함께 사용한다. 신뢰하는 Linux 폴더에서 하드 링크를 지원하는 파일 시스템을 사용한다. 같은 폴더의 권한 0600 임시 파일에 쓰고 동기화와 닫기가 성공한 후에만 출력 이름을 연결한다. 기존 파일은 덮어쓰지 않는다. 쓰기 실패 후에는 같은 이름으로 다시 시도할 수 있다. 터미널에는 원시 응답을 출력하지 않는다.

   ```sh
   sudo cat /sys/kernel/debug/ssd_capture | python3 -I convert.py trace.json
   ```

   세션 한도는 16,384개 슬롯, 데이터 합계 32 MiB, 명령당 1 MiB다. Identify·Get Log Page·Vendor 읽기는 opcode·NSID·CDW10~15·요청 길이가 같으면 같은 슬롯에 마지막 완료를 기록한다. 오류일 때도 재시도를 위해 요청한 길이만큼 공간을 예약한다. 위치가 다른 Telemetry 조각, 관측 전용 명령과 무전송 명령은 각각 슬롯을 쓴다. 여러 명령으로 나눠 읽은 32 MiB 초과 로그는 여러 세션으로 나눠 합친다. 수집기가 원본 명령을 분할하지 않는다.

   전체 SMART 조회(LID 2, 시작 위치 0, 길이 512바이트)는 같은 키의 마지막 성공과 마지막 오류를 별도 슬롯에 보존한다. 가장 최근 응답이 오류여도 동적 카운터 계산에 쓸 성공 데이터를 유지하기 위해서다. 다른 읽기와 SMART 부분 조회는 성공·오류를 합쳐 한 슬롯을 쓴다.

   명령당 한도는 실제 워크로드에서 확인한다. 모듈을 제거하기 전에 아래 매개변수를 읽는다. `max_payload_bytes`는 수집 대상 관리 명령의 가장 큰 요청 바이트 수, `oversize_count`는 1 MiB를 초과해 버린 명령 수다. 한도 초과 요청도 최대값에 반영한다. 각 명령의 완료를 기준으로 한 번씩 집계한다. 관측 전용·제외 명령과 일반 I/O는 두 수치에 포함되지 않는다. 이 통계는 SSH 호스트에서만 읽을 수 있고 스냅샷 파일에는 포함되지 않는다.

   ```sh
   sudo cat /sys/module/ssd_capture/parameters/{max_payload_bytes,oversize_count}
   ```

   모듈은 세션당 기본 약 35 MiB, `vendor=1`이면 태그별 임시 버퍼를 포함해 약 67 MiB를 미리 할당한다. 요청 버퍼의 수명 때문에 Send 제출 준비 또는 Receive 완료 경로에서 최대 1 MiB를 복사한다. Send 완료 시에는 일치하는 임시 입력을 세션 저장소에 복사한다. 복사하는 동안 전체 관리 큐 기록 잠금을 해제하지만 인터럽트 처리 시간이 늘어날 수 있다. 요청이 1024개보다 많은 페이지 조각으로 구성되었거나 같은 읽기 키의 복사가 끝나기 전에 다른 CPU에서 재완료되면 해당 명령을 누락으로 표시한다. 성능 측정용 워크로드에서는 먼저 부하 영향을 확인한다.

   중복을 정리한 기록은 마지막 완료를 관측한 순서로 내보낸다. 같은 범위의 SMART 요청이 RAE=0, 1, 0 순서로 완료되면 RAE=1 응답 뒤에 마지막 RAE=0 응답이 온다. Send는 완료마다 한 슬롯을 사용한다. Studio가 규칙을 만들 때 입력 바이트까지 일치하는 Send는 마지막 응답만 남긴다.

   `skipped`는 지원 범위 밖 관리 명령 수다. `dropped`는 공간 부족, 취소, 컨트롤러 교체, 짝이 없는 Send, 길이 불일치 또는 표현할 수 없는 필드 등으로 인한 누락 지표다. `missed`는 호스트 전체에서 Kprobe가 놓친 호출 수다. 뒤 두 값 중 하나라도 0이 아니면 변환을 중단한다. 같은 스냅샷을 다시 읽을 수 있다. 누락이 허용되는 경우에만 변환기에 `--allow-incomplete`를 추가한다. 이때 누락이 있으면 JSON에 `dropped`와 `missed` 두 수치를 모두 남긴다. Studio에서 파일을 가져올 때 누락 수치를 확인하고 해당 가져오기에 명시적으로 동의해야 병합할 수 있다. 파일에는 동의 여부를 저장하지 않는다. Kprobe 호출 누락이 있으면 태그 재사용 여부를 확인할 수 없어 해당 세션의 Send 입력 전체를 내보내지 않는다.

4. **변환을 실패하거나 취소했어도** 세션이 끝나면 모듈을 내려 메모리 기록을 지운다. SSH 연결 종료만으로는 수집이 멈추지 않는다.

   ```sh
   sudo rmmod ssd_capture
   ```

5. 파일을 만든 경우 신뢰하는 PC로 JSON을 안전하게 전송한다. SSD 프로파일 편집기의 **외부 명령 기록 추가**에서 파일을 열고 **규칙으로 변환해 추가**를 선택한다. 같은 장치의 기록만 합친다. 완료 관측 순서상 마지막 응답이 기존 규칙을 대체한다. 변환 후 16,384개 규칙·64 MiB 한도를 적용한다. 저장하기 전에 내용과 수집 장치를 확인한다. 관측 정보만 있는 세션은 `entries`가 비어 있으므로 재생 규칙이 생기지 않는다.

## 스냅샷 형식

`SSDTRC04` 리틀 엔디언 헤더는 8바이트 매직, uint64 카운터 6개(Read, Write, 기타 I/O, 제외, 누락, Kprobe 누락), uint32 전체 기록 수와 세션 ID 16바이트로 구성된다. 각 기록은 SQE 64바이트, CQE 16바이트, uint32 전송 길이, 필요시 데이터 순서다. 관측 전용 기록은 길이 필드가 정확히 `0x80000000`이며 뒤에 데이터가 없다. 실패한 Receive는 데이터 없이 요청 길이만 남긴다. Vendor Send는 성공과 오류 모두 요청 길이만큼의 입력을 보존한다. 이전 `SSDTRC01`~`SSDTRC03` 기록의 Send 입력은 재생하지 않는다.

## 중복 처리 검증

Linux 6.12 소스 경로를 `SRC`에 지정하고 수집기 폴더에서 실행한다. 사용자 공간에서 같은 인덱스와 커널 도구의 레드 블랙 트리로 8192회 성공·실패 교대, 용량 및 슬롯 한도, 1 MiB Telemetry와 복사 중 중복 완료, 정지 시 오류 응답 데이터 제거를 검사한다. Vendor Send는 완료 순서 역전, 오류 시 입력 보존, 태그 재사용, 제출 전 매핑 실패와 재시도, 한도 초과 단일 집계, 누락과 요청 불일치를 검사한다. 모듈과 SSD가 필요 없다.

```sh
gcc -Wall -O2 -fsanitize=address,undefined -I"$SRC/tools/include" \
    test_read_index.c "$SRC/tools/lib/rbtree.c" -o test_read_index
./test_read_index
```
