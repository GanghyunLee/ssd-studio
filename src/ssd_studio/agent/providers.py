"""Provider 설정(`<data_dir>/providers.yaml`)과 사용 가능 여부 (docs/architecture.md 6).

사용자가 직접 고치는 파일이므로 잘못된 내용이 앱을 멈추지 않게 한다. 항목 하나가 틀리면 그 항목만,
파일 전체를 읽을 수 없으면 목록 대신 `error`로 이유를 돌려준다. API 키 값은 이 파일에 두지 않고
환경 변수 이름만 받는다.

설정 화면에서 추가한 Local LLM은 `<data_dir>/local-llms/<id>.yaml`에 하나씩 있다. 카탈로그는 그
파일들을 `providers.yaml` 항목 다음에 `kind: local` 항목으로 붙인다(쓰기는 `local_llms.py`).
"""

from __future__ import annotations

import asyncio
import itertools
import os
import re
import stat as stat_module
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self
from uuid import uuid4

import yaml
from agent_core import RuntimeCatalog
from agent_core.runtime.discovery import ModelDiscoveryCache
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from ssd_studio.errors import UnavailableError
from ssd_studio.services.state import ModelEdit, StateStore

if TYPE_CHECKING:
    from agent_claude import CliVerifier
    from agent_openai import LocalLLMConfig

FILE_NAME = "providers.yaml"
MANAGED_DIR = "local-llms"
"""설정 화면에서 관리하는 Local LLM YAML 디렉터리(`providers.yaml`과 같은 디렉터리 아래)."""
MANAGED_SUFFIX = ".yaml"

# URL 경로(`/agent/<workspace>/<provider>`)와 세션 DB 파일 이름에 그대로 쓰인다.
ProviderId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")]
_Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_EnvName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=100)]

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
# Windows에서 파일 이름으로 쓸 수 없는 장치 이름. 관리 디렉터리의 파일 이름과 대화 기록 DB 이름이
# id에서 나오므로 그 id는 받지 않는다.
_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"} | {f"com{n}" for n in range(10)} | {f"lpt{n}" for n in range(10)}
)
# 키 값을 파일에 적으려는 시도로 보이는 필드. 값은 오류 문구에 싣지 않는다.
_SECRET_FIELDS = frozenset({"api_key", "apikey", "key", "token", "secret", "password"})
SECRET_FIELD_ERROR = "API 키 값은 파일에 저장하지 않는다. api_key_env에 환경 변수 이름을 지정한다."
_DEFAULT_LABELS = {
    "codex": "Codex",
    "claude": "Claude",
    "local": "Local LLM",
    "openai": "OpenAI 호환",
}

_PREVIOUS_DEFAULT_FILE = """\
# SSD Studio Provider 설정. 저장하면 다음 요청부터 반영된다(재시작 불필요).
# API 키 값은 이 파일에 적지 않는다. `api_key_env`에 환경 변수 "이름"만 적는다.
# id는 영문자·숫자·`_`·`-`만 쓰고 서로 달라야 한다. 대화 기록은 Workspace와 id별로 저장된다.
providers:
  # Claude Code. Claude Code CLI를 찾으면 사용할 수 있다. 로그인은 터미널에서 `claude auth login`.
  - id: claude
    kind: claude
    label: Claude
    # cli_path: C:\\Users\\me\\.local\\bin\\claude.exe   # 생략하면 PC에 설치된 CLI를 찾는다
    # API 키 인증도 쓰려면 키가 든 환경 변수의 "이름"을 적는다. 채팅의 인증 선택에서 "API 키"를
    # 고를 수 있게 된다(처음 선택되는 인증은 아래 auth). 그 변수가 없으면 이 Provider는 사용할
    # 수 없다.
    # api_key_env: ANTHROPIC_API_KEY
    # 채팅에서 처음 선택되는 인증. auto는 클라우드 공급자, 커스텀 HTTPS ANTHROPIC_BASE_URL,
    # 구독 로그인 순으로 감지한다. 직접 고르려면 cloud, gateway, subscription, api_key 중 하나를
    # 적는다. api_key에는 api_key_env가 필요하다.
    # auth: auto

  # agent-loom Local LLM YAML(Ollama, llama.cpp 등). 형식은 agent-loom의
  # examples/local-llm.example.yaml을 따른다. 설정 > Provider에서 "Local LLM 추가"를 쓰면 이
  # 파일은 그대로 두고 local-llms/ 디렉터리에 그 YAML이 하나씩 만들어진다(화면에서 편집·삭제).
  # 추론 모델은 그 YAML의 모델 항목에 `reasoning: {selectable: true}`를 넣으면 채팅의 모델 선택에서
  # "추론"을 켜고 끌 수 있다. 컨텍스트가 작은 모델(예: 4096)은 예제의 qwen3:8b처럼
  # `enabled: false`로 기본을 꺼 두고, 자주 켜려면 context_window와 max_output_tokens를 함께
  # 늘린다(출력만 늘리면 입력이 넘칠 수 있다). gpt-oss는 `replay: current_turn`을 검토한다.
  # - id: local
  #   kind: local
  #   label: Local LLM
  #   config: local-llm.yaml          # 상대 경로는 이 파일이 있는 디렉터리 기준

  # OpenAI 호환 Chat Completions API.
  # - id: openai
  #   kind: openai
  #   label: OpenAI 호환
  #   base_url: https://api.example.com/v1
  #   model: my-model                 # 기본 모델
  #   models: [my-model, my-model-mini]   # 선택 목록. 생략하면 기본 모델만
  #   api_key_env: MY_API_KEY         # 키가 필요 없는 서버는 이 줄 대신 `no_api_key: true`
"""

