from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import SecretStr

from ssd_studio.errors import InvalidRequestError, UnavailableError
from ssd_studio.services import db_credentials
from ssd_studio.services.db_credentials import DbCredentials
from ssd_studio.services.db_models import DbProfile

PROFILE = DbProfile(
    id="profile-id",
    revision=1,
    name="Sales",
    engine="mysql",
    host="hidden.example",
    port=3306,
    database="hidden_db",
    username="hidden_user",
)


class _Missing(Exception):
    winerror = 1168


@pytest.fixture(autouse=True)
def backend(monkeypatch: pytest.MonkeyPatch) -> Mock:
    api = Mock(CRED_TYPE_GENERIC=1, CRED_PERSIST_LOCAL_MACHINE=2)
    monkeypatch.setattr(db_credentials, "_IS_WINDOWS", True)
    monkeypatch.setattr(db_credentials, "_win32cred", lambda: api)
    return api


@pytest.mark.parametrize("password", ["", "예시🔑password"])
def test_windows_credential_round_trip(tmp_path: Path, backend: Mock, password: str) -> None:
    path = tmp_path / "studio.json"
    store = DbCredentials(path)
    backend.CredRead.side_effect = _Missing
    assert store.status(PROFILE) == "empty"
    assert store.read(PROFILE) is None
    store.save(PROFILE, SecretStr(password))
    record, flags = backend.CredWrite.call_args.args
    target = record["TargetName"]
    assert flags == 0 and record["Type"] == 1 and record["Persist"] == 2
    assert "hidden" not in repr(record)
    assert PROFILE.name not in target and PROFILE.id not in target and str(path) not in target
    assert record["CredentialBlob"] == password

    restored = DbCredentials(path)
    backend.CredRead.side_effect = None
    backend.CredRead.return_value = {**record, "CredentialBlob": password.encode("utf-16-le")}
    assert restored.status(PROFILE) == "saved"
    assert restored.read(PROFILE) == SecretStr(password)
    backend.CredRead.assert_called_with(target, 1, 0)
    restored.delete(PROFILE)
    backend.CredDelete.assert_called_once_with(target, 1, 0)
    backend.CredDelete.side_effect = _Missing
    restored.delete(PROFILE)


def test_oversize_credential_does_not_replace_previous_value(tmp_path: Path, backend: Mock) -> None:
    store = DbCredentials(tmp_path / "studio.json")
    with pytest.raises(InvalidRequestError):
        store.save(PROFILE, SecretStr("🔑" * 641))
    backend.CredWrite.assert_not_called()


def test_target_binds_directory_and_every_profile_field(tmp_path: Path, backend: Mock) -> None:
    store = DbCredentials(tmp_path / "studio.json")
    backend.CredRead.side_effect = _Missing
    alternatives = {
        "id": "second",
        "revision": 2,
        "name": "Orders",
        "engine": "oracle",
        "host": "other.example",
        "port": 3307,
        "database": "other_db",
        "username": "other_user",
        "tls": False,
    }
    store.read(PROFILE)
    for field, value in alternatives.items():
        store.read(PROFILE.model_copy(update={field: value}))
    DbCredentials(tmp_path / "another" / "studio.json").read(PROFILE)
    targets = {call.args[0] for call in backend.CredRead.call_args_list}
    assert len(targets) == len(alternatives) + 2


def test_credentials_fail_closed_without_driver_details(tmp_path: Path, backend: Mock) -> None:
    store = DbCredentials(tmp_path / "studio.json")
    for operation in (backend.CredRead, backend.CredWrite, backend.CredDelete):
        operation.side_effect = OSError("hidden_secret")
    assert store.status(PROFILE) == "unavailable"
    for action in (store.read, store.delete, lambda p: store.save(p, SecretStr("hidden_secret"))):
        with pytest.raises(UnavailableError) as failure:
            action(PROFILE)
        assert "hidden_secret" not in str(failure.value)


def test_no_password_storage_outside_windows(
    tmp_path: Path, backend: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db_credentials, "_IS_WINDOWS", False)
    store = DbCredentials(tmp_path / "studio.json")
    assert store.status(PROFILE) == "unavailable"
    assert store.read(PROFILE) is None
    with pytest.raises(UnavailableError):
        store.save(PROFILE, SecretStr("hidden_secret"))
    store.delete(PROFILE)
    assert not backend.mock_calls
    assert not list(tmp_path.iterdir())
