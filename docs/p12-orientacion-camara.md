# P12 — Orientación autónoma de cámara

**Estado:** implementación offline completa y verificada en su alcance
matemático. **No se validó en el juego ni en la tablet.** El lazo cerrado se
ejercitó con un actuador virtual y transformaciones controladas de imágenes
reales; eso no acredita que Petit Planet rote la cámara como respuesta a un
arrastre.

| Dato | Valor |
| --- | --- |
| Punto de partida | `7bc8364164ef6b2ec4f7525cbfb9887b8cbdfb00` |
| Rama | `p12/orientacion-autonoma-camara` |
| Paquete | [`src/petit/orientation/`](../src/petit/orientation/) |
| Contrato | [`types.py`](../src/petit/orientation/types.py) |
| Movimiento | [`motion.py`](../src/petit/orientation/motion.py) |
| Controlador | [`controller.py`](../src/petit/orientation/controller.py) |
| Actuador virtual | [`actuator.py`](../src/petit/orientation/actuator.py) |
| Replay | [`scripts/p12_replay.py`](../scripts/p12_replay.py) |
| Semántica | [`scripts/p12_verify.py`](../scripts/p12_verify.py) |
| Vectores | [`scripts/p12_vectors.py`](../scripts/p12_vectors.py) |
| Evidencia | [`artifacts/p12/`](../artifacts/p12/) |

## 1. Auditoría del sistema existente de cámara

### 1.1 Control táctil y gestos

| Elemento | Dónde | Estado real |
| --- | --- | --- |
| `TouchActuator.begin_hold/end_hold/tap` | [`src/petit/actuator.py`](../src/petit/actuator.py) | Contrato de **contacto estacionario**; un `PULSE` de E04.1 es DOWN, espera local y UP |
| Backend A (scrcpy) | `ScrcpyActuator` | Tiene `swipe`, pero está **prohibido para autonomía** y no ofrece deadline Android; E04 lo midió peor |
| Backend B (Android) | `LocalAndroidActuator` + `E04Touch.java` | Temporización local, ACK, watchdog, cancelación y STOP; **no implementa DOWN/MOVE/UP** |
| `auto_fishing2.camera_drag` | [`scripts/auto_fishing2.py`](../scripts/auto_fishing2.py) | Arrastre con `client.swipe` en `(0.62, 0.42)`, 0,30 s, 10 pasos |

Un `hold` estacionario **no** es un gesto de arrastre. P12 no reutiliza el
`PULSE` de E04.1 como si rotara la cámara: usa un backend virtual y deja
definido el contrato de una futura extensión DOWN/MOVE/UP.

### 1.2 Regiones observadas

De la evidencia previa (1024×640):

| Elemento | Normalizado | Uso P12 |
| --- | --- | --- |
| Punto de reposo del indicador | `(0.50, 0.57)` | `VisualSpace.desired_center_norm` (provisional) |
| Ancla de arrastre histórica | `(0.62, 0.42)` | Referencia; la zona P12 es configurable `(0.30,0.24)-(0.78,0.68)` |
| Botón de acción | `(0.874, 0.766)` | Excluido del flujo (HUD) |
| Joystick | `(0.215, 0.780)` | Excluido del flujo |
| Barra superior/derecha | bandas | Excluidas del flujo |

`docs/04-resultados.md` ya registró que **2 de 4 arrastres no movieron la
escena** y que el indicador se satura (~0,2 px por px de dedo). Por eso la
zona de arrastre no se da por válida: es un parámetro provisional.

### 1.3 Transformaciones y apuntado histórico

- `auto_fishing2.aim_by_camera` aprende una ganancia `moved/step` en la primera
  maniobra, limita el paso a ±220 px y para a `tol=0,055·W`. Es la idea
  reutilizada: **paso acotado + medición del desplazamiento + corrección**.
- El mismo script asume que un arrastre positivo mueve el pez a la izquierda,
  pero **no hay una calibración publicada de signo ni de ganancia**. La corrida
  `artifacts/runs/cam_20261208_144443/run.json` está vacía, así que no acredita
  convergencia.
- `ReticleFinder` busca el **anillo de aterrizaje del lanzamiento** por
  plantilla; `ReticleClassifier` clasifica su estado
  (`none/miss/solid/red`) con `reticle_cls.onnx`. Ninguno detecta el retículo
  de cámara ni la orientación. P12 **no** los usa ni los modifica.

