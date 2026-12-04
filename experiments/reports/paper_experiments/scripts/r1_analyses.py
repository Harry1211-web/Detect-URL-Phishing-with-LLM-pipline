"""R1 (reviewer round 1, post hoc): analyses run on the frozen production Layer C, no network, no LLM.

  check   B+C gate recomputed from stored features (must match E0: test 12, PhreshPhish 43, VN 15)
  rank    MC3: rank-only scorer, permutation of the two Tranco features (global and within band),
          counterfactual ranks (every URL set to unranked / rank 5k / 50k / 300k)
  match   MC4: domain-level popularity-matched evaluation (one URL per registrable domain)
  thresh  MC7: segment thresholds refitted with miss weights 1/2/3/5/10 and clean floors 0.3-0.7,
          and one global threshold at the production floor
  cascade MC5.2: URL-only gate vs LLM-only vs gate -> LLM on the 2,004 stored pages

Run:  python r1_analyses.py <repo root with src/ dataset/> <cache dir> [step ...]
Features: experiments/model_artifacts/layer_c_selection/base_tranco_<set>.npz (72 lexical + 2 Tranco) and
scores_bilstm.npz (out-of-fold BiLSTM score); model: src/url_classifier/weights/ml_host.json.
Results -> ../results/r1.json"""
import json, sys
from pathlib import Path
import numpy as np, pandas as pd, xgboost as xgb
from sklearn.metrics import roc_auc_score, average_precision_score

ROOT, OUT = Path(sys.argv[1]), Path(sys.argv[2])
STEPS = sys.argv[3:] or ["check", "rank", "match", "thresh", "cascade"]
RESULTS = Path(__file__).resolve().parents[1] / "results" / "r1.json"
sys.path.insert(0, str(ROOT / "src"))
from url_classifier import host_features as hf
import typosquatting.typosquatting as ts
from typosquatting.typosquatting import check_typosquatting_deep
from url_utils import registrable_domain, host_of

# Layer B reads a plain Tranco csv; always use the list pinned with the model (the training list),
# not data/tranco_top1m.csv, which the updater refreshes (the 2026-11-06 list changes B+C misses)
if True:
    import gzip
    plain = OUT / "tranco_top1m.csv"
    if not plain.exists():
        OUT.mkdir(parents=True, exist_ok=True)
        plain.write_bytes(gzip.open(hf.PINNED_TRANCO_PATH).read())
    ts.TRANCO_PATH = plain

SETS = ("val", "test", "phreshphish", "vi")
CFG = json.loads((ROOT / "src/url_classifier/weights/config.json").read_text())
SEG_THR = CFG["segment_thresholds"]
RNG = np.random.default_rng(42)
N_DRAWS = 200


# ---------------------------------------------------------------- data
def load() -> dict:
    lc = np.load(ROOT / "experiments/model_artifacts/baselines/layer_c.npz")
    dl = np.load(ROOT / "experiments/model_artifacts/layer_c_selection/scores_bilstm.npz")
    df = pd.read_csv(ROOT / "dataset/urls/urls_labeled.csv")
    va = df[df.split == "val"].reset_index(drop=True)
    rank = hf._tranco_rank()
    D = {}
    for s in SETS:
        urls = va.url.to_numpy() if s == "val" else lc[f"url_{s}"]
        y = lc[f"y_{s}"]
        if s == "val":
            assert ((va.label == "phishing").astype(int).to_numpy() == y).all()
        # exact production host-branch matrix (72 lexical, log rank, in-Tranco, mean dl_a/dl_b score)
        xf = OUT / f"r1_X_{s}.npy"
        if not xf.exists():
            from url_classifier import predict
            u = list(urls)
            parts = [predict._matrices(u[i:i + 4096], [hf.NO_LOOKUP] * len(u[i:i + 4096]))[1]
                     for i in range(0, len(u), 4096)]
            OUT.mkdir(parents=True, exist_ok=True); np.save(xf, np.vstack(parts).astype(np.float32))
        D[s] = {"X": np.load(xf), "y": y, "url": urls}
        D[s]["verified"] = (va.source.str.contains("phishtank|openphish", case=False).to_numpy()
                            if s == "val" and "source" in va.columns else np.zeros(len(y), bool))
        cache = OUT / f"r1_meta_{s}.csv"
        if cache.exists():
            m = pd.read_csv(cache)
        else:
            u = list(urls)
            m = pd.DataFrame({
                "B": [check_typosquatting_deep(x)["flag"] is True for x in u],
                "bare": [hf.is_bare(x) for x in u],
                "rd": [registrable_domain(x) for x in u],
                "apex": [host_of(x) in (registrable_domain(x), "www." + registrable_domain(x)) for x in u]})
            m["rd_rank"] = [rank.get(d) for d in m.rd]
            OUT.mkdir(parents=True, exist_ok=True); m.to_csv(cache, index=False)
        for c in m.columns:
            D[s][c] = m[c].to_numpy()
        r = D[s]["rd_rank"].astype(float)
        D[s]["band"] = np.where(np.isnan(r), "G4", np.where(r <= 1e4, "G1", np.where(r <= 1e5, "G2", "G3")))
    return D


