# P11 offline replay report

- Source: `/home/cesar/p.p-upload/artifacts/fishing/live_auto_03` (live_auto_03)
- Frames loaded/processed: **24 / 24**
- Time source: `run_mono`; simulated latency: 0.0 ms
- Detector: `/home/cesar/petit-automation/research/MaaPetit/resource/model/fish/fish_det.onnx`
- Model SHA-256: `26b8ccf7e129aa44732e392ccc0022da7f71abd86f7b6d8e07a54cbd19fb628c`
- Input/output: `[1, 3, 384, 640]` → `[1, 6, 5040]`
- Classes: ['fish', 'gold_fish']; thresholds {'fish': 0.28, 'gold_fish': 0.35}; NMS 0.45

## Timings (ms, offline host)

| Stage | p50 | p95 | max | n |
|---|---:|---:|---:|---:|
| detector_total | 39.151 | 50.633 | 52.269 | 24 |
| tracker | 0.033 | 0.139 | 0.179 | 24 |
| selector | 0.024 | 0.117 | 0.132 | 24 |
| total | 39.214 | 50.947 | 52.476 | 24 |
| detector_preprocess | 1.279 | 3.926 | 4.593 | 24 |
| detector_inference | 36.751 | 44.123 | 46.395 | 24 |
| detector_postprocess | 1.095 | 1.798 | 1.802 | 24 |

## Detection / gating

- Frame status: `{"ok": 24}`
- Rejection reasons: `{"occluded_by_bobber": 12}`
- Peak RSS: **156296 KiB**

## Tracking and selection

- Track identities seen: `['trk-0001', 'trk-0002']`; created: 2; max simultaneous: 1
- Track lost/reacquired/expired events: 0/0/1
- Target identities: `['trk-0001']`
- Selected frames: **2**; held: 0; abstained: 22
- Target switches: **0**; loss events: 1; recovery events: 1

## What this evidence does and does not prove

It proves the offline pipeline runs end-to-end on existing frames, that frame/session/geometry/epoch identity is preserved, and that the tracker/selector produce explicit states and reasons.  It does **not** prove in-game accuracy, reachability, catch rate or physical latency: no tablet, ADB, scrcpy or game session was used.

Accuracy/recall are **not computed** because there are no suitable ground-truth annotations. Synthetic/cached detection fixtures are used only for semantic tests, never as accuracy evidence.

## Pending physical scenarios

- continuous real gameplay at the production capture profile
- two or more fish crossing, with identity switches
- fish entering/leaving the HUD or character occlusion
- camera rotation and zoom changes (geometry transform)
- false positives on bobber, action icon and water highlights
- reachable-zone/range calibration for target selection
- long-run 30+ minutes thermal/memory behaviour

Generated: 2026-12-09T12:59:47-0600
