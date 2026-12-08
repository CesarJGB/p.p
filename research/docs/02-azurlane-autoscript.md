# 02 — AzurLaneAutoScript (ALAS): investigación técnica

**Snapshot:** `4c00b7dbd68a9be8c88679e5f6c2e370b4bb27b5`
(`v2026.10.09-239-g4c00b7db`, 2026-12-06). **Licencia: GPL-3.0.**
Repositorio clonado en `repos/AzurLaneAutoScript/` (202 MB; historial ampliado a
2312 commits). No se ejecutó ni se conectó a la tablet.

ALAS es un bot completo para Azur Lane, pensado para ejecución 24/7, con GUI web,
multi-servidor y multi-resolución limitada. Su valor para nosotros no está en el
juego (no tiene pesca), sino en **cómo resuelve dispositivo, captura, control,
navegación de UI, recuperación y ejecución prolongada**.

---

## 1. Arquitectura general

```
alas.py  (AzurLaneAutoScript: scheduler + run + errores + notificaciones)
  │
  ├── module/config/        configuración tipada, tareas, next_run, validación
  ├── module/device/        Device = Screenshot + Control + AppControl + Input
  │     ├── connection.py   ADB / adbutils / uiautomator2 / HTTP remoto
  │     ├── screenshot.py   métodos de captura + benchmark + deque de errores
  │     ├── control.py      click / swipe / drag / long_click por método
  │     └── method/         adb, minitouch, MaaTouch, scrcpy, DroidCast, aScreenCap…
  ├── module/ui/            Page graph + ui_goto/ui_ensure/ui_click/ui_back
  ├── module/handler/       popups, login, info bar, emoción, estrategia
  ├── module/ocr/           cnocr/MXNet + modelos por servidor
  ├── module/<task>/        lógica de cada tarea (combate, research, dorm…)
  └── module/daemon/        benchmark, game manager, daemon, web UI
```

`Device` se construye por composición de mixins:
`class Device(Screenshot, Control, AppControl, Input)` (`module/device/device.py:65`).
Esto permite cambiar el método de captura/control sin tocar la lógica de tareas.

`ModuleBase` (`module/base/base.py:20`) inyecta `config` y `device` en cada tarea y
ofrece `appear`, `appear_then_click`, `loop`, `worker`, `image_crop`, etc. Es el
equivalente a nuestro “contexto de automatización”.

---

## 2. Conexión y abstracción de dispositivo

### 2.1 `Connection`

`module/device/connection.py`:

- Usa `adbutils` y `uiautomator2`; puede hablar con un ADB local o con un
  dispositivo **remoto por HTTP** (`DEVICE_OVER_HTTP`), pensado para cloud phones.
- `retry` decorator: ante `ConnectionResetError` → `adb_reconnect`; ante
  `AdbError` → reconexión/start-server; ante `PackageNotInstalled` → redetect;
  ante error desconocido → log + retry. Si se agotan los intentos →
  `RequestHumanTakeover`.
- `adb_connect`, `adb_start_server`, `adb_shell`, `adb_push/pull`, `adb_getprop`.
- Detecta paquete/servidor, versión SDK, orientación, resolución.

`[VERIFICADO]` El patrón de reintento clasifica el error y decide si puede
recuperarse solo; si no, pide intervención humana. Es directamente trasladable a
nuestro `ScrcpyClient` (hoy solo cierra y propaga).

### 2.2 `Device`: salud y selección de método

`module/device/device.py`:

- `run_simple_screenshot_benchmark()` mide 3 veces cada método de captura y elige
  el más rápido (`device.py:110-126`); usa `module/daemon/benchmark.py`.
- `method_check()` valida combinaciones (p. ej. `ldopengl` solo en LDPlayer,
  `DroidCast` solo SDK 23–32, `nemu_ipc` solo MuMu en Windows).
- `stuck_timer = Timer(60, count=60)`, `stuck_timer_long = Timer(180, count=180)`,
  `detect_record` (conjunto de botones vistos), `click_record` (deque de 15
  clics). `stuck_record_check()` lanza `GameStuckError` si se repite el mismo
  estado demasiado tiempo (`device.py:242-270`).
- `screenshot()` envuelve el método, maneja `RequestHumanTakeover` y reintenta con
  benchmark si el método falló; `handle_night_commission()` es un handler de
  evento durante la captura.
