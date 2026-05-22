import math
from dataclasses import dataclass, asdict

import numpy as np


PSI_THRESHOLD_MODERATE = 0.1
PSI_THRESHOLD_SIGNIFICANT = 0.2


def compute_psi(expected: np.ndarray, actual: np.ndarray, buckets: int = 10) -> float:
    """
    Population Stability Index (PSI).

    Industry thresholds:
      PSI < 0.1:    No significant drift
      0.1 – 0.2:   Moderate drift, monitor
      PSI > 0.2:   Significant drift → consider retraining

    Uses equal-width buckets based on expected distribution range.
    Epsilon added to avoid log(0).
    """
    eps = 1e-6
    min_val = float(np.min(expected)) if len(expected) > 0 else 0.0
    max_val = float(np.max(expected)) if len(expected) > 0 else 1.0
    if max_val == min_val:
        return 0.0

    bins = np.linspace(min_val, max_val, buckets + 1)
    exp_counts, _ = np.histogram(expected, bins=bins)
    act_counts, _ = np.histogram(actual, bins=bins)

    exp_pct = (exp_counts + eps) / (len(expected) + eps * buckets)
    act_pct = (act_counts + eps) / (len(actual) + eps * buckets)

    psi = float(np.sum((act_pct - exp_pct) * np.log(act_pct / exp_pct)))
    return round(psi, 6)


@dataclass
class DriftReport:
    reference_window: int
    current_window: int
    feature_psi: float
    label_psi: float
    feature_drift_detected: bool
    label_drift_detected: bool
    overall_drift: bool
    psi_threshold: float = PSI_THRESHOLD_SIGNIFICANT

    def to_dict(self) -> dict:
        return asdict(self)


class DriftDetector:
    """
    PSI-based drift detector tracking feature (pixel mean) and label distributions.
    Reference is set on first batch of predictions after deployment.
    """

    def __init__(self, reference_confidences: list[float] = None, reference_labels: list[int] = None):
        self.reference_confidences = np.array(reference_confidences or [])
        self.reference_labels = np.array(reference_labels or [])

    def set_reference(self, confidences: list[float], labels: list[int]) -> None:
        self.reference_confidences = np.array(confidences)
        self.reference_labels = np.array(labels)

    def check_drift(
        self,
        current_confidences: list[float],
        current_labels: list[int],
    ) -> DriftReport:
        if len(self.reference_confidences) == 0:
            return DriftReport(
                reference_window=0, current_window=len(current_labels),
                feature_psi=0.0, label_psi=0.0,
                feature_drift_detected=False, label_drift_detected=False,
                overall_drift=False,
            )

        current_conf = np.array(current_confidences)
        current_lbl = np.array(current_labels)

        feature_psi = compute_psi(self.reference_confidences, current_conf)
        label_psi = compute_psi(
            self.reference_labels.astype(float),
            current_lbl.astype(float),
            buckets=10,
        )

        return DriftReport(
            reference_window=len(self.reference_confidences),
            current_window=len(current_confidences),
            feature_psi=feature_psi,
            label_psi=label_psi,
            feature_drift_detected=feature_psi > PSI_THRESHOLD_SIGNIFICANT,
            label_drift_detected=label_psi > PSI_THRESHOLD_SIGNIFICANT,
            overall_drift=feature_psi > PSI_THRESHOLD_SIGNIFICANT or label_psi > PSI_THRESHOLD_SIGNIFICANT,
        )
