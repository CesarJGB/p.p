# Evidencia P11

Todo es offline. No se usó tablet, ADB, scrcpy ni Petit Planet. Los frames
publicados tienen el UID enmascarado; los pesos ONNX no se redistribuyen.

| Directorio | Qué contiene |
| --- | --- |
| `replay_manual2/` | 1 035 frames continuos de una captura existente; un pez, 3 tracks creados, 2 FP expiran, 0 cambios de objetivo, 1 034 frames seleccionados. `trace.jsonl`, `summary.json`, `report.md`, caché, contact sheet y frames anotados/fuente. |
| `replay_manual1/` | 93 frames con un pez real y un reflejo `gold_fish`; 2 tracks simultáneos, selector estable, 0 cambios. |
| `replay_live_auto_03/` | 24 frames de evento; 12 detecciones de flotador rechazadas por oclusor, 2 frames seleccionados y abstención posterior por pérdida. |
| `replay_duplicates/` | 80 frames reales + 4 duplicados inyectados; 4 `held`, ningún avance de track, 0 cambios. |
| `replay_stale/` | 20 frames con latencia simulada de 1.5 s; 20 `stale`, 0 seleccionados. |
| `p11_verify_report.json` | 21/21 comprobaciones semánticas con fixtures; no es precisión. |
| `validation_report.md` | Informe integrado E04.1 + P11, métricas, límites y escenarios pendientes. |

## Reproducir

```bash
# Semántica, sin modelo
PYTHONPATH=src .venv/bin/python scripts/p11_verify.py

# Replay real (pesos locales, no incluidos)
PYTHONPATH=src .venv/bin/python scripts/p11_replay.py \
  --frames /ruta/a/manual2 --source-name manual2 \
  --out artifacts/p11/replay_manual2 \
  --model /ruta/a/fish_det.onnx --timestamps mtime \
  --bobber-occluder --annotate-every 50 --export-frames 8

# Replay desde la caché publicada (sin pesos)
PYTHONPATH=src .venv/bin/python scripts/p11_replay.py \
  --frames /ruta/a/manual2 --source-name manual2 \
  --out /tmp/p11_cache \
  --detections artifacts/p11/replay_manual2/detections_cache.json
```

`manual2`/`manual1` proceden de ráfagas ya existentes en el checkout privado de
captura; no se incluyen las secuencias completas. Los frames exportados en
`*/frames/source_*.jpg` permiten inspeccionar visualmente la evidencia sin el
UID. La caché de detecciones permite reproducir la semántica sin los pesos.

## Límites

- `manual2` usa `mtime` de archivo, no PTS de vídeo; los intervalos son
  irregulares.
- `live_auto_03` son frames de evento separados por segundos.
- No hay anotaciones de referencia: no se calcula precisión/recall.
- No se validó dentro del juego ni en la tablet.