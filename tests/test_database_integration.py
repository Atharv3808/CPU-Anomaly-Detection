from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import mongo
import sql
from main import persist_reading


def test_init_mysql_table_creates_schema_with_new_columns():
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    # Simulate all columns already present after CREATE TABLE
    mock_cursor.fetchall.return_value = [
        ("id",),
        ("hostname",),
        ("cpu_percent",),
        ("is_anomaly",),
        ("threshold_status",),
        ("ml_status",),
        ("hybrid_status",),
        ("recorded_at",),
    ]
    mock_conn.cursor.return_value = mock_cursor

    sql.init_mysql_table(mock_conn)

    executed_sql = [call[0][0] for call in mock_cursor.execute.call_args_list]
    assert any("CREATE TABLE IF NOT EXISTS cpu_metrics" in s for s in executed_sql)
    assert any("threshold_status VARCHAR(20)" in s for s in executed_sql)
    assert any("ml_status VARCHAR(20)" in s for s in executed_sql)
    assert any("hybrid_status VARCHAR(20)" in s for s in executed_sql)
    assert not any("DROP TABLE" in s.upper() for s in executed_sql)


def test_migrate_existing_table_adds_only_missing_columns_and_preserves_data():
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    # Legacy table only has the original 5 columns
    mock_cursor.fetchall.return_value = [
        ("id",),
        ("hostname",),
        ("cpu_percent",),
        ("is_anomaly",),
        ("recorded_at",),
    ]
    mock_conn.cursor.return_value = mock_cursor

    sql.migrate_mysql_table(mock_conn)

    executed_sql = [call[0][0] for call in mock_cursor.execute.call_args_list]
    alter_stmts = [s for s in executed_sql if "ALTER TABLE cpu_metrics ADD COLUMN" in s]
    assert len(alter_stmts) == 3
    assert any("threshold_status VARCHAR(20)" in s for s in alter_stmts)
    assert any("ml_status VARCHAR(20)" in s for s in alter_stmts)
    assert any("hybrid_status VARCHAR(20)" in s for s in alter_stmts)
    assert not any("DROP" in s.upper() or "DELETE" in s.upper() for s in executed_sql)
    mock_conn.commit.assert_called_once()


def test_mysql_insert_reading_parameterized_with_all_fields_and_legacy_compat():
    mock_conn = MagicMock()
    mock_conn.is_connected.return_value = True
    mock_cursor = MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    ts = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)

    # Full hybrid insert
    ok = sql.insert_reading(
        mock_conn,
        "host-1",
        88.5,
        True,
        ts,
        threshold_status="ANOMALY",
        ml_status="ANOMALY",
        hybrid_status="CRITICAL",
    )
    assert ok is True
    query, params = mock_cursor.execute.call_args[0]
    assert "VALUES (%s, %s, %s, %s, %s, %s, %s)" in query
    assert params == (
        "host-1",
        88.5,
        True,
        "ANOMALY",
        "ANOMALY",
        "CRITICAL",
        datetime(2026, 12, 14, 10, 0, 0),
    )

    # Legacy 5-arg caller remains backward compatible
    ok_legacy = sql.insert_reading(mock_conn, "host-1", 22.0, False, ts)
    assert ok_legacy is True
    _, legacy_params = mock_cursor.execute.call_args[0]
    assert legacy_params == (
        "host-1",
        22.0,
        False,
        None,
        None,
        None,
        datetime(2026, 12, 14, 10, 0, 0),
    )


def test_mysql_history_and_latest_queries_return_new_fields():
    mock_conn = MagicMock()
    mock_conn.is_connected.return_value = True
    mock_cursor = MagicMock()
    ts = datetime(2026, 12, 14, 10, 5, 0)
    row = {
        "id": 42,
        "hostname": "host-1",
        "cpu_percent": 75.25,
        "is_anomaly": 1,
        "threshold_status": "ANOMALY",
        "ml_status": "NORMAL",
        "hybrid_status": "WARNING",
        "recorded_at": ts,
    }
    mock_cursor.fetchone.return_value = row
    mock_cursor.fetchall.return_value = [row]
    mock_conn.cursor.return_value = mock_cursor

    latest = sql.get_latest_reading(mock_conn)
    assert latest == {
        "id": 42,
        "hostname": "host-1",
        "cpu_percent": 75.25,
        "is_anomaly": True,
        "threshold_status": "ANOMALY",
        "ml_status": "NORMAL",
        "hybrid_status": "WARNING",
        "recorded_at": "2026-12-14 10:05:00",
    }

    history = sql.get_history(mock_conn, limit=10)
    assert len(history) == 1
    assert history[0]["hybrid_status"] == "WARNING"
    _, limit_params = mock_cursor.execute.call_args[0]
    assert limit_params == (10,)


