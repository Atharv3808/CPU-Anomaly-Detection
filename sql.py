import os
import logging
# pyrefly: ignore[missing-import]
import mysql.connector
from dotenv import load_dotenv

load_dotenv()


def connect_mysql():
    """connection to MySQL and the table exist."""
    try:
        conn = mysql.connector.connect(
            host=os.getenv("MYSQL_HOST", "127.0.0.1"),
            port=int(os.getenv("MYSQL_PORT", "3306")),
            user=os.getenv("MYSQL_USER", "root"),
            password=os.getenv("MYSQL_PASSWORD", ""),
            database=os.getenv("MYSQL_DATABASE", "cpu_monitor"),
            connection_timeout=5,
            autocommit=True,
        )
        init_mysql_table(conn)
        logging.info("Connected to MySQL successfully")
        return conn
    except Exception as e:
        logging.error("Could not connect to MySQL: %s", e)
        return None


def init_mysql_table(conn):
    """Create cpu_metrics table if missing and safely migrate existing schemas."""
    if conn is None:
        return
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS cpu_metrics (
                id BIGINT AUTO_INCREMENT PRIMARY KEY,
                hostname VARCHAR(255) NOT NULL,
                cpu_percent DECIMAL(5,2) NOT NULL,
                is_anomaly TINYINT(1) DEFAULT 0,
                threshold_status VARCHAR(20) DEFAULT NULL,
                ml_status VARCHAR(20) DEFAULT NULL,
                hybrid_status VARCHAR(20) DEFAULT NULL,
                recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.commit()
    finally:
        cursor.close()

    migrate_mysql_table(conn)


def migrate_mysql_table(conn):
    """Safely add new detection columns to an existing cpu_metrics table."""
    if conn is None:
        return
    required_columns = [
        ("threshold_status", "VARCHAR(20) DEFAULT NULL"),
        ("ml_status", "VARCHAR(20) DEFAULT NULL"),
        ("hybrid_status", "VARCHAR(20) DEFAULT NULL"),
    ]
    cursor = conn.cursor()
    try:
        cursor.execute("SHOW COLUMNS FROM cpu_metrics")
        rows = cursor.fetchall()
        existing_columns = {
            row[0] if isinstance(row, (tuple, list)) else row.get("Field")
            for row in rows
        }
        for col_name, col_def in required_columns:
            if col_name not in existing_columns:
                cursor.execute(f"ALTER TABLE cpu_metrics ADD COLUMN {col_name} {col_def}")
                logging.info("Migrated cpu_metrics table: added column '%s'.", col_name)
        conn.commit()
    finally:
        cursor.close()


def insert_reading(
    conn,
    hostname,
    cpu_percent,
    is_anomaly,
    recorded_at,
    threshold_status=None,
    ml_status=None,
    hybrid_status=None,
):
    """Insert a single CPU reading into MySQL using a parameterized query."""
    if conn is None:
        return False
    try:
        if not conn.is_connected():
            conn.reconnect(attempts=3, delay=2)

        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                INSERT INTO cpu_metrics
                (hostname, cpu_percent, is_anomaly, threshold_status, ml_status, hybrid_status, recorded_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    hostname,
                    cpu_percent,
                    is_anomaly,
                    threshold_status,
                    ml_status,
                    hybrid_status,
                    recorded_at.replace(tzinfo=None) if hasattr(recorded_at, "replace") else recorded_at,
                ),
            )
            conn.commit()
            return True
        finally:
            cursor.close()

    except Exception:
        logging.exception("Failed to save reading to MySQL")
        return False


def close_mysql(conn):
    """close connection."""
    if conn is not None and conn.is_connected():
        conn.close()
        logging.info("MySQL connection closed.")


