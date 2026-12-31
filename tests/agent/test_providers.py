"""providers.yaml 읽기, 검증, 사용 가능 여부."""

from __future__ import annotations

import os
from pathlib import Path
from typing import ClassVar

import agent_claude
import agent_codex
import pytest
from agent_claude import CliStatus

from ssd_studio.agent.providers import (
    _PREVIOUS_DEFAULT_FILE,
    ClaudeProvider,
    CodexProvider,
    LocalProvider,
    OpenAIProvider,
    ProviderCatalog,
    ProviderEntry,
    parse_providers,
)

LOCAL_LLM_YAML = """\
default_model: qwen3:8b
providers:
  ollama:
    base_url: http://127.0.0.1:11434/v1
    server_type: ollama
    models:
      - id: qwen3:8b
"""


def parse(text: str, base: Path = Path("base")) -> list[ProviderEntry]:
    file = parse_providers(text, base)
    assert file.error is None
    return list(file.entries)


def only(text: str) -> ProviderEntry:
    (entry,) = parse(f"providers:\n{text}")
    return entry


# --- 기본 파일 ---


def test_default_file_is_created_once_with_codex_before_claude(tmp_path: Path) -> None:
    catalog = ProviderCatalog(tmp_path / "data" / "providers.yaml")
    catalog.ensure_default()
    text = catalog.path.read_text(encoding="utf-8")
    assert "api_key_env" in text and text.lstrip().startswith("#")
    assert "# auth: auto" in text
    assert "# setting_sources: [user, project]" in text
    # Local LLM은 설정 화면에서도 추가할 수 있다(이 파일이 아닌 local-llms/에 만든다).
    assert "Local LLM 추가" in text and "local-llms/" in text

    codex, claude = catalog.load().entries
    assert (codex.id, codex.kind, codex.label) == ("codex", "codex", "Codex")
    assert isinstance(codex.config, CodexProvider) and codex.config.enabled
    assert (claude.id, claude.kind, claude.label) == ("claude", "claude", "Claude")
    assert isinstance(claude.config, ClaudeProvider) and claude.config.enabled
    assert claude.config.auth == "auto"

    catalog.path.write_text("providers: []\n", encoding="utf-8")
    catalog.ensure_default()
    assert catalog.path.read_text(encoding="utf-8") == "providers: []\n"


@pytest.mark.parametrize("sources", ["[user, user]", "[unknown]", "user"])
def test_invalid_claude_setting_sources(sources: str) -> None:
    entry = only(f"  - {{id: claude, kind: claude, setting_sources: {sources}}}")
    assert entry.config is None and "setting_sources" in (entry.error or "")


def test_deleted_file_is_recreated_on_load(tmp_path: Path) -> None:
    catalog = ProviderCatalog(tmp_path / "providers.yaml")
    assert [entry.id for entry in catalog.load().entries] == ["codex", "claude"]
    assert catalog.path.is_file()


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("edited", [False, True])
def test_only_an_unmodified_previous_default_gains_codex_in_memory(
    tmp_path: Path, newline: str, edited: bool
) -> None:
    catalog = ProviderCatalog(tmp_path / "providers.yaml")
    previous = _PREVIOUS_DEFAULT_FILE + ("# User note\n" if edited else "")
    original = previous.replace("\n", newline).encode("utf-8")
    catalog.path.write_bytes(original)

    expected = ["claude"] if edited else ["codex", "claude"]
    assert [entry.id for entry in catalog.load().entries] == expected
    assert catalog.path.read_bytes() == original


def test_previous_default_keeps_an_existing_managed_codex_id(tmp_path: Path) -> None:
    catalog = ProviderCatalog(tmp_path / "providers.yaml")
    catalog.path.write_text(_PREVIOUS_DEFAULT_FILE, encoding="utf-8")
    catalog.managed_dir.mkdir()
    managed = catalog.managed_dir / "Codex.yaml"
    managed.write_text(LOCAL_LLM_YAML, encoding="utf-8")

    claude, local = catalog.load().entries
    assert (claude.id, local.id) == ("claude", "Codex")
    assert local.managed and isinstance(local.config, LocalProvider)
    assert "codex" in (catalog.reserved_ids() or ())
    managed.unlink()
    assert catalog.load().find("codex") is None