def test_mysql_summary_query_returns_all_counts():
    mock_conn = MagicMock()
    mock_conn.is_connected.return_value = True
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = {
        "total": 100,
        "anomalies": 12,
        "threshold_anomalies": 12,
        "ml_anomalies": 8,
        "hybrid_warnings": 10,
        "hybrid_critical": 5,
    }
    mock_conn.cursor.return_value = mock_cursor

    summary = sql.get_summary(mock_conn)
    assert summary == {
        "total": 100,
        "anomalies": 12,
        "normal": 88,
        "threshold_anomalies": 12,
        "ml_anomalies": 8,
        "hybrid_warnings": 10,
        "hybrid_critical": 5,
    }


def test_mongo_insert_reading_stores_complete_document_and_optional_model_info():
    mock_col = MagicMock()
    ts = datetime(2026, 12, 14, 10, 10, 0, tzinfo=timezone.utc)
    model_info = {
        "version": 2,
        "trained_at": "2026-12-14T10:00:00Z",
        "sample_count": 500,
        "contamination": 0.05,
    }

    ok = mongo.insert_reading(
        mock_col,
        "host-1",
        91.0,
        True,
        ts,
        threshold_status="ANOMALY",
        ml_status="ANOMALY",
        hybrid_status="CRITICAL",
        model_info=model_info,
    )
    assert ok is True
    inserted_doc = mock_col.insert_one.call_args[0][0]
    assert inserted_doc == {
        "hostname": "host-1",
        "cpu_percent": 91.0,
        "is_anomaly": True,
        "threshold_status": "ANOMALY",
        "ml_status": "ANOMALY",
        "hybrid_status": "CRITICAL",
        "model_info": model_info,
        "recorded_at": ts,
    }

    # Without model_info, key should be omitted
    ok_no_meta = mongo.insert_reading(
        mock_col,
        "host-1",
        25.0,
        False,
        ts,
        threshold_status="NORMAL",
        ml_status="NOT_READY",
        hybrid_status="NORMAL",
        model_info=None,
    )
    assert ok_no_meta is True
    doc_no_meta = mock_col.insert_one.call_args[0][0]
    assert "model_info" not in doc_no_meta
    assert doc_no_meta["ml_status"] == "NOT_READY"


def test_mongo_disabled_mode_returns_none(monkeypatch):
    monkeypatch.setenv("ENABLE_MONGODB", "false")
    client, col = mongo.connect_mongo()
    assert client is None
    assert col is None


def test_mysql_and_mongo_connection_failures_handled_gracefully(monkeypatch):
    with patch("sql.mysql.connector.connect", side_effect=RuntimeError("MySQL unreachable")):
        assert sql.connect_mysql() is None

    monkeypatch.setenv("ENABLE_MONGODB", "true")
    with patch("mongo.MongoClient", side_effect=RuntimeError("Mongo unreachable")):
        client, col = mongo.connect_mongo()
        assert client is None
        assert col is None


def test_independent_database_writes_when_one_database_fails():
    ts = datetime(2026, 12, 14, 10, 15, 0, tzinfo=timezone.utc)
    detection = {
        "threshold_status": "ANOMALY",
        "ml_status": "NORMAL",
        "hybrid_status": "WARNING",
    }

    # Case 1: MySQL fails, MongoDB still succeeds
    failing_mysql = MagicMock()
    failing_mysql.is_connected.side_effect = RuntimeError("MySQL lost")
    working_mongo = MagicMock()

    res1 = persist_reading(
        failing_mysql, working_mongo, "host-1", 72.0, True, ts, detection
    )
    assert res1 == {"mysql_saved": False, "mongo_saved": True}
    working_mongo.insert_one.assert_called_once()

    # Case 2: MongoDB fails, MySQL still succeeds
    working_mysql = MagicMock()
    working_mysql.is_connected.return_value = True
    working_mysql.cursor.return_value = MagicMock()
    failing_mongo = MagicMock()
    failing_mongo.insert_one.side_effect = RuntimeError("Mongo write error")

    res2 = persist_reading(
        working_mysql, failing_mongo, "host-1", 72.0, True, ts, detection
    )
    assert res2 == {"mysql_saved": True, "mongo_saved": False}
    working_mysql.commit.assert_called()
