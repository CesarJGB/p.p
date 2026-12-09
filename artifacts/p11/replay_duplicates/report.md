# P11 offline replay report

- Source: `/home/cesar/petit-automation/artifacts/burst/manual2` (manual2)
- Frames loaded/processed: **80 / 84**
- Time source: `mtime`; simulated latency: 0.0 ms
- Detector: `/home/cesar/petit-automation/research/MaaPetit/resource/model/fish/fish_det.onnx`
- Model SHA-256: `26b8ccf7e129aa44732e392ccc0022da7f71abd86f7b6d8e07a54cbd19fb628c`
- Input/output: `[1, 3, 384, 640]` → `[1, 6, 5040]`
- Classes: ['fish', 'gold_fish']; thresholds {'fish': 0.28, 'gold_fish': 0.35}; NMS 0.45

## Timings (ms, offline host)

| Stage | p50 | p95 | max | n |
|---|---:|---:|---:|---:|
| detector_total | 38.653 | 47.819 | 51.038 | 80 |
| tracker | 0.09 | 0.112 | 0.143 | 80 |
| selector | 0.077 | 0.106 | 0.125 | 80 |
| total | 38.823 | 48.007 | 51.204 | 80 |
| detector_preprocess | 1.268 | 2.393 | 6.233 | 80 |
| detector_inference | 35.749 | 44.897 | 48.364 | 80 |
| detector_postprocess | 1.231 | 1.498 | 2.099 | 80 |

## Detection / gating

- Frame status: `{"ok": 80, "duplicate": 4}`
- Rejection reasons: `{}`
- Peak RSS: **154240 KiB**

## Tracking and selection

- Track identities seen: `['trk-0001']`; created: 1; max simultaneous: 1
- Track lost/reacquired/expired events: 0/0/0
- Target identities: `['trk-0001']`
- Selected frames: **79**; held: 4; abstained: 1
- Target switches: **0**; loss events: 0; recovery events: 1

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

Generated: 2026-12-09T12:59:50-0600
