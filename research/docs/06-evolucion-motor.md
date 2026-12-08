# 06 — Propuesta de evolución del motor de automatización

El objetivo a medio plazo no es una colección de macros de pesca, sino un
**motor general de automatización visual** para *Petit Planet* en Android, capaz
de navegar, pescar, comer, recoger y ejecutar tareas durante horas sin
intervención. Este documento propone la arquitectura y el orden de construcción.

---

## 1. Principios

1. **Separar dispositivo, percepción, estado y control.** Cada capa debe poder
   probarse por separado y sustituirse sin reescribir las demás.
2. **Declarativo para la UI, imperativo para el tiempo real.** Un grafo de
   estados/nodos es excelente para “abrir menú → equipar caña → ir a la costa”;
   un bucle Python es mejor para “mantener 160 ms / soltar 60 ms” en el sedal.
3. **Tiempo device-side para acciones cortas.** Los sleeps del host no son
   fiables en Tailscale; usar `w ms`/batch para holds <200 ms.
4. **Nunca actuar en un estado desconocido.** Si no se reconoce el estado, se
   libera el input y se para (o se pide intervención), no se clica a ciegas.
5. **Evidencia acotada.** Guardar frames/eventos relevantes, no vídeo continuo.
6. **Licencias limpias.** MaaTouch Apache-2.0; MaaFramework LGPL dinámico;
   ideas de ALAS/MaaPetit, no código.

---

## 2. Arquitectura propuesta: `PetitEngine`

```
┌──────────────────────────────────────────────────────────────────┐
│ Scheduler (tareas, next_run, presupuesto de fallos)              │
├──────────────────────────────────────────────────────────────────┤
│ Task/StateGraph (nodos, next, on_error, timeout, wait_stable)    │
├──────────────────────────────────────────────────────────────────┤
│ Recovery (popups, stuck, reconnect, human takeover)              │
├──────────────────────────────────────────────────────────────────┤
│ WorldState (página/UI, minijuego, HUD, inventario)               │
├──────────────────────────────────────────────────────────────────┤
│ Perception (template, color, ONNX, OCR, ROI/scale)               │
├──────────────────────────────────────────────────────────────────┤
│ Device (capture, input, timing, health, capabilities)            │
├──────────────────────────────────────────────────────────────────┤
│ Observability (eventos JSONL, métricas, evidencia, replay)       │
└──────────────────────────────────────────────────────────────────┘
```

### 2.1 `Device`

Responsabilidad: obtener el frame más reciente y ejecutar input con timing
predecible.

Interfaz propuesta:

```python
class Device:
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def frame(self, *, max_age_ms: int = 250) -> Frame | None: ...
    def tap(self, x, y) -> None: ...
    def swipe(self, p1, p2, duration_ms, hold_ms=0) -> None: ...
    def hold(self, x, y, duration_ms) -> None: ...       # device-side w
    def pulse(self, x, y, hold_ms, release_ms, repeat) -> None: ...
    def key(self, code) -> None: ...
    def health(self) -> DeviceHealth: ...
    def capabilities(self) -> DeviceCaps: ...
```

- `Frame` lleva `image`, `seq`, `pts`, `arrived_at`, `age_rel_ms`.
- `DeviceCaps` declara `capture_method` (`scrcpy`), `input_method`
  (`scrcpy`/`maatouch`), resolución, fps, si soporta `w`/multitouch/ack.
- `health()` devuelve `alive`, `last_frame_age_ms`, `decode_fps`, `errors`,
  `app_foreground`; el engine lo consulta antes de acciones críticas.
- Implementaciones: `ScrcpyDevice` (actual), `MaaTouchDevice` (timing),
  `HybridDevice` (scrcpy vídeo + MaaTouch input).

`[VERIFICADO]` Nuestro `ScrcpyClient` ya expone `packet()` con `seq/pts/arrived_at`
y `hold_start/hold_end`; envolverlo en `Device` es un refactor pequeño.

### 2.2 `Perception`

- `TemplateMatcher`: plantillas con ROI, umbral, escala, `order_by`, offset.
- `ColorMatcher`: HSV/RGB, componentes conectados, área.
- `OnnxDetector`: `fish_det`, `coastal_seg`, `reticle_cls`; cache de sesión.
- `Ocr`: PP-OCR ONNX; ROI; alfabeto; postproceso; cache.
- `Hud`: panel de herramienta, botón de acción, gauge, toasts, diálogos.
- `RoiTransform`: normalización 16:10 ↔ 16:9, escalado de plantillas.

Debe ser **sin estado** (o cache por frame) y devolver resultados con
`score`, `box`, `label`, `detail`. El `WorldState` decide.