### 1.4 Evidencia visual disponible: qué dice y qué no

Se midió movimiento global con el estimador P12 sobre los bursts existentes
(ver [`artifacts/p12/motion_real_*`](../artifacts/p12/)):

| Fuente | Frames | Estimaciones válidas | Mediana \|dx\| | Coste medio |
| --- | ---: | ---: | ---: | ---: |
| `manual2` (stride 2) | 300 | 299/299 | ≈8,7e-5 | 6,2 ms |
| `aim2` | 12 | 10/11 | ≈7,1e-5 | 6,7 ms |
| `cast3` | 45 | 43/44 | ≈8,3e-5 | 5,9 ms |
| `hold1` | 6 | 5/5 | ≈2,7e-5 | 9,1 ms |

Conclusión honesta: **en las capturas publicadas la cámara estaba
prácticamente quieta**. `hold1` (distancias d20…d120) no muestra una rotación
apreciable de la escena. No existe, por tanto, una secuencia real de rotación
de cámara que permita calibrar ganancia, signo, zona activa o sensibilidad
angular. P12 no inventa esos valores.

### 1.5 Contratos temporales que se preservan

- E01: `FrameIdentity` con `frame_id`, `seq`, `decode_mono`, procedencia
  `pts_verified`/`replay_clock`; un cuadro sin tiempo acreditado no se usa.
- E03: sesión, geometría y época; estados `free_confirmed`, `rod_equipped`,
  `line_cast`, `bite`, `reeling`, `transition`, `blocked`, `unknown`.
- P11: `AimTarget`/`PerceptionResult`, `actionable`, `valid_until_mono` y
  `actionable_at()`; el objetivo debe seguir `SELECTED` y `CONFIRMED`.
- E04.1: deadline, propietario único, STOP, watchdog, liberación segura.

P12 solo orienta en `free_confirmed` o `rod_equipped`. En `line_cast`, `bite`,
`reeling`, `transition`, `blocked` o `unknown` **se abstiene** y no emite
ningún arrastre.

## 2. Arquitectura

```
E01 FramePacket / replay
        │
        ▼
FrameIdentity (sesión/geometría/época/tiempo)
        │
        ├──► P11 FishPerception ──► PerceptionResult / AimTarget
        │           ▲
        │           │ CameraMotionHint (compensación de velocidad)
        │           │
        ├──► P12 estimate_camera_motion ──► CameraMotionEstimate
        │           (LK disperso + RANSAC + abstención)
        │
        ▼
OrientationController ──► OrientationDecision (declarativa)
        │                        │
        │                        ├─ DragCommand (propuesta, no ejecución)
        │                        └─ reason / confianza / validez / ROI
        ▼
VirtualDragActuator (solo offline) ──► DragExecutionResult
        │
        └─► replay: transformación controlada del siguiente cuadro
```

Cada responsabilidad tiene una sola implementación canónica:

| Responsabilidad | Módulo | Dependencias |
| --- | --- | --- |
| Adquisición | `scrcpy.py`/`video.py` (E01) | scrcpy/PyAV |
| Inferencia | `perception/detector.py` (P11) | OpenCV, NumPy, ORT |
| Seguimiento | `perception/tracker.py` (P11) | stdlib |
| Selección | `perception/selector.py` (P11) | stdlib |
| Movimiento | `orientation/motion.py` | OpenCV, NumPy |
| Control | `orientation/controller.py` | stdlib + contrato P11 |
| Actuación | `orientation/actuator.py` (virtual) | stdlib |
| Diagnóstico | `scripts/p12_replay.py` + JSONL | stdlib/OpenCV |

## 3. Estimación de movimiento de cámara

### 3.1 Algoritmo

1. Gris y reducción a ~320 px de ancho (coste acotado, insensible a
   resolución).
2. Máscara de exclusión: HUD superior/derecho/inferior, joystick, botones,
   `bbox` de los peces del cuadro anterior (con margen) y, opcionalmente,
   retículo. Los peces no deben votar por el movimiento de la cámara.
3. `goodFeaturesToTrack` (Shi-Tomasi) + `calcOpticalFlowPyrLK` piramidal.
4. Verificación forward-backward: se descarta el punto si el flujo de vuelta
   difiere más de `fb_max_err_norm`.
