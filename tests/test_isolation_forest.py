import time
from unittest.mock import MagicMock

import joblib
import numpy as np
import pytest

from isolation_forest import (
    STATUS_ANOMALY,
    STATUS_NORMAL,
    STATUS_NOT_READY,
    IsolationForestDetector,
    clean_training_data,
    fetch_clean_historical_readings,
)


def _normal_cpu_samples(n: int = 80) -> list[float]:
    """Generate deterministic normal CPU readings centered around ~25%."""
    rng = np.random.default_rng(42)
    return np.clip(rng.normal(loc=25.0, scale=4.0, size=n), 5.0, 45.0).tolist()


def test_clean_training_data_filters_invalid_values():
    raw = [
        10.5,
        20,
        "35.2",
        0.0,
        100.0,
        -0.1,
        100.1,
        float("nan"),
        float("inf"),
        float("-inf"),
        None,
        True,
        False,
        "invalid",
    ]
    cleaned = clean_training_data(raw)
    assert cleaned.shape == (5, 1)
    assert cleaned.ravel().tolist() == [10.5, 20.0, 35.2, 0.0, 100.0]


def test_not_ready_before_training(tmp_path):
    detector = IsolationForestDetector(
        min_training_samples=20,
        model_path=str(tmp_path / "model.joblib"),
    )
    assert detector.is_ready() is False
    result = detector.predict(25.0)
    assert result["status"] == STATUS_NOT_READY
    assert result["raw_prediction"] is None


def test_insufficient_historical_data_skips_training(tmp_path):
    detector = IsolationForestDetector(
        min_training_samples=50,
        model_path=str(tmp_path / "model.joblib"),
    )
    # Only 10 valid samples (plus invalid ones that get filtered out)
    samples = [20.0] * 10 + [float("nan"), -5.0, 150.0, None]
    trained = detector.train(samples)
    assert trained is False
    assert detector.is_ready() is False
    assert detector.predict(22.0)["status"] == STATUS_NOT_READY


def test_train_and_predict_normal_and_anomaly(tmp_path):
    model_file = tmp_path / "if_model.joblib"
    detector = IsolationForestDetector(
        contamination=0.05,
        n_estimators=100,
        min_training_samples=30,
        model_path=str(model_file),
        random_state=42,
    )
    trained = detector.train(_normal_cpu_samples(100))
    assert trained is True
    assert detector.is_ready() is True
    assert model_file.exists()

    normal_res = detector.predict(25.0)
    assert normal_res["status"] == STATUS_NORMAL
    assert normal_res["raw_prediction"] == 1
    assert normal_res["model_version"] == 1

    # Extreme outlier relative to ~25% training distribution
    anomaly_res = detector.predict(95.0)
    assert anomaly_res["status"] == STATUS_ANOMALY
    assert anomaly_res["raw_prediction"] == -1
    assert anomaly_res["model_version"] == 1


@pytest.mark.parametrize("bad_input", [None, float("nan"), float("inf"), -1.0, 105.0, "abc", True])
def test_predict_invalid_input_returns_not_ready(tmp_path, bad_input):
    detector = IsolationForestDetector(
        min_training_samples=20,
        model_path=str(tmp_path / "if_model.joblib"),
    )
    assert detector.train(_normal_cpu_samples(60)) is True

    res = detector.predict(bad_input)
    assert res["status"] == STATUS_NOT_READY
    assert res["raw_prediction"] is None


def test_model_save_and_load_persistence(tmp_path):
    model_file = tmp_path / "persisted.joblib"
    detector1 = IsolationForestDetector(
        contamination=0.05,
        n_estimators=100,
        min_training_samples=20,
        retrain_interval=3600,
        model_path=str(model_file),
    )
    assert detector1.train(_normal_cpu_samples(60), save=True) is True

    # New instance should load from disk without retraining
    detector2 = IsolationForestDetector(
        contamination=0.05,
        n_estimators=100,
        min_training_samples=20,
        retrain_interval=3600,
        model_path=str(model_file),
    )
    assert detector2.load_model() is True
    assert detector2.is_ready() is True
    assert detector2.metadata["version"] == 1
    assert detector2.needs_retraining() is False
    assert detector2.predict(25.0)["status"] == STATUS_NORMAL


def test_corrupted_and_incompatible_model_files(tmp_path):
    corrupt_file = tmp_path / "corrupt.joblib"
    corrupt_file.write_text("not a valid joblib file")

    detector = IsolationForestDetector(model_path=str(corrupt_file))
    assert detector.load_model() is False
    assert detector.is_ready() is False
    assert detector.predict(25.0)["status"] == STATUS_NOT_READY

    # Incompatible payload structure
    bad_payload_file = tmp_path / "bad_payload.joblib"
    joblib.dump({"model": "not_a_model", "metadata": {}}, bad_payload_file)
    detector2 = IsolationForestDetector(model_path=str(bad_payload_file))
    assert detector2.load_model() is False
    assert detector2.is_ready() is False


def test_retrain_interval_avoids_unnecessary_retraining(tmp_path):
    model_file = tmp_path / "retrain.joblib"
    detector = IsolationForestDetector(
        min_training_samples=20,
        retrain_interval=3600,
        model_path=str(model_file),
    )
    samples = _normal_cpu_samples(60)
    assert detector.ensure_ready(readings=samples) is True
    assert detector.metadata["version"] == 1

    # Immediate second call should NOT retrain
    assert detector.needs_retraining() is False
    assert detector.ensure_ready(readings=samples) is True
    assert detector.metadata["version"] == 1

    # Simulate elapsed time past retrain_interval
    detector.metadata["trained_timestamp"] = time.time() - 7200
    assert detector.needs_retraining() is True
    assert detector.ensure_ready(readings=samples) is True
    assert detector.metadata["version"] == 2


def test_prediction_error_handled_gracefully(tmp_path):
    detector = IsolationForestDetector(
        min_training_samples=20,
        model_path=str(tmp_path / "err.joblib"),
    )
    assert detector.train(_normal_cpu_samples(60)) is True

    detector.model.predict = MagicMock(side_effect=RuntimeError("Model failure"))
    res = detector.predict(25.0)
    assert res["status"] == STATUS_NOT_READY
    assert res["raw_prediction"] is None


def test_fetch_clean_historical_readings_uses_non_anomalous_rows():
    mock_conn = MagicMock()
    mock_conn.is_connected.return_value = True
    mock_cursor = MagicMock()
    mock_cursor.fetchall.return_value = [(20.5,), (25.0,), (30.1,)]
    mock_conn.cursor.return_value = mock_cursor

    readings = fetch_clean_historical_readings(mock_conn, limit=100)
    assert readings == [20.5, 25.0, 30.1]
    sql_executed = mock_cursor.execute.call_args[0][0]
    assert "is_anomaly = 0" in sql_executed
    mock_cursor.close.assert_called_once()


def test_fetch_clean_historical_readings_handles_db_error():
    mock_conn = MagicMock()
    mock_conn.is_connected.side_effect = RuntimeError("DB down")

    readings = fetch_clean_historical_readings(mock_conn)
    assert readings == []


def test_disabled_detector_returns_not_ready(tmp_path):
    detector = IsolationForestDetector(
        enabled=False,
        min_training_samples=10,
        model_path=str(tmp_path / "disabled.joblib"),
    )
    assert detector.train(_normal_cpu_samples(30)) is False
    assert detector.ensure_ready(readings=_normal_cpu_samples(30)) is False
    assert detector.predict(25.0)["status"] == STATUS_NOT_READY
