"""Round-2 analyses: rank bands G1-G4, popularity-matched evaluation, domain-cluster bootstrap, seeds."""
import json, sys
from pathlib import Path
import numpy as np, pandas as pd
from sklearn.metrics import roc_auc_score
from scipy.stats import norm
S = Path(sys.argv[1]); REP = Path(sys.argv[2]); R = S / "root"
rng = np.random.default_rng(2027)
SETS = [("test", "test"), ("phreshphish", "phreshphish"), ("vn", "vi")]
def wilson(k, n, z=1.96):
    if n == 0: return (np.nan, np.nan)
    p = k / n; d = 1 + z*z/n; c = (p + z*z/(2*n)) / d; h = z*np.sqrt(p*(1-p)/n + z*z/(4*n*n)) / d
    return (max(0, c-h)*100, min(1, c+h)*100)
def band(r):
    if pd.isna(r): return "G4"
    return "G1" if r <= 10_000 else ("G2" if r <= 100_000 else "G3")
def load(name, key):
    d = pd.read_csv(S / f"scores/scores_{name}.csv")
    z = np.load(R / "experiments/model_artifacts/baselines/layer_c.npz", allow_pickle=True)
    m = pd.DataFrame({"url": z["url_" + key], "s0": z[key]}).drop_duplicates("url")
    d = d.merge(m, on="url", how="left")
    for b in ["layer_c_no_tranco", "lightgbm_lex", "bilstm"]:
        zb = np.load(R / f"experiments/model_artifacts/baselines/{b}.npz", allow_pickle=True)
        mb = pd.DataFrame({"url": zb["url_" + key], b: zb[key]}).drop_duplicates("url")
        d = d.merge(mb, on="url", how="left")
    d["y"] = (d.label == "phishing").astype(int); d["band"] = d["rank"].map(band)
    d["cleared"] = ~d.B & (d.s0 < d.thr)
    return d
thr = {b: json.load(open(REP / f"baselines/{b}.json"))["threshold"] for b in ["layer_c_no_tranco", "lightgbm_lex", "bilstm"]}
out = {"bands": {}, "matched": {}, "cluster": {}, "seeds": {}}
for name, key in SETS:
    d = load(name, key); out["bands"][name] = {}
    for g in ["G1", "G2", "G3", "G4"]:
        x = d[d.band == g]; ph = x[x.y == 1]; cl = x[x.y == 0]
        k = int(ph.cleared.sum()); n = len(ph)
        tpr = 1 - k/n if n else np.nan; tnr = cl.cleared.mean() if len(cl) else np.nan
        auc = roc_auc_score(x.y, x.s0) if 0 < x.y.sum() < len(x) else None
        out["bands"][name][g] = {"n_ph": n, "missed": k, "miss_pct": round(100*k/n, 3) if n else None, "ci": [round(v, 2) for v in wilson(k, n)],
            "n_cl": len(cl), "cleared_pct": round(100*tnr, 1) if len(cl) else None,
            "bal_acc": round(100*(tpr+tnr)/2, 1) if n and len(cl) else None, "auc": round(auc, 4) if auc else None,
            "n_dom_ph": int(ph.dom.nunique()), "n_dom_cl": int(cl.dom.nunique())}
    # popularity-matched: same number of phishing and clean URLs in each band
    bands = [g for g in ["G1", "G2", "G3", "G4"] if (d[(d.band == g)].y.sum() > 0) and ((d.band == g) & (d.y == 0)).sum() > 0]
    reps = {m: [] for m in ["auc_c", "auc_nr", "auc_lgb", "auc_bil", "miss_c", "clear_c", "miss_nr", "clear_nr"]}
    sizes = {}
    for _ in range(200):
        parts = []
        for g in bands:
            p = d[(d.band == g) & (d.y == 1)]; c = d[(d.band == g) & (d.y == 0)]; k = min(len(p), len(c)); sizes[g] = k
            parts += [p.sample(k, random_state=int(rng.integers(1e9))), c.sample(k, random_state=int(rng.integers(1e9)))]
        m = pd.concat(parts)
        reps["auc_c"].append(roc_auc_score(m.y, m.s0)); reps["auc_nr"].append(roc_auc_score(m.y, m.layer_c_no_tranco))
        reps["auc_lgb"].append(roc_auc_score(m.y, m.lightgbm_lex)); reps["auc_bil"].append(roc_auc_score(m.y, m.bilstm))
        reps["miss_c"].append(100*m[m.y == 1].cleared.mean()); reps["clear_c"].append(100*m[m.y == 0].cleared.mean())
        nr = m.layer_c_no_tranco < thr["layer_c_no_tranco"]
        reps["miss_nr"].append(100*nr[m.y == 1].mean()); reps["clear_nr"].append(100*nr[m.y == 0].mean())
    out["matched"][name] = {"per_band_pairs": sizes, "n_total": 2*sum(sizes.values()),
        **{k: [round(float(np.mean(v)), 4), round(float(np.percentile(v, 2.5)), 4), round(float(np.percentile(v, 97.5)), 4)] for k, v in reps.items()},
        "unmatched_auc_c": round(roc_auc_score(d.y, d.s0), 4), "unmatched_auc_nr": round(roc_auc_score(d.y, d.layer_c_no_tranco), 4),
        "unmatched_auc_lgb": round(roc_auc_score(d.y, d.lightgbm_lex), 4), "unmatched_auc_bil": round(roc_auc_score(d.y, d.bilstm), 4)}
    # domain-cluster bootstrap of the gate miss rate
    ph = d[d.y == 1]; g = ph.groupby("dom").cleared.agg(["sum", "count"]); a = g.to_numpy()
    bs = []
    for _ in range(5000):
        idx = rng.integers(0, len(a), len(a)); s = a[idx].sum(0); bs.append(100*s[0]/s[1])
    k = int(ph.cleared.sum()); n = len(ph)
    out["cluster"][name] = {"n_ph": n, "missed": k, "n_dom_ph": len(a), "n_dom_cl": int(d[d.y == 0].dom.nunique()),
        "miss_pct": round(100*k/n, 3), "wilson": [round(v, 3) for v in wilson(k, n)],
        "cluster_boot": [round(float(np.percentile(bs, 2.5)), 3), round(float(np.percentile(bs, 97.5)), 3)],
        "missed_domains": int(ph[ph.cleared].dom.nunique()), "max_url_per_dom_ph": int(g["count"].max())}
    # export missed URLs for the label audit
    d[(d.y == 1) & d.cleared][["url", "dom", "rank", "band", "B", "s0", "thr"]].assign(set=name).to_csv(S / f"an/missed_{name}.csv", index=False)
for fam in ["layer_c_refit", "layer_c_no_tranco"]:
    res = {}
    for s in ["", "_seed43", "_seed44"]:
        j = json.load(open(REP / f"baselines/{fam}{s}.json"))
        for st in ["test", "phreshphish", "vi"]:
            res.setdefault(st, []).append(j[st]["alone"]["phishing_missed"]); res.setdefault(st + "_clear", []).append(100*j[st]["alone"]["clean_recognized"])
        res.setdefault("val", []).append(j["val"]["phishing_missed"])
    out["seeds"][fam] = {k: [v, round(float(np.mean(v)), 2), round(float(np.std(v, ddof=1)), 2)] for k, v in res.items()}
json.dump(out, open(S / "an/round2.json", "w"), indent=1, default=float)
print(json.dumps(out, indent=1, default=float))
