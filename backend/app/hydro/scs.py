"""SCS Curve Number runoff (USDA-NRCS).

Q = (P − Ia)² / (P − Ia + S)  for P > Ia, else 0;   S = 25400/CN − 254 (mm);   Ia = λS.

Sources
- Curve numbers: USDA-NRCS, Urban Hydrology for Small Watersheds, Technical Release 55
  (TR-55), 2nd ed., 1986, Tables 2-2a to 2-2c (antecedent runoff condition II).
- AMC I / III conversion: Chow, Maidment & Mays (1988), Applied Hydrology, eq. 5.5.4–5.
- 5-day antecedent rainfall classes (growing / dormant season): USDA-SCS National
  Engineering Handbook Section 4 (NEH-4), Table 4.2.
- λ = 0.05 with S converted from λ = 0.2 curve numbers: Hawkins et al. (2002),
  S₀.₀₅ = 1.33·S₀.₂^1.15 (S in inches).

Land uses not covered by TR-55 (paddy, plantations such as coconut and rubber, water
bodies) have no default here: callers must supply a curve number and cite its source.
"""

from dataclasses import dataclass
from typing import Any

from app.core.exceptions import ValidationAppError

HSG = ("A", "B", "C", "D")

# key: (description, CN for A, B, C, D) — TR-55 Table 2-2, ARC II.
TR55: dict[str, tuple[str, tuple[int, int, int, int]]] = {
    "impervious": ("Paved parking, roofs, driveways", (98, 98, 98, 98)),
    "urban_commercial": ("Commercial and business (85% impervious)", (89, 92, 94, 95)),
    "urban_industrial": ("Industrial (72% impervious)", (81, 88, 91, 93)),
    "gravel_roads": ("Gravel roads", (76, 85, 89, 91)),
    "dirt_roads": ("Dirt roads", (72, 82, 87, 89)),
    "open_space_good": ("Open space, grass cover > 75%", (39, 61, 74, 80)),
    "open_space_fair": ("Open space, grass cover 50–75%", (49, 69, 79, 84)),
    "open_space_poor": ("Open space, grass cover < 50%", (68, 79, 86, 89)),
    "fallow_bare_soil": ("Fallow, bare soil", (77, 86, 91, 94)),
    "row_crops_straight_good": ("Row crops, straight row, good condition", (67, 78, 85, 89)),
    "row_crops_straight_poor": ("Row crops, straight row, poor condition", (72, 81, 88, 91)),
    "row_crops_contoured_good": ("Row crops, contoured, good condition", (65, 75, 82, 86)),
    "small_grain_straight_good": ("Small grain, straight row, good condition", (63, 75, 83, 87)),
    "pasture_good": ("Pasture/grassland, good condition", (39, 61, 74, 80)),
    "pasture_fair": ("Pasture/grassland, fair condition", (49, 69, 79, 84)),
    "pasture_poor": ("Pasture/grassland, poor condition", (68, 79, 86, 89)),
    "meadow": ("Meadow, continuous grass, protected from grazing", (30, 58, 71, 78)),
    "brush_good": ("Brush–weed–grass mixture, good condition", (30, 48, 65, 73)),
    "brush_fair": ("Brush–weed–grass mixture, fair condition", (35, 56, 70, 77)),
    "brush_poor": ("Brush–weed–grass mixture, poor condition", (48, 67, 77, 83)),
    "woods_grass_good": ("Woods–grass combination, good condition", (32, 58, 72, 79)),
    "woods_good": ("Woods, good condition", (30, 55, 70, 77)),
    "woods_fair": ("Woods, fair condition", (36, 60, 73, 79)),
    "woods_poor": ("Woods, poor condition", (45, 66, 77, 83)),
    "farmsteads": ("Farmsteads", (59, 74, 82, 86)),
}
SOURCE = ("USDA-NRCS TR-55 (1986), Tables 2-2a–c, antecedent runoff condition II")
NOT_IN_TR55 = ("paddy", "coconut_plantation", "rubber_plantation", "water_body", "tank_bed")

AMC_THRESHOLDS_MM = {"growing": (35.6, 53.3), "dormant": (12.7, 27.9)}


def cn_lookup(land_use: str, hsg: str, overrides: dict[str, dict] | None = None
              ) -> tuple[float, str]:
    hsg = hsg.upper()
    if hsg not in HSG:
        raise ValidationAppError(f"Hydrologic soil group must be one of {HSG}, got '{hsg}'")
    if overrides and land_use in overrides:
        o = overrides[land_use]
        if not o.get("source"):
            raise ValidationAppError(f"Curve number override for '{land_use}' needs a source")
        if hsg not in o:
            raise ValidationAppError(f"Override for '{land_use}' has no value for HSG {hsg}")
        return float(o[hsg]), str(o["source"])
    if land_use not in TR55:
        hint = " (not covered by TR-55; supply a locally validated value)" \
            if land_use in NOT_IN_TR55 else ""
        raise ValidationAppError(f"No curve number for land use '{land_use}'{hint}",
                                 details={"tr55_keys": sorted(TR55)})
    return float(TR55[land_use][1][HSG.index(hsg)]), SOURCE


