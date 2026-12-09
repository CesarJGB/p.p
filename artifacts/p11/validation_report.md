# P11 + E04.1 — Informe de validación offline

**SHA inicial obligatorio:** `99d30b6a9ded8c8e9ac043238acc85ce37890089`
**Rama:** `p11/percepcion-autonoma-peces`
**SHA final:** el commit de entrega de esta rama (verificar con
`git rev-parse HEAD` y con el SHA remoto indicado en la entrega).
**Tablet:** **no utilizada**. No se ejecutó ADB, scrcpy, inyección real ni
Petit Planet. Todas las pruebas son offline.

## 1. Veredicto

| Fase | Comprobaciones | Resultado |
| --- | ---: | --- |
| E04.1 — caducidad, relojes, cancelación | 24/24 | **PASS** |
| E04.1 — puerta Java pura | 10/10 | **PASS** |
| P11 — semántica tracker/selector/contrato | 21/21 | **PASS** |
| P11 — replay real `manual2` | 1 035 frames | **PASS** (sin cambios de objetivo) |
| P11 — replay real `manual1` (2 objetos) | 93 frames | **PASS** (sin cambios de objetivo) |
| P11 — replay `live_auto_03` (eventos) | 24 frames | **PASS** (abstención y rechazo de flotador) |
| P11 — duplicados | 84 frames (4 dup) | **PASS** (4 held, sin avance) |
| P11 — frames vencidos | 20 frames | **PASS** (20 stale, 0 seleccionados) |
| Regresiones E01–E04 | 54+48+87+E04 | **PASS** (sin fallos) |

“PASS” significa que se cumplen los invariantes y el sistema produce la salida
esperada sobre los recursos disponibles. **No** significa precisión ni
efectividad dentro del juego.

## 2. E04.1

Comando:

```bash
JAVA_HOME=$HOME/tools/e04-sdk/jdk \
PYTHONPATH=src .venv/bin/python scripts/e04_1_verify.py
```

Evidencia: [`artifacts/e04/e04_1_report.json`](../e04/e04_1_report.json).

Cubre: helper real `E04Touch` compilado con stubs Android y ejecutado en JVM;
host real `LocalAndroidActuator` contra un helper falso con reloj desplazado y
retardos; `PulseValidity` pura.

Hechos acreditados:

- un `PULSE` vencido al recibir no inyecta `DOWN`;
- un `PULSE` sin campos de vigencia se rechaza;
- un reloj no acreditado o una incertidumbre excesiva no inyectan `DOWN`;
- un deadline absorbido por la incertidumbre se rechaza **antes de escribir**;
- `CANCEL` retira un `PULSE` pendiente antes de que cree contacto y deja un
tombstone si llega justo después de que el control lo tomara;
- `STOP` libera un contacto activo con `UP stop` y termina;
- el deadline enviado es un uptime Android conservador, no un reloj del host;
- la relación de relojes se resincroniza si envejece.

Build Android local verificado:

```bash
ANDROID_HOME=$HOME/tools/e04-sdk JAVA_HOME=$HOME/tools/e04-sdk/jdk \
  ./scripts/e04_build_android.sh
```

Genera `artifacts/e04/build/e04touch.jar` y `e04-neutral.apk`; no se instaló ni
se ejecutó en dispositivo.

## 3. P11 — detección y contrato

Modelo auditado (checkout privado, no redistribuido):

| Campo | Valor |
| --- | --- |
| Archivo | `fish_det.onnx` |
| Bytes | 12 706 973 |
| SHA-256 | `26b8ccf7e129aa44732e392ccc0022da7f71abd86f7b6d8e07a54cbd19fb628c` |
| Entrada / salida | `1×3×384×640` / `1×6×5040` |
| Clases | `fish`, `gold_fish` |
| Preproceso | ROI + letterbox 114 + RGB + NCHW + `/255` |
| Umbrales | 0.28 pez / 0.35 dorado; NMS 0.45 |
| Metadatos | Ultralytics 8.4.228, opset 12, AGPL declarada |

Invariancia geométrica medida con el mismo frame a cuatro resoluciones:

| Resolución | Centro normalizado | Confianza |
| --- | --- | ---: |
| 1024×640 | (0.5763, 0.2913) | 0.833 |
| 768×480 | (0.5765, 0.2916) | 0.828 |
| 512×320 | (0.5765, 0.2912) | 0.821 |
| 1280×800 | (0.5764, 0.2914) | 0.832 |

Diferencia máxima de centro ≈0.0004 normalizado.

Falsos positivos observados y tratamiento:

| Caso | Evidencia | Tratamiento P11 |
| --- | --- | --- |
| Icono de caña en `(1001,365)` | ráfagas `cast2`, `aim1` | ROI de exclusión derecha por defecto |
| Flotador como `gold_fish`/`fish` | `live_auto_03`, p. ej. (547,254) frente a flotador (548,265) | oclusor de contexto con `android_vision.detect_bobber`; 12 rechazos |
| Reflejo de agua como `gold_fish` | `manual1` (392,112) | no se elimina por completo; el selector mantiene al pez real por puntuación |
| Detección doble/objeto lejano | `manual2` frame 703 | asociación robusta; el FP crea un track que expira; no cambia el objetivo |

## 4. P11 — replay real

Comando base:

```bash
PYTHONPATH=src .venv/bin/python scripts/p11_replay.py \
  --frames /ruta/a/manual2 --source-name manual2 \
  --out artifacts/p11/replay_manual2 \
  --model /ruta/a/fish_det.onnx --timestamps mtime \
  --bobber-occluder --annotate-every 50 --export-frames 8
```