@pytest.mark.parametrize("legacy", ["sessions/abc/Codex.sqlite3", "local-llms/codex.yaml"])
def test_old_codex_targets_are_not_reassigned_on_startup(tmp_path: Path, legacy: str) -> None:
    existing = tmp_path / legacy
    existing.parent.mkdir(parents=True)
    existing.write_text(LOCAL_LLM_YAML, encoding="utf-8")
    catalog = ProviderCatalog(tmp_path / "providers.yaml")
    catalog.ensure_default()
    assert not any(entry.kind == "codex" for entry in catalog.load().entries)


def test_file_is_reread_when_it_changes(tmp_path: Path) -> None:
    catalog = ProviderCatalog(tmp_path / "providers.yaml")
    catalog.path.write_text("providers:\n  - {id: a, kind: claude}\n", encoding="utf-8")
    first = catalog.load()
    assert catalog.load() is first
    catalog.path.write_text("providers:\n  - {id: bb, kind: claude}\n", encoding="utf-8")
    assert [entry.id for entry in catalog.load().entries] == ["bb"]


# --- 형식 ---


def test_parses_every_kind_and_resolves_relative_paths(tmp_path: Path) -> None:
    codex, claude, local, openai = parse(
        """
providers:
  - id: chatgpt
    kind: codex
    label: ChatGPT
    enabled: false
  - id: claude
    kind: claude
    cli_path: bin/claude.exe
    api_key_env: CLAUDE_KEY_VARIABLE
  - id: local-1
    kind: local
    label: 사내 LLM
    config: models.yaml
  - id: oai
    kind: openai
    base_url: https://api.example.com/v1
    model: m1
    models: [m1, m2]
    api_key_env: EXAMPLE_KEY
""",
        tmp_path,
    )
    assert codex.config == CodexProvider(id="chatgpt", kind="codex", label="ChatGPT", enabled=False)
    assert isinstance(claude.config, ClaudeProvider)
    assert claude.config.cli_path == tmp_path / "bin" / "claude.exe"
    assert claude.config.api_key_env == "CLAUDE_KEY_VARIABLE"
    assert isinstance(local.config, LocalProvider)
    assert (local.label, local.config.config) == ("사내 LLM", tmp_path / "models.yaml")
    assert isinstance(openai.config, OpenAIProvider)
    assert openai.label == "OpenAI 호환"
    assert openai.config.models == ("m1", "m2")
    assert str(openai.config.base_url) == "https://api.example.com/v1"


@pytest.mark.parametrize(
    ("fields", "auth"),
    [
        ("", "auto"),
        (", auth: auto", "auto"),
        (", auth: auto, api_key_env: CLAUDE_KEY", "auto"),
        # 이전 기본값을 적어 둔 파일은 그대로 구독으로 시작한다.
        (", auth: subscription", "subscription"),
        (", auth: api_key, api_key_env: CLAUDE_KEY", "api_key"),
        # 클라우드 설정은 Claude Code settings.json에 있다. 항목에는 더 적을 것이 없다.
        (", auth: cloud", "cloud"),
        (", auth: cloud, api_key_env: CLAUDE_KEY", "cloud"),
    ],
)
def test_claude_auth_is_read_from_the_entry_and_defaults_to_auto(fields: str, auth: str) -> None:
    entry = only(f"  - {{id: c, kind: claude{fields}}}")
    assert isinstance(entry.config, ClaudeProvider) and entry.error is None
    assert entry.config.auth == auth


def test_claude_api_key_auth_needs_a_key_variable() -> None:
    entry = only("  - {id: c, kind: claude, auth: api_key}")
    assert entry.config is None
    assert entry.error == "설정 오류 — auth: api_key에는 api_key_env(환경 변수 이름)가 필요하다"


def test_invalid_claude_auth_is_not_echoed() -> None:
    entry = only("  - {id: c, kind: claude, auth: sk-secret-123}")
    assert entry.config is None
    assert entry.error is not None and "auth" in entry.error
    assert "sk-secret-123" not in entry.error


def test_several_entries_of_one_kind_are_allowed() -> None:
    entries = parse("providers:\n  - {id: a, kind: claude}\n  - {id: b, kind: claude}\n")
    assert [(entry.id, entry.error) for entry in entries] == [("a", None), ("b", None)]


