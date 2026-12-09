# E02 — Diagnóstico fuera del plazo táctil

**Estado:** PASS **offline** (V02). **No se tocó la tablet, ADB, scrcpy-server ni
el juego.** La compuerta física de E01 sigue **pendiente** y no se ejecutó en
E02. No se modificaron detectores, umbrales ni política de recobrado.

| Dato | Valor |
| --- | --- |
| SHA inicial (E01 aprobada) | `08cdce76992f485bec9b4cfcb8dc04e619a31d77` |
| Rama | `e02/diagnostico-asinc` |
| SHA de implementación | `99f84793e2548434699ac30af66f5cf06035cb33` |
| Grabador asíncrono | [`src/petit/recording.py`](../src/petit/recording.py) |
| Integración semiauto | [`src/petit/semiauto.py`](../src/petit/semiauto.py) |
| Verificador V02 | [`scripts/e02_verify.py`](../scripts/e02_verify.py) |
| Informe V02 | [`artifacts/e02/v02_report.json`](../artifacts/e02/v02_report.json) |
| Traza normal | [`artifacts/e02/v02_trace/`](../artifacts/e02/v02_trace/) |
| Regresión E00 | 26/26 |
| Regresión E01 | 54/54 (`PASS` offline) |

El SHA final de la rama se publica en la entrega y en el PR; un commit no puede
contener su propio hash. El informe V02 registra `head_at_generation`
`99f8479…`, el SHA de código sobre el que se ejecutó.

## 1. Alcance y auditoría del camino anterior

E02 elimina del camino crítico de detección/actuación el diagnóstico que antes
era síncrono. Hallazgos corregidos:

| ID | Hallazgo en el árbol E01 | Corrección E02 |
| --- | --- | --- |
| E02-A | `RunRecorder.log()` escribía y hacía `flush()` del JSONL en el hilo que detectaba la picadura. | Un único hilo escritor consume una cola de eventos acotada; el productor solo encola. |
| E02-B | `SemiAutoFisher._save()` llamaba a `save_frame()` y este a `cv2.imwrite()` directamente. `frames_enabled` no se respetaba en `_save`, así que `--no-record` seguía codificando y escribiendo JPEG. | `_save()` solo encola una referencia de cuadro; `--no-record` no asigna ruta, no copia píxeles, no dibuja overlay, no codifica y no escribe. |
| E02-C | `push_ring()` codificaba cada muestra a JPEG en el hilo de detección. | El ring guarda referencias inmutables y está acotado por elementos y bytes; la codificación ocurre en el escritor. |
| E02-D | `_wait_bite()` volcaba el ring y guardaba el cuadro con overlay *antes* de registrar `bite` y devolver el impacto. | Primero se marca `detect_end` y se encola `bite`; después se encolan ring y cuadro. |
| E02-E | `_reel()` guardaba el cuadro rojo dentro del bucle de control antes de registrar `red`. | `red` se registra primero; la imagen roja se encola con prioridad menor que la terminal. |
| E02-F | La consola (`print`) se ejecutaba en el hilo de decisión. | El sink por defecto es `AsyncConsole`, una cola acotada con hilo propio. |
| E02-G | `attempt()` escribía `summary.json` de forma síncrona. | Las instantáneas se encolan; el resumen final se escribe una vez, tras liberar el contacto. |
| E02-H | No había límites, prioridad ni contabilidad de descartes/errores. | Colas acotadas, prioridad terminal/liberación, caché de terminales y contadores explícitos. |

No se cambió ningún umbral (`INITIAL_LIFT_HOLD_S`, `RED_HOLD_S`,
`RED_RELEASE_S`, `HEARTBEAT_*`, `REEL_TIMEOUT_S`, etc.) ni la lógica de
detección/recobrado.

## 2. Diseño

### 2.1 Un solo escritor

`RunRecorder` crea **un** hilo `petit-diagnostics`. El productor solo ejecuta
operaciones acotadas en memoria:

```
productor (detección/actuación)
  log(evento)       -> cola de eventos acotada
  _save(cuadro)     -> cola de imágenes acotada (referencia, sin copia)
  push_ring(cuadro) -> ring acotado (referencia, sin copia)
  write_summary()   -> cola de instantáneas acotada

escritor único
  JSONL (marca de ocurrencia)
  overlay -> JPEG -> disco
  summary atómico
  frame_written / io_error
```

El overlay, la codificación JPEG, la escritura en disco y el `flush` del JSONL
ocurren exclusivamente en ese hilo. La consola tiene su propio hilo, separado
del escritor, para que un `stdout` bloqueado tampoco detenga el diagnóstico.

