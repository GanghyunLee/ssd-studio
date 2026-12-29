"""설정 화면에서 관리하는 Local LLM 파일 쓰기 (`<data_dir>/local-llms/<id>.yaml`, docs 4.2, 6).

사용자가 주석을 달아 고치는 `providers.yaml`은 다시 쓰지 않는다. 화면에서 추가한 Local LLM은 관리
디렉터리에 agent-loom Local LLM YAML 하나씩으로 두고, `ProviderCatalog`가 읽어 Provider로 붙인다.
여기에는 파일 만들기·읽기·바꾸기·지우기와 검증만 있다. 라우트는 `mount.py`가 붙인다.

쓰기는 같은 디렉터리의 임시 파일(`.`으로 시작해 카탈로그가 보지 않는다)에 쓰고 agent-loom 로더로
검증한 뒤 옮긴다. 만들기는 하드 링크로 옮겨 이미 있는 파일을 덮어쓰지 않는다.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import unicodedata
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from ssd_studio.agent.providers import (
    MANAGED_SUFFIX,
    SECRET_FIELD_ERROR,
    ProviderCatalog,
    has_secret_field,
    is_device_name,
    is_provider_id,
)
from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError, UnavailableError

MAX_TEXT = 64 * 1024
"""편집기로 저장할 수 있는 YAML 크기(UTF-8 바이트)."""

ServerType = Literal["ollama", "llama.cpp", "openai"]
"""agent-loom `LocalServerType`. `openai`는 그 밖의 OpenAI 호환 서버(LM Studio, vLLM 등)."""

# 서버 종류별 endpoint 이름(파일 안에서만 쓰인다)과 주석.
_ENDPOINTS: dict[str, tuple[str, str]] = {
    "ollama": ("ollama", "Ollama"),
    "llama.cpp": ("llama_cpp", "llama.cpp (llama-server)"),
    "openai": ("server", "OpenAI 호환 서버(LM Studio, vLLM 등)"),
}
_CONTROL = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_URL = TypeAdapter(AnyHttpUrl)
_PLAIN_EXTRA = frozenset("_.:/+@ -()")
_HISTORY_SUFFIX = ".sqlite3"
"""대화 기록 DB(`<data>/sessions/<workspace_id>/<provider_id>.sqlite3`, AgentHub)."""
# `api_key_env`로 받지 않는 이름. 키 보호(docs 7.10)는 이름을 터미널·exec·git 자식 프로세스
# 환경에서 빼고 서버를 다시 시작할 때까지 되돌리지 않으므로, 잘못 적으면 셸이 망가진다.
_SYSTEM_ENV = frozenset(
    name.casefold()
    for name in (
        "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "HOME",
        "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "TEMP", "TMP", "TMPDIR", "APPDATA",
        "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "USERNAME", "USER", "LOGNAME", "SHELL",
        "LANG", "TERM", "PSMODULEPATH", "WSLENV", "SSH_AUTH_SOCK",
    )
)  # fmt: skip
_SYSTEM_ENV_ERROR = (
    "시스템 환경 변수(PATH 등)는 api_key_env로 쓸 수 없다. 키를 담을 변수를 따로 만든다."
)


class LocalLLMSpec(BaseModel):
    """`POST /agent/local-llms` 입력. 값은 오류 문구에 싣지 않는다(키를 잘못 넣었을 수 있다)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)

    label: str = Field(min_length=1, max_length=80)
    id: str | None = Field(default=None, max_length=40)
    server_type: ServerType
    base_url: str = Field(min_length=1, max_length=2048)
    models: list[str] = Field(min_length=1, max_length=50)
    context_window: int | None = Field(default=None, gt=1, le=100_000_000)
    api_key_env: str | None = Field(default=None, max_length=100)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        if _CONTROL.search(value):
            raise ValueError("이름에 제어 문자를 쓸 수 없다")
        return value

    @field_validator("id")
    @classmethod
    def _id(cls, value: str | None) -> str | None:
        if not value:
            return None
        if is_device_name(value):
            raise ValueError("Windows 장치 이름(CON, NUL, COM1 등)은 id로 쓸 수 없다")
        if not is_provider_id(value):
            raise ValueError(
                "id는 영문자·숫자로 시작하고 영문자·숫자·`_`·`-`만 쓸 수 있다(40자 이하)"
            )
        return value

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, value: str) -> str:
        try:
            url = _URL.validate_python(value)
        except ValidationError:
            raise ValueError("http:// 또는 https://로 시작하는 주소여야 한다") from None
        if _CONTROL.search(value) or any(
            part is not None for part in (url.username, url.password, url.query, url.fragment)
        ):
            raise ValueError("주소에 사용자 정보, 쿼리(?), 조각(#)을 넣을 수 없다")
        return value

    @field_validator("models")
    @classmethod
    def _models(cls, value: list[str]) -> list[str]:
        models = [model.strip() for model in value if model.strip()]
        if not models:
            raise ValueError("모델을 하나 이상 적는다")
        if any(len(model) > 128 or _CONTROL.search(model) for model in models):
            raise ValueError("모델 id는 128자 이하이고 제어 문자를 쓸 수 없다")
        if len(set(models)) != len(models):
            raise ValueError("같은 모델이 두 번 있다")
        return models

    @field_validator("api_key_env")
    @classmethod
    def _api_key_env(cls, value: str | None) -> str | None:
        if not value:
            return None
        if not _ENV_NAME.fullmatch(value):
            raise ValueError(
                "환경 변수 이름은 영문자·`_`로 시작하고 영문자·숫자·`_`만 쓸 수 있다(키 값이 아님)"
            )
        if value.casefold() in _SYSTEM_ENV:
            raise ValueError(_SYSTEM_ENV_ERROR)
        return value