def test_empty_file_has_no_providers() -> None:
    assert parse("") == [] and parse("providers:\n") == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("providers: [", "YAML 문법 오류"),
        ("- id: a\n", "최상위"),
        ("auto_delegate: 'false'\n", "`auto_delegate`"),
        ("providers: {}\n", "목록이어야"),
        ("providers: []\nextra: 1\n", "최상위"),
    ],
)
def test_unreadable_file_is_reported_without_entries(text: str, message: str) -> None:
    file = parse_providers(text, Path("base"))
    assert file.entries == () and file.error is not None and message in file.error


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ("  - {id: 'a b', kind: claude}", "id"),
        ("  - {id: ../x, kind: claude}", "id"),
        ("  - {id: a, kind: unknown}", "kind"),
        ("  - {id: a, kind: codex, cli_path: bin/codex.exe}", "cli_path"),
        ("  - {id: a, kind: codex, api_key_env: OPENAI_API_KEY}", "api_key_env"),
        ("  - {id: a, kind: codex, model: gpt}", "model"),
        ("  - {id: a, kind: claude, model: x}", "model"),
        ("  - {id: a, kind: claude, auth: bedrock}", "auth"),
        ("  - {id: a, kind: local}", "config"),
        ("  - {id: a, kind: openai, model: m, api_key_env: K}", "base_url"),
        ("  - {id: a, kind: openai, base_url: 'ftp://x', model: m, api_key_env: K}", "base_url"),
        ("  - {id: a, kind: openai, base_url: 'http://x/v1', model: m}", "api_key_env"),
        (
            "  - {id: a, kind: openai, base_url: 'http://x/v1', model: m, api_key_env: K, "
            "no_api_key: true}",
            "api_key_env",
        ),
        (
            "  - {id: a, kind: openai, base_url: 'http://x/v1', model: m, models: [n], "
            "api_key_env: K}",
            "models",
        ),
        ("  - {id: a, kind: openai, base_url: 'http://x/v1', model: m, api_key_env: 'A B'}", "api"),
        ("  - just-a-string", "매핑"),
    ],
)
def test_invalid_entry_is_listed_as_an_error(entry: str, message: str) -> None:
    result = only(entry)
    assert result.config is None
    assert result.error is not None and message in result.error


def test_invalid_entry_does_not_hide_valid_ones() -> None:
    bad, good = parse("providers:\n  - {id: a, kind: unknown}\n  - {id: b, kind: claude}\n")
    assert bad.config is None and bad.kind == "unknown"
    assert good.config is not None


def test_duplicate_id_keeps_the_first_entry() -> None:
    first, second = parse("providers:\n  - {id: a, kind: claude}\n  - {id: a, kind: claude}\n")
    assert first.config is not None
    assert second.id == "entry-2" and second.config is None
    assert second.error is not None and "중복" in second.error


@pytest.mark.parametrize("field", ["api_key", "API_KEY", "token", "password"])
def test_key_values_in_the_file_are_rejected_without_echoing_them(field: str) -> None:
    entry = only(
        f"  - {{id: a, kind: openai, base_url: 'http://x/v1', model: m, {field}: sk-secret-123}}"
    )
    assert entry.config is None
    assert entry.error is not None and "api_key_env" in entry.error
    assert "sk-secret-123" not in entry.error


def test_validation_errors_never_echo_input_values() -> None:
    entry = only("  - {id: a, kind: openai, base_url: 'sk-secret-123', model: m, api_key_env: K}")
    assert entry.error is not None and "sk-secret-123" not in entry.error


# --- 사용 가능 여부 ---


def catalog_with(tmp_path: Path, text: str) -> ProviderCatalog:
    catalog = ProviderCatalog(tmp_path / "providers.yaml")
    catalog.path.write_text(text, encoding="utf-8")
    return catalog


async def reason(catalog: ProviderCatalog, provider_id: str) -> str | None:
    entry = catalog.load().find(provider_id)
    assert entry is not None
    return await catalog.unavailable_reason(entry)


async def test_openai_needs_its_key_variable_unless_no_key_is_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = catalog_with(
        tmp_path,
        """
providers:
  - {id: keyed, kind: openai, base_url: 'http://x/v1', model: m, api_key_env: SSD_TEST_KEY}
  - {id: open, kind: openai, base_url: 'http://x/v1', model: m, no_api_key: true}
""",
    )
    monkeypatch.delenv("SSD_TEST_KEY", raising=False)
    missing = await reason(catalog, "keyed")
    assert missing is not None and "SSD_TEST_KEY" in missing
    monkeypatch.setenv("SSD_TEST_KEY", "   ")
    assert await reason(catalog, "keyed") is not None
    monkeypatch.setenv("SSD_TEST_KEY", "sk-test")
    assert await reason(catalog, "keyed") is None
    assert await reason(catalog, "open") is None