- `release_during_wait()` detiene el servidor scrcpy/nemu durante esperas largas
  para ahorrar recursos (`device.py:190-210`).

`[VERIFICADO]` Estas tres ideas —benchmark automático, timers de bloqueo y
liberación de recursos en espera— son reutilizables sin copiar código.

### 2.3 Captura

`module/device/screenshot.py`:

| Método | Implementación | Notas |
|---|---|---|
| `ADB` | `adb exec-out screencap -p` | lento, universal |
| `ADB_nc` | netcat | más rápido en LAN |
| `uiautomator2` | minicap vía u2 | requiere minicap |
| `aScreenCap` | binario aScreenCap | rápido, Android antiguo |
| `DroidCast` | app DroidCast | SDK 23–32 |
| `scrcpy` | stream H.264 + PyAV | continuo; frame más reciente |
| `nemu_ipc` | API de MuMu | Windows/MuMu |
| `ldopengl` | API de LDPlayer | Windows/LDPlayer |

- `screenshot()` limita la frecuencia con `_screenshot_interval` (0,1–0,3 s por
  defecto; combate 0,3–1,0 s; scrcpy se fuerza a 0,1 s porque el stream es
  continuo) (`screenshot.py:51-100`, `:158-200`).
- `check_screen_size()` exige **1280×720**; `check_screen_black()` detecta frames
  negros y prueba fallback.
- `screenshot_deque` guarda las últimas N capturas (1–300) para el informe de
  error; `save_screenshot()` guarda con throttling por género.
- `_handle_orientated_image()` rota según orientación.
- Dedithering opcional con `cv2.fastNlMeansDenoising` (40–60 ms).

`[VERIFICADO]` ALAS eligió el mismo enfoque que nosotros para captura continua:
scrcpy + decodificador local + “último frame”. Su implementación usa PyAV
(`av.CodecContext`) y sockets `localabstract` (`module/device/method/scrcpy/core.py`),
mientras la nuestra usa `ffmpeg` y `adb forward`; conceptualmente equivalentes.

`[VERIFICADO]` Commit `d4f1a44d` elimina la copia del frame de scrcpy
(`screenshot = self._scrcpy_last_frame`), porque el consumidor no lo modifica.
Nuestro `FrameGrabber` también guarda un único frame y lo entrega por referencia;
ya aplicamos la misma idea.

### 2.4 Control táctil

`module/device/control.py`:

- `click_methods`: `ADB`, `uiautomator2`, `minitouch`, `Hermit`, `MaaTouch`,
  `nemu_ipc`.
- `click(button)`: elige un punto aleatorio dentro del `Button` (`random_rectangle_point`);
  esto evita clics siempre en el mismo píxel y reduce detecciones de “bot”/fallos
  de hitbox.
- `long_click`, `swipe`, `drag`: despachan al método configurado.
- `swipe` duplica la duración en ADB (es lento) y descarta swipes <10 px.
- `drag` implementa curvas de Bézier y “shake” para que el juego lo reconozca como
  arrastre humano (`insert_swipe` en `method/minitouch.py`).

`[VERIFICADO]` Para nuestro proyecto, el `Button` con área + color + área de clic
y el “clic en punto aleatorio” son patrones útiles; no necesitamos el resto.

### 2.5 MaaTouch: sincronización y timing device-side

`module/device/method/maatouch.py`:

- Inicia `app_process` con `CLASSPATH=/data/local/tmp/maatouchsync` y habla
  minitouch por un socket persistente.
- `maatouch_send_sync(builder, mode=2)`:
  - Añade `s <timestamp>` al inicio del batch.
  - Envía el batch.
  - Espera a que el dispositivo devuelva el mismo timestamp; si no, timeout de
    2 s / `MaaTouchSyncTimeout`.
  - `mode=2` es `INJECT_MODE_WAIT_FOR_FINISH` en `InputManager`; espera a que el
    evento se haya inyectado.
- `long_click_maatouch`: `builder.down(x, y).wait(duration).commit()` — el
  `wait` se ejecuta **en el dispositivo**, por lo que la duración del hold no
  depende del jitter de la red.
- `drag_maatouch`: down, waits, moves, hold, up, todo con `wait` device-side y
  `send_sync`.
