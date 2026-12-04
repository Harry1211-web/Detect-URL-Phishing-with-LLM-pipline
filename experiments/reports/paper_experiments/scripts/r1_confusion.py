"""MC: 3-class confusion matrices (phishing / suspicious / clean) of the full pipeline on the live
runs, split by who decided (LLM vs fallback warning vs gate/shortcut). Adds key 'confusion3' to r1.json.
Run: python r1_confusion.py   (no network, reads stored live results)"""
import json
from collections import Counter
from pathlib import Path
R = Path(__file__).resolve().parents[3]
RES = R / "paper_experiments/results"
RUNS = {"vi_live_gpt-6-luna": R / "live/vi_vi_final_gpt.json",
        "vi_live_claude-haiku-5-5": R / "live/vi_vi_final_haiku.json",
        "fresh_feed_phishing_e1": RES / "e1_live.json",          # phishing side (clean side failed)
        "fresh_feed_e1b": RES / "e1b_live.json"}                 # seen-domain phishing + clean side
V = ("phishing", "suspicious", "clean")

def route(d):
    d = d or ""
    return "llm" if d.startswith("D_") else "fallback" if d.startswith("fallback") else "other"

out = {}
for name, f in RUNS.items():
    det = [r for r in json.loads(f.read_text())["details"] if r.get("verdict") in V]
    m = {lab: {v: sum(1 for r in det if r["label"] == lab and r["verdict"] == v) for v in V}
         for lab in ("phishing", "clean")}
    by = {lab: {rt: dict(Counter(r["verdict"] for r in det if r["label"] == lab and route(r.get("decided_by")) == rt))
                for rt in ("llm", "fallback", "other")} for lab in ("phishing", "clean")}
    out[name] = {"matrix": {k: v for k, v in m.items() if sum(v.values())}, "by_route": by,
                 "excluded_errors": sum(1 for r in json.loads(f.read_text())["details"] if r.get("verdict") not in V)}
res = json.loads((RES / "r1.json").read_text()); res["confusion3"] = out
(RES / "r1.json").write_text(json.dumps(res, indent=1))
for k, v in out.items():
    print(k, v["matrix"], "excluded", v["excluded_errors"]); print("   ", v["by_route"])
