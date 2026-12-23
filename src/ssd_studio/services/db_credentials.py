"""Opt-in DB passwords scoped to one Windows user, computer and profile revision."""

import hashlib
import json
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Literal

from pydantic import SecretStr

from ssd_studio.errors import InvalidRequestError, UnavailableError
from ssd_studio.services.db_models import DbProfile

CredentialStatus = Literal["saved", "empty", "unavailable"]
_IS_WINDOWS = sys.platform == "win32"
_ERROR_NOT_FOUND = 1168
_MAX_CREDENTIAL_BYTES = 2560  # CRED_MAX_CREDENTIAL_BLOB_SIZE
_UNAVAILABLE = "Windows 자격 증명 관리자를 사용할 수 없습니다."


def _win32cred() -> ModuleType:
    import win32cred

    return win32cred


class DbCredentials:
    def __init__(self, state_path: Path):
        self._state_path = os.path.normcase(os.path.abspath(state_path))

    def _target(self, profile: DbProfile) -> str:
        # Credential Manager displays this identifier. Keep connection details out of it.
        settings = profile.model_dump(include=set(DbProfile.model_fields))
        identity = json.dumps([self._state_path, settings], sort_keys=True, separators=(",", ":"))
        return "SSDStudio/DB/" + hashlib.sha256(identity.encode()).hexdigest()

    def status(self, profile: DbProfile) -> CredentialStatus:
        if not _IS_WINDOWS:
            return "unavailable"
        try:
            return "saved" if self.read(profile) is not None else "empty"
        except UnavailableError:
            return "unavailable"

    def read(self, profile: DbProfile) -> SecretStr | None:
        if not _IS_WINDOWS:
            return None
        try:
            cred = _win32cred()
            record = cred.CredRead(self._target(profile), cred.CRED_TYPE_GENERIC, 0)
            return SecretStr(record["CredentialBlob"].decode("utf-16-le"))
        except Exception as exc:
            if getattr(exc, "winerror", None) == _ERROR_NOT_FOUND:
                return None
            raise UnavailableError(_UNAVAILABLE) from None

    def save(self, profile: DbProfile, password: SecretStr) -> None:
        if not _IS_WINDOWS:
            raise UnavailableError(_UNAVAILABLE)
        value = password.get_secret_value()
        if len(value.encode("utf-16-le")) > _MAX_CREDENTIAL_BYTES:
            raise InvalidRequestError("비밀번호가 너무 깁니다. 저장을 해제하고 연결하세요.")
        try:
            cred = _win32cred()
            cred.CredWrite(
                {
                    "Type": cred.CRED_TYPE_GENERIC,
                    "TargetName": self._target(profile),
                    "UserName": "SSD Studio",
                    # pywin32 takes text on write but returns UTF-16LE bytes on read.
                    "CredentialBlob": value,
                    "Persist": cred.CRED_PERSIST_LOCAL_MACHINE,
                },
                0,
            )
        except Exception:
            raise UnavailableError(_UNAVAILABLE) from None

    def delete(self, profile: DbProfile) -> None:
        if not _IS_WINDOWS:
            return
        try:
            cred = _win32cred()
            cred.CredDelete(self._target(profile), cred.CRED_TYPE_GENERIC, 0)
        except Exception as exc:
            if getattr(exc, "winerror", None) != _ERROR_NOT_FOUND:
                raise UnavailableError(_UNAVAILABLE) from None