- `click_maatouch`: down/up + `send_sync`.
- `early_maatouch_init()` lanza la inicialización en un hilo mientras se hace la
  primera captura, para que el primer clic no espere 0,2–0,4 s.
- Re-inicializa al cambiar orientación (`on_orientation_change_maatouch`).

`[VERIFICADO]` ALAS usa un binario **`maatouchsync`** propio (15 KB APK,
`bin/MaaTouch/maatouchsync`), no el MaaTouch upstream. El `InputThread` upstream
no implementa `s` (solo `d/m/u/w/k/t/c/r`), por lo que el sync es una modificación
de ALAS. **MaaTouch upstream sí implementa `w ms`**, que es la parte que más nos
interesa y es Apache-2.0.

`[VERIFICADO]` Commits relevantes:

- `0fb6a966` “Make MaaTouch inputs synchronous” (añade `send_sync`, `s`, modo 2).
- `1ca4f638` “Missing wait after down event”: corrige el orden
  `down().commit().wait(10)` (antes el `wait` iba antes del `commit`, por lo que
  no se ejecutaba en el dispositivo).
- `3757510e` re-init al cambiar orientación.
- `31da8d42` early init para acelerar el primer clic.

**Implicación para nosotros `[VERIFICADO + HIPÓTESIS]`:** nuestro
`hold_start`/`hold_end` envía DOWN y UP por el socket scrcpy con un `sleep` en el
host. En un enlace de 207 ms de RTT y frames de 124 ms (p90 335 ms), la duración
efectiva del hold puede estirarse o comprimirse. Para el rojo del sedal (45–80 ms)
esto es crítico. La solución de ALAS (batch con `w ms` device-side) es la adecuada;
se puede implementar con MaaTouch upstream (Apache-2.0) sin copiar el binario de
ALAS. Es la mejora de mayor impacto para P01.5.

### 2.6 scrcpy en ALAS

`module/device/method/scrcpy/core.py`:

- Lanza `scrcpy-server` por `adb shell` con `ScrcpyOptions.command_v120`.
- Abre socket de vídeo y control `localabstract`, lee dummy byte, nombre de
  dispositivo y resolución.
- Decodifica H.264 con PyAV (`av.CodecContext.create("h264", "r")`) en un hilo;
  guarda `_scrcpy_last_frame` y `_scrcpy_last_frame_time`.
- `screenshot_scrcpy()` espera un frame con `_scrcpy_last_frame_time > now`;
  devuelve la referencia sin copia.
- Control: `ControlSender` con `TYPE_INJECT_TOUCH_EVENT` (32 bytes), keycode,
  texto, scroll, clipboard, back, rotación.
- `swipe_scrcpy` interpola puntos Bézier y envía `ACTION_MOVE` cada 2 ms.
- `drag_scrcpy` añade hold de ~280 ms y jitter de punto.
- Reintentos: `ScrcpyError` → `scrcpy_init`; `ConnectionResetError` →
  `adb_reconnect`; `socket.timeout` → `scrcpy_init`.

`[VERIFICADO]` Su versión de scrcpy es 1.20; la nuestra 5.0.1. Nuestro protocolo
es más moderno (session packets, PTS con flags), pero la arquitectura de “un
hilo decodifica, el consumidor lee el último frame” es la misma.

---

## 3. UI, estado y reconocimiento

### 3.1 `Button` y `Template`

`module/base/button.py`:

- `Button(area, color, button, file)`:
  - `area`: región donde se espera el botón.
  - `color`: color medio esperado; `appear_on()` compara color.
  - `button`: región a pulsar; puede desplazarse con `_button_offset` cuando
    `match()` encuentra la plantilla en una posición distinta.
- `match(image, offset=30, similarity=0.85)`: template matching con búsqueda
  local; actualiza `_button_offset` para que el clic apunte al botón detectado.
- `match_binary`, `match_luma`, `ensure_template`, `load_color`.
- Soporte de GIF (varias plantillas) y flip horizontal.
- `Template` (`module/base/template.py`): plantilla completa, `match`,
  `match_result`, `_point_to_button`.

`[VERIFICADO]` Esto es más rico que nuestro `Button` actual: **el clic se mueve
al lugar donde se detectó la plantilla**, no a una coordenada fija. Para nuestra
tablet, donde la UI puede desplazarse por la cámara o el tamaño, es una mejora
clara.

