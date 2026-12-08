# E00 — Línea base offline reproducible

> **Nota E01:** este documento conserva el estado y la evidencia de E00. E01
> sustituye el camino de captura por PyAV con PTS explícito y añade V01 en
> [`docs/e01-captura-reloj-cuadros.md`](e01-captura-reloj-cuadros.md). Las
> afirmaciones de E00 sobre `FrameGrabber`, PTS y limpieza describen el árbol
> E00, no el nuevo camino E01.

**Estado:** PASS offline (V00). No se tocó la tablet, ADB, scrcpy, los umbrales de
detección ni la política de recobrado. En E00 no se implementó E01.

| Dato | Valor |
| --- | --- |
| SHA de partida (código auditado) | `3c828a462f4f050deb0082b248195833c41b18e9` |
| SHA de la auditoría documental | `def4c13f5f8551c430d52141e9ed4977284ebffe` |
| Rama de trabajo | `e00/linea-base-offline` |
| Run reproducido | `artifacts/fishing/live_auto_03` |
| Motor offline | [`src/petit/offline.py`](../src/petit/offline.py) (solo stdlib) |
| Evidencia generada | [`manifest.json`](../artifacts/fishing/live_auto_03/manifest.json), [`analysis.json`](../artifacts/fishing/live_auto_03/analysis.json), [`replay.jsonl`](../artifacts/fishing/live_auto_03/replay.jsonl) |
| Verificador | [`scripts/e00_verify.py`](../scripts/e00_verify.py) |

El SHA final es el commit de esta rama; se registra en el informe de entrega y en
el PR. El manifiesto guarda `analysis_head_sha` en el momento de generar la
evidencia, no un SHA que todavía no existía.

**Estado del árbol local.** El árbol de trabajo original del proyecto no contiene
metadatos `.git`. La comprobación de hashes de `src/petit/*.py` y
`scripts/fish_semiauto.py` coincide con el SHA auditado
`3c828a462f4f050deb0082b248195833c41b18e9`. Se conservaron los artefactos locales
(incluidos `live_auto_01/02`, logs y frames privados) sin restaurarlos ni
sobrescribirlos. La rama se publica desde un clon del repositorio situado en el
mismo SHA auditado.

## 1. Qué se ha construido

1. **Manifiesto de ejecución** (`manifest.json`): SHA auditado, configuración
   registrada, resolución/captura, hashes de modelos y plantillas, inventario de
   activos ausentes, identificadores anonimizados, cobertura de fotogramas y
   procedencia de componentes externos.
2. **Replay offline** (`replay.jsonl` y `analysis.json`): los 71 eventos se
   ordenan por reloj monotónico y se reproducen en un reloj virtual, sin sleeps
   ni transporte. Los 24 JPG se enlazan por evento o por secuencia embebida en
   el nombre.
3. **Separación replay/visión**: el replay de eventos es la cronología canónica;
   el catálogo de fotogramas es solo metadatos (nombre, SHA-256, dimensiones,
   secuencia, límites temporales). E00 **no ejecuta detectores ni carga ONNX**.
4. **Clasificación histórica**: `caught` se conserva como etiqueta legada; las
   capturas confirmadas son 0; el resultado observado es `indeterminate`.
5. **Métricas y diagnóstico**: duración registrada vs derivada, duración
   efectiva en Android no medida, intervalos entre fotogramas, huecos, acciones
   táctiles, detecciones y divergencias evento/resumen.

## 2. Reproducción

No requiere tablet, ADB, scrcpy ni modelos. Funciona con el Python del sistema
(sin `cv2` ni `onnxruntime`):

```bash
cd /home/cesar/p.p-upload          # clon de https://github.com/CesarJGB/p.p
PYTHONPATH=src python3 scripts/fish_semiauto.py \
  --analyze artifacts/fishing/live_auto_03 --check

PYTHONPATH=src python3 scripts/fish_semiauto.py \
  --analyze artifacts/fishing/live_auto_03 --format text

python3 scripts/e00_verify.py
```

