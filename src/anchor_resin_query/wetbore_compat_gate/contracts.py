"""Data contracts for borehole moisture, overhead orientation, and UTC effective window checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ChemistryRule:
    """Engineering admissibility rule for an anchor/rebar resin chemistry."""

    chemistry: str
    label: str
    min_temp_c: float
    max_temp_c: float
    bond_strength_mpa: float
    allows_wet_bore: bool
    allows_flooded_hole: bool
    allows_overhead: bool
    structural_grade: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "chemistry": self.chemistry,
            "label": self.label,
            "min_temp_c": self.min_temp_c,
            "max_temp_c": self.max_temp_c,
            "bond_strength_mpa": self.bond_strength_mpa,
            "allows_wet_bore": self.allows_wet_bore,
            "allows_flooded_hole": self.allows_flooded_hole,
            "allows_overhead": self.allows_overhead,
            "structural_grade": self.structural_grade,
        }


DEFAULT_CHEMISTRY_RULES: dict[str, ChemistryRule] = {
    "EPOXY_HYBRID": ChemistryRule(
        chemistry="EPOXY_HYBRID",
        label="改性环氧结构植筋胶",
        min_temp_c=-5.0,
        max_temp_c=40.0,
        bond_strength_mpa=25.5,
        allows_wet_bore=True,
        allows_flooded_hole=False,
        allows_overhead=True,
        structural_grade=True,
    ),
    "VINYL_ESTER": ChemistryRule(
        chemistry="VINYL_ESTER",
        label="低味环氧乙烯基酯锚固胶",
        min_temp_c=-10.0,
        max_temp_c=40.0,
        bond_strength_mpa=22.8,
        allows_wet_bore=True,
        allows_flooded_hole=True,
        allows_overhead=True,
        structural_grade=True,
    ),
    "URETHANE_METHACRYLATE": ChemistryRule(
        chemistry="URETHANE_METHACRYLATE",
        label="触变型聚氨酯甲基丙烯酸酯胶",
        min_temp_c=-10.0,
        max_temp_c=35.0,
        bond_strength_mpa=20.5,
        allows_wet_bore=True,
        allows_flooded_hole=False,
        allows_overhead=True,
        structural_grade=True,
    ),
    "UNSATURATED_POLYESTER": ChemistryRule(
        chemistry="UNSATURATED_POLYESTER",
        label="普通不饱和聚酯非结构锚固胶",
        min_temp_c=5.0,
        max_temp_c=35.0,
        bond_strength_mpa=11.2,
        allows_wet_bore=False,
        allows_flooded_hole=False,
        allows_overhead=False,
        structural_grade=False,
    ),
}


@dataclass(frozen=True)
class EffectiveWindow:
    """UTC half-open [start_epoch, end_epoch) validity interval for a lexicon edition."""

    edition_id: str
    start_iso: str
    end_iso: str
    start_epoch: float
    end_epoch: float

    def contains(self, query_epoch: float) -> bool:
        """Half-open containment: start <= t < end."""
        return self.start_epoch <= query_epoch < self.end_epoch

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_id": self.edition_id,
            "start_iso": self.start_iso,
            "end_iso": self.end_iso,
            "interval_notation": f"[{self.start_epoch:.0f}, {self.end_epoch:.0f})",
        }


@dataclass(frozen=True)
class WindowOverlapConflict:
    """Detected overlap between two half-open UTC effective intervals."""

    edition_a: str
    edition_b: str
    overlap_start_epoch: float
    overlap_end_epoch: float
    overlap_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition_a": self.edition_a,
            "edition_b": self.edition_b,
            "overlap_start_epoch": self.overlap_start_epoch,
            "overlap_end_epoch": self.overlap_end_epoch,
            "overlap_seconds": self.overlap_seconds,
        }


@dataclass(frozen=True)
class BoreholeCondition:
    """Field borehole environment and structural demand."""

    borehole_state: str  # dry, wet, flooded
    orientation: str  # downward, horizontal, overhead
    temperature_c: float
    required_bond_mpa: float = 18.0
    structural_required: bool = True
    query_timestamp: str = "2026-12-05T08:00:00Z"


@dataclass(frozen=True)
class CompatDecision:
    """Admissibility verdict and block reason codes for a candidate adhesive chemistry."""

    chemistry: str
    allowed: bool
    reason_codes: tuple[str, ...]
    config_hash: str
    cache_hit: bool
    window_status: str
    recommended_fallback: str | None = None
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "chemistry": self.chemistry,
            "allowed": self.allowed,
            "reason_codes": list(self.reason_codes),
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "window_status": self.window_status,
            "recommended_fallback": self.recommended_fallback,
            "diagnostics": list(self.diagnostics),
        }
