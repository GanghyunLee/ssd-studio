"""One read-only cursor per export. Only completed files get a public name."""

import asyncio
import csv
import json
import os
import stat
import threading
import unicodedata
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from typing import IO, Any, Literal
from uuid import uuid4

import oracledb
from pydantic import BaseModel

from ssd_studio.errors import ConflictError, InvalidRequestError, StudioError, UnavailableError
from ssd_studio.services import db_driver, path_open
from ssd_studio.services.db_models import DbNetwork, DbSourceInput

ExportFormat = Literal["csv", "jsonl"]
ExportApp = Literal["default", "explorer"]
ExportState = Literal["running", "cancelling", "cancelled", "completed", "failed"]
_MAX_CELL = 16 * 1024 * 1024
_MAX_ROW = 32 * 1024 * 1024
_FORMULA_PREFIX = "=+@-\uff1d\uff0b\uff20\uff0d"
_DISK_ERROR = "파일을 저장하지 못했습니다. 저장 폴더의 경로, 쓰기 권한과 여유 공간을 확인하세요."


class ExportStatus(BaseModel):
    id: str
    source_id: str
    format: ExportFormat
    state: ExportState
    rows: int
    bytes: int
    path: str | None
    error: str | None


def _cell(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, oracledb.LOB):
        if value.type == oracledb.DB_TYPE_BFILE:
            raise InvalidRequestError("외부 파일 열을 제외하세요.")
        if value.size() > _MAX_CELL:
            raise InvalidRequestError("16MiB를 초과하는 LOB 열을 제외하세요.")
        value = value.read()
    if isinstance(value, bytes):
        if len(value) > _MAX_CELL:
            raise InvalidRequestError("16MiB를 초과하는 바이너리 열을 제외하세요.")
        return "0x" + value.hex()
    if not isinstance(value, (str, int, float, Decimal, date, time, timedelta)):
        raise InvalidRequestError(
            "내보내기를 지원하지 않는 값이 있습니다. 객체형 등 복합 열을 제외하세요."
        )
    text = str(value)
    if len(text) > _MAX_CELL:
        raise InvalidRequestError("셀 하나가 1,677만 자를 초과했습니다. 큰 열을 제외하세요.")
    return text


def _safe(value: str | None) -> str:
    if not value:
        return ""
    if value[0] in "\t\r\n":
        return "'" + value
    for char in value:
        if char in _FORMULA_PREFIX:
            return "'" + value
        if not char.isspace() and unicodedata.category(char) not in ("Cc", "Cf"):
            break
    return value


class ExportJob:
    """The event loop owns state. A worker publishes progress as a single tuple."""

    def __init__(self, source_id: str, format: ExportFormat, folder: str):
        self.id = uuid4().hex
        self.source_id = source_id
        self.format: ExportFormat = format
        self.folder = Path(folder)
        if not self.folder.is_absolute() or "\x00" in folder:
            raise InvalidRequestError("저장 폴더의 절대 경로를 입력하세요.")
        self.stop = threading.Event()
        self.waiter: asyncio.Task[Any] | None = None
        self.progress = (0, 0)
        self.state: ExportState = "running"
        self.error: str | None = None
        self.path: str | None = None
        self._saved: os.stat_result | None = None

    @property
    def active(self) -> bool:
        return self.state in ("running", "cancelling")

    def status(self) -> ExportStatus:
        rows, size = self.progress
        return ExportStatus(
            id=self.id,
            source_id=self.source_id,
            state=self.state,
            format=self.format,
            rows=rows,
            bytes=size,
            path=self.path,
            error=self.error,
        )

    def cancel(self) -> None:
        if self.active:
            self.state = "cancelling"
            self.stop.set()
            if self.waiter is not None:
                self.waiter.cancel()

    def open_file(self, app: ExportApp) -> None:
        if self.state != "completed" or not self.path or self._saved is None:
            raise ConflictError("완료된 내보내기 파일만 열 수 있습니다.")
        path_open.require_windows()
        path = Path(self.path)
        try:
            current = path.lstat()
            if (
                path.suffix != f".{self.format}"
                or not stat.S_ISREG(current.st_mode)
                or path.resolve(strict=True) != path
                or not os.path.samestat(current, self._saved)
                or current.st_size != self._saved.st_size
                or current.st_mtime_ns != self._saved.st_mtime_ns
            ):
                raise ConflictError("저장 후 파일이 변경되었습니다. 경로를 확인하세요.")
        except OSError:
            raise UnavailableError("내보낸 파일을 찾을 수 없습니다. 경로를 확인하세요.") from None
        if app == "explorer":
            path_open.open_path(path, app, directory=False)
            return
        try:
            os.startfile(path)
        except OSError:
            raise UnavailableError(
                "기본 앱에서 파일을 열 수 없습니다. 탐색기에서 파일을 선택해 앱을 지정하세요."
            ) from None

    def _check(self) -> None:
        if self.stop.is_set():
            raise StudioError("내보내기를 취소했습니다.", code="export_cancelled")

    def _write(self, file: IO[str], cursor: Any) -> None:
        if not cursor.description:
            raise InvalidRequestError("내보낼 열이 없습니다.")
        names = [str(column[0]) for column in cursor.description]
        writer = csv.writer(file, quoting=csv.QUOTE_ALL)
        if self.format == "csv":
            file.write("\ufeff")
            writer.writerow(map(_safe, names))
        elif len(set(names)) != len(names):
            raise InvalidRequestError("JSONL은 열 이름이 달라야 합니다. SQL에서 별칭을 지정하세요.")
        rows = 0
        last = monotonic()
        for record in cursor:
            self._check()
            values: list[str | None] = []
            remaining = _MAX_ROW
            for value in record:
                text = _cell(value)
                remaining -= len(text) if text else 0
                if remaining < 0:
                    raise InvalidRequestError("한 행의 크기가 너무 큽니다. 큰 열을 제외하세요.")
                values.append(text)
            if self.format == "csv":
                writer.writerow(map(_safe, values))
            else:
                item = dict(zip(names, values, strict=True))
                file.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
            rows += 1
            if monotonic() - last >= 0.25:
                self.progress = rows, file.tell()
                last = monotonic()
        self.progress = rows, file.tell()

    def run(self, source: DbSourceInput, network: DbNetwork, *, sql: str) -> str:
        self._check()
        temp: Path | None = None
        try:
            folder = self.folder.resolve(strict=True)
            name = f"db-{datetime.now():%Y%m%d-%H%M%S}-{self.id[:10]}.{self.format}"
            target = folder / name
            with NamedTemporaryFile(
                "w",
                encoding="utf-8",
                newline="",
                dir=folder,
                prefix=".ssd-db-",
                suffix=".part",
                delete=False,
            ) as file:
                temp = Path(file.name)
                with db_driver.export_cursor(source, network, sql) as cursor:
                    try:
                        self._write(file.file, cursor)
                    except OSError:
                        raise UnavailableError(_DISK_ERROR) from None
                self._check()
                file.flush()
                os.fsync(file.fileno())
            self._saved = temp.stat()
            self._check()
            # Publish without replacing a file created concurrently.
            if os.name == "nt":
                temp.rename(target)
                temp = None
            else:
                os.link(temp, target)
            return str(target)
        except OSError:
            raise UnavailableError(_DISK_ERROR) from None
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
