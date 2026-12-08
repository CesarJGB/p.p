# 05 — Mejoras concretas para la pesca (P01.5 / P02)

Este documento responde a la pregunta: **¿qué cambios tienen más probabilidad de
convertir “enganchamos un pez” en “capturamos un pez de forma repetible” en
Android?** Se basa en la mecánica documentada por MaaPetit, en las medidas de
nuestro enlace (docs/04) y en el código actual. No se ejecutaron pruebas nuevas
sobre la tablet.

---

## 1. Diagnóstico de los fallos actuales

La fase P01 en curso ha llegado al **enganche** (bite detectado, recobrado
iniciado) pero falla durante el minijuego, con rotura de línea. Los candidatos,
por orden de impacto:

| # | Fallo | Causa probable | Evidencia |
|---|---|---|---|
| F1 | La línea se rompe en rojo | Release/hold host-side con jitter; ROI de rojo incompleta; falsos negativos | Mecánica 0,80 s; docs/04 p90 335 ms; MaaPetit `e777b5c`/`84a7456` |
| F2 | El recobrado termina antes de tiempo (falso idle) | `is_idle` se dispara con UI del minijuego lateral (medidor de tensión), no con el HUD real | Nuestro `tool_panel` solo mira crema en una ROI; MaaPetit usa `Tab`+icono |
| F3 | No se sabe si hubo captura o escape | Solo se comprueba idle; no hay toast/OCR/diálogo | MaaPetit `is_line_snap_after_reel` + toast OCR |
| F4 | El pez se escapa tras el enganche | Timing de hookset/rojo; frames obsoletos | 124 ms mediana, p90 335 ms; 1.10 s hold |
| F5 | No hay retorno seguro tras el resultado | No se cierra diálogo/popup; la línea queda echada | MaaPetit `dismiss_fishing_blocking_popup` |
| F6 | El lanzamiento cae lejos del pez | Apuntado con dedo saturado | docs/04; P02 |

---

## 2. Línea roja: qué hace MaaPetit y qué nos falta

### 2.1 Mecánica del juego

`[VERIFICADO]` `agent/fishing_vision.py:540-560` documenta:

- En estado rojo, entrada continua durante **0,80 s** rompe la línea.
- **Cualquier frame sin input** resetea el timer de snap y desbloquea la salida
  del estado rojo.
- Tirar en rojo acelera el recobrado (0,25–1,30 m/s), así que no conviene soltar
  todo el tiempo.
- Por eso: hold máximo 160 ms, release 45 ms (~78% duty); al entrar en rojo, si
  ya llevaba ≥80 ms, release inmediato.
- Un frame limpio basta para volver a hold (`RED_CLEAR_CONFIRM_FRAMES=1`).

### 2.2 Historia de las correcciones (importante)

`[VERIFICADO]` `CHANGELOG.md` y commits:

| Commit | Cambio | Lección |
|---|---|---|
| `4c82f2e` | 160/45 ms, flush de entrada, heartbeat HDR | El pulsed-tap antiguo era demasiado lento; el hold alto mejora el recobrado |
| `e777b5c` | ROI de rojo `(267,200,920,233)` → `(80,100,1120,480)`; fallback a ROI completo; heartbeat universal | La línea se mueve/acerca en rondas 2–3; una ROI estrecha pierde rojos |
| `5b66671` | Heartbeat universal → solo HDR; guardas anti-recast | El heartbeat universal provocaba re-cast tras captura/idle; hay que verificar idle antes de re-press |
| `0bf2e37` | Máscaras HSV estrictas + `flank_red_hits` | Ropa roja/arena mojada/puente producían falsos rojos |
| `84a7456` | Cresta bilateral + supresión de línea blanca + `ignore_segments` + `RoundLineLock` + líneas cortas | La verificación de dos lados rechaza gradientes; el fondo estático se aprende en el hookset |

### 2.3 Lo que tiene nuestro `android_vision.detect_red_line`

`[VERIFICADO]` `src/petit/android_vision.py:315-420`:

- 5 máscaras HSV (equivalentes a MaaPetit).
- `HoughLinesP(threshold=22, minLineLength=55, maxLineGap=16)`.
- `best_len >= 75`.
- `redness = R - max(G,B)` y crestas/flancos; grosor; bins.
- **Diferencias con MaaPetit actual**:
  1. No acepta `ignore_segments` ni `RoundLineLock`.
  2. La muestra de flancos se hace sobre la cuerda Hough, no sobre el **pico
     local** de rojeza (`peak_d`); en líneas curvas/close-range puede desviarse.
  3. La ROI es `WATER_ROI` (0.06,0.10,0.88,0.55) → y hasta 0.65; la línea del
     minijuego lateral puede bajar más (en la vista lateral llega al pez, a
     menudo y≈0.7).
  4. No hay supresión de la línea blanca del hookset ni aprendizaje de fondo.
  5. No hay soporte explícito de líneas cortas (<130 px) con umbrales distintos.

### 2.4 Propuesta de detector Android

`[HIPÓTESIS]` Una adaptación directa del algoritmo actual de MaaPetit debería
mejorar la detección sin cambiar de lenguaje:

1. **ROI**: `RED_LINE_ROI = (0.04, 0.06, 0.92, 0.80)` en 1024×640; recortar a
   los límites del frame. Esto cubre la línea desde la caña hasta el pez en la
   vista lateral y la vista normal. El coste de Hough crece con el área, pero
   sigue siendo ~5–15 ms.
2. **`ignore_segments`**: durante 0.35–0.95 s tras el enganche (línea blanca),
   muestrear el rojo de fondo (arena/puente/ropa) y guardar hasta 6 segmentos;
   luego rechazar cualquier segmento compatible (`_segments_match_static_bg`).
   En Android, el hookset es de 1.10 s; la ventana 0.35–0.95 s es válida.
3. **`RoundLineLock`**: tras 2 observaciones compatibles, fijar región alrededor
   de la línea (±110 px x, ±75 px y); buscar primero ahí; si falla, buscar en la
   ROI completa y resetear el lock; resetear al limpiar rojo.
4. **Pico local**: para cada muestra, buscar el máximo de `redness` en
   `d ∈ {0,±1,±2}` y usar ese punto (`pcx,pcy`) para grosor y flancos; así la
   curvatura no empuja un flanco dentro del halo.
5. **Líneas cortas**: si `best_len < 130`, usar `max_thickness=5.5`,
   `min_bin_px=4`, `min_active_bins=6`; si ≥130, `6.5/5/4` (ya está en MaaPetit).
6. **Dos lados**: mantener `median_ridges >= 45` y `flank_red_hits/hit <= 0.18`.
7. **Frescura**: solo evaluar rojo con frames cuyo `seq` sea nuevo y cuya edad
   relativa sea < ~250 ms; si el frame es viejo, no cambiar de estado, pero
   mantener el heartbeat (ver §3).

### 2.5 Falsos positivos que hay que cubrir en Android

`[HIPÓTESIS]` Los escenarios probables en la tablet:

- Puesta de sol/arena húmeda (gradiente rojo) → la cresta bilateral lo rechaza.
- Ropa roja del personaje/NPC → `flank_red_hits` y ROI fuera del personaje.
- Puente/madera del muelle → `ignore_segments`/`RoundLineLock`.
- Barra de tensión del minijuego (roja/naranja) → **no está en la ROI del agua**
  si la ROI es la mitad superior; si se amplía a 0.80, podría entrar. Hay que
  excluir la zona del gauge (esquina inferior derecha) de la ROI de línea.
- HUD de habilidad/objeto rojo → excluir por ROI/HUD mask.

**Recomendación:** definir una `HUD_MASK` para las esquinas y el borde inferior,
y limitar la ROI de línea al área de juego (excluyendo el gauge de tensión).

---

## 3. Timing: el problema real de Android

### 3.1 Por qué los tiempos de PC no funcionan

`[VERIFICADO]` Nuestro `hold_start`/`hold_end` envía DOWN y UP por el socket
scrcpy y hace `sleep` en el host (`src/petit/scrcpy.py:576-595`). En un enlace
con RTT ≈207 ms:

- El DOWN tarda ~100 ms en llegar; el UP también.
- El intervalo entre DOWN y UP en el dispositivo no es exactamente el `sleep`
  del host: depende del jitter/buffering TCP y del scheduler del dispositivo.
- Los frames que usamos para decidir llegan con 124 ms de mediana y p90 335 ms;
  un rojo puede aparecer y desaparecer entre dos frames.
- Un release de 45 ms puede convertirse en 20 ms o 200 ms en el dispositivo.

**Conclusión:** los tiempos de MaaPetit (160/45 ms) son correctos para el juego,
pero **no se pueden aplicar con sleeps del host** en Android/Tailscale.

### 3.2 Solución: batch con `w ms` device-side

`[VERIFICADO]` MaaTouch (Apache-2.0) implementa `w ms` en el dispositivo
(`ControlThread.TYPE_EVENT_WAIT` → `Thread.sleep(ms)`). ALAS lo usa para holds
exactos (`long_click_maatouch`: `down().wait(duration).commit()`), y su
`maatouchsync` añade un ack.

Propuesta de secuencia para un hold de 160 ms:

```text
d 0 895 490 1
w 160
u 0
c
```

Todo en **un solo write** al socket. El dispositivo ejecuta down, espera 160 ms
reales, up. La red solo afecta al momento de inicio, no a la duración.

Para un release de 45–70 ms:

```text
u 0
w 60
d 0 895 490 1
c
```

El dispositivo suelta, espera 60 ms, vuelve a pulsar. Es exactamente el “crisp
flush” que necesita el sedal, sin depender del host.

`[HIPÓTESIS]` Esta es la mejora con mayor probabilidad de eliminar la rotura de
línea. Requiere:

- Implementar un cliente MaaTouch (push del APK/dex, `app_process`, socket) o un
  daemon propio compatible con minitouch.
- Medir el coste de arranque y el consumo; MaaTouch es un proceso Java ligero.
- Fallback a scrcpy si MaaTouch no arranca (Android 16, permisos, `app_process`).

### 3.3 Heartbeat: universal vs adaptativo

`[VERIFICADO]` MaaPetit probó heartbeat universal (release 45 ms cada 480 ms) y
lo revirtió a **solo HDR** porque provocaba re-cast tras captura/idle
(`5b66671`). La causa: tras un release, el host re-pulsaba sin saber que el HUD
ya había vuelto a idle, iniciando un nuevo apuntado.

En Android, el heartbeat es una red de seguridad útil porque el detector de rojo
puede fallar, pero **debe ir acompañado de una guarda de idle/reticle fiable**.
Propuesta:

- **Heartbeat adaptativo**: solo si no hay frame fresco (<250 ms) o si el
  detector de rojo no ha visto nada en los últimos `X` ms con frames frescos;
  no un heartbeat ciego cada 450 ms.
- **Antes de cada re-press**: comprobar el último frame (aunque no sea fresco) y
  no re-pulsar si:
  - `state == IDLE` (HUD normal, panel de herramienta visible),
  - `state == RESULT` (toast/diálogo),
  - `state == AIMING` (retículo visible; significa que empezamos un cast desde
    idle).
- **Si no hay frame**: no re-pulsar; esperar; si el stream se pierde >3 s,
  release y abortar.
- **Máximo hold continuo**: 0,45 s (por debajo de 0,80 s) para que un fallo de
  detección no rompa la línea.

Esto combina la seguridad del heartbeat con la guarda anti-recast de MaaPetit.

### 3.4 Medición de latencia

`[VERIFICADO]` Podemos medir la latencia de ida con un estímulo visual
controlado (abrir/cerrar una rueda de UI) y el `e2e_latency` de los frames. En
P01 se midió ~700 ms de toque→cambio visual (cota superior, incluía animación).
Para el timing fino:

- Medir `send_time → first_frame_with_change` con 3 repeticiones.
- Medir la duración real del hold en el dispositivo con MaaTouch sync o con una
  grabación de alta velocidad (si se puede bajar `max_fps` temporalmente).
