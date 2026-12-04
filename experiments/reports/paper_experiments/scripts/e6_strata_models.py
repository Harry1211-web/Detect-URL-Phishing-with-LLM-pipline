"""E6: Tranco stratification (E3 / E4) for every Table III model and the Tranco-free controls.
Separates the two ways Tranco enters Layer C: clean training URLs crawled from Tranco-ranked
sites (data) and the Tranco rank as a feature. Each model runs alone (no Layer B) at its own
validation threshold (>= 50 % of val clean recognised), as in Table III.
Per set and stratum (registrable domain ranked / unranked in the pinned training-time list):
misses with a Wilson 95 % CI, clean cleared, ROC-AUC / PR-AUC, misses when the threshold clears
10 / 25 / 50 % of that stratum's clean URLs; per set: share of cleared clean URLs on ranked
domains and misses on ranked domains that are not shared platforms.
Input:  experiments/model_artifacts/baselines/<model>.npz (experiments/evaluation/baselines/{classic,deep,phreshphish_train}.py). No network.
Run:    python e6_strata_models.py [repo root]
Output: results/e6.json, results/e6.md"""
import json, sys
from pathlib import Path
import numpy as np
from sklearn.metrics import roc_auc_score, average_precision_score

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[4]
RESULTS = Path(__file__).resolve().parents[1] / "results"
SCORES = ROOT / "experiments" / "model_artifacts" / "baselines"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "experiments" / "evaluation"))
from baselines.common import threshold_for_clean
from typosquatting.paas_domains import is_untrusted_hosting, is_user_content_host
from url_classifier import host_features as hf
from url_utils import registrable_domain, host_of

SETS = {"test": "Test", "phreshphish": "PhreshPhish", "vi": "Vietnamese"}
CLEAR_RATES = (0.10, 0.25, 0.50)
# file stem -> (label, clean training URLs from the Tranco crawl, Tranco rank as a feature)
MODELS = {
    "urlnet": ("URLNet", True, False),
    "char_cnn": ("Character CNN", True, False),
    "bilstm": ("BiLSTM", True, False),
    "lightgbm_lex": ("LightGBM, lexical", True, False),
    "lightgbm_host": ("LightGBM + host (network)", True, True),
    "layer_c": ("Layer C (production model)", True, True),
    "layer_c_refit": ("Layer C refit", True, True),
    "layer_c_no_tranco": ("Layer C refit, no Tranco feature", True, False),
    "phreshphish_bilstm": ("BiLSTM, PhreshPhish-trained", False, False),
    "phreshphish_lightgbm_lex": ("LightGBM lexical, PhreshPhish-trained", False, False),
    "phreshphish_layer_c_recipe": ("Layer C recipe, PhreshPhish-trained", False, True),
}
SEED_RUNS = ("layer_c_refit", "layer_c_no_tranco")  # also <stem>_seed43 / _seed44 when present


def wilson(k: int, n: int, z: float = 1.96) -> list:
    if n == 0:
        return [None, None]
    p = k / n; d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d; h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(100 * max(0.0, c - h), 3), round(100 * min(1.0, c + h), 3)]


def stratum(y: np.ndarray, s: np.ndarray, t: float) -> dict:
    ph, cl = y == 1, y == 0
    missed = int((ph & (s < t)).sum()); cleared = int((cl & (s < t)).sum())
    out = {"n_ph": int(ph.sum()), "missed": missed,
           "miss_pct": round(100 * missed / max(1, ph.sum()), 3), "miss_ci": wilson(missed, int(ph.sum())),
           "n_cl": int(cl.sum()), "cleared": cleared, "cleared_pct": round(100 * cleared / max(1, cl.sum()), 2)}
    if ph.any() and cl.any():
        out["roc_auc"] = round(float(roc_auc_score(y, s)), 4)
        out["pr_auc"] = round(float(average_precision_score(y, s)), 4)
        clean = np.sort(s[cl])
        for r in CLEAR_RATES:  # threshold that clears r of this stratum's clean URLs (score <= c)
            c = clean[int(np.ceil(r * len(clean))) - 1]
            out[f"miss_at_clear_{int(r * 100)}"] = round(100 * float((s[ph] <= c).mean()), 3)
    return out


