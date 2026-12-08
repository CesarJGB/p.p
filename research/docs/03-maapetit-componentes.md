# 03 — MaaPetit: componentes reutilizables para Android

**Snapshot:** `46f9914938693a2c1cf837feaf9c1f2c43732d08` (`v0.2.2-4-g46f9914`,
2026-12-08). **Licencia: AGPL-3.0-only.** Referencia local en
`~/petit-automation/research/MaaPetit` (solo lectura). No se modificó.

MaaPetit es la implementación de referencia más cercana a nuestro problema: un
agente de MaaFramework que juega *Petit Planet* en Windows, con pesca en tres
modalidades, navegación costera, comida, inventario y diagnóstico. Su código es
AGPL: **no se puede copiar a `petit-automation` sin aceptar AGPL**. Lo que sí se
puede hacer es reutilizar **modelos, plantillas, constantes y algoritmos**
respetando las licencias de cada artefacto, o **reimplementar** las ideas.

---

## 1. Arquitectura de MaaPetit

```
interface.json (MaaFramework Project Interface V2, Win32)
  └── agent/main.py  → AgentServer (Python)
        ├── agent/action/fishing.py          CustomAction "maapetit.fishing"
        ├── agent/action/coastal_fishing.py  CustomAction "maapetit.coastal_fishing"
        ├── agent/action/cooking.py, daily_tasks.py, start_game.py, close_game.py…
        └── agent/recognition/ui_template.py CustomRecognition
```

`[VERIFICADO]` `agent/main.py` importa los módulos de acción y arranca
`AgentServer.start_up(socket_id)`; MaaFramework (v5.14.2) aporta el controller
Win32 (`FramePool`), la captura, los recursos y el ciclo de vida del task.
`interface.json` declara `"type": "Win32"`, `screencap: FramePool`, y el agente
`./python/python.exe -u ./agent/main.py`.

`[VERIFICADO]` La lógica de pesca **no está en un pipeline JSON**: está en un
`CustomAction` Python (`FishingAction`, `agent/action/fishing.py:89`) que se
ejecuta dentro del AgentServer y hace su propio bucle. El pipeline solo tiene un
nodo `MaaPetit_Fishing` con `custom_action` y parámetros (`tasks/Fishing.json`).
Esto valida el patrón “pipeline para la entrada + CustomAction para el bucle de
tiempo real”.

---

## 2. Inventario de componentes

### 2.1 Runtime y geometría

| Componente | Archivo | Qué hace | Acoplamiento |
|---|---|---|---|
| `Runtime` | `agent/daily/runtime.py` | Envuelve `context` de MaaFramework: `capture`, `click`, `move`, `swipe`, `scroll`, `press_key`, `ocr`, `find_text`, `sleep`, `stopped`, `display_profile`, `ui` | MaaFramework + Win32 |
| `GameViewport` / `GameView` | `agent/game_view.py` | Normaliza la captura a 1280×720; soporta ventana 16:9 y fullscreen 16:10 con barras negras; mapea coordenadas de vuelta a la captura | OpenCV/NumPy |
| `DisplayProfile` | `agent/game_view.py:16` | `WINDOWED` / `FULLSCREEN`; `require_game_frame` valida tamaño/ratio y detecta barras | — |
| `GameKeys` / `Binding` | `agent/game_keys.py` | Abstrae teclas/ratón y permite reasignar | Win32 |
| `task_control` | `agent/task_control.py` | `task_time.monotonic`, `active_session`, parada cooperativa | — |
| `diagnostics.FailureEvidence` | `agent/diagnostics.py` | Buffer de 1 frame + 24 observaciones; guarda evidencia solo al fallar; enmascara UID | OpenCV |
| `FishingSessionTracker` | `agent/fishing_stats.py` | Estadísticas por sesión: casts, catches, gold, eats, timeouts, nombres | — |
| `FishingStopController` | `agent/fishing_stop.py` | Límites de capturas/tiempo; excluye pausas por pérdida de foco | — |