class LocalLLMFile(BaseModel):
    """`GET/PUT /agent/local-llms/{id}`, `POST /agent/local-llms` 응답."""

    id: str
    path: str
    text: str


class LocalLLMStore:
    """관리 디렉터리의 파일을 바꾸고, 바꾼 뒤 카탈로그가 바로 다시 읽게 한다(키 보호 포함)."""

    def __init__(self, catalog: ProviderCatalog, *, sessions_dir: Path | None = None) -> None:
        """`sessions_dir`: 대화 기록 DB 디렉터리(`<data>/sessions/<workspace_id>/<id>.sqlite3`).
        주면 이름에서 id를 만들 때 지운 Local LLM의 기록이 남은 id를 피한다."""
        self._catalog = catalog
        self._sessions_dir = sessions_dir
        self.directory = catalog.managed_dir

    def read(self, local_llm_id: str) -> LocalLLMFile:
        path = self._existing(local_llm_id)
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            raise _not_found(local_llm_id) from None
        except UnicodeError:
            raise InvalidRequestError("파일을 UTF-8로 읽지 못했다.") from None
        except OSError as exc:
            raise UnavailableError(f"파일을 읽지 못했다: {exc.strerror or exc}") from None
        return LocalLLMFile(id=local_llm_id, path=str(path), text=text)

    def create(self, spec: LocalLLMSpec) -> LocalLLMFile:
        reserved = self._catalog.reserved_ids()
        if reserved is None:
            raise UnavailableError(
                "providers.yaml을 읽지 못해 id가 겹치는지 확인할 수 없다. 그 파일을 먼저 고친다.",
                code="providers_unreadable",
            )
        if spec.id is not None:
            if spec.id.casefold() in reserved:
                raise ConflictError(
                    f"이미 다른 Provider가 쓰는 id다: {spec.id}", code="provider_exists"
                )
            local_llm_id = spec.id
        else:
            # 지운 Local LLM의 대화 기록이 남은 id는 피한다. 같은 이름으로 다시 추가한 (다른) 서버가
            # 그 대화를 이어받아 기록을 그 서버로 보내지 않게 하기 위함이다. id를 직접 적으면 그대로
            # 쓴다(그 기록을 이어 가려는 경우).
            local_llm_id = derive_id(spec.label, reserved | self._history_ids())
        text = render_local_llm_yaml(spec)
        _check_rendered(text, spec)
        target = self._path(local_llm_id)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise UnavailableError(f"디렉터리를 만들지 못했다: {exc.strerror or exc}") from None
        temp = self._validated_temp(text)
        try:
            _create_exclusive(temp, target, text)
        except FileExistsError:
            raise ConflictError(
                f"같은 id의 Local LLM 파일이 이미 있다: {local_llm_id}", code="provider_exists"
            ) from None
        except OSError as exc:
            raise UnavailableError(f"파일을 만들지 못했다: {exc.strerror or exc}") from None
        finally:
            _discard(temp)
        self._catalog.load()
        return LocalLLMFile(id=local_llm_id, path=str(target), text=text)

    async def update(
        self, local_llm_id: str, text: str, *, expected_text: str | None = None
    ) -> LocalLLMFile:
        target = self._existing(local_llm_id)
        temp = self._validated_temp(text)

        def replace_if_current() -> None:
            # Check again on every retry, without yielding between the check and replace.
            if expected_text is not None:
                try:
                    current = target.read_text(encoding="utf-8-sig")
                except FileNotFoundError:
                    raise _not_found(local_llm_id) from None
                except UnicodeError:
                    raise InvalidRequestError("파일을 UTF-8로 읽지 못했다.") from None
                if current != expected_text:
                    raise ConflictError(
                        "다른 창에서 파일을 변경했습니다. 편집기를 다시 열어 주세요."
                    )
            os.replace(temp, target)

        try:
            await _retry(replace_if_current)
        except OSError as exc:
            raise UnavailableError(f"파일을 저장하지 못했다: {exc.strerror or exc}") from None
        finally:
            _discard(temp)
        self._catalog.load()
        return LocalLLMFile(id=local_llm_id, path=str(target), text=text)

    async def delete(self, local_llm_id: str) -> None:
        """파일만 지운다. 그 Provider의 대화 기록 DB는 남긴다(같은 id로 다시 만들면 이어진다)."""
        target = self._existing(local_llm_id)
        try:
            await _retry(target.unlink)
        except FileNotFoundError:
            raise _not_found(local_llm_id) from None
        except OSError as exc:
            raise UnavailableError(f"파일을 지우지 못했다: {exc.strerror or exc}") from None
        self._catalog.load()

    def _history_ids(self) -> frozenset[str]:
        """대화 기록 DB가 있는 Provider id(소문자). 어느 Workspace든 하나라도 있으면 넣는다."""
        if self._sessions_dir is None:
            return frozenset()
        ids: set[str] = set()
        try:
            with os.scandir(self._sessions_dir) as workspaces:
                folders = [entry.path for entry in workspaces if entry.is_dir()]
        except OSError:
            return frozenset()
        for folder in folders:
            with suppress(OSError), os.scandir(folder) as scan:
                ids.update(
                    entry.name.removesuffix(_HISTORY_SUFFIX).casefold()
                    for entry in scan
                    if entry.name.endswith(_HISTORY_SUFFIX)
                )
        return frozenset(ids)

    def _path(self, local_llm_id: str) -> Path:
        # id 규칙(영문자·숫자·`_`·`-`)이 경로 구분자와 `..`을 막는다.
        if not is_provider_id(local_llm_id):
            raise _not_found(local_llm_id)
        return self.directory / f"{local_llm_id}{MANAGED_SUFFIX}"

    def _existing(self, local_llm_id: str) -> Path:
        """이름이 대소문자까지 같은 파일. Windows에서 `LAB`으로 `lab.yaml`을 고치면 파일 이름(곧
        Provider id)이 바뀔 수 있으므로 대소문자가 다르면 없는 것으로 본다."""
        path = self._path(local_llm_id)
        try:
            names = os.listdir(self.directory)
        except OSError:
            names = []
        if path.name not in names or not path.is_file():
            raise _not_found(local_llm_id)
        return path

    def _validated_temp(self, text: str) -> Path:
        """검증한 내용을 쓴 임시 파일. 실패하면 임시 파일을 지우고 `InvalidRequestError`."""
        check_text(text)
        from agent_openai import LocalLLMConfigError, load_local_llm_config

        try:
            handle, name = tempfile.mkstemp(prefix=".local-llm-", suffix=".tmp", dir=self.directory)
        except OSError as exc:
            raise UnavailableError(f"임시 파일을 만들지 못했다: {exc.strerror or exc}") from None
        temp = Path(name)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            # Runtime이 실제로 쓰는 로더로 읽는다. 메시지에는 입력 값이 실리지 않는다.
            load_local_llm_config(temp)
        except LocalLLMConfigError as exc:
            _discard(temp)
            raise InvalidRequestError(f"Local LLM 설정 오류 — {exc}") from None
        except (ValueError, RecursionError):
            _discard(temp)
            raise InvalidRequestError("YAML 값을 해석하지 못했다(날짜 형식 등).") from None
        except BaseException:
            _discard(temp)
            raise
        return temp


