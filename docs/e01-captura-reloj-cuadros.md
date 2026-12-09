# E01 — Captura y reloj de cuadros

**Estado:** PASS offline (V01). **No se tocó la tablet, ADB, scrcpy-server ni el
juego.** La compuerta física queda preparada y pendiente de autorización.

| Dato | Valor |
| --- | --- |
| SHA inicial (E00 aprobada) | `3e617d62c2830d67d54bcc033f7ddc21236a3b14` |
| Rama | `e01/captura-reloj-cuadros` |
| SHA de implementación | `685b402951519dabe2de074bbed22f5f264ad703` |
| Auditoría documental | `def4c13f5f8551c430d52141e9ed4977284ebffe` |
| Verificador V01 | [`scripts/e01_verify.py`](../scripts/e01_verify.py) |
| Informe V01 | [`artifacts/e01/v01_report.json`](../artifacts/e01/v01_report.json) |
| Smoke físico preparado | [`scripts/e01_smoke_capture.py`](../scripts/e01_smoke_capture.py) |

El SHA final de la rama se publica en la entrega y en el PR; un commit no puede
contener su propio hash.

## 1. Alcance y auditoría del camino anterior

E01 estabiliza **identidad PTS→cuadro y geometría**. No modifica detectores,
umbrales ni la política de recobrado, y no implementa E02 ni fases posteriores.

Hallazgos del camino E00 que se corrigen:

| ID | Hallazgo | Corrección E01 |
| --- | --- | --- |
| F03 | `FrameGrabber.note_pts()` guardaba el último PTS visto antes de enviar el paquete a FFmpeg; el hilo de `rawvideo` asignaba ese valor a cualquier imagen que terminara de leer. No había prueba de identidad PTS→imagen. | Se elimina el subproceso FFmpeg y el slot `_last_pts_seen`. PyAV recibe un `AVPacket` con `pts` original, `dts=pts` y `time_base=1/1_000_000`; el cuadro solo publica `pts_us` si `frame.pts` coincide exactamente con el PTS de un paquete pendiente único. |
| F03 | `_arrived_at` era reloj de pared y `FramePacket.mono` lo devolvía como si fuera monotónico. | `recv_mono`, `decode_mono`, `publish_mono`, `consume_mono` son `time.monotonic()`. El reloj de pared no se usa en intervalos ni deadlines. |
| F03 | `e2e_latency_s()` restaba una única lectura de `/proc/uptime` a un PTS crudo, mezclando relojes Android/VPS. | Devuelve `None` con estado `clock_domain_unverified`. La edad se expresa solo como intervalos monotónicos relativos. |
| F08 | El HELLO de resize actualizaba `ScrcpyClient.info`, pero `FrameGrabber` conservaba el tamaño de arranque. | El resize invalida la generación de geometría, borra el último cuadro, bloquea acciones y reconstruye el decodificador; la nueva geometría solo se habilita con el primer cuadro nuevo verificado. |
| F08 | `kill_stale_servers()` ejecutaba un `pkill -f com.genymobile.scrcpy.Server` global en la tablet. | Limpieza acotada por `scid` aleatorio: `pgrep` con patrón de sesión, verificación de `/proc/<pid>/cmdline` y `kill -TERM` solo a ese PID. Jar de dispositivo por sesión. Sin `pkill`. |

El handshake, el códec H.264, el servidor 5.0.1 y el socket de control se
conservan. No se reescribieron los detectores ni la lógica de pesca.

## 2. Contraste con scrcpy 5.0.1

Se revisó el tag oficial `v5.0.1` y se fijaron las constantes en
[`src/petit/protocol.py`](../src/petit/protocol.py):

| Elemento | Valor oficial | Uso E01 |
| --- | --- | --- |
| Cabecera de vídeo | 12 bytes | [`parse_video_header()`](../src/petit/protocol.py) |
| Sesión/resize | bit 63; ancho en `header[4:8]`, alto en `header[8:12]`; `client_resized` en `header[3]&1` | Reconstrucción de geometría |
| Config SPS/PPS | bit 62; sin PTS | Se guarda y se antepone una vez al siguiente paquete multimedia, igual que `packet_merger.c` |
| Keyframe | bit 61 | Contador y flag de `AVPacket` |
| PTS | bits 0..60, microsegundos | `AVPacket.pts`, `FramePacket.pts_us` |
| `dts` | igual a `pts` | Igual que `demuxer.c` |
| Time base | `1/1_000_000` | Explícito en cada `AVPacket` |

