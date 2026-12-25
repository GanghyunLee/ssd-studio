from __future__ import annotations

import base64
import codecs
import hashlib
import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, call

import pytest
from fastapi.testclient import TestClient

from ssd_studio.services import path_open, workspace_files


def _endpoint(client: TestClient, root: Path) -> str:
    project = client.post("/api/studio/projects", json={"path": str(root)}).json()
    base = f"/api/studio/projects/{project['id']}/workspaces"
    [workspace] = client.get(base).json()
    return f"{base}/{workspace['id']}"


def _error(response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


def test_open_paths_launch_only_verified_projects_and_workspace_entries(
    make_studio, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_studio().client
    base = _endpoint(client, repo)
    project = base.split("/workspaces")[0]
    monkeypatch.setattr(path_open, "require_windows", Mock())
    launch = Mock()
    monkeypatch.setattr(path_open, "open_path", launch)

    assert client.post(f"{project}/open", json={"app": "explorer"}).status_code == 204
    assert client.post(f"{base}/open", json={"app": "vscode"}).status_code == 204
    assert client.post(f"{base}/open", json={"app": "explorer", "path": "sub"}).status_code == 204
    path = "sub/한 글 #.md"
    (repo / path).touch()
    assert client.post(f"{base}/open", json={"app": "vscode", "path": path}).status_code == 204
    for rejected in ("../elsewhere", ".git/config"):
        _error(
            client.post(f"{base}/open", json={"app": "vscode", "path": rejected}), 422, "file_path"
        )
    _error(
        client.post(f"{base}/open", json={"app": "explorer", "path": "missing"}), 404, "not_found"
    )
    assert launch.call_args_list == [
        call(repo, "explorer", directory=True),
        call(repo.resolve(), "vscode", directory=True),
        call(repo.resolve() / "sub", "explorer", directory=True),
        call(repo.resolve() / path, "vscode", directory=False),
    ]


def test_chat_images_are_limited_to_workspace_raster_files(make_studio, repo: Path) -> None:
    client = make_studio().client
    url = f"{_endpoint(client, repo)}/image"
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    path = "sub/그림 1.PNG"
    (repo / path).write_bytes(png)
    result = client.get(url, params={"path": path})
    assert result.status_code == 200 and result.content == png
    assert result.headers["content-type"] == "image/png"
    for rejected in ("../outside.png", ".git/hidden.png", "README.md"):
        assert client.get(url, params={"path": rejected}).status_code == 422
    for invalid in (b"<html>", png + bytes(workspace_files.MAX_IMAGE_BYTES)):
        (repo / path).write_bytes(invalid)
        assert client.get(url, params={"path": path}).status_code == 422


def test_workspace_tree_and_text_round_trip(make_studio, repo: Path) -> None:
    client = make_studio().client
    base = _endpoint(client, repo)
    (repo / "Aardvark.txt").touch()
    target = repo / "sub" / "한 글 #.md"
    target.write_bytes(codecs.BOM_UTF8 + "제목\r\n두 번째 줄\r\n세 번째 줄\n".encode())
    assert client.get(f"{base}/files").json() == {
        "entries": [
            {"name": "sub", "path": "sub", "kind": "directory"},
            {"name": "Aardvark.txt", "path": "Aardvark.txt", "kind": "file"},
            {"name": "README.md", "path": "README.md", "kind": "file"},
        ],
        "truncated": False,
    }
    assert client.get(f"{base}/files", params={"path": "sub"}).json()["entries"] == [
        {"name": "dir", "path": "sub/dir", "kind": "directory"},
        {"name": target.name, "path": f"sub/{target.name}", "kind": "file"},
    ]
    uri = f"{base}/file"
    params = {"path": f"sub/{target.name}"}
    opened = client.get(uri, params=params)
    assert opened.headers["cache-control"] == "no-store"
    assert opened.json()["text"] == "제목\n두 번째 줄\n세 번째 줄\n"
    text = "수정\n다음 줄\n"
    saved = client.put(uri, params=params, json={"text": text, "version": opened.json()["version"]})
    assert saved.status_code == 200, saved.text
    assert saved.json() == client.get(uri, params=params).json()
    assert saved.json()["text"] == text and saved.json()["version"] != opened.json()["version"]
    assert target.read_bytes() == codecs.BOM_UTF8 + text.replace("\n", "\r\n").encode()
    assert not list(target.parent.glob(".ssd-studio-*.tmp"))


def test_linked_worktree_has_its_own_file_and_workspace_scope(make_studio, repo: Path) -> None:
    client = make_studio().client
    base = _endpoint(client, repo)
    project = base.split("/workspaces")[0]
    response = client.post(f"{project}/worktrees", json={"branch": "files", "new_branch": True})
    assert response.status_code == 200, response.text
    workspace = response.json()
    linked = Path(workspace["path"])
    (linked / "README.md").write_text("worktree", encoding="utf-8")
    path = {"path": "README.md"}
    assert client.get(f"{base}/file", params=path).json()["text"] == "hello\n"
    assert (
        client.get(f"{project}/workspaces/{workspace['id']}/file", params=path).json()["text"]
        == "worktree"
    )
    assert client.get(f"{base}/files/status").json() == []
    assert client.get(f"{project}/workspaces/{workspace['id']}/files/status").json() == [
        {"path": "README.md", "status": "modified"}
    ]
    outside = repo.parent / "unrelated"
    outside.mkdir()
    other_project = _endpoint(client, outside).split("/workspaces")[0]
    _error(client.get(f"{other_project}/workspaces/{workspace['id']}/files"), 404, "not_found")


def test_git_status_tracks_index_and_worktree_within_project_scope(
    make_studio, repo: Path, run_git
) -> None:
    client = make_studio().client
    root = f"{_endpoint(client, repo)}/files/status"
    nested = f"{_endpoint(client, repo / 'sub')}/files/status"
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    (repo / "sub" / "dir" / "새 파일 #.txt").touch()
    (repo / "sub" / "dir" / "staged.txt").touch()
    (repo / "sub" / "ignored.txt").touch()
    (repo / ".git" / "info" / "exclude").write_text("ignored.txt\n", encoding="utf-8")
    run_git(repo, "add", "sub/dir/staged.txt")
    run_git(repo, "mv", "sub/dir/file.txt", "sub/dir/renamed.txt")
    expected = {
        "dir/새 파일 #.txt": "untracked",
        "dir/staged.txt": "added",
        "dir/renamed.txt": "renamed",
    }

    def statuses(url: str) -> dict[str, str]:
        response = client.get(url)
        assert response.status_code == 200, response.text
        return {item["path"]: item["status"] for item in response.json()}

    assert statuses(nested) == expected
    assert statuses(root) == {
        "README.md": "modified",
        **{f"sub/{path}": status for path, status in expected.items()},
    }

    (repo / "README.md").unlink()
    assert statuses(root)["README.md"] == "deleted"
    run_git(repo, "add", "--all")
    run_git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "status fixture")
    assert statuses(root) == {}


def test_workspace_path_checks_and_truncation(
    make_studio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_studio().client
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "a.txt").touch()
    (root / "z-folder").mkdir()
    (root / "b.txt").touch()
    base = _endpoint(client, root)
    monkeypatch.setattr(workspace_files, "_MAX_ENTRIES", 2)
    assert client.get(f"{base}/files").json() == {
        "entries": [
            {"name": "z-folder", "path": "z-folder", "kind": "directory"},
            {"name": "a.txt", "path": "a.txt", "kind": "file"},
        ],
        "truncated": True,
    }
    for path in (
        "../elsewhere",
        "/a.txt",
        "C:/a.txt",
        "a.txt:Zone.Identifier",
        "z-folder/../a.txt",
        "z-folder//a.txt",
        "./a.txt",
        "z-folder\\a.txt",
        ".GIT/config",
    ):
        _error(client.get(f"{base}/file", params={"path": path}), 422, "file_path")
    _error(client.get(f"{base}/file", params={"path": "no-such-file"}), 404, "not_found")
    _error(client.get(f"{base}/file", params={"path": "z-folder"}), 422, "file_unsupported")


def test_links_are_visible_but_never_traversed(make_studio, tmp_path: Path) -> None:
    client = make_studio().client
    root = tmp_path / "workspace"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "text.txt").write_text("outside", encoding="utf-8")
    link = root / "link"
    if sys.platform == "win32":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(other)], capture_output=True, check=False
        )
        assert result.returncode == 0, result.stderr
    else:
        link.symlink_to(other, target_is_directory=True)
    base = _endpoint(client, root)
    assert client.get(f"{base}/files").json()["entries"] == [
        {"name": "link", "path": "link", "kind": "unsupported"}
    ]
    _error(client.get(f"{base}/files", params={"path": "link"}), 422, "file_unsupported")
    _error(client.get(f"{base}/file", params={"path": "link/text.txt"}), 422, "file_unsupported")