def platform(url: str) -> bool:
    return is_untrusted_hosting(registrable_domain(url)) or is_user_content_host(host_of(url))


def main() -> int:
    rank = hf._tranco_rank()  # pinned training-time list (src/url_classifier/weights/)
    strata, plat = {}, {}
    stems = [m for m in MODELS if (SCORES / f"{m}.npz").exists()]
    stems += [f"{m}_seed{s}" for m in SEED_RUNS for s in (43, 44) if (SCORES / f"{m}_seed{s}.npz").exists()]
    res = {"tranco_list": hf.rank_path().name, "rule": "model alone, val threshold recognising >= 50 % of val clean",
           "models": {}}
    for stem in stems:
        z = np.load(SCORES / f"{stem}.npz")
        base = stem.split("_seed")[0]
        label, data, feat = MODELS[base]
        t = threshold_for_clean(z["val"], z["y_val"])
        r = {"label": label + (f" (seed {stem.split('_seed')[1]})" if "_seed" in stem else ""),
             "tranco_clean_data": data, "tranco_feature": feat, "threshold": t, "sets": {}}
        for s in SETS:
            urls, y, sc = z[f"url_{s}"], z[f"y_{s}"], z[s]
            if s not in strata:  # same URL order in every file
                strata[s] = np.array([registrable_domain(u) in rank for u in urls])
                plat[s] = np.array([platform(u) for u in urls])
            rk = strata[s]
            ranked, unranked = stratum(y[rk], sc[rk], t), stratum(y[~rk], sc[~rk], t)
            cleared_cl = (y == 0) & (sc < t)
            other = rk & ~plat[s] & (y == 1)
            r["sets"][s] = {"ranked": ranked, "unranked": unranked,
                            "all_missed": ranked["missed"] + unranked["missed"],
                            "ranked_share_of_cleared_clean": round(100 * float(rk[cleared_cl].mean()), 2)
                            if cleared_cl.any() else None,
                            "ranked_nonplatform": {"n_ph": int(other.sum()), "missed": int((other & (sc < t)).sum())}}
        res["models"][stem] = r
        print(stem, {s: (v["ranked"]["missed"], v["unranked"]["missed"]) for s, v in r["sets"].items()}, flush=True)
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "e6.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    (RESULTS / "e6.md").write_text(table(res), encoding="utf-8")
    return 0


def table(res: dict) -> str:
    """Markdown summary: one row per model x set."""
    head = ("| Model | Tranco data | Tranco feature | Set | Ranked miss % [CI] (n) | Unranked miss % [CI] (n) "
            "| Ranked clean cleared % | Unranked clean cleared % | Cleared clean on ranked % "
            "| AUC ranked / unranked | Miss @ clear 50 % ranked / unranked |\n|" + "---|" * 11 + "\n")
    rows = []
    for r in res["models"].values():
        for s, v in r["sets"].items():
            a, b = v["ranked"], v["unranked"]
            f = lambda d: f"{d['miss_pct']} [{d['miss_ci'][0]}, {d['miss_ci'][1]}] ({d['missed']}/{d['n_ph']})"
            rows.append(f"| {r['label']} | {'yes' if r['tranco_clean_data'] else 'no'} | "
                        f"{'yes' if r['tranco_feature'] else 'no'} | {SETS[s]} | {f(a)} | {f(b)} | "
                        f"{a['cleared_pct']} | {b['cleared_pct']} | {v['ranked_share_of_cleared_clean']} | "
                        f"{a.get('roc_auc', '-')} / {b.get('roc_auc', '-')} | "
                        f"{a.get('miss_at_clear_50', '-')} / {b.get('miss_at_clear_50', '-')} |")
    return f"# E6: Tranco strata per model\n\nList: {res['tranco_list']}. Rule: {res['rule']}.\n\n" + head + "\n".join(rows) + "\n"


if __name__ == "__main__":
    sys.exit(main())