def check_text(text: str) -> None:
    """YAML 문법, 크기, 키 값 필드, 시스템 환경 변수 이름. agent-loom 로더 검증 전에 짧은 이유를
    준다."""
    if len(text.encode("utf-8", "surrogatepass")) > MAX_TEXT:
        raise InvalidRequestError(f"파일이 너무 크다({MAX_TEXT // 1024}KB 이하).")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" ({mark.line + 1}번째 줄)" if mark is not None else ""
        raise InvalidRequestError(f"YAML 문법 오류{where}.") from None
    except (ValueError, RecursionError):
        # 잘못된 날짜 같은 값은 YAMLError가 아닌 ValueError로 나온다.
        raise InvalidRequestError("YAML 값을 해석하지 못했다(날짜 형식 등).") from None
    if not isinstance(data, dict):
        raise InvalidRequestError(
            "최상위는 `providers`, `default_model` 등을 담은 매핑이어야 한다(agent-loom Local LLM "
            "YAML 형식)."
        )
    if has_secret_field(data):
        raise InvalidRequestError(SECRET_FIELD_ERROR)
    endpoints = data.get("providers")
    if isinstance(endpoints, dict):
        for endpoint in endpoints.values():
            name = endpoint.get("api_key_env") if isinstance(endpoint, dict) else None
            if isinstance(name, str) and name.casefold() in _SYSTEM_ENV:
                raise InvalidRequestError(_SYSTEM_ENV_ERROR)


