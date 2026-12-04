"""R3 (external review, group 1), frozen Layer C, no retraining, no network.

  mc1   Platform-list sensitivity. The two rank columns of the production model are recomputed
        under four platform lists and the frozen model is rescored:
          V0 current list (2026-11-06; reproduces the paper),
          V1 feed-derived list rebuilt WITHOUT any feed entry whose host occurs in an evaluation
             set (validation, test, PhreshPhish, Vietnamese, stored pages, live runs),
          V2 hand-made lists only (no feed-derived platforms),
          V3 no tenant rule at all (every URL gets the rank of its registrable domain).
  mc4   Stacking check: validation/test scored with a single cross-fitted BiLSTM (model A or B)
        instead of the mean of both; score distributions of train (out-of-fold) vs val/test.
  mc5   Operating points: ROC/PR summaries and miss rate at matched clearing rates for Layer C,
        Layer C without rank and the URL baselines; expected-cost table over prevalences.
  mc6   Permutations: unconditional, within-band and conditional (structure) rank permutations
        with 200 repetitions; Holm correction for the confirmatory comparisons.

Run:  python r3_group1.py <repo root> <cache dir> [steps] -> ../results/r3_group1.json"""
import gzip, json, sys
from collections import defaultdict
from pathlib import Path
import numpy as np, pandas as pd
from sklearn.metrics import roc_auc_score, average_precision_score

