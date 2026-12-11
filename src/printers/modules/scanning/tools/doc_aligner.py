"""
Document corner detection with the DocAligner heatmap model, using only ONNX Runtime and NumPy.

Ported from DocAligner (https://github.com/DocsaidLab/DocAligner, Apache-2.0, see LICENSE-DocAligner)
through doc-corners-lite: the original package and its Capybara/OpenCV dependencies are not needed.
The model is DocAligner 1.1.1 `fastvit_sa24_h_e_bifpn_256_fp32.onnx` by DocsaidLab (Apache-2.0).

As in DocAligner, the image is resized for the model like OpenCV does, each corner heatmap is resized to the image
size, thresholded, binarized with Otsu's method, and the corner is the centroid of the largest region.
The resized heatmap is evaluated only where it can exceed the threshold, and regions are measured by pixels
instead of OpenCV contours.
"""

__all__ = ["DocAligner"]

from pathlib import Path
from typing import cast

import numpy as np
import onnxruntime as ort

INPUT_SIZE = 256
"Model input side, as DocAligner's `img_size_infer`"
HEATMAP_THRESHOLD = 0.3
"Heatmap values below the threshold are ignored, as in DocAligner"


RESIZE_COEFFICIENT_SCALE = 2048
"Fixed-point scale of OpenCV's linear resize coefficients for 8-bit images"