_DEFAULT_FILE_WITHOUT_CODEX = _PREVIOUS_DEFAULT_FILE.replace(
    "    # auth: auto",
    "    # auth: auto\n"
    "    # Claude Code 스킬과 설정(훅 포함). project는 Claude Code에서 신뢰한 경로만 적용한다.\n"
    "    # setting_sources: [user, project]",
)
DEFAULT_FILE = _DEFAULT_FILE_WITHOUT_CODEX.replace(
    "providers:\n",
    """\
# SSD·Dev 전체에서 독립 작업 자동 위임을 끄려면 false로 바꾼다.
auto_delegate: true
providers:
  # Codex. PATH에 있는 CLI를 사용한다. ChatGPT 로그인은 터미널에서 `codex login`.
  - id: codex
    kind: codex
    label: Codex

""",
    1,
)


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    id: ProviderId
    label: _Label | None = None
    enabled: bool = True


class CodexProvider(_Entry):
    kind: Literal["codex"]


class ClaudeProvider(_Entry):
    kind: Literal["claude"]
    setting_sources: tuple[Literal["user", "project"], ...] = ("user", "project")
    """Claude Code가 스킬과 설정 파일을 읽을 범위. 게이트웨이 인증에서는 제외한다."""
    cli_path: Path | None = None
    """None이면 이 PC에 설치된 Claude Code CLI를 찾는다."""
    api_key_env: _EnvName | None = None
    """API 키 인증에 쓸 키가 든 환경 변수 이름. None이면 "API 키" 인증을 쓸 수 없다."""
    auth: Literal["auto", "subscription", "api_key", "cloud", "gateway"] = "auto"
    """채팅에서 처음 선택되는 인증(agent-loom `claude_auth`). `auto`는 agent-loom이 카탈로그마다
    클라우드 공급자, 게이트웨이, 구독 로그인 순으로 정한다."""

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(set(self.setting_sources)) != len(self.setting_sources):
            raise ValueError("setting_sources에 같은 범위가 두 번 있다")
        # 없으면 앱을 만들 때 agent-loom이 SSD Studio가 읽지 않는 AGENT_CLAUDE_API_KEY를 요구한다.
        if self.auth == "api_key" and self.api_key_env is None:
            raise ValueError("auth: api_key에는 api_key_env(환경 변수 이름)가 필요하다")
        return self


class LocalProvider(_Entry):
    kind: Literal["local"]
    config: Path
    """agent-loom Local LLM YAML 경로."""


class OpenAIProvider(_Entry):
    kind: Literal["openai"]
    base_url: AnyHttpUrl
    model: _Text
    models: tuple[_Text, ...] | None = None
    api_key_env: _EnvName | None = None
    no_api_key: bool = False

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.models is not None:
            if len(set(self.models)) != len(self.models):
                raise ValueError("models에 같은 모델이 두 번 있다")
            if self.model not in self.models:
                raise ValueError("models는 기본 모델(model)을 포함해야 한다")
        # 키 없이 쓰는 구성은 명시하게 한다. api_key_env를 빠뜨린 것과 구별하기 위함이다.
        if (self.api_key_env is None) != self.no_api_key:
            raise ValueError("api_key_env(환경 변수 이름)와 no_api_key: true 중 하나만 지정한다")
        return self


ProviderConfig = CodexProvider | ClaudeProvider | LocalProvider | OpenAIProvider
_config = TypeAdapter[ProviderConfig](Annotated[ProviderConfig, Field(discriminator="kind")])


@dataclass(frozen=True)
class ProviderEntry:
    """파일의 항목 하나. `config`가 None이면 설정 오류이며 `error`가 이유다."""

    id: str
    kind: str
    label: str
    config: ProviderConfig | None = None
    error: str | None = None
    key_env: str | None = None
    """항목이 `api_key_env`로 가리키는 환경 변수 이름. 다른 이유로 잘못된 항목에서도 읽는다."""
    managed: bool = False
    """설정 화면에서 관리하는 `local-llms/`의 파일에서 온 항목."""
    local_llm_id: str | None = None
    """그 파일을 가리키는 `/agent/local-llms/{id}`의 id. 파일 이름이 id 규칙에 맞을 때만 있다."""