def amc_adjust(cn: float, amc: str) -> float:
    if amc == "II":
        return cn
    if amc == "I":
        return 4.2 * cn / (10 - 0.058 * cn)
    if amc == "III":
        return 23 * cn / (10 + 0.13 * cn)
    raise ValidationAppError("amc must be I, II or III")


def amc_from_antecedent(p5_mm: float, season: str = "growing") -> str:
    low, high = AMC_THRESHOLDS_MM[season]
    return "I" if p5_mm < low else "III" if p5_mm > high else "II"


def retention_mm(cn: float, lam: float = 0.2) -> float:
    if not 0 < cn <= 100:
        raise ValidationAppError(f"CN must be in (0, 100], got {cn}")
    s02 = 25400 / cn - 254
    if lam == 0.2:
        return s02
    if lam == 0.05:
        s_in = s02 / 25.4
        return 1.33 * s_in ** 1.15 * 25.4 if s_in > 0 else 0.0
    raise ValidationAppError("lambda must be 0.2 or 0.05")


def runoff_mm(p_mm: float, cn: float, lam: float = 0.2) -> float:
    s = retention_mm(cn, lam)
    ia = lam * s
    return 0.0 if p_mm <= ia else (p_mm - ia) ** 2 / (p_mm - ia + s)


@dataclass
class Component:
    land_use: str
    hsg: str
    fraction: float
    cn: float
    cn_source: str


def components(composition: list[dict[str, Any]], overrides: dict | None) -> list[Component]:
    total = sum(float(c["fraction"]) for c in composition)
    if not composition or abs(total - 1.0) > 0.01:
        raise ValidationAppError(f"Composition fractions must sum to 1 (got {total:.3f})")
    out = []
    for c in composition:
        cn, src = cn_lookup(c["land_use"], c["hsg"], overrides)
        out.append(Component(c["land_use"], c["hsg"].upper(), float(c["fraction"]) / total,
                             cn, src))
    return out


def event(p_mm: float, comps: list[Component], *, lam: float = 0.2, amc: str = "II"
          ) -> dict[str, Any]:
    """Runoff computed per land-use/soil component, then area-weighted (more accurate
    than applying one weighted CN, because Q is non-linear in CN)."""
    rows, q = [], 0.0
    for c in comps:
        cn = amc_adjust(c.cn, amc)
        qc = runoff_mm(p_mm, cn, lam)
        q += c.fraction * qc
        rows.append({"land_use": c.land_use, "hsg": c.hsg, "fraction": round(c.fraction, 4),
                     "cn_amc_ii": c.cn, "cn_used": round(cn, 2), "cn_source": c.cn_source,
                     "s_mm": round(retention_mm(cn, lam), 2),
                     "ia_mm": round(lam * retention_mm(cn, lam), 2), "runoff_mm": round(qc, 2)})
    weighted_cn = sum(c.fraction * c.cn for c in comps)
    return {"rainfall_mm": round(p_mm, 2), "runoff_mm": round(q, 3),
            "runoff_coefficient": round(q / p_mm, 4) if p_mm > 0 else 0.0,
            "weighted_cn_amc_ii": round(weighted_cn, 2), "amc": amc, "lambda": lam,
            "components": rows}


def daily_series(days: list[tuple[Any, float]], comps: list[Component], *, lam: float = 0.2,
                 amc: str = "auto", amc_season: str = "growing") -> dict[str, Any]:
    """Daily SCS-CN over a period; with amc="auto" the condition follows the previous five
    days' rainfall. Each rainy day is treated as one event (a simplification: SCS-CN was
    designed for storms, and daily totals can split or merge them)."""
    total_p = total_q = 0.0
    amc_days = {"I": 0, "II": 0, "III": 0}
    window: list[float] = []
    for _, p in days:
        cond = amc if amc != "auto" else amc_from_antecedent(sum(window[-5:]), amc_season)
        amc_days[cond] += 1
        if p > 0:
            total_q += event(p, comps, lam=lam, amc=cond)["runoff_mm"]
        total_p += p
        window.append(p)
    return {"rainfall_mm": round(total_p, 1), "runoff_mm": round(total_q, 2),
            "runoff_coefficient": round(total_q / total_p, 4) if total_p else 0.0,
            "amc_days": amc_days, "days": len(days)}
