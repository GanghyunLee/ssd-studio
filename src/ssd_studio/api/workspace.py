"""Workspace 파일, Git Studio와 변경분 검토 라우터."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response
from pydantic import Field

from ssd_studio.api.common import StudioRequest
from ssd_studio.models import (
    ReviewComment,
    ReviewCommentCreate,
    ReviewCommentEdit,
    WorkspaceChanges,
    WorkspaceDirectory,
    WorkspaceFileChange,
    WorkspaceTextFile,
)
from ssd_studio.services import StudioServices
from ssd_studio.services.git_models import (
    GitAction,
    GitDiff,
    GitDiffQuery,
    GitQuery,
    GitRepository,
    GitStatus,
)
from ssd_studio.services.git_studio import GitStudioService
from ssd_studio.services.path_open import PathApp
from ssd_studio.services.reviews import WorktreeReviewService
from ssd_studio.services.workspace_files import MAX_FILE_BYTES, MAX_PATH_LENGTH

DirectoryPath = Annotated[str, Query(max_length=MAX_PATH_LENGTH)]
FilePath = Annotated[str, Query(min_length=1, max_length=MAX_PATH_LENGTH)]


class WorkspaceFileUpdate(StudioRequest):
    text: str = Field(max_length=MAX_FILE_BYTES)
    version: str = Field(min_length=1, max_length=128)


class ProjectPathOpen(StudioRequest):
    app: PathApp


class WorkspacePathOpen(ProjectPathOpen):
    path: str = Field(default="", max_length=MAX_PATH_LENGTH)


def workspace_router(services: StudioServices) -> APIRouter:
    router = APIRouter(prefix="/projects/{project_id}/workspaces/{workspace_id}")

    @router.post("/open", status_code=204)
    async def open_workspace_path(
        project_id: str, workspace_id: str, body: WorkspacePathOpen
    ) -> Response:
        await services.workspace_files.open_workspace_path(
            project_id, workspace_id, body.path, body.app
        )
        return Response(status_code=204)

    @router.get("/files")
    async def list_workspace_directory(
        project_id: str, workspace_id: str, path: DirectoryPath = ""
    ) -> WorkspaceDirectory:
        return await services.workspace_files.list_directory(project_id, workspace_id, path)

    @router.get("/files/status")
    async def workspace_file_status(
        project_id: str, workspace_id: str
    ) -> list[WorkspaceFileChange]:
        return await services.workspace_files.git_status(project_id, workspace_id)

    @router.get("/file")
    async def read_workspace_file(
        project_id: str, workspace_id: str, path: FilePath
    ) -> WorkspaceTextFile:
        return await services.workspace_files.read_file(project_id, workspace_id, path)

    @router.get("/image")
    async def read_workspace_image(project_id: str, workspace_id: str, path: FilePath) -> Response:
        data, media_type = await services.workspace_files.read_image(project_id, workspace_id, path)
        return Response(content=data, media_type=media_type)

    @router.put("/file")
    async def save_workspace_file(
        project_id: str, workspace_id: str, path: FilePath, body: WorkspaceFileUpdate
    ) -> WorkspaceTextFile:
        return await services.workspace_files.save_file(
            project_id, workspace_id, path, body.text, body.version
        )

    reviews = WorktreeReviewService(services.projects, services.state)
    git_studio = GitStudioService(services.projects)

    @router.get("/git/repositories")
    async def git_repositories(project_id: str, workspace_id: str) -> list[GitRepository]:
        return await git_studio.repositories(project_id, workspace_id)

    @router.post("/git/status")
    async def git_status(project_id: str, workspace_id: str, body: GitQuery) -> GitStatus:
        return await git_studio.status(project_id, workspace_id, body)

    @router.post("/git/diff")
    async def git_diff(project_id: str, workspace_id: str, body: GitDiffQuery) -> GitDiff:
        return await git_studio.diff(project_id, workspace_id, body)

    @router.post("/git/action")
    async def git_action(project_id: str, workspace_id: str, body: GitAction) -> dict[str, str]:
        return await git_studio.action(project_id, workspace_id, body)

    @router.get("/changes")
    async def workspace_changes(project_id: str, workspace_id: str) -> WorkspaceChanges:
        return await reviews.changes(project_id, workspace_id)

    @router.post("/changes/comments")
    async def create_review_comment(
        project_id: str, workspace_id: str, body: ReviewCommentCreate
    ) -> ReviewComment:
        return await reviews.create(project_id, workspace_id, body)

    @router.patch("/changes/comments/{comment_id}")
    async def update_review_comment(
        project_id: str, workspace_id: str, comment_id: str, body: ReviewCommentEdit
    ) -> ReviewComment:
        return await reviews.update(project_id, workspace_id, comment_id, body)

    @router.delete(
        "/changes/comments/{comment_id}",
        status_code=204,
    )
    async def delete_review_comment(
        project_id: str, workspace_id: str, comment_id: str
    ) -> Response:
        await reviews.delete(project_id, workspace_id, comment_id)
        return Response(status_code=204)

    return router
