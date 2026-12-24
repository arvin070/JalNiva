"""M13 multi-criteria decision analysis: AHP weighting and TOPSIS ranking (pure functions).

AHP (Saaty 1980): weights are the normalised principal eigenvector of a reciprocal
pairwise-comparison matrix (values 1/9…9). Consistency ratio CR = CI / RI with
CI = (λmax − n)/(n − 1); CR ≤ 0.10 is the conventional acceptance limit.

TOPSIS (Hwang & Yoon 1981): normalise, weight, measure distance to the ideal and
anti-ideal alternatives; closeness = d⁻ / (d⁺ + d⁻) ∈ [0, 1], reported × 100.
"""

from typing import Any

import numpy as np

from app.core.exceptions import ValidationAppError

# Saaty's random consistency index by matrix size.
RANDOM_INDEX = {1: 0.0, 2: 0.0, 3: 0.58, 4: 0.90, 5: 1.12, 6: 1.24, 7: 1.32, 8: 1.41,
                9: 1.45, 10: 1.49, 11: 1.51, 12: 1.48, 13: 1.56, 14: 1.57, 15: 1.59}


def ahp(matrix: list[list[float]], criteria: list[str]) -> dict[str, Any]:
    a = np.array(matrix, dtype=float)
    n = len(criteria)
    if a.shape != (n, n):
        raise ValidationAppError(f"Matrix must be {n}×{n} for {n} criteria")
    if np.any(a <= 0):
        raise ValidationAppError("All pairwise values must be positive")
    if np.any((a < 1 / 9 - 1e-9) | (a > 9 + 1e-9)):
        raise ValidationAppError("Pairwise values must lie on Saaty's 1/9–9 scale")
    if not np.allclose(np.diag(a), 1):
        raise ValidationAppError("The diagonal must be 1")
    if not np.allclose(a * a.T, 1, atol=1e-3):
        raise ValidationAppError("The matrix must be reciprocal (a_ji = 1 / a_ij)")
    vals, vecs = np.linalg.eig(a)
    k = int(np.argmax(vals.real))
    w = np.abs(vecs[:, k].real)
    w = w / w.sum()
    lam = float(vals[k].real)
    ci = (lam - n) / (n - 1) if n > 2 else 0.0
    ri = RANDOM_INDEX.get(n, 1.59)
    cr = ci / ri if ri else 0.0
    return {"weights": {c: round(float(x), 6) for c, x in zip(criteria, w, strict=True)},
            "lambda_max": round(lam, 6), "consistency_index": round(ci, 6),
            "random_index": ri, "consistency_ratio": round(cr, 6),
            "consistent": cr <= 0.10, "method": "AHP principal eigenvector (Saaty)"}


def normalise_weights(weights: dict[str, float]) -> dict[str, float]:
    if any(v < 0 for v in weights.values()):
        raise ValidationAppError("Weights must be non-negative")
    total = sum(weights.values())
    if total <= 0:
        raise ValidationAppError("Weights must not all be zero")
    return {k: v / total for k, v in weights.items()}


def topsis(x: np.ndarray, w: np.ndarray, benefit: np.ndarray, normalization: str = "vector"
           ) -> dict[str, np.ndarray]:
    """x: m alternatives × n criteria (complete), w sums to 1, benefit[j] True/False."""
    x = x.astype(float)
    if normalization == "vector":
        norm = np.sqrt((x ** 2).sum(axis=0))
        r = np.divide(x, norm, out=np.zeros_like(x), where=norm > 0)
    elif normalization == "minmax":
        lo, hi = x.min(axis=0), x.max(axis=0)
        span = hi - lo
        r = np.divide(x - lo, span, out=np.full_like(x, 0.5), where=span > 0)
    else:
        raise ValidationAppError("normalization must be 'vector' or 'minmax'")
    v = r * w
    ideal = np.where(benefit, v.max(axis=0), v.min(axis=0))
    anti = np.where(benefit, v.min(axis=0), v.max(axis=0))
    d_plus = np.sqrt(((v - ideal) ** 2).sum(axis=1))
    d_minus = np.sqrt(((v - anti) ** 2).sum(axis=1))
    denom = d_plus + d_minus
    closeness = np.divide(d_minus, denom, out=np.full(len(x), 0.5), where=denom > 0)
    # Contributions: benefit-oriented min–max position × weight, in points of 100
    # (they sum to a weighted-sum score shown alongside TOPSIS).
    lo, hi = x.min(axis=0), x.max(axis=0)
    span = hi - lo
    pos = np.divide(x - lo, span, out=np.full_like(x, 0.5), where=span > 0)
    pos = np.where(benefit, pos, 1 - pos)
    return {"closeness": closeness, "contributions": 100 * pos * w, "d_plus": d_plus,
            "d_minus": d_minus}


def ranks(scores: np.ndarray) -> np.ndarray:
    """1 = best; ties share the better rank."""
    order = (-scores).argsort(kind="stable")
    rk = np.empty(len(scores), int)
    prev, current = None, 0
    for pos, i in enumerate(order, start=1):
        if prev is None or not np.isclose(scores[i], prev):
            current = pos
        rk[i] = current
        prev = scores[i]
    return rk


def spearman(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) < 2:
        return 1.0
    ra, rb = a - a.mean(), b - b.mean()
    den = np.sqrt((ra ** 2).sum() * (rb ** 2).sum())
    return float((ra * rb).sum() / den) if den else 1.0


def sensitivity(x, w, benefit, names: list[str], normalization: str, pct: float
                ) -> dict[str, Any]:
    """Change each weight by ±pct (others rescaled to keep the sum 1) and record how the
    ranking moves."""
    base = ranks(topsis(x, w, benefit, normalization)["closeness"])
    cases, max_shift = [], np.zeros(len(x), int)
    for j, name in enumerate(names):
        for sign in (-1, 1):
            w2 = w.copy()
            w2[j] = max(0.0, w[j] * (1 + sign * pct / 100))
            rest = [k for k in range(len(w)) if k != j]
            if w[rest].sum() > 0:
                w2[rest] = w[rest] * (1 - w2[j]) / w[rest].sum()
            rk = ranks(topsis(x, w2, benefit, normalization)["closeness"])
            shift = np.abs(rk - base)
            max_shift = np.maximum(max_shift, shift)
            cases.append({"criterion": name, "change_pct": sign * pct,
                          "spearman_rho": round(spearman(base.astype(float), rk.astype(float)), 4),
                          "max_rank_shift": int(shift.max()),
                          "top_unchanged": bool(np.argmin(rk) == np.argmin(base))})
    return {"cases": cases, "max_rank_shift_per_alternative": max_shift.tolist(),
            "stable": all(c["top_unchanged"] for c in cases)}
