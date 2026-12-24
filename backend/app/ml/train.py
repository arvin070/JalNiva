"""M14 model training on VERIFIED outcome labels with spatially blocked validation.

Spatial blocking: sites are grouped into square blocks (default 2 km); folds hold out
whole blocks so nearby, similar sites never sit on both sides of a split. This measures
transfer to new areas better than random splits, but it is still cross-validation on the
same labels, not independent field validation.
"""

import io
from typing import Any

import joblib
import numpy as np
import shap
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, brier_score_loss, f1_score, roc_auc_score
from sklearn.model_selection import GroupKFold
from xgboost import XGBClassifier

from app.core.exceptions import ValidationAppError
from app.ml.features import FEATURES

MIN_LABELS_FLOOR, MIN_PER_CLASS_FLOOR = 30, 8


def make_model(algorithm: str, seed: int = 42):
    if algorithm == "random_forest":
        return RandomForestClassifier(n_estimators=300, min_samples_leaf=2, random_state=seed,
                                      n_jobs=1)
    if algorithm == "xgboost":
        return XGBClassifier(n_estimators=300, max_depth=3, learning_rate=0.05,
                             subsample=0.9, colsample_bytree=0.9, random_state=seed,
                             n_jobs=1, eval_metric="logloss")
    raise ValidationAppError("algorithm must be random_forest or xgboost")


def spatial_blocks(xy: np.ndarray, block_m: float) -> np.ndarray:
    keys = [f"{int(x // block_m)}:{int(y // block_m)}" for x, y in xy]
    uniq = {k: i for i, k in enumerate(sorted(set(keys)))}
    return np.array([uniq[k] for k in keys])


def check_sufficient(y: np.ndarray, min_labels: int, min_per_class: int) -> None:
    min_labels, min_per_class = max(min_labels, MIN_LABELS_FLOOR), max(min_per_class,
                                                                         MIN_PER_CLASS_FLOOR)
    pos, neg = int(y.sum()), int(len(y) - y.sum())
    if len(y) < min_labels or min(pos, neg) < min_per_class:
        raise ValidationAppError(
            "Not enough verified outcome labels to train a model; the M13 ranking remains "
            "the baseline", details={"labels": len(y), "successful": pos, "unsuccessful": neg,
                                     "required_total": min_labels,
                                     "required_per_class": min_per_class})


def train(x: np.ndarray, y: np.ndarray, xy: np.ndarray, *, algorithm: str, block_m: float,
          folds: int) -> dict[str, Any]:
    groups = spatial_blocks(xy, block_m)
    n_groups = len(set(groups))
    if n_groups < 3:
        raise ValidationAppError(f"Labels fall in {n_groups} spatial blocks of {block_m:g} m; "
                                 "at least 3 are needed for spatial validation")
    k = min(folds, n_groups)
    per_fold = []
    for i, (tr, te) in enumerate(GroupKFold(n_splits=k).split(x, y, groups)):
        if len(set(y[tr])) < 2:
            continue
        m = make_model(algorithm)
        m.fit(x[tr], y[tr])
        p = m.predict_proba(x[te])[:, 1]
        rec = {"fold": i, "test_size": int(len(te)), "test_blocks": int(len(set(groups[te]))),
               "accuracy": float(accuracy_score(y[te], p >= 0.5)),
               "f1": float(f1_score(y[te], p >= 0.5, zero_division=0)),
               "brier": float(brier_score_loss(y[te], p))}
        if len(set(y[te])) == 2:
            rec["roc_auc"] = float(roc_auc_score(y[te], p))
        per_fold.append(rec)
    if not per_fold:
        raise ValidationAppError("No usable validation fold (each needs both classes in training)")
    summary = {}
    for key in ("accuracy", "f1", "brier", "roc_auc"):
        vals = [f[key] for f in per_fold if key in f]
        if vals:
            summary[key] = {"mean": round(float(np.mean(vals)), 4),
                            "std": round(float(np.std(vals)), 4), "folds": len(vals)}
    final = make_model(algorithm)
    final.fit(x, y)
    explainer = shap.TreeExplainer(final)
    sv = explainer.shap_values(x)
    sv = _positive_class(sv)
    shap_mean = np.abs(sv).mean(axis=0)
    importance = {"model": {f: round(float(v), 6) for f, v in
                            zip(FEATURES, final.feature_importances_, strict=True)},
                  "mean_abs_shap": {f: round(float(v), 6) for f, v in
                                    zip(FEATURES, shap_mean, strict=True)}}
    buf = io.BytesIO()
    joblib.dump(final, buf)
    return {"model_bytes": buf.getvalue(), "metrics": {"per_fold": per_fold, "summary": summary,
                                                       "validation": "spatially blocked "
                                                       "group k-fold cross-validation",
                                                       "caution": "Cross-validation on the "
                                                       "same verified labels; not independent "
                                                       "field validation."},
            "importance": importance,
            "training": {"labels": int(len(y)), "successful": int(y.sum()),
                         "block_size_m": block_m, "blocks": n_groups, "folds": k}}


def _positive_class(sv) -> np.ndarray:
    """SHAP returns per-class arrays for some models; keep the 'successful' class."""
    if isinstance(sv, list):
        return np.asarray(sv[1])
    sv = np.asarray(sv)
    return sv[..., 1] if sv.ndim == 3 else sv


def predict(model, x: np.ndarray) -> dict[str, np.ndarray]:
    p = model.predict_proba(x)[:, 1]
    if hasattr(model, "estimators_"):  # random forest: spread across trees
        tree_p = np.stack([t.predict_proba(x)[:, 1] for t in model.estimators_])
        spread = tree_p.std(axis=0)
    else:  # xgboost: binomial standard error of the probability
        spread = np.sqrt(p * (1 - p))
    sv = _positive_class(shap.TreeExplainer(model).shap_values(x))
    return {"probability": p, "spread": spread, "shap": sv}