# Loaded as production does (predict._load_ml): XGBClassifier predicts with the early-stopping
# best iteration, a raw Booster with all trees, which shifts scores by up to 0.07
MODEL = xgb.XGBClassifier(); MODEL.load_model(str(ROOT / "src/url_classifier/weights/ml_host.json"))
MODEL.set_params(device="cpu")


def score(X: np.ndarray) -> np.ndarray:
    return MODEL.predict_proba(X)[:, 1]


def segment(log_rank: np.ndarray, bare: np.ndarray, apex: np.ndarray) -> np.ndarray:
    """Same buckets as host_features.segment_of in the production (no-lookup) setting."""
    shape = np.where(bare, "bare", "path")
    ranked = ~np.isnan(log_rank)
    bucket = np.where(ranked & bare & ~apex, "ranked_sub",
              np.where(ranked & (log_rank <= 4), "top10k",
              np.where(ranked & (log_rank <= 5), "top100k",
              np.where(ranked, "ranked", "other"))))
    return np.char.add(np.char.add("host_", bucket.astype(str)), np.char.add("_", shape))


def gate_clean(d: dict, sc: np.ndarray, X: np.ndarray, thr: dict | float) -> np.ndarray:
    """B+C clears: not flagged by Layer B and score below the segment (or global) threshold."""
    if isinstance(thr, float):
        t = np.full(len(sc), thr)
    else:
        seg = segment(X[:, 72], d["bare"], d["apex"])
        t = np.array([thr.get(s, 0.0) for s in seg])
    return ~d["B"] & (sc < t)


def rates(y: np.ndarray, cleared: np.ndarray) -> dict:
    ph, cl = y == 1, y == 0
    return {"missed": int((ph & cleared).sum()), "n_ph": int(ph.sum()),
            "miss_pct": round(100 * float((ph & cleared).sum()) / max(1, ph.sum()), 3),
            "cleared_pct": round(100 * float((cl & cleared).sum()) / max(1, cl.sum()), 2)}


def aucs(y, s) -> dict:
    if y.all() or not y.any():
        return {}
    return {"roc_auc": round(float(roc_auc_score(y, s)), 4), "pr_auc": round(float(average_precision_score(y, s)), 4)}


def common_threshold(sc_val: np.ndarray, y_val: np.ndarray) -> float:
    """Lowest score that clears >= 50 % of validation clean URLs (the paper's common rule)."""
    return float(np.quantile(sc_val[y_val == 0], 0.5, method="higher")) + 1e-12


# ---------------------------------------------------------------- steps
def step_check(D):
    out = {}
    for s in ("test", "phreshphish", "vi"):
        d = D[s]; sc = score(d["X"])
        out[s] = rates(d["y"], gate_clean(d, sc, d["X"], SEG_THR))
    return out


