from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from ssd_studio.errors import ConflictError, UnavailableError
from ssd_studio.models import ReviewCommentCreate, ReviewCommentEdit
from ssd_studio.services import reviews as review_module
from ssd_studio.services.events import EventBus
from ssd_studio.services.projects import ProjectService, workspace_id_for
from ssd_studio.services.reviews import WorktreeReviewService
from ssd_studio.services.state import StateStore
from tests.conftest import GitRunner, StudioFactory


@pytest.fixture
def projects(state: StateStore, events: EventBus, git: str) -> ProjectService:
    return ProjectService(state, events, git=git)


@pytest.fixture
def reviews(projects: ProjectService, state: StateStore) -> WorktreeReviewService:
    return WorktreeReviewService(projects, state)


async def test_workspace_changes_compare_head_and_working_files(
    repo: Path, run_git: GitRunner, projects: ProjectService, reviews: WorktreeReviewService
) -> None:
    (repo / "to-delete").write_bytes(b"delete me\n")
    (repo / "recreated").write_bytes(b"original\n")
    (repo / ".env").write_bytes(b"tracked setting\n")
    (repo / "mode").write_bytes(b"same\n")
    (repo / ".gitignore").write_bytes(b"*.ignored\n.env\n")
    run_git(repo, "add", ".")
    run_git(repo, "add", "-f", ".env")
    run_git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "baseline")
    head = run_git(repo, "rev-parse", "HEAD").strip()

    (repo / "README.md").write_bytes(b"staged\n")
    run_git(repo, "add", "README.md")
    (repo / "README.md").write_bytes(b"working\n")
    run_git(repo, "rm", "-q", "recreated")
    (repo / "recreated").write_bytes(b"recreated after staged removal\n")
    run_git(repo, "rm", "--cached", "-q", ".env")
    (repo / ".env").write_bytes(b"local ignored secret\n")
    (repo / "cancelled").write_bytes(b"cancelled staged addition\n")
    run_git(repo, "add", "cancelled")
    (repo / "cancelled").unlink()
    run_git(repo, "update-index", "--chmod=+x", "mode")
    if sys.platform != "win32":
        await asyncio.to_thread((repo / "mode").chmod, 0o755)
    (repo / "to-delete").unlink()
    (repo / "신규 file").write_bytes(b"new\n")
    (repo / "scratch.ignored").write_bytes(b"ignored\n")
    (repo / "image.bin").write_bytes(b"image\0binary")
    (repo / "empty").touch()

    project = projects.register(str(repo))
    result = await reviews.changes(project.id, workspace_id_for(repo))
    files = {file.path: file for file in result.files}
    assert result.head == head
    assert files.keys() == {
        ".env",
        "README.md",
        "recreated",
        "to-delete",
        "mode",
        "신규 file",
        "image.bin",
        "empty",
    }
    assert [line.model_dump() for line in files["README.md"].lines] == [
        {"kind": "hunk", "old_line": None, "new_line": None, "text": "@@ -1 +1 @@"},
        {"kind": "delete", "old_line": 1, "new_line": None, "text": "hello"},
        {"kind": "add", "old_line": None, "new_line": 1, "text": "working"},
    ]
    assert files["recreated"].status == "modified"
    assert files["recreated"].lines[-1].text == "recreated after staged removal"
    assert files[".env"].status == "deleted"
    assert [(line.kind, line.text) for line in files[".env"].lines[1:]] == [
        ("delete", "tracked setting")
    ]
    assert files["to-delete"].status == "deleted"
    assert files["to-delete"].lines[-1].old_line == 1
    assert files["신규 file"].status == "added"
    assert files["신규 file"].lines[-1].new_line == 1
    assert (files["mode"].status, files["mode"].reason, files["mode"].lines) == (
        "modified",
        "mode_change",
        [],
    )
    assert files["image.bin"].reason == "binary" and files["image.bin"].lines == []
    assert files["empty"].reason == "empty_file"
    assert run_git(repo, "show", ":README.md").strip() == "staged"


