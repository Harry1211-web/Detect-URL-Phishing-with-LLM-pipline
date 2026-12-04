"""Per-snapshot and pooled E1 results, with LLM detections kept apart from fallback warnings.
Run: python e1_weekly_an.py [results dir]   (default: ../results)"""
import glob, json, sys
from pathlib import Path
from math import sqrt
D = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "results"
def wilson(k, n, z=1.96):
    if not n: return (float("nan"),) * 2
    p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d; h = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (100 * max(0, c - h), 100 * min(1, c + h))
E = glob.escape(str(D))
files = sorted(glob.glob(E + "/e1_live.json")) + sorted(glob.glob(E + "/e1_weekly_*.json"))
pool = {"n": 0, "safe": 0, "llm_dec": 0, "llm_safe": 0, "llm_phish": 0, "fallback": 0, "gate_clear": 0}
print("snapshot | phishing | called safe [CI] | LLM decided | LLM safe | LLM phishing/suspicious | fallback | clean URLs safe")
for f in files:
    d = json.load(open(f)); ph = [r for r in d["details"] if r["label"] == "phishing"]; cl = [r for r in d["details"] if r["label"] == "clean"]
    s = {"n": len(ph), "safe": sum(r["verdict"] == "clean" for r in ph),
         "llm_dec": sum(r["decided_by"] == "D_llm" for r in ph),
         "llm_safe": sum(r["decided_by"] == "D_llm" and r["verdict"] == "clean" for r in ph),
         "fallback": sum(str(r["decided_by"]).startswith("fallback") for r in ph),
         "gate_clear": sum(r["decided_by"] == "C_classifier" and r["verdict"] == "clean" for r in ph)}
    s["llm_phish"] = s["llm_dec"] - s["llm_safe"]
    for k in pool: pool[k] += s[k]
    lo, hi = wilson(s["safe"], s["n"])
    print(f"{Path(f).stem} | {s['n']} | {s['safe']} [{lo:.1f}, {hi:.1f}] | {s['llm_dec']} | {s['llm_safe']} | {s['llm_phish']} | {s['fallback']} | {sum(r['verdict'] == 'clean' for r in cl)}/{len(cl)}")
lo, hi = wilson(pool["safe"], pool["n"]); lo2, hi2 = wilson(pool["llm_safe"], pool["llm_dec"])
print(f"POOLED | {pool['n']} | {pool['safe']} [{lo:.1f}, {hi:.1f}] | {pool['llm_dec']} | {pool['llm_safe']} [{lo2:.1f}, {hi2:.1f}] | {pool['llm_phish']} | {pool['fallback']}")
