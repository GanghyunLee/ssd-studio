"""`studio.json` 영속 저장소.

이 프로세스만 파일을 쓴다고 가정하고 메모리 상태를 원본으로 삼는다(같은 데이터 디렉터리를 쓰는
서버 두 개를 동시에 띄우는 경우는 지원하지 않는다). 변경은 `update()` 하나로만 하며, 변경 함수가
예외를 내면 메모리와 파일 모두 이전 상태로 남는다.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ssd_studio.models import Artifact, ReviewCommentCreate, SshHost
from ssd_studio.services.db_models import DbFavorite, StoredDbFavorite, StoredDbSource, StoredDbTabs

_LOG = logging.getLogger(__name__)
SCHEMA_VERSION = 1
T = TypeVar("T")


class StoredProject(BaseModel):
    """`Project`에서 실시간으로 계산하는 필드(`exists`, `is_git`)를 뺀 저장 형식."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    path: str


class StoredReviewComment(ReviewCommentCreate):
    id: str
    project_id: str
    workspace_id: str


class VmDiskCheck(BaseModel):
    endpoint: str


class ModelEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)

    id: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")
    label: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")
    added: bool


class StoredModels(BaseModel):
    provider_id: str
    kind: str
    models: tuple[ModelEdit, ...] = Field(max_length=128)


class StudioState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int = SCHEMA_VERSION
    projects: list[StoredProject] = []
    ssh_hosts: list[SshHost] = []
    db_sources: list[StoredDbSource] = []
    db_tabs: list[StoredDbTabs] = []
    db_favorites: list[StoredDbFavorite] = []
    artifacts: list[Artifact] = []
    review_comments: list[StoredReviewComment] = []
    vm_disk_checks: list[VmDiskCheck] = []
    agent_models: list[StoredModels] = []


_ITEM_MODELS: dict[str, type[BaseModel]] = {
    "projects": StoredProject,
    "ssh_hosts": SshHost,
    "db_sources": StoredDbSource,
    "db_tabs": StoredDbTabs,
    "db_favorites": StoredDbFavorite,
    "artifacts": Artifact,
    "review_comments": StoredReviewComment,
    "vm_disk_checks": VmDiskCheck,
    "agent_models": StoredModels,
}


class StateStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.RLock()
        self._state = self._load()

    @property
    def path(self) -> Path:
        return self._path

    def snapshot(self) -> StudioState:
        """호출자가 고쳐도 저장 상태에 영향이 없는 깊은 복사본."""
        with self._lock:
            return self._state.model_copy(deep=True)

    def projects(self) -> list[StoredProject]:
        with self._lock:
            return deepcopy(self._state.projects)

    def project(self, project_id: str) -> StoredProject | None:
        with self._lock:
            return next((deepcopy(p) for p in self._state.projects if p.id == project_id), None)

    def ssh_host(self, host_id: str) -> SshHost | None:
        with self._lock:
            return next((deepcopy(h) for h in self._state.ssh_hosts if h.id == host_id), None)

    def ssh_hosts(self) -> list[SshHost]:
        with self._lock:
            return deepcopy(self._state.ssh_hosts)

    def artifacts(self, project_id: str) -> list[Artifact]:
        with self._lock:
            return [deepcopy(a) for a in self._state.artifacts if a.project_id == project_id]

    def artifact(self, project_id: str, artifact_id: str) -> Artifact | None:
        with self._lock:
            for artifact in self._state.artifacts:
                if artifact.project_id == project_id and artifact.id == artifact_id:
                    return deepcopy(artifact)
            return None

    def review_comments(self, project_id: str, workspace_id: str) -> list[StoredReviewComment]:
        with self._lock:
            return [
                deepcopy(item)
                for item in self._state.review_comments
                if item.project_id == project_id and item.workspace_id == workspace_id
            ]

    def db_catalog(self) -> tuple[list[StoredDbSource], dict[str, StoredDbTabs]]:
        with self._lock:
            keys = {source.key for source in self._state.db_sources}
            tabs = {
                item.source_id: deepcopy(item)
                for item in self._state.db_tabs
                if item.source_id in keys
            }
            return deepcopy(self._state.db_sources), tabs

    def db_source(self, key: str) -> StoredDbSource | None:
        with self._lock:
            return next((deepcopy(s) for s in self._state.db_sources if s.key == key), None)

    def db_tabs(self, key: str) -> StoredDbTabs | None:
        with self._lock:
            return next((deepcopy(t) for t in self._state.db_tabs if t.source_id == key), None)

    def db_favorites(self, source_id: str) -> list[DbFavorite]:
        with self._lock:
            return [
                deepcopy(item.favorite)
                for item in self._state.db_favorites
                if item.source_id == source_id
            ]

    def model_edits(self, provider_id: str, kind: str) -> tuple[ModelEdit, ...]:
        with self._lock:
            for item in self._state.agent_models:
                if item.provider_id == provider_id and item.kind == kind:
                    return deepcopy(item.models)
            return ()

    def vm_disk_endpoints(self) -> set[str]:
        with self._lock:
            return {check.endpoint for check in self._state.vm_disk_checks}

    def update(self, mutate: Callable[[StudioState], T]) -> T:
        """복사본에 `mutate`를 적용해 원자적으로 저장한 뒤 결과를 돌려준다."""
        with self._lock:
            draft = self._state.model_copy(deep=True)
            result = mutate(draft)
            self._write(draft)
            self._state = draft
            return result

    def _load(self) -> StudioState:
        try:
            raw_bytes = self._path.read_bytes()
        except FileNotFoundError:
            return StudioState()
        try:
            # 편집기가 붙인 BOM은 허용한다.
            # UTF-8이 아니면(UnicodeDecodeError도 ValueError) 손상으로 본다.
            raw = json.loads(raw_bytes.decode("utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("최상위 값이 객체가 아님")
        except ValueError as exc:
            backup = self._backup("corrupt")
            _LOG.warning("studio.json을 읽지 못해 빈 상태로 시작한다 (%s). 원본: %s", exc, backup)
            return StudioState()
        state, dropped = _parse_items(raw)
        if dropped:
            # 일부 항목만 버리고 덮어쓰면 복구할 길이 없으므로 원본을 남긴다.
            backup = self._backup("invalid")
            _LOG.warning("studio.json의 잘못된 항목 %d개를 무시한다. 원본: %s", dropped, backup)
        return state

    def _backup(self, reason: str) -> Path | None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self._path.with_name(f"{self._path.name}.{reason}-{stamp}")
        try:
            self._path.replace(target)
        except OSError:
            _LOG.exception("손상된 studio.json을 백업하지 못했다")
            return None
        return target

    def _write(self, state: StudioState) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        data = state.model_dump_json(indent=2)
        fd, tmp = tempfile.mkstemp(prefix=".studio-", suffix=".tmp", dir=self._path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            _replace(Path(tmp), self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def _parse_items(raw: dict[str, Any]) -> tuple[StudioState, int]:
    if "db_sources" not in raw and "db_profiles" in raw:
        raw = {**raw, "db_sources": raw["db_profiles"]}
    dropped = 0
    fields: dict[str, list[Any]] = {}
    for key, model in _ITEM_MODELS.items():
        items = raw.get(key, [])
        if not isinstance(items, list):
            dropped += 1
            items = []
        valid: list[Any] = []
        for item in items:
            if key == "ssh_hosts" and isinstance(item, dict) and "role" in item:
                item = {name: value for name, value in item.items() if name != "role"}
            try:
                valid.append(model.model_validate(item))
            except ValidationError:
                dropped += 1
        fields[key] = valid
    return StudioState.model_validate(fields), dropped


def _replace(source: Path, target: Path) -> None:
    # Windows에서는 백신·인덱서가 대상 파일을 잠깐 열고 있으면 replace가 PermissionError를 낸다.
    for attempt in range(10):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05)
