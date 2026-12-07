"""Data contracts for temperature-scaled resin ranking and Helmholtz energy OOD detection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CandidateScore:
    """Calibrated probability and raw logit for a candidate resin class."""

    label: str
    raw_logit: float
    scaled_logit: float
    probability: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "raw_logit": round(self.raw_logit, 6),
            "scaled_logit": round(self.scaled_logit, 6),
            "probability": round(self.probability, 8),
        }


@dataclass(frozen=True)
class OODVerdict:
    """Helmholtz free-energy and confidence floor out-of-distribution decision."""

    is_ood: bool
    status: str  # "IN_DISTRIBUTION", "OOD_ENERGY_REJECTED", "OOD_LOW_CONFIDENCE"
    free_energy: float
    energy_threshold: float
    max_probability: float
    min_confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_ood": self.is_ood,
            "status": self.status,
            "free_energy": round(self.free_energy, 6),
            "energy_threshold": round(self.energy_threshold, 6),
            "max_probability": round(self.max_probability, 6),
            "min_confidence": round(self.min_confidence, 6),
        }


@dataclass(frozen=True)
class CalibrationAssessment:
    """Expected Calibration Error (ECE) and NLL comparison before vs. after temperature scaling."""

    temperature: float
    uncalibrated_ece: float
    calibrated_ece: float
    uncalibrated_nll: float
    calibrated_nll: float
    ece_improved: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "temperature": round(self.temperature, 4),
            "uncalibrated_ece": round(self.uncalibrated_ece, 6),
            "calibrated_ece": round(self.calibrated_ece, 6),
            "uncalibrated_nll": round(self.uncalibrated_nll, 6),
            "calibrated_nll": round(self.calibrated_nll, 6),
            "ece_improved": self.ece_improved,
        }


@dataclass(frozen=True)
class RankCalibrationOutput:
    """Full ranking calibration output including LogSumExp scalar and OOD verdict."""

    logsumexp_scaled: float
    temperature: float
    candidates: tuple[CandidateScore, ...]
    ood_verdict: OODVerdict
    probability_sum: float
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "logsumexp_scaled": round(self.logsumexp_scaled, 6),
            "temperature": round(self.temperature, 4),
            "candidates": [c.to_dict() for c in self.candidates],
            "ood_verdict": self.ood_verdict.to_dict(),
            "probability_sum": round(self.probability_sum, 8),
            "diagnostics": list(self.diagnostics),
        }
