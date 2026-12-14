import logging

STATUS_NORMAL = "NORMAL"
STATUS_ANOMALY = "ANOMALY"
STATUS_WARNING = "WARNING"
STATUS_CRITICAL = "CRITICAL"
STATUS_NOT_READY = "NOT_READY"
STATUS_ERROR = "ERROR"
STATUS_UNKNOWN = "UNKNOWN"

VALID_THRESHOLD_STATUSES = {STATUS_NORMAL, STATUS_ANOMALY}
VALID_ML_STATUSES = {STATUS_NORMAL, STATUS_ANOMALY, STATUS_NOT_READY, STATUS_ERROR}

DEFAULT_DECISION_MATRIX = {
    (STATUS_NORMAL, STATUS_NORMAL): STATUS_NORMAL,
    (STATUS_ANOMALY, STATUS_NORMAL): STATUS_WARNING,
    (STATUS_NORMAL, STATUS_ANOMALY): STATUS_WARNING,
    (STATUS_ANOMALY, STATUS_ANOMALY): STATUS_CRITICAL,
    (STATUS_NORMAL, STATUS_NOT_READY): STATUS_NORMAL,
    (STATUS_ANOMALY, STATUS_NOT_READY): STATUS_WARNING,
    (STATUS_NORMAL, STATUS_ERROR): STATUS_NORMAL,
    (STATUS_ANOMALY, STATUS_ERROR): STATUS_WARNING,
}


def _normalize_status(status) -> str:
    """Normalize a detector status string, returning UNKNOWN for missing/invalid values."""
    if not isinstance(status, str):
        return STATUS_UNKNOWN
    cleaned = status.strip().upper()
    return cleaned if cleaned else STATUS_UNKNOWN


class HybridDetector:
    """Combines threshold and Isolation Forest detector outputs into a hybrid status."""

    def __init__(self, decision_matrix: dict[tuple[str, str], str] | None = None):
        self.decision_matrix = (
            dict(DEFAULT_DECISION_MATRIX)
            if decision_matrix is None
            else dict(decision_matrix)
        )

    def evaluate(self, threshold_status, ml_status) -> dict[str, str]:
        """Evaluate threshold and ML statuses and return all three statuses.

        Preserves the original ML status (including NOT_READY and ERROR) and
        applies explicit fallback rules when ML is unavailable or unknown.
        """
        norm_threshold = _normalize_status(threshold_status)
        norm_ml = _normalize_status(ml_status)

        if norm_threshold not in VALID_THRESHOLD_STATUSES:
            logging.warning("Unknown threshold detector status received: %r", threshold_status)
        if norm_ml not in VALID_ML_STATUSES:
            logging.warning("Unknown Isolation Forest status received: %r", ml_status)

        key = (norm_threshold, norm_ml)
        if key in self.decision_matrix:
            hybrid_status = self.decision_matrix[key]
        elif norm_threshold == STATUS_ANOMALY or norm_ml == STATUS_ANOMALY:
            # Explicit safe fallback if one detector is ANOMALY and the other is unknown
            hybrid_status = STATUS_WARNING
        elif norm_threshold == STATUS_NORMAL and norm_ml not in VALID_ML_STATUSES:
            hybrid_status = STATUS_NORMAL
        else:
            hybrid_status = STATUS_UNKNOWN

        return {
            "threshold_status": norm_threshold,
            "ml_status": norm_ml,
            "hybrid_status": hybrid_status,
        }
