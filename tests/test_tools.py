import numpy as np
import pytest

from tools.benchmark import roc_auc
from tools.build_eval_set import MIN_CROP, box_from_points


def brute_auc(pos, neg):
    pairs = [(p > n) + 0.5 * (p == n) for p in pos for n in neg]
    return sum(pairs) / len(pairs)


def test_roc_auc_extremes():
    assert roc_auc(np.array([0.9, 0.8]), np.array([0.1, 0.2])) == 1.0
    assert roc_auc(np.array([0.1, 0.2]), np.array([0.9, 0.8])) == 0.0
    assert roc_auc(np.array([0.5, 0.5]), np.array([0.5, 0.5])) == 0.5


def test_roc_auc_matches_pairwise_definition():
    rng = np.random.default_rng(0)
    pos = rng.integers(0, 10, 40) / 10  # many ties
    neg = rng.integers(0, 8, 60) / 10
    assert roc_auc(pos, neg) == pytest.approx(brute_auc(pos, neg))


def test_box_is_padded_and_clipped():
    pts = np.array([[100, 100], [300, 250]])
    assert box_from_points(pts, pad=0.1, min_side=0, img_w=640, img_h=480) == (80, 85, 320, 265)
    x0, _, x1, _ = box_from_points(pts, pad=1.0, min_side=0, img_w=330, img_h=480)
    assert (x0, x1) == (0, 330)


def test_square_box():
    x0, y0, x1, y1 = box_from_points(np.array([[100, 100], [300, 150]]), 0, 0, 640, 480, square=True)
    assert x1 - x0 == y1 - y0 == 200


def test_too_small_box_is_skipped():
    pts = np.array([[300, 300], [310, 310]])
    assert box_from_points(pts, 0, MIN_CROP - 1, 640, 480) is None
    assert box_from_points(pts, 0, MIN_CROP, 640, 480) is not None
