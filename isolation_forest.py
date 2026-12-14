import os
import time
import logging
from datetime import datetime, timezone

import joblib
import numpy as np
from dotenv import load_dotenv
from sklearn.ensemble import IsolationForest

load_dotenv()

STATUS_NORMAL = "NORMAL"
STATUS_ANOMALY = "ANOMALY"
STATUS_NOT_READY = "NOT_READY"

MODEL_SCHEMA_VERSION = 1


def _parse_bool(value: str, default: bool = True) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def _parse_contamination(value: str, default: float = 0.05):
    if value is None:
        return default
    raw = str(value).strip().lower()
    if raw == "auto":
        return "auto"
    try:
        parsed = float(raw)
        if 0.0 < parsed <= 0.5:
            return parsed
        logging.warning(
            "ISOLATION_FOREST_CONTAMINATION=%s out of range (0, 0.5]; using default %.2f",
            value,
            default,
        )
    except ValueError:
        logging.warning(
            "Invalid ISOLATION_FOREST_CONTAMINATION=%s; using default %.2f",
            value,
            default,
        )
    return default


def clean_training_data(readings) -> np.ndarray:
    """Validate and clean raw CPU readings into a (N, 1) float64 NumPy array.

    Drops None, booleans, non-numeric values, NaN, +/-inf, and values outside [0, 100].
    """
    if readings is None:
        return np.empty((0, 1), dtype=np.float64)

    valid_values = []
    for item in readings:
        if isinstance(item, bool) or item is None:
            continue
        try:
            val = float(item)
        except (TypeError, ValueError):
            continue
        if not np.isfinite(val):
            continue
        if 0.0 <= val <= 100.0:
            valid_values.append(val)

    if not valid_values:
        return np.empty((0, 1), dtype=np.float64)

    return np.array(valid_values, dtype=np.float64).reshape(-1, 1)


def validate_cpu_reading(cpu_percent):
    """Validate a single CPU reading. Returns float in [0, 100] or None if invalid."""
    if isinstance(cpu_percent, bool) or cpu_percent is None:
        return None
    try:
        val = float(cpu_percent)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(val) or not (0.0 <= val <= 100.0):
        return None
    return val