5. `estimateAffinePartial2D` con RANSAC (similitud 4-DOF). Si el ajuste es
   débil, se cae a **traslación robusta** (mediana + MAD) y se marca
   `degraded`.
6. Se rechaza si hay pocas características, pocos inliers, RMSE alto,
   traslación implausible, **rotación > 0,06 rad** o **escala fuera de
   ±8 %**: en esos casos `status=unknown`, `valid=false`, `dx=dy=0` y motivo
   `non_translational_global_motion`. No se inventa una compensación.

La salida es un desplazamiento **aparente del fondo en coordenadas
normalizadas**, no un ángulo, una velocidad angular ni una distancia física.

### 3.2 Contrato

`CameraMotionEstimate` incluye `status`, `valid`, `dx_norm`, `dy_norm`,
`rotation_rad`, `scale`, `model`, `n_features`, `n_inliers`, `inlier_ratio`,
`rmse_norm`, `dx_std_norm`, `dy_std_norm`, `quality`, `reason`, `interval_s`,
`processing_ms`, `coverage`, `excluded_fraction` y config efectiva.
`hint()` produce el `CameraMotionHint` que consume P11.

### 3.3 Coste y precisión (offline, VPS)

Barrido controlado de 21 traslaciones conocidas sobre un frame real
([`artifacts/p12/motion_sweep.md`](../artifacts/p12/motion_sweep.md)):

- 21/21 válidas; error máximo **0,000528** normalizado, medio **0,000132**
  (≈0,5 px / 0,13 px sobre 1024 px);
- coste medio **5,4 ms**, p95 **7,0 ms** a 320 px de ancho;
- una imagen sin textura devuelve `unknown/insufficient_features`;
- una rotación+escala fuertes devuelven `unknown` (prueba semántica).

Estas cifras son del VPS, no de la Galaxy Tab S9.

## 4. Compensación e integración con P11

`FishTracker.update(..., motion=CameraMotionHint)`:

- Al asociar, el centro detectado se lleva al sistema del cuadro anterior
  restando `(dx,dy)`. Un paneo grande ya no rompe la identidad.
- Al medir velocidad, se resta el desplazamiento de fondo antes de dividir por
  `dt` de observación. Un pez quieto bajo una cámara que se mueve da
  velocidad≈0.
- Si el hint es `unknown`, la velocidad **no se actualiza** y
  `TrackSnapshot.velocity_comparable=False`. Se conserva la posición, no se
  inventa movimiento.
- `CameraMotionHint.interval_s` permite rechazar la compensación cuando el
  intervalo del hint no corresponde al `dt` del track (p. ej. un track perdido
  durante 0,6 s y un hint de 0,1 s). En ese caso también se suprime la
  velocidad.
- La asociación usa el mismo criterio de intervalo: no se aplica un
  desplazamiento de un tramo a otro.

Esto evita contaminar la velocidad del pez con movimientos de cámara no
compensados y mantiene la distinción `observed`/`estimated`.

## 5. Controlador de orientación

### 5.1 Entradas y salidas

Consume:

- `PerceptionResult` + `AimTarget` (identidad temporal/geométrica, estado del
  track, edad, incertidumbre, predicción);
- `CameraMotionEstimate` (cuando existe);
- `world_state` de E03;
- `VisualSpace` (región deseada, zona muerta, histéresis, zona de arrastre).

Produce `OrientationDecision` declarativa: estado, acción, motivo, dirección y
magnitud propuesta, error visual, confianza, vigencia, identidad del objetivo,
necesidad de nueva observación, intento, presupuesto restante, ganancia
estimada, comando propuesto y evidencias de alineación.

`DragCommand` es una **propuesta**: origen, delta, duración, deadline,
identidad y desplazamiento esperado. No se ejecuta dentro del controlador.

### 5.2 Estrategia incremental

1. Seleccionar un objetivo confirmado y accionable.
2. Calcular el error `posición observada - región deseada`.
3. Si está fuera de la zona muerta, proponer una corrección acotada.
4. El llamador ejecuta el arrastre (virtual en P12) y llama
   `note_action_sent`.
5. El controlador pasa a `AWAITING_OBSERVATION`.
6. Solo un **cuadro nuevo y accionable** reevalúa; la aceptación del comando
   no cuenta como movimiento.
7. Se mide el desplazamiento de fondo y el residuo; se actualiza la ganancia
   firmada si hay evidencia.
