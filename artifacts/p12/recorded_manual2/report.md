# P12 offline replay

**Offline only.** No tablet, ADB, scrcpy or Petit Planet was used.

- Source: `/home/cesar/petit-automation/artifacts/burst/manual2` (12 frames, mode `recorded`)
- Final state: `abstained` / reason `observation_timeout`
- Actions: **1**, attempts 1, alignments 0, losses 0
- Residual: 0.3356514541086482 -> 0.3526880356012236 (normalised)
- Learned gain: [-1.0, -1.0] (evidence 0)

## Motion estimation

- Estimates: 11 (valid 11, unknown 0)
- Mean quality: 0.9818; mean cost 8.203 ms, p95 21.06 ms
- Median |dx|: 5.8e-05

## Perception

- Mean total: 0.264 ms; p95 0.295 ms

## Actuator

- Backend: `virtual`; device used: False; accepted 1, rejected 0, expired 0

## Limitations

- controlled mode is an image transformation, not game evidence
- recorded mode cannot prove the game rotates the camera
- no physical calibration of touch-to-rotation gain
- no reachability or reticle alignment is claimed