def fetch_clean_historical_readings(conn, limit: int = 5000) -> list[float]:
    """Fetch non-anomalous historical CPU readings (is_anomaly = 0) from MySQL."""
    if conn is None:
        return []

    cursor = None
    try:
        if hasattr(conn, "is_connected") and not conn.is_connected():
            conn.reconnect(attempts=3, delay=1)
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT cpu_percent
            FROM cpu_metrics
            WHERE is_anomaly = 0
            ORDER BY id DESC
            LIMIT %s
            """,
            (int(limit),),
        )
        rows = cursor.fetchall()
        readings = []
        for row in rows:
            val = row[0] if isinstance(row, (tuple, list)) else row.get("cpu_percent")
            if val is not None:
                readings.append(float(val))
        return readings
    except Exception as exc:
        logging.error("Failed to fetch historical CPU readings from MySQL: %s", exc)
        return []
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass


class IsolationForestDetector:
    """Unsupervised CPU anomaly detector using scikit-learn's IsolationForest."""

    def __init__(
        self,
        enabled: bool | None = None,
        contamination=None,
        n_estimators: int | None = None,
        min_training_samples: int | None = None,
        retrain_interval: int | None = None,
        model_path: str | None = None,
        random_state: int = 42,
    ):
        self.enabled = (
            _parse_bool(os.getenv("ISOLATION_FOREST_ENABLED", "true"), default=True)
            if enabled is None
            else bool(enabled)
        )
        self.contamination = (
            _parse_contamination(os.getenv("ISOLATION_FOREST_CONTAMINATION", "0.05"))
            if contamination is None
            else contamination
        )
        self.n_estimators = (
            int(os.getenv("ISOLATION_FOREST_ESTIMATORS", "100"))
            if n_estimators is None
            else int(n_estimators)
        )
        self.min_training_samples = (
            int(os.getenv("ISOLATION_FOREST_MIN_TRAINING_SAMPLES", "50"))
            if min_training_samples is None
            else int(min_training_samples)
        )
        self.retrain_interval = (
            int(os.getenv("ISOLATION_FOREST_RETRAIN_INTERVAL", "3600"))
            if retrain_interval is None
            else int(retrain_interval)
        )
        self.model_path = (
            os.getenv("ISOLATION_FOREST_MODEL_PATH", "models/isolation_forest.joblib")
            if model_path is None
            else model_path
        )
        self.random_state = random_state

        self.model: IsolationForest | None = None
        self.metadata: dict = {}
        self._load_attempted: bool = False

    def is_ready(self) -> bool:
        """Return True if Isolation Forest is enabled and a trained model is loaded."""
        return self.enabled and self.model is not None

    def load_model(self) -> bool:
        """Load a persisted Isolation Forest model and metadata from disk."""
        self._load_attempted = True
        if not self.enabled:
            return False

        if not self.model_path or not os.path.exists(self.model_path):
            logging.info("No persisted Isolation Forest model found at %s.", self.model_path)
            return False

        try:
            payload = joblib.load(self.model_path)
            if not isinstance(payload, dict):
                raise ValueError("Invalid model payload format (expected dict).")

            model = payload.get("model")
            metadata = payload.get("metadata", {})
            if not isinstance(model, IsolationForest) or not hasattr(model, "predict"):
                raise ValueError("Loaded object is not a valid IsolationForest model.")
            if not isinstance(metadata, dict):
                raise ValueError("Invalid model metadata format.")
            if metadata.get("schema_version") != MODEL_SCHEMA_VERSION:
                raise ValueError("Incompatible model schema version.")

            self.model = model
            self.metadata = metadata
            logging.info(
                "Loaded Isolation Forest model v%s from %s (samples=%s, trained_at=%s).",
                metadata.get("version", "?"),
                self.model_path,
                metadata.get("sample_count", "?"),
                metadata.get("trained_at", "unknown"),
            )
            return True
        except Exception as exc:
            logging.error("Failed to load Isolation Forest model from %s: %s", self.model_path, exc)
            self.model = None
            self.metadata = {}
            return False

    def save_model(self) -> bool:
        """Persist the current trained model and metadata to disk using joblib."""
        if self.model is None:
            return False

        try:
            parent_dir = os.path.dirname(self.model_path)
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            payload = {
                "model": self.model,
                "metadata": self.metadata,
            }
            joblib.dump(payload, self.model_path)
            logging.info("Saved Isolation Forest model to %s.", self.model_path)
            return True
        except Exception as exc:
            logging.error("Failed to save Isolation Forest model to %s: %s", self.model_path, exc)
            return False

    def needs_retraining(self, now: float | None = None) -> bool:
        """Determine whether the model is missing or past its configured retrain interval."""
        if not self.enabled:
            return False
        if self.model is None:
            return True
        if self.retrain_interval <= 0:
            return False

        current_time = time.time() if now is None else now
        trained_ts = self.metadata.get("trained_timestamp")
        if trained_ts is None:
            return True
        return (current_time - float(trained_ts)) >= self.retrain_interval

    def train(self, readings, save: bool = True) -> bool:
        """Train the Isolation Forest model on validated historical CPU readings."""
        if not self.enabled:
            logging.info("Isolation Forest is disabled; skipping training.")
            return False

        cleaned = clean_training_data(readings)
        sample_count = int(cleaned.shape[0])

        if sample_count < self.min_training_samples:
            logging.warning(
                "Insufficient valid historical samples for Isolation Forest training: %d/%d required.",
                sample_count,
                self.min_training_samples,
            )
            return False

        is_retrain = self.model is not None
        action_label = "retraining" if is_retrain else "training"
        logging.info(
            "Starting Isolation Forest %s with %d valid historical samples (n_estimators=%d, contamination=%s).",
            action_label,
            sample_count,
            self.n_estimators,
            self.contamination,
        )

        try:
            model = IsolationForest(
                n_estimators=self.n_estimators,
                contamination=self.contamination,
                random_state=self.random_state,
            )
            model.fit(cleaned)

            now_ts = time.time()
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            prev_version = int(self.metadata.get("version", 0)) if self.metadata else 0

            self.model = model
            self.metadata = {
                "schema_version": MODEL_SCHEMA_VERSION,
                "version": prev_version + 1,
                "trained_at": now_iso,
                "trained_timestamp": now_ts,
                "sample_count": sample_count,
                "n_estimators": self.n_estimators,
                "contamination": self.contamination,
                "random_state": self.random_state,
            }

            logging.info(
                "Completed Isolation Forest %s (version=%d, samples=%d).",
                action_label,
                self.metadata["version"],
                sample_count,
            )

            if save:
                self.save_model()
            return True
        except Exception as exc:
            logging.exception("Isolation Forest %s failed: %s", action_label, exc)
            return False

    def ensure_ready(self, conn=None, readings=None, history_limit: int = 5000) -> bool:
        """Load persisted model if available, and train/retrain only when required."""
        if not self.enabled:
            return False

        if not self._load_attempted and self.model is None:
            self.load_model()

        if self.needs_retraining():
            source_readings = (
                readings
                if readings is not None
                else fetch_clean_historical_readings(conn, limit=history_limit)
            )
            self.train(source_readings, save=True)

        return self.is_ready()

    def predict(self, cpu_percent) -> dict:
        """Predict whether a CPU reading is NORMAL, ANOMALY, or NOT_READY.

        Isolation Forest returns:
            1  -> NORMAL
            -1 -> ANOMALY
        """
        if not self.is_ready():
            return {
                "status": STATUS_NOT_READY,
                "raw_prediction": None,
                "score": None,
                "model_version": self.metadata.get("version") if self.metadata else None,
            }

        valid_val = validate_cpu_reading(cpu_percent)
        if valid_val is None:
            logging.warning("Invalid CPU reading passed to Isolation Forest: %r", cpu_percent)
            return {
                "status": STATUS_NOT_READY,
                "raw_prediction": None,
                "score": None,
                "model_version": self.metadata.get("version"),
            }

        try:
            features = np.array([[valid_val]], dtype=np.float64)
            raw_pred = int(self.model.predict(features)[0])
            score = float(self.model.decision_function(features)[0])
            status = STATUS_ANOMALY if raw_pred == -1 else STATUS_NORMAL

            if status == STATUS_ANOMALY:
                logging.info(
                    "Isolation Forest detected anomaly: CPU=%.2f%% (raw=%d, score=%.4f, v%s)",
                    valid_val,
                    raw_pred,
                    score,
                    self.metadata.get("version", "?"),
                )

            return {
                "status": status,
                "raw_prediction": raw_pred,
                "score": score,
                "model_version": self.metadata.get("version"),
            }
        except Exception as exc:
            logging.exception("Isolation Forest prediction failed: %s", exc)
            return {
                "status": STATUS_NOT_READY,
                "raw_prediction": None,
                "score": None,
                "model_version": self.metadata.get("version") if self.metadata else None,
            }

    def get_model_info(self) -> dict:
        """Return model readiness and metadata for logging, storage, or UI display."""
        return {
            "enabled": self.enabled,
            "ready": self.is_ready(),
            "status": "READY" if self.is_ready() else STATUS_NOT_READY,
            "model_path": self.model_path,
            "min_training_samples": self.min_training_samples,
            "retrain_interval": self.retrain_interval,
            **self.metadata,
        }