Para regenerar la evidencia:

```bash
PYTHONPATH=src python3 scripts/fish_semiauto.py \
  --analyze artifacts/fishing/live_auto_03 \
  --write-manifest --write-analysis --write-replay
```

`--analyze` importa únicamente `petit.offline`. Las importaciones de
`petit.scrcpy` y `petit.semiauto` se hacen dentro de `_run`, por lo que el modo
offline no puede inicializar un transporte Android. El verificador instala un
`sys.addaudithook` que rechaza `socket.connect`, `socket.bind`,
`subprocess.Popen`, `os.system` y `os.exec/spawn` durante todo el análisis, y
comprueba que `petit.scrcpy`, `petit.semiauto`, `cv2` y `onnxruntime` no estén
importados.

## 3. Cronología reconstruida

Origen virtual: `mono = 6400261.0415`, `t = 1796764142.6915` (reloj de pared del
VPS). `virtual_s = mono − mono_origen`. La tabla es un extracto; los 71 eventos
están en [`replay.jsonl`](../artifacts/fishing/live_auto_03/replay.jsonl).

| Línea | Virtual (s) | Evento | Lectura |
| ---: | ---: | --- | --- |
| 1 | 0.0000 | `run_start` | modo `auto`, 1 intento, `once=true` |
| 2 | 0.0004 | `preflight` | `idle=true`, panel 0.454, frame 001 |
| 4 | 0.0928 | `phase` | `casting`, nota `auto_cast` |
| 6 | 0.0960 | `cast_start` | lanzamiento automático en (895.0, 490.2) |
| 8 | 0.5467 | `touch up` | fin del hold de lanzamiento, 450.4 ms |
| 9 | 1.3151 | `phase` | `wait_bite`, `bobber_found` |
| 11 | 1.3203 | `bobber` | (479.0, 320.4), área 197 |
| 12 | 6.4360 | `waiting` | espera 5.1 s; frame 004 |
| 14 | 6.8022 | `bite` | cc 0.928, sq 0.986, escala 0.9; seq 81; frame 021 |
| 16 | 6.8024 | `touch down` | `bite_hookset` |
| 17 | 7.2529 | `touch up` | `heartbeat`, 450.5 ms |
| 30 | 10.4330 | `red` | rojo #1, `held_ms=400.8`, segmento (334,249,636,313) |
| 31 | 10.4331 | `touch up` | `red_flush`, 424.7 ms (primer pulso del tramo 1) |
| 48 | 14.0596 | `red` | rojo #2, `held_ms=212.6`, segmento (283,205,852,315) |
| 49 | 14.0597 | `touch up` | `red_flush`, 223.9 ms (primer pulso del tramo 2) |
| 58 | 15.4388 | `stream_resumed` | hueco de stream 0.68 s, seq 183 |
| 59 | 15.4412 | `touch down` | `rehold` tras el hueco |
| 66 | 17.3406 | `touch up` | `reel_end`, 285.9 ms |
| 67 | 17.3407 | `phase` | `result`, nota `caught` |
| 68 | 27.5293 | `frame` | `024_result_caught.jpg`, seq 325 (10.19 s después) |
| 69 | 27.5294 | `reel_result` | `caught`, `idle=false`, toast 0.0, evidencia `none` |
| 70 | 27.5310 | `phase` | `safe`, `run_end` |
| 71 | 27.5321 | `run_end` | totales: 1 intento, 1 lanzamiento, 1 picadura, 0 capturas |

El orden del fichero coincide con el reloj monotónico
(`file_order_matches_clock=true`, `monotonic_non_decreasing=true`). No se
rellenó ningún hueco con fotogramas inventados.

## 4. Clasificación del resultado histórico

