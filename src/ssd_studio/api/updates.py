"""GitHub Release 조회와 Windows 배포본 준비 API."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import sys
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, time
from zipfile import BadZipFile

import httpx2
from agent_network import (
    NetworkConfigurationError,
    NetworkSettings,
    create_http_client,
    default_settings_path,
    load_network_settings,
)
from fastapi import APIRouter, BackgroundTasks
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from ssd_studio import __version__
from ssd_studio.errors import ConflictError, UnavailableError, UnsupportedError
from ssd_studio.services.updates import (
    VerifiedRelease,
    find_prepared,
    publish_update,
    version_key,
)
from ssd_studio.update_launcher import last_failure

GITHUB_TOKEN_ENV = "SSD_STUDIO_GITHUB_TOKEN"
_REPO = "GanghyunLee/ssd-studio"
_API = f"https://api.github.com/repos/{_REPO}/releases"
_RELEASES = f"https://github.com/{_REPO}/releases"
_PUBLIC_TAG_PATH = f"/{_REPO}/releases/tag/"
_MAX_ZIP_BYTES = 1024**3
_DOWNLOAD_HOSTS = {
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "github-releases.githubusercontent.com",
}
_RELEASE_LOOKUP_ERRORS = (UnavailableError, httpx2.RequestError, httpx2.InvalidURL, TimeoutError)


class _Asset(BaseModel):
    id: int = Field(gt=0)
    name: str
    size: int = Field(ge=0)
    state: str
    digest: str | None = None


class _Release(BaseModel):
    tag_name: str
    draft: bool
    prerelease: bool
    assets: list[_Asset]


class AvailableUpdate(BaseModel):
    version: str
    release_url: str
    asset_name: str | None
    can_prepare: bool


class UpdateStatus(BaseModel):
    current_version: str
    update: AvailableUpdate | None


class PrepareUpdate(BaseModel):
    version: str


class PreparedUpdate(BaseModel):
    executable: str


class ApplyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str
    confirm_stop: bool = False


class _RateLimited(UnavailableError):
    def __init__(self, http_status: int, retry_at: float) -> None:
        super().__init__(
            f"GitHub API 요청 한도에 도달했습니다 (HTTP {http_status}). "
            "잠시 뒤 다시 확인하거나 브라우저에서 릴리스 페이지를 여세요.",
            code="update_rate_limited",
        )
        self.http_status = http_status
        self.retry_at = retry_at


def _asset_for(release: _Release, version: str) -> _Asset | None:
    canonical = "win-x64.zip"
    built_name = re.compile(rf"SSDStudio-{re.escape(version)}-[0-9a-f]+(?:-dirty)?-win-x64\.zip")
    return max(
        (
            asset
            for asset in release.assets
            if asset.state == "uploaded"
            and 0 < asset.size <= _MAX_ZIP_BYTES
            and (asset.name == canonical or built_name.fullmatch(asset.name))
        ),
        key=lambda asset: (asset.name == canonical, asset.id),
        default=None,
    )


@asynccontextmanager
async def _github_client() -> AsyncIterator[httpx2.AsyncClient]:
    try:
        network = await run_in_threadpool(
            load_network_settings, default_settings_path(), NetworkSettings()
        )
        client = await run_in_threadpool(
            create_http_client, network, timeout=15.0, headers={"User-Agent": "SSDStudio"}
        )
        async with client:
            yield client
    except NetworkConfigurationError:
        raise UnavailableError(
            "시스템 프록시 또는 인증서 설정을 적용하지 못했습니다.",
            code="update_network_settings",
        ) from None
    except (httpx2.RequestError, httpx2.InvalidURL, TimeoutError):
        raise UnavailableError(
            "GitHub에 연결할 수 없습니다. 프록시와 인증서 설정을 확인하세요.",
            code="update_connection",
        ) from None


def _api_headers(accept: str, token: str | None) -> dict[str, str]:
    headers = {"Accept": accept}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _rate_limited(response: httpx2.Response) -> bool:
    if response.status_code == 429:
        return True
    if response.status_code != 403:
        return False
    if response.headers.get("X-RateLimit-Remaining") == "0" or "Retry-After" in response.headers:
        return True
    if "json" not in response.headers.get("Content-Type", ""):
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    message = body.get("message") if isinstance(body, dict) else None
    return isinstance(message, str) and "secondary rate limit" in message.casefold()


def _number_header(response: httpx2.Response, name: str) -> float:
    try:
        value = float(response.headers.get(name, "0"))
    except ValueError:
        return 0.0
    return value if math.isfinite(value) else 0.0


def _retry_at(response: httpx2.Response) -> float:
    retry_after = _number_header(response, "Retry-After")
    reset_after = 0.0
    if response.headers.get("X-RateLimit-Remaining") == "0":
        reset_after = _number_header(response, "X-RateLimit-Reset") - time()
    wait = max(retry_after, reset_after)
    return monotonic() + (wait if wait > 0 else 60.0)


async def _latest_public_tag(client: httpx2.AsyncClient) -> str:
    latest_url = httpx2.URL(f"{_RELEASES}/latest")
    async with asyncio.timeout(8):
        response = await client.get(latest_url, follow_redirects=False)
    location = latest_url.join(response.headers.get("Location", ""))
    if (
        response.status_code not in {301, 302, 303, 307, 308}
        or location.scheme != "https"
        or location.host != "github.com"
        or location.port not in (None, 443)
        or location.userinfo
        or location.query
        or location.fragment
        or not location.path.casefold().startswith(_PUBLIC_TAG_PATH.casefold())
    ):
        raise UnavailableError("GitHub 공개 릴리스 태그를 확인할 수 없습니다.")
    tag = location.path[len(_PUBLIC_TAG_PATH) :]
    version_key(tag)
    return tag


async def _latest(
    client: httpx2.AsyncClient, token: str | None
) -> tuple[AvailableUpdate | None, _Asset | None]:
    async with asyncio.timeout(20):
        response = await client.get(
            f"{_API}/latest", headers=_api_headers("application/vnd.github+json", token)
        )
    if response.status_code in {401, 404}:
        raise UnavailableError(
            "GitHub 릴리스를 조회할 수 없습니다. 정식 릴리스 게시 여부와 "
            "비공개 저장소의 토큰 권한을 확인하세요.",
            code="update_release_access",
        )
    if _rate_limited(response):
        raise _RateLimited(response.status_code, _retry_at(response))
    if response.status_code == 403:
        raise UnavailableError(
            "GitHub 릴리스 조회가 거부됐습니다 (HTTP 403). "
            "사내 프록시에서 api.github.com 접근을 허용하는지 확인하세요. "
            "토큰을 사용하는 경우 저장소 읽기 권한도 확인하세요.",
            code="update_release_forbidden",
        )
    if not response.is_success:
        raise UnavailableError(f"GitHub 릴리스 조회에 실패했습니다 (HTTP {response.status_code}).")
    try:
        release = _Release.model_validate_json(response.content)
    except ValidationError:
        raise UnavailableError("GitHub 릴리스 응답을 해석할 수 없습니다.") from None
    if (
        release.draft
        or release.prerelease
        or version_key(release.tag_name) <= version_key(__version__)
    ):
        return None, None

    version = release.tag_name.removeprefix("v")
    asset = _asset_for(release, version)
    return AvailableUpdate(
        version=version,
        release_url=f"{_RELEASES}/tag/{release.tag_name}",
        asset_name=asset.name if asset else None,
        can_prepare=asset is not None and sys.platform == "win32",
    ), asset


def _download_url(response: httpx2.Response) -> httpx2.URL:
    url = httpx2.URL(response.headers.get("Location", ""))
    if (
        url.scheme != "https"
        or url.host not in _DOWNLOAD_HOSTS
        or url.port not in (None, 443)
        or url.userinfo
    ):
        raise UnavailableError("GitHub에서 올바르지 않은 다운로드 주소를 반환했습니다.")
    return url


async def _download(
    client: httpx2.AsyncClient, asset: _Asset, archive: Path, token: str | None
) -> None:
    request = client.build_request(
        "GET", f"{_API}/assets/{asset.id}", headers=_api_headers("application/octet-stream", token)
    )
    async with asyncio.timeout(300):
        response = await client.send(request, stream=True)
        try:
            if response.status_code == 302:
                await response.aclose()
                # 리다이렉트에는 GitHub API 토큰을 전달하지 않는다.
                response = await client.send(
                    client.build_request("GET", _download_url(response)), stream=True
                )
            if response.status_code != 200 or "json" in response.headers.get("Content-Type", ""):
                raise UnavailableError(
                    f"GitHub에서 업데이트 ZIP을 받지 못했습니다 (HTTP {response.status_code})."
                )
            received = 0
            digest = hashlib.sha256()
            with archive.open("xb") as file:
                async for chunk in response.aiter_bytes(chunk_size=256 * 1024):
                    received += len(chunk)
                    if received > asset.size:
                        raise UnavailableError("다운로드한 ZIP의 크기가 릴리스 정보와 다릅니다.")
                    digest.update(chunk)
                    await run_in_threadpool(file.write, chunk)
            if received != asset.size:
                raise UnavailableError("다운로드한 ZIP의 크기가 릴리스 정보와 다릅니다.")
            if asset.digest is not None and asset.digest != f"sha256:{digest.hexdigest()}":
                raise UnavailableError("다운로드한 ZIP의 SHA-256이 릴리스 정보와 다릅니다.")
        finally:
            await response.aclose()


def create_update_router(
    data_dir: Path,
    token: str | None = None,
    *,
    start_update: Callable[[VerifiedRelease], Callable[[], None]] | None = None,
    stop_server: Callable[[], None] | None = None,
    work_active: Callable[[], bool] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/updates")
    prepare_lock = asyncio.Lock()
    api_lock = asyncio.Lock()
    rate_limit: tuple[int, float] | None = None

    async def latest_api(
        client: httpx2.AsyncClient,
    ) -> tuple[AvailableUpdate | None, _Asset | None]:
        nonlocal rate_limit
        async with api_lock:
            if rate_limit is not None and monotonic() < rate_limit[1]:
                raise _RateLimited(*rate_limit)
            try:
                return await _latest(client, token)
            except _RateLimited as exc:
                rate_limit = (exc.http_status, exc.retry_at)
                raise

    @router.get("")
    async def check_update() -> UpdateStatus:
        async with _github_client() as client:
            tag = None
            if not token:
                # The API can still be reachable when the public web URL fails.
                with suppress(*_RELEASE_LOOKUP_ERRORS):
                    tag = await _latest_public_tag(client)
                if tag is not None and version_key(tag) <= version_key(__version__):
                    return UpdateStatus(current_version=__version__, update=None)
            try:
                update, _ = await latest_api(client)
            except _RELEASE_LOOKUP_ERRORS:
                if tag is None:
                    raise
                update = AvailableUpdate(
                    version=tag.removeprefix("v"),
                    release_url=f"{_RELEASES}/tag/{tag}",
                    asset_name=None,
                    can_prepare=False,
                )
        return UpdateStatus(current_version=__version__, update=update)

    @router.post("/prepare")
    async def prepare_update(body: PrepareUpdate) -> PreparedUpdate:
        if sys.platform != "win32":
            raise UnsupportedError("업데이트 ZIP 준비는 Windows에서 지원됩니다.")
        async with prepare_lock, _github_client() as client:
            update, asset = await latest_api(client)
            if update is None or update.version != body.version or asset is None:
                raise ConflictError("준비할 업데이트가 변경되었습니다. 업데이트를 다시 확인하세요.")
            root = data_dir / "updates"
            destination = root / f"{update.version}-{asset.id}"
            try:
                if cached := VerifiedRelease.load(root, destination.name):
                    executable = await run_in_threadpool(cached.verify)
                else:
                    root.mkdir(parents=True, exist_ok=True)
                    with TemporaryDirectory(prefix="download-", dir=root) as temporary:
                        archive = Path(temporary) / "release.zip"
                        await _download(client, asset, archive, token)
                        executable = await run_in_threadpool(publish_update, archive, destination)
            except TimeoutError:
                raise
            except (BadZipFile, EOFError, NotImplementedError, RuntimeError, zlib.error):
                raise UnavailableError("업데이트 ZIP을 읽거나 압축을 풀 수 없습니다.") from None
            except OSError:
                raise UnavailableError("업데이트 폴더에 파일을 저장할 수 없습니다.") from None
        return PreparedUpdate(executable=str(executable))

    @router.get("/local")
    async def local_update():
        release = await run_in_threadpool(find_prepared, data_dir, __version__)
        return {
            "can_restart": start_update is not None,
            "prepared": {"version": release.version, "executable": str(release.executable)}
            if release
            else None,
            "failure": last_failure(data_dir) or None,
        }

    @router.post("/apply", status_code=202)
    async def apply_update(body: ApplyUpdate, background: BackgroundTasks) -> None:
        if start_update is None or stop_server is None:
            raise UnsupportedError("자동 재시작은 Windows ZIP 배포본에서 지원됩니다.")

        def confirmation_required() -> bool:
            return not body.confirm_stop and work_active is not None and work_active()

        def confirmation_error() -> ConflictError:
            return ConflictError(
                "실행 중인 터미널 또는 에이전트 작업을 종료해야 합니다.",
                code="update_work_active",
            )

        async def stop_after_response() -> None:
            assert stop_server is not None
            stop_server()

        async with prepare_lock:
            release = await run_in_threadpool(find_prepared, data_dir, __version__, body.version)
            if release is None:
                raise ConflictError("검증이 완료된 새 버전을 먼저 준비하세요.")
            if confirmation_required():
                raise confirmation_error()
            try:
                cancel_update = await run_in_threadpool(start_update, release)
                if confirmation_required():
                    await run_in_threadpool(cancel_update)
                    raise confirmation_error()
            except OSError as exc:
                raise UnavailableError(
                    "업데이트 런처를 시작하거나 준비 파일을 읽을 수 없습니다."
                ) from exc
            background.add_task(stop_after_response)

    return router
