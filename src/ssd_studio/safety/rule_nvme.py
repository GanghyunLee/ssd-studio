"""nvme-cli 내장 명령과 플러그인 판정."""

from __future__ import annotations

from itertools import islice

from ssd_studio.safety.risk import DeviceOp
from ssd_studio.safety.rule_inputs import Call

# 데이터를 쓰거나 장치 상태를 바꾸는 내장 명령. 출처: nvme-cli completions/bash-nvme-completion.sh.
_NVME_DESTRUCTIVE = {
    "format": "미디어 포맷(데이터 삭제)",
    "sanitize": "Sanitize(데이터 삭제)",
    "sanitize-ns": "네임스페이스 Sanitize(데이터 삭제)",
    "write": "LBA 쓰기",
    "write-zeroes": "LBA 0 쓰기",
    "write-uncor": "LBA를 정정 불가로 표시",
    "dsm": "Dataset Management(TRIM/Deallocate)",
    "copy": "LBA 복사(쓰기)",
    "fw-download": "펌웨어 다운로드",
    "fw-commit": "펌웨어 커밋/활성화",
    "fw-activate": "펌웨어 활성화",
    "delete-ns": "네임스페이스 삭제",
    "create-ns": "네임스페이스 생성",
    "attach-ns": "네임스페이스 연결 변경",
    "detach-ns": "네임스페이스 분리",
    "capacity-mgmt": "용량 구성 변경",
    "virt-mgmt": "가상화 자원 변경",
    "reset": "컨트롤러 리셋",
    "subsystem-reset": "서브시스템 리셋",
    "admin-passthru": "임의 Admin 명령",
    "io-passthru": "임의 I/O 명령",
    "nvme-mi-send": "임의 NVMe-MI 명령",
    "security-send": "보안 명령(잠금/삭제 가능)",
    "set-feature": "기능 설정 변경",
    "set-property": "컨트롤러 속성 변경",
    "set-reg": "컨트롤러 레지스터 쓰기",
    "dir-send": "Directive 설정 변경",
    "io-mgmt-send": "I/O 관리 명령",
    "lockdown": "명령/기능 잠금",
    "resv-acquire": "예약 획득/선점",
    "resv-register": "예약 키 등록",
    "resv-release": "예약 해제",
}
# 조회뿐인 내장 명령. 출처: nvme-cli v2.11 `nvme-builtin.h`의 명령 설명. `device-self-test`는 사용자
# 데이터에 영향이 없다(NVMe Base Specification "Device Self-test").
_NVME_READ = frozenset(
    """
    list list-subsys id-ctrl id-ns id-ns-granularity id-ns-lba-format list-ns list-ctrl nvm-id-ctrl
    nvm-id-ns nvm-id-ns-lba-format primary-ctrl-caps list-secondary cmdset-ind-id-ns ns-descs
    id-nvmset id-uuid id-iocs id-domain list-endgrp get-ns-id get-log telemetry-log fw-log
    changed-ns-list-log smart-log ana-log error-log effects-log endurance-log predictable-lat-log
    pred-lat-event-agg-log persistent-event-log endurance-event-agg-log lba-status-log
    resv-notif-log boot-part-log phy-rx-eom-log get-feature self-test-log supported-log-pages
    fid-support-effects-log mi-cmd-support-effects-log media-unit-stat-log
    supported-cap-config-log get-property security-recv get-lba-status resv-report compare read
    verify sanitize-log show-regs get-reg show-hostnqn show-topology io-mgmt-recv device-self-test
    """.split()  # noqa: SIM905 - 출처의 명령 이름 표를 그대로 둔다
)
# `nvme <플러그인> <하위 명령>` 중 쓰기·상태 변경. 벤더 플러그인 공통으로 `set-*`·`clear-*`도 본다.
_NVME_PLUGIN_DESTRUCTIVE: dict[str, frozenset[str]] = {
    "zns": frozenset(
        (
            *("reset-zone", "finish-zone", "offline-zone", "open-zone", "close-zone"),
            *("set-zone-desc", "zone-append", "zone-mgmt-send", "zrwa-flush-zone"),
        )
    ),
    "sed": frozenset(("initialize", "lock", "unlock", "password", "revert")),
    "ns": frozenset(("attach", "create", "delete", "detach")),
    "fw": frozenset(("activate", "commit", "download")),
    "resv": frozenset(("acquire", "register", "release")),
    "rpmb": frozenset(("program-key", "write-config", "write-data")),
    "security": frozenset(("send",)),
    "dir": frozenset(("send",)),
    "io-mgmt": frozenset(("send",)),
    "nvme-mi": frozenset(("send",)),
    "fdp": frozenset(("set-events", "update", "feature")),
    "lm": frozenset(("create-cdq", "delete-cdq", "set-cdq", "migration-send", "track-send")),
    "sfx": frozenset(("change-cap", "expand-cap")),
    "wdc": frozenset(
        ("drive-resize", "namespace-resize", "purge", "vs-telemetry-controller-option")
    ),
    "sndk": frozenset(("drive-resize", "namespace-resize", "vs-telemetry-controller-option")),
    "micron": frozenset(
        (
            *("select-download", "vs-smbus-option", "vs-telemetry-controller-option"),
            "latency-tracking",
        )
    ),
    "memblaze": frozenset(("select-download", "lat-set-feature-x")),
    "intel": frozenset(("lat-stats-tracking",)),
    "ocp": frozenset(("eol-plp-failure-mode",)),
}
# 플러그인 하위 명령 중 조회뿐인 것. 출처: nvme-cli v2.11 `plugins/*/*-nvme.h`의 명령 설명.
_SMART = "smart-log-add"
_NVME_PLUGIN_READ: dict[str, frozenset[str]] = {
    "zns": frozenset(
        ("list", "id-ctrl", "id-ns", "report-zones", "changed-zone-list", "zone-mgmt-recv")
    ),
    "sed": frozenset(("discover",)),
    "fdp": frozenset(("configs", "usage", "stats", "events", "status")),
    "ocp": frozenset(
        (
            *("smart-add-log", "latency-monitor-log", "internal-log", "fw-activate-history"),
            *("unsupported-reqs-log", "error-recovery-log", "device-capability-log"),
            *("telemetry-string-log", "tcg-configuration-log", "hardware-component-log"),
        )
    ),
    "wdc": frozenset(
        (
            *("id-ctrl", "vs-internal-log", "vs-nand-stats", "vs-smart-add-log", "drive-log"),
            *("vs-fw-activate-history", "enc-get-log", "log-page-directory", "vs-drive-info"),
            *("vs-temperature-stats", "capabilities", "vs-pcie-stats", "vs-cloud-log"),
            "vs-hw-rev-log",
        )
    ),
    "intel": frozenset(
        ("id-ctrl", "internal-log", "lat-stats", "market-name", _SMART, "temp-stats")
    ),
    "micron": frozenset(
        (
            *("vs-temperature-stats", "vs-pcie-stats", "vs-internal-log", "vs-nand-stats"),
            *("vs-smart-ext-log", "vs-drive-info", "plugin-version", "cloud-ssd-plugin-version"),
            *("log-page-directory", "vs-fw-activate-history", "latency-stats", "latency-logs"),
            "vs-smart-add-log",
        )
    ),
    "solidigm": frozenset(
        (
            *("id-ctrl", _SMART, "vs-smart-add-log", "vs-internal-log", "garbage-collect-log"),
            *("market-log", "parse-telemetry-log", "vs-fw-activate-history"),
            *("log-page-directory", "temp-stats", "vs-drive-info"),
        )
    ),
    "seagate": frozenset(
        (
            *("vs-temperature-stats", "vs-log-page-sup", "vs-smart-add-log", "vs-pcie-stats"),
            *("vs-internal-log", "vs-fw-activate-history", "plugin-version"),
            "cloud-ssd-plugin-version",
        )
    ),
    "memblaze": frozenset(
        (
            *(_SMART, "lat-stats-print", "lat-log-print", "smart-log-add-x", "lat-get-feature-x"),
            *("lat-stats-print-x", "lat-log-print-x", "perf-stats-print-x"),
        )
    ),
    "sfx": frozenset((_SMART, "lat-stats", "query-cap", "dump-evtlog")),
    "toshiba": frozenset(("vs-smart-add-log", "vs-internal-log")),
    "shannon": frozenset((_SMART, "id-ctrl")),
    "huawei": frozenset(("list", "id-ctrl")),
    "netapp": frozenset(("smdevices", "ontapdevices")),
    "dera": frozenset((_SMART,)),
    "dapustor": frozenset((_SMART,)),
    "ymtc": frozenset((_SMART,)),
    "ssstc": frozenset((_SMART,)),
    "inspur": frozenset(("nvme-vendor-log",)),
    "transcend": frozenset(("healthvalue", "badblock")),
    "virtium": frozenset(("show-identify",)),
    "amzn": frozenset(("id-ctrl",)),
    "dell": frozenset(("id-ctrl",)),
    "nvidia": frozenset(("id-ctrl",)),
    "nbft": frozenset(("show",)),
}
# `nvme feat <기능>`은 값을 주면 설정을 바꾼다. 조회와 구분하지 않는다.
_NVME_ALWAYS_PLUGINS = frozenset(("feat",))
# Admin 명령 중 조회뿐인 opcode: Get Log Page(0x02), Identify(0x06), Get Features(0x0A).
_NVME_ADMIN_READ_OPCODES = frozenset((0x02, 0x06, 0x0A))