@dataclass(frozen=True)
class ProviderFile:
    entries: tuple[ProviderEntry, ...] = ()
    error: str | None = None
    """파일 전체를 읽지 못한 이유(YAML 문법 오류 등)."""
    auto_delegate: bool = True

    def find(self, provider_id: str) -> ProviderEntry | None:
        return next((entry for entry in self.entries if entry.id == provider_id), None)

    def key_variables(self) -> frozenset[str]:
        """이 파일의 항목들이 `api_key_env`로 가리키는 이름. 꺼진 항목과 잘못된 항목도 포함한다."""
        return frozenset(entry.key_env for entry in self.entries if entry.key_env is not None)


def parse_providers(text: str, base_dir: Path) -> ProviderFile:
    """YAML 본문을 읽는다. 상대 경로는 `base_dir` 기준으로 바꾼다."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" ({mark.line + 1}번째 줄)" if mark is not None else ""
        return ProviderFile(error=f"YAML 문법 오류{where}.")
    except (ValueError, RecursionError):
        # 없는 날짜(예: 2001-02-30) 같은 값은 YAMLError가 아닌 ValueError로 나온다.
        return ProviderFile(error="YAML 값을 해석하지 못했다(날짜 형식 등).")
    if data is None:
        return ProviderFile()
    if not isinstance(data, dict) or set(data) - {"providers", "auto_delegate"}:
        return ProviderFile(error="최상위에는 `providers`와 `auto_delegate`만 둘 수 있다.")
    auto_delegate = data.get("auto_delegate", True)
    if not isinstance(auto_delegate, bool):
        return ProviderFile(error="`auto_delegate`는 true 또는 false여야 한다.")
    raw_entries = data.get("providers")
    if raw_entries is None:
        return ProviderFile(auto_delegate=auto_delegate)
    if not isinstance(raw_entries, list):
        return ProviderFile(error="`providers`는 목록이어야 한다.")
    entries: list[ProviderEntry] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_entries):
        entry = _parse_entry(raw, index, base_dir)
        if entry.id in seen:
            # 같은 id의 두 번째 항목은 주소를 가질 수 없으므로 자리 번호로 표시만 한다.
            entry = ProviderEntry(
                id=f"entry-{index + 1}",
                kind=entry.kind,
                label=entry.label,
                error=f"id '{entry.id}'가 중복된다.",
            )
        seen.add(entry.id)
        entries.append(replace(entry, key_env=_key_env(raw)))
    return ProviderFile(entries=tuple(entries), auto_delegate=auto_delegate)


def env_value(name: str | None) -> str:
    """`api_key_env`가 가리키는 환경 변수의 값. 이름이 없거나 값이 비었으면 빈 문자열.

    사용 가능 여부 판단과 agent-loom 설정에 넘기는 키가 같은 기준을 쓰게 한다.
    """
    return os.environ.get(name, "").strip() if name else ""


def _key_env(raw: object) -> str | None:
    name = raw.get("api_key_env") if isinstance(raw, dict) else None
    if isinstance(name, str) and len(name) <= 100 and _ENV_NAME.fullmatch(name):
        return name
    return None


def _parse_entry(raw: object, index: int, base_dir: Path) -> ProviderEntry:
    fallback_id = f"entry-{index + 1}"
    if not isinstance(raw, dict):
        return ProviderEntry(fallback_id, "unknown", fallback_id, error="항목은 매핑이어야 한다.")
    values: dict[str, Any] = {str(key): value for key, value in raw.items()}
    raw_id, raw_kind, raw_label = values.get("id"), values.get("kind"), values.get("label")
    entry_id = raw_id if isinstance(raw_id, str) and _ID.fullmatch(raw_id) else fallback_id
    kind = raw_kind if isinstance(raw_kind, str) and raw_kind in _DEFAULT_LABELS else "unknown"
    label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else None
    label = (label or _DEFAULT_LABELS.get(kind) or entry_id)[:80]
    if _SECRET_FIELDS & {key.lower() for key in values}:
        return ProviderEntry(entry_id, kind, label, error=SECRET_FIELD_ERROR)
    try:
        config = _config.validate_python(values)
    except ValidationError as exc:
        return ProviderEntry(entry_id, kind, label, error=_describe(exc))
    if isinstance(config, ClaudeProvider) and config.cli_path is not None:
        config = config.model_copy(update={"cli_path": _resolve(config.cli_path, base_dir)})
    elif isinstance(config, LocalProvider):
        config = config.model_copy(update={"config": _resolve(config.config, base_dir)})
    return ProviderEntry(config.id, config.kind, label, config=config)


def _resolve(path: Path, base_dir: Path) -> Path:
    path = path.expanduser()
    return path if path.is_absolute() else base_dir / path


def _describe(exc: ValidationError) -> str:
    """입력 값을 싣지 않은 짧은 설명(키 값을 잘못 적었더라도 응답에 나가지 않게)."""
    parts: list[str] = []
    for error in exc.errors(include_input=False, include_url=False, include_context=False)[:4]:
        # 판별 유니온은 경로 앞에 kind 태그를 붙인다. 사용자가 쓴 필드 이름만 남긴다.
        fields = [str(part) for part in error["loc"] if part not in _DEFAULT_LABELS]
        message = str(error["msg"]).removeprefix("Value error, ")
        parts.append(f"{'.'.join(fields)}: {message}" if fields else message)
    return "설정 오류 — " + "; ".join(parts)


def is_provider_id(value: str) -> bool:
    """Provider id 규칙(`ProviderId`)에 맞고 Windows 장치 이름이 아닌가."""
    return bool(_ID.fullmatch(value)) and not is_device_name(value)


def is_device_name(value: str) -> bool:
    """Windows 장치 이름(CON, NUL, COM1 등). 파일 이름으로 쓸 수 없다."""
    return value.casefold() in _RESERVED_NAMES


def has_secret_field(value: object) -> bool:
    """어느 깊이든 키 값으로 보이는 필드(`providers.yaml`과 같은 이름 목록)가 있는가.

    YAML 앵커로 같은 노드를 여러 번(또는 자기 자신을) 가리켜도 노드마다 한 번만 본다.
    """
    seen: set[int] = set()
    pending: list[object] = [value]
    while pending:
        node = pending.pop()
        if not isinstance(node, dict | list) or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, dict):
            if any(isinstance(key, str) and key.lower() in _SECRET_FIELDS for key in node):
                return True
            pending.extend(node.values())
        else:
            pending.extend(node)
    return False


# --- 설정 화면에서 관리하는 Local LLM 파일 (`local-llms/<id>.yaml`) ---

_ManagedStamp = tuple[tuple[str, int, int, int], ...]


@dataclass(frozen=True)
class _ManagedFile:
    """관리 디렉터리의 파일 하나. 이름이 id 규칙에 맞지 않으면 `entry.id`는 비어 있다."""

    path: Path
    entry: ProviderEntry
    key_names: frozenset[str]
    """YAML의 endpoint별 `api_key_env` 이름. 오류 항목이어도 YAML로 읽히면 모은다."""
    unread: bool = False
    """파일을 열지 못했다(백신·인덱서·편집기가 잠깐 잠근 경우 등). 다음 `load()`에서 다시 읽는다."""


def is_managed_file_name(name: str) -> bool:
    """관리 디렉터리에서 Provider로 읽는 파일 이름. `.`으로 시작하면 쓰는 중인 임시 파일이다."""
    return name.endswith(MANAGED_SUFFIX) and not name.startswith(".")


def _managed_stamp(directory: Path) -> _ManagedStamp:
    """관리 디렉터리의 파일 이름과 수정 시각·크기·파일 id. 디렉터리가 없으면 빈 값이다."""
    items: list[tuple[str, int, int, int]] = []
    try:
        with os.scandir(directory) as scan:
            names = [entry.name for entry in scan if is_managed_file_name(entry.name)]
    except OSError:
        return ()
    for name in names:
        # 디렉터리 목록에 캐시된 값이 아니라 파일 자체의 값을 본다(Windows는 목록 쪽 갱신이 늦다).
        try:
            stat = os.stat(directory / name)
        except OSError:
            continue
        if stat_module.S_ISREG(stat.st_mode):
            items.append((name, stat.st_mtime_ns, stat.st_size, stat.st_ino))
    return tuple(sorted(items))


def _read_managed(path: Path) -> _ManagedFile:
    """관리 파일 하나를 항목으로 만든다. 내용의 검증(agent-loom 로더)은 사용 가능 여부에서 한다."""
    stem = path.name.removesuffix(MANAGED_SUFFIX)
    valid_name = is_provider_id(stem)
    common: dict[str, Any] = {"managed": True, "local_llm_id": stem if valid_name else None}
    data: object = None
    read_error: str | None = None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        # 내용을 모르면 api_key_env 이름도 모른다. 이대로 앱을 만들면 그 키가 보호되지 않으므로
        # 오류 항목으로 두고, 파일이 그대로여도 다음 load()에서 다시 읽는다(ProviderCatalog.load).
        read_error = f"설정 파일을 읽지 못했다: {exc.strerror or exc} ({path})"
    except (UnicodeError, yaml.YAMLError, ValueError, RecursionError):
        # 읽지 못하는 내용은 사용 가능 여부(agent-loom 로더도 읽지 못한다)에서 이유가 된다.
        # 잘못된 날짜 같은 값은 YAMLError가 아닌 ValueError로 나온다.
        data = None
    raw_label = data.get("label") if isinstance(data, dict) else None
    label = raw_label.strip()[:80] if isinstance(raw_label, str) and raw_label.strip() else None
    label = label or (stem[:80] if valid_name else _DEFAULT_LABELS["local"])
    keys = _raw_key_names(data)
    unread = read_error is not None
    if not valid_name:
        error = (
            "파일 이름을 Provider id로 쓸 수 없다(영문자·숫자로 시작하고 영문자·숫자·`_`·`-`만, "
            f"40자 이하): {path}"
        )
        entry = ProviderEntry("", "local", label, error=error, **common)
        return _ManagedFile(path, entry, keys, unread=unread)
    if read_error is not None:
        entry = ProviderEntry(stem, "local", label, error=read_error, **common)
        return _ManagedFile(path, entry, keys, unread=True)
    if has_secret_field(data):
        entry = ProviderEntry(stem, "local", label, error=SECRET_FIELD_ERROR, **common)
        return _ManagedFile(path, entry, keys)
    config = LocalProvider(id=stem, kind="local", label=label, config=path)
    return _ManagedFile(path, ProviderEntry(stem, "local", label, config=config, **common), keys)


def _raw_key_names(data: object) -> frozenset[str]:
    """Local LLM YAML의 `providers.<endpoint>.api_key_env` 이름. 로더 검증과 무관하게 읽는다."""
    endpoints = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(endpoints, dict):
        return frozenset()
    return frozenset(
        name for name in (_key_env(endpoint) for endpoint in endpoints.values()) if name is not None
    )


def _merge(
    base: ProviderFile, managed: tuple[_ManagedFile, ...], known_ids: frozenset[str] | None
) -> ProviderFile:
    """`providers.yaml` 항목 다음에 관리 파일 항목을 붙인다.

    id가 앞의 항목과 겹치면(대소문자 무시: Windows에서는 대화 기록 DB 이름이 같아진다) 그 파일은
    앞의 항목을 가리지 않고 오류 항목이 된다. 목록 안에서 id가 겹치지 않게 그 오류 항목에는
    `managed-N`을 준다(`local_llm_id`는 파일 이름 그대로라 화면에서 지울 수 있다).

    `providers.yaml`을 지금 읽지 못하면 마지막으로 읽은 id(`known_ids`, 소문자)와 겹치는지 본다.
    한 번도 읽지 못했으면 겹치는지 알 수 없으므로 관리 파일을 쓰지 않는다. 파일이 잠깐 깨진 사이에
    관리 파일이 `claude` 같은 id를 차지해 다른 서버로 메시지가 가지 않게 하기 위함이다.
    """
    if not managed:
        return base
    used = {entry.id.casefold() for entry in base.entries}
    unknown = base.error is not None and known_ids is None
    if base.error is not None and known_ids is not None:
        used |= known_ids
    placed: list[ProviderEntry] = []
    for item in managed:
        entry = item.entry
        if entry.id and unknown:
            if entry.config is not None:
                error = "providers.yaml을 읽지 못해 id가 겹치는지 확인할 수 없다. 그 파일을 고친다."
                entry = replace(entry, config=None, error=error)
            used.add(entry.id.casefold())
        elif entry.id:
            if entry.id.casefold() in used:
                error = (
                    f"id '{entry.id}'가 다른 Provider와 겹친다(대소문자 구분 없음). 파일 이름을 "
                    f"바꾸거나 지운다: {item.path}"
                )
                entry = replace(entry, id="", config=None, error=error)
            else:
                used.add(entry.id.casefold())
        placed.append(entry)
    numbers = itertools.count(1)
    entries = list(base.entries)
    for entry in placed:
        if not entry.id:
            fallback = next(f"managed-{n}" for n in numbers if f"managed-{n}" not in used)
            used.add(fallback)
            entry = replace(entry, id=fallback)
        entries.append(entry)
    return replace(
        base, entries=tuple(entries), auto_delegate=base.error is None and base.auto_delegate
    )


@dataclass
class ProviderModels:
    key: object
    edits: tuple[ModelEdit, ...]
    cache: ModelDiscoveryCache
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    catalog: RuntimeCatalog | None = None
    steering: bool = False
    revision: str = field(default_factory=lambda: uuid4().hex)


class ProviderCatalog:
    """`providers.yaml`과 관리 디렉터리(`local-llms/`)를 읽고 항목별 사용 가능 여부를 판단한다.
    파일이 바뀌면 다시 읽는다."""

    def __init__(
        self,
        path: Path,
        *,
        managed_dir: Path | None = None,
        on_reload: Callable[[frozenset[str]], None] | None = None,
        state: StateStore | None = None,
    ) -> None:
        """`managed_dir`: 설정 화면에서 관리하는 Local LLM 디렉터리. 생략하면 `path` 옆의
        `local-llms/`.

        `on_reload`: 설정(이 파일, 관리 디렉터리의 파일, 항목이 가리키는 Local LLM YAML)을 다시
        읽을 때마다, 그 내용이 쓰이기 전에 `key_variables()`의 값으로 호출된다."""
        self.path = path.absolute()
        self.managed_dir = (
            managed_dir.absolute() if managed_dir is not None else self.path.parent / MANAGED_DIR
        )
        self._on_reload = on_reload
        self._stamp: tuple[int, int, bool] | None = None
        self._base = ProviderFile()
        self._known_ids: frozenset[str] | None = None
        """마지막으로 읽은 `providers.yaml`의 id(소문자). 잠깐 읽지 못할 때 겹침 검사에 쓴다."""
        self._managed_stamp: _ManagedStamp | None = None
        self._managed: tuple[_ManagedFile, ...] = ()
        self._local_stamp: tuple[tuple[int, int, int] | None, ...] | None = ()
        self._file = ProviderFile()
        self._cli_checks: dict[Path | None, CliVerifier] = {}
        self._codex_reserved = self._legacy_codex_id()
        self._state = state
        self._models: dict[str, ProviderModels] = {}

    def models(self, config: ProviderConfig, label: str) -> ProviderModels:
        entry = self.load().find(config.id)
        if entry is None or entry.config != config or entry.label != label:
            # Workspace initialization can finish after a newer provider has already loaded.
            raise UnavailableError("Provider 설정이 바뀌었습니다. 다시 불러오세요.")
        stamp = _file_stamp(config.config) if isinstance(config, LocalProvider) else None
        key = (config, label, stamp)
        current = self._models.get(config.id)
        if current and current.key == key:
            return current
        edits = self._state.model_edits(config.id, config.kind) if self._state else ()
        cache = ModelDiscoveryCache(tuple(item.id for item in edits if item.added))
        current = ProviderModels(key, edits, cache)
        self._models[config.id] = current
        return current

    def _legacy_codex_id(self) -> bool:
        """이전 버전의 로컬 대화 대상은 자동으로 클라우드 Provider로 바꾸지 않는다."""
        try:
            if self.managed_dir.exists() and any(
                path.name.casefold() == "codex.yaml" for path in self.managed_dir.iterdir()
            ):
                return True
            sessions = self.path.parent / "sessions"
            return sessions.exists() and any(
                db.name.casefold() == "codex.sqlite3"
                for workspace in sessions.iterdir()
                if workspace.is_dir()
                for db in workspace.iterdir()
            )
        except OSError:
            return True

    def ensure_default(self) -> None:
        """파일이 없으면 주석이 달린 기본 설정을 만든다."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(_DEFAULT_FILE_WITHOUT_CODEX if self._codex_reserved else DEFAULT_FILE)
        except FileExistsError:
            pass

    def load(self, *, refresh: bool = False) -> ProviderFile:
        if refresh:
            self._stamp = None
        managed_stamp = _managed_stamp(self.managed_dir)
        self._codex_reserved |= any(
            name.removesuffix(MANAGED_SUFFIX).casefold() == "codex" for name, *_ in managed_stamp
        )
        base_changed = self._load_base(has_managed_codex=self._codex_reserved)
        managed_changed = managed_stamp != self._managed_stamp
        if managed_changed:
            self._managed = tuple(
                _read_managed(self.managed_dir / item[0]) for item in managed_stamp
            )
            # 열지 못한 파일이 있으면 스탬프를 남기지 않는다. 잠깐 잠겼던 파일이 바뀌지 않은 채
            # 다시 읽을 수 있게 되면 그 내용(api_key_env)을 보기 전에는 쓰지 않게 하기 위함이다.
            unread = any(item.unread for item in self._managed)
            self._managed_stamp = None if unread else managed_stamp
        if base_changed or managed_changed:
            self._file = _merge(self._base, self._managed, self._known_ids)
        # Local LLM YAML만 고쳐도(예: endpoint에 api_key_env 추가) 다시 읽은 것으로 다룬다.
        local_stamp = tuple(_file_stamp(path) for path in self._local_configs())
        if base_changed or managed_changed or local_stamp != self._local_stamp:
            names, complete = self._collect_key_variables()
            # 읽지 못한 Local LLM YAML이 있으면 다음 load()에서 다시 읽고 다시 알린다.
            self._local_stamp = local_stamp if complete else None
            if self._on_reload is not None:
                self._on_reload(names)
        return self._file

    def _load_base(self, *, has_managed_codex: bool) -> bool:
        """`providers.yaml`이 바뀌었으면 다시 읽는다. 다시 읽었거나 오류 상태가 바뀌었으면 True."""
        try:
            stat = self.path.stat()
        except FileNotFoundError:
            # 사용자가 지웠으면 기본 설정으로 되돌린다.
            try:
                self.ensure_default()
                stat = self.path.stat()
            except OSError as exc:
                return self._base_error(f"설정 파일을 만들지 못했다: {exc.strerror or exc}")
        except OSError as exc:
            return self._base_error(f"설정 파일을 읽지 못했다: {exc.strerror or exc}")
        stamp = (stat.st_mtime_ns, stat.st_size, has_managed_codex)
        if stamp == self._stamp:
            return False
        try:
            text = self.path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            self._base = ProviderFile(error="설정 파일을 UTF-8로 읽지 못했다.")
        else:
            # read_text는 CRLF를 LF로 바꾼다. 사용자가 편집한 파일은 그대로 읽는다.
            # 기존 Local LLM의 id와 대화 기록은 자동 추가하는 Codex가 가져가지 않는다.
            if (
                text in (_PREVIOUS_DEFAULT_FILE, _DEFAULT_FILE_WITHOUT_CODEX)
                and not has_managed_codex
            ):
                text = DEFAULT_FILE
            self._base = parse_providers(text, self.path.parent)
        if self._base.error is None:
            self._known_ids = frozenset(entry.id.casefold() for entry in self._base.entries)
        self._stamp = stamp
        return True

    def _base_error(self, message: str) -> bool:
        # 파일을 다시 읽을 수 있게 되면 내용이 같아도 다시 읽는다.
        self._stamp = None
        file = ProviderFile(error=message)
        if file == self._base:
            return False
        self._base = file
        return True

    def key_variables(self) -> frozenset[str]:
        """Provider 키가 든 환경 변수 이름 전체. Local LLM YAML의 endpoint별 이름도 포함한다.

        관리 디렉터리의 파일은 YAML로 읽히면 오류 항목(이름이 겹치거나 키 값 필드가 있는 파일)의
        이름도 넣는다. `providers.yaml`의 잘못된 항목과 같은 기준이다."""
        return self._collect_key_variables()[0]

    def _collect_key_variables(self) -> tuple[frozenset[str], bool]:
        """`key_variables()`와, 가리키는 Local LLM YAML을 모두 읽었는지(False면 잠깐 못 읽은 파일이
        있어 빠진 이름이 있을 수 있다)."""
        names = set(self._file.key_variables())
        complete = True
        for path in self._local_configs():
            found = _local_key_variables(path)
            if found is None:
                complete = False
            else:
                names |= found
        for item in self._managed:
            names |= item.key_names
        return frozenset(names), complete

    def protect_local_keys(self, path: Path) -> None:
        """Local LLM YAML로 앱을 만들기 직전에 부른다. 그 파일의 `api_key_env` 이름을 스탬프
        캐시와 상관없이 지금 읽어 `on_reload`로 알린다(보호 목록은 줄지 않는다).

        파일을 읽지 못하면 `UnavailableError`: 이름을 모르는 채로 앱을 만들지 않는다."""
        names = _local_key_variables(path)
        if names is None:
            raise UnavailableError(
                f"Local LLM 설정 파일을 읽지 못했다. 잠시 뒤 다시 시도한다: {path}",
                code="provider_unavailable",
            )
        if self._on_reload is not None:
            self._on_reload(self.key_variables() | names)

    def protect_local_config_keys(self, configs: Iterable[LocalLLMConfig]) -> None:
        """위임에 사용할 설정 스냅샷의 키 이름을 보호한다."""
        if self._on_reload is not None:
            names = {
                endpoint.api_key_env
                for config in configs
                for endpoint in config.providers.values()
                if endpoint.api_key_env is not None
            }
            self._on_reload(self.key_variables() | names)

    def reserved_ids(self) -> frozenset[str] | None:
        """새 관리 파일이 쓸 수 없는 id(소문자로 맞춘 값). `providers.yaml` 항목과 관리 파일
        이름이다. `providers.yaml`을 지금 읽지 못하면 마지막으로 읽은 id를 쓰고, 한 번도 읽지
        못했으면 None(겹치는지 알 수 없다)."""
        self.load()
        names = {entry.id.casefold() for entry in self._base.entries}
        if self._base.error is not None:
            if self._known_ids is None:
                return None
            names |= self._known_ids
        names |= {item.path.name.removesuffix(MANAGED_SUFFIX).casefold() for item in self._managed}
        return frozenset(names)

    def _local_configs(self) -> list[Path]:
        return [
            entry.config.config
            for entry in self._file.entries
            if isinstance(entry.config, LocalProvider)
        ]

    async def unavailable_reason(self, entry: ProviderEntry) -> str | None:
        """지금 쓸 수 없으면 사용자에게 보여 줄 이유, 쓸 수 있으면 None."""
        config = entry.config
        if config is None:
            return entry.error or "설정 오류."
        if not config.enabled:
            return "providers.yaml에서 꺼져 있다(enabled: false)."
        if isinstance(config, CodexProvider):
            from agent_codex import CLI_NOT_FOUND, find_system_cli

            return None if await asyncio.to_thread(find_system_cli) is not None else CLI_NOT_FOUND
        if isinstance(config, LocalProvider):
            return await asyncio.to_thread(_local_reason, config.config)
        # 적어 둔 키를 쓸 수 없으면 조용히 다른 인증으로 넘어가지 않고 이유를 보여 준다.
        if config.api_key_env is not None and not env_value(config.api_key_env):
            return f"환경 변수 {config.api_key_env}가 설정되지 않았다."
        if isinstance(config, ClaudeProvider):
            return await self._claude_reason(config)
        return None

    async def describe(self) -> dict[str, Any]:
        """`GET /api/studio/agent/providers` 응답 본문."""
        file = self.load()
        reasons = await asyncio.gather(*(self.unavailable_reason(e) for e in file.entries))
        providers: list[dict[str, Any]] = []
        for entry, reason in zip(file.entries, reasons, strict=True):
            item: dict[str, Any] = {
                "id": entry.id,
                "label": entry.label,
                "kind": entry.kind,
                "available": reason is None,
                "managed": entry.managed,
            }
            if reason is not None:
                item["reason"] = reason
            if entry.local_llm_id is not None:
                item["local_llm_id"] = entry.local_llm_id
            providers.append(item)
        body: dict[str, Any] = {"providers": providers, "config_path": str(self.path)}
        body["auto_delegate"] = file.auto_delegate
        if file.error is not None:
            body["error"] = file.error
        return body

    async def _claude_reason(self, config: ClaudeProvider) -> str | None:
        # Run이 실제로 쓰는 것과 같은 확인(경로 탐색 + 지원 버전)이다. 성공은 검사기가 캐시한다.
        from agent_claude import CliVerifier

        check = self._cli_checks.get(config.cli_path)
        if check is None:
            check = self._cli_checks[config.cli_path] = CliVerifier(
                config.cli_path, system_cli_only=True
            )
        status = await check.check()
        if status.verified:
            return None
        if status.path is None:
            return "설치된 Claude Code CLI를 찾을 수 없다. PATH 또는 cli_path 설정을 확인한다."
        return "Claude Code CLI가 너무 오래됐거나 확인할 수 없다(2.1.248 이상 필요)."


