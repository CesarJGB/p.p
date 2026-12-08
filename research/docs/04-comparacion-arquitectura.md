# 04 — Comparación con nuestra arquitectura actual

Este documento compara `petit-automation` (Fase 2 / P01) con MaaFramework, ALAS
y MaaPetit. No propone sustituir lo que ya funciona; identifica brechas y decide
qué construir, qué adaptar y qué estudiar.

---

## 1. Nuestra arquitectura actual (resumen)

| Componente | Archivo | Qué hace | Estado |
|---|---|---|---|
| Captura/control scrcpy | `src/petit/scrcpy.py` | Cliente H.264 propio: `scrcpy-server` 5.0.1, sockets vídeo/control, `ffmpeg` → BGR, último frame, touch DOWN/MOVE/UP | ✅ funcionando |
| Visión | `src/petit/vision.py` | `fish_det.onnx` (YOLOv8n 640×384), `reticle_cls.onnx` (96×96, 4 clases), `ReticleFinder` | ✅/⚠️ |
| Visión Android | `src/petit/android_vision.py` | flotador, anzuelo dorado, línea roja, toast, HUD | ⚠️ parcial |
| Recobrado | `src/petit/fishing.py` | `ReelController` portado de MaaPetit (timings PC) | ⚠️ sin validar en vivo |
| P01 semiauto | `src/petit/semiauto.py` (en curso) | Handoff manual→auto, estados, JSONL, frames de evento | ⚠️ en desarrollo |
| Diagnóstico | `artifacts/`, `logs/`, `docs/` | capturas, bursts, runs, docs 03/04 | ✅ parcial |
| Coordenadas | ROIs fraccionarias | 1024×640, 16:10 | ✅ |

Métricas del enlace (docs/04, medidas reales):

| Métrica | Valor |
|---|---|
| RTT Tailscale | 176–222 ms (mediana ≈207 ms) |
| Captura | 1024×640 @12 fps, 900 kbps |
| fps decodificados | 7,2–12,0 |
| Intervalo mediano de frames | 124 ms (p90 335 ms) |
| Deriva `wall−pts` | −0,02…0,1 s |
| Arranque scrcpy | 4,5–7,3 s |
| `fish_det.onnx` | 34 ms (p90 42 ms) |
| `coastal_seg.onnx` | 15–18 ms |
| `reticle_cls.onnx` | <0,1 s (carga) |
| Latencia toque→cambio visual | ≈700 ms (cota superior, incluye animación) |

`[VERIFICADO]` La captura 1024×640@12/900k es la única configuración medida sin
acumulación de retraso; no debe cambiarse a ciegas.

---

## 2. Matriz de capacidades

Leyenda: ✅ existe y está validado; ⚠️ existe pero parcial/sin validar; ❌ no
existe; — no aplica.

| Capacidad | `petit-automation` | MaaFramework | ALAS | MaaPetit |
|---|---|---|---|---|
| Captura persistente H.264 | ✅ scrcpy propio | ⚠️ MinicapStream (lossy); resto por captura | ✅ scrcpy + PyAV | ✅ Win32 FramePool |
| Captura ADB universal | ❌ | ✅ muchos métodos | ✅ muchos métodos | — |
| Benchmark de captura | ❌ | ✅ `speed_test` | ✅ `run_simple_screenshot_benchmark` | ❌ |
| Touch persistente | ✅ scrcpy control | ✅ MaaTouch/Minitouch | ✅ MaaTouch/Minitouch/scrcpy | — (Win32) |
| Timing device-side (`w ms`) | ❌ | ❌ (no lo usa) | ✅ MaaTouch `w`/sync | ❌ (host) |
| Ack de inyección | ❌ | ❌ | ✅ `maatouchsync` | ❌ |
| Multitouch | ⚠️ pointer_id soportado, API de alto nivel single | ✅ contact 0–10 | ✅ minitouch/MaaTouch | — |
| Template matching | ✅ | ✅ | ✅ | ✅ |
| Feature matching | ❌ | ✅ SIFT/ORB/… | ❌ | ⚠️ (modelos) |
| Color matching | ✅ HSV | ✅ | ✅ | ✅ |
| ONNX classify/detect | ✅ `fish_det` | ✅ YOLOv8/v11 | ❌ (solo OCR) | ✅ |
| OCR | ❌ | ✅ PP-OCR | ✅ cnocr/MXNet | ✅ PP-OCR |
| Pipeline/estado declarativo | ❌ | ✅ | ❌ (imperativo + page graph) | ❌ (CustomAction) |
| Page graph / navegación UI | ❌ | ❌ | ✅ | ⚠️ (mapa/nav) |
| Recuperación de popups | ⚠️ mínimo | ✅ `on_error`/`jump_back` | ✅ `ui_additional` | ✅ handlers |
| Detección de bloqueo | ❌ | ⚠️ timeouts | ✅ 60/180 s + click record | ⚠️ parcial |
| Scheduler 24/7 | ❌ | ❌ (solo task queue) | ✅ next_run + 3 fallos | ❌ (UI) |
| Error bundle | ⚠️ JSONL/frames | ✅ eventos | ✅ N frames + log | ✅ FailureEvidence |
| Navegación costera | ❌ | ❌ | ⚠️ mapas/campaña | ✅ |
| Comida/inventario | ❌ | ❌ | ✅ | ✅ |
| Licencia para nuestro uso | propia | **LGPL-3.0** | **GPL-3.0** | **AGPL-3.0** |

