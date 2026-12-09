# P12 offline replay

**Offline only.** No tablet, ADB, scrcpy or Petit Planet was used.

- Source: `/home/cesar/petit-automation/artifacts/burst/manual2` (300 frames, mode `recorded`)
- Final state: `waiting_target` / reason `None`
- Actions: **0**, attempts 0, alignments 0, losses 0
- Residual: None -> None (normalised)
- Learned gain: [-1.0, -1.0] (evidence 0)

## Motion estimation

- Estimates: 299 (valid 299, unknown 0)
- Mean quality: 0.9355; mean cost 6.201 ms, p95 8.269 ms
- Median |dx|: 8.7e-05

## Perception

- Mean total: 0.246 ms; p95 0.328 ms

## Actuator

- Backend: `virtual`; device used: False; accepted 0, rejected 0, expired 0

## Limitations

- controlled mode is an image transformation, not game evidence
- recorded mode cannot prove the game rotates the camera
- no physical calibration of touch-to-rotation gain
- no reachability or reticle alignment is claimed
