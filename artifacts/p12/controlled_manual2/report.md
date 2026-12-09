# P12 offline replay

**Offline only.** No tablet, ADB, scrcpy or Petit Planet was used.

- Source: `/home/cesar/petit-automation/artifacts/burst/manual2` (80 frames, mode `controlled`)
- Final state: `aligned` / reason `aligned_stable`
- Actions: **4**, attempts 0, alignments 61, losses 0
- Residual: 0.15576985794835274 -> 0.026533430546487508 (normalised)
- Learned gain: [-1.0, -1.0] (evidence 0)

## Motion estimation

- Estimates: 79 (valid 79, unknown 0)
- Mean quality: 0.9476; mean cost 5.777 ms, p95 7.057 ms
- Median |dx|: 0.00023

## Perception

- Mean total: 0.266 ms; p95 0.37 ms

## Actuator

- Backend: `virtual`; device used: False; accepted 4, rejected 0, expired 0

## Limitations

- controlled mode is an image transformation, not game evidence
- recorded mode cannot prove the game rotates the camera
- no physical calibration of touch-to-rotation gain
- no reachability or reticle alignment is claimed
