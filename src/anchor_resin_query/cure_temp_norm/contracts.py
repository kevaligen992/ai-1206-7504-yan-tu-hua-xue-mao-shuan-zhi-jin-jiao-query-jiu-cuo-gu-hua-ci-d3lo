"""Data contracts for geotechnical anchor sizing, curing curve, and pullout load normalization."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


ANCHOR_SPEC_TABLE: dict[str, tuple[int, int, int, float]] = {
    # label -> (nominal_diameter_mm, borehole_d0_mm, min_embedment_hef_mm, design_pullout_kn_c30)
    "M8": (8, 10, 80, 12.5),
    "M10": (10, 12, 90, 18.0),
    "M12": (12, 14, 110, 26.0),
    "M14": (14, 18, 120, 34.0),
    "M16": (16, 18, 125, 42.0),
    "M20": (20, 24, 170, 62.0),
    "M24": (24, 28, 210, 86.0),
    "M30": (30, 35, 280, 128.0),
    "M36": (36, 42, 330, 176.0),
}

REBAR_DIAMETERS_MM: tuple[int, ...] = (8, 10, 12, 14, 16, 18, 20, 22, 25, 28, 32, 36)

DEFAULT_CURE_CURVES: dict[str, dict[float, tuple[float, float]]] = {
    "VINYL_ESTER": {
        -10.0: (45.0, 240.0),
        -5.0: (25.0, 150.0),
        0.0: (18.0, 90.0),
        5.0: (12.0, 60.0),
        10.0: (8.0, 45.0),
        20.0: (5.0, 30.0),
        30.0: (3.0, 20.0),
        40.0: (2.0, 15.0),
    },
    "EPOXY_HYBRID": {
        -10.0: (180.0, 1440.0),
        -5.0: (120.0, 960.0),
        0.0: (75.0, 600.0),
        5.0: (45.0, 360.0),
        10.0: (28.0, 240.0),
        20.0: (14.0, 120.0),
        30.0: (8.0, 75.0),
        40.0: (5.0, 45.0),
    },
    "URETHANE_METHACRYLATE": {
        -10.0: (35.0, 180.0),
        -5.0: (20.0, 120.0),
        0.0: (14.0, 75.0),
        5.0: (9.0, 50.0),
        10.0: (6.0, 35.0),
        20.0: (4.0, 25.0),
        30.0: (2.5, 18.0),
        40.0: (1.8, 12.0),
    },
}


@dataclass(frozen=True)
class AnchorDimension:
    """Normalized chemical anchor rod or post-installed rebar geometry."""

    raw_label: str
    kind: str  # "anchor_rod" or "rebar"
    diameter_mm: int
    borehole_d0_mm: int
    recommended_hef_mm: int
    bond_area_mm2: float
    status: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_label": self.raw_label,
            "kind": self.kind,
            "diameter_mm": self.diameter_mm,
            "borehole_d0_mm": self.borehole_d0_mm,
            "recommended_hef_mm": self.recommended_hef_mm,
            "bond_area_mm2": round(self.bond_area_mm2, 2),
            "status": self.status,
        }


@dataclass(frozen=True)
class CureWindowEstimate:
    """Interpolated working gel time and full load-bearing cure time."""

    chemistry: str
    temperature_c: float
    gel_minutes: float
    full_cure_minutes: float
    status: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "chemistry": self.chemistry,
            "temperature_c": round(self.temperature_c, 2),
            "gel_minutes": round(self.gel_minutes, 2),
            "full_cure_minutes": round(self.full_cure_minutes, 2),
            "status": self.status,
        }


@dataclass(frozen=True)
class PulloutRequirement:
    """Normalized pullout demand in kN and derived required bond stress in MPa."""

    raw_value: str
    pullout_kn: float
    required_bond_mpa: float
    baseline_design_kn: float
    exceeds_baseline: bool
    status: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_value": self.raw_value,
            "pullout_kn": round(self.pullout_kn, 3),
            "required_bond_mpa": round(self.required_bond_mpa, 3),
            "baseline_design_kn": round(self.baseline_design_kn, 3),
            "exceeds_baseline": self.exceeds_baseline,
            "status": self.status,
        }


@dataclass(frozen=True)
class NormalizedPhysicalSpec:
    """Combined physical parameter normalization output for a field query."""

    dimension: AnchorDimension | None
    temperature_c: float | None
    temperature_status: str
    cure_estimates: dict[str, CureWindowEstimate] = field(default_factory=dict)
    pullout: PulloutRequirement | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension.to_dict() if self.dimension else None,
            "temperature_c": round(self.temperature_c, 2) if self.temperature_c is not None else None,
            "temperature_status": self.temperature_status,
            "cure_estimates": {k: v.to_dict() for k, v in self.cure_estimates.items()},
            "pullout": self.pullout.to_dict() if self.pullout else None,
            "warnings": list(self.warnings),
        }
