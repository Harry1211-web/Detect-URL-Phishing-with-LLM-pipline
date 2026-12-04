"""R2 (pre-submission adversarial review, post hoc): extra analyses on the frozen production Layer C.
No retraining, no network, no LLM.

  check     B+C gate from stored features (must reproduce E0: test 12, PhreshPhish 43, VN 15)
  cluster   URL- and domain-level miss rates per popularity band with registrable-domain
            bootstrap intervals (5,000 resamples)
  matchci   E6 domain-level matched ROC-AUC with an outer bootstrap over registrable domains
            (uncertainty of the domain population, not only of the URL draw)
  globstrat global threshold at the production floor, split by popularity band
  condperm  rank features permuted across bands but only among URLs of the same URL structure
            (conditional permutation), next to the unconditional permutation of R1
  platform  counterfactual: shared-platform tenants receive the rank of their registrable domain
  segtab    production segment thresholds with validation counts per segment
  audit     how many audited URLs the gate would have cleared (potential misses removed)
  review    blinded label review: same-source comparisons and symmetric correction

Run:  python r2_analyses.py <repo root> <cache dir> [step ...]   -> ../results/r2.json
Features: experiments/model_artifacts/layer_c_selection/base_tranco_<set>.npz (72 lexical + 2 Tranco) and
scores_bilstm.npz (mean BiLSTM score), exactly the production host-branch column order."""
import json, sys
from pathlib import Path
import numpy as np, pandas as pd
from scipy.stats import fisher_exact
from sklearn.metrics import roc_auc_score

ROOT, OUT = Path(sys.argv[1]), Path(sys.argv[2])
STEPS = sys.argv[3:] or ["check", "cluster", "matchci", "globstrat", "condperm", "platform",
                         "segtab", "audit", "review"]
