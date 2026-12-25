"""Full result exports without a live DB or user credentials."""

import csv
import json
from pathlib import Path
from unittest.mock import Mock, call, patch

import oracledb
import pytest

from ssd_studio.errors import InvalidRequestError, StudioError, UnavailableError
from ssd_studio.services import db_driver, db_export
from ssd_studio.services.db_export import ExportJob
from ssd_studio.services.db_models import DbEngine

from .test_db_driver import network, source


@pytest.mark.parametrize("engine", ["mysql", "oracle"])
def test_export_validates_without_replacing_explicit_limits(engine: DbEngine) -> None:
    select = "SELECT * FROM orders WHERE dt >= DATE '2024-01-01' AND dt < DATE '2025-01-01'"
    full = db_driver.validate_sql(engine, select, export=True)
    assert "1001" not in full and "2024-01-01" in full and "2025-01-01" in full
    assert db_driver.validate_sql(engine, full, export=True) == full
    for count in (50, 1001, 100_000):
        limited = db_driver.validate_sql(engine, f"{select} LIMIT {count}", export=True)
        assert str(count) in limited
    for invalid in ("DELETE FROM orders", "SELECT * FROM other.orders", select + " FOR UPDATE"):
        with pytest.raises(InvalidRequestError):
            db_driver.validate_sql(engine, invalid, export=True)


def test_mysql_export_requires_a_limit_with_offset() -> None:
    with pytest.raises(InvalidRequestError):
        db_driver.validate_sql("mysql", "SELECT * FROM orders OFFSET 20", export=True)
    with pytest.raises(InvalidRequestError):
        db_driver.validate_sql(
            "mysql", "SELECT * FROM ((SELECT * FROM orders) OFFSET 2) t", export=True
        )
    sql = "SELECT * FROM orders LIMIT 5000 OFFSET 20"
    assert db_driver.validate_sql("mysql", sql, export=True) == sql


@pytest.mark.parametrize("format", ["csv", "jsonl"])
def test_oracle_objects_do_not_turn_into_repr_strings(
    tmp_path: Path, format: db_export.ExportFormat
) -> None:
    job = ExportJob("sales", format, str(tmp_path))
    with patch.object(db_driver, "_connect") as connect:
        cursor = connect.return_value.cursor.return_value
        cursor.fetchmany.return_value = [("ORDERS", "LOCATION")]
        cursor.description = [("LOCATION",)]
        cursor.__iter__.return_value = [(None,), (Mock(spec=oracledb.DbObject),)]
        with pytest.raises(InvalidRequestError, match="객체형"):
            job.run(source("oracle"), network(), sql="SELECT location FROM orders")
        connect.return_value.rollback.assert_called_once()
    assert not list(tmp_path.iterdir())


def test_csv_stream_is_complete_and_escapes_headers_and_values(tmp_path: Path) -> None:
    job = ExportJob("sales", "csv", str(tmp_path))
    large = '비고,"\r\n' + "한" * 6000
    with patch.object(db_driver, "_connect") as connect:
        conn = connect.return_value
        cursor = conn.cursor.return_value
        cursor.description = [("=id",), ("내용",), ("NULL",), ("bytes",)]
        cursor.__iter__.return_value = (
            (i, large if i < 500 else "\u2060 +1", None, b"\x00\xff") for i in range(10005)
        )
        path = Path(job.run(source(), network(), sql="SELECT * FROM orders"))
        assert cursor.execute.call_args_list == [
            call("START TRANSACTION READ ONLY"),
            call("SELECT * FROM orders"),
        ]
        cursor.fetchall.assert_not_called()
        conn.rollback.assert_called_once()
        conn.close.assert_called_once()
    assert job.progress == (10005, path.stat().st_size)
    assert list(tmp_path.iterdir()) == [path]
    with path.open("rb") as raw:
        assert raw.read(3) == b"\xef\xbb\xbf"
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.reader(file)
        assert next(reader) == ["'=id", "내용", "NULL", "bytes"]
        assert next(reader) == ["0", large, "", "0x00ff"]
        index = 0
        for index, row in enumerate(reader, 1):
            assert row == [str(index), large if index < 500 else "'\u2060 +1", "", "0x00ff"]
        assert index == 10004


def test_oracle_jsonl_checks_columns_and_preserves_null(tmp_path: Path) -> None:
    job = ExportJob("sales", "jsonl", str(tmp_path))
    with patch.object(db_driver, "_connect") as connect:
        conn = connect.return_value
        cursor = conn.cursor.return_value
        cursor.fetchmany.return_value = [("ORDERS", "ID"), ("ORDERS", "NAME")]
        cursor.description = [("ID",), ("NAME",)]
        cursor.__iter__.return_value = [(None, "=한글\n값"), (99999999999999999, "")]
        sql = "SELECT id, name FROM orders"
        path = Path(job.run(source("oracle"), network(), sql=sql))
        cursor.execute.assert_called_with(sql, fetch_decimals=True, fetch_lobs=True)
        assert call("SET TRANSACTION READ ONLY") in cursor.execute.call_args_list
        assert [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] == [
            {"ID": None, "NAME": "=한글\n값"},
            {"ID": "99999999999999999", "NAME": ""},
        ]
        with pytest.raises(InvalidRequestError):
            job.run(source("oracle"), network(), sql="SELECT missing FROM orders")
        assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("failure", ["cancel", "connection", "disk", "duplicate", "large"])
def test_incomplete_export_never_publishes(tmp_path: Path, failure: str) -> None:
    job = ExportJob("sales", "jsonl", str(tmp_path))

    def records():
        yield ("1", "A")
        if failure == "cancel":
            job.cancel()
        if failure == "connection":
            raise RuntimeError("sensitive diagnostic")
        yield ("2", "long" if failure == "large" else "B")

    with (
        patch.object(db_driver, "_connect") as connect,
        patch.object(db_export.os, "fsync") as sync,
    ):
        cursor = connect.return_value.cursor.return_value
        cursor.description = [("id",), ("id" if failure == "duplicate" else "name",)]
        cursor.__iter__.return_value = records()
        if failure == "disk":
            sync.side_effect = OSError("sensitive diagnostic")
        with patch.object(db_export, "_MAX_CELL", 3), pytest.raises(StudioError) as exc:
            job.run(source(), network(), sql="SELECT * FROM orders")
        assert "sensitive" not in str(exc.value)
        if failure == "disk":
            assert isinstance(exc.value, UnavailableError)
        if failure == "cancel":
            assert exc.value.code == "export_cancelled"
            assert cursor._result.unbuffered_active is False
        connect.return_value.close.assert_called_once()
    assert not list(tmp_path.iterdir())