`[VERIFICADO]` `GameViewport.normalize()` recorta la barra superior/negro y
reescala a 1280×720; `to_capture()` mapea de vuelta. Nuestro port Android usa
ROIs fraccionarias en `android_vision.py`, lo que evita normalizar la imagen
completa, pero perdemos la ventaja de reutilizar plantillas 1280×720 directamente.
`[HIPÓTESIS]` Un `GameViewport` equivalente para 1024×640 (16:10) permitiría
reutilizar las ROIs de MaaPetit con un factor de escala y reducir el trabajo de
calibración.

### 2.2 `FishingVision` (pesca)

`agent/fishing_vision.py` (≈2.330 líneas) es el núcleo. Funciones/clases clave:

| Función / clase | Línea | Qué aporta | Android |
|---|---:|---|---|
| `BITE_SCALES`, `BITE_CC_THRESHOLD=0.78`, `BITE_SQ_THRESHOLD=0.70` | 528-534 | Pirámide de escalas y umbrales del anzuelo dorado | Reutilizable; ya validado en Android (bite cc 0.93 en una ejecución P01 registrada) |
| `FishingVision.detect_bite` | 790 | Prefiltro dorado a media resolución + `TM_CCOEFF_NORMED` + `TM_SQDIFF_NORMED` multiescala; fallback coarse-to-fine cuando hay mucha arena dorada | Reutilizable; nuestro `android_vision.detect_bite` es un port parcial sin fallback |
| `FishingVision.detect_red_line` | 1032 | 5 máscaras HSV + HoughLinesP + grosor/cresta bilateral + continuidad 9 bins + `ignore_segments` | Port parcial en `android_vision.py`; faltan `ignore_segments` y `RoundLineLock` |
| `RoundLineLock` | 638 | Fija una región around la línea tras 2 observaciones compatibles; evita falsos rojos en el resto del agua | **No portado**; alto valor para Android |
| `_segments_match_static_bg` | 614 | Compara un segmento con un fondo estático aprendido durante el izado blanco | **No portado** |
| `run_reel_loop` | 1479 | Máquina de recobrado: hold inicial 1.10 s; rojo 160 ms hold / 45 ms release; heartbeat HDR; `line_lock`; `toast` buffer; idle HUD; diálogo | Port parcial en `src/petit/fishing.py` y `semiauto.py`; faltan varias guardas |
| `score_catch_toast_frame` | 225 | Score barato del toast izquierdo de captura | Nuestro `android_vision.score_catch_toast` es una adaptación; umbral sin calibrar |
| `recognize_catch_info` | 396 | OCR del nombre/rareza desde diálogo o toast | **No portado**; requiere OCR español |
| `is_idle_hud` | 1268 | `Tab` visible o icono de caña idle | Nuestro equivalente: panel de herramienta crema; más frágil en el minijuego |
| `ensure_fishing_rod_equipped` | 2195 | Abre rueda de herramientas, busca el slot de caña, selecciona, verifica | **No portado**; el botón de herramienta ya está localizado en Android |
| `retract_cast_and_wait` | 1396 | Clic para retractar, espera HUD idle, evita re-cast | Parcial en `fishing.py` |
| `dismiss_fishing_blocking_popup` | 2111 | Cierra llamada entrante, resumen de amistad, mapa, overlays | **No portado**; necesario para 24/7 |
| `detect_incoming_call_popup` | 1867 | Detecta cápsula de llamada entrante | **No portado** |
| `detect_friend_summary_popup` | 1972 | Detecta resumen de amistad | **No portado** |
| `is_map_overlay_frame` | 2030 | Detecta mapa abierto | **No portado** |

`scores`/umbrales: `[VERIFICADO]` los valores están calibrados sobre 1280×720
PC. En Android, la UI se renderiza a 2800×1752 y capturamos 1024×640; la escala
relativa es ~0.8, pero los iconos móviles pueden tener otro tamaño. Nuestro
`detect_bite` ya usa una pirámide 0.6–2.5 y funcionó; el resto de umbrales hay que
validarlos.

### 2.3 `CoastalVision` y modelos (P02)