def derive_id(label: str, reserved: frozenset[str]) -> str:
    """이름에서 만든 id. 영문자·숫자만 남기고(겹치면 `-2`, `-3`…), 남는 것이 없으면 `local-N`.

    `reserved`는 소문자로 맞춘 id들이다(`ProviderCatalog.reserved_ids`).
    """
    ascii_label = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_label.lower()).strip("-")[:40].rstrip("-")
    if slug and is_provider_id(slug):
        candidate, number = slug, 2
        while candidate in reserved:
            suffix = f"-{number}"
            candidate = slug[: 40 - len(suffix)].rstrip("-") + suffix
            number += 1
        return candidate
    number = 1
    while f"local-{number}" in reserved:
        number += 1
    return f"local-{number}"


def render_local_llm_yaml(spec: LocalLLMSpec) -> str:
    """주석이 달린 agent-loom Local LLM YAML. 첫 모델이 기본 모델이다."""
    endpoint, server_label = _ENDPOINTS[spec.server_type]
    lines = [
        "# SSD Studio 설정 > Provider에서 추가한 Local LLM. 형식은 agent-loom의",
        "# examples/local-llm.example.yaml과 같다. 저장하면 다음 요청부터 반영된다.",
        '# API 키 값은 적지 않는다. 키가 필요한 서버면 api_key_env에 환경 변수 "이름"만 적는다.',
        f"label: {_scalar(spec.label)}",
        f"default_model: {_scalar(spec.models[0])}  # 채팅에서 처음 선택되는 모델",
        "# steps: 50  # 생략하면 단계 제한 없음. 지정하면 마지막 단계는 도구 없이 답변만 한다.",
        "providers:",
        f"  {endpoint}:  # {server_label}",
        f"    base_url: {_scalar(spec.base_url)}",
        f"    server_type: {spec.server_type}  # ollama | llama.cpp | openai(그 밖의 OpenAI 호환)",
    ]
    if spec.server_type == "llama.cpp":
        lines.append("    token_counting: llama.cpp  # 서버의 토큰 계산 API(없으면 추정)")
    if spec.api_key_env is not None:
        # `NULL`, `Yes` 같은 이름은 따옴표 없이 쓰면 YAML이 null·bool로 읽는다.
        lines.append(f"    api_key_env: {_scalar(spec.api_key_env)}")
    else:
        lines.append("    # api_key_env: MY_LLM_KEY")
    lines += [
        "    # 모델마다 더 적을 수 있는 값: context_window(서버에서 조회하지 못할 때의 컨텍스트",
        "    # 한도), max_output_tokens(context_window보다 작게), reasoning: {selectable: true}",
        "    # (채팅에서 추론을 켜고 끔), supports_tools: false(도구 호출을 못 하는 모델).",
        "    models:",
    ]
    for model in spec.models:
        lines.append(f"      - id: {_scalar(model)}")
        if spec.context_window is not None:
            lines.append(f"        context_window: {spec.context_window}")
    return "\n".join(lines) + "\n"


