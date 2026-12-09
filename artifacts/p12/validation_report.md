# P11.1 + P12 — Informe de validación offline

**Veredicto:** PASS en el alcance offline. **No se utilizó la tablet, ADB,
scrcpy ni Petit Planet.** No se declara ningún comportamiento físico del juego.

| Dato | Valor |
| --- | --- |
| SHA inicial obligatorio | `ed505efd08f231cd239da54606d0cb7c4528adb3` |
| Rama | `p14-1/apuntado-autonomo-anzuelo` |
| SHA de implementación | `3c5f2b374e3ff56cb5c7e603d4b17faa95f66b18` |
| P12.1 (F01/F02) | 17/17 comprobaciones |
| Regresión P12 | 28/28 comprobaciones |
| Movimiento controlado | 21/21 casos válidos; error máximo 0,000528 |
| Tablet / juego | **no usados** |

## 0. P12.1 — correcciones de integridad (F01/F02)

P12.1 se ejecutó sobre el SHA `ed505efd...` y no rediseña P12.

- **F01:** `ActionTimeline` separa propuesta, envío, aceptación, inicio,
  finalización y respuesta. Un cuadro solo consume la acción si el gesto tiene
  final conocido y su **instante de captura** es posterior a ese final. Se
  añadieron `capture_mono`, `capture_time_source`, `max_capture_to_decode_s` y
  `recv_mono` a `FrameIdentity`. `decode_mono` por sí solo no acredita captura.
- **F02:** `P14Handoff` reevalúa disponibilidad al construir y al consumir;
  STOP, FAULT, pérdida de objetivo, cambio de identidad/geometría/época y
  caducidad invalidan las alineaciones históricas. `alignment` solo contiene
  evidencia actual; `historical_alignment` queda separado.
- Replay `controlled`: 80 cuadros, 4 acciones, estado final `ALIGNED`.
- Replay `recorded`: abstención por `observation_timeout` (no finge
  convergencia).
- Verificador: [`scripts/p12_1_verify.py`](../../scripts/p12_1_verify.py);
  informe: [`p12_1_verify_report.json`](p12_1_verify_report.json).
- Detalle: [`docs/p12-1-integridad-orientacion.md`](../../docs/p12-1-integridad-orientacion.md).

## 1. Correcciones P11.1

### F01 — antigüedad de las observaciones

- `last_seen_mono`, `first_seen`, `dt` de velocidad, misses, caducidad y
  `valid_until_mono` usan el **tiempo de observación**
  (`FrameIdentity.decode_mono` con procedencia acreditada), no el instante de
  procesamiento.
- La edad y la incertidumbre se calculan contra el instante actual de proceso.
- Un timestamp no finito, no positivo, futuro o no coincidente con el cuadro se
  rechaza y se contabiliza; no avanza hits/misses/velocidad ni rebobina
  `last_seen`.
- No se convierte tiempo de decodificación en tiempo de captura física: se
  documenta la procedencia y se conserva la compuerta de E01/E03.

### F02 — caducidad durante la inferencia

- La vigencia se reevalúa después de inferir, después de seleccionar y antes de
  publicar.
- Un cuadro vencido durante la inferencia se publica como `STALE`,
  `actionable=False` y objetivo `HELD` (diagnóstico), nunca como accionable.
- Si se configura `identity_provider`, se vuelve a comprobar sesión, geometría
  y época; un cambio produce `IDENTITY_CHANGED` y `valid_until_mono` igual al
  instante de publicación.
- `PerceptionResult.actionable_at(...)` permite repetir la comprobación en el
  consumidor.
- Solo un cuadro `OK` avanza la frontera temporal; `STALE`, `DUPLICATE`,
  `OUT_OF_ORDER`, `INVALID_TIME` y errores de detector no la avanzan ni
  reintroducen identidades anteriores.
- La distinción offline/accionable se conserva; la promoción para el replay P12
  es explícita y vive en el script de replay.

Evidencia: [`p11_1_verify_report.json`](p11_1_verify_report.json) y
[`../docs/p11-1-integridad-temporal.md`](../../docs/p11-1-integridad-temporal.md).

## 2. Arquitectura P12

```
E01 FrameIdentity
   ├─► P11 FishPerception ◄── CameraMotionHint
   ├─► P12 estimate_camera_motion ──► CameraMotionEstimate
   ▼
OrientationController ──► OrientationDecision / DragCommand
   ▼
VirtualDragActuator (offline) ──► DragExecutionResult
   ▼
replay controlado (transformación de imagen) / recorded (sin respuesta)
```