| Campo | Valor |
| --- | --- |
| Etiqueta histórica primaria | `caught` (JSONL, resumen y nombre del JPG 024) |
| Etiquetas históricas conservadas | `caught` |
| Señales positivas | ninguna (toast 0.0, evidencia `none`) |
| Señales negativas | `idle=false`, `toast_score=0.0`, `evidence="none"` |
| Capturas confirmadas | **0** |
| Resultado observado | **`indeterminate`** |
| ¿Se modificó la lógica en vivo? | No |

Códigos de razón: `legacy_label_only`, `no_positive_visual_evidence`,
`toast_score_zero`, `idle_not_confirmed`, `reel_reported_evidence_none`,
`zero_confirmed_captures`.

`024_result_caught.jpg` se llama así por `reel.outcome`, no por una confirmación
visual. La vista alta y la ausencia de señal positiva no permiten distinguir
captura, escape, rotura o transición de UI.

## 5. Métricas

### 5.1 Conteos

| Métrica | Valor | Comprobación |
| --- | ---: | --- |
| Eventos JSONL | 71 | 71 parseados, 0 errores |
| Fotogramas JPG | 24 | 8 enlazados por evento + 16 de ring |
| Lanzamientos | 1 | `cast_start` línea 6 |
| Picaduras | 1 | `bite` línea 14 |
| Detecciones de rojo | 2 | líneas 30 y 48 |
| Pulsos `red_flush` | 8 | 4 + 4 |
| Pulsos en el segundo tramo | **4** | líneas 49, 51, 53, 55 |
| Acciones táctiles | 48 | 24 DOWN / 24 UP |
| Contactos equilibrados | 24 | sin DOWN abierto ni UP huérfano |
| Capturas confirmadas | 0 | resumen y clasificación |

### 5.2 Duraciones

| Tramo | Registrado | Derivado | Diferencia | Lectura |
| --- | ---: | ---: | ---: | --- |
| Run completo | 27.5 s (resumen) | 27.5321 s (primer/último evento) | 0.0321 s | redondeo del resumen |
| Recobrado | **10.54 s** (`reel_result`) | **10.5382 s** (DOWN hookset → UP reel_end) | 0.0018 s | concuerda |
| Duración efectiva en Android | — | **no medida** | — | no hay MotionEvent/recepción Android |
| Hold total host | 9290.2 ms (`held_ms`) | 9290.1 ms (t) | 0.1 ms | suma de 24 UP, incluye lanzamiento y reel_end |

El `held_ms` del JSONL es el intervalo entre retornos de envío en el VPS. **No**
es la duración recibida por Android y no se usa como tal.

### 5.3 Pulsos del segundo tramo

| Pulso | Líneas DOWN→UP | `held_ms` informado | Host derivado | Nota |
| ---: | --- | ---: | ---: | --- |
| 1 | 46 → 49 | 223.9 | 224.0 | incluye un hold previo al rojo (F02) |
| 2 | 50 → 51 | 142.6 | 142.5 | rehold posterior al flush |
| 3 | 52 → 53 | 184.4 | 184.4 | rehold posterior al flush |
| 4 | 54 → 55 | 286.0 | 286.0 | rehold posterior al flush |

El primer pulso del tramo 1 (líneas 28→31, 424.7 ms) también incluye un hold
anterior a la detección. No se interpreta como tiempo de reacción al rojo.

### 5.4 Fotogramas y huecos

| Concepto | Valor |
| --- | --- |
| Cobertura | 24 JPG; 8 con `log_t` de evento; 16 sin marca temporal; 24/164 frames procesados = 14.63 % (ratio de JPG guardados, no cobertura temporal) |
| Secuencias | 22 con seq; 2 sin seq (001 preflight, 004 waiting); 21 únicas |
| Secuencia duplicada | seq 81 en 020 (ring) y 021 (bite anotado) |
| Intervalos entre JPG con tiempo | n=7; p50 3.627 s; p90 8.457 s; máx 13.47 s |
| Huecos de eventos ≥1 s | 5.1157 s (línea 11→12); 10.1886 s (línea 67→68) |
| Huecos de JPG ≥1 s | 1.2244; 5.1157; 3.6307; 3.6266; 13.4698 s |
| Hueco de stream | 0.68 s (línea 58) |
| Ventana de resultado | 10.1886 s entre `phase result` y el JPG 024 |
| Resumen histórico de latencia | 164 frames; p50 171.8 ms; p90 352.5 ms; máx 829.9 ms |