def _scalar(value: str) -> str:
    """YAML 스칼라. 그대로 읽히는 값만 따옴표 없이 쓰고 나머지는 JSON 문자열(YAML 큰따옴표)."""
    plain = (
        value == value.strip()
        and value != ""
        and (value[0].isalnum() or value[0] in "_./")
        and all(char.isalnum() or char in _PLAIN_EXTRA for char in value)
        and ": " not in value
        and not value.endswith(":")
    )
    if plain:
        # 없는 날짜(2001-02-30) 같은 값은 YAMLError가 아닌 ValueError로 나온다. 따옴표로 쓴다.
        with suppress(yaml.YAMLError, ValueError, RecursionError):
            if yaml.safe_load(value) == value:
                return value
    return json.dumps(value, ensure_ascii=False)


def _check_rendered(text: str, spec: LocalLLMSpec) -> None:
    """만든 YAML이 입력 값을 그대로 담았는지 확인한다(따옴표 처리 실수 방지)."""
    try:
        data: Any = yaml.safe_load(text)
        endpoint = data["providers"][_ENDPOINTS[spec.server_type][0]]
        same = (
            data["label"] == spec.label
            and data["default_model"] == spec.models[0]
            and endpoint["base_url"] == spec.base_url
            and [model["id"] for model in endpoint["models"]] == spec.models
            and endpoint.get("api_key_env") == spec.api_key_env
        )
    except (yaml.YAMLError, KeyError, TypeError, AttributeError):
        same = False
    if not same:
        raise InvalidRequestError("입력 값을 YAML로 옮기지 못했다. 이름이나 모델 id를 확인한다.")


def _create_exclusive(source: Path, target: Path, text: str) -> None:
    """`target`이 없을 때만 만든다(있으면 `FileExistsError`). 하드 링크로 한 번에 나타나게 한다."""
    try:
        os.link(source, target)
        return
    except FileExistsError:
        raise
    except OSError:
        pass  # 하드 링크를 지원하지 않는 파일 시스템. 배타적으로 열어 쓴다.
    with target.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


async def _retry(action: Callable[[], object]) -> None:
    """Windows에서 백신·인덱서나 읽는 쪽이 파일을 잠깐 열고 있으면 PermissionError가 난다.
    기다리는 동안 이벤트 루프를 막지 않는다(파일 작업 자체는 짧아 루프에서 한다)."""
    for attempt in range(10):
        try:
            action()
            return
        except PermissionError:
            if attempt == 9:
                raise
            await asyncio.sleep(0.05)


def _discard(temp: Path) -> None:
    """임시 파일을 지운다. 실패(백신이 잠깐 잡고 있음 등)는 결과를 가리지 않게 무시한다.
    `.`으로 시작하므로 남아도 카탈로그가 읽지 않는다."""
    with suppress(OSError):
        temp.unlink(missing_ok=True)


def _not_found(local_llm_id: str) -> NotFoundError:
    return NotFoundError(
        f"Local LLM 파일을 찾을 수 없다: {local_llm_id}", code="local_llm_not_found"
    )