| Responsabilidad | Implementación |
| --- | --- |
| Movimiento | [`src/petit/orientation/motion.py`](../../src/petit/orientation/motion.py): LK disperso, FB check, RANSAC similitud, respaldo traslación, máscaras, abstención |
| Control | [`src/petit/orientation/controller.py`](../../src/petit/orientation/controller.py): máquina de estados, P incremental, ganancia adaptativa, histéresis |
| Contrato | [`src/petit/orientation/types.py`](../../src/petit/orientation/types.py): `CameraMotionEstimate`, `OrientationDecision`, `DragCommand`, `P14Handoff` |
| Actuador | [`src/petit/orientation/actuator.py`](../../src/petit/orientation/actuator.py): backend virtual, validación de deadline/identidad/trayectoria |
| Replay | [`scripts/p12_replay.py`](../../scripts/p12_replay.py) |
| Semántica | [`scripts/p12_verify.py`](../../scripts/p12_verify.py) |
| Vectores | [`scripts/p12_vectors.py`](../../scripts/p12_vectors.py) |

## 3. Tecnologías externas estudiadas

- **MaaPetit** (`46f9914938693a2c1cf837feaf9c1f2c43732d08`, AGPL-3.0-only):
  `relative_camera` con movimiento relativo de ratón (PC, no Android),
  verificación multiángulo, restauración de yaw, `aim_and_cast_reticle` con
  retículo 2-D y ganancia 3.2, `phaseCorrelate`, ORB+RANSAC con máscaras y
  rechazo de escala. Se aprovecharon ideas (paso acotado, máscaras, RANSAC,
  verificación con nueva observación), no código ni constantes.
- **MaaFramework** (LGPL-3.0), **ALAS** (GPL-3.0), **MaaTouch**
  (Apache-2.0): evaluados; no incorporados.
- **OpenCV** (Apache-2.0): `goodFeaturesToTrack`, `calcOpticalFlowPyrLK`,
  `estimateAffinePartial2D`, `warpAffine`. Se descartaron Farnebäck (coste),
  ORB como estimador principal (coste/ambigüedad en agua) y `phaseCorrelate`
  como principal (sin inliers auditables).
- **ORT Mobile** (MIT): candidato inicial, no decisión definitiva.
- **IBVS/P/PID**: se usa P incremental con ganancia escalar adaptativa; no se
  añade PID ni modelo predictivo sin planta calibrada.

Detalle y commits en
[`../docs/p12-investigacion-externa.md`](../../docs/p12-investigacion-externa.md).

## 4. Compensación del movimiento de cámara

- El estimador devuelve desplazamiento **aparente del fondo**, no ángulo ni
  velocidad angular. Se abstiene si no hay textura, inliers, RMSE, si la
  traslación es implausible o si rotación/escala son fuertes
  (`non_translational_global_motion`).
- Los peces del cuadro anterior, el HUD, el joystick, los botones y
  opcionalmente el retículo se excluyen de la máscara de características.
- `CameraMotionHint` entra en el tracker P11:
  - compensa la asociación (un paneo grande no rompe la identidad);
  - resta el fondo antes de medir velocidad;
  - si el movimiento es desconocido o el intervalo no corresponde al `dt`, **no
    actualiza velocidad** y marca `velocity_comparable=False`;
  - no se usa un hint de 0,1 s para un hueco de 0,6 s.
- Resultado semántico: pez estático + paneo de cámara → velocidad≈0; sin
  compensación, el mismo movimiento se cargaba al pez (prueba
  `p12_tracker_legacy_without_motion_charges_fish`, vx=0,275).

## 5. Controlador de orientación

Estados: `WAITING_TARGET`, `TARGET_ACQUIRED`, `EVALUATING`,
`CORRECTION_READY`, `ACTION_PENDING`, `AWAITING_OBSERVATION`, `REEVALUATING`,
`ALIGNED`, `RECOVERING`, `ABSTAINED`, `STOPPED`, `FAULT`.

- Zona muerta `(0,035, 0,030)`, banda de salida `(0,070, 0,060)`.
- Paso máximo por eje `0,14`, por vector `0,16`, mínimo `0,018`, sonda `0,055`.
- Máximo 6 intentos, presupuesto 8 s, timeout de observación 0,9 s, gracia de
  recuperación 0,9 s.
- Ganancia firmada aprendida de `desplazamiento_de_fondo / delta_de_dedo`;
  empieza en `-1,0` (provisional) y el primer movimiento es una sonda
  etiquetada. La aceptación del comando **no** actualiza nada.
