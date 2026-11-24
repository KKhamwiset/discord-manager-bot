# Thai OCR model weights (vendored)

Source: https://huggingface.co/iapp/OpenThai2.1-OCR-Text-20261118
Pinned revision: `v2.1.4` (2026-11-18)
License: Apache-2.0 (see `NOTICE`)

## What's here and what isn't

Only the **model weight / config data files** from the upstream repo are vendored:
`det.onnx`, `rec.onnx`, `rec2.onnx`, `rec_dict.txt`, `config.json`, `det.yml`, `NOTICE`.

Deliberately **not** vendored, and not used anywhere in this project:
- `runtime/line_engine.py` — the publisher's own Python inference code.
- `pytorch/rec_weights.pt` — a pickle-format checkpoint (pickle can execute arbitrary code on load).

`main_bot/ocr/engine.py` is this project's **own** inference implementation, written against
these ONNX weights via the standard `onnxruntime` package. Preprocessing and postprocessing
follow the published, open-source PaddleOCR "DB" (Differentiable Binarization) detection
algorithm and standard CTC greedy decoding — `det.yml` confirms the detector architecture is
`PP-OCRv6_tiny_det` (a PaddleOCR model) with `DBPostProcess` params (`thresh=0.2`,
`box_thresh=0.4`, `unclip_ratio=1.4`, `max_candidates=3000`), which `engine.py` uses directly.
None of this project's OCR code was derived from reading the vendor's own runtime script.

## Integrity

`UPSTREAM_SHA256SUMS` is the publisher's own checksum manifest at this revision, kept here so
the vendored files can be re-verified later:

```powershell
Get-FileHash det.onnx,rec.onnx,rec2.onnx,config.json,det.yml,rec_dict.txt -Algorithm SHA256
```

## Updating

To pick up a newer upstream revision, re-download only the data files above from the new
revision tag, verify against the new `SHA256SUMS` the same way, and replace `UPSTREAM_SHA256SUMS`.
Do not add `runtime/*.py` or `pytorch/*.pt` to this folder.