### 2.3 `WorldState`

Un clasificador barato que responde “¿en qué pantalla/estado estamos?”:

```python
class WorldState:
    page: str          # "main", "map", "fishing_wait", "fishing_reel", ...
    mode: str          # "idle", "aiming", "waiting", "reeling", "catch", "blocked"
    confidence: float
    signals: dict      # qué disparó la decisión
```

- `page` se basa en el page graph (botones de comprobación).
- `mode` se basa en HUD/minijuego (panel crema, retículo, vista lateral/gauge,
  toast, diálogo).
- Es la pieza que evita el falso idle: si `mode=="reeling"`, el HUD de
  herramienta no cuenta como “fin”.

### 2.4 `Task/StateGraph`

Modelo de nodos inspirado en MaaFramework, pero en Python:

```python
@dataclass
class Node:
    name: str
    recognize: Callable[[Frame, WorldState], bool]
    action: Callable[[Context], bool]
    next: list[str] = []
    on_error: list[str] = []
    timeout_ms: int = 20_000
    rate_limit_ms: int = 100
    pre_wait_stable_ms: int = 0
    post_wait_stable_ms: int = 0
    retries: int = 0
    max_hits: int | None = None
    anchor: str | None = None
```

- `next` se evalúa en orden; el primer hit ejecuta su acción.
- Si no hay hit en `timeout`, se va a `on_error`.
- `pre/post_wait_stable` usa un `StabilityDetector` (template/varianza) para
  esperar a que la UI se asiente; no usar en el bucle de tensión.
- `jump_back`/`anchor` para popups y navegación dinámica.
- `max_hits`/`retries` para evitar bucles.
- Las acciones de tiempo real se implementan como `CustomAction`/`Action`
  imperativa, no como nodos.

### 2.5 `Control`

- `Action` atómicas: `Tap`, `Swipe`, `Hold`, `Pulse`, `Key`, `Text`, `Wait`.
- `TimedHold`/`TimedPulse` usan `Device.hold/pulse` (device-side `w`).
- `ClickTarget` elige un punto dentro del box (centro/Gauss) y respeta offsets.
- Todas las acciones registran `started_at`, `ended_at`, `frame_seq`, `result`.
- `finally`: liberar touch/keys; `auto_up` si se usa MaaFramework.

### 2.6 `Recovery`

- `PopupHandler`: lista priorizada de (reconocer → acción → verificar).
- `StuckDetector`: timers + historial de estados/acciones (modelo ALAS).
- `Reconnect`: si el stream muere, `ScrcpyClient.start()` con backoff; si falla
  3 veces, parar y pedir intervención.
- `HumanTakeover`: excepción que detiene el scheduler y deja evidencia.
- `SafeRelease`: siempre liberar input antes de salir.

### 2.7 `Scheduler`

- Tareas con `next_run`, `enabled`, `priority`, `failure_count`.
- `run_due()` ejecuta la tarea más prioritaria; al terminar, calcula
  `next_run` (éxito/fallo/tiempo).
- 3 fallos de la misma tarea → `HumanTakeover`.
- En espera larga: cerrar juego o ir a un estado seguro, liberar scrcpy.
- Persistencia en JSON (no hace falta una DB).

### 2.8 `Observability`

- JSONL por sesión: `task`, `node`, `state`, `recognition`, `action`,
  `wait_stable`, `result`, `latency`, `error`.
- Evidencia: ring buffer de frames (p. ej. 30) + guardar solo al fallar o en
  eventos clave (bite, rojo, captura). Modelo `FailureEvidence` + `error bundle`.
- Métricas: fps, frame age, detecciones/s, latencia de input, casts, bites,
  catches, red events, snaps, durée.
- Replay offline: reconstruir una sesión con los frames/eventos guardados;
  permite mejorar sin tocar la tablet.

---

## 3. Esquema de eventos propuesto

```json
{"t":"2026-12-08T15:00:00.123","task":"fishing","node":"wait_bite",
 "event":"recognition","name":"bite","score":0.93,"box":[548,220,22,21],
 "frame_seq":81,"frame_age_ms":181.5,"result":"hit"}
```

```json
{"t":"...","task":"fishing","node":"reel","event":"action",
 "action":"pulse","hold_ms":160,"release_ms":70,"device_side":true,
 "frame_seq":126,"result":"ok"}
```

```json
{"t":"...","task":"fishing","event":"result","outcome":"caught",
 "evidence":["catch_toast","idle_hud"],"red_events":2,"duration_s":10.5}
```

`[HIPÓTESIS]` Este esquema es compatible con el de MaaFramework (`Node.*`,
`Controller.Action.*`, `reason`) y con el de ALAS (logs + error bundle), lo que
facilita comparar sesiones.