- No progreso → abstención a los 2 intentos; respuesta opuesta → abstención a
  los 2 (el primer sondeo no cuenta); pérdida → `RECOVERING` y luego
  `target_lost`; STOP/FAULT terminales; estado no orientable → abstención.
- Solo actúa en `free_confirmed`/`rod_equipped`; nunca en lanzamiento,
  picadura, recobrado, transición o estado desconocido.
- `ALIGNED` exige observaciones frescas consecutivas. `alignment.band` separa
  `deadband` (centrado) de `exit_band` (histéresis, no centrado).

## 6. Resultados offline

### 6.1 Semántica

- `scripts/p12_verify.py`: **28/28**. Cubre movimiento conocido, estático, sin
  textura, pez excluido, rotación/escala, HUD, compensación, identidad,
  velocidad suprimida, intervalo de movimiento, propuesta acotada,
  convergencia, confirmación de alineación, no-progreso, respuesta opuesta,
  aceptación≠movimiento, comando vencido, timeout, STOP, estado no orientable,
  pérdida/recuperación, cambio de identidad y contrato P14.

### 6.2 Movimiento controlado

[`motion_sweep.md`](motion_sweep.md): 21/21 válidas, error máximo **0,000528**,
medio **0,000132**, coste medio **5,4 ms**, p95 **7,0 ms** (VPS, 512×320 de
entrada, trabajo a 320 px).

### 6.3 Replays

| Escenario | Frames | Estado final | Acciones | Residuo | Coste |
| --- | ---: | --- | ---: | --- | --- |
| `controlled_manual2` (caché P11) | 80 | `ALIGNED` (histéresis) | 3 | 0,1558 → 0,0369 | 0,26 ms percepción; 6,5 ms movimiento |
| `controlled_onnx_manual2` (ONNX) | 80 | `ALIGNED` (histéresis) | 4 | 0,2505 → 0,0342 | 42,2 ms percepción; 6,8 ms movimiento |
| `recorded_manual2` (sin respuesta) | 4 | `ABSTAINED/no_progress` | 2 | 0,3357 → 0,3395 | 0,31 ms percepción |
| `motion_real_manual2` | 300 | solo movimiento | 0 | — | 299/299 válidas; 6,2 ms |
| `motion_real_aim2` | 12 | solo movimiento | 0 | — | 10/11 válidas; 6,7 ms |
| `motion_real_cast3` | 45 | solo movimiento | 0 | — | 43/44 válidas; 5,9 ms |

En los escenarios controlados, el error entre movimiento estimado y traslación
aplicada fue ≈0,00059. La ganancia aprendida quedó en ≈`-0,893/-0,879`, frente
a la ganancia simulada `-0,85`. El escenario `recorded` demuestra la
abstención: sin respuesta de la escena no se declara convergencia.

### 6.4 Regresión P11

- `scripts/p11_verify.py`: 21/21.
- `scripts/p11_replay.py` con caché: 40 cuadros, 39 seleccionados.
- Con latencia simulada de 1,5 s: 20/20 `stale`, 0 seleccionados.

## 7. Integración con P11 y E04.1

- P11 conserva su contrato; P12 consume `PerceptionResult`, `AimTarget`,
  `valid_until_mono` y `actionable_at`.
- P12 no modifica `WorldState`, `ActionGate`, `RecoveryPolicy` ni el helper
  E04.1.
- El único actuador P12 es `VirtualDragActuator`; no hay ADB, scrcpy,
  `app_process`, `PULSE` ni backend A.
- Un comando vencido no crea contacto; un `EXECUTED` no es evidencia de
  movimiento; el propietario del contacto sigue siendo E04.1.
- La futura extensión DOWN/MOVE/UP está especificada (deadline, ACK, MOVE
  acotados, CANCEL, STOP, watchdog, liberación), pero **no implementada**.

## 8. Contrato entregado a P14

`P14Handoff` incluye objetivo, `fish_visible`, `visually_centered`, posición
observada/estimada, incertidumbre, error residual, estado/estabilidad, identidad
temporal y geométrica, ROI de apuntado, evidencia de alineación, motivo de
abstención, parámetros y calibraciones pendientes.

Distinciones que P14 debe conservar:

- `potentially_reachable = unknown`;
- `actually_reachable = unknown`;
- `reticle_aligned = unknown` (no se detecta el retículo);
- `visually_centered` solo es verdadero en la zona muerta estrecha.

P12 no implementa joystick, apuntado fino, lanzamiento ni confirmación de
captura.

## 9. Parámetros pendientes de calibración física

