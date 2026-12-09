# Evidencia P12 — orientación autónoma de cámara

Todo es offline. **No se usó tablet, ADB, scrcpy ni Petit Planet.** Los frames
publicados tienen el UID enmascarado; los pesos ONNX no se redistribuyen.

| Directorio/archivo | Qué contiene |
| --- | --- |
| `controlled_manual2/` | 80 frames reales de `manual2` con traslación controlada (-0,15, +0,10) para simular una cámara desorientada; 3 arrastres virtuales; estado final `ALIGNED` (histéresis); traza, resumen, frames anotados y contact sheet. |
| `controlled_onnx_manual2/` | Igual, pero la percepción corre con `fish_det.onnx` local (no cache). 4 arrastres; estado final `ALIGNED` (histéresis). |
| `recorded_manual2/` | Los mismos cuadros **sin** respuesta de cámara; el controlador se abstiene por `no_progress` en 2 intentos. Es la prueba de que no se finge convergencia. |
| `motion_real_manual2/` | 300 cuadros reales (`stride 2`), solo estimación de movimiento. 299/299 válidas; cámara prácticamente estática. |
| `motion_real_aim2/` | 12 frames del burst de apuntado; 10/11 estimaciones válidas. |
| `motion_real_cast3/` | 45 frames del burst de lanzamiento; 43/44 válidas. |
| `motion_sweep.json` / `.md` | Barrido de 21 traslaciones conocidas sobre un frame real; error máximo 0,000528. |
| `vectors/` | Vectores portables de tracking, selección, movimiento, error visual, decisiones y transiciones; `manifest.json` con `policy_digest`. |
| `p12_1_verify_report.json` | 17/17 comprobaciones de F01/F02 (acción/respuesta y handoff); no es precisión real. |
| `p12_verify_report.json` | 28/28 comprobaciones semánticas; no es precisión real. |
| `validation_report.md` | Informe integrado P11.1 + P12, métricas, límites y contrato P14. |

## Cómo leer los escenarios

1. **Evidencia de capturas reales existentes:** `motion_real_*`. Miden el
   movimiento de la cámara en los bursts publicados. El resultado es que la
   cámara estaba quieta; no hay una secuencia real de rotación.
2. **Validación con transformaciones controladas:** `controlled_*` y
   `motion_sweep`. Demuestran la matemática del estimador y del lazo, **no** la
   reacción del juego a un arrastre.
3. **Comprobaciones semánticas:** `p12_verify.py` y `vectors/`. Demuestran
   estados, abstenciones, límites y contrato.
4. **Pendiente de validación física:** ganancia, signo, zona activa, latencia
   del lazo, retículo, alcance y cualquier comportamiento del juego.

## Reproducir

```bash
# Verificación semántica
PYTHONPATH=src .venv/bin/python scripts/p12_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p12_verify.py

# Barrido de movimiento
PYTHONPATH=src .venv/bin/python scripts/p12_motion_sweep.py

# Replay controlado (cache, sin pesos)
PYTHONPATH=src .venv/bin/python scripts/p12_replay.py \
  --source /ruta/a/manual2 \
  --detections artifacts/p11/replay_manual2/detections_cache.json \
  --out artifacts/p12/controlled_manual2 --mode controlled \
  --max-frames 80 --initial-offset -0.15 0.10 --annotate-every 10

# Replay sin respuesta (debe abstenerse)
PYTHONPATH=src .venv/bin/python scripts/p12_replay.py \
  --source /ruta/a/manual2 \
  --detections artifacts/p11/replay_manual2/detections_cache.json \
  --out artifacts/p12/recorded_manual2 --mode recorded --max-frames 60

# Vectores
PYTHONPATH=src .venv/bin/python scripts/p12_vectors.py
```

`manual2`, `aim2` y `cast3` proceden de ráfagas ya existentes en el checkout
privado; no se incluyen las secuencias completas. Los frames exportados
permiten inspeccionar el resultado sin el UID.