Los intervalos de JPG son intervalos entre marcas de log de eventos, no entre
PTS de captura. No se comparan directamente con el p50/p90 del
`LatencyTracker`, que se calculó sobre 164 frames decodificados no publicados.

## 6. Divergencias entre eventos y resumen histórico

| Código | Estado | Hallazgo |
| --- | --- | --- |
| `legacy_outcome_is_not_a_confirmed_capture` | conflicto | `caught` frente a 0 capturas y evidencia `none` |
| `idle_returns_counter_semantics` | conflicto | `idle_returns=1` con `idle=false`: cuenta salida no positiva, no HUD idle |
| `toast_score_zero_and_evidence_none` | conflicto | no hay señal positiva |
| `reel_frames_recorded_unverifiable` | no verificable | 52 frames de recobrado no están en el snapshot |
| `latency_frames_recorded_unverifiable` | no verificable | 164 frames frente a 24 JPG guardados |
| `max_hold_measurement_points` | informativo | 459.2 ms de resumen vs 462.3 ms de `held_ms`; puntos de medida distintos |
| `result_cause_unknown` | no verificable | captura/escape/rotura/transición indistinguibles |
| `android_effective_touch_duration_unmeasured` | no verificable | sin log de recepción Android |
| `pre_bite_frame_timestamps_unknown` | no verificable | 16 JPG sin hora de captura |
| `second_red_first_pulse_carryover` | informativo | el primer pulso del tramo 2 incluye hold previo |

Coincidencias verificadas: `casts=1`, `bites=1`, `attempts=1`, `touch_events=48`,
`holds=23`, `releases=22`, `blind_releases=1`, `frames_saved=24`,
`reel_elapsed=10.54`, duración del run y 4 pulsos del segundo tramo.

## 7. Activos, versiones y procedencia

Hashes observados en el checkout privado de auditoría el 2026-12-08. Los
modelos y la plantilla de picadura **no se redistribuyen** en este snapshot; por
eso `present_on_this_checkout=false` y `available_in_private_checkout=true`. La
identidad queda en [`config/e00_asset_inventory.json`](../config/e00_asset_inventory.json).

| Activo | SHA-256 | Bytes | En snapshot | Versión / licencia |
| --- | --- | ---: | --- | --- |
| `fish_det.onnx` | `26b8ccf7e129aa44732e392ccc0022da7f71abd86f7b6d8e07a54cbd19fb628c` | 12 706 973 | No | versión no registrada; derechos sin resolver |
| `coastal_seg.onnx` | `9c21b8c6908213c690a73dc044442fec20bfa9e43df004440786e5f5dbb50fbe` | 7 650 710 | No | versión no registrada; derechos sin resolver |
| `reticle_cls.onnx` | `e7160369df2fa05b7ab35d74a36c7e89321011c8842ce7de990cca0caf87911a` | 224 536 | No | versión no registrada; derechos sin resolver |
| `bite_icon.png` | `cd18b99a8c5e0f366bd9f8744fbbd882d0c83a8f4caded05d38e9c6e62d03015` | 1 136 | No | plantilla upstream; aviso AGPL/terceros sin permiso inequívoco |
| `reticle_ring.png` | `a94fb26566bb7d34961f5a1606a076b89f7c681ca474cb88716cf04bc109360e` | 2 948 | Sí | plantilla propia según README; autor/creación no registrados |

Herramientas: `scrcpy-server` 5.0.1 presente en el checkout privado (SHA-256
`764eb6f79811d521…`, versión declarada por README, no verificada en el snapshot);
`adb` y `ffmpeg` presentes en el host, versión no consultada offline. No se
ejecutaron.