def _linear_axis(n_in: int, n_out: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Source indices and float32 weights of OpenCV's INTER_LINEAR resize along one axis."""
    scale = 1 / (n_out / n_in)
    positions = ((np.arange(n_out) + 0.5) * scale - 0.5).astype(np.float32)
    first = np.floor(positions).astype(np.int64)
    weights = positions - first.astype(np.float32)
    outside = (first < 0) | (first >= n_in - 1)
    weights[outside] = 0
    first = np.clip(first, 0, n_in - 1)
    return first, np.minimum(first + 1, n_in - 1), weights


def resize_image(image: np.ndarray, height: int, width: int) -> np.ndarray:
    """
    Same as `cv2.resize(image, (width, height), interpolation=cv2.INTER_LINEAR)` for an 8-bit image,
    bit-exact with OpenCV's fixed-point implementation used by DocAligner to prepare the model input.
    """
    y0, y1, wy = _linear_axis(image.shape[0], height)
    x0, x1, wx = _linear_axis(image.shape[1], width)
    alpha1 = np.rint(wx * RESIZE_COEFFICIENT_SCALE).astype(np.int64)[None, :, None]
    alpha0 = np.rint((1 - wx) * RESIZE_COEFFICIENT_SCALE).astype(np.int64)[None, :, None]
    beta1 = np.rint(wy * RESIZE_COEFFICIENT_SCALE).astype(np.int64)[:, None, None]
    beta0 = np.rint((1 - wy) * RESIZE_COEFFICIENT_SCALE).astype(np.int64)[:, None, None]
    top_rows, bottom_rows = image[y0].astype(np.int64), image[y1].astype(np.int64)
    top = top_rows[:, x0] * alpha0 + top_rows[:, x1] * alpha1
    bottom = bottom_rows[:, x0] * alpha0 + bottom_rows[:, x1] * alpha1
    resized = (((beta0 * (top >> 4)) >> 16) + ((beta1 * (bottom >> 4)) >> 16) + 2) >> 2
    return np.clip(resized, 0, 255).astype(np.uint8)


def _otsu_threshold(histogram: np.ndarray) -> int:
    """Otsu's threshold of a 256-bin histogram, as `cv2.threshold(..., cv2.THRESH_OTSU)`."""
    probabilities = histogram / histogram.sum()
    class_weight = np.cumsum(probabilities)
    class_mean = np.cumsum(probabilities * np.arange(256))
    total_mean = class_mean[-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        between_class_variance = (total_mean * class_weight - class_mean) ** 2 / (class_weight * (1 - class_weight))
    return int(np.nanargmax(between_class_variance))


def _largest_region_centroid(mask: np.ndarray) -> tuple[float, float] | None:
    """Centroid (x, y) of the largest 8-connected True region, found by joining row runs."""
    parent: list[int] = []

    def find(label: int) -> int:
        while parent[label] != label:
            parent[label] = parent[parent[label]]
            label = parent[label]
        return label

    runs: list[tuple[int, int, int, int]] = []
    previous_row_runs: list[tuple[int, int, int]] = []
    for y in range(mask.shape[0]):
        row = np.concatenate(([False], mask[y], [False]))
        changes = np.flatnonzero(row[1:] != row[:-1])
        current_row_runs = []
        for start, end in zip(changes[::2].tolist(), changes[1::2].tolist(), strict=True):
            label = len(parent)
            parent.append(label)
            for previous_start, previous_end, previous_label in previous_row_runs:
                # Runs are [start, end); diagonal neighbours make regions 8-connected
                if previous_start <= end and start <= previous_end:
                    parent[find(previous_label)] = find(label)
            current_row_runs.append((start, end, label))
            runs.append((y, start, end, label))
        previous_row_runs = current_row_runs
    if not runs:
        return None

    regions: dict[int, list[float]] = {}
    for y, start, end, label in runs:
        count = end - start
        region = regions.setdefault(find(label), [0, 0.0, 0.0])
        region[0] += count
        region[1] += (start + end - 1) * count / 2
        region[2] += y * count
    count, sum_x, sum_y = max(regions.values(), key=lambda region: region[0])
    return sum_x / count, sum_y / count


def _corner(heatmap: np.ndarray, height: int, width: int) -> tuple[float, float] | None:
    """Corner (x, y) in image pixels from one heatmap, or None if the heatmap has no confident region."""
    cells = np.argwhere(heatmap >= HEATMAP_THRESHOLD)
    if not len(cells):
        return None
    y0, y1, wy = _linear_axis(heatmap.shape[0], height)
    x0, x1, wx = _linear_axis(heatmap.shape[1], width)
    # A resized pixel is a blend of its neighbouring cells, so only pixels next to confident cells can pass
    (min_row, min_col), (max_row, max_col) = cells.min(axis=0), cells.max(axis=0)
    rows = np.flatnonzero((y1 >= min_row) & (y0 <= max_row))
    cols = np.flatnonzero((x1 >= min_col) & (x0 <= max_col))
    top_y, left_x = rows[0], cols[0]
    rows, cols = slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1)
    weight_x, weight_y = wx[cols][None, :], wy[rows][:, None]
    top = heatmap[y0[rows]][:, x0[cols]] * (1 - weight_x) + heatmap[y0[rows]][:, x1[cols]] * weight_x
    bottom = heatmap[y1[rows]][:, x0[cols]] * (1 - weight_x) + heatmap[y1[rows]][:, x1[cols]] * weight_x
    region = top * (1 - weight_y) + bottom * weight_y
    region[region < HEATMAP_THRESHOLD] = 0
    levels = (region * 255).astype(np.uint8)
    if levels.max() == 0:
        return None
    # The rest of the resized heatmap is below the threshold, i.e. zero
    histogram = np.bincount(levels.ravel(), minlength=256).astype(np.float64)
    histogram[0] += height * width - levels.size
    centroid = _largest_region_centroid(levels > _otsu_threshold(histogram))
    if centroid is None:
        return None
    return centroid[0] + left_x, centroid[1] + top_y


class DocAligner:
    """DocAligner heatmap regression on CPU."""

    def __init__(self, model_path: Path) -> None:
        if not model_path.is_file():
            raise FileNotFoundError(
                f"Auto-crop model is missing: {model_path}. Run `uv run scripts/printers/download_auto_crop_model.py`"
            )
        self.session = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])

    def __call__(self, image: np.ndarray) -> np.ndarray | None:
        """
        Detect document corners in an HxWx3 uint8 image.

        Returns a 4x2 float32 array of (x, y) pixel coordinates (top-left, top-right, bottom-right, bottom-left)
        or None if not all four corners are found.
        """
        height, width = image.shape[:2]
        x = resize_image(image, INPUT_SIZE, INPUT_SIZE).transpose(2, 0, 1)[None] / 255.0
        heatmaps = cast(np.ndarray, self.session.run(["heatmap"], {"img": x.astype(np.float32)})[0])[0]
        points = [point for heatmap in heatmaps[:4] if (point := _corner(heatmap, height, width)) is not None]
        return np.array(points, np.float32) if len(points) == 4 else None
