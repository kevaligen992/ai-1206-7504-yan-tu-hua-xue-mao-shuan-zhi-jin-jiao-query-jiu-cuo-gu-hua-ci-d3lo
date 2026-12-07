"""Shifted LogSumExp/Softmax, Decimal verification, temperature scaling, and Helmholtz OOD rejection."""

from __future__ import annotations

import decimal
import math
from typing import Sequence

from anchor_resin_query.resin_rank_cal.contracts import (
    CalibrationAssessment,
    CandidateScore,
    OODVerdict,
    RankCalibrationOutput,
)

DEFAULT_CANDIDATE_LABELS: tuple[str, ...] = (
    "VINYL_ESTER",
    "EPOXY_HYBRID",
    "URETHANE_METHACRYLATE",
    "UNSATURATED_POLYESTER",
)


def _validate_logits(logits: Sequence[float]) -> list[float]:
    if not logits:
        raise ValueError("logits sequence must not be empty")
    values = [float(x) for x in logits]
    if any(math.isnan(x) or math.isinf(x) for x in values):
        raise ValueError("logits must be finite floats without NaN or Inf")
    return values


def shifted_logsumexp(logits: Sequence[float]) -> float:
    """Compute log(sum(exp(x_i))) safely by subtracting max(x) to avoid overflow/underflow."""
    vals = _validate_logits(logits)
    m = max(vals)
    acc = sum(math.exp(x - m) for x in vals)
    return m + math.log(acc)


def shifted_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute numerically stable temperature-scaled Softmax probabilities."""
    if temperature <= 0.0 or math.isnan(temperature) or math.isinf(temperature):
        raise ValueError(f"temperature must be positive finite float, got {temperature}")
    vals = _validate_logits(logits)
    scaled = [x / temperature for x in vals]
    m = max(scaled)
    exps = [math.exp(x - m) for x in scaled]
    denom = sum(exps)
    return [e / denom for e in exps]


def decimal_logsumexp(logits: Sequence[float], prec: int = 80) -> decimal.Decimal:
    """High-precision Decimal reference oracle for LogSumExp."""
    vals = _validate_logits(logits)
    with decimal.localcontext() as ctx:
        ctx.prec = prec
        d_vals = [decimal.Decimal(repr(x)) for x in vals]
        m = max(d_vals)
        acc = sum((x - m).exp() for x in d_vals)
        return m + acc.ln()


def decimal_softmax(logits: Sequence[float], temperature: float = 1.0, prec: int = 80) -> list[float]:
    """High-precision Decimal reference oracle for temperature-scaled Softmax."""
    if temperature <= 0.0:
        raise ValueError("temperature must be positive")
    vals = _validate_logits(logits)
    with decimal.localcontext() as ctx:
        ctx.prec = prec
        d_temp = decimal.Decimal(repr(float(temperature)))
        scaled = [decimal.Decimal(repr(x)) / d_temp for x in vals]
        m = max(scaled)
        exps = [(x - m).exp() for x in scaled]
        denom = sum(exps)
        return [float(e / denom) for e in exps]


def helmholtz_free_energy(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute Helmholtz free energy F(x) = -T * LogSumExp(logits / T)."""
    if temperature <= 0.0:
        raise ValueError("temperature must be positive")
    vals = _validate_logits(logits)
    scaled = [x / temperature for x in vals]
    return -temperature * shifted_logsumexp(scaled)


def compute_ece(
    probs_batch: Sequence[Sequence[float]],
    labels: Sequence[int],
    n_bins: int = 10,
) -> float:
    """Compute Expected Calibration Error (ECE) across equal-width confidence bins."""
    if len(probs_batch) != len(labels) or not probs_batch:
        raise ValueError("probs_batch and labels must be non-empty and have equal length")
    ece = 0.0
    total = float(len(labels))
    for b in range(n_bins):
        lo = b / n_bins
        hi = (b + 1) / n_bins
        indices = []
        for idx, probs in enumerate(probs_batch):
            conf = max(probs)
            if (b == 0 and lo <= conf <= hi) or (b > 0 and lo < conf <= hi):
                indices.append(idx)
        if not indices:
            continue
        bin_acc = sum(1.0 for i in indices if probs_batch[i].index(max(probs_batch[i])) == labels[i]) / len(indices)
        bin_conf = sum(max(probs_batch[i]) for i in indices) / len(indices)
        ece += (len(indices) / total) * abs(bin_acc - bin_conf)
    return ece


