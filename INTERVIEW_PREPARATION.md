# 🎤 CPU Sentinel — Technical Interview Preparation Guide

This guide provides concise, technically accurate answers based on the actual **CPU Sentinel** implementation.

---

## 1. Explain the Project in 60 Seconds

> "CPU Sentinel is a real-time CPU monitoring and anomaly detection system built with Python, Flask, scikit-learn, MySQL, and optional MongoDB. A background collector samples CPU usage every few seconds using `psutil` and runs two independent detectors: a static threshold check and an unsupervised `IsolationForest` model trained on clean historical CPU readings. A Hybrid Decision Engine combines both outputs into `NORMAL`, `WARNING`, or `CRITICAL`—falling back safely to threshold-only detection if the ML model isn't ready yet. Results are stored independently in MySQL and MongoDB, and a Flask + Chart.js dashboard polls the REST APIs every 5 seconds to display live metrics, detector comparisons, model metadata, and database health."

---

## 2. Explain the Project Architecture

The system has four decoupled layers:
1. **Collection (`main.py`)**: Uses `psutil.cpu_percent(interval=1)` in a loop, runs both detectors, and logs all results.
2. **Detection (`isolation_forest.py`, `hybrid_detector.py`)**: Threshold detection (`cpu >= CPU_THRESHOLD`) and `IsolationForest` run independently and feed `HybridDetector`.
3. **Storage (`sql.py`, `mongo.py`)**: MySQL stores structured time-series rows (`cpu_metrics`), and MongoDB optionally stores rich event documents with `model_info`. Each database is written to independently so a failure in one doesn't stop the other.
4. **Presentation (`dashboard.py`, `templates/index.html`, `static/style.css`)**: Flask exposes read-only JSON endpoints (`/api/metrics`, `/api/summary`, `/api/history`, `/api/detection/status`, `/api/database/status`, `/api/health`) consumed by a vanilla JS + Chart.js UI polling every 5 seconds.

---

## 3. Why Isolation Forest?

- **Unsupervised:** We don't need manually labeled anomaly datasets to train it.
- **Lightweight & Fast:** Fits quickly on historical CPU data and predicts in sub-millisecond time during monitoring.
- **Data-driven:** Adapts to what "normal" looks like for a specific machine rather than relying solely on a hardcoded percentage.

---

## 4. How Does Isolation Forest Work?

Isolation Forest builds an ensemble of random decision trees (`n_estimators=100`). For each tree, it randomly picks a feature and a split value between the min and max.
- **Normal points** sit in dense regions and take many splits to isolate (longer average path length).
- **Anomalies** sit far from dense regions and get isolated near the root of the tree (shorter average path length).
- `predict()` returns **`1` for Normal** and **`-1` for Anomaly**.

---

## 5. Why Combine Threshold and ML Detection?

- **Threshold detection** guarantees immediate protection from day one (no cold-start delay) and catches obvious hard limits (e.g., `>= 80%`).
- **Isolation Forest** catches unusual shifts *below* the static threshold (e.g., a machine that normally idles at `15%` suddenly jumping to `55%`).
- **Hybrid Engine** reduces noise by distinguishing single-detector alerts (`WARNING`) from high-confidence events where both agree (`CRITICAL`).

---

## 6. How Do You Handle False Positives?

1. **Tiered severity (`WARNING` vs `CRITICAL`)**: A single detector firing produces `WARNING`, while both firing produces `CRITICAL`.
2. **Clean training data**: `IsolationForest` only trains on rows where `is_anomaly = 0` and removes `NaN`, `±inf`, and out-of-range (`< 0` or `> 100`) values.
3. **Configurable `contamination`**: Tuning `ISOLATION_FOREST_CONTAMINATION` (default `0.05`) controls how sensitive the model is to outliers.

---

## 7. How Is Historical Data Used?

- `fetch_clean_historical_readings()` queries `SELECT cpu_percent FROM cpu_metrics WHERE is_anomaly = 0 ORDER BY id DESC LIMIT %s`.
- Until at least `ISOLATION_FOREST_MIN_TRAINING_SAMPLES` (default `50`) valid samples exist, the model stays in `NOT_READY`.
- Once trained, the model and metadata are persisted via `joblib` so restarts don't retrain unnecessarily; retraining only happens after `ISOLATION_FOREST_RETRAIN_INTERVAL` seconds.

---

## 8. How Do MySQL and MongoDB Differ in This Project?

- **MySQL (`sql.py`)** is the primary relational store: it powers the dashboard's `/api/metrics`, `/api/summary`, and `/api/history` queries and provides historical training data for Isolation Forest.
- **MongoDB (`mongo.py`)** is an optional (`ENABLE_MONGODB`) document store for detailed event records, including nested `model_info` metadata (`version`, `trained_at`, `sample_count`, `contamination`) that fits naturally in JSON/BSON documents.

---

## 9. How Does the Flask Dashboard Receive Updates?

The frontend (`templates/index.html`) uses vanilla JavaScript `fetch()` on a 5-second `setInterval` to call `/api/metrics`, `/api/summary`, `/api/history`, `/api/detection/status`, and `/api/database/status` in parallel via `Promise.allSettled`. An `isPolling` flag prevents overlapping requests, and `lastHistorySignature` prevents redundant Chart.js redraws when no new readings have arrived.

---

## 10. What Happens When a Database Is Unavailable?

- **One database down:** `persist_reading()` in `main.py` wraps MySQL and MongoDB writes independently. If MySQL fails, MongoDB still writes (and vice versa), and the error is logged.
- **Both databases down at startup:** `main.py` logs the connection errors and exits cleanly.
- **MySQL down while dashboard is running:** `/api/metrics`, `/api/summary`, `/api/history`, and `/api/health` return HTTP `503` JSON without exposing credentials or stack traces, and `/api/database/status` reports `DISCONNECTED`.

---

## 11. What Are the Limitations?

- Isolation Forest currently uses a single feature (`cpu_percent`) rather than multivariate system metrics.
- The Flask dashboard reads only from MySQL; if MySQL is down, the dashboard cannot fall back to MongoDB.
- `dashboard.py` runs Flask's built-in development server (`debug=True`) with a single shared lock-guarded MySQL connection.

---

## 12. What Improvements Would You Make in Production?

- Add multivariate features (memory, disk I/O, load average, time-of-day) to Isolation Forest.
- Use a MySQL connection pool and run Flask behind `gunicorn` with `debug=False`.
- Add alert notifications (Slack, PagerDuty, email) for `CRITICAL` hybrid events.
- Add log rotation (`RotatingFileHandler`) and systemd/process supervision for `main.py` and `dashboard.py`.
