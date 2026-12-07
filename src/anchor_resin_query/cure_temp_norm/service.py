"""Physical specification normalization for anchors, rebar, curing temperature, and pullout load."""

from __future__ import annotations

import math
import re
from typing import Iterable

from anchor_resin_query.cure_temp_norm.contracts import (
    ANCHOR_SPEC_TABLE,
    DEFAULT_CURE_CURVES,
    REBAR_DIAMETERS_MM,
    AnchorDimension,
    CureWindowEstimate,
    NormalizedPhysicalSpec,
    PulloutRequirement,
)

_ANCHOR_RE = re.compile(r"^M(\d{1,2})$", re.IGNORECASE)
_REBAR_RE = re.compile(r"^(?:HRB\d{3}-?|[ΦφDd])(\d{1,2})$", re.IGNORECASE)
_TEMP_RE = re.compile(r"^(零下|负)?([+-]?\d+(?:\.\d+)?)\s*(°C|℃|°F|℉|度|C|F)$", re.IGNORECASE)
_FORCE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(kN|KN|kn|tf|kgf|MPa|mpa|N)$", re.IGNORECASE)


class CureTempNormService:
    """Normalizes anchor/rebar geometry, -10..+40C cure curves, and pullout loads."""

    def __init__(
        self,
        cure_curves: dict[str, dict[float, tuple[float, float]]] | None = None,
        min_temp_c: float = -10.0,
        max_temp_c: float = 40.0,
    ) -> None:
        self.min_temp_c = float(min_temp_c)
        self.max_temp_c = float(max_temp_c)
        self.cure_curves: dict[str, dict[float, tuple[float, float]]] = {}
        source = cure_curves if cure_curves is not None else DEFAULT_CURE_CURVES
        for chem, points in source.items():
            self.cure_curves[chem] = {float(t): (float(g), float(c)) for t, (g, c) in points.items()}

    def parse_dimension(self, token: str) -> AnchorDimension | None:
        """Parse M8..M36 chemical anchor rod or rebar diameter specifications."""
        clean = token.strip()
        m_anchor = _ANCHOR_RE.fullmatch(clean)
        if m_anchor:
            dia = int(m_anchor.group(1))
            key = f"M{dia}"
            if key in ANCHOR_SPEC_TABLE:
                _, d0, hef, _ = ANCHOR_SPEC_TABLE[key]
                area = math.pi * dia * hef
                return AnchorDimension(
                    raw_label=clean,
                    kind="anchor_rod",
                    diameter_mm=dia,
                    borehole_d0_mm=d0,
                    recommended_hef_mm=hef,
                    bond_area_mm2=area,
                    status="OK",
                )
            return AnchorDimension(
                raw_label=clean,
                kind="anchor_rod",
                diameter_mm=dia,
                borehole_d0_mm=dia + 4,
                recommended_hef_mm=max(80, dia * 10),
                bond_area_mm2=math.pi * dia * max(80, dia * 10),
                status="UNSUPPORTED_ANCHOR_DIAMETER",
            )

        m_rebar = _REBAR_RE.fullmatch(clean)
        if m_rebar:
            dia = int(m_rebar.group(1))
            d0 = dia + (4 if dia <= 20 else 6)
            hef = max(120, dia * 12)
            area = math.pi * dia * hef
            status = "OK" if dia in REBAR_DIAMETERS_MM else "UNSUPPORTED_REBAR_DIAMETER"
            return AnchorDimension(
                raw_label=clean,
                kind="rebar",
                diameter_mm=dia,
                borehole_d0_mm=d0,
                recommended_hef_mm=hef,
                bond_area_mm2=area,
                status=status,
            )
        return None

    def parse_temperature_c(self, token: str) -> tuple[float | None, str]:
        """Parse temperature token into degrees Celsius and range status."""
        clean = re.sub(r"\s+", "", token.strip())
        m = _TEMP_RE.fullmatch(clean)
        if not m:
            return None, "NOT_TEMPERATURE"
        neg_prefix, num_str, unit = m.groups()
        val = float(num_str)
        if neg_prefix in {"零下", "负"} and val > 0:
            val = -val
        unit_upper = unit.upper()
        if unit_upper in {"°F", "℉", "F"}:
            val = (val - 32.0) * 5.0 / 9.0
        if val < self.min_temp_c or val > self.max_temp_c:
            return val, "TEMP_OUT_OF_RANGE"
        return val, "OK"

    def estimate_cure_window(self, chemistry: str, temperature_c: float) -> CureWindowEstimate:
        """Piecewise-linear interpolation of gel time and full cure time over temperature grid."""
        if chemistry not in self.cure_curves:
            return CureWindowEstimate(
                chemistry=chemistry,
                temperature_c=temperature_c,
                gel_minutes=0.0,
                full_cure_minutes=0.0,
                status="UNKNOWN_CHEMISTRY",
            )
        curve = self.cure_curves[chemistry]
        temps = sorted(curve.keys())
        clamped = min(max(temperature_c, temps[0]), temps[-1])
        status = "OK" if temps[0] <= temperature_c <= temps[-1] else "TEMP_CLAMPED"

        if clamped in curve:
            gel, cure = curve[clamped]
            return CureWindowEstimate(chemistry, temperature_c, gel, cure, status)

        for lo, hi in zip(temps[:-1], temps[1:]):
            if lo <= clamped <= hi:
                ratio = (clamped - lo) / (hi - lo)
                g0, c0 = curve[lo]
                g1, c1 = curve[hi]
                gel = g0 + ratio * (g1 - g0)
                cure = c0 + ratio * (c1 - c0)
                return CureWindowEstimate(chemistry, temperature_c, gel, cure, status)

        gel, cure = curve[temps[-1]]
        return CureWindowEstimate(chemistry, temperature_c, gel, cure, status)

    def normalize_pullout(
        self,
        token: str,
        dimension: AnchorDimension | None = None,
    ) -> PulloutRequirement | None:
        """Normalize kN / tf / kgf / N / MPa load demand against anchor bond area."""
        clean = re.sub(r"\s+", "", token.strip())
        m = _FORCE_RE.fullmatch(clean)
        if not m:
            return None
        val_str, unit = m.groups()
        raw_num = float(val_str)
        u = unit.lower()

        area_mm2 = dimension.bond_area_mm2 if dimension else (math.pi * 16.0 * 125.0)
        if u == "kn":
            kn = raw_num
        elif u == "tf":
            kn = raw_num * 9.80665
        elif u == "kgf":
            kn = raw_num * 0.00980665
        elif u == "n":
            kn = raw_num / 1000.0
        elif u == "mpa":
            kn = (raw_num * area_mm2) / 1000.0
        else:
            return None

        required_mpa = (kn * 1000.0) / area_mm2 if area_mm2 > 0 else 0.0
        baseline_kn = 42.0
        if dimension and f"M{dimension.diameter_mm}" in ANCHOR_SPEC_TABLE:
            baseline_kn = ANCHOR_SPEC_TABLE[f"M{dimension.diameter_mm}"][3]
        elif dimension:
            baseline_kn = 0.22 * dimension.diameter_mm * dimension.diameter_mm

        exceeds = kn > baseline_kn
        status = "EXCEEDS_C30_BASELINE" if exceeds else "OK"
        return PulloutRequirement(
            raw_value=clean,
            pullout_kn=kn,
            required_bond_mpa=required_mpa,
            baseline_design_kn=baseline_kn,
            exceeds_baseline=exceeds,
            status=status,
        )

    def normalize_tokens(self, tokens: Iterable[str]) -> NormalizedPhysicalSpec:
        """Extract and normalize anchor dimension, temperature, cure curves, and pullout demand."""
        dim: AnchorDimension | None = None
        temp_c: float | None = None
        temp_status = "MISSING_TEMPERATURE"
        force_token: str | None = None
        warnings: list[str] = []

        for tok in tokens:
            if dim is None:
                parsed_dim = self.parse_dimension(tok)
                if parsed_dim is not None:
                    dim = parsed_dim
                    if parsed_dim.status != "OK":
                        warnings.append(parsed_dim.status)
                    continue
            if temp_c is None:
                parsed_temp, t_status = self.parse_temperature_c(tok)
                if parsed_temp is not None:
                    temp_c = parsed_temp
                    temp_status = t_status
                    if t_status != "OK":
                        warnings.append(t_status)
                    continue
            if force_token is None and _FORCE_RE.fullmatch(re.sub(r"\s+", "", tok.strip())):
                force_token = tok

        pullout = self.normalize_pullout(force_token, dim) if force_token else None
        if pullout and pullout.status != "OK":
            warnings.append(pullout.status)

        cure_estimates: dict[str, CureWindowEstimate] = {}
        eval_temp = temp_c if temp_c is not None else 20.0
        for chem in sorted(self.cure_curves.keys()):
            cure_estimates[chem] = self.estimate_cure_window(chem, eval_temp)

        return NormalizedPhysicalSpec(
            dimension=dim,
            temperature_c=temp_c,
            temperature_status=temp_status,
            cure_estimates=cure_estimates,
            pullout=pullout,
            warnings=tuple(warnings),
        )