---

## 3. Comparación cuantitativa/cualitativa

### 3.1 Captura

- **Nuestra**: H.264 1024×640@12, 900 kbps, sin deriva, 4,5–7,3 s de arranque,
  frame más reciente sin acumulación. Es la mejor opción para Tailscale.
- **MaaFramework**: `AdbController` lanza `adb` por captura; en local es
  aceptable, en 207 ms RTT es inviable para 12 fps. `MinicapStream` es continuo
  pero lossy y con compatibilidad baja.
- **ALAS**: scrcpy + PyAV, conceptualmente igual a nosotros; su benchmark elige
  el método. Usa scrcpy 1.20 (más antiguo).
- **MaaPetit**: FramePool de Windows, no aplica a Android.

**Decisión:** mantener nuestra captura. No adoptar `AdbController` para P01.

### 3.2 Control y timing

- **Nuestra**: socket scrcpy persistente; DOWN/UP con `sleep` en el host. La
  latencia de ida (~100 ms) y el jitter de frames (p90 335 ms) afectan a holds
  de 45–160 ms.
- **ALAS**: MaaTouch `send_sync` con `w` device-side; hold exacto aunque la red
  tenga jitter. Es la referencia para corregir el rojo del sedal.
- **MaaFramework**: MaaTouch/Minitouch sin `w`; el timing sigue siendo del host.
- **MaaPetit**: `set_left_hold` + `sleep` en Windows; no aplica.

**Decisión:** mantener scrcpy para taps/swipes; añadir un canal MaaTouch
(Apache-2.0) con `w ms` para holds cortos. Es la mejora de mayor impacto.

### 3.3 Visión

- **Nuestra**: `fish_det` y `reticle_cls` funcionan; `android_vision` tiene
  bite/red/bobber/toast. Falta OCR, feature matching, HUD state robusto.
- **MaaFramework**: template/feature/color/OCR/NN completos; `NeuralNetworkDetect`
  es compatible con `fish_det` en principio; OCR PP-OCR listo.
- **ALAS**: template/color/OCR muy optimizado para su juego; OCR MXNet pesado.
- **MaaPetit**: la mejor colección de algoritmos para *Petit Planet* (bite, red,
  catch, food, coastal); AGPL.

**Decisión:** mantener nuestros modelos; portar mejoras de MaaPetit; evaluar
MaaFramework para OCR/NN si queremos pipeline.

### 3.4 Estado, recuperación y ejecución prolongada

- **Nuestra**: `semiauto` tiene una máquina de estados lineal, pero sin grafo de
  páginas, sin handlers de popups, sin scheduler, sin detección de bloqueo.
- **MaaFramework**: pipeline con `next`/`on_error`/`timeout`/`jump_back`/anchors,
  event sinks; buen motor de estado, pero no un scheduler de tareas 24/7.
- **ALAS**: page graph + `ui_additional` + scheduler + stuck detection + error
  bundle; el mejor modelo de robustez 24/7, pero GPL y 1280×720.
- **MaaPetit**: handlers específicos de *Petit Planet* (llamada, amistad, mapa,
  nueva captura, comida), `FailureEvidence`; el mejor conocimiento del juego.

**Decisión:** construir un `PetitEngine` propio con page graph + handlers +
scheduler, inspirándonos en ALAS/MaaFramework. No copiar código GPL/AGPL.

### 3.5 Licencias

| Proyecto | Licencia | Qué permite | Qué exige |
|---|---|---|---|
| MaaFramework | LGPL-3.0 | enlazar como biblioteca, uso comercial | compartir modificaciones de la biblioteca; avisos |
| ALAS | GPL-3.0 | estudiar, ejecutar | distribuir derivados bajo GPL-3.0 |
| MaaPetit | AGPL-3.0-only | estudiar, ejecutar | distribuir derivados bajo AGPL, incluido uso en red |
| MaaTouch | Apache-2.0 | usar/modificar, uso comercial | avisos de licencia/cambios |
| Nuestro proyecto | — | — | decidir antes de incorporar código |

**Decisión:** no copiar código de ALAS/MaaPetit. Reutilizar MaaTouch (Apache-2.0)
y MaaFramework (LGPL, enlace dinámico). Documentar todas las fuentes.

---

## 4. Brechas priorizadas