| Componente | Archivo | Qué hace |
|---|---|---|
| `FishDetectorAI` | `agent/coastal_ai.py` | YOLOv8n 640×384, 2 clases: pez normal / pez dorado; ORT CPU con fallback `cv2.dnn`; water gate 22 px; HUD mask; NMS |
| `CoastalSegmenterAI` | `agent/coastal_ai.py` | MobileNetV2-FPN 320×192, 3 clases: tierra / océano / madera; máscara de océano y muelle |
| `ReticleClassifier` | `agent/coastal_ai.py` | 4 clases `none/miss/solid/red` sobre crop 192×144 → 96×96 |
| `detect_fish_shadows` | `coastal_vision.py:1805` | Combina modelo + máscara de océano + filtros de agua/HUD/pier + fallback heurístico |
| `detect_cast_reticle` | `coastal_vision.py:2997` | Detecta el indicador de lanzamiento (blanco sólido/discontinuo, rojo en tierra), con coarse-to-fine, anillo elíptico y refinamiento |
| `aim_and_cast_reticle` | `coastal_vision.py:3232` | Servo proporcional: mantiene LMB, mueve el ratón, clasifica el retículo, suelta en `solid`, cancela en `red`/`miss` |
| `analyze_coastline`, `extract_shore_features`, `segment_open_ocean` | `coastal_vision.py` | Segmentación de costa, rasgos de orilla, lado del océano |
| `detect_ocean_side` | `coastal_vision.py:1270` | `left`/`right` para la patrulla |

`[VERIFICADO]` Los tres modelos están en `resource/model/` y nuestro proyecto ya
los ha usado (`fish_det.onnx`, `coastal_seg.onnx`, `reticle_cls.onnx`; ver
`docs/03-port-maapetit.md`). El preprocesado de MaaPetit es reutilizable; la
diferencia principal es el **mapeo de entrada**: en PC el ratón mueve el
retículo; en Android el dedo se satura y hay que rotar la cámara.

### 2.4 Comida, inventario y estado

| Componente | Archivo | Qué hace | Android |
|---|---|---|---|
| `FoodVision` | `agent/food_vision.py:432` | Detecta HUD `[Z]`, hambre 0, slot configurado/vacío, toast “sin fuerza”; sin OCR | ROIs 1280×720; adaptar a 16:10 |
| `perform_safe_eat` | `agent/food_vision.py:170` | Pulsa Z, espera animación, detecta “¿seguro que quieres comer?” y cancela; evita comer durante picada | Reutilizable como idea; teclas → toque Android |
| `dismiss_overeat_confirm` | `agent/food_vision.py:123` | Cancela el diálogo de sobrecomida por OCR/botón/Esc | Requiere OCR español o botón |
| `FishingStopController` | `agent/fishing_stop.py` | Límite de capturas/tiempo, excluye pausas | Directamente reutilizable (Python puro) |
| `FishingSessionTracker` | `agent/fishing_stats.py` | Conteo por pez, gold, eats, timeouts | Reutilizable |
| `claim_assist` | `agent/claim_assist.py` | Reclama “huellas”/colecciones | Opcional, no P01 |

`[VERIFICADO]` `FoodVision` es **cero OCR** y <0,2 ms; usa plantillas y máscaras
de color. Es un buen ejemplo de cómo resolver el HUD sin modelos generativos.

### 2.5 Navegación (P03)

| Componente | Archivo | Qué hace |
|---|---|---|
| `ForegroundInput` | `agent/navigation/controller.py:77` | Entrada Win32 (SendInput/PostMessage), hold de teclas, release seguro |
| `relative_camera` | `controller.py:1017` | Movimiento relativo de cámara; `swipe_controller`, `scroll_controller` |
| `BeaconNavigator` | `agent/navigation/beacon_nav.py:550` | Navegación 3D por *visual servoing* al beacon `◎` del mapa; sprint, salto, desatasco, evita océano |
| `SmoothTurnServo` | `agent/navigation/smooth_turn.py:81` | Giro de 180° en S, con rollback y verificación de océano |
| `map_return` | `agent/navigation/map_return.py` | Abre el mapa, localiza al jugador, camina hacia la costa, cierra el mapa |
| `coastal_fishing` | `agent/action/coastal_fishing.py` | Patrulla costera, detección de peces, aim, cast, takeover, giro, comida,避障 |