async def test_unborn_head_and_file_limits(
    tmp_path: Path,
    run_git: GitRunner,
    projects: ProjectService,
    reviews: WorktreeReviewService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "unborn"
    root.mkdir()
    run_git(root, "init", "-q", "-b", "main")
    (root / "staged").write_bytes(b"first\n")
    run_git(root, "add", "staged")
    (root / "staged").write_bytes(b"second\n\nthird")
    (root / "large").write_bytes(b"x" * 25)
    (root / "several").write_bytes(b"one\ntwo\nthree\n")
    monkeypatch.setattr(review_module, "_MAX_FILE_BYTES", 24)
    monkeypatch.setattr(review_module, "_MAX_FILE_LINES", 3)
    project = projects.register(str(root))
    result = await reviews.changes(project.id, workspace_id_for(root))
    assert result.head is None
    assert [(file.path, file.status, file.reason) for file in result.files] == [
        ("large", "added", "file_limit"),
        ("several", "added", "diff_limit"),
        ("staged", "added", "diff_limit"),
    ]
    monkeypatch.setattr(review_module, "_MAX_FILE_LINES", 5)
    monkeypatch.setattr(review_module, "_MAX_LINES", 4)
    result = await reviews.changes(project.id, workspace_id_for(root))
    assert [line.text for line in result.files[1].lines] == [
        "@@ -0,0 +1,3 @@",
        "one",
        "two",
        "three",
    ]
    assert result.files[2].reason == "diff_limit" and result.files[2].lines == []
    monkeypatch.setattr(review_module, "_MAX_FILES", 2)
    with pytest.raises(UnavailableError, match="개수 제한"):
        await reviews.changes(project.id, workspace_id_for(root))


async def test_registered_subdirectory_reviews_only_its_selected_worktree(
    repo: Path,
    run_git: GitRunner,
    projects: ProjectService,
    reviews: WorktreeReviewService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scoped = repo / " space한글"
    scoped.mkdir()
    (scoped / "file.txt").write_bytes(b"head\n")
    run_git(repo, "add", ".")
    run_git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "subdir")
    project = projects.register(str(scoped))
    linked = await projects.add_worktree(project.id, "review", True)
    linked_dir = Path(linked.path)
    (linked_dir / "file.txt").write_bytes(b"linked branch head\n")
    run_git(linked_dir, "add", "file.txt")
    run_git(linked_dir, "-c", "commit.gpgsign=false", "commit", "-qm", "linked HEAD")
    linked_head = run_git(linked_dir, "rev-parse", "HEAD").strip()
    (linked_dir / "file.txt").write_bytes(b"linked\n")
    (linked_dir / "untracked.txt").write_bytes(b"only in linked\n")
    (linked_dir.parent / "README.md").write_bytes(b"outside scope\n")
    (scoped / "file.txt").write_bytes(b"main\n")
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo))
    monkeypatch.setenv("GIT_INDEX_FILE", str(repo / ".git" / "index"))

    result = await reviews.changes(project.id, linked.id)
    assert result.head == linked_head
    assert result.files[0].lines[1].text == "linked branch head"
    assert [(file.path, file.lines[-1].text) for file in result.files] == [
        ("file.txt", "linked"),
        ("untracked.txt", "only in linked"),
    ]
    main = await reviews.changes(project.id, workspace_id_for(scoped))
    assert main.head != linked_head
    assert [(file.path, file.lines[-1].text) for file in main.files] == [("file.txt", "main")]


async def test_review_never_runs_configured_git_diff_programs(
    repo: Path,
    run_git: GitRunner,
    projects: ProjectService,
    reviews: WorktreeReviewService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (repo / ".gitattributes").write_bytes(b"README.md diff=review filter=review\nopaque -diff\n")
    run_git(repo, "add", ".gitattributes")
    run_git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "attributes")
    run_git(repo, "config", "diff.review.command", "touch diff-ran")
    run_git(repo, "config", "diff.review.textconv", "touch textconv-ran")
    run_git(repo, "config", "filter.review.clean", "touch clean-ran; cat")
    run_git(repo, "config", "core.fsmonitor", "touch monitor-ran")
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "touch external-ran")
    (repo / "README.md").write_bytes(b"new text\n")
    (repo / "opaque").write_bytes(b"plain bytes marked binary\n")
    project = projects.register(str(repo))
    result = await reviews.changes(project.id, workspace_id_for(repo))
    assert result.files[0].path == "README.md" and result.files[0].lines[-1].text == "new text"
    assert result.files[1].path == "opaque" and result.files[1].reason == "binary"
    assert not await asyncio.to_thread(lambda: list(repo.glob("*-ran")))


