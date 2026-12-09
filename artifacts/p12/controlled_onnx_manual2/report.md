# P12 offline replay

**Offline only.** No tablet, ADB, scrcpy or Petit Planet was used.

- Source: `/home/cesar/petit-automation/artifacts/burst/manual2` (80 frames, mode `controlled`)
- Final state: `aligned` / reason `aligned_hysteresis`
- Actions: **4**, attempts 0, alignments 73, losses 0
- Residual: 0.25050872138186303 -> 0.034229443588688645 (normalised)
- Learned gain: [-0.8689, -0.8604] (evidence 7)

## Motion estimation

- Estimates: 79 (valid 79, unknown 0)
- Mean quality: 0.9499; mean cost 6.821 ms, p95 8.2 ms
- Median |dx|: 0.000217

## Perception

- Mean total: 42.166 ms; p95 52.501 ms

## Actuator

- Backend: `virtual`; device used: False; accepted 4, rejected 0, expired 0

## Limitations

- controlled mode is an image transformation, not game evidence
- recorded mode cannot prove the game rotates the camera
- no physical calibration of touch-to-rotation gain
- no reachability or reticle alignment is claimed
