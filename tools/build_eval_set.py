"""Build a person / not_person evaluation set from COCO val2017.

Categories (label in brackets):
  full      [1] whole image, largest person covers >= MIN_PERSON_AREA of it
  rot90     [1] same kind of image rotated 90 deg (lying / unusual pose)
  rot180    [1] rotated 180 deg (upside down)
  head      [1] crop around face keypoints (person very close to the camera)
  arm       [1] crop around shoulder-elbow-wrist of one arm
  legs      [1] crop around hips-knees-ankles
  neg_full  [0] whole image without any person
  neg_crop  [0] random crop of an image without any person (matches crop statistics)

Usage (inside the container):
  python3 tools/build_eval_set.py --ann annotations/ --out data/eval
"""

import argparse
import csv
import json
import random
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

URL = "http://images.cocodataset.org/val2017/{:012d}.jpg"
MIN_PERSON_AREA = 0.10  # "few-pixel" people are out of scope
MIN_CROP = 96  # px, crops smaller than this are skipped

HEAD = [0, 1, 2, 3, 4]  # nose, eyes, ears
ARMS = [[5, 7, 9], [6, 8, 10]]  # shoulder, elbow, wrist (L, R)
LEGS = [11, 12, 13, 14, 15, 16]  # hips, knees, ankles


def kp_points(ann, idxs, min_visible):
    kps = np.array(ann["keypoints"]).reshape(-1, 3)
    pts = kps[idxs]
    pts = pts[pts[:, 2] > 0][:, :2]
    return pts if len(pts) >= min_visible else None


def box_from_points(pts, pad, min_side, img_w, img_h, square=False):
    x0, y0 = pts.min(0)
    x1, y1 = pts.max(0)
    w, h = max(x1 - x0, 1), max(y1 - y0, 1)
    if square:
        w = h = max(w, h)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    w, h = max(w * (1 + 2 * pad), min_side), max(h * (1 + 2 * pad), min_side)
    bx0, by0 = int(max(0, cx - w / 2)), int(max(0, cy - h / 2))
    bx1, by1 = int(min(img_w, cx + w / 2)), int(min(img_h, cy + h / 2))
    if bx1 - bx0 < MIN_CROP or by1 - by0 < MIN_CROP:
        return None
    return bx0, by0, bx1, by1


def download(image_id, cache):
    path = cache / f"{image_id:012d}.jpg"
    if not path.exists():
        urllib.request.urlretrieve(URL.format(image_id), path)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ann", required=True, help="dir with person_keypoints_val2017.json, instances_val2017.json")
    ap.add_argument("--out", default="data/eval")
    ap.add_argument("--n", type=int, default=120, help="samples per category")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    ann_dir, out = Path(args.ann), Path(args.out)
    cache = out / "_coco"
    cache.mkdir(parents=True, exist_ok=True)

    kp = json.loads((ann_dir / "person_keypoints_val2017.json").read_text())
    inst = json.loads((ann_dir / "instances_val2017.json").read_text())
    images = {im["id"]: im for im in kp["images"]}
    persons = defaultdict(list)
    for a in kp["annotations"]:
        persons[a["image_id"]].append(a)
    # Negatives: no person annotation at all (incl. crowd regions)
    with_person = {a["image_id"] for a in inst["annotations"] if a["category_id"] == 1}
    annotated = {a["image_id"] for a in inst["annotations"]}
    negatives = sorted(annotated - with_person)

    # Candidate positive images: dominant person large enough, no crowd
    big = []
    for iid, anns in persons.items():
        im = images[iid]
        if any(a["iscrowd"] for a in anns):
            continue
        if max(a["area"] for a in anns) / (im["width"] * im["height"]) >= MIN_PERSON_AREA:
            big.append(iid)
    big.sort()
    rng.shuffle(big)

    # Part crops: (category, image_id, box)
    parts = defaultdict(list)
    for iid in sorted(persons):
        im = images[iid]
        for a in persons[iid]:
            if a["iscrowd"] or a["num_keypoints"] < 5:
                continue
            W, H = im["width"], im["height"]
            pts = kp_points(a, HEAD, 4)
            if pts is not None:
                b = box_from_points(pts, 0.9, 0, W, H, square=True)
                if b:
                    parts["head"].append((iid, b))
            for arm in ARMS:
                pts = kp_points(a, arm, 3)
                if pts is not None:
                    b = box_from_points(pts, 0.25, 0, W, H)
                    if b:
                        parts["arm"].append((iid, b))
            pts = kp_points(a, LEGS, 5)
            if pts is not None:
                b = box_from_points(pts, 0.15, 0, W, H)
                if b:
                    parts["legs"].append((iid, b))
    for v in parts.values():
        rng.shuffle(v)

    n = args.n
    samples = []  # (category, label, image_id, transform)
    samples += [("full", 1, i, None) for i in big[:n]]
    samples += [("rot90", 1, i, "rot90") for i in big[n : 2 * n]]
    samples += [("rot180", 1, i, "rot180") for i in big[2 * n : 3 * n]]
    for cat in ("head", "arm", "legs"):
        samples += [(cat, 1, i, ("crop", b)) for i, b in parts[cat][:n]]
    rng.shuffle(negatives)
    samples += [("neg_full", 0, i, None) for i in negatives[: 2 * n]]
    for i in negatives[2 * n : 4 * n]:
        im = images[i]
        W, H = im["width"], im["height"]
        s = rng.uniform(0.25, 0.6)
        w, h = int(W * s * rng.uniform(0.7, 1.3)), int(H * s)
        w, h = min(max(w, MIN_CROP), W), min(max(h, MIN_CROP), H)
        x, y = rng.randint(0, W - w), rng.randint(0, H - h)
        samples.append(("neg_crop", 0, i, ("crop", (x, y, x + w, y + h))))

    ids = sorted({s[2] for s in samples})
    print(f"Downloading {len(ids)} COCO images...")
    with ThreadPoolExecutor(16) as pool:
        paths = dict(zip(ids, pool.map(lambda i: download(i, cache), ids)))

    rows = []
    for k, (cat, label, iid, tr) in enumerate(samples):
        img = cv2.imread(str(paths[iid]))
        if tr == "rot90":
            img = cv2.rotate(img, rng.choice([cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE]))
        elif tr == "rot180":
            img = cv2.rotate(img, cv2.ROTATE_180)
        elif tr:
            x0, y0, x1, y1 = tr[1]
            img = img[y0:y1, x0:x1]
        (out / cat).mkdir(exist_ok=True)
        rel = f"{cat}/{k:04d}_{iid}.jpg"
        cv2.imwrite(str(out / rel), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        rows.append((rel, label, cat, iid))

    with open(out / "manifest.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["path", "label", "category", "coco_id"])
        w.writerows(rows)
    counts = defaultdict(int)
    for r in rows:
        counts[r[2]] += 1
    print("Written", len(rows), "samples:", dict(counts))


if __name__ == "__main__":
    main()
