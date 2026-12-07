"""Public facade for numerically stable resin ranking calibration and OOD rejection."""

from anchor_resin_query.resin_rank_cal.contracts import (
    CalibrationAssessment,
    CandidateScore,
    OODVerdict,
    RankCalibrationOutput,
)
from anchor_resin_query.resin_rank_cal.service import (
    ResinRankCalService,
    compute_ece,
    decimal_logsumexp,
    decimal_softmax,
    helmholtz_free_energy,
    shifted_logsumexp,
    shifted_softmax,
)

__all__ = [
    "CalibrationAssessment",
    "CandidateScore",
    "OODVerdict",
    "RankCalibrationOutput",
    "ResinRankCalService",
    "compute_ece",
    "decimal_logsumexp",
    "decimal_softmax",
    "helmholtz_free_energy",
    "shifted_logsumexp",
    "shifted_softmax",
]
