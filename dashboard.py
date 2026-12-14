import os
import atexit
import logging
import threading
from datetime import datetime, timezone
from flask import Flask, render_template, jsonify
from dotenv import load_dotenv

import sql
import mongo
from isolation_forest import IsolationForestDetector, STATUS_NOT_READY

# Load environment configuration
load_dotenv()

app = Flask(__name__)


# Prevent browsers from caching dynamic API telemetry responses
@app.after_request
def add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


# Maintain a persistent MySQL connection and thread lock for safe concurrent queries
_db_conn = None
_db_lock = threading.Lock()


def get_db_connection():
    """Retrieve an active MySQL connection or re-establish if disconnected."""
    global _db_conn
    try:
        if _db_conn is None or not _db_conn.is_connected():
            _db_conn = sql.connect_mysql()
    except Exception as e:
        logging.error("Failed to connect to MySQL from dashboard: %s", e)
        _db_conn = None
    return _db_conn


@atexit.register
def cleanup_db():
    """Close the database connection when the Flask process exits."""
    global _db_conn
    with _db_lock:
        if _db_conn is not None:
            sql.close_mysql(_db_conn)
            _db_conn = None


def _get_threshold_value() -> float:
    try:
        return float(os.getenv("CPU_THRESHOLD", "60"))
    except ValueError:
        return 60.0


def _get_cpu_interval() -> int:
    try:
        return int(os.getenv("CPU_INTERVAL", "5"))
    except ValueError:
        return 5


def _check_mongo_status() -> str:
    """Return DISABLED, CONNECTED, or DISCONNECTED without exposing credentials."""
    enabled = os.getenv("ENABLE_MONGODB", "false").strip().lower() in ("true", "1", "yes")
    if not enabled:
        return "DISABLED"
    client = None
    try:
        client, col = mongo.connect_mongo()
        if client is not None and col is not None:
            return "CONNECTED"
        return "DISCONNECTED"
    except Exception as exc:
        logging.warning("MongoDB status check failed: %s", exc)
        return "DISCONNECTED"
    finally:
        if client is not None:
            try:
                mongo.close_mongo(client)
            except Exception:
                pass


def _read_model_status() -> dict:
    """Read actual Isolation Forest configuration and persisted model metadata."""
    detector = IsolationForestDetector()
    if detector.enabled:
        detector.load_model()
    info = detector.get_model_info()
    return {
        "enabled": bool(info.get("enabled", False)),
        "ready": bool(info.get("ready", False)),
        "status": info.get("status", STATUS_NOT_READY),
        "version": info.get("version"),
        "trained_at": info.get("trained_at"),
        "sample_count": info.get("sample_count"),
        "contamination": detector.contamination,
        "n_estimators": detector.n_estimators,
        "min_training_samples": detector.min_training_samples,
        "retrain_interval": detector.retrain_interval,
    }


def _infer_monitoring_status(latest_reading: dict | None, mysql_connected: bool) -> str:
    """Infer collector service status from the freshness of the latest reading."""
    if not mysql_connected:
        return "UNAVAILABLE"
    if not latest_reading or not latest_reading.get("recorded_at"):
        return "IDLE"
    try:
        recorded_dt = datetime.strptime(latest_reading["recorded_at"], "%Y-%m-%d %H:%M:%S")
        now_utc_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        age_seconds = abs((now_utc_naive - recorded_dt).total_seconds())
        active_window = max(20, _get_cpu_interval() * 4)
        return "ACTIVE" if age_seconds <= active_window else "IDLE"
    except Exception:
        return "IDLE"


@app.route("/")
def index():
    """Render the CPU Sentinel dashboard page."""
    return render_template("index.html", threshold=_get_threshold_value())


@app.route("/api/metrics")
def api_metrics():
    """Return the latest CPU reading and all detector statuses."""
    global _db_conn
    with _db_lock:
        conn = get_db_connection()
        if conn is None:
            return jsonify({"error": "Database connection unavailable"}), 503

        try:
            reading = sql.get_latest_reading(conn)
        except Exception:
            _db_conn = None
            reading = None

    if reading is None:
        return jsonify({
            "hostname": "N/A",
            "cpu_percent": 0.0,
            "is_anomaly": False,
            "threshold_status": STATUS_NOT_READY,
            "ml_status": STATUS_NOT_READY,
            "hybrid_status": STATUS_NOT_READY,
            "recorded_at": "No records found",
            "threshold": _get_threshold_value(),
        }), 200

    # Preserve backward compatibility for legacy rows where threshold_status may be NULL
    if not reading.get("threshold_status"):
        reading["threshold_status"] = "ANOMALY" if reading.get("is_anomaly") else "NORMAL"
    if not reading.get("ml_status"):
        reading["ml_status"] = STATUS_NOT_READY
    if not reading.get("hybrid_status"):
        reading["hybrid_status"] = "WARNING" if reading.get("is_anomaly") else "NORMAL"
    reading["threshold"] = _get_threshold_value()

    return jsonify(reading), 200


