# P12.1 — Integridad temporal de la orientación y vigencia del handoff

**Estado:** PASS offline (verificación semántica y replay controlado). **No se
utilizó la tablet, ADB, scrcpy, el juego ni inyección táctil real.**

| Dato | Valor |
| --- | --- |
| SHA inicial obligatorio | `ed505efd08f231cd239da54606d0cb7c4528adb3` |
| SHA de implementación | `0fe9678412f11081d49ea872d622a98cd8a1638a` |
| Rama | `p14-1/apuntado-autonomo-anzuelo` |
| Verificador | [`scripts/p12_1_verify.py`](../scripts/p12_1_verify.py) |
| Informe | [`artifacts/p12/p12_1_verify_report.json`](../artifacts/p12/p12_1_verify_report.json) |
| Regresión P12 | [`scripts/p12_verify.py`](../scripts/p12_verify.py) — 28/28 |
| Tablet / juego | **no usados** |

## 1. Alcance

P12.1 corrige dos fallos concretos del controlador de orientación de P12 sin
rediseñarlo:

- **F01** — una observación nueva podía consumirse como respuesta a un arrastre
  aunque el gesto siguiera activo o su finalización fuera desconocida.
- **F02** — `P14Handoff` podía conservar visibilidad, centrado, estabilidad o
  alineación históricas y presentarlas como evidencia actual.

No se añaden gestos nuevos, no se cambia el estimador de movimiento y no se
modifica la política de orientación.

## 2. F01 — ciclo de vida de la acción y acreditación temporal

### 2.1 Estados separados

[`src/petit/orientation/types.py`](../src/petit/orientation/types.py) incorpora
`ActionTimeline` con fases explícitas:

```
PROPOSED → SENT → ACCEPTED → STARTED → FINISHED
                    └→ REJECTED / EXPIRED / BUSY
                    └→ CANCELLED / FAILED
```

`OrientationController` mantiene además:

- `_proposed_command` (propuesta, no acción);
- `_pending` (comando enviado);
- `_timeline` (fases y tiempos);
- `_pre_action_seq` / `_pre_action_observation_mono` (frontera anterior al
  gesto);
- `_response_admissions` (diagnóstico de cada rechazo).

`note_action_sent` ya no equivale a "acción terminada". `note_action_accepted`,
`note_action_started`, `note_action_finished` y `note_action_result` permiten al
integrador declarar exactamente qué ocurrió. Una aceptación del backend no
inicia ni termina el gesto.

### 2.2 Regla de consumo

Un cuadro solo puede evaluarse como respuesta si:

1. el gesto tiene `finish_known=True` y un `finished_mono` finito;
2. `now >= finished_mono`;
3. el cuadro pertenece a la misma sesión/geometría/época;
4. conserva el mismo `target_id`;
5. es posterior a la petición (`frame.seq > command.frame_seq`) y a la última
   observación anterior al gesto;
6. no es duplicado ni anterior;
7. su **instante de captura** es posterior al final del gesto.

La condición 7 es la corrección central. `decode_mono` es el instante en que
libavcodec devolvió la imagen, no el instante de captura. Por eso
[`FrameIdentity`](../src/petit/perception/types.py) admite ahora:

| Campo | Uso |
| --- | --- |
| `capture_mono` | instante de captura verificado en el mismo dominio monotónico |
| `capture_time_source` | `verified`, `capture_clock`, `replay_clock`, `simulation_clock` o `unknown` |
| `max_capture_to_decode_s` | cota superior medida de `decode_mono - capture_mono` |
| `recv_mono` | instante de recepción, cuando el capturador lo publica |

El controlador acepta **una** de estas pruebas:

- captura verificada posterior a `finished_mono` (con margen mínimo); o
- cota medida `decode_mono - max_capture_to_decode_s > finished_mono`.

Si no existe ninguna, devuelve `WAIT_OBSERVATION` con
`capture_time_unverified` y **no** consume el cuadro, **no** limpia el pendiente
y **no** aprende ganancia. `require_capture_evidence` está activo por defecto.
La opción `capture_to_decode_bound_s` permite declarar una cota medida; no se
inventa un valor.

### 2.3 Rechazos explícitos