### 2.2 Marcas de ocurrencia

`log()` toma `time.time()` y `time.monotonic()` **al ocurrir el evento** y las
guarda en el registro. El escritor nunca las reescribe. Las imágenes llevan
`enqueue_mono` (cuando se encolaron) y `written_mono` (cuando se persistieron)
por separado; la diferencia es la métrica `enqueue_to_written_ms`.

### 2.3 Colas acotadas y prioridad

| Recurso | Límite | Política |
| --- | --- | --- |
| Eventos | `event_capacity` (4096 por defecto) | Se expulsa primero el evento no terminal más antiguo; los terminales se cachean en memoria. |
| Imágenes | `image_items` (48) y `image_bytes` (96 MiB) | Prioridad 0 terminal, 1 rojo, 2 ring, 3 opcional. Se expulsa la prioridad más baja; el escritor sirve primero la prioridad más baja numérica. |
| Ring | `ring_items` (16) y `ring_bytes` (48 MiB) | Se descarta la muestra más antigua; nunca se codifica en el productor. |
| Caché terminal | 1024 registros | Último recurso para reconstruir el JSONL si el escritor se desconecta. |
| Consola | 256 mensajes | Se descarta el mensaje más antiguo y se cuenta. |

Los eventos terminales son `bite`, `touch`, `reel_result`, `run_end`,
`capture_invalid`, `error`, `abort`, `stop`, `io_error` y
`diagnostic_incomplete`.

### 2.4 Saturación, lentitud y fallo

El productor **nunca espera** a que se libere espacio: expulsa trabajo opcional,
descarta y cuenta. El escritor captura cada excepción por trabajo, sigue vivo y
registra `io_error`; un fallo persistente se refleja en
`diagnostic_complete=false` y en `diagnostic_incomplete_reasons`.

Si el escritor no existe o no puede vaciar, `close()` escribe un diario de
reconstrucción con los eventos terminales aún en memoria y el resumen final.
Toda imagen pendiente se cuenta como pérdida explícita
(`abandoned_at_close`), nunca como éxito silencioso.

### 2.5 Cierre seguro

`SemiAutoFisher.run()` ejecuta, en este orden:

1. `_release(reason="shutdown")` — libera el contacto.
2. Actualiza el resumen con relojes/contadores.
3. Encola `run_end`.
4. `rec.close(final_summary=summary)` — vacía con plazo, escribe el resumen
   atómico y cierra el fichero.
5. Cierra la consola asíncrona.

El vaciado ocurre **después** de liberar el contacto. Un escritor lento no puede
retrasar el UP; como mucho retrasa la salida del proceso, con un plazo acotado y
pérdida declarada si no se cumple.

### 2.6 `--no-record`

Con `record_frames=False`:

- no se crea `frames/`;
- no se asigna ruta de cuadro;
- `push_ring()` retorna sin guardar referencias;
- `dump_ring()` retorna sin encolar;
- `_save()` retorna sin llamar al grabador;
- no se ejecuta `draw_overlay`, `cv2.imwrite` ni ninguna copia de píxeles;
- el JSONL de eventos y el `summary.json` se conservan.

La CLI ya traducía `--no-record` a `record_frames=False`; E02 corrige el camino
para que ese flag realmente elimine el trabajo de imagen.

## 3. Instrumentación

| Métrica | Dónde | Reloj |
| --- | --- | --- |
| `detect_end_mono` / `intent_enqueued_mono` / `detect_to_enqueue_ms` | evento `bite` y `red` | monotónico del host |
| `scheduled_up_mono` / `sent_up_mono` / `scheduled_to_sent_ms` | evento `touch` con `action=up` | monotónico del host |
| `enqueue_mono` / `written_mono` / `enqueue_to_written_ms` | evento `frame_written` y resumen | monotónico del host |
| `write_ms` / `encode_ms` | `frame_written` | monotónico del host |
| `image_write_ms`, `event_write_ms` | `summary.diagnostics` | monotónico del host |
| `event_queue.peak`, `pressure_events`, `dropped`, `critical_evicted`, `critical_dropped` | resumen | contadores |
| `image_queue.peak_items`, `peak_bytes`, `pressure_events`, `dropped`, `failed`, `drops_by_priority` | resumen | contadores |
| `ring.stored`, `ring.dropped`, `ring.peak_bytes` | resumen | contadores |
| `io_errors`, `last_error`, `flush_timeout`, `diagnostic_complete` | resumen | contadores |

