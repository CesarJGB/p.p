# P12 offline replay

**Offline only.** No tablet, ADB, scrcpy or Petit Planet was used.

- Source: `/home/cesar/petit-automation/artifacts/burst/manual2` (4 frames, mode `recorded`)
- Final state: `abstained` / reason `no_progress`
- Actions: **2**, attempts 2, alignments 0, losses 0
- Residual: 0.3356514541086482 -> 0.3394585963361364 (normalised)
- Learned gain: [-1.0, -1.0] (evidence 0)

## Motion estimation

- Estimates: 3 (valid 3, unknown 0)
- Mean quality: 0.9906; mean cost 9.946 ms, p95 14.986 ms
- Median |dx|: 7.8e-05

## Perception

- Mean total: 0.308 ms; p95 0.351 ms

## Actuator

- Backend: `virtual`; device used: False; accepted 2, rejected 0, expired 0

## Limitations

- controlled mode is an image transformation, not game evidence
- recorded mode cannot prove the game rotates the camera
- no physical calibration of touch-to-rotation gain
- no reachability or reticle alignment is claimed