def step_rank(D):
    out = {}
    t_common = common_threshold(score(D["val"]["X"]), D["val"]["y"])
    out["common_threshold"] = t_common
    for s in ("test", "phreshphish", "vi"):
        d = D[s]; y = d["y"]; X0 = d["X"]; sc0 = score(X0); r = {}
        r["original"] = {**aucs(y, sc0), "common": rates(y, sc0 < t_common),
                         "gate": rates(y, gate_clean(d, sc0, X0, SEG_THR))}
        # rank-only scorer: unranked highest, then larger log rank = more suspicious (no training;
        # any model monotone in the rank has the same ROC curve)
        lr = X0[:, 72]; rk = np.where(np.isnan(lr), 7.0, lr)
        rd = d["rd_rank"].astype(float); rk_rd = np.where(np.isnan(rd), 7.0, np.log10(np.where(np.isnan(rd), 1, rd)))
        r["rank_only_feature"] = aucs(y, rk)
        r["rank_only_registrable_domain"] = aucs(y, rk_rd)
        # permutation of the two Tranco columns: globally, and within popularity band
        for kind in ("global", "within_band"):
            res = []
            for _ in range(20):
                X = X0.copy()
                if kind == "global":
                    X[:, 72:74] = X0[RNG.permutation(len(y)), 72:74]
                else:
                    for b in np.unique(d["band"]):
                        idx = np.flatnonzero(d["band"] == b)
                        X[idx, 72:74] = X0[RNG.permutation(idx), 72:74]
                sc = score(X)
                res.append([roc_auc_score(y, sc), average_precision_score(y, sc),
                            rates(y, sc < t_common)["missed"], rates(y, sc < t_common)["cleared_pct"],
                            rates(y, gate_clean(d, sc, X, SEG_THR))["missed"],
                            rates(y, gate_clean(d, sc, X, SEG_THR))["cleared_pct"]])
            a = np.array(res)
            r[f"permute_{kind}"] = {k: [round(float(a[:, i].mean()), 4), round(float(a[:, i].min()), 4), round(float(a[:, i].max()), 4)]
                                    for i, k in enumerate(["roc_auc", "pr_auc", "common_missed", "common_cleared_pct",
                                                           "gate_missed", "gate_cleared_pct"])}
        # counterfactual rank: same URL, Tranco features overwritten
        unranked_ph = (y == 1) & np.isnan(X0[:, 72])
        for name, lv in (("unranked", np.nan), ("rank_5k", np.log10(5e3)), ("rank_50k", np.log10(5e4)),
                         ("rank_300k", np.log10(3e5))):
            X = X0.copy(); X[:, 72] = lv; X[:, 73] = 0.0 if np.isnan(lv) else 1.0
            sc = score(X); cl = gate_clean(d, sc, X, SEG_THR); clc = sc < t_common
            r[f"cf_{name}"] = {"common": rates(y, clc), "gate": rates(y, cl),
                               "orig_unranked_phishing_n": int(unranked_ph.sum()),
                               "orig_unranked_phishing_cleared_gate": int((unranked_ph & cl).sum()),
                               "orig_unranked_phishing_cleared_common": int((unranked_ph & clc).sum()),
                               "median_score_phishing": round(float(np.median(sc[y == 1])), 5)}
        out[s] = r
    return out


