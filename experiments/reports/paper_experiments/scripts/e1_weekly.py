"""E1 repeated weekly (reviewer item 3): one fresh OpenPhish snapshot per run, Layer A bypassed.
Same sampling and pipeline as e1_live.py, plus: the feed is refreshed first, and URLs or registrable
domains already used in an earlier snapshot are excluded, so weekly samples do not overlap.
Run inside the api image, as e1_live.py:  python e1_weekly.py      (paid LLM, live page fetches)
Output: /exp/out/e1_weekly_<YYYY-MM-DD>.json; summary: python e1_weekly_an.py"""
import glob, gzip, json, random, sys, time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
sys.path.insert(0, "/app/src")
sys.path.insert(0, "/app/evaluation")  # evaluate_live.py, mounted from experiments/evaluation
import pipeline
from blocklist.updater import update
from evaluate_live import top_site_urls
from llm.llm_client import DEFAULT_MODEL, provider_of, spent_usd
from url_utils import registrable_domain, ensure_scheme

N_PH, N_CL, PER_DOMAIN = 200, 200, 2
OUT = Path("/exp/out"); OUT.mkdir(parents=True, exist_ok=True)
day = datetime.now(timezone.utc).strftime("%Y-%m-%d"); SEED = int(day.replace("-", ""))
update(force=True)
train = pd.read_csv("/app/dataset/urls/urls_labeled.csv", usecols=["url"]).url
known = {registrable_domain(u) for u in train}
used_url, used_dom = set(), set()
for f in glob.glob(str(OUT / "e1_live.json")) + glob.glob(str(OUT / "e1_weekly_*.json")):
    for r in json.load(open(f))["details"]:
        if r["label"] == "phishing":
            used_url.add(r["url"]); used_dom.add(registrable_domain(r["url"]))
with gzip.open("/app/data/blocklist/openphish.txt.gz", "rt", encoding="utf-8", errors="ignore") as f:
    feed = [ensure_scheme(l.strip()) for l in f if l.strip() and not l.startswith("#")]
rng = random.Random(SEED); rng.shuffle(feed)
per, seen_dom, overlap, ph = defaultdict(int), 0, 0, []
for u in feed:
    d = registrable_domain(u)
    if d in known:
        seen_dom += 1; continue
    if u in used_url or d in used_dom:
        overlap += 1; continue
    if per[d] < PER_DOMAIN:
        per[d] += 1; ph.append(u)
ph = ph[:N_PH]
cl = [u for u, _ in top_site_urls(N_CL, SEED)]  # returns (url, "clean") pairs, as in e1b_live.py
print(day, "feed", len(feed), "known-domain", seen_dom, "earlier-snapshot", overlap, "phish", len(ph), "clean", len(cl), flush=True)

real_a = pipeline.check_blocklist
def no_a(url):
    r = dict(real_a(url)); r["flag"] = False; return r
pipeline.check_blocklist = no_a

def run(job):
    url, label = job; t0 = time.perf_counter()
    try:
        r = pipeline.analyze_url(url, llm_model=DEFAULT_MODEL)
    except Exception as e:
        return {"url": url, "label": label, "verdict": None, "decided_by": f"error:{type(e).__name__}"}
    L = r["layers"]; d = L.get("D_llm") or {}; c = L.get("C_classifier") or {}; b = L.get("B_typosquatting") or {}
    return {"url": url, "label": label, "verdict": r["verdict"], "decided_by": r["decided_by"],
            "b_flag": b.get("flag"), "c_label": c.get("label"), "c_score": c.get("score"),
            "llm_verdict": d.get("verdict"), "llm_unusable": d.get("timed_out"),
            "latency_s": round(time.perf_counter() - t0, 2)}

provider = provider_of(DEFAULT_MODEL); s0 = spent_usd(provider)
jobs = [(u, "phishing") for u in ph] + [(u, "clean") for u in cl]
with ThreadPoolExecutor(8) as pool:
    rows = list(pool.map(run, jobs))
out = {"time": datetime.now(timezone.utc).isoformat(), "model": DEFAULT_MODEL, "feed": len(feed),
       "feed_on_known_domains": seen_dom, "excluded_earlier_snapshot": overlap,
       "spend_usd": round(spent_usd(provider) - s0, 4), "details": rows}
(OUT / f"e1_weekly_{day}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
for lb in ("phishing", "clean"):
    rs = [r for r in rows if r["label"] == lb]
    print(lb, len(rs), Counter(r["verdict"] for r in rs), Counter(r["decided_by"] for r in rs))
print("spend", out["spend_usd"])