`[VERIFICADO]` `coastal_fishing` es la pieza más compleja: docstring de ~40
líneas describe pitch lock, patrol por *pure pursuit*, spot & aim, takeover,
stall turnaround, pier bypass. Es la referencia para P03, pero **no se debe
portar tal cual**: el input es teclado/ratón y las ROIs son 1280×720.

### 2.6 Diagnóstico y telemetría

- `FailureEvidence` (`agent/diagnostics.py`): un frame recordado + deque de 24
  observaciones; `save(stage, reason, ...)` guarda JPEG + JSON en
  `debug/on_error` solo al fallar; enmascara UID; no captura ni envía input
  durante el fallo.
- `diagnostic_image`: recorta/enmascara; `save_image` atómico con UUID.
- `fishing_stats` y `telemetry`: métricas de casts/catches/eats/timeouts;
  `record_task_metrics` y `record_perf_sample`.
- `CoastalSampleCollector`: muestras visuales anónimas (opt-in) para mejorar
  modelos; no es necesario para nosotros.
- `message_log`: escribe logs y los muestra en la UI.

`[VERIFICADO]` Este enfoque es exactamente lo que pide nuestro modo diagnóstico:
**no grabar todo**, sino un buffer acotado y evidencia al fallar. Nuestro
`semiauto.RunRecorder` guarda eventos + frames de evento, pero no tiene un
buffer de “últimos N frames” ni un paquete de error unificado.

---

## 3. La máquina de pesca de MaaPetit en detalle

### 3.1 Flujo fijo (`FishingAction.run`)

`[VERIFICADO]` `agent/action/fishing.py:185-960`:

1. **Preflight / comida**: `FoodVision.inspect`; si hambre 0 y `auto_eat`,
   `_try_fallback_eat`; si no hay comida, parar seguro.
2. **Equipar caña**: `ensure_fishing_rod_equipped` (si no está equipada).
3. **Lanzar**: hold de `cast_hold` (0.35 s por defecto) y release; confirmar que
   el `Tab` desaparece (`cast_confirm_deadline` 2.2 s). Si no, detectar
   “no stamina”/“reject cast”.
4. **Esperar picada**: `vision.detect_bite` cada ~0.06 s; timeout 18 s; si el
   `Tab` vuelve 3 frames, el lanzamiento se canceló; detectar diálogo temprano.
5. **Recobrar**: `run_reel_loop(reel_timeout=45)`.
6. **Resultado**:
   - `new_catch`: diálogo de nueva especie; pulsar “skip” hasta 8 veces;
     OCR de nombre/rareza; estadísticas.
   - `caught`: comprobar `is_line_snap_after_reel` (toast central con keywords);
     si no hay snap, contar captura; OCR del toast; estadísticas.
   - `focus_lost`/timeout: fallo, release.
7. **Loop**: siguiente cast; stop por capturas/tiempo/bolsa llena/comida.

### 3.2 Constantes de recobrado

`[VERIFICADO]` `agent/fishing_vision.py:540-560`:

| Constante | Valor | Significado |
|---|---:|---|
| `INITIAL_LIFT_HOLD_S` | 1.10 s | hold incondicional tras la picada (hookset) |
| `RED_HOLD_S` | 0.16 s | hold máximo continuo en rojo |
| `RED_RELEASE_S` | 0.045 s | release para resetear el timer de snap |
| `RED_CLEAR_CONFIRM_FRAMES` | 1 | un frame limpio basta |
| `_RED_ENTRY_MIN_HOLD_S` | 0.08 s | evita doble flush por flicker |
| `_RED_EVENT_DEBOUNCE_S` | 0.35 s | debounce de eventos rojos |
| `HDR_HEARTBEAT_HOLD_S` | 0.48 s | hold máximo del heartbeat |
| `HDR_HEARTBEAT_RELEASE_S` | 0.045 s | release del heartbeat |
| `reel_timeout` | 45 s | timeout de recobrado |