Procedencia (resumen; detalle en `manifest.json` y
[`NOTICE.md`](../NOTICE.md)):

| Componente | Rol | Licencia declarada | Incluido |
| --- | --- | --- | --- |
| Petit Automation | código, scripts, artefactos | sin `LICENSE`; todos los derechos reservados por defecto | sí |
| MaaPetit | referencia/porte de visión y recobrado | AGPL-3.0-only | no |
| scrcpy | captura/control | Apache-2.0 | no |
| MaaTouch | referencia de timing device-side | Apache-2.0 | no |
| MaaFramework | investigación / futura integración | LGPL-3.0 | no |
| ALAS | investigación comparativa | GPL-3.0 | no |
| OpenCV | visión | Apache-2.0 vía pip | no |
| ONNX Runtime | inferencia | MIT vía pip | no |
| NumPy/SciPy | cálculo | BSD-3-Clause vía pip | no |
| FFmpeg | decodificación H.264 | LGPL/GPL según build, sin determinar | no |
| PyAV | futura vía de decode | no declarada en `NOTICE.md`; verificar | no |
| Capturas/UI del juego | evidencia | derechos sin resolver; el enmascarado de UID no es licencia | sí |

La obligación de licencia recíproca por los módulos portados de MaaPetit queda
**sin resolver**; E00 solo la inventaría. Ver
[`docs/roadmap/08-riesgos-y-licencias.md`](https://github.com/CesarJGB/p.p/blob/def4c13f5f8551c430d52141e9ed4977284ebffe/docs/roadmap/08-riesgos-y-licencias.md).

## 8. Activos y marcas temporales ausentes (explícitos)

| Ausente | Estado | Impacto |
| --- | --- | --- |
| Stream H.264 crudo o índice completo de frames | no incluido | no se pueden verificar 164 frames, PTS ni huecos entre JPG |
| Hora de captura de los 16 JPG de ring | no persistida | solo se conoce secuencia/orden, no `t` |
| Log Android de `MotionEvent` DOWN/UP/CANCEL | no incluido | duración efectiva en Android no medida |
| Modelo, firmware, hash de scrcpy-server, serial | no persistido | no se puede reproducir la geometría/dispositivo exactos |
| Versiones semánticas y procedencia de modelos | parcial | hay hashes de archivo, no versión/dataset/permiso |
| Ventana de frames del resultado | no incluida | captura vs escape vs rotura indeterminado |
| `LICENSE` del proyecto | ausente | todos los derechos reservados por defecto |
| Serie cruda de latencia (164 frames) | no incluida | p50/p90 históricos no auditables |

Marcas desconocidas declaradas: `pre_bite_frame_capture_times`,
`frame_pts_identity`, `android_effective_touch_durations`,
`touch_delivery_per_event`, `device_id_and_firmware`, `scrcpy_server_hash`,
`model_semantic_versions`, `wall_clock_timezone_and_ntp`,
`summary_latency_definition`, `result_cause`, `second_red_reaction_time`,
`attempt_ids` (derivados por E00).

## 9. Evidencias adicionales necesarias (V00/V04/V05)

### V00 — base

- Stream H.264 crudo o índice completo de frames con PTS y hora de recepción.
- Persistir el tiempo monotónico de captura de cada JPG de ring.
- Log Android de DOWN/UP/CANCEL con hora de recepción.
- Modelo, firmware, hash de scrcpy-server, configuración y timeouts reales.
- Manifiesto de versión/dataset/licencia/permiso de cada modelo y plantilla.
- Ventana consecutiva alrededor del resultado (antes y después de perder la
  vista lateral).
- Anotación humana de 021/022/023/024 y de las zonas enmascaradas.

### V04 — señales y ventana

- Frames consecutivos (no JPG dispersos) de aparición/desaparición del icono,
  entrada a vista lateral, onset/clear del rojo y salida.
- Negativos: agua sin picadura, HUD idle, otra UI dorada, notificación ajena.
- Scores y tiempos por frame, no solo el máximo.
- Intervalo de picadura anotado por humano (último negativo / primer positivo).
- Plantilla de picadura, hash del modelo y umbrales usados en el run histórico.
- PTS/geometría para alinear detector y acción.

### V05 — decisión A/B/C

- Medición A/B en Android instrumentado: DOWN/UP/CANCEL, inicio, duración, error
  y efecto visual, misma red/carga/resolución.
- Marcas de observación, inferencia, encolado, envío, recepción Android y efecto.
- Distribución de gaps bajo carga y pérdida, separada de los 12 fps nominales.
- Perfiles A/B con la misma táctica y política de liberación documentada.
- STOP y pérdida de transporte con pulso activo, con release/cancel en Android.
- Si hace falta C: observación primero y luego pulso temporizado supervisado.

Las listas completas están en `analysis.json` →
`manifest.evidence_requests`.

## 10. Criterios de aceptación

| Criterio | Resultado | Evidencia |
| --- | --- | --- |
| 1 lanzamiento | PASS | `cast_start` línea 6 |
| 1 picadura | PASS | `bite` línea 14 |
| 2 detecciones de línea roja | PASS | `red` líneas 30 y 48 |
| 10,54 s de recobrado | PASS | `reel_result.elapsed_s=10.54`; derivado 10.5382 |
| 4 pulsos en el segundo tramo | PASS | líneas 49, 51, 53, 55 |
| Etiqueta histórica `caught` | PASS | JSONL, resumen y JPG 024 |
| 0 capturas confirmadas | PASS | `confirmed_catches=0` |
| Resultado real indeterminado | PASS | `observed_result=indeterminate` |
| Activos ausentes explícitos | PASS | 7 entradas en `manifest.assets.missing` |
| Marcas temporales desconocidas explícitas | PASS | 16 JPG sin `t`; 13 campos unknown |
| Replay reproducible | PASS | mismo `replay_fingerprint` en dos ejecuciones |
| Sin transporte Android | PASS | audit hook + módulos no importados |
| 71 eventos / 24 JPG | PASS | 71 / 24 |

`python3 scripts/e00_verify.py` devuelve `passed=true` con 26 comprobaciones.
`--check` devuelve exit 0.

## 11. Veredicto y límites

**PASS** para E00 en su parte offline. La línea base permite comparar E01–E07
sin tablet y sin modelos, y reproduce la contradicción del run: el sistema
etiquetó `caught`, pero no hay evidencia positiva y el resultado real queda
indeterminado.

Límites que no se cierran en E00:

- No se midió la duración efectiva de los toques en Android.
- No se verificaron los PTS ni los 164 frames del `LatencyTracker`.
- No se determinó la causa del final (captura, escape, rotura o transición).
- No se resolvió la licencia del proyecto ni la de los activos de terceros.
- No se modificó ningún umbral, política de recobrado ni lógica en vivo.
- No se implementó E01 ni fases posteriores.

## 12. Archivos de la entrega

| Archivo | Cambio |
| --- | --- |
| `src/petit/offline.py` | Nuevo motor offline: replay, manifiesto, catálogo de frames, clasificación, métricas, aceptación. |
| `scripts/fish_semiauto.py` | `--analyze` extendido; imports live perezosos; flags `--check`, `--format`, `--write-*`, `--assets`. |
| `src/petit/semiauto.py` | `summarize_run` delega en `petit.offline` (compatible con claves históricas). |
| `scripts/e00_verify.py` | Verificador offline con audit hook y reproducibilidad. |
| `config/e00_asset_inventory.json` | Hashes observados de activos no redistribuidos. |
| `artifacts/fishing/live_auto_03/manifest.json` | Manifiesto de ejecución. |
| `artifacts/fishing/live_auto_03/analysis.json` | Informe V00 completo. |
| `artifacts/fishing/live_auto_03/replay.jsonl` | Los 71 eventos con reloj virtual. |
| `docs/e00-linea-base-offline.md` | Este documento. |