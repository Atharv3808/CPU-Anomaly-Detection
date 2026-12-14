from unittest.mock import MagicMock

import numpy as np
import pytest

from hybrid_detector import (
    STATUS_ANOMALY,
    STATUS_CRITICAL,
    STATUS_ERROR,
    STATUS_NORMAL,
    STATUS_NOT_READY,
    STATUS_UNKNOWN,
    STATUS_WARNING,
    HybridDetector,
)
from isolation_forest import IsolationForestDetector
from main import evaluate_reading


@pytest.mark.parametrize(
    "threshold_status,ml_status,expected_hybrid",
    [
        (STATUS_NORMAL, STATUS_NORMAL, STATUS_NORMAL),
        (STATUS_ANOMALY, STATUS_NORMAL, STATUS_WARNING),
        (STATUS_NORMAL, STATUS_ANOMALY, STATUS_WARNING),
        (STATUS_ANOMALY, STATUS_ANOMALY, STATUS_CRITICAL),
        (STATUS_NORMAL, STATUS_NOT_READY, STATUS_NORMAL),
        (STATUS_ANOMALY, STATUS_NOT_READY, STATUS_WARNING),
        (STATUS_NORMAL, STATUS_ERROR, STATUS_NORMAL),
        (STATUS_ANOMALY, STATUS_ERROR, STATUS_WARNING),
    ],
)
def test_hybrid_decision_matrix(threshold_status, ml_status, expected_hybrid):
    detector = HybridDetector()
    result = detector.evaluate(threshold_status, ml_status)

    assert result == {
        "threshold_status": threshold_status,
        "ml_status": ml_status,
        "hybrid_status": expected_hybrid,
    }


def test_unknown_status_handling():
    detector = HybridDetector()

    res1 = detector.evaluate(STATUS_NORMAL, "SOMETHING_WEIRD")
    assert res1["threshold_status"] == STATUS_NORMAL
    assert res1["ml_status"] == "SOMETHING_WEIRD"
    assert res1["hybrid_status"] == STATUS_NORMAL

    res2 = detector.evaluate("BAD_THRESHOLD", STATUS_ANOMALY)
    assert res2["threshold_status"] == "BAD_THRESHOLD"
    assert res2["ml_status"] == STATUS_ANOMALY
    assert res2["hybrid_status"] == STATUS_WARNING

    res3 = detector.evaluate("BAD_T", "BAD_ML")
    assert res3["hybrid_status"] == STATUS_UNKNOWN


def test_missing_detector_output_handling():
    detector = HybridDetector()

    res_missing_ml = detector.evaluate(STATUS_ANOMALY, None)
    assert res_missing_ml["threshold_status"] == STATUS_ANOMALY
    assert res_missing_ml["ml_status"] == STATUS_UNKNOWN
    assert res_missing_ml["hybrid_status"] == STATUS_WARNING

    res_both_missing = detector.evaluate(None, "")
    assert res_both_missing["threshold_status"] == STATUS_UNKNOWN
    assert res_both_missing["ml_status"] == STATUS_UNKNOWN
    assert res_both_missing["hybrid_status"] == STATUS_UNKNOWN


def test_threshold_fallback_when_isolation_forest_raises_exception():
    mock_ml = MagicMock()
    mock_ml.predict.side_effect = RuntimeError("Unexpected ML failure")
    hybrid = HybridDetector()

    is_anomaly_high, res_high = evaluate_reading(75.0, 60.0, mock_ml, hybrid)
    assert is_anomaly_high is True
    assert res_high == {
        "threshold_status": STATUS_ANOMALY,
        "ml_status": STATUS_ERROR,
        "hybrid_status": STATUS_WARNING,
    }

    is_anomaly_low, res_low = evaluate_reading(25.0, 60.0, mock_ml, hybrid)
    assert is_anomaly_low is False
    assert res_low == {
        "threshold_status": STATUS_NORMAL,
        "ml_status": STATUS_ERROR,
        "hybrid_status": STATUS_NORMAL,
    }


def test_original_threshold_behavior_preserved_with_untrained_and_trained_ml(tmp_path):
    hybrid = HybridDetector()
    ml = IsolationForestDetector(
        contamination=0.05,
        n_estimators=100,
        min_training_samples=30,
        model_path=str(tmp_path / "if.joblib"),
    )

    # Untrained ML: threshold still governs is_anomaly, ML stays NOT_READY
    is_anom, res = evaluate_reading(60.0, 60.0, ml, hybrid)
    assert is_anom is True
    assert res == {
        "threshold_status": STATUS_ANOMALY,
        "ml_status": STATUS_NOT_READY,
        "hybrid_status": STATUS_WARNING,
    }

    is_anom_below, res_below = evaluate_reading(59.9, 60.0, ml, hybrid)
    assert is_anom_below is False
    assert res_below == {
        "threshold_status": STATUS_NORMAL,
        "ml_status": STATUS_NOT_READY,
        "hybrid_status": STATUS_NORMAL,
    }

    # Train ML on ~25% normal samples, then test CRITICAL (both anomaly) and NORMAL (both normal)
    rng = np.random.default_rng(42)
    samples = np.clip(rng.normal(25.0, 4.0, 80), 5.0, 45.0).tolist()
    assert ml.train(samples) is True

    is_anom_crit, res_crit = evaluate_reading(95.0, 60.0, ml, hybrid)
    assert is_anom_crit is True
    assert res_crit == {
        "threshold_status": STATUS_ANOMALY,
        "ml_status": STATUS_ANOMALY,
        "hybrid_status": STATUS_CRITICAL,
    }

    is_anom_norm, res_norm = evaluate_reading(25.0, 60.0, ml, hybrid)
    assert is_anom_norm is False
    assert res_norm == {
        "threshold_status": STATUS_NORMAL,
        "ml_status": STATUS_NORMAL,
        "hybrid_status": STATUS_NORMAL,
    }
