"""Tranco-free control: URL models trained on the PhreshPhish train split instead of our corpus,
whose clean URLs were crawled from Tranco-ranked sites.

  build  PhreshPhish train split (url / label / date columns only) -> dataset/external/phreshphish_train.csv:
         duplicates and over-long URLs dropped, every site (build_dataset.site_group) or URL that
         appears in an evaluation set (our test split, PhreshPhish external set, Vietnamese set,
         Layer D dev / test) dropped, at most MAX_PER_SITE URLs per (site, label), split by site
         into train / val (VAL_SHARE).
  train  models scored on the same evaluation sets and rule as the other baselines (threshold from
         the PhreshPhish val split, >= 50 % of its clean URLs recognised):
           bilstm          character BiLSTM alone (baselines/deep.py): no Tranco data at all
           lightgbm_lex    LightGBM on lexical features (baselines/classic.py): no Tranco data at all
           layer_c_recipe  Layer C recipe (cross-fitted BiLSTM + XGBoost on lexical features + Tranco
                           rank, pinned list): Tranco as a feature only, not as a clean-URL source
Run:    python experiments/evaluation/baselines/phreshphish_train.py build
        python experiments/evaluation/baselines/phreshphish_train.py train [--models bilstm lightgbm_lex layer_c_recipe]
Output: experiments/reports/baselines/phreshphish_<model>.json, experiments/model_artifacts/baselines/phreshphish_<model>.npz,
        experiments/reports/baselines/phreshphish_train_build.json (row counts, Tranco-ranked share of clean)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "src" / "pipeline.py").is_file())
for _p in (_ROOT / "src", _ROOT / "src" / "llm", _ROOT / "experiments" / "evaluation",
           _ROOT / "experiments" / "evaluation" / "layer_d"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
from common import (  # noqa: E402
    EVAL_SETS, OUT_DIR, ROOT, b_flags_for, evaluate_scores, load_splits, save, save_scores,
)
from data_collection.build_dataset import MAX_URL_LEN, site_group  # noqa: E402
from url_utils import normalize_url, registrable_domain  # noqa: E402

HF_FILES = "datasets/phreshphish/phreshphish/data/train-*.parquet"
DATA = ROOT / "dataset" / "external" / "phreshphish_train.csv"
LAYER_D_SETS = [ROOT / "dataset" / "external" / f"layer_d_{s}.csv" for s in ("dev", "test")]
MAX_PER_SITE = 10  # same cap as build_dataset.py
VAL_SHARE = 15  # % of sites
SEED = 42
DL_EPOCHS = 12  # epochs of the selection run (layer_c_selection.py dl)
MODELS = ("bilstm", "lightgbm_lex", "layer_c_recipe")


def _is_val(group: str) -> bool:
    return int(hashlib.md5(f"phreshphish:{group}".encode()).hexdigest(), 16) % 100 < VAL_SHARE


def build() -> int:
    import pyarrow.parquet as pq
    from huggingface_hub import HfFileSystem
    from url_classifier import host_features as hf
    fs = HfFileSystem()
    parts = []
    for path in sorted(fs.glob(HF_FILES)):
        parts.append(pq.ParquetFile(path, filesystem=fs).read(columns=["url", "label", "date"]).to_pandas())
        print(f"{path.rsplit('/', 1)[-1]}: {len(parts[-1])} rows", flush=True)
    df = pd.concat(parts, ignore_index=True)
    n = {"raw": len(df)}
    df["label"] = df.label.map({"phish": "phishing", "benign": "clean"})
    df = df[df.label.notna() & df.url.str.len().between(1, MAX_URL_LEN)]
    df["norm"] = df.url.map(normalize_url)
    df = df.drop_duplicates("norm")
    n["deduplicated"] = len(df)

    # Evaluation URLs and their sites never reach training
    sp = load_splits()
    ev = pd.concat([sp[s].url for s in EVAL_SETS] + [pd.read_csv(p, usecols=["url"]).url
                                                      for p in LAYER_D_SETS if p.exists()])
    ev_norm, ev_groups = set(ev.map(normalize_url)), set(ev.map(site_group))
    df["group"] = df.url.map(site_group)
    df = df[~df.norm.isin(ev_norm) & ~df.group.isin(ev_groups)]
    n["outside_eval_sites"] = len(df)

    df = df.sample(frac=1, random_state=SEED).groupby(["group", "label"]).head(MAX_PER_SITE)
    df["split"] = np.where(df.group.map(_is_val), "val", "train")
    out = df[["url", "label", "date", "group", "split"]].sort_values(["split", "label", "date"])
    DATA.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(DATA, index=False)

    rank = hf._tranco_rank()  # pinned list of the production model
    ranked = out.url.map(lambda u: registrable_domain(u) in rank)
    stats = {"rows": n, "kept": {f"{s}/{lab}": int(k) for (s, lab), k in out.groupby(["split", "label"]).size().items()},
             "dates": [str(out.date.min()), str(out.date.max())],
             "tranco_ranked_share": {lab: round(float(ranked[out.label == lab].mean()), 4)
                                     for lab in ("clean", "phishing")},
             "tranco_list": str(hf.rank_path().name)}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "phreshphish_train_build.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    print(json.dumps(stats, indent=1), "->", DATA)
    return 0


def _splits() -> dict[str, pd.DataFrame]:
    """train / val from PhreshPhish, evaluation sets as for every other baseline."""
    pp = pd.read_csv(DATA)
    pp["y"] = (pp.label == "phishing").astype(np.int64)
    pp["verified"] = True
    out = {s: pp[pp.split == s].reset_index(drop=True) for s in ("train", "val")}
    ev = load_splits()
    out.update({s: ev[s] for s in EVAL_SETS})
    return out


def score_bilstm(splits: dict, device: str) -> tuple[dict, dict]:
    from deep import predict, train
    from url_classifier.model import encode_urls
    data = {s: (encode_urls(d.url.tolist()).astype(np.int16), np.zeros((len(d), 1), np.int32))
            for s, d in splits.items()}
    model, log = train("bilstm", data, splits["train"].y.to_numpy(), splits["val"].y.to_numpy(),
                       device, DL_EPOCHS, SEED)
    return {s: predict(model, *data[s], device) for s in data if s != "train"}, {"epochs": log}


def score_lightgbm_lex(splits: dict) -> tuple[dict, dict]:
    from classic import fit_predict
    from url_classifier.features import feature_matrix
    x = {s: feature_matrix(d.url.tolist()) for s, d in splits.items()}
    return fit_predict("lightgbm_lex", x, splits["train"].y.to_numpy(), splits["val"].y.to_numpy()), {}


def score_layer_c_recipe(splits: dict, device: str) -> tuple[dict, dict]:
    """Production recipe without network data: cross-fitted BiLSTM (out-of-fold train score) +
    XGBoost branches on lexical features, Tranco rank and the DL score."""
    from url_classifier import train as T
    tr = splits["train"].assign(dl_part=T.dl_split(splits["train"]))
    models, oof, log = T.cross_fit_dl("bilstm", tr, splits["val"], device, DL_EPOCHS, SEED)
    dl = {"train": oof, **{s: T.dl_scores(models, "bilstm", splits[s].url.tolist(), device)
                           for s in ("val", *EVAL_SETS)}}
    sets = {"train": tr, **{s: splits[s] for s in ("val", *EVAL_SETS)}}
    M = {k: T.with_dl_score(T.base_matrices(d, network=False), dl[k]) for k, d in sets.items()}
    B = T.fit_branches("xgboost", M, {k: d.y.to_numpy() for k, d in sets.items()}, SEED)
    return {s: B["score"][s] for s in ("val", *EVAL_SETS)}, {"dl_training": log,
                                                             "dl_val_scores": "bilstm"}


def train_models(names: list[str]) -> int:
    import torch
    device = "cuda" if torch.cuda.is_available() else "cpu"
    splits = _splits()
    b_flags = b_flags_for(splits)
    for name in names:
        t0 = time.time()
        if name == "bilstm":
            scores, extra = score_bilstm(splits, device)
        elif name == "lightgbm_lex":
            scores, extra = score_lightgbm_lex(splits)
        else:
            scores, extra = score_layer_c_recipe(splits, device)
        out = f"phreshphish_{name}"
        extra.update({"train_data": str(DATA.relative_to(ROOT)), "train_rows": len(splits["train"]),
                      "seconds": round(time.time() - t0)})
        print(out, flush=True)
        save(evaluate_scores(out, scores, splits, b_flags, extra))
        save_scores(out, scores, splits)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=("build", "train"))
    ap.add_argument("--models", nargs="+", choices=MODELS, default=list(MODELS))
    args = ap.parse_args()
    return build() if args.step == "build" else train_models(args.models)


if __name__ == "__main__":
    sys.exit(main())
