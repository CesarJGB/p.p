# P11.1 — Integridad temporal de observaciones e inferencias

**Estado:** PASS offline (12/12 comprobaciones específicas; 21/21 de regresión
P11). No se usó la tablet, ADB, scrcpy ni Petit Planet.

| Dato | Valor |
| --- | --- |
| SHA inicial obligatorio | `7bc8364164ef6b2ec4f7525cbfb9887b8cbdfb00` |
| Rama | `p12/orientacion-autonoma-camara` |
| Tracker | [`src/petit/perception/tracker.py`](../src/petit/perception/tracker.py) |
| Pipeline | [`src/petit/perception/pipeline.py`](../src/petit/perception/pipeline.py) |
| Contrato | [`src/petit/perception/types.py`](../src/petit/perception/types.py) |
| Verificador | [`scripts/p11_1_verify.py`](../scripts/p11_1_verify.py) |
| Evidencia | [`artifacts/p11/p11_1_verify_report.json`](../artifacts/p11/p11_1_verify_report.json) |

## 1. F01 — antigüedad incorrecta de las observaciones

### 1.1 Defecto

`FishTracker.update` recibía `now_mono` (instante de **procesamiento**) y lo
usaba para:

- `last_seen_mono` de cada track (`_update_track`);
- el `dt` de la velocidad;
- la edad de una observación perdida y su caducidad.

Si un cuadro con PTS `t=1000.1` se procesaba a `t=1000.9`, el track quedaba
fechado a `1000.9`. La observación “rejuvenecía” 0,8 s y la velocidad se dividía
por un intervalo de procesamiento, no de observación.

### 1.2 Corrección

Ahora hay dos relojes explícitos:

| Reloj | Fuente | Uso |
| --- | --- | --- |
| Observación | `FrameIdentity.decode_mono`, con procedencia `pts_verified` o `replay_clock` | `last_seen_mono`, `dt` de velocidad, asociación, misses, caducidad, `valid_until_mono` |
| Procesamiento | `now_mono` / reloj monotónico del host | antigüedad actual (`observation_age_s`), incertidumbre, presupuesto de decisión |

Cambios concretos:

1. `_new_track` recibe `observed_mono` y fecha `first_seen`, `last_seen` y
   `last_hit` con él ([`tracker.py:222`](../src/petit/perception/tracker.py#L222)).
2. `_associate` calcula la puerta con `observed_now - track.last_seen_mono`
   ([`tracker.py:277`](../src/petit/perception/tracker.py#L277)).
3. `_update_track` calcula `dt = observed_mono - last_seen_mono`; solo actualiza
   velocidad si `dt >= min_motion_dt_s` y el timestamp es coherente
   ([`tracker.py:336`](../src/petit/perception/tracker.py#L336)).
4. `snapshot(now_mono)` calcula `age = now - last_seen` y la incertidumbre con
   esa edad real, no con la cadencia de procesamiento.
5. `TrackSnapshot.velocity_comparable` indica si la velocidad de esa observación
   es confiable; `extra.velocity_dt_s` conserva el intervalo usado.
6. `valid_until_mono` del `AimTarget` sigue siendo
   `last_seen + max_observation_age_s`, es decir, depende de la observación.

### 1.3 Tratamiento conservador de timestamps

- Un `Detection.observed_mono` no finito, `<= 0`, o que difiere del instante del
  cuadro en más de `1e-3 s` **no se aplica**: se cuenta en
  `timestamp_anomalies` y no avanza `hits`, `misses` ni velocidad.
- Un `dt <= 0` dentro de un track no rebobina `last_seen`; la observación se
  rechaza y se registra la anomalía.
- Un cuadro con `tracking_time_allowed == False` (PTS desconocido o
  procedencia no acreditada) devuelve `FrameStatus.INVALID_TIME` y no toca el
  tracker.
- No se convierte `decode_mono` en “tiempo de captura física”: se documenta como
  el reloj de observación acreditado por E01/E03. Si en el futuro se dispone de
  un tiempo de captura separado y verificado, `Detection.observed_mono` es el
  campo previsto; la igualdad estricta actual es una salvaguarda, no una
  afirmación de que decodificación = captura.

## 2. F02 — caducidad durante la inferencia

### 2.1 Defecto

El pipeline comprobaba `identity.age_s(now)` **antes** de inferir y reutilizaba
ese mismo `now` para decidir `actionable`. Una inferencia lenta (ONNX, cola,
carga) podía publicar como accionable un cuadro que ya había vencido.

### 2.2 Corrección

`FishPerception.process` reevalúa el tiempo en tres puntos
([`pipeline.py:74`](../src/petit/perception/pipeline.py#L74)):

1. `now` antes de inferir (compuerta inicial);
2. `now_detected` al terminar la inferencia, usado para las edades de los
   snapshots del tracker;
3. `now_selected` después del selector y `now_final` antes de publicar.

Antes de publicar:

- Si `age(now_final) > max_frame_age_s`, el resultado pasa a
  `FrameStatus.STALE`, `actionable=False` y el objetivo se degrada a `HELD` con
  `extra.post_inference_status/reason/age_s`. El objetivo no se borra: queda
  como resultado **histórico/diagnóstico**.
- Si se configuró `identity_provider`, se vuelve a leer la autoridad de
  sesión/geometría/época. Un cambio o una autoridad no verificable produce
  `FrameStatus.IDENTITY_CHANGED`, `actionable=False` y `valid_until_mono` igual
  al instante de publicación (nunca se extiende la vigencia).
- `actionable` exige además `target.valid_until_mono >= now_final`, estado
  `SELECTED`, track `CONFIRMED` y edad de observación dentro del presupuesto.
- `PerceptionResult.actionable_at(now, session_id, geometry_id, epoch_id,
  max_age_s)` permite al consumidor (P12) repetir la comprobación en el momento
  de uso ([`types.py:653`](../src/petit/perception/types.py#L653)).
- `PerceptionResult.freshness` expone la edad del cuadro y del objetivo para
  diagnóstico ([`types.py:630`](../src/petit/perception/types.py#L630)).

La distinción offline/accionable se conserva: `config.live=False` sigue
produciendo `live=False, actionable=False`; la promoción para la simulación P12
es explícita y vive en el replay, no en P11.

### 2.3 Frontera temporal

- Solo un cuadro con `result_status == OK` llama a `_remember`. Un cuadro
  `STALE`, `DUPLICATE`, `OUT_OF_ORDER`, `INVALID_TIME` o con error de detector
  **no** avanza `_last_frame_id`, `_last_seq` ni `_last_decode_mono`.
- `_finish_no_inference` ya no recuerda el cuadro descartado
  ([`pipeline.py:276`](../src/petit/perception/pipeline.py#L276)).
- Esto evita que un cuadro viejo haga retroceder la frontera y que una
  identidad anterior se reintroduzca como si fuera nueva. Repetir un cuadro
  descartado vuelve a dar `STALE`, no `DUPLICATE` contra una frontera falsa.

### 2.4 Reloj de simulación

Cuando el llamador pasa `now_mono` (replay o fixture), las fases avanzan solo
con el tiempo real de proceso (`perf_counter`) desde ese instante. Así una
inferencia simulada lenta caduca de verdad, sin que el reloj del host se cuele
en la línea temporal del replay.

## 3. Qué no se cambió

- No se sustituyó `fish_det.onnx` ni el preproceso/postproceso.
- No se modificó el algoritmo de asociación (puerta, IoU, clase), el selector
  ni sus pesos.
- No se rediseñó P11; los cambios son de procedencia temporal y de compuertas.
- El backend A de E04 sigue sin habilitarse para autonomía.

## 4. Verificación

`scripts/p11_1_verify.py` (fixtures sintéticos, sin modelo):

| Comprobación | Resultado |
| --- | --- |
| `f01_last_seen_is_observation_time` | PASS |
| `f01_age_uses_current_instant` | PASS |
| `f01_velocity_uses_observation_dt` | PASS |
| `f01_valid_until_is_observation_based` | PASS |
| `f01_old_observation_is_stale_even_if_processed_now` | PASS |
| `f01_future_observation_time_is_rejected` | PASS |
| `f01_unknown_timestamp_is_not_tracked` | PASS |
| `f02_slow_inference_is_stale_after_inference` (1,15 s de inferencia simulada) | PASS |
| `f02_slow_inference_target_is_not_actionable` | PASS |
| `f02_stale_frame_does_not_advance_frontier` | PASS |
| `f02_identity_change_during_inference_blocks_action` | PASS |
| `f02_actionable_at_consumption` | PASS |

Regresión P11: `scripts/p11_verify.py` → **21/21 PASS**. Replay P11 con caché:
40 cuadros, 39 seleccionados; con latencia simulada de 1,5 s: 20/20 `stale`, 0
seleccionados.

## 5. Limitaciones

- No hay un tiempo de captura física independiente del PTS en todos los
  cuadros; `decode_mono` es el reloj acreditado por E01, no una medición de
  cuándo se renderizó el píxel en el juego.
- Un `Detection.observed_mono` distinto del instante del cuadro se rechaza por
  diseño; si una fase posterior introduce detecciones con su propio reloj,
  deberá declarar esa procedencia y ajustar la tolerancia con evidencia.
- La comprobación post-inferencia añade una lectura de reloj y una comparación
  de identidad; el coste medido en el VPS es despreciable frente a ONNX, pero no
  se midió en la tablet.
- Las pruebas son semánticas: demuestran que un cuadro vencido no se publica
  como accionable, no que el juego responda a una acción.

## 6. Reproducir

```bash
PYTHONPATH=src .venv/bin/python scripts/p11_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p11_verify.py
```

El primero escribe `artifacts/p11/p11_1_verify_report.json`; el segundo
refresca `artifacts/p11/p11_verify_report.json`.