8. Se repite mientras haya progreso y presupuesto.
9. Se declara `ALIGNED` tras observaciones frescas consecutivas dentro de la
   banda; si no hay evidencia, se abstiene o recupera.

### 5.3 Estados

| Estado | Entrada verificable | Salida |
| --- | --- | --- |
| `WAITING_TARGET` | no hay objetivo accionable | espera |
| `TARGET_ACQUIRED` | primer `AimTarget` `SELECTED/CONFIRMED` | evalúa |
| `EVALUATING` | error visual calculado | corrige o confirma |
| `CORRECTION_READY` | error fuera de banda y presupuesto | `DragCommand` |
| `ACTION_PENDING` | `note_action_sent` válido | espera observación |
| `AWAITING_OBSERVATION` | comando enviado | espera cuadro nuevo |
| `REEVALUATING` | cuadro nuevo tras la acción | progreso/abandono |
| `ALIGNED` | 2 observaciones frescas dentro de la banda | estable; deriva > banda de salida lo reabre |
| `RECOVERING` | objetivo no accionable con track previo | espera gracia |
| `ABSTAINED` | pérdida, timeout, sin progreso, oposición, límites, estado no orientable | terminal del episodio |
| `STOPPED` | STOP explícito | terminal |
| `FAULT` | fallo del backend/estado desconocido | terminal, contacto desconocido |

Las transiciones se registran con `from`, `to`, `reason` y `at_mono`; el
controlador no tiene bucles sin cota (máximo de intentos, presupuesto temporal,
paciencia de no-progreso, paciencia de respuesta opuesta, timeout de
observación, gracia de recuperación).

### 5.4 Lazo, estabilidad y abstención

- **Zona muerta** configurable (`0,035 / 0,030`) y **banda de salida** mayor
  (`0,070 / 0,060`) para histéresis.
- **Paso máximo** por eje (`0,14`) y por vector (`0,16`), mínimo (`0,018`) y
  primer paso de sonda (`0,055`).
- **Ganancia aprendida**: `g = desplazamiento_de_fondo / delta_de_dedo`, con
  EMA y límites `[0,18, 4,0]`; empieza en `-1,0` (hipótesis provisional) y el
  primer movimiento se etiqueta `probe_unverified_gain`. La ganancia solo se
  actualiza con un `CameraMotionEstimate` válido, nunca con el ACK del
  actuador.
- **No progreso**: si el residuo no baja y el fondo no se mueve hacia el
  objetivo, se cuenta; a los 2 intentos se abandona con `no_progress`.
- **Respuesta opuesta**: si el fondo medido va en contra del esperado (tras
  tener evidencia de ganancia), se cuenta; a los 2 se abandona con
  `opposite_camera_response`. El primer sondeo no cuenta: sirve para calibrar
  el signo.
- **Pérdida**: `RECOVERING` durante 0,9 s; si no vuelve, `ABSTAINED` con
  `target_lost:*`.
- **Observación repetida o vencida**: se bloquea antes de proponer; no consume
  intento ni se interpreta como movimiento.
- **STOP**: terminal, sin nuevo comando; el actuador debe cancelar el contacto.
- **FAULT**: estado terminal, contacto desconocido, no se reintenta.
- Se evalúan P y aprendizaje de ganancia; **no** se añade PID ni modelo
  predictivo porque no hay planta calibrada, latencia medida en el lazo ni
  evidencia de que aporten. La predicción de P11 se usa solo como dato de
  contrato, no como realimentación.

### 5.5 Alineación: qué significa y qué no

`ALIGNED` significa “el pez está dentro de la región visual configurada en
observaciones frescas consecutivas”. Se distinguen dos bandas:

- `alignment.band="deadband"`: dentro de la zona muerta estrecha →
  `visually_centered=True`.
- `alignment.band="exit_band"`: dentro de la banda de histéresis pero fuera de
  la zona muerta → el estado sigue `ALIGNED` para no oscilar, pero
  `visually_centered=False`.

Nunca significa:

- que el pez sea alcanzable (`potentially_reachable`/`actually_reachable` =
  `unknown`);
- que el retículo esté visualmente sobre el pez (`reticle_aligned="unknown"`);
- que el lanzamiento vaya a caer en el pez.

## 6. Integración segura con E04.1 y E03

- **No se creó un segundo actuador real.** El único backend P12 es
  `VirtualDragActuator`, que no toca dispositivo.