Referencias: [demuxer.c](https://github.com/Genymobile/scrcpy/blob/v5.0.1/app/src/demuxer.c),
[Streamer.java](https://github.com/Genymobile/scrcpy/blob/v5.0.1/server/src/main/java/com/genymobile/scrcpy/device/Streamer.java),
[packet_merger.c](https://github.com/Genymobile/scrcpy/blob/v5.0.1/app/src/packet_merger.c),
[decoder.c](https://github.com/Genymobile/scrcpy/blob/v5.0.1/app/src/decoder.c) y
[recorder.c](https://github.com/Genymobile/scrcpy/blob/v5.0.1/app/src/recorder.c).

Decisiones verificadas en V01:

- Un PTS `0` es válido; el código anterior lo trataba como desconocido.
- Un paquete de config no produce cuadro ni recibe PTS.
- El paquete de config se antepone al siguiente paquete multimedia una sola vez.
- `dts=pts` no impide el reordenamiento de B-frames: libavcodec devuelve los
  cuadros en orden de presentación con el PTS exacto del paquete.
- Un PTS ausente, no mapeado o duplicado se declara `missing`, `unmapped` o
  `ambiguous`; nunca se rellena con el PTS de otro paquete.

## 3. Implementación PyAV

[`src/petit/video.py`](../src/petit/video.py) contiene `H264Decoder`,
`FrameGrabber`, `FrameMetrics`, `SessionEpoch` y el contrato `FramePacket`.

Flujo:

1. `ScrcpyClient._net_loop()` lee la cabecera, el payload completo y toma
   `recv_mono = time.monotonic()` justo después del último byte.
2. `FrameGrabber.feed()` encola el paquete completo con su PTS original. La cola
   es una backpressure deliberada: no se descartan paquetes multimedia, porque
   perder una referencia H.264 corrompería los cuadros siguientes.
3. El hilo decodificador crea `AVPacket(data)`, fija `pts`, `dts`, `time_base`,
   `is_keyframe`, y llama a `CodecContext.decode()`. Se activa `low_delay`, como
   el cliente oficial.
4. `frame.pts` se reescala de forma **entera exacta** a microsegundos. Si el
   valor no es un entero de microsegundo, se declara desconocido; no se redondea
   para “parecer” un PTS.
5. Se busca el PTS en los paquetes pendientes. Solo una coincidencia única
   produce `pts_identity="verified"`. Duplicados → `ambiguous`; sin paquete →
   `unmapped`; sin PTS → `missing`.
6. El cuadro se publica en un slot latest-only. El decodificador conserva sus
   referencias; el consumidor solo ve el cuadro más reciente.

`av` es importable de forma perezosa: E00 y `--analyze` siguen funcionando sin
PyAV ni NumPy en el Python del sistema. El modo live requiere el venv con
`av==19.0.2` (el wheel incluye su propio FFmpeg; no se usa el `ffmpeg` del
sistema).

## 4. Contrato de fotograma

Cada `FramePacket` es inmutable y contiene:

| Campo | Significado | Desconocido |
| --- | --- | --- |
| `seq` | Secuencia monotónica de publicación, por sesión | — |
| `session_id` | UUID de la sesión de captura | — |
| `geometry_id` / `geometry_generation` | Identidad y generación de geometría | — |
| `epoch_id` / `session_epoch` | Época temporal de la sesión | — |
| `pts_us` | PTS original de MediaCodec (µs) | `None` si no verificable |
| `pts_time_base` | `(1, 1000000)` | — |
| `pts_source` | `scrcpy_mediacodec` | — |
| `pts_identity` | `verified`, `missing`, `ambiguous`, `unmapped` | valor explícito |
| `decoder_pts_us` | PTS que devolvió el decodificador | `None` |
| `pts_rel_us` | PTS relativo al primer paquete de la época | `None` |
| `recv_mono` | Monotónico VPS al recibir el payload completo | `None` |
| `decode_mono` | Monotónico VPS al salir el cuadro del decodificador | — |
| `publish_mono` | Monotónico VPS al publicarlo | — |
| `consume_mono` | Monotónico VPS de esta lectura | `None` antes de consumir |
| `width` / `height` | Resolución real del cuadro decodificado | — |
| `time_valid` | PTS verificado y sin ambigüedad | `False` |
| `geometry_valid` | Geometría vigente y coincidente | `False` |
| `actionable` | Puede autorizar una acción | `False` |
| `invalid_reason` | Motivo explícito | `None` si válido |
| `stream_state` | Estado del stream al publicar | — |

`recv_to_decode_s = decode_mono - recv_mono` y
`age_since_decode_mono = consume_mono - decode_mono` son las únicas edades
relativas que el consumidor debe usar. No hay edad absoluta: no se conoce el
origen del reloj de MediaCodec contra el VPS.

Cada nueva sesión crea un `session_id` nuevo y una `SessionEpoch` nueva; el
primer PTS de la sesión es el origen de `pts_rel_us`. Al reiniciar un
`ScrcpyClient` se genera otra sesión; no se reutilizan identidades.

## 5. Frescura y seguridad

| Situación | Comportamiento | Verificación V01 |
| --- | --- | --- |
| EOF de socket | `FrameGrabber.mark_eof` / `_invalidate_stream`: borra el último cuadro, estado `eof`, `is_ready=False` | `grabber/eof_invalidates` |
| Pérdida de stream | Estado `lost`, cuadro borrado, acciones bloqueadas | `grabber/stream_loss_invalidates` |
| Error de formato/decoder | Estado `format_error`, cuadro borrado, publicación detenida | `grabber/format_error_invalidates` |
| Resize | Incrementa generación, borra cuadro, estado `reconfiguring`, reconstruye decodificador; habilita solo con el primer cuadro del nuevo tamaño | `grabber/resize_*` |
| Tamaño decodificado ≠ sesión | `format_error`; no se publica el cuadro | `grabber/format_error_invalidates` |
| PTS desconocido/ambiguo | Cuadro visible para diagnóstico, `time_valid=False`, `actionable_frame()` lo rechaza | `decoder/missing_pts_declared`, `decoder/duplicate_pts_ambiguous` |
| Geometría/sesión vencida | `CaptureUnavailable` antes de cualquier DOWN | `grabber/resize_blocks_actions`, `grabber/eof_blocks_actions` |

Las acciones táctiles capturan una geometría al iniciar el gesto. Un DOWN y su
UP usan las mismas dimensiones; si hay resize durante el hold, el UP libera el
contacto con la geometría que lo creó y las acciones siguientes quedan
bloqueadas. `hold_end()` intenta liberar incluso si el stream ya no es válido.

Limpieza:

- `scid` aleatorio por cliente; el nombre del socket abstracto, el jar remoto y
  el patrón de `pgrep` lo incluyen.
- `pgrep -f '[a]pp_process.*com.genymobile.scrcpy.Server.*scid=<scid>'` evita
  que `pgrep` se encuentre a sí mismo.
- Se lee `/proc/<pid>/cmdline` y se comprueba `scid=<scid>` antes de
  `kill -TERM`.
- `close()` elimina solo el `adb forward` de la sesión y el jar de la sesión.
- No existe ninguna ruta de `pkill` ni terminación por nombre de proceso.

## 6. Instrumentación

`FrameMetrics` (captura) y `LatencyTracker` (semiauto) separan:

| Métrica | Reloj | Uso |
| --- | --- | --- |
| `recv_gaps_ms` | Monotónico VPS | Intervalos de recepción de payloads |
| `decode_gaps_ms` | Monotónico VPS | Intervalos de salida del decodificador |
| `consume_gaps_ms` | Monotónico VPS | Intervalos de lectura del consumidor |
| `pts_gaps_ms` | PTS Android (relativo) | Huecos de contenido; no periodos de pared |
| `recv_to_decode_ms` | Monotónico VPS | Cola de decodificación |
| `decode_to_consume_ms` | Monotónico VPS | Edad relativa al consumir |
| `stream_gaps` | Monotónico VPS | Huecos de recepción > 500 ms |
| `pts_identity` | Conteo | `verified`/`missing`/`ambiguous`/`unmapped` |
| `pts_resolution_us` | PTS | Cuantización de 1 µs |
| `temporal_uncertainty` | Texto | Declara si la edad relativa es desconocida |

`scripts/bench_capture.py`, `scripts/probe_capture.py` y
`scripts/measure_latency.py` usan `FramePacket` y `time.monotonic()`. Ya no
publican una “latencia e2e” absoluta; publican segmentos
`send→recv`, `recv→decode`, `decode→consume`, PTS e identidad.

## 7. Evidencia V01

Fixtures H.264 offline en [`tests/fixtures/v01/`](../tests/fixtures/v01):

| Fixture | Paquetes | Cuadros | Bytes stream | Config | Keyframes | Reordenado |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `bframes_64x48` | 10 | 10 | 1792 | 37 B (SPS+PPS) | 2 | sí |
| `bframes_80x60` | 6 | 6 | 1682 | 38 B (SPS+PPS) | 2 | sí |

Los fixtures se generan con `libx264` (High, `bf=2`, GOP 5/3, colores distintos
por cuadro) y un índice con PTS de decodificación, flags y PTS/color esperados
de presentación. El primer keyframe lleva SPS/PPS separados como paquete de
config para probar el merge real. Generador reproducible:
[`scripts/e01_make_fixtures.py`](../scripts/e01_make_fixtures.py). Los SHA-256
están en el informe.

Resultado de `PYTHONPATH=src .venv/bin/python scripts/e01_verify.py`:

```
schema: petit.e01.v01.v1
verdict: PASS
checks: 54
failed: []
```

Métricas principales:

| Métrica | Valor |
| --- | --- |
| PTS verificados | 10/10 (64×48) |
| Orden de presentación | `0,100,...,900 ms` exacto |
| Orden de alimentación | `0,200,100,300,400,500,700,600,900,800 ms` |
| Cuadros antes de flush | 8 (retardo B-frame 2) |
| Cuadros tras flush | 2 |
| Primer cuadro emitido | tras alimentar el paquete índice 2 |
| Reordenamiento instrumentado | 3 eventos |
| Config merge | 1 paquete |
| Delta máximo de color PTS↔píxel | 0 |
| Resize | `g0` → `g1`; 64×48 → 80×60; seq 8 → 12 |
| PTS duplicado | `ambiguous`, `pts_us=None` |
| PTS ausente | `missing`, `time_valid=False` |
| Reloj de pared alterado +86400 s | metadatos monotónicos sin cambio |
| E00 | 26/26 checks, `passed=true` |

Categorías de las 54 comprobaciones: protocolo (12), decodificador/PTS (16),
contrato y seguridad de `FrameGrabber` (17), bucle de red de `ScrcpyClient` (3),
limpieza por sesión (4), regresión E00 (1) y fixtures (1).

El informe completo, con cada check y sus detalles, está en
[`artifacts/e01/v01_report.json`](../artifacts/e01/v01_report.json).

## 8. Limitaciones

- **No hay medición física.** No se conectó la tablet, no se ejecutó ADB, no se
  abrió scrcpy-server y no se probó el perfil 1024×640/12/900 kbps. El veredicto
  es PASS **offline**; el smoke físico está preparado y pendiente.
- No se mide edad absoluta. El PTS es un reloj Android sin sincronización
  verificada con el VPS; solo se usa de forma relativa dentro de una época.
- Los fixtures prueban B-frames y reordenamiento; la captura real de pantalla
  puede no emitir B-frames. E01 no depende de que existan: si no existen, el
  orden coincide y la identidad se verifica igual.
- El decodificador es software (libavcodec de PyAV). No se evaluó decodificación
  por hardware ni su efecto en latencia.
- La cola de entrada puede aplicar backpressure al socket si el decodificador se
  atrasa. Es deliberado para no romper referencias H.264; el efecto bajo carga no
  se midió.
- Un error de formato o un resize que no pueda reconstruirse deja el stream en
  estado seguro; no hay reconexión automática (eso pertenece a E02+).
- Los cuadros con PTS desconocido se publican para diagnóstico visual, pero no
  autorizan toques.
- No se modificaron detectores, umbrales ni política de recobrado. Los scripts
  antiguos que llamen a `tap()` durante una geometría vencida recibirán
  `CaptureUnavailable`; es la parada segura buscada, no una regresión silenciosa.

## 9. Smoke test físico pendiente

**No ejecutar mientras el usuario esté jugando.** Requiere autorización expresa
y coordinación. El script solo lee vídeo; no toca, no desliza y no cambia la
política de pesca.

Precondiciones:

- Tablet desbloqueada, `adb devices -l` muestra el dispositivo.
- `scrcpy-server` 5.0.1 en `~/tools/scrcpy-linux-x86_64-v5.0.1/scrcpy-server`.
- Venv con `pip install -r requirements.txt` (incluye `av==19.0.2`).
- Ninguna otra sesión de scrcpy del mismo usuario en curso.
- Operador presente; no hay partida activa.

Comando breve (12 s, sin entrada):

```bash
PYTHONPATH=src .venv/bin/python scripts/e01_smoke_capture.py \
  --authorized --seconds 12 --size 1024 --fps 12 --bitrate 900000 \
  --out artifacts/e01/smoke
```

Debe comprobarse en `artifacts/e01/smoke/smoke_report.json`:

| Comprobación | Criterio |
| --- | --- |
| `video` | H.264, resolución solicitada (p. ej. 1024×640) |
| `frames_observed` | ≥ 3 |
| `capture_ready` | `true` |
| `stream_live_at_end` | `true` |
| `pts_all_verified` | `verified == total`, sin `missing/ambiguous/unmapped` |
| `config_packet_seen` / `keyframe_seen` | ≥ 1 cada uno |
| `geometry_matches_stream` | geometría = tamaño negociado |
| Intervals | `recv_to_decode_ms` y `decode_to_consume_ms` finitos; sin edad absoluta |
| Limpieza | al terminar, `adb shell pgrep -af 'scid=<scid>'` no muestra el servidor propio; no se mató otro scid |

Prueba de resize (opcional, en app neutra, nunca durante una partida): rotar o
cambiar la ventana; el siguiente `e01_smoke_capture.py` debe mostrar
`resizes>=1`, `geometry_generation` incrementado y ningún cuadro de la geometría
anterior. Si se intenta una acción durante `reconfiguring`, debe lanzar
`CaptureUnavailable`.

Prueba de EOF: cerrar el script o matar solo el servidor de su `scid`; el
cliente debe pasar a `eof/lost`, `latest_frame()` debe ser `None` y no debe
quedar un contacto activo (el smoke no crea contactos).

## 10. Archivos de la entrega

| Archivo | Cambio |
| --- | --- |
| `src/petit/protocol.py` | Nuevo parser de framing/flags scrcpy 5.0.1, PTS y config. |
| `src/petit/video.py` | Nuevo `H264Decoder` PyAV, contrato `FramePacket`, `FrameGrabber`, métricas, época y puerta de geometría. |
| `src/petit/scrcpy.py` | Decodificación PyAV, resize seguro, invalidación, limpieza por `scid`, sin `pkill`, sin reloj de pared para intervalos. |
| `src/petit/semiauto.py` | `FramePacket` importado del contrato; `LatencyTracker` separado por relojes; parada segura ante `CaptureUnavailable`. |
| `scripts/bench_capture.py`, `scripts/probe_capture.py`, `scripts/measure_latency.py` | Métricas separadas recv/decode/consume/PTS; sin e2e absoluto. |
| `scripts/e01_verify.py` | Verificador V01 offline (51 checks). |
| `scripts/e01_make_fixtures.py` | Generador reproducible de fixtures. |
| `scripts/e01_smoke_capture.py` | Smoke físico read-only, requiere `--authorized`. |
| `tests/fixtures/v01/*` | H.264, config SPS/PPS, índices y hashes. |
| `artifacts/e01/v01_report.json` | Evidencia V01 completa. |
| `requirements.txt` | `av==19.0.2`. |
| `README.md` | Enlace y comandos E01. |

## 11. Veredicto

**PASS offline (V01).** La asociación PTS→cuadro queda verificada con PTS
originales, incluyendo reordenamiento, config SPS/PPS, keyframes, retardo de
decodificador, EOF, pérdida, error de formato, resize, PTS desconocido/duplicado
y cambio de reloj de pared. E00 sigue pasando 26/26.

**No se acredita ninguna medición física.** El smoke test del apartado 9 es la
compuerta pendiente; no se ejecutó.

## 12. Addendum E03 — compuerta física ejecutada

Durante E03 se ejecutó la compuerta física que este documento dejaba pendiente,
con autorización del operador y la tablet SM-X810 por ADB/Tailscale:

- `scripts/e01_smoke_capture.py --authorized`: perfil 1024×640/12/900k, 93
  frames vistos, 113 decodificados, PTS verificado 113/113, keyframe y config
  presentes.
- `scripts/e01_physical_guard.py --authorized`: frame vencido bloqueado, EOF
  invalida el último cuadro, recuperación con sesión nueva y limpieza acotada al
  `scid` propio.

Evidencia: [`artifacts/e01/smoke/`](../artifacts/e01/smoke/),
[`artifacts/e01/physical_guard/`](../artifacts/e01/physical_guard/) e informe
[`artifacts/e03/validation_report.md`](../artifacts/e03/validation_report.md).
Las cifras son del reloj monotónico del host y de PTS relativos; no se presentan
como latencia efectiva de Android. El veredicto offline V01 (54/54) no cambia.
