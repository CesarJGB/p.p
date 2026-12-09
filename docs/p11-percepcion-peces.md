# P11 — Percepción, seguimiento y selección autónoma de peces

**Estado:** implementación offline completa y verificada sobre recursos visuales
existentes. La efectividad dentro del juego queda **pendiente de validación
física** y no se declara. No se usó la tablet, ADB, scrcpy ni Petit Planet.

| Dato | Valor |
| --- | --- |
| Punto de partida | `99d30b6a9ded8c8e9ac043238acc85ce37890089` |
| Rama | `p11/percepcion-autonoma-peces` |
| Paquete canónico | [`src/petit/perception/`](../src/petit/perception/) |
| Detector ONNX | [`detector.py`](../src/petit/perception/detector.py) |
| Tracker | [`tracker.py`](../src/petit/perception/tracker.py) |
| Selector | [`selector.py`](../src/petit/perception/selector.py) |
| Contrato | [`types.py`](../src/petit/perception/types.py) |
| Orquestación | [`pipeline.py`](../src/petit/perception/pipeline.py) |
| Replay | [`scripts/p11_replay.py`](../scripts/p11_replay.py) |
| Semántica offline | [`scripts/p11_verify.py`](../scripts/p11_verify.py) |
| Evidencia | [`artifacts/p11/`](../artifacts/p11/) |
| Informe de validación | [`artifacts/p11/validation_report.md`](../artifacts/p11/validation_report.md) |

## 1. Auditoría de la percepción existente

### 1.1 Modelo

`fish_det.onnx` es el único modelo de peces del proyecto. Inspeccionado con
ONNX Runtime 1.32.0 en el checkout privado:

| Propiedad | Valor |
| --- | --- |
| Tamaño / SHA-256 | 12 706 973 B / `26b8ccf7e129aa44732e392ccc0022da7f71abd86f7b6d8e07a54cbd19fb628c` |
| Formato | ONNX opset 12, IR 7, FP32 |
| Entrada | `images` `1×3×384×640` |
| Salida | `output0` `1×6×5040` (4 bbox + 2 clases) |
| Clases | `0: fish`, `1: gold_fish` |
| Metadatos | Ultralytics 8.4.228, `imgsz=[384,640]`, licencia declarada AGPL-3.0 |
| Preproceso | letterbox `s=min(640/W, 384/H)`, canvas gris 114, BGR→RGB, NCHW, `/255` |
| Postproceso | transpose si hace falta, argmax de clase, umbral por clase, NMS IoU 0.45, deshacer pad/escala, clamp al frame |

El modelo **no se sustituyó ni reentrenó**. La auditoría encontró que el problema
principal no era el grafo: era la integración.

### 1.2 Comportamiento medido sobre frames existentes

- `manual2` (1 035 frames continuos de una captura real ya existente): una
  detección de pez válida en **1 035/1 035** frames con confianza ≈0.82–0.87.
- `manual1` (93 frames): pez real + una detección `gold_fish` sobre un reflejo
  de agua; el tracker crea dos identidades y el selector mantiene al pez real
  sin cambiar de objetivo.
- `live_auto_03` (24 frames de evento): pez real en preflight/lanzamiento;
  después el modelo confunde el **flotador** con `gold_fish`/`fish`
  (p. ej. 547,254 sobre el flotador en 548,265). El detector de flotador
  existente permite rechazarlo como oclusor.
- Falso positivo de UI en `(1001,365)` (icono de la caña) en varias ráfagas;
  cae en la columna derecha de exclusión.
- Sensibilidad a resolución: el mismo frame a 1024×640, 768×480, 512×320 y
  1280×800 produce centros normalizados `(0.5763–0.5765, 0.2912–0.2916)` y
  confianza 0.821–0.833. La transformación geométrica es estable.

### 1.3 Limitaciones del código previo

`src/petit/vision.py:FishDetector` era un wrapper correcto pero incompleto para
autonomía:

- sin ROI/agua/HUD/oclusores;
- un único umbral `conf` (MaaPetit usa 0.28 pez / 0.35 dorado);
- sin identidad de cuadro, sesión, geometría, época ni antigüedad;
- sin asociación temporal, identidad estable ni selección;
- sin abstención explícita;
- `auto_fishing.py` y `auto_fishing2.py` usaban la detección como entrada de un
  lazo de apuntado, pero no había un contrato de percepción consumible.

No se encontraron otros modelos de peces ni un tracker de identidad en el
proyecto. `ReticleClassifier`/`ReticleFinder` son otra responsabilidad (P12) y no
se tocaron. El wrapper antiguo ahora **delega** en el backend canónico P11 para
no mantener dos implementaciones de letterbox/NMS.

## 2. Arquitectura implementada

```
cuadro + FramePacket (E01)
        │
        ▼
FrameIdentity  ── session / geometry / epoch / PTS / replay provenance
        │
        ▼
DetectionContext (ROI, exclusiones, oclusores, máscara de agua opcional)
        │
        ▼
OnnxFishDetector.infer ── preproceso / ONNX / NMS
        │
        ▼
postprocess_detections ── geometría, HUD, oclusor, agua, tamaño
        │
        ▼
FishTracker.update ── asociación, velocidad, pérdida, reaparición
        │
        ▼
FishSelector.select ── puntuación, histéresis, abstención
        │
        ▼
PerceptionResult / AimTarget  ── contrato para P12/P14
```