def test_stale_missing_oversize_and_binary_files_are_not_overwritten(
    make_studio, tmp_path: Path
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "text.txt"
    target.write_text("base", encoding="utf-8")
    client = make_studio().client
    endpoint = f"{_endpoint(client, root)}/file"
    params = {"path": "text.txt"}
    original = client.get(endpoint, params=params).json()
    edit = {"text": "draft", "version": original["version"]}

    for data in (
        b"changed",
        b"x" * (workspace_files.MAX_FILE_BYTES + 1),
        b"\xff\x00",
    ):
        target.write_bytes(data)
        _error(client.put(endpoint, params=params, json=edit), 409, "file_changed")
        assert target.read_bytes() == data
    _error(client.get(endpoint, params=params), 422, "file_unsupported")
    binary_version = hashlib.sha256(target.read_bytes()).hexdigest()
    _error(
        client.put(endpoint, params=params, json={"text": "draft", "version": binary_version}),
        422,
        "file_unsupported",
    )
    target.unlink()
    _error(client.put(endpoint, params=params, json=edit), 409, "file_changed")
    assert not target.exists()


def test_two_saves_with_same_version_cannot_overwrite_each_other(
    make_studio, tmp_path: Path
) -> None:
    client = make_studio().client
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "test.txt"
    target.write_text("base", encoding="utf-8")
    endpoint = f"{_endpoint(client, root)}/file"
    params = {"path": "test.txt"}
    version = client.get(endpoint, params=params).json()["version"]

    def save(text: str):
        return client.put(endpoint, params=params, json={"text": text, "version": version})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, ("first", "second")))
    assert sorted(result.status_code for result in results) == [200, 409]
    assert target.read_text() == next(
        result.json()["text"] for result in results if result.is_success
    )


