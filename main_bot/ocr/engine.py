"""
Own inference implementation for the vendored iApp OpenThai2.1-OCR-Text model *weights*
(thai_ocr_models/det.onnx, rec.onnx, rec2.onnx). See thai_ocr_models/README.md for why this
project does not use the vendor's own runtime script or pickle checkpoint.

Preprocessing/postprocessing implement the published PaddleOCR "DB" text-detection algorithm
(Liao et al., "Real-time Scene Text Detection with Differentiable Binarization") and standard
CTC greedy decoding -- both open, documented techniques, not anything derived from third-party
proprietary code. det.yml (vendored config data) confirms the detector is PP-OCRv6_tiny_det
with DBPostProcess params thresh=0.2, box_thresh=0.4, unclip_ratio=1.4, max_candidates=3000,
which this module uses directly.

Load one ThaiOCREngine instance at bot startup (model loading takes real time: importing cv2 /
onnxruntime and building the three InferenceSessions) and reuse it for every request -- do not
construct a new one per command invocation.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

import cv2
import numpy as np
import onnxruntime as ort
import pyclipper

MODEL_DIR = Path(__file__).resolve().parent / "thai_ocr_models"

DET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
DET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


@dataclass
class OcrLine:
    text: str
    confidence: float
    det_score: float
    box: List[Tuple[int, int]]  # 4 (x, y) corners, reading order: TL, TR, BR, BL


class ThaiOCREngine:
    """Thread-safety note: onnxruntime InferenceSession.run() is safe to call concurrently from
    multiple threads on CPU, so one shared instance is fine for a bot handling several commands
    at once. Construction itself is not thread-safe; build it once (e.g. in Cog.__init__ or
    setup_hook) before concurrent use."""

    def __init__(self, model_dir: Path = MODEL_DIR):
        self._lock = threading.Lock()  # guards nothing hot; just protects lazy one-time setup

        with open(model_dir / "rec_dict.txt", "r", encoding="utf-8") as f:
            chars = [line.rstrip("\n") for line in f]
        # Standard PaddleOCR CTC convention: 0 = blank, 1..N = dict chars in file order, then space.
        self._ctc_labels = ["<blank>"] + chars + [" "]

        with open(model_dir / "config.json", "r", encoding="utf-8") as f:
            self._cfg = json.load(f)
        det_cfg = self._cfg.get("det", {})
        self._det_params = {
            "thresh": det_cfg.get("thresh", 0.2),
            "box_thresh": det_cfg.get("box_thresh", 0.4),
            "unclip_ratio": det_cfg.get("unclip_ratio", 1.4),
            "max_candidates": det_cfg.get("max_candidates", 3000),
        }
        self._rec_drop_below = self._cfg.get("rec", {}).get("drop_below", 0.8)

        so = ort.SessionOptions()
        so.intra_op_num_threads = 1
        providers = ["CPUExecutionProvider"]
        self._det = ort.InferenceSession(str(model_dir / "det.onnx"), sess_options=so, providers=providers)
        self._rec = ort.InferenceSession(str(model_dir / "rec.onnx"), sess_options=so, providers=providers)
        self._rec2 = ort.InferenceSession(str(model_dir / "rec2.onnx"), sess_options=so, providers=providers)

    # ---------------- public API ----------------

    def read_bytes(self, image_bytes: bytes, limit_side_len: int = 960) -> List[OcrLine]:
        """Decode an image from raw bytes (e.g. a Discord attachment read into memory -- never
        written to disk) and return recognized text lines in reading order."""
        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("could not decode image data")
        return self.read_image(img, limit_side_len)

    def read_image(self, img: np.ndarray, limit_side_len: int = 960) -> List[OcrLine]:
        boxes, det_scores = self._run_detector(img, limit_side_len)
        results: List[OcrLine] = []
        for box, dscore in zip(boxes, det_scores):
            crop = self._rotate_crop(img, box)
            if crop.size == 0:
                continue
            text, conf = self._run_recognizer(self._rec, crop)
            if conf < self._rec_drop_below:
                text2, conf2 = self._run_recognizer(self._rec2, crop)
                if conf2 > conf:
                    text, conf = text2, conf2
            if not text:
                continue
            results.append(OcrLine(
                text=text, confidence=round(float(conf), 4), det_score=round(float(dscore), 4),
                box=[(int(x), int(y)) for x, y in box],
            ))
        return results

    # ---------------- detection ----------------

    def _det_resize(self, img: np.ndarray, limit_side_len: int):
        h, w = img.shape[:2]
        ratio = 1.0
        if max(h, w) > limit_side_len:
            ratio = limit_side_len / (float(h) if h > w else float(w))
        resize_h = max(int(round(h * ratio / 32) * 32), 32)
        resize_w = max(int(round(w * ratio / 32) * 32), 32)
        resized = cv2.resize(img, (resize_w, resize_h))
        return resized, resize_h / float(h), resize_w / float(w)

    def _det_preprocess(self, img: np.ndarray, limit_side_len: int):
        # det.yml's DecodeImage step is explicitly img_mode: BGR with no channel-swap op
        # afterward, so the mean/std array applies directly to BGR order -- do not flip to RGB.
        resized, ratio_h, ratio_w = self._det_resize(img, limit_side_len)
        x = resized.astype(np.float32) / 255.0
        x = (x - DET_MEAN) / DET_STD
        x = x.transpose(2, 0, 1)[None, ...].astype(np.float32)
        return x, ratio_h, ratio_w

    @staticmethod
    def _unclip(box, ratio):
        poly = pyclipper.PyclipperOffset()
        poly.AddPath(box, pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
        area = cv2.contourArea(box.astype(np.float32))
        length = cv2.arcLength(box.astype(np.float32), True)
        if length == 0:
            return None
        expanded = poly.Execute(area * ratio / length)
        return np.array(expanded[0]) if expanded else None

    @staticmethod
    def _box_score_fast(bitmap: np.ndarray, box: np.ndarray) -> float:
        h, w = bitmap.shape[:2]
        xmin = np.clip(np.floor(box[:, 0].min()).astype(int), 0, w - 1)
        xmax = np.clip(np.ceil(box[:, 0].max()).astype(int), 0, w - 1)
        ymin = np.clip(np.floor(box[:, 1].min()).astype(int), 0, h - 1)
        ymax = np.clip(np.ceil(box[:, 1].max()).astype(int), 0, h - 1)
        mask = np.zeros((ymax - ymin + 1, xmax - xmin + 1), dtype=np.uint8)
        shifted = box.copy()
        shifted[:, 0] -= xmin
        shifted[:, 1] -= ymin
        cv2.fillPoly(mask, [shifted.astype(np.int32)], 1)
        return float(bitmap[ymin:ymax + 1, xmin:xmax + 1][mask == 1].mean())

    @staticmethod
    def _get_mini_boxes(contour):
        rect = cv2.minAreaRect(contour)
        points = sorted(cv2.boxPoints(rect), key=lambda p: p[0])  # ascending by x
        # Assemble as [top-left, top-right, bottom-right, bottom-left] (clockwise, y-down).
        if points[1][1] > points[0][1]:
            i1, i4 = 0, 1
        else:
            i1, i4 = 1, 0
        if points[3][1] > points[2][1]:
            i2, i3 = 2, 3
        else:
            i2, i3 = 3, 2
        box = [points[i1], points[i2], points[i3], points[i4]]
        return np.array(box), min(rect[1])

    def _det_postprocess(self, prob_map, ratio_h, ratio_w, orig_shape, min_size=3):
        p = self._det_params
        bitmap = (prob_map > p["thresh"]).astype(np.uint8)
        contours, _ = cv2.findContours(bitmap * 255, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        boxes, scores = [], []
        for contour in contours[:p["max_candidates"]]:
            box, sside = self._get_mini_boxes(contour)
            if sside < min_size:
                continue
            score = self._box_score_fast(prob_map, box.reshape(-1, 2))
            if score < p["box_thresh"]:
                continue
            expanded = self._unclip(box, p["unclip_ratio"])
            if expanded is None or len(expanded) == 0:
                continue
            box2, sside2 = self._get_mini_boxes(expanded.reshape(-1, 1, 2))
            if sside2 < min_size + 2:
                continue
            box2[:, 0] = np.clip(box2[:, 0] / ratio_w, 0, orig_shape[1])
            box2[:, 1] = np.clip(box2[:, 1] / ratio_h, 0, orig_shape[0])
            boxes.append(box2.astype(np.int32))
            scores.append(score)
        return boxes, scores

    @staticmethod
    def _sorted_boxes(boxes):
        """Reading-order sort: top-to-bottom, then left-to-right within a row band."""
        boxes = sorted(boxes, key=lambda b: (b[:, 1].min(), b[:, 0].min()))
        boxes = list(boxes)
        for i in range(len(boxes) - 1):
            for j in range(i, -1, -1):
                if abs(boxes[j + 1][:, 1].min() - boxes[j][:, 1].min()) < 10 and \
                        boxes[j + 1][:, 0].min() < boxes[j][:, 0].min():
                    boxes[j], boxes[j + 1] = boxes[j + 1], boxes[j]
                else:
                    break
        return boxes

    def _run_detector(self, img: np.ndarray, limit_side_len: int):
        x, ratio_h, ratio_w = self._det_preprocess(img, limit_side_len)
        out = self._det.run(None, {self._det.get_inputs()[0].name: x})[0]
        prob_map = out[0, 0] if out.ndim == 4 else out[0]
        boxes, scores = self._det_postprocess(prob_map, ratio_h, ratio_w, img.shape)
        return self._sorted_boxes(boxes), scores

    # ---------------- recognition ----------------

    @staticmethod
    def _rotate_crop(img: np.ndarray, box: np.ndarray) -> np.ndarray:
        box = box.astype(np.float32)
        w = int(max(np.linalg.norm(box[0] - box[1]), np.linalg.norm(box[2] - box[3])))
        h = int(max(np.linalg.norm(box[0] - box[3]), np.linalg.norm(box[1] - box[2])))
        w, h = max(w, 1), max(h, 1)
        dst = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
        m = cv2.getPerspectiveTransform(box, dst)
        crop = cv2.warpPerspective(img, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
        if crop.shape[0] * 1.0 / crop.shape[1] >= 1.5:
            crop = np.rot90(crop)
        return crop

    @staticmethod
    def _rec_resize_norm(img: np.ndarray, target_h: int, target_w: int) -> np.ndarray:
        h, w = img.shape[:2]
        ratio = w / float(h)
        new_w = target_w if int(target_h * ratio) > target_w else int(target_h * ratio)
        new_w = max(new_w, 1)
        resized = cv2.resize(img, (new_w, target_h)).astype(np.float32) / 255.0
        resized = (resized - 0.5) / 0.5
        padded = np.zeros((target_h, target_w, 3), dtype=np.float32)
        padded[:, :new_w, :] = resized
        return padded.transpose(2, 0, 1)

    def _ctc_greedy_decode(self, probs: np.ndarray):
        idx = probs.argmax(axis=1)
        conf = probs.max(axis=1)
        chars, confs = [], []
        prev = -1
        for t, c in enumerate(idx):
            if c != 0 and c != prev:  # skip blank(0), collapse repeats
                if c < len(self._ctc_labels):
                    chars.append(self._ctc_labels[c])
                confs.append(conf[t])
            prev = c
        text = "".join(chars)
        mean_conf = float(np.mean(confs)) if confs else 0.0
        return text, mean_conf

    def _run_recognizer(self, sess: ort.InferenceSession, crop: np.ndarray):
        inp = sess.get_inputs()[0]
        shape = inp.shape  # e.g. ['n', 3, 48, 'w']
        target_h = shape[2] if isinstance(shape[2], int) else 48
        target_w = shape[3] if isinstance(shape[3], int) else \
            max(int(target_h * crop.shape[1] / crop.shape[0]), target_h)
        target_w = max(target_w, 8)
        x = self._rec_resize_norm(crop, target_h, target_w)[None, ...].astype(np.float32)
        out = sess.run(None, {inp.name: x})[0]
        return self._ctc_greedy_decode(out[0])
