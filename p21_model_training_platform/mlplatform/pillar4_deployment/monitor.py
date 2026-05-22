import numpy as np
from sqlalchemy.orm import Session

from mlplatform.models_db import PredictionLog
from mlplatform.pillar4_deployment.drift_detector import DriftDetector


class MetricsCollector:
    """Logs predictions to SQLite and computes latency/drift stats."""

    def __init__(self, db: Session):
        self.db = db

    def log_prediction(
        self,
        deployed_model_id: str,
        predicted_class: int,
        confidence: float,
        latency_ms: float,
    ) -> None:
        self.db.add(PredictionLog(
            deployed_model_id=deployed_model_id,
            predicted_class=predicted_class,
            confidence=confidence,
            latency_ms=latency_ms,
        ))
        self.db.commit()

    def get_latency_stats(self, deployed_model_id: str, last_n: int = 1000) -> dict[str, float]:
        logs = (
            self.db.query(PredictionLog)
            .filter(PredictionLog.deployed_model_id == deployed_model_id)
            .order_by(PredictionLog.logged_at.desc())
            .limit(last_n)
            .all()
        )
        if not logs:
            return {"count": 0, "mean": 0, "p50": 0, "p95": 0, "p99": 0}

        latencies = np.array([l.latency_ms for l in logs])
        return {
            "count": len(latencies),
            "mean": round(float(latencies.mean()), 3),
            "p50": round(float(np.percentile(latencies, 50)), 3),
            "p95": round(float(np.percentile(latencies, 95)), 3),
            "p99": round(float(np.percentile(latencies, 99)), 3),
        }

    def get_prediction_distribution(self, deployed_model_id: str, last_n: int = 500) -> dict[int, float]:
        logs = (
            self.db.query(PredictionLog)
            .filter(PredictionLog.deployed_model_id == deployed_model_id)
            .order_by(PredictionLog.logged_at.desc())
            .limit(last_n)
            .all()
        )
        if not logs:
            return {}

        from collections import Counter
        counts = Counter(l.predicted_class for l in logs)
        total = sum(counts.values())
        return {cls: round(cnt / total, 4) for cls, cnt in sorted(counts.items())}

    def get_drift_report(self, deployed_model_id: str, window: int = 500) -> dict:
        all_logs = (
            self.db.query(PredictionLog)
            .filter(PredictionLog.deployed_model_id == deployed_model_id)
            .order_by(PredictionLog.logged_at)
            .all()
        )
        if len(all_logs) < window * 2:
            return {"error": f"Need at least {window * 2} predictions for drift analysis (have {len(all_logs)})"}

        ref_logs = all_logs[:window]
        cur_logs = all_logs[-window:]

        detector = DriftDetector(
            reference_confidences=[l.confidence for l in ref_logs],
            reference_labels=[l.predicted_class for l in ref_logs],
        )
        report = detector.check_drift(
            current_confidences=[l.confidence for l in cur_logs],
            current_labels=[l.predicted_class for l in cur_logs],
        )
        return report.to_dict()
