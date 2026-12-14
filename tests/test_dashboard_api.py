from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

import dashboard
from isolation_forest import IsolationForestDetector


@pytest.fixture
def client():
    dashboard.app.config["TESTING"] = True
    with dashboard.app.test_client() as test_client:
        yield test_client


def test_dashboard_homepage_loads(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert "CPU Sentinel" in html
    assert "Isolation Forest" in html
    assert "Hybrid" in html
    assert "updateDashboard" in html


def test_api_metrics_compatible_and_extended(client):
    mock_conn = MagicMock()
    mock_conn.is_connected.return_value = True
    sample_reading = {
        "id": 10,
        "hostname": "sentinel-node",
        "cpu_percent": 82.5,
        "is_anomaly": True,
        "threshold_status": "ANOMALY",
        "ml_status": "ANOMALY",
        "hybrid_status": "CRITICAL",
        "recorded_at": "2026-12-14 15:00:00",
    }

    with patch("dashboard.get_db_connection", return_value=mock_conn), patch(
        "dashboard.sql.get_latest_reading", return_value=sample_reading
    ):
        res = client.get("/api/metrics")
        assert res.status_code == 200
        data = res.get_json()
        assert data["hostname"] == "sentinel-node"
        assert data["cpu_percent"] == 82.5
        assert data["is_anomaly"] is True
        assert data["threshold_status"] == "ANOMALY"
        assert data["ml_status"] == "ANOMALY"
        assert data["hybrid_status"] == "CRITICAL"
        assert data["recorded_at"] == "2026-12-14 15:00:00"


def test_api_summary_returns_detector_counts(client):
    mock_conn = MagicMock()
    summary_payload = {
        "total": 50,
        "anomalies": 6,
        "normal": 44,
        "threshold_anomalies": 6,
        "ml_anomalies": 4,
        "hybrid_warnings": 5,
        "hybrid_critical": 2,
    }

    with patch("dashboard.get_db_connection", return_value=mock_conn), patch(
        "dashboard.sql.get_summary", return_value=summary_payload
    ):
        res = client.get("/api/summary")
        assert res.status_code == 200
        assert res.get_json() == summary_payload


def test_api_history_returns_all_detection_fields(client):
    mock_conn = MagicMock()
    history_payload = [
        {
            "id": 2,
            "hostname": "sentinel-node",
            "cpu_percent": 72.0,
            "is_anomaly": True,
            "threshold_status": "ANOMALY",
            "ml_status": "NORMAL",
            "hybrid_status": "WARNING",
            "recorded_at": "2026-12-14 15:00:05",
        },
        {
            "id": 1,
            "hostname": "sentinel-node",
            "cpu_percent": 20.0,
            "is_anomaly": False,
            "threshold_status": "NORMAL",
            "ml_status": "NORMAL",
            "hybrid_status": "NORMAL",
            "recorded_at": "2026-12-14 15:00:00",
        },
    ]

    with patch("dashboard.get_db_connection", return_value=mock_conn), patch(
        "dashboard.sql.get_history", return_value=history_payload
    ):
        res = client.get("/api/history")
        assert res.status_code == 200
        data = res.get_json()
        assert len(data) == 2
        assert data[0]["hybrid_status"] == "WARNING"
        assert data[1]["ml_status"] == "NORMAL"


def test_api_detection_status_returns_actual_model_status(client, tmp_path, monkeypatch):
    model_file = tmp_path / "if_model.joblib"
    monkeypatch.setenv("ISOLATION_FOREST_ENABLED", "true")
    monkeypatch.setenv("ISOLATION_FOREST_MODEL_PATH", str(model_file))

    mock_conn = MagicMock()
    with patch("dashboard.get_db_connection", return_value=mock_conn), patch(
        "dashboard.sql.get_latest_reading", return_value=None
    ):
        # Model not trained yet -> NOT_READY
        res_untrained = client.get("/api/detection/status")
        assert res_untrained.status_code == 200
        data_untrained = res_untrained.get_json()
        assert data_untrained["model"]["ready"] is False
        assert data_untrained["model"]["status"] == "NOT_READY"
        assert data_untrained["detectors"]["isolation_forest"]["status"] == "NOT_READY"

    # Train real model and save to model_file
    detector = IsolationForestDetector(
        min_training_samples=20,
        model_path=str(model_file),
    )
    rng = np.random.default_rng(42)
    assert detector.train(rng.normal(25.0, 3.0, 50).tolist(), save=True) is True

    latest = {
        "id": 1,
        "hostname": "sentinel-node",
        "cpu_percent": 25.0,
        "is_anomaly": False,
        "threshold_status": "NORMAL",
        "ml_status": "NORMAL",
        "hybrid_status": "NORMAL",
        "recorded_at": "2026-12-14 15:01:00",
    }
    with patch("dashboard.get_db_connection", return_value=mock_conn), patch(
        "dashboard.sql.get_latest_reading", return_value=latest
    ):
        res_ready = client.get("/api/detection/status")
        assert res_ready.status_code == 200
        data_ready = res_ready.get_json()
        assert data_ready["model"]["ready"] is True
        assert data_ready["model"]["status"] == "READY"
        assert data_ready["model"]["version"] == 1
        assert data_ready["model"]["sample_count"] == 50
        assert data_ready["detectors"]["isolation_forest"]["status"] == "NORMAL"


def test_api_database_status_connected_databases(client, monkeypatch):
    monkeypatch.setenv("ENABLE_MONGODB", "true")
    mock_conn = MagicMock()
    mock_conn.is_connected.return_value = True
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    latest = {"recorded_at": now_str}

    mock_mongo_client = MagicMock()
    mock_mongo_col = MagicMock()

    with patch("dashboard.get_db_connection", return_value=mock_conn), patch(
        "dashboard.sql.get_latest_reading", return_value=latest
    ), patch("dashboard.mongo.connect_mongo", return_value=(mock_mongo_client, mock_mongo_col)), patch(
        "dashboard.mongo.close_mongo"
    ):
        res = client.get("/api/database/status")
        assert res.status_code == 200
        data = res.get_json()
        assert data["mysql"]["status"] == "CONNECTED"
        assert data["mongodb"]["status"] == "CONNECTED"
        assert data["monitoring"]["status"] == "ACTIVE"


def test_api_database_status_mongodb_disabled(client, monkeypatch):
    monkeypatch.setenv("ENABLE_MONGODB", "false")
    mock_conn = MagicMock()
    mock_conn.is_connected.return_value = True

    with patch("dashboard.get_db_connection", return_value=mock_conn), patch(
        "dashboard.sql.get_latest_reading", return_value=None
    ):
        res = client.get("/api/database/status")
        assert res.status_code == 200
        data = res.get_json()
        assert data["mysql"]["status"] == "CONNECTED"
        assert data["mongodb"]["status"] == "DISABLED"
        assert data["mongodb"]["enabled"] is False
        assert data["monitoring"]["status"] == "IDLE"


def test_mysql_failure_handled_gracefully(client, monkeypatch):
    monkeypatch.setenv("ENABLE_MONGODB", "false")
    with patch("dashboard.get_db_connection", return_value=None):
        assert client.get("/api/metrics").status_code == 503
        assert client.get("/api/summary").status_code == 503
        assert client.get("/api/history").status_code == 503

        db_res = client.get("/api/database/status")
        assert db_res.status_code == 200
        db_data = db_res.get_json()
        assert db_data["mysql"]["status"] == "DISCONNECTED"
        assert db_data["monitoring"]["status"] == "UNAVAILABLE"

        health_res = client.get("/api/health")
        assert health_res.status_code == 503
        assert health_res.get_json()["status"] == "degraded"


def test_empty_history_and_metrics_handled_cleanly(client):
    mock_conn = MagicMock()
    with patch("dashboard.get_db_connection", return_value=mock_conn), patch(
        "dashboard.sql.get_history", return_value=[]
    ), patch("dashboard.sql.get_latest_reading", return_value=None):
        hist_res = client.get("/api/history")
        assert hist_res.status_code == 200
        assert hist_res.get_json() == []

        met_res = client.get("/api/metrics")
        assert met_res.status_code == 200
        met_data = met_res.get_json()
        assert met_data["recorded_at"] == "No records found"
        assert met_data["ml_status"] == "NOT_READY"


def test_invalid_api_requests_return_json_without_crashing(client):
    res_404 = client.get("/api/does-not-exist")
    assert res_404.status_code == 404
    assert res_404.get_json() == {"error": "Endpoint not found"}

    res_405 = client.post("/api/metrics")
    assert res_405.status_code == 405


def test_frontend_polling_handles_api_errors(client):
    res = client.get("/")
    html = res.get_data(as_text=True)
    assert "isPolling" in html
    assert "Promise.allSettled" in html
    assert "Unable to load telemetry history. Retrying in 5s..." in html
    assert "Warning: Some API requests failed" in html