- `validate_command` verifica duración, deadline absoluto, delta finito y
  acotado, origen/destino dentro del cuadro, comando no nulo e identidad.
- Un comando vencido devuelve `EXPIRED` con `contact_state="up"`; no crea
  contacto. Un `ACCEPTED`/`EXECUTED` no se convierte en evidencia de
  movimiento (`movement_evidence="none"`).
- El propietario del contacto sigue siendo E04.1; P12 no abre ADB, scrcpy ni
  `app_process`, no envía `PULSE` y no habilita el backend A.
- `WorldState`/`ActionGate` no se modifican. El controlador solo actúa en
  `free_confirmed`/`rod_equipped` y se abstiene en picadura, lanzamiento,
  recobrado, transición o estado desconocido.
- Si el estado cambia mientras hay un arrastre en vuelo, el llamador debe
  cancelarlo con el mecanismo de STOP/liberación del actuador; el controlador
  no es dueño del contacto.

### 6.1 Contrato propuesto para una futura extensión DOWN/MOVE/UP

No implementado. Debería conservar las garantías de E04.1:

```
DRAG <token> <id> <x0> <y0> <x1> <y1> <duration_ms> <expiry_uptime_ms> <uncertainty_ms>
```

- un solo `DRAG` en vuelo y un solo propietario;
- deadline absoluto en uptime Android, doble comprobación antes de DOWN y antes
  de cada MOVE;
- trayectoria muestreada y acotada (pasos máximos, sin saltos);
- `CANCEL` preemptivo que inyecta UP si ya hay contacto;
- `STOP`/EOF liberan el contacto y terminan el proceso;
- watchdog local que inyecta UP si el hilo se retrasa;
- ACK `ACCEPTED`/`DOWN`/`MOVE`/`UP` con uptime Android;
- rechazo de comandos vencidos o con reloj no acreditado;
- ninguna afirmación de que la app recibió el evento.

Hasta que exista y se mida, P12 no puede operar contra el juego.

## 7. Contrato para P14

`P14Handoff` ([`types.py`](../src/petit/orientation/types.py)) incluye:

- objetivo seleccionado y `fish_visible`;
- posición observada, posición estimada (predicción P11), incertidumbre y error
  residual;
- estado de orientación, acción, motivo, estabilidad (`stable`/`unstable`/
  `unknown`) y evidencia de alineación;
- identidad temporal y geométrica completa (frame, seq, sesión, geometría,
  época, `decode_mono`, edad, `valid_until`);
- región de interés para apuntado (`aim_roi_norm`, `bbox` + incertidumbre);
- motivo de abstención y lista de calibraciones pendientes;
- parámetros efectivos del controlador y del espacio visual.

Distinciones explícitas, sin colapsar:

| Campo | Significado |
| --- | --- |
| `fish_visible` | hay un track de pez no expirado |
| `visually_centered` | dentro de la zona muerta estrecha |
| `potentially_reachable` | `unknown` en P12 (no hay modelo de alcance) |
| `actually_reachable` | `unknown` en P12 |
| `reticle_aligned` | `unknown`: no se detecta el retículo |

P12 no implementa joystick, apuntado fino, lanzamiento ni confirmación de
captura.

## 8. Validación offline

Todo es offline: sin tablet, ADB, scrcpy ni Petit Planet.

### 8.1 Semántica (`scripts/p12_verify.py`, 27/27)

Cubre: traslación conocida, estático, falta de textura, exclusión de pez,
abstención ante rotación/escala, exclusión de HUD, compensación de paneo,
identidad estable, supresión de velocidad sin movimiento de cámara, rechazo de
hint fuera de intervalo, propuesta acotada, convergencia, alineación con
observación fresca, no-progreso, respuesta opuesta, aceptación≠movimiento,
comando vencido, timeout, STOP, estado no orientable, pérdida/recuperación,
cambio de identidad y contrato P14.

### 8.2 Movimiento controlado

[`artifacts/p12/motion_sweep.md`](../artifacts/p12/motion_sweep.md): 21/21
válidas, error máximo 0,000528, medio 0,000132, 5,5 ms de media.

### 8.3 Replay con cuadros reales