def test_file_mode_survives_save_and_read_only_file_stays_read_only(
    make_studio, tmp_path: Path
) -> None:
    client = make_studio().client
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "test.txt"
    target.write_text("base", encoding="utf-8")
    target.chmod(0o750)
    endpoint = f"{_endpoint(client, root)}/file"
    params = {"path": "test.txt"}
    version = client.get(endpoint, params=params).json()["version"]
    saved = client.put(endpoint, params=params, json={"text": "edited", "version": version})
    assert saved.status_code == 200, saved.text
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o750
    target.chmod(stat.S_IREAD)
    try:
        _error(
            client.put(
                endpoint, params=params, json={"text": "retry", "version": saved.json()["version"]}
            ),
            503,
            "unavailable",
        )
        assert target.read_text() == "edited"
    finally:
        target.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS alternate streams")
def test_saving_a_file_with_alternate_streams_preserves_the_original(make_studio, tmp_path: Path):
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "original.txt"
    target.write_text("base", encoding="utf-8")
    stream = root / "original.txt:Zone.Identifier"
    try:
        stream.write_bytes(b"[ZoneTransfer]\r\nZoneId=3\r\n")
    except OSError:
        pytest.skip("test volume does not support named streams")
    client = make_studio().client
    endpoint = f"{_endpoint(client, root)}/file"
    params = {"path": target.name}
    original = client.get(endpoint, params=params).json()
    assert original["text"] == "base"
    _error(
        client.put(endpoint, params=params, json={"text": "edit", "version": original["version"]}),
        422,
        "file_unsupported",
    )
    assert target.read_text() == "base"
    assert stream.read_bytes() == b"[ZoneTransfer]\r\nZoneId=3\r\n"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DACL")
def test_save_keeps_explicit_windows_access_control(make_studio, tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    target = root / "explicit.txt"
    target.write_text("base", encoding="utf-8")
    # 상속된 ACE를 명시적인 ACE로 바꿔 새 파일이 상속받을 기본 DACL과 구별한다.
    subprocess.run(["icacls", str(target), "/inheritance:d"], capture_output=True, check=True)
    before = subprocess.check_output(["icacls", str(target)])
    client = make_studio().client
    endpoint = f"{_endpoint(client, root)}/file"
    params = {"path": target.name}
    original = client.get(endpoint, params=params).json()
    saved = client.put(
        endpoint, params=params, json={"text": "edit", "version": original["version"]}
    )
    assert saved.status_code == 200, saved.text
    assert target.read_text() == "edit"
    assert subprocess.check_output(["icacls", str(target)]) == before