async def test_review_does_not_follow_links_outside_workspace(
    repo: Path,
    tmp_path: Path,
    projects: ProjectService,
    reviews: WorktreeReviewService,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file.txt").write_bytes(b"outside secret\n")
    try:
        (repo / "file-link").symlink_to(outside / "file.txt")
    except OSError as exc:
        pytest.skip(f"symlinks are unavailable: {exc}")
    sub = repo / "sub" / "dir"
    (sub / "file.txt").unlink()
    sub.rmdir()
    sub.symlink_to(outside, target_is_directory=True)
    project = projects.register(str(repo))
    result = await reviews.changes(project.id, workspace_id_for(repo))
    assert result.files
    files = {file.path: file for file in result.files}
    assert set(files) == {"file-link", "sub/dir", "sub/dir/file.txt"}
    assert all(
        files[path].reason == "symlink" and not files[path].lines
        for path in ("file-link", "sub/dir")
    )
    deleted = files["sub/dir/file.txt"]
    assert deleted.status == "deleted"
    assert [(line.kind, line.text) for line in deleted.lines[1:]] == [("delete", "x")]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions only")
async def test_review_does_not_follow_a_parent_junction(
    repo: Path,
    tmp_path: Path,
    projects: ProjectService,
    reviews: WorktreeReviewService,
    run_git: GitRunner,
) -> None:
    from _winapi import CreateJunction

    child = repo / "sub" / "dir" / "child"
    child.mkdir()
    (child / "tracked").write_bytes(b"tracked text\n")
    run_git(repo, "add", ".")
    run_git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "scoped workspace")
    project = projects.register(str(child))
    linked = await projects.add_worktree(project.id, "junction", True)
    linked_child = Path(linked.path)
    (linked_child / "tracked").unlink()
    await asyncio.to_thread(linked_child.rmdir)
    (linked_child.parent / "file.txt").unlink()
    await asyncio.to_thread(linked_child.parent.rmdir)
    outside = tmp_path / "outside"
    (outside / "child").mkdir(parents=True)
    (outside / "child" / "private").write_bytes(b"outside secret\n")
    CreateJunction(str(outside), str(linked_child.parent))

    with pytest.raises(UnavailableError, match="안전하게 읽을 수 없다"):
        await reviews.changes(project.id, linked.id)

    main_project = projects.register(str(repo))
    linked_root = linked_child.parents[2]
    result = await reviews.changes(main_project.id, workspace_id_for(linked_root))
    assert all("private" not in file.path for file in result.files)
    assert all("outside secret" not in line.text for file in result.files for line in file.lines)


