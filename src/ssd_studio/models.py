"""SSD Studio 도메인 모델. docs/architecture.md 3.3의 계약이며 REST 응답 형식과 같다.

필드를 바꿀 때는 문서를 먼저 고친다. 이 모듈은 pydantic 외에 의존하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ssd_studio.services.credentials import SshCredentials
    from ssd_studio.services.shared_ssh import SharedSshHost

from pydantic import BaseModel, ConfigDict, Field, field_validator

EnvironmentKind = Literal["powershell", "cmd", "gitbash", "wsl", "ssh", "bash"]
# 실행 대상 구분. UI와 에이전트 Context가 모두 이 값으로 로컬/원격을 구별한다. (향후 "vm")
Location = Literal["local", "wsl", "remote"]
ShellFamily = Literal["posix", "powershell", "cmd"]
Controller = Literal["none", "user", "agent"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Features(BaseModel):
    """미구현 기능은 false. UI와 프롬프트는 false인 기능을 동작하는 것처럼 보여 주지 않는다."""

    freeze_dry: bool = True
    vm: bool = True
    sds_cli: bool = True
    codex: bool = True


class Project(_Model):
    id: str
    name: str
    path: str
    is_git: bool
    exists: bool


class Workspace(_Model):
    id: str
    project_id: str
    path: str
    kind: Literal["root", "worktree"]
    branch: str | None = None
    head: str | None = None
    is_main: bool = True
    locked: bool = False
    prunable: bool = False
    checkout_available: bool | None = None
    checkout_root_id: str | None = None
    path_revision: int = 0


class WorkspaceFileEntry(_Model):
    name: str
    path: str
    kind: Literal["directory", "file", "unsupported"]


class WorkspaceDirectory(_Model):
    entries: list[WorkspaceFileEntry]
    truncated: bool


WorkspaceFileGitStatus = Literal["untracked", "added", "modified", "renamed", "deleted", "conflict"]


class WorkspaceFileChange(_Model):
    path: str
    status: WorkspaceFileGitStatus


class WorkspaceTextFile(_Model):
    path: str
    text: str
    version: str


class DiffLine(_Model):
    kind: Literal["add", "delete", "context", "hunk"]
    old_line: int | None = None
    new_line: int | None = None
    text: str


class ChangeFile(_Model):
    path: str
    status: Literal["added", "modified", "deleted"]
    reason: str | None = None
    lines: list[DiffLine] = []


REVIEW_LINE_LENGTH = 16_384


class ReviewCommentEdit(_Model):
    body: str = Field(min_length=1, max_length=8192)

    @field_validator("body")
    @classmethod
    def _body_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("코멘트 내용을 입력해야 한다.")
        return value


class ReviewCommentCreate(ReviewCommentEdit):
    path: str = Field(min_length=1, max_length=4096)
    side: Literal["add", "delete"]
    line: int = Field(strict=True, gt=0)
    text: str = Field(max_length=REVIEW_LINE_LENGTH)
    context: str = Field(max_length=5 * (REVIEW_LINE_LENGTH + 2))


class ReviewComment(ReviewCommentCreate):
    id: str
    stale: bool


class WorkspaceChanges(_Model):
    head: str | None
    files: list[ChangeFile]
    comments: list[ReviewComment]


class Environment(_Model):
    id: str
    kind: EnvironmentKind
    label: str
    location: Location
    detail: str = ""
    available: bool = True
    connection_version: str | None = None
    shared_login: bool = False
    openssh_only: bool = False


class SshHost(_Model):
    id: str
    name: str
    host: str
    port: int = 22
    user: str | None = None
    identity_file: str | None = None
    remote_shell: ShellFamily = "posix"
    shared_login: bool = False
    openssh_only: bool = False

    @property
    def destination(self) -> str:
        host = self.host
        if self.port != 22:
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            host = f"{host}:{self.port}"
        return f"{self.user}@{host}" if self.user else host


class ArtifactDeployment(_Model):
    source_workspace_id: str
    source_path: str
    target_environment: Environment
    target_path: str
    staging_path: str | None = Field(default=None, exclude=True)
    sha256: str | None = None
    transfer: Literal["failed", "verified"] = "failed"
    execution: Literal["not_started", "starting", "running", "finished", "unknown"] = "not_started"
    exit_code: int | None = None
    error: str | None = None


class ShellCommand(_Model):
    source: Literal["user", "agent", "artifact"]
    status: Literal["running", "completed", "cancelled", "timed_out", "shell_exited", "unknown"]
    exit_code: int | None = None


class ArtifactRun(ShellCommand):
    id: str


class Terminal(_Model):
    id: str
    title: str
    environment: Environment
    workspace_id: str | None = None
    cwd: str | None = None
    launch_cwd: str | None = Field(default=None, exclude=True)
    status: Literal["running", "exited"] = "running"
    exit_code: int | None = None
    created_at: datetime
    controller: Controller = "none"
    agent_command: str | None = None
    sudo_prompt: bool = False
    # 사용자가 허용한 디스크. 셸이 끝나거나 터미널을 닫으면 지워진다.
    test_devices: list[str] = []
    # 허용 디스크와 목록 확인 설정을 함께 보호하는 버전.
    test_devices_version: int = 0
    disk_allowlist_enabled: bool = False
    require_disk_inventory: bool = False
    host_changed: bool = False
    ssh_start_error: str | None = None
    ssh_password_attempt: int | None = None
    ssh_password_can_save: bool = False
    vm_id: str | None = None
    artifact_id: str | None = None
    command: str | None = None
    deployment: ArtifactDeployment | None = None
    shell_command: ShellCommand | None = None
    artifact_run: ArtifactRun | None = None
    artifact_rerun: Literal["same_tab", "new_tab"] | None = None
    artifact_ready: bool = False
    state_version: int = 0


ArtifactKind = Literal["program", "command"]


class Artifact(_Model):
    """`program`: `path`(+ `args`)를 인용해 실행한다. `command`: 실행 환경 셸 문법의 명령 줄을
    그대로 실행한다(docs 9.1). `kind`가 없는 옛 `studio.json` 항목은 `program`으로 읽는다."""

    id: str
    project_id: str
    name: str
    kind: ArtifactKind = "program"
    path: str | None = None
    command: str | None = None
    environment_id: str
    args: list[str] = []
    cwd: str | None = None
    description: str | None = None


class ExecResult(_Model):
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    truncated: bool = False


class DiskPartition(_Model):
    """Linux path는 "/dev/<kname>", Windows path는 "disk:N:pM"(표시·내부 키)이다(docs 3.3)."""

    path: str
    number: int | None = None
    size: int | None = None
    fstype: str | None = None
    mountpoints: list[str] = []
    drive_letter: str | None = None  # Windows "E:"
    aliases: list[str] = []
    gitbash_path: str | None = None  # Windows에서 Git Bash가 쓰는 /dev/sdXM


class NvmeController(_Model):
    path: str  # "/dev/nvmeK"
    model: str | None = None
    serial: str | None = None
    firmware: str | None = None
    transport: str | None = None


class NvmeInfo(_Model):
    subsystem: str | None = None
    subsysnqn: str | None = None
    controllers: list[NvmeController] = []  # 이 네임스페이스로 가는 경로가 있는 컨트롤러


class Disk(_Model):
    r"""Linux path는 "/dev/<kname>", Windows path는 "\\.\PhysicalDriveN"이다(docs 3.3)."""

    path: str
    number: int | None = None
    model: str | None = None
    serial: str | None = None
    wwn: str | None = None
    size: int | None = None
    bus: str | None = None
    by_id: list[str] = []
    aliases: list[str] = []
    gitbash_path: str | None = None
    partitions: list[DiskPartition] = []
    nvme: NvmeInfo | None = None
    system: bool = False
    system_reasons: list[str] = []


class StackedDevice(_Model):
    """Linux dm·md 장치. parents는 바로 아래 장치의 "/dev/<kname>"이다(여럿일 수 있다)."""

    path: str  # "/dev/mapper/vg-root"
    kname_path: str  # "/dev/dm-0"
    type: str
    parents: list[str] = []
    aliases: list[str] = []
    mountpoints: list[str] = []


class DiskInventory(_Model):
    """실행 환경의 디스크 목록(docs 3.3, 5.4). version은 machine별로 조회할 때마다 오른다."""

    environment_id: str
    machine: str
    platform: Literal["linux", "windows"] | None = None
    version: int = 0
    fetched_at: datetime | None = None
    disks: list[Disk] = []
    stacked: list[StackedDevice] = []
    warnings: list[str] = []
    error: str | None = None
    note: str | None = None
    last_good: DiskInventory | None = None
    """error가 있고 그 machine에 앞서 성공한 조회가 있으면 그 목록(그 안의 last_good은 None)."""
    previous_success: DiskInventory | None = None
    """대시보드 비교 요청의 성공 응답에만 붙이는 직전 성공 목록."""


class CommandResult(_Model):
    """공유 터미널에서 에이전트가 실행한 명령의 결과. PTY라 stdout/stderr가 합쳐진다."""

    output: str
    exit_code: int | None
    timed_out: bool = False
    interrupted: bool = False  # 사용자가 제어권을 가져감
    truncated: bool = False
    shell_exited: bool = False
    needs_user_input: bool = False


@dataclass(frozen=True)
class LaunchSpec:
    """프로세스 실행 명세. EnvironmentService가 만들고 terminal/exec 계층이 소비한다."""

    argv: list[str]
    shell_family: ShellFamily
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)  # 기본 환경에 덧붙일 변수
    # 상속받은 환경에서 뺄 변수 이름. Provider API 키가 셸과 에이전트 Tool 출력으로 새지 않게 한다.
    # Windows에서는 대소문자를 구분하지 않고 비교한다.
    unset_env: tuple[str, ...] = ()
    stdin_prefix: bytes = b""
    shared_ssh: SharedSshHost | None = None
    ssh_credentials: SshCredentials | None = None
    ssh_command: str | None = None
    ssh_pty: bool = False