def step_match(D):
    """Popularity-matched samples drawn by registrable domain: one random URL per domain and
    class, then within each band as many clean as phishing domains."""
    other = {k: np.load(ROOT / f"experiments/model_artifacts/baselines/{k}.npz") for k in ("layer_c_no_tranco", "bilstm", "lightgbm_lex")}
    out = {}
    for s in ("test", "phreshphish", "vi"):
        d = D[s]; y = d["y"]; sc = {"layer_c": score(d["X"]), **{k: v[s] for k, v in other.items()}}
        for k, v in other.items():  # same URL order as Layer C
            assert (v[f"url_{s}"] == d["url"]).all() and (v[f"y_{s}"] == y).all(), (k, s)
        cleared = gate_clean(d, sc["layer_c"], d["X"], SEG_THR)
        df = pd.DataFrame({"y": y, "rd": d["rd"], "band": d["band"]})
        counts = {b: {"ph_domains": int(g[g.y == 1].rd.nunique()), "cl_domains": int(g[g.y == 0].rd.nunique()),
                      "ph_urls": int((g.y == 1).sum()), "cl_urls": int((g.y == 0).sum())} for b, g in df.groupby("band")}
        # positions in the whole set (GroupBy.indices would give positions inside each sub-frame)
        groups = {(b, c): {r: np.asarray(ix) for r, ix in g.groupby("rd").groups.items()}
                  for (b, c), g in df.groupby(["band", "y"])}
        res = {k: [] for k in [*sc, *[f"{k}_pr_auc" for k in sc], "gate_miss_pct", "gate_cleared_pct", "n"]}
        res_all = {k: [] for k in sc}
        for _ in range(N_DRAWS):
            pick, pick_all = [], []
            for b in ("G1", "G2", "G3", "G4"):
                ph = groups.get((b, 1), {}); cl = groups.get((b, 0), {})
                one = lambda g: [int(RNG.choice(ix)) for ix in g.values()]
                p1, c1 = one(ph), one(cl); pick_all += p1 + c1
                n = min(len(p1), len(c1))
                if n:
                    pick += list(RNG.choice(p1, n, replace=False)) + list(RNG.choice(c1, n, replace=False))
            idx = np.array(pick); ia = np.array(pick_all)
            for k, v in sc.items():
                res[k].append(roc_auc_score(y[idx], v[idx]) if len(set(y[idx])) > 1 else np.nan)
                res[f"{k}_pr_auc"].append(average_precision_score(y[idx], v[idx]) if len(set(y[idx])) > 1 else np.nan)
                res_all[k].append(roc_auc_score(y[ia], v[ia]))
            rr = rates(y[idx], cleared[idx]); res["gate_miss_pct"].append(rr["miss_pct"])
            res["gate_cleared_pct"].append(rr["cleared_pct"]); res["n"].append(len(idx))
        summ = lambda a: [round(float(np.nanmean(a)), 4), round(float(np.nanpercentile(a, 2.5)), 4),
                          round(float(np.nanpercentile(a, 97.5)), 4)]
        out[s] = {"domains_by_band": counts,
                  "matched_domain_level": {k: summ(v) for k, v in res.items()},
                  "one_url_per_domain_unmatched_auc": {k: summ(v) for k, v in res_all.items()}}
    return out


def fit_thresholds(seg, sc, y, verified, n_clean, weight, floor):
    """train.segment_thresholds with the miss weight as a parameter (production: weight 3, floor 0.5)."""
    w = np.where(verified, weight, 1.0) * (y == 1)
    curves = {}
    for s in np.unique(seg):
        m = seg == s; ss, ww = sc[m], w[m]
        t = np.unique(np.concatenate([[0.0], ss, [1.01]]))
        clean = np.sort(ss[y[m] == 0]); o = np.argsort(ss)
        cost = np.concatenate([[0.0], np.cumsum(ww[o])])
        curves[s] = (t, np.searchsorted(clean, t, "left"), cost[np.searchsorted(ss[o], t, "left")])

    def pick(lam):
        thr, clean = {}, 0
        for s, (t, c, cost) in curves.items():
            k = int(np.argmax(c - lam * cost)); thr[s] = float(t[k]); clean += int(c[k])
        return thr, clean
    lo, hi = 0.0, 1e6
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if pick(mid)[1] >= floor * n_clean else (lo, mid)
    return {s: min(t, 0.5) for s, t in pick(lo)[0].items()}