async def test_review_comment_context_staleness_and_atomic_update(
    repo: Path,
    run_git: GitRunner,
    git: str,
    projects: ProjectService,
    reviews: WorktreeReviewService,
    state: StateStore,
    events: EventBus,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file = repo / "README.md"
    lines = [f"line {index}" for index in range(1, 21)]
    file.write_bytes(("\n".join(lines) + "\n").encode())
    run_git(repo, "add", "README.md")
    run_git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", "anchor")
    project = projects.register(str(repo))
    workspace = workspace_id_for(repo)
    linked = await projects.add_worktree(project.id, "comments", True)
    lines[0] = "first change"
    lines[-1] = "last change"
    file.write_bytes(("\n".join(lines) + "\n").encode())
    add = ReviewCommentCreate(
        path="README.md",
        side="add",
        line=20,
        text="last change",
        context=" line 19\n-line 20\n+last change",
        body="Last line?",
    )
    delete = ReviewCommentCreate(
        path="README.md",
        side="delete",
        line=1,
        text="line 1",
        context="-line 1\n+first change\n line 2",
        body="First line?",
    )
    first, second = await asyncio.gather(
        reviews.create(project.id, workspace, add),
        reviews.create(project.id, workspace, delete),
    )
    assert first.id != second.id and not first.stale and not second.stale
    assert (await reviews.changes(project.id, linked.id)).comments == []
    assert "stale" not in json.loads(state.path.read_bytes())["review_comments"][0]

    reloaded = StateStore(state.path)
    service = WorktreeReviewService(ProjectService(reloaded, events, git=git), reloaded)
    assert {item.id for item in (await service.changes(project.id, workspace)).comments} == {
        first.id,
        second.id,
    }
    lines[18] = "adjacent change"
    file.write_bytes(("\n".join(lines) + "\n").encode())
    result = await service.changes(project.id, workspace)
    assert {item.id: item.stale for item in result.comments} == {first.id: True, second.id: False}
    assert next(item for item in result.comments if item.id == first.id).context == add.context
    with pytest.raises(ConflictError) as conflict:
        await service.create(project.id, workspace, add)
    assert conflict.value.status == 409

    def fail_write(_draft: object) -> None:
        raise PermissionError("out of space")

    with monkeypatch.context() as patch:
        patch.setattr(reloaded, "_write", fail_write)
        with pytest.raises(PermissionError):
            await service.update(project.id, workspace, second.id, ReviewCommentEdit(body="new"))
    assert (
        next(item for item in reloaded.snapshot().review_comments if item.id == second.id).body
        == delete.body
    )
    edited = await service.update(
        project.id, workspace, first.id, ReviewCommentEdit(body="updated")
    )
    assert edited.stale and edited.context == add.context and edited.body == "updated"
    await service.delete(project.id, workspace, second.id)
    assert [item.id for item in StateStore(state.path).snapshot().review_comments] == [first.id]


def test_worktree_review_api(make_studio: StudioFactory, repo: Path, tmp_path: Path) -> None:
    studio = make_studio()
    client = studio.client
    prefix = "/api/studio/projects"
    project = client.post(prefix, json={"path": str(repo)}).json()
    unrelated = tmp_path / "plain"
    unrelated.mkdir()
    plain = client.post(prefix, json={"path": str(unrelated)}).json()
    linked = client.post(
        f"{prefix}/{project['id']}/worktrees", json={"branch": "api-review", "new_branch": True}
    ).json()
    main = workspace_id_for(repo)
    base = f"{prefix}/{project['id']}/workspaces/{main}/changes"
    linked_base = f"{prefix}/{project['id']}/workspaces/{linked['id']}/changes"
    (repo / "README.md").write_bytes(b"changed\n")
    diff = client.get(base)
    assert diff.status_code == 200, diff.text
    assert diff.json()["files"][0]["lines"][-1]["text"] == "changed"

    anchor = {
        "path": "README.md",
        "side": "add",
        "line": 1,
        "text": "changed",
        "context": "-hello\n+changed",
        "body": "review this",
    }
    for patch in (
        {"context": "+changed"},
        {"path": "../README.md"},
        {"line": 2},
        {"side": "delete"},
    ):
        rejected = client.post(f"{base}/comments", json={**anchor, **patch})
        assert rejected.status_code == 409, rejected.text
    assert client.post(f"{base}/comments", json={**anchor, "line": True}).status_code == 422
    created = client.post(f"{base}/comments", json=anchor)
    assert created.status_code == 200, created.text
    comment = created.json()
    assert comment == {**anchor, "id": comment["id"], "stale": False}
    comment_url = f"{base}/comments/{comment['id']}"
    assert client.get(linked_base).json()["comments"] == []
    linked_comment = f"{linked_base}/comments/{comment['id']}"
    assert client.patch(linked_comment, json={"body": "other"}).status_code == 404
    assert client.delete(linked_comment).status_code == 404
    assert client.get(f"{prefix}/{plain['id']}/workspaces/{main}/changes").status_code == 404
    plain_base = f"{prefix}/{plain['id']}/workspaces/{workspace_id_for(unrelated)}/changes"
    assert client.get(plain_base).json()["error"]["code"] == "not_git"

    assert client.patch(comment_url, json={"body": "updated"}).json()["body"] == "updated"
    (repo / "README.md").write_bytes(b"changed again\n")
    assert client.get(base).json()["comments"] == [{**comment, "body": "updated", "stale": True}]
    deleted = client.delete(comment_url)
    assert deleted.status_code == 204 and deleted.content == b""
    assert client.delete(comment_url).status_code == 404
    assert client.get(base).json()["comments"] == []