Cada capa tiene una única responsabilidad y una única implementación canónica.
`detector.py` es el único módulo que importa OpenCV/NumPy/ONNX Runtime; tracker y
selector son stdlib, lo que reduce el coste de una futura portabilidad.

### 2.1 Detector canónico

- ROI opcional y transformación inversa explícita a coordenadas de frame.
- Umbrales por clase (0.28 pez / 0.35 dorado) y NMS configurable.
- Retiene las detecciones **rechazadas** con su motivo (`excluded_region`,
  `occluded_by_bobber`, `outside_water`, `too_small`, …) para diagnóstico.
- `DetectorDescriptor` registra ruta, SHA-256, tamaño, shapes, clases, umbrales,
  NMS, preproceso y metadatos del modelo.
- `CachedDetections` permite reproducir el replay sin pesos; es una ayuda de
  reproducibilidad, no evidencia de precisión.
- `FixtureDetector` se usa solo en pruebas semánticas.

### 2.2 Tracker

Diseño ligero, no ByteTrack/SORT:

- asociación por distancia de centro con puerta dependiente de `dt`, IoU y
  compatibilidad de clase;
- predicción de velocidad constante **acotada** a 0.20 s para asociar; también
  se considera el último centro observado, de modo que una velocidad ruidosa no
  arrastra la identidad a un falso positivo;
- velocidad solo se actualiza si `dt >= 0.08 s`; con intervalos de 3 ms no se
  inventa movimiento;
- un track confirmado sobrevive `max_lost_s=1.2 s`, con puerta ampliada y
  velocidad amortiguada;
- reaparición dentro de la ventana conserva el mismo `track_id` y marca
  `reacquired=True`;
- pérdida definitiva expira el track y el selector abandona con motivo;
- cuadros duplicados, vencidos o fuera de orden **no** avanzan hits, misses,
  velocidad ni predicción;
- cambio de sesión/geometría/época vacía el conjunto y los IDs no se reutilizan.

### 2.3 Selector

Puntuación ponderada (0–1):

| Término | Peso | Qué mide |
| --- | ---: | --- |
| confianza | 0.25 | confianza EMA del track |
| estabilidad | 0.18 | hits/(hits+misses), penalización suave por reaparición |
| calidad | 0.18 | confianza + recencia + historial |
| zona de apuntado | 0.15 | cercanía al punto de reposo medido `(0.50, 0.57)`; **no** implica alcance |
| visibilidad | 0.10 | antigüedad de la observación |
| movimiento | 0.06 | preferencia suave por peces más lentos |
| bajo riesgo | 0.08 | incertidumbre de posición |

Histéresis:

- el objetivo se mantiene mientras siga confirmado, fresco y por encima del
  umbral de release;
- un retador debe superar al incumbente por `0.07` durante `0.55 s` y respetar
  un cooldown de `1.2 s`;
- una pérdida breve se mantiene `0.85 s` (estado `held`) con la predicción
  actualizada, sin presentarla como observación fresca;
- si no hay evidencia suficiente, el selector **se abstiene** y devuelve el
  motivo; no elige “el menos malo”.

No se declara que un pez sea alcanzable: `range_model="unavailable"` y
`throwable="unknown"` en el contrato. La calibración de alcance es P12/P14.

## 3. Contrato para P12 y P14

`AimTarget` (schema `petit.p11.aim_target.v1`) incluye:

- `target_id` (track estable), clase, confianza de detección y del track;
- `frame` con `frame_id`, `seq`, `session_id`, `geometry_id`, `epoch_id`,
  `decode_mono`, procedencia temporal y flags de validez;
- `position_norm`, `bbox_norm` y `prediction` a corto plazo
  (`horizon_s=0.25`) con `evidence="estimated"`;
- `velocity_norm_s`, `uncertainty_norm`, `track_state`, `track_age_s`,
  `observation_age_s`, `valid_until_mono`;
- `status` (`selected`/`held`/`abstained`/`none`), `reason`,
  `selection_reason`, `abandon_reason`, `abstain_reason`;
- `evidence` observada para la posición y estimada para la predicción;
- `extra.range_model="unavailable"`, `extra.throwable="unknown"`.

`PerceptionResult` añade el batch completo, tracks, candidatos puntuados,
timings, `live` y `actionable`. En replay `live=false` y `actionable=false`: el
contrato **no autoriza control** con evidencia offline. P12 debe exigir
`status=="selected"`, `track_state=="confirmed"`, edad menor que su presupuesto
y geometría/sesión vigentes.

Ejemplo de consumo (P12 futuro, no implementado):