@app.route("/api/summary")
def api_summary():
    """Return total readings, threshold anomalies, ML anomalies, and hybrid counts."""
    global _db_conn
    with _db_lock:
        conn = get_db_connection()
        if conn is None:
            return jsonify({"error": "Database connection unavailable"}), 503

        try:
            summary = sql.get_summary(conn)
        except Exception:
            _db_conn = None
            summary = sql._empty_summary()

    return jsonify(summary), 200


@app.route("/api/history")
def api_history():
    """Return recent CPU readings for the chart and history table."""
    global _db_conn
    with _db_lock:
        conn = get_db_connection()
        if conn is None:
            return jsonify({"error": "Database connection unavailable"}), 503

        try:
            history = sql.get_history(conn, limit=30)
        except Exception:
            _db_conn = None
            history = []

    return jsonify(history), 200


@app.route("/api/detection/status")
def api_detection_status():
    """Return actual Isolation Forest model metadata and latest detector comparison."""
    model_status = _read_model_status()
    latest = None

    with _db_lock:
        conn = get_db_connection()
        if conn is not None:
            try:
                latest = sql.get_latest_reading(conn)
            except Exception:
                latest = None

    threshold_status = STATUS_NOT_READY
    ml_status = model_status["status"] if not model_status["ready"] else STATUS_NOT_READY
    hybrid_status = STATUS_NOT_READY
    last_recorded_at = None

    if latest is not None:
        threshold_status = latest.get("threshold_status") or (
            "ANOMALY" if latest.get("is_anomaly") else "NORMAL"
        )
        ml_status = latest.get("ml_status") or STATUS_NOT_READY
        hybrid_status = latest.get("hybrid_status") or (
            "WARNING" if latest.get("is_anomaly") else "NORMAL"
        )
        last_recorded_at = latest.get("recorded_at")

    return jsonify({
        "threshold": _get_threshold_value(),
        "detectors": {
            "threshold": {
                "status": threshold_status,
                "recorded_at": last_recorded_at,
            },
            "isolation_forest": {
                "status": ml_status,
                "recorded_at": last_recorded_at,
            },
            "hybrid": {
                "status": hybrid_status,
                "recorded_at": last_recorded_at,
            },
        },
        "model": model_status,
    }), 200


@app.route("/api/database/status")
def api_database_status():
    """Return MySQL, MongoDB, and monitoring service connection states."""
    mysql_connected = False
    latest = None

    with _db_lock:
        conn = get_db_connection()
        if conn is not None:
            try:
                mysql_connected = bool(conn.is_connected())
                if mysql_connected:
                    latest = sql.get_latest_reading(conn)
            except Exception:
                mysql_connected = False

    mongo_status = _check_mongo_status()
    monitoring_status = _infer_monitoring_status(latest, mysql_connected)

    return jsonify({
        "mysql": {
            "status": "CONNECTED" if mysql_connected else "DISCONNECTED",
            "connected": mysql_connected,
        },
        "mongodb": {
            "status": mongo_status,
            "enabled": mongo_status != "DISABLED",
            "connected": mongo_status == "CONNECTED",
        },
        "monitoring": {
            "status": monitoring_status,
            "last_recorded_at": latest.get("recorded_at") if latest else None,
        },
    }), 200


@app.route("/api/health")
def api_health():
    """Return overall service health without exposing credentials or stack traces."""
    mysql_connected = False
    with _db_lock:
        conn = get_db_connection()
        if conn is not None:
            try:
                mysql_connected = bool(conn.is_connected())
            except Exception:
                mysql_connected = False

    mongo_status = _check_mongo_status()
    model_status = _read_model_status()
    overall = "ok" if mysql_connected else "degraded"
    http_code = 200 if mysql_connected else 503

    return jsonify({
        "status": overall,
        "mysql": "CONNECTED" if mysql_connected else "DISCONNECTED",
        "mongodb": mongo_status,
        "isolation_forest": model_status["status"],
    }), http_code


@app.errorhandler(404)
def handle_not_found(_error):
    return jsonify({"error": "Endpoint not found"}), 404


@app.errorhandler(500)
def handle_internal_error(_error):
    return jsonify({"error": "Internal server error"}), 500


if __name__ == "__main__":
    port = int(os.getenv("FLASK_PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=True)