| Escenario | Frames | Resultado | Acciones | Residuo | Coste |
| --- | ---: | --- | ---: | --- | --- |
| `controlled_manual2` (caché P11 + traslación controlada) | 80 | `ALIGNED` (histéresis) | 3 | 0,156 → 0,037 | 0,26 ms percepción; 6,5 ms movimiento |
| `controlled_onnx_manual2` (ONNX local + traslación controlada) | 80 | `ALIGNED` (histéresis) | 4 | 0,251 → 0,034 | 42,2 ms percepción; 6,8 ms movimiento |
| `recorded_manual2` (sin respuesta de cámara) | 4 | `ABSTAINED/no_progress` | 2 | 0,336 → 0,339 | 0,31 ms percepción |
| `motion_real_manual2` (solo movimiento) | 300 | 299/299 válidas | 0 | — | 6,2 ms |
| `motion_real_aim2` | 12 | 10/11 válidas | 0 | — | 6,7 ms |
| `motion_real_cast3` | 45 | 43/44 válidas | 0 | — | 5,9 ms |

En los escenarios controlados, el error entre el movimiento estimado y la
traslación aplicada fue ≈0,00059 normalizado. La ganancia aprendida quedó en
≈`-0,89/-0,88`, coherente con la ganancia simulada `-0,85`.

Los escenarios `controlled` son **transformaciones controladas** de cuadros
reales: acreditan la matemática del lazo, no la reacción del juego. El
escenario `recorded` demuestra lo contrario: si la escena no responde, el
controlador no finge convergencia y se abstiene por falta de progreso.

## 9. Limitaciones y calibración pendiente

| Parámetro | Estado | Por qué |
| --- | --- | --- |
| `initial_gain_x/y` | **provisional** | no hay secuencia real de rotación de cámara medida |
| `drag_zone_norm`, `drag_origin_norm` | **provisional** | 2/4 arrastres históricos no movieron la escena |
| `deadband_norm`, `desired_center_norm` | **provisional** | punto de reposo medido en una configuración; puede cambiar con pitch/estado |
| `drag_duration_ms`, `max_step_norm`, `probe_step_norm` | **provisional** | dependen de la sensibilidad real del juego |
| `time_budget_s`, `observation_timeout_s`, `recovery_grace_s` | **provisional** | no medidas contra el juego |
| Modelo de alcance | **inexistente** | P12 no declara alcanzabilidad |
| Retículo | **no detectado** | `reticle_aligned="unknown"` |
| Latencia táctil real del lazo | **no medida** | el replay no tiene latencia de dispositivo |

Otras limitaciones:

- No hay evidencia de rotación real de cámara en los bursts publicados.
- La transformación controlada mueve también el HUD; se excluye del flujo, pero
  no reproduce la perspectiva 3-D del juego.
- El estimador asume traslación dominante; con rotación/escala fuertes se
  abstiene, lo que puede reducir la disponibilidad en paneos reales.
- No se probó con dos peces cruzándose, oclusión por el personaje, agua
  dinámica fuerte ni cambios de zoom.
- No se midió nada en la Galaxy Tab S9.

## 10. Reproducir

```bash
# Semántica P12 (sin modelo, sin tablet)
PYTHONPATH=src .venv/bin/python scripts/p12_verify.py

# Barrido de movimiento controlado
PYTHONPATH=src .venv/bin/python scripts/p12_motion_sweep.py

# Replay controlado con caché P11 (sin pesos)
PYTHONPATH=src .venv/bin/python scripts/p12_replay.py \
  --source /ruta/a/manual2 \
  --detections artifacts/p11/replay_manual2/detections_cache.json \
  --out artifacts/p12/controlled_manual2 --mode controlled \
  --max-frames 80 --initial-offset -0.15 0.10 --annotate-every 10

# Replay con ONNX local (pesos no redistribuidos)
PYTHONPATH=src .venv/bin/python scripts/p12_replay.py \
  --source /ruta/a/manual2 \
  --model /ruta/a/fish_det.onnx \
  --out artifacts/p12/controlled_onnx_manual2 --mode controlled \
  --max-frames 80 --initial-offset -0.12 0.0

# Escenario sin respuesta de cámara (debe abstenerse)
PYTHONPATH=src .venv/bin/python scripts/p12_replay.py \
  --source /ruta/a/manual2 \
  --detections artifacts/p11/replay_manual2/detections_cache.json \
  --out artifacts/p12/recorded_manual2 --mode recorded --max-frames 60

# Vectores portables
PYTHONPATH=src .venv/bin/python scripts/p12_vectors.py
```