- Comparar host-sleep vs `w` device-side; aceptar `w` si la desviación es menor.

---

## 4. Picadura y enganche

### 4.1 Señales

`[VERIFICADO]` En Android, la picadura se ve como:

- Un **anzuelo dorado** con fondo dorado sobre el flotador (nuestro
  `detect_bite` lo detectó con cc 0.93, sq 0.99, escala 0.9).
- Un **anillo dorado** alrededor del botón de acción (visible en el frame de
  picadura). Es una segunda señal muy robusta y barata: color dorado en el
  anillo del botón.
- El flotador se hunde/desplaza; no usar solo eso (hay oleaje).

### 4.2 Propuesta

1. Mantener `detect_bite` con `cc>=0.78`, `sq>=0.70`, pirámide 0.6–2.5.
2. Añadir un **detector de anillo dorado** en el botón de acción
   (`ACTION_BTN`, radio ~55 px): fracción de píxeles dorados en un anillo;
   confirmar 2 frames; si el anzuelo falla, el anillo evita perder la picadura.
3. Guardar un **ring buffer** de 1–2 s antes de la picadura (ya existe en
   `semiauto`) para diagnóstico.
4. En cuanto se detecta: iniciar hold de hookset 1.10 s; si en 1.10 s no hay
   señal de minijuego (vista lateral/gauge), mantener hold o reevaluar.
5. Si el bite no se detecta y el flotador desaparece, retractar y reintentar;
   no dejar la línea indefinidamente.

---

## 5. Estado del minijuego y resultado

### 5.1 Estados que hay que distinguir

| Estado | Señal visual | Acción |
|---|---|---|
| `IDLE` | HUD normal; panel de herramienta crema visible; personaje en tercera persona | Esperar lanzamiento |
| `AIMING` | Panel oculto; retículo/indicador de lanzamiento; cámara bloqueada | No interferir; esperar release |
| `WAITING` | Línea echada; flotador; vista normal; panel oculto | Esperar picadura |
| `REELING` | **Vista lateral**; personaje a la izquierda; línea al pez; **gauge de tensión** abajo-derecha | Controlar rojo |
| `CATCH` | Toast izquierdo “+1 pez” / diálogo de nueva especie; HUD normal vuelve | Cerrar diálogo; contar |
| `ESCAPED` | Toast central “se ha escapado/roto la línea”; HUD normal con línea aún echada | Retractar; reintentar |
| `BLOCKED` | Mapa, llamada, amistad, anuncio, diálogo | Cerrar; no pescar |

`[HIPÓTESIS]` La **vista lateral** es el discriminador más fiable de “estamos en
el minijuego”. Si se detecta, `is_idle` nunca debe terminar el recobrado aunque
el panel de herramienta parpadee. Se puede detectar por:

- plantilla/color del **gauge circular** en la esquina inferior derecha,
- horizonte/cielo en la mitad superior (la vista normal es cenital),
- personaje a la izquierda + línea diagonal al pez.

`[VERIFICADO]` En una ejecución P01 registrada (`artifacts/fishing/live_auto_03`) la
vista lateral mostraba un gauge circular con anzuelo y un arco rojo; la vista
normal mostraba el botón de acción con la caña blanca. Es una diferencia
aprovechable, aunque no se ha calibrado un detector.

### 5.2 Prioridad de señales en el recobrado

Propuesta de orden (de más a menos prioritario):

1. **Diálogo/toast de captura** → `CATCH`; release; cerrar diálogo.
2. **Toast de escape/rotura** → `ESCAPED`; release; retractar.
3. **Vista lateral/gauge** → seguir en `REELING`; no interpretar panel crema.
4. **HUD idle** (solo si no hay vista lateral) → `CATCH`/`IDLE`; release.
5. **Retículo de apuntado** → abortar (empezamos un cast desde idle).
6. **Sin frame** → no re-pulsar; heartbeat; abortar a los 3 s.

