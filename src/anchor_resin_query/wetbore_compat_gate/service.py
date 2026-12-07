"""Compatibility gate for wet/flooded boreholes, overhead curing, and UTC half-open windows."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Iterable

from anchor_resin_query.wetbore_compat_gate.contracts import (
    DEFAULT_CHEMISTRY_RULES,
    BoreholeCondition,
    ChemistryRule,
    CompatDecision,
    EffectiveWindow,
    WindowOverlapConflict,
)


def parse_utc_epoch(timestamp_str: str) -> float:
    """Parse ISO-8601 timestamp with Z or offset into UTC epoch seconds."""
    text = timestamp_str.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.timestamp()


class WetboreCompatGateService:
    """Validates borehole/temperature/window admissibility with config_hash caching."""

    def __init__(
        self,
        rules: dict[str, ChemistryRule] | None = None,
        effective_window: EffectiveWindow | None = None,
        config_hash: str = "seed-default",
    ) -> None:
        self.rules: dict[str, ChemistryRule] = dict(rules or DEFAULT_CHEMISTRY_RULES)
        self.effective_window = effective_window or self.build_window(
            "cure-lexicon-v2026.12",
            "2026-11-01T00:00:00Z",
            "2027-04-01T00:00:00Z",
        )
        self.config_hash = config_hash
        self._cache: dict[tuple[Any, ...], CompatDecision] = {}
        self._cache_hits = 0
        self._cache_misses = 0
        self._invalidation_count = 0

    @staticmethod
    def build_window(edition_id: str, start_iso: str, end_iso: str) -> EffectiveWindow:
        """Construct and validate a half-open [start, end) UTC effective window."""
        start_ep = parse_utc_epoch(start_iso)
        end_ep = parse_utc_epoch(end_iso)
        if end_ep <= start_ep:
            raise ValueError(f"Invalid half-open window [{start_iso}, {end_iso}): end must exceed start")
        return EffectiveWindow(
            edition_id=edition_id,
            start_iso=start_iso,
            end_iso=end_iso,
            start_epoch=start_ep,
            end_epoch=end_ep,
        )

    @staticmethod
    def detect_window_overlaps(windows: Iterable[EffectiveWindow]) -> list[WindowOverlapConflict]:
        """Detect overlaps across half-open [start, end) intervals (adjacent end == start is valid)."""
        ordered = sorted(windows, key=lambda w: (w.start_epoch, w.end_epoch, w.edition_id))
        conflicts: list[WindowOverlapConflict] = []
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                a = ordered[i]
                b = ordered[j]
                if b.start_epoch >= a.end_epoch:
                    break
                ov_start = max(a.start_epoch, b.start_epoch)
                ov_end = min(a.end_epoch, b.end_epoch)
                if ov_start < ov_end:
                    conflicts.append(
                        WindowOverlapConflict(
                            edition_a=a.edition_id,
                            edition_b=b.edition_id,
                            overlap_start_epoch=ov_start,
                            overlap_end_epoch=ov_end,
                            overlap_seconds=ov_end - ov_start,
                        )
                    )
        return conflicts

    def reload_policy(
        self,
        *,
        rules_payload: dict[str, Any] | None = None,
        window: EffectiveWindow | None = None,
        new_config_hash: str,
    ) -> None:
        """Update rules/window upon lexicon rollout and invalidate stale decisions."""
        if rules_payload:
            updated: dict[str, ChemistryRule] = {}
            for chem, spec in rules_payload.items():
                updated[chem] = ChemistryRule(
                    chemistry=chem,
                    label=str(spec.get("label", chem)),
                    min_temp_c=float(spec["min_temp_c"]),
                    max_temp_c=float(spec["max_temp_c"]),
                    bond_strength_mpa=float(spec["bond_strength_mpa"]),
                    allows_wet_bore=bool(spec["allows_wet_bore"]),
                    allows_flooded_hole=bool(spec["allows_flooded_hole"]),
                    allows_overhead=bool(spec["allows_overhead"]),
                    structural_grade=bool(spec["structural_grade"]),
                )
            self.rules = updated
        if window is not None:
            self.effective_window = window
        self.invalidate_cache(new_config_hash)

    def invalidate_cache(self, new_config_hash: str | None = None) -> int:
        """Invalidate cached compatibility decisions on lexicon/policy change."""
        cleared = len(self._cache)
        self._cache.clear()
        if new_config_hash is not None:
            self.config_hash = new_config_hash
        self._invalidation_count += 1
        return cleared

    def cache_stats(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "entries": len(self._cache),
            "hits": self._cache_hits,
            "misses": self._cache_misses,
            "invalidations": self._invalidation_count,
        }

    def check_window_status(self, query_timestamp: str) -> str:
        """Evaluate query UTC epoch against half-open [start, end) lexicon window."""
        q_epoch = parse_utc_epoch(query_timestamp)
        if q_epoch < self.effective_window.start_epoch:
            return "NOT_YET_EFFECTIVE"
        if q_epoch >= self.effective_window.end_epoch:
            return "EXPIRED_WINDOW"
        return "ACTIVE"

    def evaluate(self, chemistry: str, condition: BoreholeCondition) -> CompatDecision:
        """Evaluate resin chemistry compatibility against borehole, temp, load, and UTC window."""
        q_epoch = parse_utc_epoch(condition.query_timestamp)
        cache_key = (
            self.config_hash,
            chemistry,
            condition.borehole_state.lower(),
            condition.orientation.lower(),
            round(condition.temperature_c, 2),
            round(condition.required_bond_mpa, 2),
            condition.structural_required,
            round(q_epoch, 3),
        )
        if cache_key in self._cache:
            self._cache_hits += 1
            return replace(self._cache[cache_key], cache_hit=True)

        self._cache_misses += 1
        win_status = self.check_window_status(condition.query_timestamp)
        reasons: list[str] = []
        diagnostics: list[str] = []

        if win_status != "ACTIVE":
            reasons.append(win_status)
            diagnostics.append(
                f"query UTC epoch {q_epoch:.0f} outside [{self.effective_window.start_epoch:.0f}, "
                f"{self.effective_window.end_epoch:.0f})"
            )

        rule = self.rules.get(chemistry)
        if rule is None:
            reasons.append("UNKNOWN_CHEMISTRY")
            decision = CompatDecision(
                chemistry=chemistry,
                allowed=False,
                reason_codes=tuple(reasons),
                config_hash=self.config_hash,
                cache_hit=False,
                window_status=win_status,
                recommended_fallback="VINYL_ESTER",
                diagnostics=tuple(diagnostics),
            )
            self._cache[cache_key] = decision
            return decision

        bore = condition.borehole_state.lower().strip()
        orient = condition.orientation.lower().strip()

        if bore == "flooded" and not rule.allows_flooded_hole:
            reasons.append("FLOODED_HOLE_BLOCKED")
        elif bore == "wet" and not rule.allows_wet_bore:
            reasons.append("WET_BORE_BLOCKED")

        if orient == "overhead" and not rule.allows_overhead:
            reasons.append("OVERHEAD_DRIP_BLOCKED")

        if condition.temperature_c < rule.min_temp_c or condition.temperature_c > rule.max_temp_c:
            reasons.append("LOW_TEMP_CURE_EXCEEDED" if condition.temperature_c < rule.min_temp_c else "HIGH_TEMP_EXCEEDED")
            diagnostics.append(
                f"temp {condition.temperature_c:.1f}C outside [{rule.min_temp_c:.1f}, {rule.max_temp_c:.1f}]"
            )

        if condition.structural_required and not rule.structural_grade:
            reasons.append("NON_STRUCTURAL_RESIN_BLOCKED")
        if condition.required_bond_mpa > rule.bond_strength_mpa:
            reasons.append("INSUFFICIENT_BOND_STRENGTH")
            diagnostics.append(
                f"required {condition.required_bond_mpa:.2f} MPa > rated {rule.bond_strength_mpa:.2f} MPa"
            )

        fallback: str | None = None
        if reasons:
            fallback = self._find_compatible_fallback(condition)

        decision = CompatDecision(
            chemistry=chemistry,
            allowed=len(reasons) == 0,
            reason_codes=tuple(reasons) if reasons else ("COMPATIBLE",),
            config_hash=self.config_hash,
            cache_hit=False,
            window_status=win_status,
            recommended_fallback=fallback,
            diagnostics=tuple(diagnostics),
        )
        self._cache[cache_key] = decision
        return decision

    def _find_compatible_fallback(self, condition: BoreholeCondition) -> str | None:
        bore = condition.borehole_state.lower().strip()
        orient = condition.orientation.lower().strip()
        candidates = sorted(
            self.rules.values(),
            key=lambda r: (r.structural_grade, r.bond_strength_mpa),
            reverse=True,
        )
        for rule in candidates:
            if condition.structural_required and not rule.structural_grade:
                continue
            if bore == "flooded" and not rule.allows_flooded_hole:
                continue
            if bore == "wet" and not rule.allows_wet_bore:
                continue
            if orient == "overhead" and not rule.allows_overhead:
                continue
            if not (rule.min_temp_c <= condition.temperature_c <= rule.max_temp_c):
                continue
            if condition.required_bond_mpa > rule.bond_strength_mpa:
                continue
            return rule.chemistry
        return None