def _compute_nll(probs_batch: Sequence[Sequence[float]], labels: Sequence[int]) -> float:
    total = 0.0
    for probs, label in zip(probs_batch, labels):
        p = max(1e-15, float(probs[label]))
        total -= math.log(p)
    return total / len(labels)


class ResinRankCalService:
    """Calibrates candidate resin ranking logits and rejects OOD inputs via Helmholtz energy."""

    def __init__(
        self,
        temperature: float = 1.35,
        energy_threshold: float = -1.25,
        min_confidence: float = 0.42,
    ) -> None:
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        self.temperature = float(temperature)
        self.energy_threshold = float(energy_threshold)
        self.min_confidence = float(min_confidence)

    def fit_temperature(
        self,
        logits_batch: Sequence[Sequence[float]],
        labels: Sequence[int],
        candidates: Sequence[float] | None = None,
    ) -> CalibrationAssessment:
        """Select optimal temperature on a validation set minimizing NLL and ECE."""
        if len(logits_batch) != len(labels) or not logits_batch:
            raise ValueError("logits_batch and labels must be non-empty and equal length")
        grid = list(candidates) if candidates is not None else [round(0.5 + 0.1 * k, 2) for k in range(36)]
        raw_probs = [shifted_softmax(lg, temperature=1.0) for lg in logits_batch]
        raw_ece = compute_ece(raw_probs, labels)
        raw_nll = _compute_nll(raw_probs, labels)

        best_t = self.temperature
        best_nll = float("inf")
        best_ece = raw_ece
        for t in grid:
            if t <= 0.0:
                continue
            cal_probs = [shifted_softmax(lg, temperature=t) for lg in logits_batch]
            nll = _compute_nll(cal_probs, labels)
            ece = compute_ece(cal_probs, labels)
            if nll < best_nll:
                best_nll = nll
                best_t = t
                best_ece = ece

        self.temperature = best_t
        return CalibrationAssessment(
            temperature=best_t,
            uncalibrated_ece=raw_ece,
            calibrated_ece=best_ece,
            uncalibrated_nll=raw_nll,
            calibrated_nll=best_nll,
            ece_improved=best_ece <= raw_ece,
        )

    def score_and_calibrate(
        self,
        logits: Sequence[float],
        labels: Sequence[str] | None = None,
    ) -> RankCalibrationOutput:
        """Calibrate logits into probabilities and emit Helmholtz free-energy OOD verdict."""
        vals = _validate_logits(logits)
        names = list(labels) if labels is not None else list(DEFAULT_CANDIDATE_LABELS[: len(vals)])
        if len(names) < len(vals):
            names.extend(f"CANDIDATE_{i}" for i in range(len(names), len(vals)))

        scaled = [x / self.temperature for x in vals]
        lse_scaled = shifted_logsumexp(scaled)
        probs = shifted_softmax(vals, temperature=self.temperature)
        energy = -self.temperature * lse_scaled
        max_prob = max(probs)

        if energy > self.energy_threshold:
            ood_status = "OOD_ENERGY_REJECTED"
            is_ood = True
        elif max_prob < self.min_confidence:
            ood_status = "OOD_LOW_CONFIDENCE"
            is_ood = True
        else:
            ood_status = "IN_DISTRIBUTION"
            is_ood = False

        scored = [
            CandidateScore(
                label=names[i],
                raw_logit=vals[i],
                scaled_logit=scaled[i],
                probability=probs[i],
            )
            for i in range(len(vals))
        ]
        scored.sort(key=lambda c: c.probability, reverse=True)

        return RankCalibrationOutput(
            logsumexp_scaled=lse_scaled,
            temperature=self.temperature,
            candidates=tuple(scored),
            ood_verdict=OODVerdict(
                is_ood=is_ood,
                status=ood_status,
                free_energy=energy,
                energy_threshold=self.energy_threshold,
                max_probability=max_prob,
                min_confidence=self.min_confidence,
            ),
            probability_sum=sum(probs),
            diagnostics=(
                f"shifted_lse={lse_scaled:.4f}",
                f"free_energy={energy:.4f}",
            ),
        )
