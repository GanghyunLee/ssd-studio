"""Credential Manager storage scoped to one Windows user and computer."""

import hashlib
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

from pydantic import SecretStr

from ssd_studio.errors import InvalidRequestError, UnavailableError
from ssd_studio.models import SshHost
from ssd_studio.services.db_models import StoredDbSource

_IS_WINDOWS = sys.platform == "win32"
_ERROR_NOT_FOUND = 1168
_MAX_CREDENTIAL_BYTES = 2560  # CRED_MAX_CREDENTIAL_BLOB_SIZE
_UNAVAILABLE = "Windows 자격 증명 관리자를 사용할 수 없습니다."


def _win32cred() -> ModuleType:
    import win32cred

    return win32cred


class WindowsCredentials:
    @property
    def available(self) -> bool:
        return _IS_WINDOWS

    def read(self, target: str) -> SecretStr | None:
        if not _IS_WINDOWS:
            return None
        try:
            cred = _win32cred()
            record = cred.CredRead(target, cred.CRED_TYPE_GENERIC, 0)
            return SecretStr(record["CredentialBlob"].decode("utf-16-le"))
        except Exception as exc:
            if getattr(exc, "winerror", None) == _ERROR_NOT_FOUND:
                return None
            raise UnavailableError(_UNAVAILABLE) from None

    def save(self, target: str, password: SecretStr) -> None:
        if not _IS_WINDOWS:
            raise UnavailableError(_UNAVAILABLE)
        value = password.get_secret_value()
        try:
            size = len(value.encode("utf-16-le"))
        except UnicodeEncodeError:
            raise InvalidRequestError("비밀번호에 지원되지 않는 문자가 있습니다.") from None
        if size > _MAX_CREDENTIAL_BYTES:
            raise InvalidRequestError(
                "Windows 자격 증명 관리자에 저장하기에는 비밀번호가 너무 깁니다."
            )
        try:
            cred = _win32cred()
            cred.CredWrite(
                {
                    "Type": cred.CRED_TYPE_GENERIC,
                    "TargetName": target,
                    "UserName": "SSD Studio",
                    # pywin32 takes text on write but returns UTF-16LE bytes on read.
                    "CredentialBlob": value,
                    "Persist": cred.CRED_PERSIST_LOCAL_MACHINE,
                },
                0,
            )
        except Exception:
            raise UnavailableError(_UNAVAILABLE) from None

    def delete(self, target: str) -> None:
        if not _IS_WINDOWS:
            return
        try:
            cred = _win32cred()
            cred.CredDelete(target, cred.CRED_TYPE_GENERIC, 0)
        except Exception as exc:
            if getattr(exc, "winerror", None) != _ERROR_NOT_FOUND:
                raise UnavailableError(_UNAVAILABLE) from None


class DbCredentials:
    def __init__(self, state_path: Path):
        self._store = WindowsCredentials()
        self._state_path = os.path.normcase(os.path.abspath(state_path))

    def _target(self, source: StoredDbSource) -> str:
        # Credential Manager displays this identifier. Keep connection details out of it.
        settings = source.model_dump(include=set(StoredDbSource.model_fields))
        identity = json.dumps([self._state_path, settings], sort_keys=True, separators=(",", ":"))
        return "SSDStudio/DB/" + hashlib.sha256(identity.encode()).hexdigest()

    def read(self, source: StoredDbSource) -> SecretStr | None:
        return self._store.read(self._target(source))

    def save(self, source: StoredDbSource, password: SecretStr) -> None:
        self._store.save(self._target(source), password)

    def delete(self, source: StoredDbSource) -> None:
        self._store.delete(self._target(source))


class SshCredentials:
    def __init__(self, state_path: Path) -> None:
        self._store = WindowsCredentials()
        self._state_path = os.path.normcase(os.path.abspath(state_path))
        self._versions: dict[str, int] = {}

    @property
    def available(self) -> bool:
        return self._store.available

    def _target(self, host_id: str) -> str:
        identity = json.dumps([self._state_path, host_id], separators=(",", ":"))
        return "SSDStudio/SSH/" + hashlib.sha256(identity.encode()).hexdigest()

    def version(self, host_id: str) -> int:
        return self._versions.get(host_id, 0)

    def has_password(self, host_id: str) -> bool:
        try:
            return self._store.read(self._target(host_id)) is not None
        except UnavailableError:
            return False

    def read(self, target: SshHost) -> SecretStr | None:
        record = self._store.read(self._target(target.id))
        if record is None:
            return None
        try:
            destination, password = json.loads(record.get_secret_value())
        except (ValueError, TypeError):
            raise UnavailableError(_UNAVAILABLE) from None
        if destination != [target.host, target.port, target.user] or not isinstance(password, str):
            return None
        return SecretStr(password)

    def save(self, target: SshHost, password: SecretStr, version: int) -> None:
        if version != self.version(target.id):
            return
        record = json.dumps(
            [[target.host, target.port, target.user], password.get_secret_value()],
            ensure_ascii=False,
        )
        self._store.save(self._target(target.id), SecretStr(record))

    def discard(self, host_id: str) -> None:
        self._store.delete(self._target(host_id))
        self._versions[host_id] = self.version(host_id) + 1

    @contextmanager
    def discarding(self, host_id: str) -> Iterator[None]:
        target = self._target(host_id)
        previous = self._store.read(target)
        self.discard(host_id)
        try:
            yield
        except Exception:
            if previous is not None:
                self._store.save(target, previous)
            raise
