from __future__ import annotations

import json
import stat
import sys
import threading
from pathlib import Path

import pytest
from pydantic import ValidationError

from ssd_studio.models import Artifact, SshHost
from ssd_studio.services.db_models import DbSourceSettings, StoredDbSource, StoredDbTabs
from ssd_studio.services.paths import HOME_ENV, make_private_dir, resolve_data_dir
from ssd_studio.services.state import StateStore, StoredProject, StudioState


def _add_project(state: StudioState, project_id: str) -> None:
    state.projects.append(StoredProject(id=project_id, name=project_id, path=f"/p/{project_id}"))


def test_missing_file_starts_empty(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "studio.json")
    assert store.snapshot() == StudioState()
    assert not (tmp_path / "studio.json").exists()


def test_update_persists_and_reloads(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "studio.json"
    store = StateStore(path)
    store.update(lambda s: _add_project(s, "a"))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["projects"] == [{"id": "a", "name": "a", "path": "/p/a"}]
    assert StateStore(path).snapshot().projects[0].id == "a"
    # 임시 파일이 남지 않는다
    assert [p.name for p in path.parent.iterdir()] == ["studio.json"]


def test_snapshot_is_a_copy(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "studio.json")
    store.update(lambda s: _add_project(s, "a"))
    snapshot = store.snapshot()
    snapshot.projects.clear()
    assert len(store.snapshot().projects) == 1


def test_scoped_reads_copy_only_requested_data(state: StateStore, monkeypatch) -> None:
    def populate(draft: StudioState) -> None:
        _add_project(draft, "a")
        draft.ssh_hosts.append(SshHost(id="h", name="n", host="example.com"))
        draft.artifacts.append(
            Artifact(id="run", project_id="a", name="test", path="app", environment_id="local")
        )

    state.update(populate)
    expected = state.snapshot()

    project = state.project("a")
    host = state.ssh_host("h")
    artifact = state.artifact("a", "run")
    assert project and host and artifact
    project.name = host.name = "edited"
    artifact.args.append("edited")

    def unexpected_copy(*args, **kwargs):
        pytest.fail("unrelated data was copied")

    with monkeypatch.context() as patch:
        patch.setattr(SshHost, "__deepcopy__", unexpected_copy)
        state.projects()[0].name = "edited"
    with monkeypatch.context() as patch:
        patch.setattr(StoredProject, "__deepcopy__", unexpected_copy)
        state.ssh_hosts()[0].name = "edited"
        state.artifacts("a")[0].args.append("edited")
        assert state.review_comments("a", "w") == []
        assert state.db_catalog() == ([], {})
        assert state.db_source("missing") is None
        assert state.db_tabs("missing") is None
        assert state.db_favorites("missing") == []
        assert state.model_edits("local", "local") == ()
        assert state.vm_disk_endpoints() == set()
        patch.setattr(Artifact, "__deepcopy__", unexpected_copy)
        assert state.artifacts("b") == []
        assert state.artifact("b", "run") is None
        assert state.project("missing") is None
        assert state.ssh_host("missing") is None
    assert state.snapshot() == expected


def test_db_sources_round_trip_from_legacy_state(tmp_path: Path) -> None:
    path = tmp_path / "studio.json"
    project = {"id": "a", "name": "a", "path": "/p/a"}
    path.write_text(json.dumps({"version": 1, "projects": [project]}), encoding="utf-8")
    store = StateStore(path)
    assert store.snapshot().db_sources == []
    profile = StoredDbSource(
        id="sales",
        revision=1,
        name=" Sales ",
        engine="oracle",
        host="db.example",
        port=1521,
        database="sales.example",
        username="readonly",
    )
    path.write_text(
        json.dumps({"projects": [project], "db_profiles": [profile.model_dump()]}), encoding="utf-8"
    )
    store = StateStore(path)
    assert store.snapshot().db_sources == [profile]
    store.update(lambda state: None)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["projects"] == [project]
    assert saved["db_sources"] == [profile.model_dump()]
    assert "password" not in saved["db_sources"][0]
    assert profile.name == "Sales" and profile.tls is True
    assert StateStore(path).snapshot().db_sources == [profile]


def test_catalog_copies_only_tabs_for_live_revisions(state: StateStore, monkeypatch) -> None:
    source = StoredDbSource(
        id="a",
        revision=2,
        name="db",
        engine="oracle",
        host="db",
        port=1521,
        database="sales",
        username="reader",
    )

    def populate(draft: StudioState) -> None:
        draft.db_sources.append(source)
        draft.db_tabs.extend(
            StoredDbTabs(source_id=key, generation=1, tabs=None) for key in ("a-1", "a-2")
        )

    state.update(populate)
    copy_tabs = StoredDbTabs.__deepcopy__

    def copy_live_tabs(item: StoredDbTabs, memo=None):
        assert item.source_id == "a-2"
        return copy_tabs(item, memo)

    monkeypatch.setattr(StoredDbTabs, "__deepcopy__", copy_live_tabs)
    sources, tabs = state.db_catalog()
    assert sources == [source] and list(tabs) == ["a-2"]
    assert state.db_source("a-1") is None
    tabs["a-2"].generation = 2
    assert state.db_tabs("a-2") == StoredDbTabs(source_id="a-2", generation=1, tabs=None)


def test_db_source_settings_reject_password_without_echoing_it() -> None:
    fields = DbSourceSettings(
        name="Sales",
        engine="mysql",
        host="db.example",
        port=3306,
        database="sales",
        username="readonly",
    ).model_dump()
    fields["password"] = "never-write-this"
    with pytest.raises(ValidationError) as error:
        DbSourceSettings.model_validate(fields)
    assert fields["password"] not in str(error.value)
    with pytest.raises(ValidationError) as error:
        StoredDbSource.model_validate({**fields, "id": "sales", "revision": 1})
    assert fields["password"] not in str(error.value)


def test_failed_update_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "studio.json"
    store = StateStore(path)
    store.update(lambda s: _add_project(s, "a"))
    before = path.read_bytes()

    def broken(state: StudioState) -> None:
        _add_project(state, "b")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        store.update(broken)
    assert [p.id for p in store.snapshot().projects] == ["a"]
    assert path.read_bytes() == before


def test_corrupt_file_is_backed_up(tmp_path: Path) -> None:
    path = tmp_path / "studio.json"
    path.write_text("{not json", encoding="utf-8")
    store = StateStore(path)
    assert store.snapshot().projects == []
    backups = list(tmp_path.glob("studio.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not json"


def test_non_utf8_file_is_treated_as_corrupt(tmp_path: Path) -> None:
    path = tmp_path / "studio.json"
    path.write_bytes('{"projects": "한글"}'.encode("cp949"))
    assert StateStore(path).snapshot() == StudioState()
    assert len(list(tmp_path.glob("studio.json.corrupt-*"))) == 1


def test_utf8_bom_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "studio.json"
    store = StateStore(path)
    store.update(lambda s: _add_project(s, "a"))
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    assert [p.id for p in StateStore(path).snapshot().projects] == ["a"]
    assert not list(tmp_path.glob("studio.json.*-*"))


def test_invalid_items_are_dropped_with_backup(tmp_path: Path) -> None:
    path = tmp_path / "studio.json"
    host = SshHost(id="h", name="n", host="example.com").model_dump()
    path.write_text(
        json.dumps({"projects": [{"id": "x"}], "ssh_hosts": [host], "future_field": 1}),
        encoding="utf-8",
    )
    store = StateStore(path)
    snapshot = store.snapshot()
    assert snapshot.projects == []
    assert [h.id for h in snapshot.ssh_hosts] == ["h"]
    assert list(tmp_path.glob("studio.json.invalid-*"))


def test_concurrent_updates_are_serialized(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "studio.json")

    def worker(index: int) -> None:
        for j in range(10):
            store.update(lambda s, i=index, j=j: _add_project(s, f"{i}-{j}"))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(store.snapshot().projects) == 50
    assert len(StateStore(tmp_path / "studio.json").snapshot().projects) == 50


def test_data_dir_is_private(tmp_path: Path) -> None:
    created = tmp_path / "nested" / "data"
    make_private_dir(created)
    make_private_dir(created)  # 이미 있어도 된다
    assert created.is_dir()
    if sys.platform == "win32":
        return  # Windows는 상속 ACL을 그대로 쓴다
    assert stat.S_IMODE(created.stat().st_mode) == 0o700
    loose = tmp_path / "loose"
    loose.mkdir()
    loose.chmod(0o755)  # 이전에 더 넓은 권한으로 만들어진 디렉터리
    make_private_dir(loose)
    assert stat.S_IMODE(loose.stat().st_mode) == 0o700


def test_data_dir_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_data_dir(tmp_path / "x") == (tmp_path / "x").absolute()
    monkeypatch.setenv(HOME_ENV, str(tmp_path / "home"))
    assert resolve_data_dir() == (tmp_path / "home").absolute()
    monkeypatch.delenv(HOME_ENV)
    default = resolve_data_dir()
    assert default.name in ("SSDStudio", "ssd-studio")