### 3.2 `ModuleBase`: estado y timers

`module/base/base.py`:

- `appear(button, offset, interval, similarity, threshold)`:
  - Añade el botón a `stuck_record` (para el detector de bloqueo).
  - Si `interval`, usa un `Timer` por nombre de botón para no repetir la misma
    acción demasiado seguido.
  - `offset` → `button.match`; sin offset → `button.appear_on` (color).
- `appear_then_click`: si aparece, clica; opcionalmente guarda captura.
- `loop(skip_first=True, timeout=None)`: azúcar sintáctico para máquinas de
  estado; `for _ in self.loop(): if ... break; if ... continue`.
- `worker`: `ThreadPoolExecutor(1)` para trabajo de fondo.
- `ensure_button`: convierte un xpath en `HierarchyButton` (uiautomator2).
- `early_ocr_import`: importa cnocr/MXNet en un hilo mientras llega la primera
  captura, para reducir el arranque.

`[VERIFICADO]` La combinación `appear` + `interval` + `stuck_record` es la base
de la robustez de ALAS: evita repetir clics y detecta estados atascados.

### 3.3 Grafo de páginas

`module/ui/page.py`:

- `Page(check_button)`: cada página tiene un botón de comprobación y un dict
  `links: {destino: botón}`.
- `Page.init_connection(destination)` construye un árbol de padres por BFS
  inverso; `ui_goto` lo usa para saber qué botón pulsar en cada página hasta
  llegar al destino.
- `page_main`, `page_campaign`, `page_fleet`, `page_reward`, etc.

`module/ui/ui.py`:

- `ui_get_current_page()`: prueba todos los `check_button`; si no reconoce,
  intenta `GOTO_MAIN`, `GOTO_MAIN_WHITE`, `RPG_HOME`, `ui_additional`; si sigue
  sin reconocer, lanza `GamePageUnknownError`.
- `ui_goto(destination)`: navega por el árbol de páginas, volviendo a `parent`
  hasta el destino; usa `ui_button_interval_reset` para evitar dobles clics.
- `ui_ensure(destination)`: `ui_get_current_page` + `ui_goto` si hace falta.
- `ui_click(click_button, check_button, appear_button, additional, confirm_wait,
  retry_wait)`: bucle “captura → ¿check? → si no, ¿appear? → clic → repetir”.
- `ui_back(check_button)`: `ui_click(BACK_ARROW, ...)`.
- `ui_additional()`: maneja popups globales (anuncios, items, eventos, story,
  dorm, meowfficer, campaña, login, mantenimiento, etc.). Es una lista priorizada
  de `appear_then_click` con intervalos.

`[VERIFICADO]` Es un **grafo de navegación** con recuperación de página
desconocida y handlers de popups. Es exactamente el tipo de componente que nos
falta para patrullar y para volver a un estado seguro tras una captura.

### 3.4 OCR

`module/ocr/ocr.py`:

- `Ocr(buttons, lang='azur_lane', letter=(255,255,255), threshold=128,
  alphabet=None)`: recorta, extrae letras por color, pasa a cnocr, postprocesa.
- `Digit`, `DigitCounter`, `Duration` especializan el postproceso (corrige
  `I→1`, `D→0`, `S→5`, `B→8`, parsea `14/15`, `01:30:00`).
- `OcrYuv` trabaja sobre el canal Y; `DigitYuv`, etc.
- `al_ocr.py`: wrapper de cnocr/MXNet, modelos `densenet-lite-gru` por servidor
  (3–10 MB), candidato de alfabeto para reducir errores.
- `models.py`: modelos `azur_lane`, `azur_lane_jp`, `cnocr`, `jp`, `tw`.

`[VERIFICADO]` Es una implementación muy optimizada para fuentes de juego y
alfabetos concretos, pero **MXNet/cnocr es pesado y antiguo**; no es la mejor
base para español. Para nosotros, PP-OCR ONNX (MaaPetit/MaaFramework) es más
moderno y ligero. Lo reutilizable es el **concepto** de OCR por ROI + alfabeto
candidato + postproceso, no el motor.

---

## 4. Ejecución prolongada y recuperación

### 4.1 Scheduler

`alas.py`:

- `self.config.get_next()` devuelve la tarea con `Scheduler.NextRun` más cercano
  y habilitada.