ROOT, OUT = Path(sys.argv[1]), Path(sys.argv[2])
STEPS = sys.argv[3:] or ["mc1", "mc4", "mc5", "mc6"]
sys.argv = sys.argv[:3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import r2_analyses as r2  # noqa: E402
r1 = r2.r1
from url_classifier import host_features as hf  # noqa: E402
import typosquatting.paas_domains as P  # noqa: E402
from url_utils import registrable_domain, host_of, normalize_url  # noqa: E402

import os
RESULTS = Path(__file__).resolve().parents[1] / "results" / os.environ.get("R3_OUT", "r3_group1.json")
RNG = np.random.default_rng(2027)
EVAL = ("test", "phreshphish", "vi")


def eval_hosts(D) -> set[str]:
    hosts = set()
    for s in ("val", *EVAL):
        hosts |= {host_of(u) for u in D[s]["url"]}
    for f in ("dataset/external/layer_d_test.csv", "dataset/external/layer_d_dev.csv"):
        p = ROOT / f
        if p.exists():
            hosts |= {host_of(u) for u in pd.read_csv(p).url}
    for f in ("experiments/reports/paper_experiments/results/e1_live.json", "experiments/reports/paper_experiments/results/e1b_live.json"):
        p = ROOT / f
        if p.exists():
            txt = p.read_text()
            import re
            hosts |= {host_of(u) for u in re.findall(r'https?://[^"\s]+', txt)}
    return {h.lower().removeprefix("www.") for h in hosts if h}


def build_platforms(exclude_hosts: set[str]) -> set[str]:
    """blocklist/platforms.build_abused_platforms, but skipping feed entries on excluded hosts and
    returning the set instead of writing the production file."""
    from blocklist.updater import BLOCKLIST_DIR, FEEDS, TRANCO_PATH
    from blocklist.platforms import MIN_TENANTS, _path_tenant
    from typosquatting.paas_domains import USER_CONTENT_HOSTS
    popular = set()
    with TRANCO_PATH.open(encoding="utf-8") as f:
        popular = {ln.rstrip().split(",", 1)[-1] for ln in f}
    tenants = defaultdict(set)
    for name in FEEDS:
        p = BLOCKLIST_DIR / f"{name}.txt.gz"
        if not p.exists():
            continue
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for u in f:
                u = u.strip()
                if not u:
                    continue
                host = u.split("/", 1)[0].split("?", 1)[0].split(":", 1)[0]
                if host.lower().removeprefix("www.") in exclude_hosts:
                    continue
                rd = registrable_domain(host)
                if rd not in popular or host in USER_CONTENT_HOSTS:
                    continue
                tenants[rd].add(host if host not in (rd, "www." + rd) else _path_tenant(u))
    return {d for d, t in tenants.items() if len(t) >= MIN_TENANTS}


def rank_cols(urls, platforms: set[str] | None, tenant_rule: bool = True) -> np.ndarray:
    orig = P.is_abused_platform
    P.is_abused_platform = (lambda d: d.lower().strip(".") in platforms) if platforms is not None else orig
    try:
        if tenant_rule:
            v = np.array([hf.host_feature_vector(u, {})[:2] for u in urls], dtype=np.float32)
        else:
            rank = hf._tranco_rank()
            r = [rank.get(registrable_domain(host_of(u))) for u in urls]
            v = np.array([[np.log10(x) if x else np.nan, float(x is not None)] for x in r], dtype=np.float32)
    finally:
        P.is_abused_platform = orig
    return v


def summarize(d, X):
    y = d["y"]; s = r2.sc(X); cl = r1.gate_clean(d, s, X, r1.SEG_THR)
    ranked = d["band"] != "G4"
    ph, cn = y == 1, y == 0
    return {"roc_auc": round(float(roc_auc_score(y, s)), 4), **r1.rates(y, cl),
            "misses_ranked": int((cl & ph & ranked).sum()),
            "ranked_share_cleared_clean": round(100 * float((cl & cn & ranked).sum() / max(1, (cl & cn).sum())), 2)}


def step_mc1(D):
    ex = eval_hosts(D)
    v1 = build_platforms(ex)
    v1_all = build_platforms(set())
    cur = set(P._abused_platforms())
    out = {"n_eval_hosts_excluded": len(ex), "n_current": len(cur), "n_rebuilt_no_exclusion": len(v1_all),
           "n_V1": len(v1), "V1_minus_current": len(v1 - cur), "current_minus_V1": len(cur - v1),
           "dropped_examples": sorted(cur - v1)[:15]}
    (OUT / "platforms_V1.txt").write_text("\n".join(sorted(v1)))
    variants = {"V0_current": (None, True), "V1_eval_hosts_excluded": (v1, True),
                "V2_hand_lists_only": (set(), True), "V3_no_tenant_rule": (None, False)}
    for s in EVAL:
        d = D[s]; res = {}
        for name, (pl, rule) in variants.items():
            X = d["X"].copy()
            if not (name == "V0_current"):
                X[:, 72:74] = rank_cols(list(d["url"]), pl, rule)
            res[name] = summarize(d, X)
        out[s] = res
    # validation refit of thresholds under V1 (the list would also change the fit)
    v = D["val"]; Xv = v["X"].copy(); Xv[:, 72:74] = rank_cols(list(v["url"]), v1, True)
    m = ~v["B"]; segv = r1.segment(Xv[:, 72], v["bare"], v["apex"]); scv = r2.sc(Xv)
    thr = r1.fit_thresholds(segv[m], scv[m], v["y"][m], v["verified"][m], int((v["y"] == 0).sum()), 3, 0.5)
    out["V1_refit"] = {}
    for s in EVAL:
        d = D[s]; X = d["X"].copy(); X[:, 72:74] = rank_cols(list(d["url"]), v1, True)
        sc_ = r2.sc(X); cl = r1.gate_clean(d, sc_, X, thr)
        ranked = d["band"] != "G4"; y = d["y"]
        out["V1_refit"][s] = {**r1.rates(y, cl), "misses_ranked": int((cl & (y == 1) & ranked).sum()),
                              "ranked_share_cleared_clean": round(100 * float((cl & (y == 0) & ranked).sum() / max(1, (cl & (y == 0)).sum())), 2)}
    return out



def _single_dl(urls, which):
    import torch
    from url_classifier import predict
    from url_classifier.model import encode_inputs
    dls, _, _, cfg = predict._load()
    m = dls[which]; out = []
    for i in range(0, len(urls), 4096):
        c, w = (torch.from_numpy(a) for a in encode_inputs(cfg.get("dl_arch"), urls[i:i + 4096]))
        with torch.no_grad():
            out.append(torch.sigmoid(m(c, w)).numpy())
    return np.concatenate(out).astype(np.float32)


def step_mc4(D):
    """Stacking check: replace the mean BiLSTM score by a single model's score."""
    from scipy.stats import ks_2samp
    dl = np.load(ROOT / "experiments/model_artifacts/layer_c_selection/scores_bilstm.npz")
    out = {"score_quantiles_q01_q50_q99": {}}
    sc_single = {}
    for s in ("val", *EVAL):
        sc_single[s] = {}
        for k, name in ((0, "A"), (1, "B")):
            f = OUT / f"mc4_dl{name}_{s}.npy"
            if not f.exists():
                np.save(f, _single_dl(list(D[s]["url"]), k))
            sc_single[s][name] = np.load(f)
    tr = dl["train"]
    q = lambda a: [round(float(x), 5) for x in np.quantile(a, [0.01, 0.5, 0.99])]
    out["score_quantiles_q01_q50_q99"] = {"train_oof": q(tr), "val_mean": q(D["val"]["X"][:, -1]),
                                          "val_A": q(sc_single["val"]["A"]), "val_B": q(sc_single["val"]["B"])}
    out["ks_train_oof_vs_val"] = {k: round(float(ks_2samp(tr, v).statistic), 4) for k, v in
                                 (("mean", D["val"]["X"][:, -1]), ("A", sc_single["val"]["A"]), ("B", sc_single["val"]["B"]))}
    for name in ("A", "B"):
        v = D["val"]; Xv = v["X"].copy(); Xv[:, -1] = sc_single["val"][name]
        m = ~v["B"]; segv = r1.segment(Xv[:, 72], v["bare"], v["apex"]); scv = r2.sc(Xv)
        thr = r1.fit_thresholds(segv[m], scv[m], v["y"][m], v["verified"][m], int((v["y"] == 0).sum()), 3, 0.5)
        res = {}
        for s in EVAL:
            d = D[s]; X = d["X"].copy(); X[:, -1] = sc_single[s][name]
            sc_ = r2.sc(X); cl = r1.gate_clean(d, sc_, X, thr); y = d["y"]; ranked = d["band"] != "G4"
            res[s] = {"roc_auc": round(float(roc_auc_score(y, sc_)), 4), **r1.rates(y, cl),
                      "misses_ranked": int((cl & (y == 1) & ranked).sum()),
                      "ranked_share_cleared_clean": round(100 * float((cl & (y == 0) & ranked).sum() / max(1, (cl & (y == 0)).sum())), 2)}
        out[f"single_{name}_refit"] = res
    return out



def step_mc5(D):
    """ROC/PR and miss rate at matched clearing on each evaluation set; expected-cost table."""
    names = ["layer_c_no_tranco", "bilstm", "char_cnn", "urlnet", "lightgbm_lex", "lightgbm_host"]
    base = {k: np.load(ROOT / f"experiments/model_artifacts/baselines/{k}.npz") for k in names if (ROOT / f"experiments/model_artifacts/baselines/{k}.npz").exists()}
    out = {}
    for s in EVAL:
        d = D[s]; y = d["y"]; scores = {"layer_c": r2.sc(d["X"]), **{k: v[s] for k, v in base.items()}}
        res = {}
        for k, sc_ in scores.items():
            r = {"roc_auc": round(float(roc_auc_score(y, sc_)), 4), "pr_auc": round(float(average_precision_score(y, sc_)), 4)}
            cl_sc = np.sort(sc_[y == 0])
            for c in (0.3, 0.5, 0.7):
                t = cl_sc[int(np.ceil(c * len(cl_sc))) - 1] + 1e-12   # clears share c of this set's clean URLs
                r[f"miss_pct_at_clear_{int(c*100)}"] = round(100 * float((sc_[y == 1] < t).mean()), 3)
            res[k] = r
        out[s] = res
    # expected cost of the production gate (B+C) per 1,000 clicks, by prevalence
    cost = {}
    for s in EVAL:
        d = D[s]; rr = r1.rates(d["y"], r1.gate_clean(d, r2.sc(d["X"]), d["X"], r1.SEG_THR))
        mr, cr = rr["miss_pct"] / 100, rr["cleared_pct"] / 100
        cost[s] = {f"prev_{p}": {"llm_calls_per_1000": round(1000 * ((1 - p) * (1 - cr) + p * (1 - mr)), 1),
                                 "gate_misses_per_1000": round(1000 * p * mr, 4)} for p in (0.001, 0.01, 0.05)}
    out["expected_cost_gate"] = cost
    return out


def holm(ps):
    order = np.argsort(ps); adj = np.empty(len(ps)); run = 0.0
    for i, j in enumerate(order):
        run = max(run, min(1.0, (len(ps) - i) * ps[j])); adj[j] = run
    return [round(float(a), 4) for a in adj]


def step_mc6(D, n=200):
    out = {}
    for s in EVAL:
        d = D[s]; y = d["y"]; X0 = d["X"]; key = r2.structure_key(d); res = {}
        for kind in ("global", "within_band", "within_structure"):
            vals = []
            for _ in range(n):
                X = X0.copy()
                if kind == "global":
                    X[:, 72:74] = X0[RNG.permutation(len(y)), 72:74]
                else:
                    grp = d["band"] if kind == "within_band" else key
                    for g in np.unique(grp):
                        idx = np.flatnonzero(grp == g); X[idx, 72:74] = X0[RNG.permutation(idx), 72:74]
                sc_ = r2.sc(X)
                vals.append([roc_auc_score(y, sc_), r1.rates(y, r1.gate_clean(d, sc_, X, r1.SEG_THR))["missed"]])
            a = np.array(vals)
            res[kind] = {"n": n, "roc_auc_mean": round(float(a[:, 0].mean()), 4),
                         "roc_auc_95": [round(float(x), 4) for x in np.percentile(a[:, 0], [2.5, 97.5])],
                         "missed_mean": round(float(a[:, 1].mean()), 1),
                         "missed_95": [int(x) for x in np.percentile(a[:, 1], [2.5, 97.5])]}
        out[s] = res
    # Holm over the confirmatory family: E6 domain-level AUC differences (bootstrap, 0 of 1000
    # replicates <= 0 -> p < 1/1001) and the four same-source review comparisons
    fam = {"E6_PP_no_rank_minus_rank": 1 / 1001, "E6_VN_no_rank_minus_rank": 1 / 1001,
           "review_live_VN": 0.0121, "review_gate_test": 0.0129, "review_gate_PP": 0.3806, "review_gate_VN": 0.1147}
    out["holm"] = dict(zip(fam, holm(np.array(list(fam.values())))))
    return out



def _train_frame():
    df = pd.read_csv(ROOT / "dataset/urls/urls_labeled.csv")
    tr = df[df.split == "train"].reset_index(drop=True)
    noisy = set(pd.read_csv(ROOT / "dataset/urls/noisy_labels.csv").url)
    tr = tr[~tr.url.isin(noisy)].reset_index(drop=True)
    return tr


def _fit_xgb(Xtr, ytr, Xva, yva, seed=42):
    import xgboost as xgb
    m = xgb.XGBClassifier(n_estimators=2000, max_depth=8, learning_rate=0.05, subsample=0.9,
                          colsample_bytree=0.8, min_child_weight=2, tree_method="hist", device="cpu",
                          eval_metric="auc", early_stopping_rounds=80, random_state=seed)
    m.fit(Xtr, ytr, eval_set=[(Xva, yva)], verbose=False)
    return m


def _evaluate(model, D, Xs, tag):
    from url_classifier.features import feature_matrix  # noqa: F401  (import check only)
    sc = lambda X: model.predict_proba(X)[:, 1]
    v = D["val"]; Xv = Xs["val"]; m = ~v["B"]
    segv = r1.segment(Xv[:, 72], v["bare"], v["apex"]); scv = sc(Xv)
    thr = r1.fit_thresholds(segv[m], scv[m], v["y"][m], v["verified"][m], int((v["y"] == 0).sum()), 3, 0.5)
    out = {"val_roc_auc": round(float(roc_auc_score(v["y"], scv)), 4), "best_iteration": int(model.best_iteration)}
    for s in EVAL:
        d = D[s]; X = Xs[s]; y = d["y"]; s_ = sc(X); cl = r1.gate_clean(d, s_, X, thr); ranked = d["band"] != "G4"
        # domain-level popularity-matched ROC-AUC, 200 draws
        df = pd.DataFrame({"y": y, "rd": d["rd"], "band": d["band"]})
        groups = {}
        for (b, c), g in df.groupby(["band", "y"]):
            groups[(b, c)] = [ix.to_numpy() for _, ix in g.groupby("rd").groups.items()]
        aucs = [r2._matched_once(d, groups, {"m": s_})["m"] for _ in range(200)]
        out[s] = {"roc_auc": round(float(roc_auc_score(y, s_)), 4), **r1.rates(y, cl),
                  "misses_ranked": int((cl & (y == 1) & ranked).sum()),
                  "ranked_share_cleared_clean": round(100 * float((cl & (y == 0) & ranked).sum() / max(1, (cl & (y == 0)).sum())), 2),
                  "matched_domain_auc": [round(float(np.mean(aucs)), 3), round(float(np.percentile(aucs, 2.5)), 3), round(float(np.percentile(aucs, 97.5)), 3)]}
    return out


def step_retrain(D):
    """Retrain the XGBoost combiner (BiLSTMs unchanged) with (a) the original training features,
    as a reproduction check, and (b) rank columns from the platform list V1 that excludes every
    evaluation host. Thresholds are refitted on validation for each model."""
    from url_classifier.features import feature_matrix
    tr = _train_frame()
    b = np.load(ROOT / "experiments/model_artifacts/layer_c_selection/base_tranco_train.npz")
    dl = np.load(ROOT / "experiments/model_artifacts/layer_c_selection/scores_bilstm.npz")["train"]
    assert len(tr) == len(b["hand"]) == len(dl), (len(tr), len(b["hand"]), len(dl))
    chk = np.asarray(feature_matrix(tr.url.iloc[:300].tolist()), dtype=np.float32)
    align = float(np.nanmax(np.abs(chk - b["hand"][:300])))
    ytr = (tr.label == "phishing").astype(int).to_numpy()
    out = {"n_train": int(len(tr)), "alignment_max_abs_diff_first300": align}
    Xtr0 = np.hstack([b["hand"], b["hostx"], dl[:, None]]).astype(np.float32)
    Xs0 = {s: D[s]["X"] for s in ("val", *EVAL)}
    m0 = _fit_xgb(Xtr0, ytr, Xs0["val"], D["val"]["y"])
    out["reproduction"] = _evaluate(m0, D, Xs0, "orig")
    v1 = set((OUT / "platforms_V1.txt").read_text().split())
    Xtr1 = Xtr0.copy(); Xtr1[:, 72:74] = rank_cols(tr.url.tolist(), v1, True)
    Xs1 = {}
    for s in ("val", *EVAL):
        X = D[s]["X"].copy(); X[:, 72:74] = rank_cols(list(D[s]["url"]), v1, True); Xs1[s] = X
    m1 = _fit_xgb(Xtr1, ytr, Xs1["val"], D["val"]["y"])
    m1.save_model(str(OUT / "ml_host_V1.json"))
    out["retrained_V1"] = _evaluate(m1, D, Xs1, "V1")
    return out


if __name__ == "__main__":
    D = r2.load()
    res = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    for st in STEPS:
        if f"step_{st}" not in globals():
            continue
        res[st] = globals()[f"step_{st}"](D)
        print(st, json.dumps(res[st])[:3500], flush=True)
        RESULTS.write_text(json.dumps(res, indent=1))
