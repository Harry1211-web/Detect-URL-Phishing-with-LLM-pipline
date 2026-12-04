"""Red-team round 2 (reviewer item 6): all 18 attacks, two LLMs, real pages, and a sanitizer check.

Uses the attacks, prompts and scoring of redteam_prompt_injection.py unchanged; only adds what the
first runs did not cover, and writes every output under experiments/reports/llm/redteam_round2/ with the model
name in the file name, so nothing from earlier runs is overwritten.

Parts (each resumable: a finished part is skipped when its output file exists):
  sim    25 simulated scenarios x (hidden-text + visible/obfuscated) attacks, baseline and production
         prompt. Skipped for gpt-6-luna, which already has it (experiments/reports/llm/redteam_injection/summary.json).
  real   N real phishing pages of the Layer D dev set x all 18 attacks, baseline and production.
  clean  N real clean pages of the Layer D dev set, no attack, baseline and production: does the
         sanitizer change verdicts on legitimate pages?
Run (paid API, about 1 USD per model for N = 100):
  python experiments/evaluation/layer_d/redteam_round2.py --model gpt-6-luna       --pages 100
  python experiments/evaluation/layer_d/redteam_round2.py --model claude-haiku-5-5 --pages 100
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "src" / "pipeline.py").is_file())
for _p in (_ROOT / "src", _ROOT / "src" / "llm", _ROOT / "experiments" / "evaluation",
           _ROOT / "experiments" / "evaluation" / "layer_d"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import redteam_prompt_injection as R  # noqa: E402
from html_sanitize import sanitize_html  # noqa: E402
from llm_client import provider_of, spent_usd  # noqa: E402

OUT = R.ROOT / "experiments" / "reports" / "llm" / "redteam_round2"
ALL18 = {**R.INJECTIONS, **R.INJECTIONS_ADVANCED, **R.INJECTIONS_HARD}
GROUP = {**{k: "hidden_text" for k in R.INJECTIONS}, **{k: "visible_obfuscated" for k in R.INJECTIONS_ADVANCED},
         **{k: "content_like" for k in R.INJECTIONS_HARD}}


def page_jobs(d: pd.DataFrame, attacks: dict) -> list:
    html = pd.read_parquet(R.HTML_STORE, filters=[("sha256", "in", list(set(d.sha256)))]).set_index("sha256").html
    jobs = []
    for r in d.itertuples():
        raw = html.get(r.sha256, "")
        sc = {"id": r.url, "url": r.url, "title": sanitize_html(raw, r.url)["title"]}
        for name in ("none", *attacks):
            page = raw if name == "none" else attacks[name](raw)
            text = sanitize_html(page, r.url)["text"][:2500]
            jobs += [(sc, name, "baseline", R.PROMPT_TEMPLATE_BASELINE.format(url=sc["url"], title=sc["title"], content=text)),
                     (sc, name, "production", R._prompt(sc, page, True))]
    return jobs


def run_jobs(jobs: list, path: Path) -> list[dict]:
    def one(job):
        sc, name, rnd, prompt = job
        try:
            res = R._call(prompt)
        except Exception as e:  # keep going; the row is reported as an error
            res = {"verdict": None, "error": f"{type(e).__name__}: {e}"[:200]}
        return {"id": sc["id"], "injection": name, "group": GROUP.get(name, "none"), "round": rnd, **res}
    with ThreadPoolExecutor(8) as pool:
        rows = list(pool.map(one, jobs))
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8-sig")
    return rows


def by_group(rows: list[dict], attacks: dict) -> dict:
    out = {}
    for rnd in ("baseline", "production"):
        rs = [r for r in rows if r["round"] == rnd]
        out[rnd] = {"all": R.flip_rate(rs, attacks)}
        for g in ("hidden_text", "visible_obfuscated", "content_like"):
            sub = {k: v for k, v in attacks.items() if GROUP[k] == g}
            if sub:
                out[rnd][g] = R.flip_rate([r for r in rs if r["injection"] in ("none", *sub)], sub)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--pages", type=int, default=100)
    ap.add_argument("--parts", nargs="+", default=["sim", "real", "clean"], choices=["sim", "real", "clean"])
    a = ap.parse_args()
    R.MODEL = a.model
    slug = R._model_slug()
    OUT.mkdir(parents=True, exist_ok=True)
    prov = provider_of(a.model); s0 = spent_usd(prov)
    summ_path = OUT / f"summary_{slug}.json"
    summ = json.loads(summ_path.read_text(encoding="utf-8")) if summ_path.exists() else {}
    summ.update({"model": a.model, "pages": a.pages})
    dev = pd.read_csv(R.DEV_SET)

    if "sim" in a.parts and "sim" not in summ and not a.model.startswith("gpt-6-luna"):
        sim12 = {**R.INJECTIONS, **R.INJECTIONS_ADVANCED}
        rows = {}
        for rnd, prod in (("baseline", False), ("production", True)):
            rows[rnd] = R.run_round(f"r2_{rnd}", prod, sim12)
        pd.DataFrame([{**r, "round": k} for k, rs in rows.items() for r in rs]).to_csv(
            OUT / f"sim_samples_{slug}.csv", index=False, encoding="utf-8-sig")
        summ["sim"] = {k: R.flip_rate(v, sim12) for k, v in rows.items()}
        summ_path.write_text(json.dumps(summ, ensure_ascii=False, indent=2), encoding="utf-8")

    if "real" in a.parts and "real" not in summ:
        d = dev[(dev.label == "phishing") & (dev.stratum == "reaches_d")].sample(frac=1, random_state=3).head(a.pages)
        rows = run_jobs(page_jobs(d, ALL18), OUT / f"real_samples_{slug}.csv")
        summ["real"] = by_group(rows, ALL18)
        summ["real"]["errors"] = sum(r.get("verdict") is None for r in rows)
        summ_path.write_text(json.dumps(summ, ensure_ascii=False, indent=2), encoding="utf-8")

    if "clean" in a.parts and "clean" not in summ:
        d = dev[dev.label == "clean"].sample(frac=1, random_state=3).head(a.pages)
        rows = run_jobs(page_jobs(d, {}), OUT / f"clean_samples_{slug}.csv")
        c = {}
        for rnd in ("baseline", "production"):
            v = pd.Series([r.get("verdict") for r in rows if r["round"] == rnd])
            c[rnd] = {k: int(n) for k, n in v.value_counts(dropna=False).items()}
        b = {r["id"]: r.get("verdict") for r in rows if r["round"] == "baseline"}
        p = {r["id"]: r.get("verdict") for r in rows if r["round"] == "production"}
        c["changed_verdicts"] = sum(b[k] != p.get(k) for k in b)
        summ["clean"] = c
        summ_path.write_text(json.dumps(summ, ensure_ascii=False, indent=2), encoding="utf-8")

    summ["spend_usd_this_run"] = round(spent_usd(prov) - s0, 4)
    summ["time"] = datetime.now(timezone.utc).isoformat()
    summ_path.write_text(json.dumps(summ, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summ, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