sys.argv = sys.argv[:3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import r1_analyses as r1  # noqa: E402  (loads the production XGBoost model and the pinned Tranco list)
from url_classifier import host_features as hf  # noqa: E402
from url_utils import registrable_domain, host_of  # noqa: E402

RESULTS = Path(__file__).resolve().parents[1] / "results" / "r2.json"
RNG = np.random.default_rng(2026)
N_BOOT = 5000
LEX = r1.CFG["lexical_feature_names"][:-1]   # 72 hand-crafted names (last entry is dl_score)


def load() -> dict:
    lc = np.load(ROOT / "experiments/model_artifacts/baselines/layer_c.npz")
    dl = np.load(ROOT / "experiments/model_artifacts/layer_c_selection/scores_bilstm.npz")
    df = pd.read_csv(ROOT / "dataset/urls/urls_labeled.csv")
    va = df[df.split == "val"].reset_index(drop=True)
    rank = hf._tranco_rank()
    D = {}
    for s in r1.SETS:
        b = np.load(ROOT / f"experiments/model_artifacts/layer_c_selection/base_tranco_{s}.npz")
        X = np.hstack([b["hand"], b["hostx"], dl[s][:, None]]).astype(np.float32)
        urls = va.url.to_numpy() if s == "val" else lc[f"url_{s}"]
        y = lc[f"y_{s}"]
        D[s] = {"X": X, "y": y, "url": urls}
        D[s]["verified"] = (va.source.str.contains("phishtank|openphish", case=False).to_numpy()
                            if s == "val" else np.zeros(len(y), bool))
        cache = OUT / f"r2_meta_{s}.csv"
        if cache.exists():
            m = pd.read_csv(cache, keep_default_na=False, na_values=[""])
        else:
            from typosquatting.typosquatting import check_typosquatting_deep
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
        D[s]["rd"] = D[s]["rd"].astype(str)
        r = pd.to_numeric(pd.Series(D[s]["rd_rank"]), errors="coerce").to_numpy(float)
        D[s]["rd_rank"] = r
        D[s]["band"] = np.where(np.isnan(r), "G4", np.where(r <= 1e4, "G1", np.where(r <= 1e5, "G2", "G3")))
        # shared-platform tenant: registrable domain ranked, but the feature withholds the rank
        D[s]["tenant"] = ~np.isnan(r) & np.isnan(X[:, 72])
    return D


def sc(X):
    return r1.score(X)


def boot_rate(miss: np.ndarray, dom: np.ndarray, n=N_BOOT) -> list:
    """Miss rate with a percentile bootstrap that resamples registrable domains."""
    if len(miss) == 0:
        return [None, None, None]
    g = pd.DataFrame({"m": miss.astype(int), "d": dom}).groupby("d").m.agg(["sum", "count"])
    s, c = g["sum"].to_numpy(), g["count"].to_numpy()
    idx = RNG.integers(0, len(g), size=(n, len(g)))
    rates = s[idx].sum(1) / c[idx].sum(1)
    return [round(100 * s.sum() / c.sum(), 2), round(100 * float(np.percentile(rates, 2.5)), 2),
            round(100 * float(np.percentile(rates, 97.5)), 2)]


def step_check(D):
    return {s: r1.rates(D[s]["y"], r1.gate_clean(D[s], sc(D[s]["X"]), D[s]["X"], r1.SEG_THR))
            for s in ("test", "phreshphish", "vi")}


def step_cluster(D):
    out = {}
    for s in ("test", "phreshphish", "vi"):
        d = D[s]; y = d["y"]; cl = r1.gate_clean(d, sc(d["X"]), d["X"], r1.SEG_THR)
        ph = y == 1; res = {}
        masks = {b: d["band"] == b for b in ("G1", "G2", "G3", "G4")}
        masks["ranked"] = d["band"] != "G4"
        masks["ranked_non_platform"] = (d["band"] != "G4") & ~d["tenant"]
        masks["all"] = np.ones(len(y), bool)
        for k, m in masks.items():
            mm = m & ph
            if not mm.any():
                continue
            doms = pd.Series(d["rd"][mm]); miss = cl[mm]
            per_dom = pd.DataFrame({"d": doms, "m": miss}).groupby("d").m
            res[k] = {"urls": int(mm.sum()), "missed": int(miss.sum()), "domains": int(doms.nunique()),
                      "domains_with_miss": int((per_dom.max() > 0).sum()),
                      "url_rate_domain_boot": boot_rate(miss, doms.to_numpy()),
                      "domain_rate_pct": round(100 * float((per_dom.max() > 0).mean()), 2),
                      "mean_per_domain_miss_pct": round(100 * float(per_dom.mean().mean()), 2)}
        out[s] = res
    return out


def _matched_once(d, groups, scores):
    pick = []
    for b in ("G1", "G2", "G3", "G4"):
        ph = groups.get((b, 1), []); cl = groups.get((b, 0), [])
        n = min(len(ph), len(cl))
        if n:
            p1 = [int(RNG.choice(ix)) for ix in RNG.choice(np.array(ph, dtype=object), n, replace=False)]
            c1 = [int(RNG.choice(ix)) for ix in RNG.choice(np.array(cl, dtype=object), n, replace=False)]
            pick += p1 + c1
    idx = np.array(pick); y = d["y"][idx]
    return {k: roc_auc_score(y, v[idx]) for k, v in scores.items()}


def step_matchci(D, n_boot=1000):
    other = {k: np.load(ROOT / f"experiments/model_artifacts/baselines/{k}.npz") for k in ("layer_c_no_tranco", "bilstm")}
    out = {}
    for s in ("test", "phreshphish", "vi"):
        d = D[s]; scores = {"layer_c": sc(d["X"]), **{k: v[s] for k, v in other.items()}}
        df = pd.DataFrame({"y": d["y"], "rd": d["rd"], "band": d["band"]})
        base = {(b, c): [np.asarray(ix) for ix in g.groupby("rd").indices.values()]
                for (b, c), g in df.groupby(["band", "y"])}
        # positions inside sub-frames -> positions in the whole set
        base = {key: [df.index[(df.band == key[0]) & (df.y == key[1])].to_numpy()[ix] for ix in v]
                for key, v in base.items()}
        res = {k: [] for k in scores}; diff = []
        for _ in range(n_boot):
            g = {key: [v[i] for i in RNG.integers(0, len(v), len(v))] for key, v in base.items()}
            a = _matched_once(d, g, scores)
            for k in scores:
                res[k].append(a[k])
            diff.append(a["layer_c_no_tranco"] - a["layer_c"])
        q = lambda a: [round(float(np.mean(a)), 3), round(float(np.percentile(a, 2.5)), 3),
                       round(float(np.percentile(a, 97.5)), 3)]
        out[s] = {**{k: q(v) for k, v in res.items()}, "no_rank_minus_layer_c": q(diff),
                  "share_boot_layer_c_lower": round(float(np.mean(np.array(diff) > 0)), 3)}
    return out


def _strata(d, cleared):
    y = d["y"]; ph, cl = y == 1, y == 0; ranked = d["band"] != "G4"
    out = {"ranked_share_of_cleared_clean_pct": round(100 * float((cleared & cl & ranked).sum() / max(1, (cleared & cl).sum())), 2),
           "misses_ranked": int((cleared & ph & ranked).sum()), "misses_unranked": int((cleared & ph & ~ranked).sum())}
    for b in ("G1", "G2", "G3", "G4"):
        m = d["band"] == b
        out[b] = {"missed": int((cleared & ph & m).sum()), "n_ph": int((ph & m).sum()),
                  "cleared_pct": round(100 * float((cleared & cl & m).sum() / max(1, (cl & m).sum())), 1)}
    return out


def step_globstrat(D):
    v = D["val"]; scv = sc(v["X"]); m = ~v["B"]; n_clean = int((v["y"] == 0).sum())
    o = np.sort(scv[m & (v["y"] == 0)]); t = float(o[int(np.ceil(0.5 * n_clean)) - 1]) + 1e-12
    out = {"threshold": t}
    for s in ("test", "phreshphish", "vi"):
        d = D[s]; s0 = sc(d["X"])
        out[s] = {"global": _strata(d, r1.gate_clean(d, s0, d["X"], t)),
                  "production": _strata(d, r1.gate_clean(d, s0, d["X"], r1.SEG_THR))}
    return out


def structure_key(d) -> np.ndarray:
    """URL-structure stratum that does not use the rank: shape, apex host, platform flags,
    subdomain depth (capped at 3) and TLD group (.com / ccTLD of VN / other)."""
    X = d["X"]; f = {n: X[:, i] for i, n in enumerate(LEX)}
    tld = np.where(f["tld_com"] > 0, "com", np.where((f["tld_vn"] + f["tld_com.vn"] + f["tld_edu.vn"] + f["tld_gov.vn"]) > 0, "vn", "oth"))
    parts = [d["bare"].astype(int).astype(str), d["apex"].astype(int).astype(str),
             f["is_free_hosting"].astype(int).astype(str), f["is_shortener"].astype(int).astype(str),
             np.minimum(f["n_subdomain_labels"], 3).astype(int).astype(str), tld]
    k = parts[0]
    for p in parts[1:]:
        k = np.char.add(np.char.add(k, "|"), p)
    return k


def step_condperm(D, n_perm=20):
    out = {}
    for s in ("test", "phreshphish", "vi"):
        d = D[s]; y = d["y"]; X0 = d["X"]; key = structure_key(d)
        res = []
        for _ in range(n_perm):
            X = X0.copy()
            for kk in np.unique(key):
                idx = np.flatnonzero(key == kk)
                X[idx, 72:74] = X0[RNG.permutation(idx), 72:74]
            s1 = sc(X)
            res.append([roc_auc_score(y, s1), r1.rates(y, r1.gate_clean(d, s1, X, r1.SEG_THR))["missed"],
                        r1.rates(y, r1.gate_clean(d, s1, X, r1.SEG_THR))["cleared_pct"]])
        a = np.array(res)
        out[s] = {"n_strata": int(len(np.unique(key))),
                  "roc_auc": round(float(a[:, 0].mean()), 3), "gate_missed": round(float(a[:, 1].mean()), 1),
                  "gate_missed_range": [int(a[:, 1].min()), int(a[:, 1].max())],
                  "gate_cleared_pct": round(float(a[:, 2].mean()), 1)}
    return out


def step_platform(D):
    out = {}
    for s in ("test", "phreshphish", "vi"):
        d = D[s]; y = d["y"]; X = d["X"].copy(); t = d["tenant"]
        X[t, 72] = np.log10(d["rd_rank"][t]); X[t, 73] = 1.0
        s0, s1 = sc(d["X"]), sc(X)
        out[s] = {"tenant_phishing": int((t & (y == 1)).sum()), "tenant_clean": int((t & (y == 0)).sum()),
                  "orig": {"roc_auc": round(float(roc_auc_score(y, s0)), 4), **r1.rates(y, r1.gate_clean(d, s0, d["X"], r1.SEG_THR))},
                  "tenants_get_domain_rank": {"roc_auc": round(float(roc_auc_score(y, s1)), 4), **r1.rates(y, r1.gate_clean(d, s1, X, r1.SEG_THR))}}
    return out


def step_segtab(D):
    v = D["val"]; seg = r1.segment(v["X"][:, 72], v["bare"], v["apex"]); m = ~v["B"]
    out = {}
    for k, t in sorted(r1.SEG_THR.items()):
        mm = m & (seg == k)
        out[k] = {"threshold": round(t, 6), "val_clean": int((mm & (v["y"] == 0)).sum()),
                  "val_phishing": int((mm & (v["y"] == 1)).sum())}
    return out


def step_audit(D):
    """Audited URLs of the main corpus scored by the production gate: a cleared former-phishing
    row was a potential miss before the audit. Split = md5 site hash of build_dataset."""
    sys.path.insert(0, str(ROOT / "src"))
    from data_collection.build_dataset import site_group, _split_of
    from url_classifier import predict
    from typosquatting.typosquatting import check_typosquatting_deep
    fx = pd.read_csv(ROOT / "dataset/urls/label_fixes.csv")
    fx = fx[(fx.dataset == "urls") & (fx.old_label == "phishing")].copy()
    fx["split"] = [_split_of(site_group(u), 42) for u in fx.url]
    xf = OUT / "r2_X_audit.npy"
    urls = fx.url.tolist()
    if not xf.exists():
        np.save(xf, np.vstack([predict._matrices(urls[i:i + 2048], [hf.NO_LOOKUP] * len(urls[i:i + 2048]))[1]
                               for i in range(0, len(urls), 2048)]).astype(np.float32))
    X = np.load(xf)
    d = {"B": np.array([check_typosquatting_deep(u)["flag"] is True for u in urls]),
         "bare": np.array([hf.is_bare(u) for u in urls]),
         "apex": np.array([host_of(u) in (registrable_domain(u), "www." + registrable_domain(u)) for u in urls])}
    fx["cleared"] = r1.gate_clean(d, sc(X), X, r1.SEG_THR)
    fx["rule1"] = fx.rule.str.startswith("1_"); fx["rule3"] = fx.rule.str.startswith("3_"); fx["hand"] = fx.rule.str.startswith("4_")
    out = {}
    ext = pd.read_csv(ROOT / "dataset/urls/label_fixes.csv")
    ext = ext[ext.dataset.isin(["vi", "phreshphish"]) & (ext.old_label == "phishing")].reset_index(drop=True)
    if len(ext):
        u2 = ext.url.tolist()
        X2 = np.vstack([predict._matrices(u2[i:i + 2048], [hf.NO_LOOKUP] * len(u2[i:i + 2048]))[1]
                        for i in range(0, len(u2), 2048)]).astype(np.float32)
        d2 = {"B": np.array([check_typosquatting_deep(u)["flag"] is True for u in u2]),
              "bare": np.array([hf.is_bare(u) for u in u2]),
              "apex": np.array([host_of(u) in (registrable_domain(u), "www." + registrable_domain(u)) for u in u2])}
        ext["cleared"] = r1.gate_clean(d2, sc(X2), X2, r1.SEG_THR)
        for ds, g in ext.groupby("dataset"):
            out[ds] = {"n": int(len(g)), "gate_would_clear": int(g.cleared.sum()),
                       "by_new_label": g.groupby("new_label").cleared.agg(["count", "sum"]).to_dict()}
    for sp in ("train", "val", "test"):
        g = fx[fx.split == sp]
        out[sp] = {r: {"n": int(g[r].sum()), "gate_would_clear": int((g[r] & g.cleared).sum())}
                   for r in ("rule1", "rule3", "hand")}
    return out


def step_review(_D):
    k = json.loads((Path(__file__).resolve().parents[5] / "04_KIEM_DINH_NHAN/ket_qua_kiem_dinh.json").read_text())
    f = lambda a, n1, b, n2: round(float(fisher_exact([[a, n1 - a], [b, n2 - b]])[1]), 4)
    out = {"same_source_fisher_p": {
        "gate_test_vs_det_test": [k["gate_test"]["agree_not"], 12, k["det_test"]["agree_not"], 34,
                                  f(k["gate_test"]["agree_not"], 12, k["det_test"]["agree_not"], 34)],
        "gate_pp_vs_det_pp": [k["gate_phreshphish"]["agree_not"], 43, k["det_pp"]["agree_not"], 33,
                              f(k["gate_phreshphish"]["agree_not"], 43, k["det_pp"]["agree_not"], 33)],
        "gate_vn_vs_det_vn": [k["gate_vn"]["agree_not"], 15, k["det_vn"]["agree_not"], 33,
                              f(k["gate_vn"]["agree_not"], 15, k["det_vn"]["agree_not"], 33)],
        "live_vn_vs_det_vn": [k["llm_any"]["agree_not"], 34, k["det_vn"]["agree_not"], 33,
                              f(k["llm_any"]["agree_not"], 34, k["det_vn"]["agree_not"], 33)],
        "live_vn_vs_det_vn_hi": [k["llm_any"]["not_hi"], 34, k["det_vn"]["not_hi"], 33,
                                 f(k["llm_any"]["not_hi"], 34, k["det_vn"]["not_hi"], 33)]}}
    # symmetric correction: also remove the expected share of legitimate pages among the pages
    # the LLM did not call safe, estimated from the 33 detected Vietnamese URLs
    def ci(x, n, method="wilson", z=1.959964):
        p = x / n; c = (p + z * z / (2 * n)) / (1 + z * z / n)
        h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
        return c - h, c + h
    sym = {}
    for name, key in (("gpt-6-luna", "live_vn_gpt"), ("claude-haiku-5-5", "live_vn_haiku")):
        r = k[key]; det = r["llm_decided"] - r["llm_safe"]
        for case, rem_safe, share in (("agreed", r["llm_miss_both_legit"], k["det_vn"]["not_lo"] / 33),
                                      ("any", r["llm_miss_any_legit"], k["det_vn"]["not_hi"] / 33)):
            num = r["llm_safe"] - rem_safe; den = num + det * (1 - share)
            lo, hi = ci(num, round(den), method="wilson")
            sym[f"{name}_{case}"] = [num, round(den, 1), round(100 * num / den, 1), round(100 * lo, 1), round(100 * hi, 1)]
    out["symmetric_correction"] = sym
    return out


if __name__ == "__main__":
    D = load()
    res = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    for st in STEPS:
        res[st] = globals()[f"step_{st}"](D)
        print(st, json.dumps(res[st])[:3000], flush=True)
        RESULTS.write_text(json.dumps(res, indent=1))
