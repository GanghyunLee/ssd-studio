"""설정 화면에서 관리하는 Local LLM 파일(`local-llms/<id>.yaml`).

만들기·고치기·지우기와 카탈로그 병합(키 이름, 다시 읽기 포함)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml
from agent_openai import load_local_llm_config
from pydantic import ValidationError

from ssd_studio.agent.local_llms import (
    LocalLLMSpec,
    LocalLLMStore,
    derive_id,
    render_local_llm_yaml,
)
from ssd_studio.agent.providers import LocalProvider, ProviderCatalog
from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError, UnavailableError

LOCAL_YAML = """\
label: 수동 LLM
default_model: m1
providers:
  e:
    base_url: http://127.0.0.1:1234/v1
    models: [m1]
"""


def spec(**values: Any) -> LocalLLMSpec:
    fields: dict[str, Any] = {
        "label": "Ollama",
        "server_type": "ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "models": ["qwen3:8b"],
    }
    return LocalLLMSpec.model_validate(fields | values)


def setup(tmp_path: Path, providers_yaml: str = "providers: []\n") -> tuple[ProviderCatalog, list]:
    reloads: list[frozenset[str]] = []
    catalog = ProviderCatalog(tmp_path / "providers.yaml", on_reload=reloads.append)
    catalog.path.write_text(providers_yaml, encoding="utf-8")
    return catalog, reloads


def managed(catalog: ProviderCatalog, name: str, text: str = LOCAL_YAML) -> Path:
    catalog.managed_dir.mkdir(parents=True, exist_ok=True)
    path = catalog.managed_dir / name
    path.write_text(text, encoding="utf-8")
    return path


def leftovers(catalog: ProviderCatalog) -> list[str]:
    """임시 파일이 남지 않는다."""
    return sorted(p.name for p in catalog.managed_dir.iterdir() if p.name.startswith("."))


# --- 만들기 ---


def test_created_file_is_a_commented_agent_loom_yaml_and_a_provider(tmp_path: Path) -> None:
    catalog, reloads = setup(tmp_path)
    store = LocalLLMStore(catalog)
    created = store.create(
        spec(
            label="사내 Ollama",
            models=["qwen3:8b", " llama3.2:3b ", ""],
            context_window=8192,
            api_key_env="SSD_TEST_LOCAL_KEY",
        )
    )
    path = catalog.managed_dir / "ollama.yaml"
    assert (created.id, created.path) == ("ollama", str(path))
    assert path.read_text(encoding="utf-8") == created.text
    assert created.text.startswith("#") and "examples/local-llm.example.yaml" in created.text

    config = load_local_llm_config(path)
    assert (config.label, config.default_model) == ("사내 Ollama", "qwen3:8b")
    (endpoint,) = config.providers.values()
    assert endpoint.server_type == "ollama" and endpoint.api_key_env == "SSD_TEST_LOCAL_KEY"
    assert str(endpoint.base_url) == "http://127.0.0.1:11434/v1"
    assert [(m.id, m.context_window) for m in endpoint.models] == [
        ("qwen3:8b", 8192),
        ("llama3.2:3b", 8192),
    ]

    # 카탈로그가 바로 다시 읽어 키 이름을 보호 목록에 넘긴다.
    assert reloads[-1] == {"SSD_TEST_LOCAL_KEY"}
    (entry,) = catalog.load().entries
    assert (entry.id, entry.kind, entry.label, entry.managed) == (
        "ollama",
        "local",
        "사내 Ollama",
        True,
    )
    assert isinstance(entry.config, LocalProvider) and entry.config.config == path
    assert leftovers(catalog) == []


@pytest.mark.parametrize(
    ("server_type", "endpoint_name", "token_counting"),
    [("ollama", "ollama", "estimate"), ("llama.cpp", "llama_cpp", "llama.cpp"),
     ("openai", "server", "estimate")],
)  # fmt: skip
def test_each_server_type_loads(
    tmp_path: Path, server_type: str, endpoint_name: str, token_counting: str
) -> None:
    catalog, _ = setup(tmp_path)
    created = LocalLLMStore(catalog).create(spec(server_type=server_type, models=["m"]))
    config = load_local_llm_config(created.path)
    endpoint = config.providers[endpoint_name]
    assert endpoint.server_type == server_type
    assert endpoint.token_counting == token_counting
    assert endpoint.api_key_env is None and endpoint.models[0].context_window is None


@pytest.mark.parametrize(
    ("label", "models"),
    [
        ("이름: # 따옴표 필요", ["true", "1:30", "null", "a: b", "-x", "@y", "'q'"]),
        ('"quoted" \\ back', ["org/model:7b-q4_K_M", "~", "0x10"]),
        # 없는 날짜는 PyYAML이 ValueError를 낸다(따옴표로 써야 한다).
        ("2001-02-30", ["2024-13-45", "2024-01-02"]),
    ],
)
def test_values_that_need_quoting_round_trip(tmp_path: Path, label: str, models: list[str]) -> None:
    catalog, _ = setup(tmp_path)
    created = LocalLLMStore(catalog).create(spec(label=label, models=models, id="q"))
    config = load_local_llm_config(created.path)
    assert config.label == label
    assert [m.id for m in next(iter(config.providers.values())).models] == models


def test_derived_ids(tmp_path: Path) -> None:
    taken = frozenset({"claude", "ollama", "local-1"})
    assert derive_id("My LM Studio!", taken) == "my-lm-studio"
    assert derive_id("Ollama", taken) == "ollama-2"
    assert derive_id("Ollama", taken | {"ollama-2"}) == "ollama-3"
    assert derive_id("Café Ü", taken) == "cafe-u"
    assert derive_id("사내 모델", taken) == "local-2"
    assert derive_id("CON", taken) == "local-2"  # Windows 장치 이름
    assert derive_id("x" * 60, frozenset({"x" * 40})) == "x" * 38 + "-2"


def test_ids_are_unique_across_providers_ignoring_case(tmp_path: Path) -> None:
    catalog, _ = setup(tmp_path, "providers:\n  - {id: Claude, kind: claude}\n")
    store = LocalLLMStore(catalog)
    assert store.create(spec(label="claude")).id == "claude-2"
    with pytest.raises(ConflictError) as clash:
        store.create(spec(id="CLAUDE"))
    assert clash.value.status == 409 and clash.value.code == "provider_exists"
    # 이미 있는 관리 파일과도 겹칠 수 없다(덮어쓰지 않는다).
    first = store.create(spec(id="lab"))
    with pytest.raises(ConflictError):
        store.create(spec(id="Lab", label="다른 것"))
    assert Path(first.path).read_text(encoding="utf-8") == first.text
    assert leftovers(catalog) == []


def test_derived_ids_skip_ids_with_leftover_history(tmp_path: Path) -> None:
    # 지운 Local LLM의 대화 기록이 남은 id를 이름에서 다시 만들면, 같은 이름으로 추가한 다른
    # 서버가 그 대화를 이어받아 기록을 그 서버로 보낸다.
    catalog, _ = setup(tmp_path)
    sessions = tmp_path / "sessions"
    (sessions / "ws1").mkdir(parents=True)
    (sessions / "ws1" / "Ollama.sqlite3").write_bytes(b"db")
    (sessions / "ws1" / "other.sqlite3-wal").write_bytes(b"")
    (sessions / "stray.sqlite3").write_bytes(b"")  # Workspace 폴더가 아닌 파일
    store = LocalLLMStore(catalog, sessions_dir=sessions)
    assert store.create(spec(label="Ollama")).id == "ollama-2"
    assert store.create(spec(label="other")).id == "other"
    # id를 직접 적으면 그 기록을 이어 간다.
    assert store.create(spec(label="x", id="ollama")).id == "ollama"
    # 기록 디렉터리가 없어도 된다.
    assert LocalLLMStore(catalog, sessions_dir=tmp_path / "none").create(spec(label="y")).id == "y"


@pytest.mark.parametrize("name", ["NULL", "null", "Yes", "off", "True", "_1"])
def test_api_key_env_names_that_look_like_yaml_values_stay_names(tmp_path: Path, name: str) -> None:
    # 따옴표 없이 쓰면 YAML 1.1이 null·bool로 읽어 "키 없음"으로 저장되고 보호도 빠진다.
    catalog, reloads = setup(tmp_path)
    created = LocalLLMStore(catalog).create(spec(api_key_env=name))
    (endpoint,) = load_local_llm_config(created.path).providers.values()
    assert endpoint.api_key_env == name
    assert reloads[-1] == {name}


def test_create_never_overwrites_a_file_that_appears_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, _ = setup(tmp_path)
    store = LocalLLMStore(catalog)
    existing = managed(catalog, "late.yaml")
    # 조회 뒤 파일이 생긴 경우: 예약 목록에는 없지만 만들기는 배타적이다.
    monkeypatch.setattr(catalog, "reserved_ids", lambda: frozenset())
    with pytest.raises(ConflictError):
        store.create(spec(id="late"))
    assert existing.read_text(encoding="utf-8") == LOCAL_YAML
    assert leftovers(catalog) == []


@pytest.mark.parametrize(
    ("values", "field"),
    [
        ({"label": "  "}, "label"),
        ({"label": "a\nb"}, "label"),
        ({"id": "../x"}, "id"),
        ({"id": "a b"}, "id"),
        ({"id": "nul"}, "id"),
        ({"server_type": "vllm"}, "server_type"),
        ({"base_url": "ftp://x/v1"}, "base_url"),
        ({"base_url": "http://user:sk-secret@x/v1"}, "base_url"),
        ({"base_url": "http://x/v1?key=sk-secret"}, "base_url"),
        ({"models": []}, "models"),
        ({"models": ["  "]}, "models"),
        ({"models": ["a", "a"]}, "models"),
        ({"context_window": 1}, "context_window"),
        ({"api_key_env": "sk-secret-123"}, "api_key_env"),
        ({"api_key_env": "PATH"}, "api_key_env"),
        ({"api_key_env": "userprofile"}, "api_key_env"),
        ({"id": "COM0"}, "id"),
        ({"api_key": "sk-secret"}, "api_key"),
    ],
)
def test_invalid_create_input_is_rejected_without_echoing_values(
    values: dict[str, Any], field: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        spec(**values)
    errors = caught.value.errors(include_url=False)
    assert any(field in [str(part) for part in error["loc"]] for error in errors)
    assert "sk-secret" not in str(caught.value)


def test_rendered_yaml_mentions_optional_fields_only_as_comments() -> None:
    text = render_local_llm_yaml(spec())
    data = yaml.safe_load(text)
    endpoint = data["providers"]["ollama"]
    assert set(endpoint) == {"base_url", "server_type", "models"}
    assert "# api_key_env:" in text and "max_output_tokens" in text


# --- 읽기·고치기·지우기 ---


def test_read_returns_the_raw_text(tmp_path: Path) -> None:
    catalog, _ = setup(tmp_path)
    path = managed(catalog, "hand.yaml", "# 주석\n" + LOCAL_YAML)
    read = LocalLLMStore(catalog).read("hand")
    assert (read.id, read.path, read.text) == ("hand", str(path), "# 주석\n" + LOCAL_YAML)


@pytest.mark.parametrize("missing", ["nope", "..", "a b", "x.yaml", "con", "OTHER"])
async def test_unknown_or_invalid_ids_are_not_found(tmp_path: Path, missing: str) -> None:
    catalog, _ = setup(tmp_path)
    store = LocalLLMStore(catalog)
    managed(catalog, "other.yaml")
    with pytest.raises(NotFoundError) as caught:
        store.read(missing)
    assert caught.value.code == "local_llm_not_found"
    for call in (store.update(missing, LOCAL_YAML), store.delete(missing)):
        with pytest.raises(NotFoundError) as caught:
            await call
        assert caught.value.code == "local_llm_not_found"
    assert sorted(p.name for p in catalog.managed_dir.iterdir()) == ["other.yaml"]


async def test_update_retries_a_locked_comparison_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, _ = setup(tmp_path)
    path = managed(catalog, "lab.yaml")
    state = locked(monkeypatch, path)
    asyncio.get_running_loop().call_soon(state.update, {"locked": False})
    text = LOCAL_YAML.replace("수동 LLM", "새 이름")
    await LocalLLMStore(catalog).update("lab", text, expected_text=LOCAL_YAML)
    assert path.read_text(encoding="utf-8") == text


async def test_update_replaces_the_file_and_reloads(tmp_path: Path) -> None:
    catalog, reloads = setup(tmp_path)
    store = LocalLLMStore(catalog)
    path = managed(catalog, "lab.yaml")
    catalog.load()
    text = LOCAL_YAML.replace("수동 LLM", "새 이름").replace(
        "    models:", "    api_key_env: SSD_TEST_EDITED_KEY\n    models:"
    )
    saved = await store.update("lab", text)
    with pytest.raises(ConflictError):
        await store.update("lab", LOCAL_YAML, expected_text=LOCAL_YAML)
    assert (saved.id, saved.text) == ("lab", text)
    assert path.read_text(encoding="utf-8") == text
    assert reloads[-1] == {"SSD_TEST_EDITED_KEY"}
    assert catalog.load().find("lab") is not None
    assert catalog.load().entries[0].label == "새 이름"
    assert leftovers(catalog) == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("label: [unclosed\n", "YAML 문법 오류"),
        ("- just\n- a list\n", "매핑"),
        ("x" * (64 * 1024 + 1), "너무 크다"),
        (LOCAL_YAML + "api_key: sk-secret-123\n", "api_key_env"),
        (LOCAL_YAML.replace("    models:", "    Token: sk-secret-123\n    models:"), "api_key_env"),
        (
            LOCAL_YAML.replace("[m1]", "[{id: m1, extra_body: {password: sk-secret-123}}]"),
            "api_key_env",
        ),
        (LOCAL_YAML.replace("default_model: m1", "default_model: missing"), "default_model"),
        (LOCAL_YAML.replace("http://127.0.0.1:1234/v1", "sk-secret-123"), "Local LLM 설정 오류"),
        (LOCAL_YAML + "unknown_field: 1\n", "Local LLM 설정 오류"),
        (LOCAL_YAML + "label: 두 번\n", "Local LLM 설정 오류"),
        (LOCAL_YAML.replace("수동 LLM", "2001-02-30"), "YAML 값을 해석하지 못했다"),
        (LOCAL_YAML.replace("    models:", "    api_key_env: Path\n    models:"), "시스템"),
        (LOCAL_YAML + "loop: &a [*a]\n", "Local LLM 설정 오류"),
    ],
    ids=[
        "syntax", "not-mapping", "too-large", "secret", "nested-secret", "deep-secret",
        "loader", "bad-url", "extra-field", "duplicate-key", "bad-date", "system-env",
        "recursive-anchor",
    ],
)  # fmt: skip
async def test_invalid_update_keeps_the_file(tmp_path: Path, text: str, message: str) -> None:
    catalog, _ = setup(tmp_path)
    store = LocalLLMStore(catalog)
    path = managed(catalog, "lab.yaml")
    with pytest.raises(InvalidRequestError) as caught:
        await store.update("lab", text)
    assert caught.value.status == 422
    assert message in caught.value.message
    assert "sk-secret" not in caught.value.message
    assert path.read_text(encoding="utf-8") == LOCAL_YAML
    assert leftovers(catalog) == []


async def test_delete_removes_only_the_file(tmp_path: Path) -> None:
    catalog, reloads = setup(tmp_path)
    store = LocalLLMStore(catalog)
    path = managed(catalog, "lab.yaml")
    history = tmp_path / "sessions" / "ws" / "lab.sqlite3"
    history.parent.mkdir(parents=True)
    history.write_bytes(b"db")
    assert catalog.load().find("lab") is not None
    count = len(reloads)

    await store.delete("lab")
    assert not path.exists() and history.read_bytes() == b"db"
    assert catalog.load().find("lab") is None
    assert len(reloads) == count + 1
    with pytest.raises(NotFoundError):
        await store.delete("lab")


# --- 카탈로그 병합 ---


async def test_managed_files_follow_providers_yaml_in_file_name_order(tmp_path: Path) -> None:
    catalog, _ = setup(tmp_path, "providers:\n  - {id: c, kind: claude, enabled: false}\n")
    managed(catalog, "zeta.yaml", LOCAL_YAML)
    managed(catalog, "alpha.yaml", LOCAL_YAML.replace("label: 수동 LLM\n", ""))
    managed(catalog, "notes.txt", "x")
    managed(catalog, ".local-llm-123.tmp", "x")
    managed(catalog, ".hidden.yaml", LOCAL_YAML)
    file = catalog.load()
    assert [(e.id, e.label, e.managed) for e in file.entries] == [
        ("c", "Claude", False),
        ("alpha", "alpha", True),  # label이 없으면 id
        ("zeta", "수동 LLM", True),
    ]
    body = await catalog.describe()
    assert body["providers"][1:] == [
        {"id": "alpha", "label": "alpha", "kind": "local", "available": True, "managed": True,
         "local_llm_id": "alpha"},
        {"id": "zeta", "label": "수동 LLM", "kind": "local", "available": True, "managed": True,
         "local_llm_id": "zeta"},
    ]  # fmt: skip
    assert body["providers"][0]["managed"] is False and "local_llm_id" not in body["providers"][0]


async def test_clashing_or_badly_named_files_become_error_entries(tmp_path: Path) -> None:
    # 꺼 둔 항목이다(사용 가능 여부 확인이 Claude Code CLI를 찾지 않게).
    catalog, _ = setup(tmp_path, "providers:\n  - {id: claude, kind: claude, enabled: false}\n")
    managed(catalog, "Claude.yaml", LOCAL_YAML)
    managed(catalog, "bad name.yaml", LOCAL_YAML)
    managed(catalog, "managed-1.yaml", LOCAL_YAML)
    managed(catalog, "keyed.yaml", LOCAL_YAML + "token: sk-secret-123\n")
    file = catalog.load()
    entries = {entry.local_llm_id: entry for entry in file.entries if entry.managed}

    clash = entries["Claude"]
    assert clash.config is None and clash.id not in {"claude", "Claude", "managed-1"}
    assert clash.error is not None and "겹친다" in clash.error
    # 앞의 항목을 가리지 않는다.
    found = file.find("claude")
    assert found is not None and found.kind == "claude" and not found.managed

    (bad,) = [entry for entry in file.entries if entry.managed and entry.local_llm_id is None]
    assert bad.config is None and bad.error is not None and "파일 이름" in bad.error
    assert bad.label == "수동 LLM"

    assert entries["managed-1"].config is not None  # 오류 항목의 id가 실제 파일을 밀어내지 않는다.
    keyed = entries["keyed"]
    assert keyed.config is None and keyed.error is not None and "sk-secret" not in keyed.error

    ids = [entry.id for entry in file.entries]
    assert len(ids) == len({i.casefold() for i in ids})
    body = await catalog.describe()
    unavailable = {item["id"] for item in body["providers"] if not item["available"]}
    assert unavailable == {"claude", clash.id, bad.id, "keyed"}


async def test_managed_file_availability_follows_the_agent_loom_loader(tmp_path: Path) -> None:
    catalog, _ = setup(tmp_path)
    path = managed(catalog, "lab.yaml", "providers: {}\n")
    entry = catalog.load().find("lab")
    assert entry is not None
    reason = await catalog.unavailable_reason(entry)
    assert reason is not None and "읽지 못했다" in reason
    path.write_text(LOCAL_YAML, encoding="utf-8")
    entry = catalog.load().find("lab")
    assert entry is not None and await catalog.unavailable_reason(entry) is None


def test_key_variables_cover_managed_files_and_follow_their_changes(tmp_path: Path) -> None:
    catalog, reloads = setup(
        tmp_path,
        "providers:\n"
        "  - {id: o, kind: openai, base_url: 'http://x/v1', model: m, api_key_env: OPENAI_VAR}\n",
    )

    def keyed(*names: str) -> str:
        endpoints = "".join(
            f"  e{i}:\n    base_url: http://127.0.0.1:1234/v1\n    api_key_env: {name}\n"
            f"    models: [model-{i}]\n"
            for i, name in enumerate(names)
        )
        return "providers:\n" + endpoints

    catalog.load()
    assert reloads == [{"OPENAI_VAR"}]

    # 추가
    first = managed(catalog, "one.yaml", keyed("MANAGED_A", "MANAGED_B"))
    catalog.load()
    assert reloads[1:] == [{"OPENAI_VAR", "MANAGED_A", "MANAGED_B"}]
    catalog.load()
    assert len(reloads) == 2

    # 수정(크기가 같아도 파일이 바뀌면 다시 읽는다)
    replacement = tmp_path / "next.yaml"
    replacement.write_text(keyed("MANAGED_C", "MANAGED_B"), encoding="utf-8")
    replacement.replace(first)
    catalog.load()
    assert reloads[2:] == [{"OPENAI_VAR", "MANAGED_C", "MANAGED_B"}]

    # 오류 항목(이름이 겹치거나 키 값 필드가 있다)이어도 YAML로 읽히면 이름을 넣는다.
    managed(catalog, "o.yaml", keyed("CLASH_KEY"))
    managed(catalog, "secret.yaml", keyed("SECRET_ENTRY_KEY") + "api_key: x\n")
    catalog.load()
    assert reloads[-1] >= {"CLASH_KEY", "SECRET_ENTRY_KEY"}

    # 삭제
    first.unlink()
    count = len(reloads)
    catalog.load()
    assert len(reloads) == count + 1
    assert "MANAGED_C" not in reloads[-1]


def locked(monkeypatch: pytest.MonkeyPatch, path: Path) -> dict[str, bool]:
    """`path`를 읽으면 PermissionError(백신·인덱서·편집기가 잠깐 잠근 파일처럼).
    돌려준 값의 `"locked"`를 False로 바꾸면 풀린다(파일 내용·시각은 그대로)."""
    state = {"locked": True}
    original = Path.read_text

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if state["locked"] and self == path:
            raise PermissionError(13, "다른 프로세스가 파일을 사용 중")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return state


KEYED_YAML = LOCAL_YAML.replace("    models:", "    api_key_env: SSD_TEST_LOCKED_KEY\n    models:")


async def test_a_managed_file_that_cannot_be_read_is_an_error_until_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, reloads = setup(tmp_path)
    path = managed(catalog, "lab.yaml", KEYED_YAML)
    lock = locked(monkeypatch, path)
    # 내용(api_key_env)을 모르는 채로는 쓰지 않는다: 앱을 만들 수 있는 항목이 아니다.
    (entry,) = catalog.load().entries
    assert (entry.id, entry.local_llm_id, entry.managed, entry.config) == ("lab", "lab", True, None)
    assert entry.error is not None and "읽지 못했다" in entry.error
    body = await catalog.describe()
    assert "읽지 못했다" in body["providers"][0]["reason"]
    assert "SSD_TEST_LOCKED_KEY" not in reloads[-1]

    # 파일이 바뀌지 않아도(같은 스탬프) 다음 load()가 다시 읽는다.
    lock["locked"] = False
    (entry,) = catalog.load().entries
    assert isinstance(entry.config, LocalProvider)
    assert "SSD_TEST_LOCKED_KEY" in reloads[-1]
    count = len(reloads)
    catalog.load()
    assert len(reloads) == count


def test_a_local_llm_yaml_named_in_providers_yaml_is_reread_after_a_failed_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = "providers:\n  - {id: local, kind: local, config: llm.yaml}\n"
    catalog, reloads = setup(tmp_path, local)
    llm = tmp_path / "llm.yaml"
    llm.write_text(KEYED_YAML, encoding="utf-8")
    lock = locked(monkeypatch, llm)
    catalog.load()
    assert "SSD_TEST_LOCKED_KEY" not in reloads[-1]
    count = len(reloads)
    lock["locked"] = False
    catalog.load()
    assert len(reloads) == count + 1 and "SSD_TEST_LOCKED_KEY" in reloads[-1]
    catalog.load()
    assert len(reloads) == count + 1


def test_protect_local_keys_reads_the_file_now(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Hub가 앱을 만들기 직전에 부른다. 카탈로그가 모르는(캐시가 낡은) 파일이어도 지금 읽는다.
    catalog, reloads = setup(tmp_path)
    catalog.load()
    llm = tmp_path / "elsewhere.yaml"
    llm.write_text(KEYED_YAML, encoding="utf-8")
    catalog.protect_local_keys(llm)
    assert "SSD_TEST_LOCKED_KEY" in reloads[-1]
    # 읽지 못하면 이름을 모르는 채로 앱을 만들지 않는다.
    locked(monkeypatch, llm)
    with pytest.raises(UnavailableError) as caught:
        catalog.protect_local_keys(llm)
    assert caught.value.code == "provider_unavailable"


def test_providers_yaml_local_entries_are_unchanged(tmp_path: Path) -> None:
    catalog, _ = setup(tmp_path, "providers:\n  - {id: local, kind: local, config: llm.yaml}\n")
    (tmp_path / "llm.yaml").write_text(LOCAL_YAML, encoding="utf-8")
    (entry,) = catalog.load().entries
    assert entry.kind == "local" and not entry.managed and entry.local_llm_id is None
    assert isinstance(entry.config, LocalProvider)
    assert entry.config.config == tmp_path / "llm.yaml"


async def test_odd_yaml_in_a_managed_file_never_breaks_the_catalog(tmp_path: Path) -> None:
    # 잘못된 날짜는 YAMLError가 아닌 ValueError, 자기 참조 앵커는 끝없는 구조다.
    catalog, reloads = setup(tmp_path)
    managed(catalog, "dated.yaml", LOCAL_YAML.replace("수동 LLM", "2001-02-30"))
    managed(catalog, "looped.yaml", LOCAL_YAML + "loop: &a [*a]\n")
    managed(
        catalog,
        "fine.yaml",
        LOCAL_YAML.replace("    models:", "    api_key_env: FINE_KEY\n    models:"),
    )
    file = catalog.load()
    assert [entry.id for entry in file.entries] == ["dated", "fine", "looped"]
    assert reloads[-1] == {"FINE_KEY"}
    body = await catalog.describe()
    reasons = {item["id"]: item.get("reason") for item in body["providers"]}
    assert reasons["fine"] is None
    assert reasons["dated"] is not None and "읽지 못했다" in reasons["dated"]
    assert reasons["looped"] is not None and "읽지 못했다" in reasons["looped"]


def test_create_and_merge_keep_known_ids_while_providers_yaml_is_broken(tmp_path: Path) -> None:
    catalog, _ = setup(tmp_path, "providers:\n  - {id: claude, kind: claude, enabled: false}\n")
    store = LocalLLMStore(catalog)
    clash = managed(catalog, "Claude.yaml", LOCAL_YAML)
    catalog.load()
    # 편집 중 문법 오류로 저장했다. 마지막으로 읽은 id와 계속 겹치는지 본다.
    catalog.path.write_text("providers: [claude", encoding="utf-8")
    file = catalog.load()
    assert file.error is not None
    entry = next(entry for entry in file.entries if entry.local_llm_id == "Claude")
    assert entry.config is None and entry.id != "Claude" and file.find("claude") is None
    assert store.create(spec(label="Claude")).id == "claude-2"
    with pytest.raises(ConflictError):
        store.create(spec(id="CLAUDE"))
    clash.unlink()


def test_managed_files_wait_until_providers_yaml_was_read_once(tmp_path: Path) -> None:
    catalog, _ = setup(tmp_path, "providers: [unclosed\n")
    managed(catalog, "claude.yaml", LOCAL_YAML)
    file = catalog.load()
    (entry,) = file.entries
    assert entry.managed and entry.config is None
    assert entry.error is not None and "겹치는지 확인할 수 없다" in entry.error
    with pytest.raises(UnavailableError) as caught:
        LocalLLMStore(catalog).create(spec())
    assert caught.value.code == "providers_unreadable"
    assert sorted(p.name for p in catalog.managed_dir.iterdir()) == ["claude.yaml"]

    catalog.path.write_text("providers: []\n", encoding="utf-8")
    entry = catalog.load().find("claude")
    assert entry is not None and isinstance(entry.config, LocalProvider)


async def test_ids_must_match_the_file_name_exactly(tmp_path: Path) -> None:
    catalog, _ = setup(tmp_path)
    store = LocalLLMStore(catalog)
    path = managed(catalog, "lab.yaml")
    # Windows에서 대소문자만 다른 이름으로 고치면 파일 이름(곧 Provider id)이 바뀔 수 있다.
    with pytest.raises(NotFoundError):
        store.read("LAB")
    for call in (store.update("Lab", LOCAL_YAML.replace("m1", "m2")), store.delete("LAB")):
        with pytest.raises(NotFoundError):
            await call
    assert sorted(p.name for p in catalog.managed_dir.iterdir()) == ["lab.yaml"]
    assert path.read_text(encoding="utf-8") == LOCAL_YAML


def test_a_bad_date_in_providers_yaml_is_a_file_error(tmp_path: Path) -> None:
    catalog, _ = setup(tmp_path, "providers:\n  - {id: a, kind: claude, label: 2001-02-30}\n")
    file = catalog.load()
    assert file.entries == () and file.error is not None and "해석하지 못했다" in file.error