async def test_local_needs_a_loadable_config_file(tmp_path: Path) -> None:
    catalog = catalog_with(tmp_path, "providers:\n  - {id: l, kind: local, config: llm.yaml}\n")
    missing = await reason(catalog, "l")
    assert missing is not None and "없다" in missing

    (tmp_path / "llm.yaml").write_text("providers: {}\n", encoding="utf-8")
    invalid = await reason(catalog, "l")
    assert invalid is not None and "읽지 못했다" in invalid

    (tmp_path / "llm.yaml").write_text(LOCAL_LLM_YAML, encoding="utf-8")
    assert await reason(catalog, "l") is None


def keyed_local_llm(*names: str) -> str:
    """endpoint마다 `api_key_env`가 하나씩 있는 Local LLM YAML."""
    endpoints = "".join(
        f"  e{index}:\n    base_url: http://127.0.0.1:1234/v1\n    api_key_env: {name}\n"
        f"    models: [model-{index}]\n"
        for index, name in enumerate(names)
    )
    return "providers:\n" + endpoints


def test_key_variables_include_those_of_local_llm_configs(tmp_path: Path) -> None:
    reloads: list[frozenset[str]] = []
    catalog = ProviderCatalog(tmp_path / "providers.yaml", on_reload=reloads.append)
    catalog.path.write_text(
        "providers:\n"
        "  - {id: o, kind: openai, base_url: 'http://x/v1', model: m, api_key_env: OPENAI_VAR}\n"
        "  - {id: l1, kind: local, config: one.yaml, enabled: false}\n"
        "  - {id: l2, kind: local, config: two.yaml}\n"
        "  - {id: l3, kind: local, config: missing.yaml}\n",
        encoding="utf-8",
    )
    (tmp_path / "one.yaml").write_text(keyed_local_llm("LOCAL_A", "LOCAL_B"), encoding="utf-8")
    (tmp_path / "two.yaml").write_text(LOCAL_LLM_YAML, encoding="utf-8")
    catalog.load()
    assert reloads == [{"OPENAI_VAR", "LOCAL_A", "LOCAL_B"}]
    catalog.load()
    assert len(reloads) == 1

    # Local LLM YAML만 바뀌어도 다시 모은다. providers.yaml은 그대로다.
    (tmp_path / "two.yaml").write_text(keyed_local_llm("LOCAL_NEW"), encoding="utf-8")
    catalog.load()
    assert reloads[1:] == [{"OPENAI_VAR", "LOCAL_A", "LOCAL_B", "LOCAL_NEW"}]

    # 읽지 못하는 Local LLM YAML은 그 파일의 이름만 빠진다. 나머지와 호출은 그대로다.
    (tmp_path / "one.yaml").write_text("providers: [broken", encoding="utf-8")
    catalog.load()
    assert reloads[2:] == [{"OPENAI_VAR", "LOCAL_NEW"}]
    # 없던 파일이 생기는 것도 변경이다.
    (tmp_path / "missing.yaml").write_text(keyed_local_llm("LOCAL_LATE"), encoding="utf-8")
    catalog.load()
    assert reloads[3:] == [{"OPENAI_VAR", "LOCAL_NEW", "LOCAL_LATE"}]


class FakeCliVerifier:
    status = CliStatus(path="C:/bin/claude.exe")
    created: ClassVar[list[tuple[Path | None, bool]]] = []

    def __init__(self, cli_path: Path | None = None, *, system_cli_only: bool = False) -> None:
        self.created.append((cli_path, system_cli_only))

    async def check(self) -> CliStatus:
        return self.status


async def test_claude_follows_the_cli_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_claude, "CliVerifier", FakeCliVerifier)
    monkeypatch.setattr(FakeCliVerifier, "created", [])
    catalog = catalog_with(tmp_path, "providers:\n  - {id: c, kind: claude}\n")
    assert await reason(catalog, "c") is None

    monkeypatch.setattr(FakeCliVerifier, "status", CliStatus(path=None, error="cli_not_found"))
    not_found = await reason(catalog, "c")
    assert not_found is not None and "찾을 수 없다" in not_found

    old = CliStatus(path="C:/bin/claude.exe", error="cli_unsupported")
    monkeypatch.setattr(FakeCliVerifier, "status", old)
    unsupported = await reason(catalog, "c")
    assert unsupported is not None and "오래됐거나" in unsupported
    # 검사기는 성공을 캐시하므로 항목마다 하나를 계속 쓴다.
    assert FakeCliVerifier.created == [(None, True)]