def _file_stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size, stat.st_ino)


def _local_key_variables(path: Path) -> frozenset[str] | None:
    """Local LLM YAML의 endpoint들이 `api_key_env`로 가리키는 이름.

    파일이 없거나 내용이 잘못됐으면 빈 집합이다(agent-loom도 그 파일로 앱을 만들지 못한다).
    파일을 열지 못하면(백신·편집기가 잠깐 잠근 경우 등) None이다. 이름을 모르므로 부른 쪽이 다시
    읽거나 앱을 만들지 않는다.

    agent-loom의 로더로 읽는다. 그 Runtime이 실제로 키를 찾는 필드와 어긋나지 않게 하기 위함이다.
    로더가 따로 파일을 다시 읽으므로, 직접 읽은 내용의 이름(`_raw_key_names`)도 더한다.
    """
    from agent_openai import LocalLLMConfigError, load_local_llm_config

    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return frozenset()
    except OSError:
        return None
    except UnicodeError:
        return frozenset()
    try:
        names = set(_raw_key_names(yaml.safe_load(text)))
    except (yaml.YAMLError, ValueError, RecursionError):
        names = set()
    try:
        config = load_local_llm_config(path)
    except (LocalLLMConfigError, OSError, ValueError, RecursionError):
        # 로더는 잘못된 날짜 같은 YAML 값을 ValueError 그대로 낸다. 목록 읽기를 멈추지 않는다.
        return frozenset(names)
    names.update(
        endpoint.api_key_env for endpoint in config.providers.values() if endpoint.api_key_env
    )
    return frozenset(names)


def _local_reason(path: Path) -> str | None:
    from agent_openai import LocalLLMConfigError, load_local_llm_config

    if not path.is_file():
        return f"Local LLM 설정 파일이 없다: {path}"
    try:
        load_local_llm_config(path)
    except LocalLLMConfigError as exc:
        return f"Local LLM 설정을 읽지 못했다: {exc}"
    except (ValueError, RecursionError):
        return "Local LLM 설정을 읽지 못했다: YAML 값을 해석하지 못했다(날짜 형식 등)."
    return None