def get_latest_reading(conn):
    """Retrieve the most recent CPU reading."""
    if conn is None:
        return None
    try:
        if not conn.is_connected():
            conn.reconnect(attempts=3, delay=1)
        else:
            conn.commit()  # Flush read view to ensure latest committed records are visible

        cursor = conn.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT id, hostname, cpu_percent, is_anomaly,
                       threshold_status, ml_status, hybrid_status, recorded_at
                FROM cpu_metrics
                ORDER BY id DESC
                LIMIT 1
                """
            )
            row = cursor.fetchone()
            if row:
                return {
                    "id": row["id"],
                    "hostname": row["hostname"],
                    "cpu_percent": float(row["cpu_percent"]),
                    "is_anomaly": bool(row["is_anomaly"]),
                    "threshold_status": row.get("threshold_status"),
                    "ml_status": row.get("ml_status"),
                    "hybrid_status": row.get("hybrid_status"),
                    "recorded_at": row["recorded_at"].strftime("%Y-%m-%d %H:%M:%S") if row["recorded_at"] else "",
                }
            return None
        finally:
            cursor.close()
    except Exception:
        logging.exception("Error fetching latest CPU reading")
        return None


def _empty_summary():
    return {
        "total": 0,
        "anomalies": 0,
        "normal": 0,
        "threshold_anomalies": 0,
        "ml_anomalies": 0,
        "hybrid_warnings": 0,
        "hybrid_critical": 0,
    }


def get_summary(conn):
    """Retrieve total readings, threshold anomalies, ML anomalies, and hybrid counts."""
    if conn is None:
        return _empty_summary()
    try:
        if not conn.is_connected():
            conn.reconnect(attempts=3, delay=1)
        else:
            conn.commit()  # Flush read view to ensure latest committed records are visible

        cursor = conn.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT 
                    COUNT(*) AS total,
                    SUM(CASE WHEN is_anomaly = 1 THEN 1 ELSE 0 END) AS anomalies,
                    SUM(CASE WHEN threshold_status = 'ANOMALY' THEN 1 ELSE 0 END) AS threshold_anomalies,
                    SUM(CASE WHEN ml_status = 'ANOMALY' THEN 1 ELSE 0 END) AS ml_anomalies,
                    SUM(CASE WHEN hybrid_status = 'WARNING' THEN 1 ELSE 0 END) AS hybrid_warnings,
                    SUM(CASE WHEN hybrid_status = 'CRITICAL' THEN 1 ELSE 0 END) AS hybrid_critical
                FROM cpu_metrics
                """
            )
            row = cursor.fetchone()
            total = int(row["total"]) if row and row["total"] is not None else 0
            anomalies = int(row["anomalies"]) if row and row["anomalies"] is not None else 0
            normal = max(0, total - anomalies)
            return {
                "total": total,
                "anomalies": anomalies,
                "normal": normal,
                "threshold_anomalies": int(row["threshold_anomalies"]) if row and row.get("threshold_anomalies") is not None else 0,
                "ml_anomalies": int(row["ml_anomalies"]) if row and row.get("ml_anomalies") is not None else 0,
                "hybrid_warnings": int(row["hybrid_warnings"]) if row and row.get("hybrid_warnings") is not None else 0,
                "hybrid_critical": int(row["hybrid_critical"]) if row and row.get("hybrid_critical") is not None else 0,
            }
        finally:
            cursor.close()
    except Exception:
        logging.exception("Error fetching summary metrics")
        return _empty_summary()


def get_history(conn, limit=30):
    """Retrieve recent CPU readings for dashboard tables and charts."""
    if conn is None:
        return []
    try:
        if not conn.is_connected():
            conn.reconnect(attempts=3, delay=1)
        else:
            conn.commit()  # Flush read view to ensure latest committed records are visible

        cursor = conn.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT id, hostname, cpu_percent, is_anomaly,
                       threshold_status, ml_status, hybrid_status, recorded_at
                FROM cpu_metrics
                ORDER BY id DESC
                LIMIT %s
                """,
                (limit,),
            )
            rows = cursor.fetchall()
            results = []
            for row in rows:
                results.append({
                    "id": row["id"],
                    "hostname": row["hostname"],
                    "cpu_percent": float(row["cpu_percent"]),
                    "is_anomaly": bool(row["is_anomaly"]),
                    "threshold_status": row.get("threshold_status"),
                    "ml_status": row.get("ml_status"),
                    "hybrid_status": row.get("hybrid_status"),
                    "recorded_at": row["recorded_at"].strftime("%Y-%m-%d %H:%M:%S") if row["recorded_at"] else "",
                })
            return results
        finally:
            cursor.close()
    except Exception:
        logging.exception("Error fetching history readings")
        return []
