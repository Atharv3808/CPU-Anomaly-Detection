from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

import dashboard
import mongo
import sql
from hybrid_detector import HybridDetector
from isolation_forest import IsolationForestDetector, fetch_clean_historical_readings
from main import evaluate_reading, persist_reading


class InMemoryMySQLCursor:
    """Minimal cursor shim simulating cpu_metrics storage for end-to-end tests."""

    def __init__(self, store: list[dict], dictionary: bool = False):
        self.store = store
        self.dictionary = dictionary
        self._results = []

    def execute(self, query: str, params=None):
        q = " ".join(query.split())
        if q.startswith("INSERT INTO cpu_metrics"):
            hostname, cpu_percent, is_anomaly, t_status, ml_status, h_status, recorded_at = params
            row = {
                "id": len(self.store) + 1,
                "hostname": hostname,
                "cpu_percent": float(cpu_percent),
                "is_anomaly": int(bool(is_anomaly)),
                "threshold_status": t_status,
                "ml_status": ml_status,
                "hybrid_status": h_status,
                "recorded_at": recorded_at,
            }
            self.store.append(row)
        elif "WHERE is_anomaly = 0" in q:
            limit = int(params[0]) if params else 5000
            clean = [r for r in reversed(self.store) if r["is_anomaly"] == 0][:limit]
            self._results = [(r["cpu_percent"],) for r in clean]
        elif "COUNT(*) AS total" in q:
            total = len(self.store)
            anomalies = sum(1 for r in self.store if r["is_anomaly"] == 1)
            t_anom = sum(1 for r in self.store if r["threshold_status"] == "ANOMALY")
            ml_anom = sum(1 for r in self.store if r["ml_status"] == "ANOMALY")
            h_warn = sum(1 for r in self.store if r["hybrid_status"] == "WARNING")
            h_crit = sum(1 for r in self.store if r["hybrid_status"] == "CRITICAL")
            self._results = [{
                "total": total,
                "anomalies": anomalies,
                "threshold_anomalies": t_anom,
                "ml_anomalies": ml_anom,
                "hybrid_warnings": h_warn,
                "hybrid_critical": h_crit,
            }]
        elif "ORDER BY id DESC LIMIT 1" in q:
            self._results = [dict(self.store[-1])] if self.store else []
        elif "ORDER BY id DESC LIMIT %s" in q:
            limit = int(params[0]) if params else 30
            self._results = [dict(r) for r in reversed(self.store)][:limit]

    def fetchone(self):
        return self._results[0] if self._results else None

    def fetchall(self):
        return list(self._results)

    def close(self):
        pass


class InMemoryMySQLConnection:
    def __init__(self):
        self.store: list[dict] = []
        self.connected = True

    def is_connected(self):
        return self.connected

    def reconnect(self, attempts=3, delay=1):
        self.connected = True

    def cursor(self, dictionary=False):
        return InMemoryMySQLCursor(self.store, dictionary=dictionary)

    def commit(self):
        pass

    def close(self):
        self.connected = False


class InMemoryMongoCollection:
    def __init__(self):
        self.docs: list[dict] = []

    def insert_one(self, doc):
        self.docs.append(dict(doc))


