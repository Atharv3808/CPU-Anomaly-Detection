import os
import time
import socket
import logging
from datetime import datetime, timezone

import psutil
from dotenv import load_dotenv

import sql
import mongo
from isolation_forest import IsolationForestDetector
from hybrid_detector import HybridDetector, STATUS_ANOMALY, STATUS_ERROR, STATUS_NORMAL

# Load environment variables
load_dotenv() 

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[  
        logging.StreamHandler(),
        logging.FileHandler("cpu_monitor.log"),
    ],
)

# Configuration settings
HOSTNAME = socket.gethostname()
INTERVAL = int(os.getenv("CPU_INTERVAL", "5"))
THRESHOLD = float(os.getenv("CPU_THRESHOLD", "60"))


def evaluate_reading(cpu_percent, threshold, ml_detector, hybrid_detector):
    """Run threshold and Isolation Forest detectors independently and combine via HybridDetector."""
    # Existing threshold-based detection (preserved unchanged)
    is_anomaly = cpu_percent >= threshold
    threshold_status = STATUS_ANOMALY if is_anomaly else STATUS_NORMAL

    # Independent Isolation Forest detection with graceful fallback
    try:
        ml_prediction = ml_detector.predict(cpu_percent)
        ml_status = ml_prediction.get("status", STATUS_ERROR)
    except Exception:
        logging.exception("Isolation Forest prediction raised an unexpected error; continuing with threshold detection.")
        ml_status = STATUS_ERROR

    hybrid_result = hybrid_detector.evaluate(threshold_status, ml_status)
    return is_anomaly, hybrid_result


def _extract_model_info(ml_detector):
    """Extract safe model metadata for event storage when the model is ready."""
    if ml_detector is None or not ml_detector.is_ready():
        return None
    info = ml_detector.get_model_info()
    keys = ("version", "trained_at", "sample_count", "contamination")
    metadata = {k: info[k] for k in keys if k in info and info[k] is not None}
    return metadata or None


def persist_reading(
    mysql_conn,
    mongo_col,
    hostname,
    cpu_percent,
    is_anomaly,
    timestamp,
    detection,
    ml_detector=None,
):
    """Persist detection results independently to MySQL and MongoDB."""
    mysql_ok = False
    mongo_ok = False

    if mysql_conn is not None:
        try:
            mysql_ok = sql.insert_reading(
                mysql_conn,
                hostname,
                cpu_percent,
                is_anomaly,
                timestamp,
                threshold_status=detection.get("threshold_status"),
                ml_status=detection.get("ml_status"),
                hybrid_status=detection.get("hybrid_status"),
            )
            if not mysql_ok:
                logging.error("MySQL write returned False; continuing monitoring.")
        except Exception:
            logging.exception("Unexpected error saving reading to MySQL; continuing monitoring.")

    if mongo_col is not None:
        try:
            model_info = _extract_model_info(ml_detector)
            mongo_ok = mongo.insert_reading(
                mongo_col,
                hostname,
                cpu_percent,
                is_anomaly,
                timestamp,
                threshold_status=detection.get("threshold_status"),
                ml_status=detection.get("ml_status"),
                hybrid_status=detection.get("hybrid_status"),
                model_info=model_info,
            )
            if not mongo_ok:
                logging.error("MongoDB write returned False; continuing monitoring.")
        except Exception:
            logging.exception("Unexpected error saving reading to MongoDB; continuing monitoring.")

    return {"mysql_saved": mysql_ok, "mongo_saved": mongo_ok}


def main():
    # Initialize database connections
    mysql_conn = sql.connect_mysql()
    mongo_client, mongo_col = mongo.connect_mongo()

    if mysql_conn is None and mongo_col is None:
        logging.error("Neither MySQL nor MongoDB is available. Exiting.")
        return

    # Initialize Isolation Forest and Hybrid Detector
    ml_detector = IsolationForestDetector()
    hybrid_detector = HybridDetector()
    last_ml_check_ts = 0.0
    ml_retry_cooldown = max(INTERVAL, 60)
    try:
        ml_detector.ensure_ready(conn=mysql_conn)
        last_ml_check_ts = time.monotonic()
    except Exception:
        logging.exception("Failed to initialize Isolation Forest; continuing with threshold detection.")

    logging.info(
        "CPU monitoring started (Threshold: %.1f%%, Interval: %ds). Press Ctrl+C to stop.",
        THRESHOLD,
        INTERVAL,
    )

    try:
        while True:
            # Measure CPU utilization over a 1-second window
            cpu_percent = psutil.cpu_percent(interval=1)
            timestamp = datetime.now(timezone.utc)

            # Periodically check if Isolation Forest needs initial training or retraining
            now_mono = time.monotonic()
            if ml_detector.is_ready():
                if ml_detector.needs_retraining():
                    try:
                        ml_detector.ensure_ready(conn=mysql_conn)
                    except Exception:
                        logging.exception("Isolation Forest retraining failed; continuing with existing model/threshold.")
            elif (now_mono - last_ml_check_ts) >= ml_retry_cooldown:
                last_ml_check_ts = now_mono
                try:
                    ml_detector.ensure_ready(conn=mysql_conn)
                except Exception:
                    logging.exception("Isolation Forest readiness check failed; continuing with threshold detection.")

            is_anomaly, detection = evaluate_reading(
                cpu_percent, THRESHOLD, ml_detector, hybrid_detector
            )

            # Save independently to MySQL and MongoDB
            persist_reading(
                mysql_conn,
                mongo_col,
                HOSTNAME,
                cpu_percent,
                is_anomaly,
                timestamp,
                detection,
                ml_detector=ml_detector,
            )

            logging.info(
                "Timestamp: %s | CPU: %.2f%% | Threshold: %s | IsolationForest: %s | Hybrid: %s",
                timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
                cpu_percent,
                detection["threshold_status"],
                detection["ml_status"],
                detection["hybrid_status"],
            )

            # Sleep for the remaining interval
            time.sleep(max(0, INTERVAL - 1))

    except KeyboardInterrupt:
        logging.info("Monitoring stopped by user")

    except Exception:
        logging.exception("Unexpected error occurred during monitoring")

    finally:
        # Clean up database connections
        sql.close_mysql(mysql_conn)
        mongo.close_mongo(mongo_client)
        logging.info("Cleaned up resources successfully.")


if __name__ == "__main__":
    main()
