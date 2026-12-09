# P11 offline replay report

- Source: `/home/cesar/petit-automation/artifacts/burst/manual2` (manual2)
- Frames loaded/processed: **20 / 20**
- Time source: `mtime`; simulated latency: 1500.0 ms
- Detector: `/home/cesar/petit-automation/research/MaaPetit/resource/model/fish/fish_det.onnx`
- Model SHA-256: `26b8ccf7e129aa44732e392ccc0022da7f71abd86f7b6d8e07a54cbd19fb628c`
- Input/output: `[1, 3, 384, 640]` → `[1, 6, 5040]`
- Classes: ['fish', 'gold_fish']; thresholds {'fish': 0.28, 'gold_fish': 0.35}; NMS 0.45

## Timings (ms, offline host)

| Stage | p50 | p95 | max | n |
|---|---:|---:|---:|---:|
| total | 0.02 | 0.038 | 0.07 | 20 |

## Detection / gating

- Frame status: `{"stale": 20}`
- Rejection reasons: `{}`
- Peak RSS: **118040 KiB**

## Tracking and selection

- Track identities seen: `[]`; created: 0; max simultaneous: 0
- Track lost/reacquired/expired events: 0/0/0
- Target identities: `[]`
- Selected frames: **0**; held: 0; abstained: 20
- Target switches: **0**; loss events: 0; recovery events: 0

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

Generated: 2026-12-09T12:59:51-0600