---

## 4. Ejemplo: pesca como grafo + acción de tiempo real

```
[Fishing_Start]
  next: [Fishing_EquipRod, Fishing_CheckIdle]
  on_error: [Fishing_SafeStop]

[Fishing_EquipRod]
  recognize: rod_not_equipped
  action: open_wheel_select_rod
  next: [Fishing_CheckIdle]

[Fishing_CheckIdle]
  recognize: hud_idle
  action: noop
  next: [Fishing_WaitUserCast]     # P01 manual
  on_error: [Fishing_SafeStop]

[Fishing_WaitUserCast]
  recognize: cast_detected (tool hidden + bobber/line)
  action: noop
  next: [Fishing_WaitBite]
  timeout: 300000

[Fishing_WaitBite]
  recognize: bite_icon OR gold_action_ring
  action: Fishing_ReelAction       # CustomAction imperativa
  next: [Fishing_Result]
  on_error: [Fishing_Retract]
  timeout: 30000

[Fishing_Result]
  recognize: catch_toast OR escape_toast OR idle_hud
  action: dismiss/record
  next: [Fishing_CheckIdle]
  on_error: [Fishing_SafeStop]
```

La acción `Fishing_ReelAction` contiene el bucle de 45–160 ms y usa
`Device.pulse` con `w`; no se modela como nodos.

---

## 5. ¿Motor propio o MaaFramework?

| Criterio | Motor propio (`PetitEngine`) | MaaFramework híbrido |
|---|---|---|
| Captura | scrcpy propio, óptima | CustomController envolviendo scrcpy |
| Timing | MaaTouch `w` | MaaTouch sin `w` (o custom action) |
| Pipeline | Python, flexible | JSON declarativo + CustomAction |
| OCR/NN | PP-OCR/ORT propios | ya integrados |
| Eventos | propios | event sinks maduros |
| Dependencias | numpy/opencv/onnx | + LGPL lib, agent, ABI |
| Velocidad de iteración | alta | media |
| Riesgo | reimplementar estado | integración/ABI/captura |
| Licencia | propia | LGPL (enlace) |

**Recomendación:** construir `PetitEngine` para P01.5–P02 (es donde la iteración
rápida importa) y hacer un **spike de MaaFramework híbrido** en P03, cuando
necesitemos pipeline/OCR/NN y la pesca ya sea estable. No adoptar MaaFramework
completo antes de validar la captura custom y el timing.

---

## 6. Requisitos no funcionales

- **CPU**: el bucle de pesca debe consumir <1 core; evitar detecciones caras por
  frame; cachear plantillas/modelos; usar `rate_limit`.
- **Memoria**: no acumular frames; ring buffer acotado; modelos ONNX una vez.
- **Almacenamiento**: no grabar vídeo continuo; frames de evento + error bundle;
  rotación y límite de runs.
- **Latencia**: frame age <250 ms para decisiones de rojo; input device-side para
  holds; no sleeps fijos.
- **24/7**: scheduler, reconexión, stuck detection, human takeover, logs
  rotados.
- **Seguridad**: STOP, `finally`, `auto_up`, estados desconocidos → abortar.
- **Sin modelos generativos** en el ciclo de ejecución (solo ONNX
  discriminativos/OCR).

---

## 7. Migración desde el código actual

1. Envolver `ScrcpyClient` en `ScrcpyDevice` sin cambiar su comportamiento.
2. Extraer `WorldState`/`Hud` de `android_vision` y `semiauto`.
3. Añadir `MaaTouchDevice` para `hold/pulse`; `HybridDevice` selecciona.
4. Convertir `semiauto` en un `Task`/`StateGraph` con nodos; el bucle de reel
   pasa a `Action`.
5. Añadir `Recovery`/`Scheduler` y el esquema de eventos.
6. Mantener los scripts actuales como herramientas de calibración/replay.

Cada paso debe ser independiente y testeable; no reescribir todo de golpe.

---

## 8. Riesgos

| Riesgo | Mitigación |
|---|---|
| Sobre-ingeniería del motor antes de tener pesca estable | Priorizar P01.5; el motor crece con necesidades reales |
| MaaTouch no funciona en Android 16 | Fallback scrcpy; probar `app_process`; documentar |
| ABI de MaaFramework | Pin de versión; tests de integración |
| Latencia impredecible | Device-side waits; watchdog; no sleeps fijos |
| Complejidad de estados | Empezar con 5–6 estados; ampliar con datos |
| Licencias | MaaTouch Apache-2.0; MaaFramework LGPL; no copiar GPL/AGPL |