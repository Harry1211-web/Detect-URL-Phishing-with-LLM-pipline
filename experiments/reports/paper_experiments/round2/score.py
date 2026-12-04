"""Re-score test / PhreshPhish / VN with the production B flag + Layer C (same as e4_strata.scored)."""
import sys, time
from pathlib import Path
import numpy as np, pandas as pd
ROOT = Path(sys.argv[1]); OUT = Path(sys.argv[2])
sys.path.insert(0, str(ROOT / "src"))
from typosquatting.typosquatting import check_typosquatting_deep
from url_classifier import predict, host_features as hf
from url_utils import registrable_domain
print("uses_network", predict.uses_network(), flush=True)
df = pd.read_csv(ROOT / "dataset/urls/urls_labeled.csv")
z = np.load(ROOT / "experiments/model_artifacts/baselines/layer_c.npz", allow_pickle=True)
pp = pd.DataFrame({"url": z["url_phreshphish"], "y": z["y_phreshphish"]})
pp["label"] = np.where(pp.y == 1, "phishing", "clean")
vp = pd.read_csv(ROOT / "data/test_sets/vi/phishing.csv")[["url"]].assign(label="phishing")
vc = pd.read_csv(ROOT / "data/test_sets/vi/clean.csv")[["url"]].assign(label="clean")
sets = {"vn": pd.concat([vp, vc]), "phreshphish": pp[["url", "label"]],
        "test": df[df.split == "test"][["url", "label", "group"]]}
rank = hf._tranco_rank()
for name, d in sets.items():
    t = time.time(); d = d.reset_index(drop=True).copy(); urls = d.url.tolist()
    d["B"] = [check_typosquatting_deep(u)["flag"] is True for u in urls]
    parts = [predict.score_urls(urls[i:i + 4096], host_mode="cache") for i in range(0, len(urls), 4096)]
    d["score"] = np.concatenate([p[0] for p in parts]); d["thr"] = np.concatenate([p[1] for p in parts])
    d["dom"] = [registrable_domain(u) for u in urls]
    d["rank"] = [rank.get(x) for x in d.dom]
    d.to_csv(OUT / f"scores_{name}.csv", index=False)
    ph = d.label == "phishing"; cl = ~d.B & (d.score < d.thr)
    print(name, len(d), "missed", int((cl & ph).sum()), "/", int(ph.sum()), "cleared", round(100*(cl & ~ph).sum()/(~ph).sum(),1), f"{time.time()-t:.0f}s", flush=True)