| # | Brecha | Impacto en P01 | Impacto futuro | Prioridad |
|---|---|---|---|---|
| G1 | Timing host-side (sin `w` device-side) | **Alto**: rojo de 45–160 ms, línea se rompe | Alto | **P0** |
| G2 | HUD/estado del minijuego poco robusto | **Alto**: falso idle, recast, no detecta fin | Alto | **P0** |
| G3 | Resultado de captura sin evidencia (toast/OCR) | **Alto**: no saber si fue captura/escape | Alto | **P0** |
| G4 | `detect_red_line` incompleto (`ignore_segments`, lock, ROI) | **Alto**: falsos rojos/rojos perdidos | Medio | **P0** |
| G5 | Sin OCR español | Medio: nombres, “sin fuerza”, “se escapó” | Alto | P1 |
| G6 | Sin page graph/popups | Medio: bloqueos por diálogos | **Alto** | P1 |
| G7 | Sin scheduler/24/7 | Bajo en P01 | **Alto** | P2 |
| G8 | Sin detección de bloqueo | Medio: bucles | **Alto** | P1 |
| G9 | Sin navegación/comida/inventario | — | **Alto** | P2/P3 |
| G10 | Sin motor de estado general | Medio | **Alto** | P1/P2 |

---

## 5. Qué no reemplazar

- **Captura scrcpy**: es el activo más valioso y está medido. MaaFramework/
  ALAS no ofrecen nada mejor para Tailscale.
- **Modelos ONNX**: `fish_det`, `coastal_seg`, `reticle_cls` ya están validados
  (docs/03/04). Cambiar de motor de inferencia solo si se mide una mejora.
- **Socket de control scrcpy**: funciona para taps/swipes; añadir MaaTouch para
  timing fino, no sustituirlo.
- **ROIs fraccionarias**: permiten 1024×640 y 1600×1000 sin recalibrar; no
  volver a coordenadas fijas 1280×720.

---

## 6. Decisión construir vs reutilizar

| Necesidad | Opción A (construir) | Opción B (MaaFramework) | Opción C (ALAS) | Recomendación |
|---|---|---|---|---|
| Captura | ya construida | AdbController | scrcpy | **A** (mantener) |
| Control fino | MaaTouch `w` | MaaTouch sin `w` | MaaTouch sync | **A + MaaTouch** |
| Estado/pipeline | `PetitEngine` | pipeline JSON | page graph | **A** corto plazo; **B** spike P03 |
| OCR | PP-OCR ONNX | PP-OCR integrado | cnocr | **B** o **A** con PP-OCR |
| NN | ya construida | NN detect | — | **A** (ya funciona) |
| Navegación | portar ideas | — | page graph | **A** con ideas de MaaPetit/ALAS |
| Comida/inventario | portar ideas | — | OCR/UI | **A** con ideas |
| Scheduler | `PetitEngine` | no tiene | scheduler | **A** con ideas ALAS |
| Diagnóstico | JSONL/eventos | event sinks | error bundle | **A** con esquema MaaFramework + bundle ALAS |

`[HIPÓTESIS]` El “coste” de MaaFramework completo (compilar/enlazar LGPL, ABI,
agent, pipeline, custom controller) es mayor que construir un motor Python
delgado para P01.5–P02. MaaFramework se justifica cuando necesitemos pipeline
declarativo, OCR/NN integrados y eventos; ahí conviene un spike controlado.

---

## 7. Riesgos

| Riesgo | Probabilidad | Impacto | Mitigación |
|---|---|---|---|
| Contaminación AGPL/GPL | Alta si se copia | Legal | Solo ideas; MaaTouch Apache-2.0; MaaFramework LGPL dinámico |
| Timing host-side sigue rompiendo línea | Alta | Alto | MaaTouch `w`; validar con capturas |
| Falso idle durante minijuego | Alta | Alto | Clasificador de estado + toast + gauge |
| ABI de MaaFramework cambia | Media | Medio | Pin de versión; tests |
| MaaTouch no arranca en Android 16 | Media | Medio | Probar `app_process`; fallback scrcpy |
| Resolución 16:10 rompe ROIs | Media | Medio | ROIs fraccionarias; validar 1024×640 |
| Latencia/jitter de Tailscale | Alta | Alto | No usar sleeps fijos; device-side waits; watchdog |
| Sobre-automatización (clics a ciegas) | Media | Alto | `auto_up`, STOP, límites, estados desconocidos → abortar |

---

## 8. Conclusión

Nuestra arquitectura es **superior en captura** y **suficiente en visión**, pero
**inferior en timing, estado, recuperación y ejecución prolongada**. La mejora
más rentable no es adoptar un framework completo, sino:

1. Añadir timing device-side (MaaTouch `w`).
2. Robustecer el estado del minijuego y el resultado (toast/OCR).
3. Portar las mejoras recientes de línea roja de MaaPetit.
4. Construir un `PetitEngine` delgado con page graph, handlers y scheduler.
5. Evaluar MaaFramework como orquestador híbrido en P03, no en P01.