| Motivo | Significado |
| --- | --- |
| `gesture_finish_unknown` | el gesto puede seguir activo o no se conoce su final |
| `gesture_still_active` | `now < finished_mono` |
| `captured_during_or_before_action` | captura anterior o simultánea al final |
| `possible_capture_during_action` | la cota no permite separar captura y gesto |
| `capture_time_unverified` | solo hay `decode_mono`; no se asume captura |
| `decode_before_finish_margin` | el decode no está suficientemente separado |
| `frame_not_after_action_request` | cuadro anterior a la petición |
| `frame_not_newer_than_pre_action` | cuadro no posterior a la observación previa |
| `target_changed_during_action` / `identity_changed_during_action` | la respuesta no es del mismo objetivo/identidad |
| `frame_time_unverified` | procedencia temporal no acreditada |

Ningún rechazo limpia el pendiente ni incrementa la ganancia. El timeout se
mide desde la finalización cuando se conoce; si no, desde la última fase
observada, y termina en `ABSTAINED` con `gesture_finish_unknown` o
`observation_timeout`.

### 2.4 STOP/FAULT y acciones tardías

`stop()`, `fault()` y `abstain()` marcan el timeline como `CANCELLED` sin
inventar un final. Un cuadro posterior no puede consumir la acción, aunque el
backend entregue un ACK o un resultado tardío.

## 3. F02 — vigencia de `P14Handoff`

### 3.1 Construcción

`OrientationController.handoff(now_mono)` recalcula, no copia:

- `fish_visible` solo si el objetivo sigue `SELECTED` + `CONFIRMED`, la
  identidad coincide, el cuadro no está vencido y `PerceptionResult.actionable_at`
  lo acepta en `now`;
- `visually_centered` solo si la alineación fue producida por **ese** cuadro y
  sigue vigente;
- `alignment` solo si es actual; la evidencia histórica se expone aparte en
  `historical_alignment`;
- `stability` es `stable` solo con alineación actual; si no, `unknown`/`unstable`;
- `available` exige objetivo actual, estado orientable, ausencia de gesto de
  orientación en vuelo e identidad vigente; la alineación se expone aparte y
  solo cuenta si es actual (`can_enable_aiming`);
- `available_until_mono`, `identity_key`, sesión, geometría, época, edad de la
  observación y vigencia del objetivo son explícitos.

### 3.2 Consumo

`P14Handoff.available_at(now)` y `P14Handoff.consume(now)` reevalúan:

- STOP, FAULT, ABSTAINED, RECOVERING, WAITING_TARGET;
- identidad, sesión, geometría y época;
- objetivo actual, caducidad y edad máxima;
- caducidad del handoff y de la alineación.

`consume()` devuelve una copia con los campos habilitantes limpiados cuando la
evidencia ya no es actual. Un estado histórico `ALIGNED` no puede habilitar el
apuntado.

### 3.3 Casos cubiertos

La verificación P12.1 comprueba, entre otros:

- propuesta ≠ acción;
- aceptación sin final no consume;
- decode posterior sin captura verificada no consume;
- captura durante el gesto no consume;
- captura acreditada sí consume y aprende ganancia;
- cota medida captura→decode se acepta;
- duplicados, cuadros viejos y fuera de orden no consumen;
- timeout sin final se abstiene;
- STOP impide el consumo tardío;
- handoff actual, caducado, con identidad/geometría/época cambiada, STOP/FAULT,
  pérdida de objetivo y reset se comportan como se describe.

## 4. Compatibilidad y regresión

- La máquina de estados y la política de P12 no se rediseñan.
- El replay `controlled` aporta `capture_mono` sintético etiquetado como
  `simulation_clock`; el replay `recorded` deja la captura desconocida y por
  tanto se abstiene (no finge convergencia).
- La verificación P12 original sigue pasando 28/28 tras aportar evidencia de
  captura explícita en su planta virtual.
- Resultados del replay controlado: 80 cuadros, 4 acciones, estado final
  `ALIGNED`; replay sin respuesta: abstención por `observation_timeout`.

## 5. Límites

- No hay una captura real con reloj de captura verificado en este repositorio.
  En vivo, el integrador debe aportar `capture_mono` o una cota medida; si no,
  P12.1 se abstiene deliberadamente.
- El margen `min_post_action_evidence_s` es provisional; no sustituye a una
  medida de latencia captura→decode.
- La verificación es semántica y de replay controlado; no demuestra el
  comportamiento del juego.

## 6. Reproducir

```bash
PYTHONPATH=src .venv/bin/python scripts/p12_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p12_verify.py
PYTHONPATH=src .venv/bin/python scripts/p12_replay.py \
  --source /ruta/a/manual2 \
  --detections artifacts/p11/replay_manual2/detections_cache.json \
  --out artifacts/p12/controlled_manual2 --mode controlled \
  --max-frames 80 --initial-offset -0.15 0.10 --annotate-every 10
```