def test_end_to_end_pipeline_from_collection_to_flask_api(tmp_path, monkeypatch):
    model_file = tmp_path / "e2e_if.joblib"
    monkeypatch.setenv("ISOLATION_FOREST_ENABLED", "true")
    monkeypatch.setenv("ISOLATION_FOREST_MODEL_PATH", str(model_file))
    monkeypatch.setenv("CPU_THRESHOLD", "60")
    monkeypatch.setenv("ENABLE_MONGODB", "false")

    mysql_conn = InMemoryMySQLConnection()
    mongo_col = InMemoryMongoCollection()
    hybrid = HybridDetector()
    ml = IsolationForestDetector(
        contamination=0.05,
        n_estimators=100,
        min_training_samples=30,
        model_path=str(model_file),
        random_state=42,
    )

    # 1. Seed 40 normal historical readings around ~20% while ML is NOT_READY
    rng = np.random.default_rng(42)
    for val in np.clip(rng.normal(20.0, 2.0, 40), 10.0, 30.0):
        ts = datetime.now(timezone.utc)
        is_anom, det = evaluate_reading(float(val), 60.0, ml, hybrid)
        assert det["ml_status"] == "NOT_READY"
        persist_reading(mysql_conn, mongo_col, "e2e-host", float(val), is_anom, ts, det, ml)

    assert len(mysql_conn.store) == 40
    assert len(mongo_col.docs) == 40

    # 2. Train ML from historical MySQL records (where is_anomaly = 0)
    assert ml.ensure_ready(conn=mysql_conn) is True
    assert ml.is_ready() is True

    # 3. Evaluate all key scenarios:
    # (a) Normal reading (20% -> NORMAL / NORMAL / NORMAL)
    ts = datetime.now(timezone.utc)
    is_anom, det_norm = evaluate_reading(20.0, 60.0, ml, hybrid)
    assert det_norm == {"threshold_status": "NORMAL", "ml_status": "NORMAL", "hybrid_status": "NORMAL"}
    persist_reading(mysql_conn, mongo_col, "e2e-host", 20.0, is_anom, ts, det_norm, ml)

    # (b) ML-only anomaly (55% < 60% threshold, but far outside 10-30% normal cluster -> WARNING)
    is_anom, det_ml_only = evaluate_reading(55.0, 60.0, ml, hybrid)
    assert is_anom is False
    assert det_ml_only == {"threshold_status": "NORMAL", "ml_status": "ANOMALY", "hybrid_status": "WARNING"}
    persist_reading(mysql_conn, mongo_col, "e2e-host", 55.0, is_anom, ts, det_ml_only, ml)

    # (c) Both detectors anomaly (92% >= 60% and outlier -> CRITICAL)
    is_anom, det_crit = evaluate_reading(92.0, 60.0, ml, hybrid)
    assert is_anom is True
    assert det_crit == {"threshold_status": "ANOMALY", "ml_status": "ANOMALY", "hybrid_status": "CRITICAL"}
    persist_reading(mysql_conn, mongo_col, "e2e-host", 92.0, is_anom, ts, det_crit, ml)

    # Verify no duplicate writes occurred (40 + 3 = 43)
    assert len(mysql_conn.store) == 43
    assert len(mongo_col.docs) == 43
    assert "model_info" in mongo_col.docs[-1]

    # 4. Query Flask APIs backed by the same InMemoryMySQLConnection
    dashboard.app.config["TESTING"] = True
    with dashboard.app.test_client() as client, patch(
        "dashboard.get_db_connection", return_value=mysql_conn
    ):
        metrics = client.get("/api/metrics").get_json()
        assert metrics["cpu_percent"] == 92.0
        assert metrics["hybrid_status"] == "CRITICAL"

        summary = client.get("/api/summary").get_json()
        assert summary["total"] == 43
        assert summary["threshold_anomalies"] == 1
        assert summary["ml_anomalies"] == 2
        assert summary["hybrid_warnings"] == 1
        assert summary["hybrid_critical"] == 1

        history = client.get("/api/history").get_json()
        assert len(history) == 30
        assert history[0]["hybrid_status"] == "CRITICAL"
        assert history[1]["hybrid_status"] == "WARNING"

        # Dashboard request must NOT retrain the model
        with patch.object(IsolationForestDetector, "train") as mock_train:
            det_status = client.get("/api/detection/status").get_json()
            mock_train.assert_not_called()
            assert det_status["model"]["ready"] is True
            assert det_status["model"]["version"] == 1
            assert det_status["model"]["sample_count"] == 40


def test_mysql_reconnection_and_both_databases_unavailable():
    mysql_conn = InMemoryMySQLConnection()
    mysql_conn.connected = False  # Simulate dropped connection
    ts = datetime.now(timezone.utc)
    det = {"threshold_status": "NORMAL", "ml_status": "NOT_READY", "hybrid_status": "NORMAL"}

    # sql.insert_reading should reconnect and succeed
    ok = sql.insert_reading(
        mysql_conn,
        "host-1",
        25.0,
        False,
        ts,
        threshold_status="NORMAL",
        ml_status="NOT_READY",
        hybrid_status="NORMAL",
    )
    assert ok is True
    assert mysql_conn.connected is True
    assert len(mysql_conn.store) == 1

    # Both databases unavailable -> persist_reading returns False/False without raising
    res = persist_reading(None, None, "host-1", 25.0, False, ts, det)
    assert res == {"mysql_saved": False, "mongo_saved": False}


def test_restart_persists_model_without_retraining(tmp_path):
    model_file = tmp_path / "restart.joblib"
    rng = np.random.default_rng(42)
    samples = rng.normal(25.0, 3.0, 60).tolist()

    d1 = IsolationForestDetector(min_training_samples=20, retrain_interval=3600, model_path=str(model_file))
    assert d1.ensure_ready(readings=samples) is True
    assert d1.metadata["version"] == 1

    # Simulate process restart with a fresh IsolationForestDetector instance
    d2 = IsolationForestDetector(min_training_samples=20, retrain_interval=3600, model_path=str(model_file))
    with patch.object(d2, "train", wraps=d2.train) as spy_train:
        assert d2.ensure_ready(readings=samples) is True
        spy_train.assert_not_called()
        assert d2.metadata["version"] == 1
        assert d2.predict(25.0)["status"] == "NORMAL"
