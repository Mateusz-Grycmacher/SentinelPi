"""Benchmark Edge TPU person models on an eval set built by build_eval_set.py.

For every model reports:
  - ops left on CPU (everything except edgetpu-custom-op), latency (invoke / end-to-end)
  - ROC AUC of person_score (person vs not_person)
  - recall per category at the threshold giving <= --fpr false positives on negatives,
    and at a fixed threshold 0.5

Usage (inside the container, from repo root):
  python3 -m tools.benchmark --data data/eval models/*.tflite
"""

import argparse
import csv
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.detector import RotationTTA, SSDPersonDetector

POS_CATS = ["full", "rot90", "rot180", "head", "arm", "legs"]


def roc_auc(pos, neg):
    """Probability that a random positive scores higher than a random negative."""
    scores = np.concatenate([pos, neg])
    order = scores.argsort(kind="mergesort")
    ranks = np.empty(len(scores))
    ranks[order] = np.arange(1, len(scores) + 1)
    # average ranks for ties
    for v in np.unique(scores):
        m = scores == v
        if m.sum() > 1:
            ranks[m] = ranks[m].mean()
    return (ranks[: len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def cpu_ops(interpreter):
    try:
        ops = interpreter._get_ops_details()
    except AttributeError:
        return "?"
    names = [o["op_name"] for o in ops if o["op_name"] != "edgetpu-custom-op"]
    return ",".join(sorted(set(names))) or "-"


def evaluate(model_path, samples, data_dir, fpr, tta=()):
    det = SSDPersonDetector(model_path, box_threshold=0.01)
    if tta:
        det = RotationTTA(det, tta)
    inv_ms, e2e_ms, scores = [], [], []
    for s in samples:
        img = cv2.cvtColor(cv2.imread(str(data_dir / s["path"])), cv2.COLOR_BGR2RGB)
        t0 = time.perf_counter()
        r = det.predict(img)
        e2e_ms.append((time.perf_counter() - t0) * 1000)
        inv_ms.append(r.inference_ms)
        scores.append(r.person_score)
    scores = np.array(scores)
    labels = np.array([int(s["label"]) for s in samples])
    cats = np.array([s["category"] for s in samples])
    pos, neg = scores[labels == 1], scores[labels == 0]

    # smallest threshold with FP rate <= fpr
    thr = float(np.quantile(neg, 1 - fpr, method="higher")) + 1e-6
    res = {
        "model": model_name(model_path, tta),
        "input": "x".join(map(str, det.input_size)),
        "cpu_ops": cpu_ops(det.interpreter),
        "invoke_ms": statistics.median(inv_ms),
        "e2e_ms": statistics.median(e2e_ms),
        "auc": roc_auc(pos, neg),
        "thr_at_fpr": thr,
        "recall_at_fpr": {},
        "recall_at_05": {},
        "fpr_at_05": float((neg >= 0.5).mean()),
    }
    for c in POS_CATS + ["all"]:
        m = (labels == 1) if c == "all" else (cats == c)
        res["recall_at_fpr"][c] = float((scores[m] >= thr).mean())
        res["recall_at_05"][c] = float((scores[m] >= 0.5).mean())
    per_sample = [(s["path"], float(v)) for s, v in zip(samples, scores)]
    return res, per_sample


def model_name(path, tta=()):
    name = Path(path).name.replace("_edgetpu.tflite", "")
    return name + ("+tta" + "_".join(map(str, tta)) if tta else "")


def print_table(results, fpr):
    cols = POS_CATS + ["all"]
    hdr = f"{'model':48} {'input':>7} {'inv ms':>7} {'e2e ms':>7} {'AUC':>6} {'thr':>5} | " + " ".join(
        f"{c:>6}" for c in cols
    )
    print(f"\nRecall per category at threshold giving <= {fpr:.1%} false positives on negatives")
    print(hdr)
    print("-" * len(hdr))
    for r in results:
        print(
            f"{r['model']:48} {r['input']:>7} {r['invoke_ms']:7.1f} {r['e2e_ms']:7.1f} {r['auc']:6.3f} {r['thr_at_fpr']:5.2f} | "
            + " ".join(f"{r['recall_at_fpr'][c]:6.1%}" for c in cols)
        )
    print("\nRecall at fixed threshold 0.5 (FPR in last column)")
    for r in results:
        print(
            f"{r['model']:48} "
            + " ".join(f"{r['recall_at_05'][c]:6.1%}" for c in cols)
            + f"   FPR {r['fpr_at_05']:.1%}"
        )
    print("\nOps on CPU:")
    for r in results:
        print(f"  {r['model']:48} {r['cpu_ops']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--data", default="data/eval")
    ap.add_argument("--fpr", type=float, default=0.01)
    ap.add_argument("--out", default="data/results")
    ap.add_argument("--tta", default="", help="extra rotations, e.g. 90 or 90,270")
    ap.add_argument("--single", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    data_dir = Path(args.data)
    with open(data_dir / "manifest.csv") as f:
        samples = list(csv.DictReader(f))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    tta = tuple(int(v) for v in args.tta.split(",") if v)
    if args.single:
        # Child process: evaluate one model, write its result file.
        res, per_sample = evaluate(args.models[0], samples, data_dir, args.fpr, tta)
        with open(out / f"{res['model']}.csv", "w", newline="") as f:
            csv.writer(f).writerows([("path", "score"), *per_sample])
        (out / f"{res['model']}.json").write_text(json.dumps(res, indent=2))
        return

    # Each model runs in a fresh process: a USB/TPU failure on one model
    # does not take down the whole benchmark.
    results = []
    for i, m in enumerate(args.models, 1):
        print(f"[{i}/{len(args.models)}] {m}", flush=True)
        cmd = [
            sys.executable,
            "-m",
            "tools.benchmark",
            "--single",
            "--data",
            args.data,
            "--fpr",
            str(args.fpr),
            "--out",
            args.out,
            "--tta",
            args.tta,
            m,
        ]
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
        name = model_name(m, tta)
        res_file = out / f"{name}.json"
        if proc.returncode != 0 or not res_file.exists():
            err = (proc.stderr.strip().splitlines() or ["?"])[-1]
            print(f"    FAILED (exit {proc.returncode}): {err}", flush=True)
            continue
        results.append(json.loads(res_file.read_text()))
    (out / "summary.json").write_text(json.dumps(results, indent=2))
    print_table(results, args.fpr)


if __name__ == "__main__":
    main()
