# Evidencia P14.1 — apuntado fino y actuador de trayectorias

Todo es offline. **No se usó tablet, ADB, scrcpy, el juego ni inyección táctil
real.** Los frames publicados tienen el UID enmascarado; los modelos ONNX no se
redistribuyen.

| Archivo/directorio | Contenido |
| --- | --- |
| `validation_report.md` | Informe integrado P12.1 + P14.1 |
| `p14_1_verify_report.json` | 27 comprobaciones semánticas de P14.1 |
| `replay/controlled/` | Anillo sintético sobre frame real + planta virtual; 14 cuadros, 4 correcciones, `ALIGNED_ESTIMATED`; traza, resumen, frames y contact sheet |
| `replay/recorded/` | Frames reales sin retículo; 0 detecciones y abstención, sin alineación fabricada |
| `vectors/` | Vectores portables de retículo, relación, controlador, joystick y protocolo; imágenes y manifiesto |
| `actuator/p14_1_actuator_report.json` | 19 comprobaciones del helper Java v3 y del host |
| `actuator/classes/` | Clases Java compiladas (ignoradas por git) |
| `metrics.json` | Tiempos medidos en VPS (no tablet) |

## Reproducir

```bash
PYTHONPATH=src .venv/bin/python scripts/p12_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p14_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p14_1_replay.py --mode both
PYTHONPATH=src .venv/bin/python scripts/p14_1_vectors.py
JAVA_HOME=~/tools/e04-sdk/jdk ANDROID_HOME=~/tools/e04-sdk \
  bash scripts/e04_build_android.sh
PYTHONPATH=src .venv/bin/python scripts/p14_1_actuator_verify.py
```

## Qué NO demuestra

- Que el juego renderice el indicador con la forma/estado asumidos.
- Que el juego reaccione a una trayectoria táctil.
- Precisión/recall de retículo reales.
- Rendimiento en la Galaxy Tab S9.
- Un lanzamiento válido: P14.2 y la calibración física siguen pendientes.