`summary.json` incorpora `frames_saved`, `frames_queued`, `diagnostics` y
`diagnostic_complete`. La CLI imprime el estado del diagnóstico y los descartes
principales.

## 4. Validación V02

`scripts/e02_verify.py` reproduce **la misma traza virtual** (reloj monotónico
inyectado, 30 eventos, 9 imágenes de evento y 5 muestras de ring) con seis
configuraciones:

| Escenario | Configuración | Resultado observado |
| --- | --- | --- |
| `normal` | escritor normal | 14/14 imágenes, 0 descartes, completo |
| `slow` | 20 ms artificiales por imagen | 14/14, `enqueue_to_written` p50 ≈ 157 ms, completo |
| `saturated` | cola de 3 imágenes y 20 eventos, escritor lento | 3 guardadas (bite/result/rojo), 11 descartes, incompleto declarado |
| `writer_error` | error inyectado en cada imagen | 14 fallos, 14 `io_error`, eventos intactos |
| `disconnected` | sin hilo escritor, cola de 8 eventos | 0 imágenes, 14 pérdidas explícitas, 12 eventos terminales recuperados del diario (13 eventos escritos) |
| `no_record` | `frames=False` | 0 imágenes encoladas/codificadas/escritas, 0 overlays, sin `frames/` |

En los seis escenarios:

- el orden semántico de los eventos terminales es idéntico;
- `reel_result` y `run_end` conservan el mismo resultado;
- `writer_error` no altera ningún evento semántico (solo añade `io_error`);
- `no_record` conserva exactamente los mismos eventos semánticos que `normal`;
- `saturated` conserva las imágenes terminales aunque descarte las opcionales;
- `disconnected` reconstruye los eventos terminales desde memoria.

### 4.1 Presupuesto de UP

`scripts/e02_verify.py` llama al `_release()` real con un actuador falso. Para
cada condición (normal, lento, saturado, con errores, desconectado y
`--no-record`) ejecuta 8 liberaciones y mide el reloj monotónico real:

| Condición | `scheduled_up → sent_up` máximo |
| --- | ---: |
| normal | 0,006 ms |
| lento | 0,002 ms |
| saturado | 0,002 ms |
| errores de escritor | 0,002 ms |
| desconectado | 0,002 ms |
| `--no-record` | 0,002 ms |

El presupuesto offline de V02 es **25 ms**. No es una medición física de
Android: es una guarda de contrato del host. La diferencia entre normal y lento
es < 0,01 ms, muy por debajo del presupuesto; el escritor no desplaza el UP.

### 4.2 Detección → intención

Con el escritor artificialmente lento y la cola de imágenes llena,
`_wait_bite()` real devuelve el impacto **0,11 ms** después de que el detector
termina. `detect_to_enqueue_ms` medido en el evento `bite` es **0,020 ms**
(presupuesto offline: 5 ms). El evento `bite` se escribe antes que el evento
`frame` del cuadro anotado.

### 4.3 Escritura

`enqueue_to_written_ms` en el escenario normal: p50 ≈ 4,9 ms, p90 ≈ 5,9 ms,
máximo ≈ 6,0 ms para 14 imágenes. En el escenario lento, p50 ≈ 157 ms,
p90 ≈ 265 ms, máximo ≈ 291 ms: la degradación es visible y no toca el
presupuesto del actuador. `event_write_ms` e `image_write_ms` quedan en el
resumen.

### 4.4 Comprobaciones

`48/48` comprobaciones PASS:

| Categoría | Checks | Cobertura |
| --- | ---: | --- |
| `trace/*` | 6 | orden, terminales, resultados y recuperación |
| `writer/*` | 10 | normal, lento, saturación, error, desconexión, `--no-record`, cotas |
| `up/*` | 8 | presupuesto por escenario y contrato en JSONL |
| `timing/*` | 3 | `detect_end→intent`, sin I/O tras detectar, `--no-record` |
| `offline/*` | 2 | el analizador E00 lee el run asíncrono y su catálogo |
| `static/*` | 12 | sin I/O de imagen en semiauto, prioridades, cierre, cotas, dependencias |
| `unit/*` | 5 | ocurrencia, no bloqueo, prioridad de evento/imagen, cero trabajo |
| `regression/*` | 2 | E00 26/26 y E01 54/54 |

Detalle completo en
[`artifacts/e02/v02_report.json`](../artifacts/e02/v02_report.json).

### 4.5 Regresiones