@pytest.mark.parametrize("auth", ["", "auth: api_key, "])
async def test_claude_with_a_named_key_variable_needs_that_variable(
    auth: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_claude, "CliVerifier", FakeCliVerifier)
    monkeypatch.setattr(FakeCliVerifier, "status", CliStatus(path="C:/bin/claude.exe"))
    monkeypatch.delenv("SSD_STUDIO_TEST_CLAUDE_KEY", raising=False)
    # agent-loom이 읽는 변수는 SSD Studio에서 쓰이지 않는다. 있어도 대신하지 못한다.
    monkeypatch.setenv("AGENT_CLAUDE_API_KEY", "sk-agent-env")
    catalog = catalog_with(
        tmp_path,
        f"providers:\n  - {{id: c, kind: claude, {auth}api_key_env: SSD_STUDIO_TEST_CLAUDE_KEY}}\n",
    )
    assert await reason(catalog, "c") == "환경 변수 SSD_STUDIO_TEST_CLAUDE_KEY가 설정되지 않았다."
    monkeypatch.setenv("SSD_STUDIO_TEST_CLAUDE_KEY", "   ")
    assert await reason(catalog, "c") == "환경 변수 SSD_STUDIO_TEST_CLAUDE_KEY가 설정되지 않았다."
    monkeypatch.setenv("SSD_STUDIO_TEST_CLAUDE_KEY", "sk-test")
    assert await reason(catalog, "c") is None


def test_claude_key_values_in_the_file_are_rejected() -> None:
    entry = only("  - {id: c, kind: claude, api_key: sk-secret-123}")
    assert entry.config is None
    assert entry.error is not None and "api_key_env" in entry.error
    assert "sk-secret-123" not in entry.error
    bad_name = only("  - {id: c, kind: claude, api_key_env: 'sk-secret-123'}")
    assert bad_name.config is None
    assert bad_name.error is not None and "sk-secret-123" not in bad_name.error


async def test_disabled_and_invalid_entries_are_unavailable(tmp_path: Path) -> None:
    catalog = catalog_with(
        tmp_path,
        "providers:\n  - {id: paused, kind: codex, enabled: false}\n"
        "  - {id: bad, kind: codex, auth: api_key}\n",
    )
    disabled = await reason(catalog, "paused")
    assert disabled is not None and "enabled: false" in disabled
    assert await reason(catalog, "bad") == catalog.load().entries[1].error


async def test_codex_availability_uses_the_system_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = catalog_with(tmp_path, "providers:\n  - {id: c, kind: codex}\n")
    monkeypatch.setattr(agent_codex, "find_system_cli", lambda: None)
    assert await reason(catalog, "c") == agent_codex.CLI_NOT_FOUND
    monkeypatch.setattr(agent_codex, "find_system_cli", lambda: tmp_path / "codex.exe")
    assert await reason(catalog, "c") is None


async def test_describe_is_the_api_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSD_TEST_KEY", raising=False)
    catalog = catalog_with(
        tmp_path,
        """
providers:
  - {id: open, kind: openai, label: 사내, base_url: 'http://x/v1', model: m, no_api_key: true}
  - {id: keyed, kind: openai, base_url: 'http://x/v1', model: m, api_key_env: SSD_TEST_KEY}
""",
    )
    body = await catalog.describe()
    assert body == {
        "providers": [
            {"id": "open", "label": "사내", "kind": "openai", "available": True, "managed": False},
            {
                "id": "keyed",
                "label": "OpenAI 호환",
                "kind": "openai",
                "available": False,
                "managed": False,
                "reason": "환경 변수 SSD_TEST_KEY가 설정되지 않았다.",
            },
        ],
        "config_path": str(catalog.path),
        "auto_delegate": True,
    }
    assert os.path.isabs(body["config_path"])


async def test_describe_reports_a_broken_file(tmp_path: Path) -> None:
    catalog = catalog_with(tmp_path, "providers: [\n")
    body = await catalog.describe()
    assert body["providers"] == [] and "YAML" in body["error"]