- `get_next_task()`: si la tarea no toca todavía, aplica
  `Optimization_WhenTaskQueueEmpty`:
  - `close_game`: cierra el juego y libera recursos; al llegar la hora,
    `Restart`.
  - `goto_main`: va al menú principal y libera recursos.
  - `stay_there`: se queda y libera recursos.
- `run(task)`: ejecuta el método de la tarea; captura excepciones y decide
  reiniciar tarea/juego o pedir intervención.
- `loop()`: bucle infinito; chequea mantenimiento del servidor, obtiene tarea,
  ejecuta, registra fallo; **3 fallos de la misma tarea → `RequestHumanTakeover`**
  (`alas.py:599-612`).
- `task_delay(success, server_update, target, minute)`: calcula el próximo
  `NextRun` (intervalo de éxito/fallo, próxima actualización del servidor, hora
  objetivo).
- `task_call(task)`: encola otra tarea (p. ej. `Restart`).

`[VERIFICADO]` Este scheduler es deliberadamente **cooperativo y persistente**:
cada tarea sabe cuándo debe volver a ejecutarse y el proceso puede estar horas o
días. Es el modelo para nuestro P05.

### 4.2 Detección de bloqueo

`module/device/device.py`:

- `stuck_timer` 60 s / 60 accesos; `stuck_timer_long` 180 s / 180 accesos.
- `detect_record`: botones que se han reconocido; si el mismo conjunto se repite
  demasiado, `GameStuckError`.
- `click_record`: deque de 15 clics; si se repiten, `GameTooManyClickError`.
- `stuck_long_wait_list`: estados que justifican esperar más
  (`BATTLE_STATUS_S`, `PAUSE`, `LOGIN_CHECK`, `TEMPLATE_MANJUU`).

`[VERIFICADO]` Es un detector barato y eficaz: no necesita entender el juego,
solo detectar que la interfaz no progresa. Para Petit Planet, adaptaríamos los
“estados que justifican espera” (p. ej. diálogo de captura, animación de
lanzamiento) y el resto sería igual.

### 4.3 Errores y evidencia

`alas.py:65-160`:

- `run()` captura:
  - `TaskEnd` → éxito.
  - `GameNotRunningError` → `task_call('Restart')`.
  - `GameStuckError`, `GameTooManyClickError` → guarda error, reinicia juego en
    10 s.
  - `GameBugError` → guarda error, reinicia.
  - `GamePageUnknownError` → comprueba servidor; si está disponible, guarda y
    termina con intervención humana.
  - `ScriptError` → error de desarrollo, notifica y termina.
  - `RequestHumanTakeover` → notifica y termina.
  - `Exception` → guarda error, notifica y termina.
- `save_error_log()`: crea `log/error/<timestamp>/`, guarda hasta `Error_ScreenshotLength` capturas
  (configurable; por defecto 1) y un extracto del log; aplica `handle_sensitive_image` y
  `handle_sensitive_logs` para ocultar UID/nombres.

`[VERIFICADO]` Este “error bundle” es un excelente modelo para nuestro modo
diagnóstico: **no guardar todo**, sino un buffer circular de capturas + log
recortado + metadatos, solo al fallar.

### 4.4 Notificaciones y servidor

- `module/notify/` y `onepush` para avisos (Discord, Telegram, etc.).
- `module/server_checker.py`: consulta el estado del servidor del juego; si está
  en mantenimiento, espera con backoff de 2→10 min; si se recupera, programa
  `Restart`. Es específico de Azur Lane, pero el patrón (comprobar servicio
  externo antes de actuar) es aplicable a Petit Planet si hay mantenimientos.

---

## 5. Herramientas de desarrollo y depuración

- `module/daemon/benchmark.py`: mide 15 ejecuciones, descarta el 20% peor,
  clasifica `Insane Fast`/`Ultra Fast`/…/`Ultra Slow`; se usa para elegir método
  de captura y para medir clics.
- `dev_tools/`: extractores de botones, plantillas, mapas, recursos, tests de
  emulador, `uiautomator2_screenshot.py`.
- `module/testing/`: infraestructura de tests con screenshots “golden”.
- `module/logger.py`: Rich console + archivo + WebUI; `hr()` para separadores;
  `attr()` para pares clave/valor; logs por tarea y por día.