```python
res = perception.process(frame, packet)
if res.actionable and res.target and res.target.status == "selected":
    err_x = res.target.prediction.center_norm[0] - reticle.center_norm[0]
    err_y = res.target.prediction.center_norm[1] - reticle.center_norm[1]
    # joystick/cámara: aún no implementado (P12)
```

## 4. Validación offline

### 4.1 Semántica (`scripts/p11_verify.py`, 21/21)

Cubre: confirmación en el segundo hit, abstención inicial, duplicado sin avance,
fuera de orden, pérdida breve + reaparición con el mismo ID, pérdida definitiva,
frame vencido, dos peces sin flapping, histéresis/cooldown de cambio, cambio de
sesión, campos del contrato, evidencia observada/estimada y ausencia de unidades
físicas inventadas.

### 4.2 Replay real

| Fuente | Frames | Detecciones válidas | Tracks | Objetivo | Cambios | Estado |
| --- | ---: | ---: | ---: | --- | ---: | --- |
| `manual2` (continuo) | 1 035 | 1 037 (1 035 frames con detección) | 3 (2 FP expiran) | `trk-0001` 1 034 frames | 0 | PASS |
| `manual1` (2 objetos) | 93 | 96 | 2 | pez real 92 frames | 0 | PASS |
| `live_auto_03` (eventos) | 24 | 4 válidas + 12 rechazos de flotador | 2 | 2 frames, luego abstención | 0 | PASS |
| `manual2` + duplicados | 84 (4 dup) | 80 | 1 | 79 selected / 4 held | 0 | PASS |
| `manual2` + latencia 1.5 s | 20 | 0 | 0 | 0 selected / 20 stale | 0 | PASS |

Tiempos host (no dispositivo), `manual2`, 1 035 frames: detector p50
**40.1 ms**, p95 **49.4 ms**; inferencia p50 37.5 ms, p95 46.3 ms; preproceso
p50 1.25 ms; postproceso p50 1.24 ms; tracker p50 0.09 ms; selector p50
0.076 ms; total p50 40.3 ms. RSS máximo del proceso ≈157 MiB (incluye OpenCV y
ONNX Runtime). Son medidas del VPS, no de la tablet.

Precisión/recall **no se calculan**: no existen anotaciones de referencia
adecuadas. Los fixtures sintéticos solo demuestran semántica.

## 5. Decisiones y descartes

- **No sustituir `fish_det.onnx`**: los fallos observados son de contexto
  (flotador, icono, reflejo), no de capacidad del modelo para la silueta.
- **No adoptar ByteTrack/SORT/OC-SORT**: con 1–3 peces y 7–12 fps, un gate
  temporal + IoU es auditable y portable; una Kalman/appearance añade
  complejidad y licencias (SORT es GPL-3.0) sin evidencia de necesidad.
- **No adoptar MaaFramework completo**: su pipeline y controladores no encajan
  con el control táctil Android actual; se aprovecharon ideas (gate de agua,
  máscara HUD, umbrales por clase, readquisición cercana).
- **No elegir runtime móvil todavía**: ORT Mobile CPU es el candidato inicial,
  pero no hay medida en la Galaxy Tab S9. ncnn/LiteRT quedan como alternativas
  documentadas.
- **No inventar alcance**: la zona de apuntado es una preferencia visual; el
  alcance real del lanzamiento no está calibrado.

## 6. Limitaciones reales

- El replay usa timestamps de `mtime` o `mono` de eventos, no PTS de vídeo en
  todos los frames; en `manual2` los `mtime` son irregulares (ráfagas de 3 ms y
  huecos de hasta 2.7 s). El tracker está diseñado para no asumir cadencia,
  pero la velocidad estimada en esas ráfagas es poco informativa.
- `live_auto_03` son frames de evento separados por varios segundos; no es una
  secuencia continua y por eso el objetivo se pierde por timeout, no por una
  oclusión real.
- Los falsos positivos sobre reflejos de agua no se eliminan por completo; el
  selector los descarta por puntuación en los casos observados, pero no hay
  garantía general.
- No se probó con dos peces cruzándose físicamente, ni con rotación/zoom de
  cámara, ni con oclusión por el personaje/HUD.
- No se midió latencia, memoria, batería ni temperatura en la tablet.

## 7. Reproducir

```bash
# Semántica (sin modelo, sin tablet)
PYTHONPATH=src .venv/bin/python scripts/p11_verify.py

# Replay real con pesos locales (no redistribuidos)
PYTHONPATH=src .venv/bin/python scripts/p11_replay.py \
  --frames /ruta/a/manual2 --source-name manual2 \
  --out artifacts/p11/replay_manual2 \
  --model /ruta/a/fish_det.onnx --timestamps mtime \
  --bobber-occluder --annotate-every 50 --export-frames 8

# Replay sin pesos, desde la caché publicada
PYTHONPATH=src .venv/bin/python scripts/p11_replay.py \
  --frames /ruta/a/manual2 --source-name manual2 \
  --out /tmp/p11_cache --detections artifacts/p11/replay_manual2/detections_cache.json
```

Los frames publicados en `artifacts/p11/*/frames/` tienen el UID enmascarado.
Los pesos y las capturas originales no se redistribuyen.