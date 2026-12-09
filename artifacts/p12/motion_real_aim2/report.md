# P12 offline replay

**Offline only.** No tablet, ADB, scrcpy or Petit Planet was used.

- Source: `/home/cesar/petit-automation/artifacts/burst/aim2` (12 frames, mode `recorded`)
- Final state: `waiting_target` / reason `None`
- Actions: **0**, attempts 0, alignments 0, losses 0
- Residual: None -> None (normalised)
- Learned gain: [-1.0, -1.0] (evidence 0)

## Motion estimation

- Estimates: 11 (valid 10, unknown 1)
- Mean quality: 0.9726; mean cost 6.708 ms, p95 15.373 ms
- Median |dx|: 7.1e-05

## Perception

- Mean total: 0.081 ms; p95 0.101 ms

## Actuator

- Backend: `virtual`; device used: False; accepted 0, rejected 0, expired 0

## Limitations

- controlled mode is an image transformation, not game evidence
- recorded mode cannot prove the game rotates the camera
- no physical calibration of touch-to-rotation gain
- no reachability or reticle alignment is claimed