`[VERIFICADO]` La mecánica documentada: tirar en rojo acelera el recobrado
(0.25–1.30 m/s), pero **entrada continua durante 0.80 s en rojo rompe la línea**;
cualquier frame sin input resetea el timer y desbloquea la salida del estado rojo.
Por eso MaaPetit mantiene 160 ms de hold / 45 ms de release (~78% duty) y hace un
flush inmediato al entrar en rojo si ya llevaba ≥80 ms.

`[VERIFICADO]` Historia importante en `CHANGELOG.md` y commits:

- `4c82f2e`: introduce `RED_HOLD_S`/`RED_RELEASE_S`, heartbeat HDR y flush de
  entrada; antes era un pulsed-tap más lento.
- `e777b5c`: amplía `RED_LINE_ROI` de `(267,200,920,233)` a
  `(80,100,1120,480)` y añade fallback a ROI completo cuando la región fijada no
  encuentra la línea; cambia el heartbeat a **universal** (no solo HDR) para
  cubrir líneas cortas/ocluidas/ángulos extremos.
- `5b66671`: revierte el heartbeat universal a **solo HDR** porque provocaba
  recasts tras captura/idle; añade `_is_idle_hud` antes de cada re-press,
  `detect_reticle` para abortar si se empieza a apuntar desde idle, y
  `retract_cast_and_wait` con verificación de idle.
- `0bf2e37`: máscaras HSV más estrictas y `flank_red_hits` para rechazar ropa
  roja, arena mojada y puentes.
- `84a7456`: cresta bilateral de rojeza + supresión de línea blanca durante el
  izado + `ignore_segments` + `RoundLineLock`.
- `e777b5c`/`84a7456`: soporte de líneas cortas (<130 px) con umbrales de grosor
  y bins distintos.

`[VERIFICADO]` `run_reel_loop` actual (líneas 1479-1837) incluye:

- `RoundLineLock` para fijar la región de la línea.
- `bg_ignore_segments` aprendidos en 0.35–0.95 s (línea blanca del hookset).
- `line_lock.observe(red_seg)` y fallback a ROI completo.
- `_flush_and_rehold` que, tras el release, captura un frame y comprueba
  diálogo/idle antes de volver a pulsar.
- Buffer de toasts (`toast_scored`, `recent_frames`) durante el recobrado para
  OCR posterior.
- `detect_dialogue` y `detect_reticle` opcionales.
- `outcome` `caught` / `new_catch` / `focus_lost` / `timeout` / `stopped`.

`[VERIFICADO]` `is_idle_hud` usa `Tab` visible o icono de caña idle; en Android
no existe `Tab`, y nuestro `tool_panel` puede dar falso positivo durante el
minijuego lateral (ver doc 05).

### 3.3 Resultado y OCR

- `CATCH_TOAST_ROI = (64, 386, 236, 52)` y `CATCH_TOAST_STACK_ROI` (1280×720):
  toast izquierdo con icono circular + nombre blanco; aparece ~1.7–2.1 s antes de
  que vuelva el `Tab` y dura ~0.85–0.95 s.
- `DIALOGUE_TEXT_ROI = (370, 540, 530, 128)`: burbuja de nueva especie.
- `LINE_SNAP_KEYWORDS`: “鱼线断了”, “鱼线崩断”, “断线”, “鱼跑了”, “逃走了”,
  “脱钩”.
- `BAG_FULL_KEYWORDS`, `NO_STAMINA_KEYWORDS`, `REJECT_CAST_KEYWORDS`.
- `extract_catch_info`: regex + catálogo de peces + rareza “焕彩”.

`[VERIFICADO]` Nuestro `android_vision.score_catch_toast` es una adaptación de
color/edge, pero sin OCR ni umbral calibrado. Para español necesitamos un
diccionario/OCR distinto; los keywords de MaaPetit no sirven.

### 3.4 Comida

- `FOOD_Z_ROI`, `HUNGER_ZERO_ROI`, `FOOD_SLOT_ROI`, `LOW_STAMINA_TOAST_ROI`,
  `OVEREAT_*` (1280×720).