| Fuente | Frames | Detecciones válidas | Tracks creados | Objetivo | Cambios | Held | Abstención |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| `manual2` | 1 035 | 1 037 | 3 (2 expiran) | `trk-0001` 1 034 frames | **0** | 0 | 1 (primer frame, Tentative) |
| `manual1` | 93 | 96 | 2 (1 expira) | pez real 92 frames | **0** | 0 | 1 |
| `live_auto_03` | 24 | 4 | 2 (1 expira) | 2 frames, luego abstención | **0** | 0 | 22 |
| `manual2` + dup | 84 (80 reales + 4 dup) | 80 | 1 | 79 selected | **0** | **4** | 1 |
| `manual2` + 1.5 s latencia | 20 | 0 | 0 | ninguno | **0** | 0 | **20 stale** |

Tiempos host `manual2` (VPS, ONNX Runtime CPU; **no tablet**):

| Etapa | p50 | p95 |
| --- | ---: | ---: |
| Inferencia ONNX | 37.50 ms | 46.27 ms |
| Preproceso | 1.25 ms | 1.66 ms |
| Postproceso | 1.24 ms | 1.58 ms |
| Detección completa | 40.09 ms | 49.41 ms |
| Tracker | 0.090 ms | 0.123 ms |
| Selector | 0.076 ms | 0.104 ms |
| Total | 40.26 ms | 49.57 ms |

RSS máximo del proceso en `manual2`: **160 472 KiB** (≈157 MiB; incluye Python,
OpenCV y ONNX Runtime). No es consumo de la tablet.

Artefactos:

- [`artifacts/p11/replay_manual2/`](../artifacts/p11/replay_manual2/) — traza,
  resumen, informe, caché de detecciones, contact sheet, frames anotados y
  frames fuente con UID enmascarado.
- [`artifacts/p11/replay_manual1/`](../artifacts/p11/replay_manual1/) — dos
  tracks simultáneos y selección estable.
- [`artifacts/p11/replay_live_auto_03/`](../artifacts/p11/replay_live_auto_03/)
  — rechazo del flotador y abstención por pérdida.
- [`artifacts/p11/replay_duplicates/`](../artifacts/p11/replay_duplicates/) —
  cuadros repetidos sin avance.
- [`artifacts/p11/replay_stale/`](../artifacts/p11/replay_stale/) — cuadros
  vencidos sin detección ni selección.

## 5. Semántica (`scripts/p11_verify.py`)

Comando:

```bash
PYTHONPATH=src .venv/bin/python scripts/p11_verify.py
```

Evidencia: [`artifacts/p11/p11_verify_report.json`](p11_verify_report.json).

21/21 PASS: confirmación, abstención inicial, duplicado sin avance, fuera de
orden, pérdida breve + reaparición con el mismo ID, pérdida definitiva, stale,
dos peces sin flapping, histéresis/cooldown, cambio de sesión/geometría/época, contrato live PTS/sin PTS, contrato,
evidencia observada/estimada, ausencia de alcance inventado y geometría
normalizada.

Los fixtures son **semánticos**; no se usan para afirmar precisión.

## 6. Contrato entregado a P12/P14

`AimTarget` incluye identidad de frame/sesión/geometría/época, posición y bbox
normalizadas, confianza, estado/edad del track, predicción a 0.25 s con
incertidumbre, motivo de selección/abandono/abstención y `valid_until_mono`.
`PerceptionResult` incluye el batch, tracks, candidatos y timings. En replay
`live=false` y `actionable=false`; P12 debe exigir estado `selected`, track
`confirmed`, edad dentro de presupuesto y geometría vigente.

No se implementó P12, P14, E05 ni posteriores.

## 7. Limitaciones reales

- No hay validación dentro del juego, ni captura nueva, ni precisión/recall
  medidos: no existen anotaciones de referencia adecuadas.
- `manual2` usa `mtime` de archivos, no PTS de vídeo; los intervalos son
  irregulares (ráfagas de 3 ms, huecos de hasta 2.7 s). El tracker no asume
  cadencia, pero la velocidad en ráfagas es poco informativa.
- `live_auto_03` son frames de evento separados por segundos; no es una
  secuencia continua.
- Los reflejos de agua pueden seguir generando `gold_fish`; el selector los
  descarta en los casos observados, no por una garantía general.
- No se probaron dos peces cruzándose, oclusión por personaje/HUD, rotación o
  zoom de cámara.
- No se midió latencia, memoria, batería ni temperatura en la Galaxy Tab S9.

## 8. Escenarios pendientes de validación física

1. Captura continua a 1024×640/12 fps con el juego real, mismo perfil de E04.
2. Dos o más peces cruzándose: ID switches, recuperación y abstención.
3. Pez que entra/sale del HUD, del avatar o de la zona de exclusión.
4. Rotación/zoom de cámara y cambio de geometría.
5. Falsos positivos de flotador, icono de caña, reflejos y espuma.
6. Calibración de zona alcanzable/alcance real (P12/P14).
7. 30+ minutos: memoria, batería, temperatura y throttling.
8. Inyección táctil y captura local en Android, con permisos reales.

## 9. Confirmación de política offline

- No se conectó la tablet.
- No se ejecutó ADB contra el dispositivo.
- No se abrió scrcpy.
- No se inyectaron eventos reales.
- No se modificó ninguna app/archivo de Android.
- No se ejecutó Petit Planet.
- No se generaron capturas nuevas con la tablet.

Los frames publicados proceden de evidencias existentes y tienen el UID
enmascarado. Los pesos ONNX no se redistribuyen.