def _admin_read(call: Call) -> bool:
    """`admin-passthru`의 opcode가 조회 명령인가."""
    for position, text in enumerate(call.low):
        value = None
        if text.startswith("--opcode="):
            value = text.partition("=")[2]
        elif text in ("--opcode", "-o", "-O") and position + 1 < len(call.low):
            value = call.low[position + 1]
        if value is not None:
            try:
                return int(value, 0) in _NVME_ADMIN_READ_OPCODES
            except ValueError:
                return False
    return False


def nvme(call: Call) -> DeviceOp | None:
    # `nvme <명령>` 또는 `nvme <플러그인> <명령>`. 옵션 값이 앞에 올 수 있어 두 단어를 본다.
    words = list(islice((t for t in call.low if not t.startswith("-")), 2))
    if not words or words[0] == "help" or words[0] in _NVME_READ:
        return None
    for position, word in enumerate(words):
        if word in _NVME_DESTRUCTIVE:
            if word == "admin-passthru" and _admin_read(call):
                return None
            return call.device_op(f"nvme {word}: {_NVME_DESTRUCTIVE[word]}", f"nvme {word}")
        if word in _NVME_ALWAYS_PLUGINS:
            return call.device_op(f"nvme {word}: 기능 설정(값을 주면 변경)", f"nvme {word}")
        if position + 1 < len(words):
            sub = words[position + 1]
            if sub in _NVME_PLUGIN_READ.get(word, ()) or sub.startswith("get-"):
                return None
            if sub in _NVME_PLUGIN_DESTRUCTIVE.get(word, ()) or sub.startswith(("set-", "clear-")):
                reason = f"nvme {word} {sub}: 쓰기 또는 장치 상태 변경"
                return call.device_op(reason, f"nvme {word} {sub}")
    return None