- `python3 scripts/e00_verify.py`: `passed=true`, 26/26.
- `PYTHONPATH=src .venv/bin/python scripts/e01_verify.py`: `verdict=PASS`,
  54/54. No se modificó el contrato PTS/geometría de E01.
- El analizador E00 abre la traza asíncrona, respeta el orden monotónico y
  enlaza los JPEG escritos por el hilo de diagnóstico.

## 5. Reproducción

Requiere el venv del proyecto (NumPy, OpenCV y PyAV). No requiere tablet:

```bash
cd petit-e01
PYTHONPATH=src .venv/bin/python scripts/e02_verify.py --keep-trace
```

Salida esperada:

```
schema: petit.e02.v02.v1
verdict: PASS
checks: 48
failed: []
```

La traza normal queda en `artifacts/e02/v02_trace/` y el informe en
`artifacts/e02/v02_report.json`.

## 6. Limitaciones

- **No hay medición física.** No se conectó la tablet, no se ejecutó ADB, no se
  abrió scrcpy-server y no se jugó ninguna partida.
- La traza V02 es sintética: prueba contratos de orden, colas y fallos, no
  detectores ni ventanas del juego.
- El presupuesto de 25 ms es una guarda offline del host; no sustituye la
  medición de reacción en Android.
- El actuador de V02 es un espía; `hold_end()` retorna de inmediato. La latencia
  real de MaaTouch/ADB pertenece a E04 y a V03.
- El escritor sigue siendo un hilo del mismo proceso. No se evaluó un proceso
  separado; solo se haría si la contención de CPU/GIL afectara plazos medidos.
- Un cierre con `flush_timeout` puede abandonar imágenes; se declara en
  `diagnostic_incomplete_reasons` y nunca se cuenta como guardado.
- La compuerta física de E01 (smoke de captura 1024×640/12/900 kbps) sigue
  pendiente y **no se acredita** en E02.

## 7. Archivos de la entrega

| Archivo | Cambio |
| --- | --- |
| `src/petit/recording.py` | Nuevo grabador asíncrono, colas acotadas, prioridad, diario terminal, consola asíncrona. |
| `src/petit/semiauto.py` | `_save`, `_wait_bite`, `_reel`, `_release`, cierre y consola usan el grabador asíncrono; marcas `detect_end`/`scheduled_up`/`sent_up`. |
| `scripts/fish_semiauto.py` | `--no-record` documentado; resumen con estado de diagnóstico. |
| `scripts/e02_verify.py` | Verificador V02 offline (48 checks). |
| `docs/e02-diagnostico-asinc.md` | Este documento. |
| `artifacts/e02/v02_report.json` | Informe V02 completo. |
| `artifacts/e02/v02_trace/` | Traza normal (eventos, resumen y JPEG de 96×64). |

No se modificaron `src/petit/android_vision.py`, `src/petit/fishing.py`,
`src/petit/offline.py`, los detectores, los umbrales, `main` ni E03+.

## 8. Veredicto

**PASS offline (V02).** El procesamiento de diagnóstico, overlay, codificación
JPEG, disco y consola queda fuera del camino crítico; las colas están acotadas y
priorizadas; la saturación, lentitud, error y desconexión del escritor no
desplazan el UP programado y toda pérdida queda declarada. `--no-record`
elimina el trabajo de imagen. E00 sigue en 26/26 y E01 en 54/54.

**La compuerta física de E01 sigue pendiente.** E02 no inventa mediciones
físicas ni la cierra.
## 9. Addendum E03 — validación física complementaria

Durante E03 se ejecutó el A/B físico que este documento no cubría
(`scripts/e02_physical_ab.py`), en dos órdenes para separar el coste del
diagnóstico de la variabilidad del enlace:

- A (grabación): 107 frames, productor p90 ~0.10 ms, `enqueue→written` p90
  3.9–4.6 ms, cierre 9.8–14.7 ms.
- B (`--no-record`): 0 frames, sin directorio `frames/`, productor p90
  ~0.06 ms, cierre 1.1–1.2 ms.
- En ambos: el UP se envía antes del vaciado, el diagnóstico termina completo y
  no hay descartes ni errores de E/S.

El delta de huecos de consumo p90 (+147 ms en AB, +3 ms en BA) no es una
penalización consistente de la grabación: lo domina el enlace. Evidencia:
[`artifacts/e02/physical_ab/ab_report.json`](../artifacts/e02/physical_ab/ab_report.json)
e informe [`artifacts/e03/validation_report.md`](../artifacts/e03/validation_report.md).
El envío del UP no acredita su recepción en Android; esa medición es E04/V03.
