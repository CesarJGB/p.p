# P12 offline replay

**Offline only.** No tablet, ADB, scrcpy or Petit Planet was used.

- Source: `/home/cesar/petit-automation/artifacts/burst/manual2` (80 frames, mode `controlled`)
- Final state: `aligned` / reason `aligned_hysteresis`
- Actions: **3**, attempts 0, alignments 74, losses 0
- Residual: 0.15576985794835274 -> 0.03690277817733344 (normalised)
- Learned gain: [-0.8928, -0.8787] (evidence 5)

## Motion estimation

- Estimates: 79 (valid 79, unknown 0)
- Mean quality: 0.952; mean cost 6.462 ms, p95 7.94 ms
- Median |dx|: 0.000214

## Perception

- Mean total: 0.263 ms; p95 0.338 ms

## Actuator

- Backend: `virtual`; device used: False; accepted 3, rejected 0, expired 0

## Limitations

- controlled mode is an image transformation, not game evidence
- recorded mode cannot prove the game rotates the camera
- no physical calibration of touch-to-rotation gain
- no reachability or reticle alignment is claimed