Esto evita el falso positivo observado en una ejecución P01: el panel de herramienta puede
aparecer brevemente en una transición, pero si el gauge sigue visible, no es
idle.

### 5.3 Resultado y OCR

`[VERIFICADO]` MaaPetit usa:

- `CATCH_TOAST_ROI` (izquierda, ~1.7–2.1 s antes de idle, dura ~0.85–0.95 s).
- `DIALOGUE_TEXT_ROI` (burbuja de nueva especie).
- `LINE_SNAP_KEYWORDS` en el toast central.

`[HIPÓTESIS]` Para español, los keywords probables son “se ha escapado”, “se ha
roto la línea”, “se soltó”, “huyó”; el toast de captura puede decir “+1 [nombre]”
o “Has pescado [nombre]”. Hay que **grabar una captura real** y extraer los
textos; no inventarlos. Mientras no haya OCR, usar color/forma del toast y el
retorno del HUD como evidencia parcial, pero **no declarar captura** sin al menos
una señal positiva (toast o diálogo).

### 5.4 Retorno seguro

- Si `CATCH`: si hay diálogo, pulsar “continuar/cerrar” (con confirmación
  visual), esperar HUD idle; no hacer clic a ciegas.
- Si `ESCAPED`: pulsar una vez para retractar; verificar HUD idle; si no vuelve,
  abortar y dejar la tablet en un estado conocido.
- Si `BLOCKED`: cerrar el popup con el botón identificado; si no se reconoce,
  no tocar y pedir intervención.
- En todos los casos: liberar el toque en `finally`, comprobar `STOP`.

---

## 6. Lanzamiento y apuntado (P02)

No es el objetivo de P01, pero condiciona la tasa de picaduras. MaaPetit usa:

- `aim_and_cast_reticle` (`coastal_vision.py:3232`): mantiene LMB, mueve el
  ratón, clasifica el retículo (`none/miss/solid/red`) y suelta en `solid`.
- `detect_cast_reticle` (`:2997`): plantillas `cast_bobber_hit/miss`, anillo
  elíptico, coarse-to-fine, clasificador AI de 4 clases.
- `detect_fish_shadows` (`:1805`): YOLO + máscara de océano + water gate 22 px.
- `detect_ocean_side` (`:1270`): decide si el mar queda a izquierda/derecha para
  la patrulla; `analyze_coastline`/`extract_shore_features` dan la línea de costa.
- `FishDetectorAI` (`coastal_ai.py`): 2 clases (pez normal / dorado), conf
  0.20–0.35, NMS, HUD mask y `player_xy` para ordenar por distancia.
- `ReticleClassifier` (`coastal_ai.py`): 4 clases; se usa para confirmar
  `solid`/`red` y evitar lanzar sobre tierra.

`[VERIFICADO]` En Android, `fish_det.onnx` ya detecta siluetas con conf
0.83–0.85 (docs/04) y `reticle_cls.onnx` clasifica el retículo; la limitación
medida es el **desplazamiento del indicador**: el dedo mueve el marcador ~0,2
px/px y se satura, así que el apuntado horizontal exige rotar la cámara
(docs/04). La orientación del personaje se puede inferir de la posición del
indicador y de la costa, pero no hay un detector calibrado en nuestro código.

La propuesta P02:

1. Usar `fish_det.onnx` para elegir un pez.
2. Rotar la cámara con un servo proporcional hasta llevar el pez al punto de
   reposo del indicador (no arrastrar el retículo más allá de la saturación).
3. Usar `reticle_cls.onnx` / plantillas para confirmar `solid` antes de soltar.
4. Si el retículo está en `red` (tierra), cancelar el lanzamiento.
5. Validar con 10 lanzamientos y medir distancia flotador-pez.

---

## 7. Parámetros propuestos (punto de partida)

`[HIPÓTESIS]` Estos valores son para probar, no para verdad:

| Parámetro | Propuesta Android | Base |
|---|---:|---|
| `INITIAL_LIFT_HOLD_S` | 1.10 | MaaPetit |
| `RED_HOLD_S` | 0.14–0.16 | MaaPetit (0.16) |
| `RED_RELEASE_S` | 0.06–0.08 | Más largo que 0.045 por jitter |
| `HEARTBEAT_HOLD_S` | 0.45 | Nuestro P01 |
| `HEARTBEAT_RELEASE_S` | 0.08 | Nuestro P01 |
| `RED_LINE_ROI` | (0.04,0.06,0.92,0.80) | Ampliada |
| `max_frame_age_ms` | 250 | p50 124 / p90 335 |
| `stream_lost_s` | 3.0 | Seguridad |
| `bite_cc` / `sq` | 0.78 / 0.70 | MaaPetit |
| `bite_scales` | 0.6–2.5 | Nuestro port |
| `idle_confirm_frames` | 2 | MaaPetit |
| `catch_toast_min_score` | calibrar | Nuestro `score_catch_toast` |

`[A VALIDAR]` `RED_RELEASE_S` de 60–80 ms debe probarse con `w` device-side; si
se usa host-sleep, el valor efectivo es impredecible.

---

## 8. Plan de pruebas

### 8.1 Offline (sin tablet)

1. Replay de frames de `artifacts/fishing/live_auto_03` y de capturas reales.
2. Inyectar líneas rojas sintéticas en posiciones/ángulos/longitudes variables;
   medir precisión/recall del detector con `RoundLineLock` y sin él.
3. Inyectar fondos rojos (arena/puente/ropa) y medir falsos positivos.
4. Reproducir la secuencia de estados (bite → red → catch/escape) con un
   `FakeClient` y verificar que no se re-pulsa tras idle.

### 8.2 En vivo (cuando el agente de pesca lo permita)

1. 3–5 lanzamientos manuales cerca de un pez; registrar bite/rojo/resultado.
2. Medir:
   - tasa de detección de picadura,
   - número de eventos rojos,
   - roturas de línea,
   - capturas,
   - falsos idle,
   - tiempo hasta captura,
   - latencia de input (estímulo visual).
3. Criterio de aceptación P01.5: ≥1 captura real, 0 roturas por timing en 5
   intentos, retorno a idle seguro.

### 8.3 Seguridad

- STOP file y Ctrl-C liberan el toque.
- `TouchUp` en `finally` y `auto_up` si se usa MaaFramework.
- No clics a ciegas en estados desconocidos.
- Límite de casts/tiempo.
- Watchdog de stream.

---

## 9. Hipótesis que requieren validación física

1. `[HIPÓTESIS]` El `w` device-side elimina la rotura por jitter.
2. `[HIPÓTESIS]` La vista lateral/gauge se puede detectar de forma fiable con una
   plantilla/color; no se ha calibrado.
3. `[HIPÓTESIS]` El toast de captura/escape aparece en Android con la misma
   semántica que en PC; hay que grabar y ver los textos en español.
4. `[HIPÓTESIS]` El anillo dorado del botón de acción es una segunda señal de
   picadura fiable; se vio en un frame, no en una serie.
5. `[HIPÓTESIS]` La ROI ampliada de rojo no introduce falsos positivos del gauge
   de tensión; hay que medir.
6. `[HIPÓTESIS]` El heartbeat adaptativo con guarda de idle evita recasts sin
   perder velocidad de recobrado.

---

## 10. Resumen de prioridades

| Prioridad | Cambio | Impacto | Esfuerzo |
|---|---|---|---|
| P0 | MaaTouch `w` device-side para holds/releases | Muy alto | M |
| P0 | Portar `RoundLineLock` + `ignore_segments` + pico local + ROI ampliada | Alto | M |
| P0 | Clasificador de estado del minijuego (vista lateral/gauge) y prioridad de señales | Alto | M |
| P0 | Resultado con toast/diálogo; no declarar captura sin evidencia | Alto | M |
| P1 | Heartbeat adaptativo + guarda anti-recast | Alto | S |
| P1 | OCR español para nombres/“sin fuerza”/“se escapó” | Medio | L |
| P1 | Anillo dorado como segunda señal de bite | Medio | S |
| P2 | Apuntado por rotación de cámara | Alto (P02) | L |