def step_thresh(D):
    v = D["val"]; scv = score(v["X"]); m = ~v["B"]
    segv = segment(v["X"][:, 72], v["bare"], v["apex"])
    n_clean = int((v["y"] == 0).sum())
    sc = {s: score(D[s]["X"]) for s in ("test", "phreshphish", "vi")}
    out = {"verified_share_of_val_phishing": round(float(v["verified"][v["y"] == 1].mean()), 4), "runs": []}
    for weight in (1, 2, 3, 5, 10):
        for floor in (0.3, 0.4, 0.5, 0.6, 0.7):
            if weight != 3 and floor != 0.5:
                continue
            thr = fit_thresholds(segv[m], scv[m], v["y"][m], v["verified"][m], n_clean, weight, floor)
            row = {"weight": weight, "floor": floor, "thresholds": {k: round(t, 6) for k, t in thr.items()}}
            for s in ("test", "phreshphish", "vi"):
                row[s] = rates(D[s]["y"], gate_clean(D[s], sc[s], D[s]["X"], thr))
            out["runs"].append(row)
    # one global threshold at the production floor, fitted the same way (Layer B rows excluded)
    o = np.sort(scv[m & (v["y"] == 0)]); t_glob = float(o[int(np.ceil(0.5 * n_clean)) - 1]) + 1e-12
    out["global"] = {"threshold": t_glob, **{s: rates(D[s]["y"], gate_clean(D[s], sc[s], D[s]["X"], t_glob))
                                            for s in ("test", "phreshphish", "vi")}}
    out["production_thresholds"] = SEG_THR
    return out


def step_cascade(D):
    """MC5.2: URL-only, LLM-only and cascade on the 2,004 stored PhreshPhish pages (Layer D
    verdicts stored per page; Layer A is not replayed because the feeds have changed since).
    A miss = phishing that ends 'safe'/'clean'; a false warning = clean that ends phishing or suspicious."""
    from url_classifier import predict
    out = {}
    for model, f in (("gpt-6-luna", "eval_test_final_v2.json"), ("claude-haiku-5-5", "eval_test_haiku_think_default.json")):
        det = pd.DataFrame(json.loads((ROOT / "experiments/reports/llm/layer_d" / f).read_text())["details"])
        urls = det.url.tolist()
        xf = OUT / "r1_X_stored.npy"
        if not xf.exists():
            np.save(xf, predict._matrices(urls, [hf.NO_LOOKUP] * len(urls))[1].astype(np.float32))
        X = np.load(xf); sc = score(X)
        d = {"B": np.array([check_typosquatting_deep(u)["flag"] is True for u in urls]),
             "bare": np.array([hf.is_bare(u) for u in urls]),
             "apex": np.array([host_of(u) in (registrable_domain(u), "www." + registrable_domain(u)) for u in urls])}
        gate = gate_clean(d, sc, X, SEG_THR)
        y = (det.label == "phishing").to_numpy().astype(int)
        v = det.verdict.fillna("error").to_numpy()
        llm_safe = v == "safe"
        override = llm_safe & (sc >= 0.99)
        lat_d = det.latency_s.to_numpy(); cost_d = det.cost_usd.fillna(0).to_numpy()

        def row(clear, called):
            ph, cl = y == 1, y == 0
            lat = np.where(called, 0.0335 + lat_d, 0.0335)
            return {"miss_pct": round(100 * (ph & clear).sum() / ph.sum(), 2), "missed": int((ph & clear).sum()),
                    "false_warning_pct": round(100 * (cl & ~clear).sum() / cl.sum(), 2),
                    "llm_calls_pct": round(100 * called.mean(), 1),
                    "median_latency_s": round(float(np.median(lat)), 3), "p95_latency_s": round(float(np.percentile(lat, 95)), 3),
                    "cost_per_1000_usd": round(1000 * float((cost_d * called).mean()), 4)}
        none = np.zeros(len(y), bool); allc = np.ones(len(y), bool)
        out[model] = {
            "n_ph": int(y.sum()), "n_cl": int((y == 0).sum()),
            "url_only_gate": row(gate, none),
            "llm_only": row(llm_safe, allc),
            "llm_only_with_override": row(llm_safe & ~override, allc),
            "cascade_gate_then_llm": row(gate | (~gate & llm_safe), ~gate),
            "cascade_with_override": row(gate | (~gate & llm_safe & ~override), ~gate),
            "verdicts_by_label": {lab: pd.Series(v[y == k]).value_counts().to_dict() for lab, k in (("phishing", 1), ("clean", 0))}}
    return out


if __name__ == "__main__":
    D = load()
    res = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    for st in STEPS:
        res[st] = globals()[f"step_{st}"](D)
        print(st, json.dumps(res[st])[:1500], flush=True)
        RESULTS.write_text(json.dumps(res, indent=1))
