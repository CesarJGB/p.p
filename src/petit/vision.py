"""Vision primitives for Petit Planet on Android.

Independently implemented (no code copied from MaaPetit, which is AGPL-3.0).
Model weights under research/MaaPetit/resource/model/ are used as reference
artifacts only; see docs/03-licencias.md.

Reference coordinate system: everything is expressed in *normalized* [0,1]
coordinates so the same ROI works at any capture resolution (640x400 ...
2800x1752).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

REPO = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO / "research" / "MaaPetit" / "resource" / "model"
IMG_DIR = REPO / "research" / "MaaPetit" / "resource" / "image"


@dataclass
class Detection:
    x1: int
    y1: int
    x2: int
    y2: int
    conf: float
    cls: int

    @property
    def cx(self) -> float:
        return (self.x1 + self.x2) * 0.5

    @property
    def cy(self) -> float:
        return (self.y1 + self.y2) * 0.5

    @property
    def w(self) -> int:
        return self.x2 - self.x1

    @property
    def h(self) -> int:
        return self.y2 - self.y1

    @property
    def area(self) -> int:
        return max(1, self.w) * max(1, self.h)

    @property
    def label(self) -> str:
        return "gold" if self.cls == 1 else "fish"


class FishDetector:
    """YOLOv8n (640x384, classes: 0=fish shadow, 1=gold fish) on ORT CPU."""

    def __init__(self, model_path: Path | None = None, *, threads: int = 4,
                 input_size: tuple[int, int] = (640, 384)) -> None:
        self.model_path = Path(model_path or MODEL_DIR / "fish" / "fish_det.onnx")
        self.input_w, self.input_h = input_size
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(str(self.model_path), opts,
                                           providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self._load_ms = 0.0

    def _letterbox(self, bgr: np.ndarray) -> tuple[np.ndarray, float, int, int]:
        h, w = bgr.shape[:2]
        scale = min(self.input_w / w, self.input_h / h)
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        pad_x, pad_y = (self.input_w - nw) // 2, (self.input_h - nh) // 2
        canvas = np.full((self.input_h, self.input_w, 3), 114, np.uint8)
        canvas[pad_y:pad_y + nh, pad_x:pad_x + nw] = resized
        return canvas, scale, pad_x, pad_y

    def detect(self, bgr: np.ndarray, *, conf: float = 0.25,
               iou: float = 0.45) -> list[Detection]:
        if bgr is None or bgr.size == 0:
            return []
        h, w = bgr.shape[:2]
        canvas, scale, pad_x, pad_y = self._letterbox(bgr)
        blob = cv2.dnn.blobFromImage(canvas, 1.0 / 255.0, (self.input_w, self.input_h),
                                     swapRB=True, crop=False)
        out = self.session.run(None, {self.input_name: blob})[0]
        if out.ndim == 3:
            out = out[0]
        if out.shape[0] < out.shape[1]:
            out = out.T                      # (5040, 4+classes)
        boxes, scores = out[:, :4], out[:, 4:]
        cls_ids = np.argmax(scores, axis=1)
        confs = scores[np.arange(scores.shape[0]), cls_ids]
        keep = confs >= conf
        if not np.any(keep):
            return []
        boxes, cls_ids, confs = boxes[keep], cls_ids[keep], confs[keep]

        cx = (boxes[:, 0] - pad_x) / scale
        cy = (boxes[:, 1] - pad_y) / scale
        bw = boxes[:, 2] / scale
        bh = boxes[:, 3] / scale
        x1 = np.clip(cx - bw / 2, 0, w - 1)
        y1 = np.clip(cy - bh / 2, 0, h - 1)
        x2 = np.clip(cx + bw / 2, 1, w)
        y2 = np.clip(cy + bh / 2, 1, h)

        rects = np.stack([x1, y1, x2 - x1, y2 - y1], axis=1).tolist()
        idxs = cv2.dnn.NMSBoxes(rects, confs.tolist(), conf, iou)
        dets: list[Detection] = []
        for i in np.asarray(idxs).reshape(-1):
            dets.append(Detection(int(round(x1[i])), int(round(y1[i])),
                                  int(round(x2[i])), int(round(y2[i])),
                                  float(confs[i]), int(cls_ids[i])))
        dets.sort(key=lambda d: d.conf, reverse=True)
        return dets


class ReticleClassifier:
    """Classifies the cast reticle crop: 0=none 1=miss 2=solid 3=red."""

    LABELS = ("none", "miss", "solid", "red")
    CROP_W, CROP_H = 192, 144
    INPUT = 96

    def __init__(self, model_path: Path | None = None, *, threads: int = 2) -> None:
        self.model_path = Path(model_path or MODEL_DIR / "coastal" / "reticle_cls.onnx")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(self.model_path), opts,
                                           providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name

    def classify_crop(self, crop: np.ndarray) -> tuple[str, float, tuple[float, ...]]:
        if crop is None or crop.size == 0:
            return "none", 0.0, (1.0, 0.0, 0.0, 0.0)
        img = cv2.resize(crop, (self.INPUT, self.INPUT), interpolation=cv2.INTER_AREA)
        blob = cv2.dnn.blobFromImage(img, 1.0 / 255.0, (self.INPUT, self.INPUT),
                                     swapRB=True, crop=False)
        logits = self.session.run(None, {self.input_name: blob})[0][0]
        e = np.exp(logits - logits.max())
        probs = e / e.sum()
        idx = int(np.argmax(probs))
        return self.LABELS[idx], float(probs[idx]), tuple(float(p) for p in probs)

    def classify_at(self, frame: np.ndarray, cx: float, cy: float) -> tuple[str, float, tuple[float, ...]]:
        h, w = frame.shape[:2]
        x0 = int(round(cx - self.CROP_W / 2))
        y0 = int(round(cy - self.CROP_H / 2))
        x0 = max(0, min(w - self.CROP_W, x0))
        y0 = max(0, min(h - self.CROP_H, y0))
        return self.classify_crop(frame[y0:y0 + self.CROP_H, x0:x0 + self.CROP_W])


def draw_detections(frame: np.ndarray, dets: list[Detection], *, prefix: str = "") -> np.ndarray:
    out = frame.copy()
    for d in dets:
        color = (60, 220, 255) if d.cls == 1 else (0, 255, 0)
        cv2.rectangle(out, (d.x1, d.y1), (d.x2, d.y2), color, 2)
        cv2.circle(out, (int(d.cx), int(d.cy)), 3, color, -1)
        cv2.putText(out, f"{prefix}{d.label} {d.conf:.2f}", (d.x1, max(14, d.y1 - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
    return out

class ReticleFinder:
    """Locates the cast landing indicator (thin white ripple ring) in the water.

    The ring is a world-space marker whose screen position moves 1:1 with the
    finger drag while the cast button is held. Template is cropped from a real
    Android frame (config/templates/reticle_ring.png).
    """

    def __init__(self, template_path: Path | None = None,
                 scales: tuple[float, ...] = (0.75, 0.85, 0.95, 1.05, 1.15, 1.3)) -> None:
        self.template_path = Path(template_path or REPO / "config" / "templates" / "reticle_ring.png")
        base = cv2.imread(str(self.template_path), cv2.IMREAD_GRAYSCALE)
        if base is None:
            raise FileNotFoundError(self.template_path)
        self.templates: list[tuple[float, np.ndarray]] = []
        for s in scales:
            h, w = base.shape[:2]
            t = cv2.resize(base, (max(8, int(round(w * s))), max(8, int(round(h * s)))),
                           interpolation=cv2.INTER_AREA)
            self.templates.append((s, t))

    @staticmethod
    def search_roi(shape: tuple[int, int]) -> tuple[int, int, int, int]:
        h, w = shape[:2]
        return (int(w * 0.08), int(h * 0.10), int(w * 0.85), int(h * 0.62))

    def find(self, frame: np.ndarray, *, threshold: float = 0.5) -> tuple[float, float, float, float] | None:
        roi = self.search_roi(frame.shape)
        x, y, w, h = roi
        crop = cv2.cvtColor(frame[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
        best: tuple[float, float, float, float] | None = None
        for scale, tpl in self.templates:
            th, tw = tpl.shape[:2]
            if crop.shape[0] < th or crop.shape[1] < tw:
                continue
            res = cv2.matchTemplate(crop, tpl, cv2.TM_CCOEFF_NORMED)
            _, mx, _, ml = cv2.minMaxLoc(res)
            if mx >= threshold and (best is None or mx > best[3]):
                best = (float(x + ml[0] + tw / 2), float(y + ml[1] + th / 2), scale, float(mx))
        return best