- `module/config/`: configuración generada, validación, watcher de cambios,
  `multi_set()` para guardar varios valores de una vez.

`[VERIFICADO]` La combinación benchmark + golden screenshots + error bundle es
muy superior a nuestro diagnóstico actual (JSONL + frames de evento). Podemos
adoptar el benchmark y el bundle sin copiar código.

---

## 6. Límites y riesgos de ALAS para nosotros

| Límite | Evidencia | Impacto |
|---|---|---|
| **GPL-3.0** | `LICENSE` | Copiar código obliga a liberar nuestro proyecto bajo GPL-3.0; no es aceptable sin decisión explícita |
| Resolución fija **1280×720** | `module/device/screenshot.py:205-240` | Nuestra tablet es 16:10 (2800×1752) y capturamos 1024×640; todo el sistema de coordenadas de ALAS es 16:9 |
| Enfoque emulador/Windows | `module/device/platform/`, `method/nemu_ipc.py`, `ldopengl.py` | Muchos métodos no aplican a Android físico remoto |
| Stack antiguo | `requirements.txt`: `cnocr==1.2.2`, `mxnet==1.6.0`, `numpy==1.16.6`, PyAV 10 | Pesado, difícil de instalar en Python moderno; no queremos arrastrarlo |
| scrcpy 1.20 | `ScrcpyOptions.command_v120` | Nuestro scrcpy 5.0.1 es más moderno; no conviene bajar |
| Sin pipeline genérico | Tareas imperativas en `module/<task>/` | Menos declarativo que MaaFramework; el grafo de páginas es específico del juego |
| Dependencia de API de servidor | `server_checker.py` | Específico de Azur Lane; no hay API equivalente para Petit Planet |
| **`maatouchsync` es GPL** | `bin/MaaTouch/maatouchsync`, `module/device/method/maatouch.py` | El binario con sync no se puede copiar; usar MaaTouch upstream Apache-2.0 y añadir `w`/sync propio |

---

## 7. Qué reutilizar de ALAS (concepto, no código)

| Patrón | Dónde | Cómo lo aplicaríamos | Prioridad |
|---|---|---|---|
| Benchmark de captura/control | `Device.run_simple_screenshot_benchmark`, `daemon/benchmark.py` | Medir scrcpy vs alternativas y elegir por sesión | Alta |
| `Button` con offset y clic aleatorio | `base/button.py`, `device/control.py` | Detectar el botón y clicar dentro; evitar coordenadas fijas | Alta |
| Grafo de páginas + `ui_goto`/`ui_ensure` | `ui/page.py`, `ui/ui.py` | Navegación y retorno seguro tras captura | Alta |
| `ui_additional` / popups | `ui/ui.py:472+`, `handler/info_handler.py` | Cerrar diálogos, anuncios, amistad, mapa | Alta |
| Timers de bloqueo + click record | `device/device.py:242-270` | Evitar bucles infinitos y clics repetidos | Alta |
| Error bundle (N frames + log) | `alas.py:135-160` | Diagnóstico de fallos sin grabación masiva | Media |
| Scheduler con `next_run` y 3 fallos | `alas.py:496-612` | Ejecución 24/7 y tareas periódicas | Media |
| MaaTouch `send_sync` + `w` | `method/maatouch.py:285-330`, `minitouch.py:288` | Timing device-side para rojo/hold | **Muy alta** |
| OCR por ROI + alfabeto candidato | `ocr/ocr.py` | Nombres de peces/HUD; usar PP-OCR en vez de MXNet | Media |
| `release_during_wait` | `device/device.py:190-210` | Bajar CPU/red en esperas largas | Baja |

---

## 8. Conclusión

ALAS demuestra que un bot 24/7 necesita **tres cosas** que nosotros aún no
tenemos: un `Device` con salud y fallback, un grafo de UI con recuperación, y un
scheduler con presupuesto de fallos. También demuestra que el **timing device-side**
(no el sleep del host) es lo que hace que las acciones sean repetibles en un
enlace lento.

No conviene copiar su código (GPL) ni su resolución fija, pero sí sus patrones.
La pieza más valiosa y con mejor licencia es **MaaTouch upstream (Apache-2.0)**,
que ya soporta `w ms`; podemos implementar el hold preciso sin el binario
`maatouchsync` de ALAS.