- `FoodVision.inspect` devuelve `FoodStatus(hud_visible, hunger_zero,
  food_configured, empty_slot_score, ...)`.
- `perform_safe_eat` comprueba `pre_eat_ready_fn` (no usar herramienta, no mapa,
  no diálogo, no popup), pulsa Z, espera la animación, detecta saciedad y cancela.
- `MAX_EAT_ATTEMPTS = 2`.

`[VERIFICADO]` Los ROIs son 1280×720; en Android 1024×640 hay que reescalar y
validar el HUD (el juego está en español; los textos cambian).

---

## 4. Compatibilidad Android: matriz de decisión

| Componente | ¿Funciona en Android? | Decisión |
|---|---|---|
| Modelos `fish_det`, `coastal_seg`, `reticle_cls` | Sí, ya probados en docs/03/04 | **Reutilizar** |
| Plantilla `bite_icon.png` + pirámide | Sí, bite real detectado en P01 | **Reutilizar/validar** |
| `cast_bobber_hit/miss.png` | Parcial; el retículo Android es distinto | **Adaptar** |
| `detect_red_line` (HSV/Hough/cresta) | Sí, validado en frames reales | **Portar completo** (faltan `ignore_segments`, `RoundLineLock`) |
| `run_reel_loop` | Concepto sí; input Win32 no | **Reimplementar** sobre touch Android + timing device-side |
| `FoodVision` | Concepto sí; ROIs no | **Adaptar** |
| `ensure_fishing_rod_equipped` | Concepto sí; teclado/rueda no | **Adaptar** a toque |
| `BeaconNavigator` | No (WASD/ratón) | **Estudiar** para P03 |
| `SmoothTurnServo` | Algoritmo sí; input no | **Reimplementar** para cámara táctil |
| `GameViewport` 16:10 | Concepto sí | **Adaptar** a 1024×640 |
| `FailureEvidence` | Python puro | **Reutilizar idea** |
| `FishingStopController` | Python puro | **Reutilizar** |
| `recognize_catch_info` | Depende de OCR chino | **Reimplementar** español |
| `dismiss_fishing_blocking_popup` | Depende de UI PC | **Reimplementar** para Android |

---

## 5. Qué copiar, qué reimplementar y qué evitar

### Copiar/ajustar (respetando licencias)

- Constantes de timing y mecánica del sedal (son hechos del juego, no código
  creativo; aun así, documentar la fuente).
- Modelos ONNX y plantillas, si su licencia lo permite (ver
  `THIRD_PARTY_NOTICES.md`; el `bite_icon.png` viene de XXB GPL-3.0 según ese
  documento, así que **no es seguro redistribuirlo** sin revisar).
- Umbrales/ROIs como punto de partida, no como verdad.

### Reimplementar (código propio)

- Bucle de recobrado con input Android.
- HUD idle/estado de minijuego específico de Android.
- OCR español.
- Navegación táctil.
- Comida/inventario Android.
- Diagnóstico/eventos.

### Evitar

- Copiar `agent/action/fishing.py` o `fishing_vision.py` (AGPL).
- Copiar `maatouchsync` de ALAS (GPL).
- Usar `interface.json`/pipeline Win32 tal cual; las ROIs y acciones no aplican.
- Asumir que los tiempos de PC funcionan en Android (ver doc 05).

---

## 6. Conclusión

MaaPetit es la **mejor fuente de algoritmos y modelos** para nuestra pesca, pero
no es portable directamente: su capa de entrada es Win32, sus ROIs son 1280×720
y su HUD es el de PC. La estrategia correcta es:

1. Reutilizar modelos/plantillas/constantes.
2. Reimplementar la lógica de estado y el control táctil en Android.
3. Portar las **mejoras recientes** de la línea roja (`RoundLineLock`,
   `ignore_segments`, cresta bilateral, ROI ampliada) que nuestro port actual no
   tiene.
4. Adoptar `FailureEvidence`/`FishingStopController` como patrones de
   observabilidad y parada segura.