| Parámetro | Estado |
| --- | --- |
| `initial_gain_x/y`, signo del arrastre | provisional; no hay secuencia real de rotación |
| `drag_zone_norm`, `drag_origin_norm` | provisional; 2/4 arrastres históricos no movieron la escena |
| `deadband_norm`, `desired_center_norm` | provisional; punto de reposo medido en una configuración |
| `drag_duration_ms`, `max_step_norm`, `probe_step_norm` | provisional |
| `time_budget_s`, `observation_timeout_s`, `recovery_grace_s` | provisional |
| Modelo de alcance | inexistente |
| Retículo | no detectado |
| Latencia táctil del lazo | no medida |

En los bursts publicados (`manual2`, `aim2`, `cast3`, `hold1`) la cámara estaba
prácticamente quieta (mediana |dx| ≤ 0,00009). No hay evidencia real de
rotación de cámara; por eso no se declara ninguna precisión angular,
sensibilidad ni equivalencia distancia táctil→rotación.

## 10. Decisiones de portabilidad Android

- Controlador, tracker y selector: stdlib → puerto Kotlin/C++ directo.
- Movimiento: OpenCV Android o C++/JNI; buffers reutilizados; medir a 320 px.
- Inferencia: ORT Mobile CPU como candidato inicial, no decisión definitiva.
- Reparto recomendado: A (VPS) ahora, preparado para B (percepción local,
  decisiones/estado en VPS); C (todo local) no implementado.
- Vectores portables en [`vectors/`](vectors/) con `policy_digest`
  `4ec52b69d5097754f999b82a87fb56e1d8dabcda79b24ca8bd7bc4b3cbbacc0a`.
- No se midió nada en la Galaxy Tab S9 (latencia, memoria, batería,
  temperatura, throttling).

Detalle en
[`../docs/p12-portabilidad-android.md`](../../docs/p12-portabilidad-android.md).

## 11. Confirmación de política offline

Se trabajó exclusivamente offline. **No** se conectó la tablet, **no** se
ejecutó ADB, **no** se abrió scrcpy, **no** se inyectaron eventos táctiles
reales, **no** se ejecutó Petit Planet, **no** se generaron capturas nuevas y
**no** se instaló ni modificó nada en el dispositivo. Los frames usados son
recursos existentes del checkout privado; los pesos ONNX se usaron localmente y
no se redistribuyen.

## 12. Evidencia y reproducción

| Evidencia | Ruta |
| --- | --- |
| P11.1 | [`../p11/p11_1_verify_report.json`](../p11/p11_1_verify_report.json) |
| Regresión P11 | [`../p11/p11_verify_report.json`](../p11/p11_verify_report.json) |
| P12 semántica | [`p12_verify_report.json`](p12_verify_report.json) |
| P12.1 | [`p12_1_verify_report.json`](p12_1_verify_report.json) |
| Movimiento controlado | [`motion_sweep.json`](motion_sweep.json), [`motion_sweep.md`](motion_sweep.md) |
| Replay controlado | [`controlled_manual2/`](controlled_manual2/), [`controlled_onnx_manual2/`](controlled_onnx_manual2/) |
| Replay sin respuesta | [`recorded_manual2/`](recorded_manual2/) |
| Movimiento en capturas reales | [`motion_real_manual2/`](motion_real_manual2/), [`motion_real_aim2/`](motion_real_aim2/), [`motion_real_cast3/`](motion_real_cast3/) |
| Vectores portables | [`vectors/`](vectors/) |

```bash
PYTHONPATH=src .venv/bin/python scripts/p11_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p11_verify.py
PYTHONPATH=src .venv/bin/python scripts/p12_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p12_verify.py
PYTHONPATH=src .venv/bin/python scripts/p12_motion_sweep.py
PYTHONPATH=src .venv/bin/python scripts/p12_vectors.py
```

## 13. Limitaciones

- No se validó en el juego ni en la tablet; no se acredita reacción física.
- El escenario controlado traslada también el HUD (se excluye del flujo) y no
  reproduce perspectiva 3-D real.
- El estimador asume traslación dominante; con rotación/escala fuertes se
  abstiene, lo que puede reducir disponibilidad en paneos reales.
- No hay pruebas con dos peces cruzándose, oclusión por el personaje, agua
  dinámica fuerte o zoom.
- Los vectores son generados por la implementación Python: sirven para
  equivalencia entre lenguajes, no como precisión independiente.
- La falta de calibración física queda registrada y no bloquea las siguientes
  fases; P14 deberá calibrar alcance y apuntado fino.