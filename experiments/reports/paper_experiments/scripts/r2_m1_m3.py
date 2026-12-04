"""R2 follow-up (round-2 review), frozen Layer C, no retraining, no network.

  m1  Audit rule (ii) was applied to 188 of the 368 unlisted training candidates and to none of the
      99 unlisted validation/test candidates (VirusTotal lookups were not completed for the rest).
      Sensitivity: apply the rule's non-VirusTotal conditions consistently to validation and test
      (unlisted candidates -> clean), refit the segment thresholds on validation, and rescore.
  m3  Stress test of the top-10,000 bare-homepage segment: the 8,062 phishing feed entries that
      the corpus construction dropped as feed noise are scored by the production gate.

Run:  python r2_m1_m3.py <repo root> <cache dir> <rule1_cand.csv> [m1] [m3] -> ../results/r2_m1_m3.json"""
import json, sys
from pathlib import Path
import numpy as np, pandas as pd

ROOT, OUT, CAND = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
STEPS = sys.argv[4:] or ["m1", "m3"]
sys.argv = sys.argv[:3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import r2_analyses as r2  # noqa: E402
r1 = r2.r1
RESULTS = Path(__file__).resolve().parents[1] / "results" / "r2_m1_m3.json"


def step_m1(D):
    c = pd.read_csv(CAND)
    unl = c[~c.listed & ~c.relab]
    out = {"candidates": {sp: {"all": int((c.split == sp).sum()), "listed_now": int(((c.split == sp) & c.listed).sum()),
                               "relabelled": int(((c.split == sp) & c.relab).sum()),
                               "unlisted_not_relabelled": int(((c.split == sp) & ~c.listed & ~c.relab).sum())}
                          for sp in ("train", "val", "test")}}
    # test: current status of the unlisted test candidates
    t = D["test"]; sc_t = r2.sc(t["X"]); cl_t = r1.gate_clean(t, sc_t, t["X"], r1.SEG_THR)
    is_c = np.isin(t["url"], unl[unl.split == "test"].url.to_numpy())
    out["test_candidates_currently_phishing"] = int((is_c & (t["y"] == 1)).sum())
    out["test_candidates_cleared_now"] = int((is_c & (t["y"] == 1) & cl_t).sum())
    # relabel validation candidates and refit thresholds
    v = D["val"]; yv = v["y"].copy()
    is_v = np.isin(v["url"], unl[unl.split == "val"].url.to_numpy())
    out["val_candidates_relabelled"] = int((is_v & (yv == 1)).sum())
    yv[is_v] = 0
    scv = r2.sc(v["X"]); m = ~v["B"]
    segv = r1.segment(v["X"][:, 72], v["bare"], v["apex"])
    thr = r1.fit_thresholds(segv[m], scv[m], yv[m], v["verified"][m], int((yv == 0).sum()), 3, 0.5)
    thr0 = r1.fit_thresholds(segv[m], scv[m], v["y"][m], v["verified"][m], int((v["y"] == 0).sum()), 3, 0.5)
    out["thresholds_changed_vs_refit"] = {k: [round(thr0[k], 6), round(thr[k], 6)] for k in thr if abs(thr[k] - thr0[k]) > 1e-9}
    res = {}
    for s in ("test", "phreshphish", "vi"):
        d = D[s]; y = d["y"].copy()
        if s == "test":
            y[is_c] = 0
        s0 = r2.sc(d["X"])
        res[s] = {"refit_original_labels": r1.rates(d["y"], r1.gate_clean(d, s0, d["X"], thr0)),
                  "refit_consistent_rule": r1.rates(y, r1.gate_clean(d, s0, d["X"], thr)),
                  "production_thresholds_consistent_test_labels": r1.rates(y, r1.gate_clean(d, s0, d["X"], r1.SEG_THR))}
    out["results"] = res
    return out


def step_m3(_D):
    """Rebuild the dropped top-10k bare-homepage phishing entries from the raw sources."""
    sys.path.insert(0, str(ROOT / "src"))
    from data_collection import sources
    # read the raw files of the corpus build (2026-10-07) only: never download or overwrite them
    sources._download = lambda url, dest, *a, **k: dest if dest.exists() else None
    from data_collection import build_dataset as bd
    from url_classifier import predict
    from url_classifier import host_features as hf
    from typosquatting.typosquatting import check_typosquatting_deep
    from url_utils import registrable_domain, host_of, normalize_url
    from url_classifier.features import is_untrusted_hosting, is_user_content_host
    cache = OUT / "m3_urls.csv"
    if cache.exists():
        urls = pd.read_csv(cache).url.tolist()
    else:
        # Build-time rule of build_dataset.clean, with the platform test of that time: the
        # feed-derived platform list did not exist yet, so only the hand lists applied
        import typosquatting.paas_domains as P
        raw = bd.load_raw(200_000)
        top10k = set(sources.tranco_domains(10_000))
        hand = set(P.FREE_HOSTING) | set(P.SHORTENERS)
        by = {}
        for r in raw:
            u = r["url"].strip()
            if not u or len(u) > 2000 or not host_of(u):
                continue
            by.setdefault(normalize_url(u), {**r, "url": u})
        urls = []
        for n, r in by.items():
            if r["label"] != "phishing" or is_user_content_host(host_of(r["url"])):
                continue
            rd = registrable_domain(r["url"])
            if rd in top10k and rd not in hand and "/" not in n.split("?", 1)[0]:
                urls.append(r["url"])
        pd.DataFrame({"url": urls}).to_csv(cache, index=False)
    X = np.vstack([predict._matrices(urls[i:i + 2048], [hf.NO_LOOKUP] * len(urls[i:i + 2048]))[1]
                   for i in range(0, len(urls), 2048)]).astype(np.float32)
    d = {"B": np.array([check_typosquatting_deep(u)["flag"] is True for u in urls]),
         "bare": np.array([hf.is_bare(u) for u in urls]),
         "apex": np.array([host_of(u) in (registrable_domain(u), "www." + registrable_domain(u)) for u in urls])}
    s = r2.sc(X)
    cl = r1.gate_clean(d, s, X, r1.SEG_THR)
    seg = r1.segment(X[:, 72], d["bare"], d["apex"])
    rds = pd.Series([registrable_domain(u) for u in urls])
    apex = d["apex"]
    return {"n_urls": len(urls), "n_domains": int(rds.nunique()),
            "apex_urls": int(apex.sum()), "apex_cleared": int((cl & apex).sum()),
            "tenant_urls": int((~apex).sum()), "tenant_cleared": int((cl & ~apex).sum()),
            "top_domains": rds.value_counts().head(8).to_dict(),
            "segments": pd.Series(seg).value_counts().to_dict(),
            "cleared": int(cl.sum()), "cleared_pct": round(100 * float(cl.mean()), 1),
            "cleared_domains": int(rds[cl].nunique()),
            "score_quantiles": [round(float(q), 5) for q in np.quantile(s, [0.1, 0.5, 0.9])],
            "cleared_if_cap_0_01": int((~d["B"] & (s < np.where(seg == "host_top10k_bare", 0.01, np.array([r1.SEG_THR.get(x, 0) for x in seg])))).sum())}



def step_m3b(_D):
    """N1/N2 follow-up on the dropped entries: (a) would Layer A block the cleared homepages if
    they were listed? (b) tenant result with the hand-made platform lists only (the build-time
    condition), i.e. without the feed-derived platform list that was built from these feeds."""
    sys.path.insert(0, str(ROOT / "src"))
    import typosquatting.paas_domains as P
    from blocklist import lookup as L
    from url_classifier import predict
    from url_classifier import host_features as hf
    from typosquatting.typosquatting import check_typosquatting_deep
    from url_utils import registrable_domain, host_of, normalize_url
    urls = pd.read_csv(OUT / "m3_urls.csv").url.tolist()
    apex = np.array([host_of(u) in (registrable_domain(u), "www." + registrable_domain(u)) for u in urls])
    # (a) Layer A rule for a listed bare entry: blockable only if not a popular / platform root
    bare_hosts = [host_of(u) for u, a in zip(urls, apex) if a]
    blockable = [L._bare_entry_blockable(h) for h in bare_hosts]
    out = {"apex_n": int(apex.sum()), "apex_bare_entry_blockable_by_layer_a": int(sum(blockable))}
    # (b) hand lists only
    orig = P.is_abused_platform
    P.is_abused_platform = lambda d: False
    try:
        X = np.vstack([predict._matrices(urls[i:i + 2048], [hf.NO_LOOKUP] * len(urls[i:i + 2048]))[1]
                       for i in range(0, len(urls), 2048)]).astype(np.float32)
    finally:
        P.is_abused_platform = orig
    d = {"B": np.array([check_typosquatting_deep(u)["flag"] is True for u in urls]),
         "bare": np.array([hf.is_bare(u) for u in urls]), "apex": apex}
    s = r2.sc(X); cl = r1.gate_clean(d, s, X, r1.SEG_THR)
    seg = r1.segment(X[:, 72], d["bare"], d["apex"])
    out.update({"hand_lists_only": {"tenant_n": int((~apex).sum()), "tenant_cleared": int((cl & ~apex).sum()),
                                    "tenant_cleared_pct": round(100 * float((cl & ~apex).sum() / (~apex).sum()), 1),
                                    "tenant_segments": pd.Series(seg[~apex]).value_counts().to_dict(),
                                    "apex_cleared": int((cl & apex).sum())}})
    return out


if __name__ == "__main__":
    D = r2.load()
    res = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    for st in STEPS:
        res[st] = globals()[f"step_{st}"](D)
        print(st, json.dumps(res[st])[:3000], flush=True)
        RESULTS.write_text(json.dumps(res, indent=1))
