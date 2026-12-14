# ⚡ CPU Sentinel — Hybrid CPU Anomaly Detection & Telemetry System

**CPU Sentinel** is a Python-based infrastructure monitoring and anomaly detection platform that combines **rule-based threshold detection** with **unsupervised machine learning (`IsolationForest`)** through a **Hybrid Decision Engine**. It collects live CPU telemetry, persists structured history to **MySQL** and optional anomaly event documents to **MongoDB**, and visualizes system health in real time via a **Flask + Chart.js** web dashboard.

---

## 📑 Table of Contents

- [Problem Statement](#-problem-statement)
- [Key Features](#-key-features)
- [Technologies Used](#-technologies-used)
- [System Architecture](#-system-architecture)
- [Project Folder Structure](#-project-folder-structure)
- [Installation Instructions](#-installation-instructions)
- [Environment Configuration (.env)](#-environment-configuration-env)
- [Database Setup (MySQL & MongoDB)](#-database-setup-mysql--mongodb)
- [Running the Application](#-running-the-application)
- [Flask REST API Documentation](#-flask-rest-api-documentation)
- [Isolation Forest ML Detection](#-isolation-forest-ml-detection)
- [Hybrid Anomaly Detection Logic](#-hybrid-anomaly-detection-logic)
- [Database Schema](#-database-schema)
- [Testing Instructions](#-testing-instructions)
- [Screenshots](#-screenshots)
- [Known Limitations](#-known-limitations)
- [Future Improvements](#-future-improvements)

---

## 🎯 Problem Statement

Static CPU threshold alerts (e.g., alerting only when `CPU >= 60%`) are easy to configure but have two common gaps:
1. **Missed contextual anomalies:** A server that normally runs at `15–25%` CPU jumping to `55%` is unusual for that workload, yet stays below a `60%` static threshold.
2. **Cold-start & interpretability:** Pure ML models cannot make reliable predictions until enough clean historical data is collected.

**CPU Sentinel** solves both by running **Threshold Detection** and **Isolation Forest** independently and combining them in a **Hybrid Decision Engine**, with automatic fallback to threshold monitoring whenever the ML model is `NOT_READY` or encounters an error.

---

## ✨ Key Features

- **Real-Time Telemetry Collection:** Continuous CPU sampling via `psutil` (`main.py`).
- **Dual Independent Detectors:**
  - **Threshold Detector:** Deterministic rule (`cpu_percent >= CPU_THRESHOLD`) preserving backward-compatible `is_anomaly` behavior.
  - **Isolation Forest (`scikit-learn`):** Unsupervised ML trained on clean historical MySQL readings (`is_anomaly = 0`), persisted with `joblib`, and retrained on a configurable interval.
- **Hybrid Decision Engine:** Classifies every reading as `NORMAL`, `WARNING`, or `CRITICAL` while preserving raw detector states (`NOT_READY`, `ERROR`).
- **Resilient Dual-Database Storage:**
  - **MySQL:** Primary relational store with safe, non-destructive `ALTER TABLE` schema migration.
  - **MongoDB (Optional):** Document store for detailed telemetry and ML model metadata events.
  - Independent write error handling: failure in one database never blocks the other or crashes the collector.
- **Live Web Dashboard:** Responsive HTML/CSS/Vanilla JS + Chart.js UI polling every 5 seconds without page reloads or overlapping requests.

---

## 🛠️ Technologies Used

- **Language:** Python 3.12
- **Telemetry:** `psutil`
- **Machine Learning:** `scikit-learn` (`IsolationForest`), `numpy`, `joblib`
- **Databases:** MySQL (`mysql-connector-python`), MongoDB (`pymongo`)
- **Web Backend & Frontend:** Flask, HTML5, CSS3, Vanilla JavaScript, Chart.js
- **Configuration & Testing:** `python-dotenv`, `pytest`

---

## 🏛️ System Architecture

```mermaid
flowchart LR
    subgraph Host["Host Machine"]
        PSUTIL["psutil CPU Collector"]
    end

    subgraph Collector["Collector Service (main.py)"]
        THRESH["Threshold Detector\n(cpu >= CPU_THRESHOLD)"]
        IF["Isolation Forest\n(isolation_forest.py)"]
        HYBRID["Hybrid Decision Engine\n(hybrid_detector.py)"]
    end

    subgraph Storage["Independent Storage"]
        MYSQL[("MySQL\ncpu_metrics")]
        MONGO[("MongoDB (Optional)\ncpu_metrics")]
    end

    subgraph Web["Dashboard Service (dashboard.py)"]
        API["Flask REST API\n/api/metrics, /api/summary,\n/api/history, /api/detection/status,\n/api/database/status, /api/health"]
        UI["CPU Sentinel UI\n(Chart.js + 5s Polling)"]
    end

    PSUTIL --> THRESH
    PSUTIL --> IF
    MYSQL -->|Clean History\nis_anomaly = 0| IF
    THRESH --> HYBRID
    IF --> HYBRID
    HYBRID --> MYSQL
    HYBRID -.->|Optional| MONGO
    MYSQL --> API
    IF -.->|Persisted Model Metadata| API
    API --> UI
```

---

## 📂 Project Folder Structure

```text
CPU Anomaly Detection/
├── .env                        # Local environment secrets (git-ignored)
├── .env.example                # Template configuration file
├── .gitignore                  # Excludes venv, .env, logs, models, caches
├── INTERVIEW_PREPARATION.md    # Technical interview Q&A guide
├── README.md                   # Project documentation
├── dashboard.py                # Flask web server & REST API endpoints
├── hybrid_detector.py          # Hybrid decision matrix engine
├── isolation_forest.py         # Isolation Forest training, persistence & prediction
├── main.py                     # CPU monitoring & detection daemon
├── mongo.py                    # Optional MongoDB event persistence
├── requirements.txt            # Python dependencies
├── sql.py                      # MySQL connection, migration & queries
├── static/
│   └── style.css               # Dashboard styling
├── templates/
│   └── index.html              # CPU Sentinel live dashboard UI
└── tests/
    ├── test_dashboard_api.py
    ├── test_database_integration.py
    ├── test_end_to_end.py
    ├── test_hybrid_detector.py
    └── test_isolation_forest.py
```

---

## 🚀 Installation Instructions

### 1. Clone the Repository
```bash
git clone https://github.com/Atharv3808/CPU-Anomaly-Detection.git
cd "CPU Anomaly Detection"
```

### 2. Create and Activate a Virtual Environment
```bash
# macOS / Linux
python3 -m venv venv
source venv/bin/activate

# Windows
python -m venv venv
venv\Scripts\activate
```

### 3. Install Dependencies
```bash
pip install -r requirements.txt
```

---

## ⚙️ Environment Configuration (`.env`)

Copy the example file and update values for your local environment:
```bash
cp .env.example .env
```

Key settings in [.env.example](.env.example):

```ini
# MySQL Configuration
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=
MYSQL_DATABASE=cpu_monitor

# MongoDB Configuration (Optional)
MONGO_URI=mongodb://localhost:27017
MONGO_DATABASE=cpu_monitor
MONGO_COLLECTION=cpu_metrics
ENABLE_MONGODB=false

# Telemetry & Threshold Settings
CPU_INTERVAL=5
CPU_THRESHOLD=80

# Isolation Forest ML Settings
ISOLATION_FOREST_ENABLED=true
ISOLATION_FOREST_CONTAMINATION=0.05
ISOLATION_FOREST_ESTIMATORS=100
ISOLATION_FOREST_MIN_TRAINING_SAMPLES=50
ISOLATION_FOREST_RETRAIN_INTERVAL=3600
ISOLATION_FOREST_MODEL_PATH=models/isolation_forest.joblib

# Dashboard Server
FLASK_PORT=5000
```

---

## 🗄️ Database Setup (MySQL & MongoDB)

### MySQL Setup
Ensure MySQL is running and create the database (the `cpu_metrics` table and columns are created/migrated automatically by [sql.py](sql.py)):
```sql
CREATE DATABASE IF NOT EXISTS cpu_monitor;
```

### MongoDB Setup (Optional)
If you want to store detailed event documents in MongoDB:
1. Start your local MongoDB service (`brew services start mongodb-community` on macOS or `sudo systemctl start mongod` on Linux).
2. Set `ENABLE_MONGODB=true` in `.env`.

---

## 💻 Running the Application

Run the collector and dashboard in two separate terminals (with `venv` activated):

### Terminal 1 — Start the CPU Collector
```bash
python main.py
```

### Terminal 2 — Start the Flask Dashboard
```bash
python dashboard.py
```

### Access the Dashboard
Open your browser and visit:
```text
http://127.0.0.1:5000
```

---

## 📡 Flask REST API Documentation

The Flask backend serves the UI and exposes read-only JSON endpoints (it never starts a second monitoring loop or retrains the ML model on HTTP requests):

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | Renders the CPU Sentinel dashboard UI |
| `GET` | `/api/metrics` | Latest CPU reading with `threshold_status`, `ml_status`, `hybrid_status`, and `threshold` |
| `GET` | `/api/summary` | Aggregated counts (`total`, `normal`, `anomalies`, `threshold_anomalies`, `ml_anomalies`, `hybrid_warnings`, `hybrid_critical`) |
| `GET` | `/api/history` | Recent 30 readings including all three detector statuses |
| `GET` | `/api/detection/status` | Detector comparison timestamps and persisted Isolation Forest model metadata (`READY` / `NOT_READY`) |
| `GET` | `/api/database/status` | MySQL (`CONNECTED`/`DISCONNECTED`), MongoDB (`CONNECTED`/`DISABLED`/`DISCONNECTED`), and collector status (`ACTIVE`/`IDLE`/`UNAVAILABLE`) |
| `GET` | `/api/health` | Overall health check (`200` when MySQL is connected, `503` when degraded) |

### Sample API Responses

**`GET /api/metrics`**
```json
{
  "id": 42,
  "hostname": "MacBook.local",
  "cpu_percent": 74.2,
  "is_anomaly": true,
  "threshold_status": "ANOMALY",
  "ml_status": "NORMAL",
  "hybrid_status": "WARNING",
  "threshold": 60.0,
  "recorded_at": "2026-12-14 15:05:00"
}
```

**`GET /api/detection/status`**
```json
{
  "threshold": 60.0,
  "detectors": {
    "threshold": { "status": "NORMAL", "recorded_at": "2026-12-14 15:05:00" },
    "isolation_forest": { "status": "NOT_READY", "recorded_at": "2026-12-14 15:05:00" },
    "hybrid": { "status": "NORMAL", "recorded_at": "2026-12-14 15:05:00" }
  },
  "model": {
    "enabled": true,
    "ready": false,
    "status": "NOT_READY",
    "version": null,
    "trained_at": null,
    "sample_count": null,
    "contamination": 0.05,
    "n_estimators": 100
  }
}
```

---

## 🤖 Isolation Forest ML Detection

**Isolation Forest** (`sklearn.ensemble.IsolationForest`) is an unsupervised anomaly detection algorithm that isolates observations by randomly selecting a feature and split value. Anomalies are easier to isolate and therefore require fewer splits (shorter tree path length).

- **Training Data:** Fetched from MySQL using only clean historical rows (`WHERE is_anomaly = 0`). Values are cleaned with NumPy (`NaN`, `±inf`, and values outside `0–100` are removed).
- **Cold Start (`NOT_READY`):** Until `ISOLATION_FOREST_MIN_TRAINING_SAMPLES` valid rows exist, the ML detector reports `NOT_READY` (never falsely reporting `NORMAL`).
- **Prediction Output:**
  - `1` → `NORMAL`
  - `-1` → `ANOMALY`
- **`contamination` Parameter:** The expected proportion of outliers in the training dataset (default `0.05`, i.e., ~5%).
- **Persistence & Retraining:** Trained models and metadata (`version`, `trained_at`, `sample_count`, `contamination`, `n_estimators`) are saved/loaded via `joblib` (`models/isolation_forest.joblib`) so restarts do not force retraining. Retraining occurs only after `ISOLATION_FOREST_RETRAIN_INTERVAL` seconds.

---

## 🔀 Hybrid Anomaly Detection Logic

[hybrid_detector.py](hybrid_detector.py) combines both independent detectors using an explicit decision matrix:

| Threshold Detector | Isolation Forest | Hybrid Final Status |
| :--- | :--- | :--- |
| `NORMAL` | `NORMAL` | `NORMAL` |
| `ANOMALY` | `NORMAL` | `WARNING` |
| `NORMAL` | `ANOMALY` | `WARNING` |
| `ANOMALY` | `ANOMALY` | `CRITICAL` |
| `NORMAL` | `NOT_READY` / `ERROR` | `NORMAL` |
| `ANOMALY` | `NOT_READY` / `ERROR` | `WARNING` |

Original detector outputs are always preserved separately in logs, databases, and the dashboard.

---

## 🗄️ Database Schema

### MySQL (`cpu_metrics`)
Automatically initialized and safely migrated via `SHOW COLUMNS` + `ALTER TABLE` without modifying existing records:
```sql
CREATE TABLE IF NOT EXISTS cpu_metrics (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    hostname VARCHAR(255) NOT NULL,
    cpu_percent DECIMAL(5,2) NOT NULL,
    is_anomaly TINYINT(1) DEFAULT 0,
    threshold_status VARCHAR(20) DEFAULT NULL,
    ml_status VARCHAR(20) DEFAULT NULL,
    hybrid_status VARCHAR(20) DEFAULT NULL,
    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

### MongoDB Document Structure (`ENABLE_MONGODB=true`)
```json
{
  "_id": { "$oid": "67162981fa12cb489e21890a" },
  "hostname": "MacBook.local",
  "cpu_percent": 85.5,
  "is_anomaly": true,
  "threshold_status": "ANOMALY",
  "ml_status": "ANOMALY",
  "hybrid_status": "CRITICAL",
  "model_info": {
    "version": 1,
    "trained_at": "2026-12-14T10:00:00Z",
    "sample_count": 500,
    "contamination": 0.05
  },
  "recorded_at": { "$date": "2026-12-14T10:35:00.000Z" }
}
```

---

## 🧪 Testing Instructions

The test suite uses `pytest` with mocked/in-memory database connections (no live MySQL or MongoDB instance required):

```bash
venv/bin/python -m pytest -v
```

---

## 📸 Screenshots

> Add screenshots of your running **CPU Sentinel** dashboard (`http://127.0.0.1:5000`) here (e.g., `docs/dashboard-normal.png`, `docs/dashboard-critical.png`) when publishing to GitHub.

---

## ⚠️ Known Limitations

- **Single Feature:** Isolation Forest currently trains on `cpu_percent` alone; it does not yet incorporate memory, disk I/O, or time-of-day context.
- **Dashboard Read Store:** `dashboard.py` queries MySQL only. If MySQL is offline while MongoDB is online, the collector still writes to MongoDB, but the dashboard APIs return `503` / `DISCONNECTED`.
- **Development Server:** `dashboard.py` uses Flask's built-in server (`debug=True`), suitable for local development rather than multi-worker production hosting.

---

## 🔮 Future Improvements

- Add multi-feature telemetry (RAM %, load average, swap, disk I/O, and hour-of-day) to Isolation Forest.
- Add alerting integrations (Slack, email, or webhook notifications) on `CRITICAL` hybrid events.
- Use a MySQL connection pool and a production WSGI server (e.g., `gunicorn`) for the dashboard.
- Support reading dashboard history from MongoDB as a fallback when MySQL is unavailable.
