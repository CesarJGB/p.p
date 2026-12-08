# 01 — MaaFramework: investigación técnica

**Snapshot:** `cb46cdb72ea81695e5c6961e19cca24456d043fd` (`v6.0.0-4-gcb46cdb`,
2026-12-08). Tags observados hasta `v6.0.0` (y betas previas). **Licencia: LGPL-3.0.**
Repositorio clonado en `repos/MaaFramework/` (11 MB, historial ampliado a 402
commits). No se compiló ni se ejecutó contra la tablet.

---

## 1. Qué es y cómo está estructurado

MaaFramework es un framework de automatización *black-box* basado en
reconocimiento de imágenes, escrito en **C++20**, con bindings oficiales para
Python, Node.js, Go y C#. Se presenta como la reescritura de la experiencia de
MAA (MaaAssistantArknights) y separa claramente cuatro capas:

```
┌─────────────────────────────────────────────────────────────┐
│ Tasker / Pipeline (nodos JSON, next/on_error/timeout)       │
├─────────────────────────────────────────────────────────────┤
│ Resource (pipeline, imágenes, modelos OCR/ONNX, defaults)    │
├─────────────────────────────────────────────────────────────┤
│ Vision (TemplateMatch, FeatureMatch, ColorMatch, OCR, NN)   │
├─────────────────────────────────────────────────────────────┤
│ Controller / ControlUnit (Adb, Win32, macOS, Linux, iOS…)   │
└─────────────────────────────────────────────────────────────┘
```

Componentes principales vistos en `source/`:

| Capa | Directorio | Responsabilidad |
|---|---|---|
| Framework | `source/MaaFramework/` | Tasker, PipelineTask, Resource, Vision, ControllerAgent |
| ADB | `source/MaaAdbControlUnit/` | Screencap, Input, conexión, emuladores |
| Toolkit | `source/MaaToolkit/` | Descubrimiento de dispositivos, ventanas, configuración |
| Agente | `source/MaaAgentClient/`, `source/MaaAgentServer/` | Reconocimiento/acción personalizados en otro proceso |
| Control custom | `source/MaaCustomControlUnit/` | Controlador implementado por el usuario vía C ABI |
| Bindings | `source/binding/Python/`, `NodeJS/` | API de alto nivel |
| Docs | `docs/en_us/` | Protocolo de pipeline, interfaces, control |

`[VERIFICADO]` El `README_en.md:44-49` lo describe como framework de pruebas
black-box; `docs/en_us/2.4-ControlMethods.md` documenta los métodos de captura y
entrada; `docs/en_us/3.1-PipelineProtocol.md` documenta el protocolo de nodos.

---

## 2. Captura de pantalla (Screencap)

### 2.1 Métodos disponibles

`docs/en_us/2.4-ControlMethods.md:29-47` y `include/MaaFramework/MaaDef.h`
(definen los bitmask) listan:

| Método | API | Velocidad | Compatibilidad | Encoding | Cómo funciona |
|---|---:|---|---|---|---|
| `EncodeToFileAndPull` | 1 | Lenta | Alta | Lossless | `screencap -p` a archivo + `adb pull` |
| `Encode` | 2 | Lenta | Alta | Lossless | `adb exec-out screencap -p` (PNG) |
| `RawWithGzip` | 4 | Media | Alta | Lossless | `exec-out screencap \| gzip` |
| `RawByNetcat` | 8 | Rápida | Baja | Lossless | `exec-out screencap \| nc` a un socket local |
| `MinicapDirect` | 16 | Rápida | Baja | **Lossy JPEG** | minicap, una captura |
| `MinicapStream` | 32 | Muy rápida | Baja | **Lossy JPEG** | minicap, stream continuo |
| `EmulatorExtras` | 64 | Muy rápida | Baja | Lossless | APIs privadas de MuMu/LDPlayer/AVD/应用宝 |

Por defecto se intentan todos **excepto** `RawByNetcat`, `MinicapDirect` y
`MinicapStream` (`2.4-ControlMethods.md:35`). El framework hace un **speed test**
al inicializar y elige el método más rápido (`source/MaaAdbControlUnit/Manager/
ScreencapAgent.cpp`, función `ScreencapAgent::speed_test`). Esto es una buena
idea que ALAS también implementa (ver documento 02).

### 2.2 Implicación para nuestro enlace Tailscale

`[VERIFICADO]` Los métodos 1/2/4/8 lanzan un proceso `adb` **por captura** y
transfieren la imagen completa (PNG o raw comprimido). En nuestro enlace medido
(docs/04): RTT ≈ 207 ms, ~480 KB/s, `screencap` PNG de 2800×1752 ≈ 50 s; raw de
19,6 MB ≈ 40 s. Incluso a 1024×640, un raw RGBA son ~2,6 MB y un PNG sigue
costando decenas de ms de CPU en el dispositivo; el coste de proceso + RTT domina.

`[VERIFICADO]` `RawByNetcat` y `RawWithGzip` mejoran el transporte, pero siguen
siendo capturas puntuales, no un stream. `MinicapStream` sí es persistente, pero
es **JPEG lossy** y el propio framework advierte que reduce la eficacia del
template matching (`2.4-ControlMethods.md:37`).

**Conclusión `[VERIFICADO + razonamiento]`:** el `AdbController` de MaaFramework
no es adecuado para el bucle de pesca a 12 fps sobre Tailscale. Nuestro cliente
scrcpy H.264 persistente (1024×640 @12 fps, 900 kbps) es objetivamente mejor para
esta fase. No debe sustituirse.

### 2.3 Reintentos y recuperación de captura

`[VERIFICADO]` `AdbControlUnitMgr::screencap()`
(`source/MaaAdbControlUnit/Manager/AdbControlUnitMgr.cpp:120-190`) implementa:

- 3 intentos de reconexión, 10 reintentos de captura, 500 ms entre reintentos,
  5 s entre reconexiones.
- Comprueba `connection_.is_alive()` antes de capturar; si no, `kill_server()` y
  `connect()`.
- Si la captura falla repetidamente, fuerza reconexión.

`[VERIFICADO]` Incidencias relevantes del snapshot:

- **#1364** (closed): un `adb screencap` puede quedar bloqueado en `read()` y el
  timeout de 20 s no se dispara porque el chequeo ocurre después de `read_once()`.
- **#1521** (closed): una salida vacía de `RawWithGzip` hace que
  `gzip::decompress` entre en bucle infinito y el controller no se pueda destruir.
- **#1635** (open): al cambiar la orientación/resolución en caliente,
  `wait_freezes` puede quedarse colgado 42 minutos; `timeout` no se respeta y
  `post_stop` no lo detiene.

Estas incidencias no descalifican a MaaFramework en general, pero sí refuerzan la
necesidad de un **watchdog externo** y de no poner el bucle de tiempo real dentro
de un `wait_freezes`/captura que pueda bloquearse.

---

## 3. Control táctil y MaaTouch

### 3.1 Métodos de entrada

`docs/en_us/2.4-ControlMethods.md:12-27`:

| Método | API | Velocidad | Compatibilidad | Notas |
|---|---:|---|---|---|
| `AdbShell` | 1 | Lenta | Alta | `adb shell input` |
| `MinitouchAndAdbKey` | 2 | Rápida | Media | minitouch + ADB para teclas |
| `Maatouch` | 4 | Rápida | Media | MaaTouch |
| `EmulatorExtras` | 8 | Rápida | Baja | MuMu 12 / 应用宝 / ModAVD |

Prioridad: `EmulatorExtras > Maatouch > MinitouchAndAdbKey > AdbShell`
(`2.4-ControlMethods.md:20`). `InputAgent::init()` elige el primer método que
inicializa correctamente (`source/MaaAdbControlUnit/Manager/InputAgent.cpp`).

### 3.2 Protocolo MaaTouch

`[VERIFICADO]` El repositorio MaaTouch (Apache-2.0) implementa el protocolo
minitouch en Android:

- Comandos: `d id x y pressure`, `m id x y pressure`, `u id`, `w ms`, `k key
  d/u/o`, `t text`, `r` reset, `c` commit.
- Hasta 10 punteros (`PointersState.MAX_POINTERS = 10`).
- Inyección con `InputManager.injectInputEvent` vía reflexión
  (`app/src/main/java/com/shxyke/MaaTouch/wrappers/InputManager.java`).
- El hilo `ControlThread` procesa la cola; `w ms` hace `Thread.sleep(ms)` **en el
  dispositivo** (`ControlThread.handleMessage`, `TYPE_EVENT_WAIT`).
- `InputThread` parsea los comandos (`InputThread.parseInput`).

`[VERIFICADO]` MaaFramework usa MaaTouch como binario precompilado
(`agent_path/universal/maatouch`, `MaatouchInput.cpp:23-40`), lo ejecuta con
`app_process` y habla el protocolo por un pipe persistente. `MtouchHelper`
(`source/MaaAdbControlUnit/Input/MtouchHelper.cpp`) envía solo:

```text
d {contact} {x} {y} {pressure}\nc\n
m {contact} {x} {y} {pressure}\nc\n
u {contact}\nc\n
```

**No usa `w`**: los tiempos de hold/move se gestionan en el host con `sleep`.
Esto es importante: MaaFramework no ofrece, por sí mismo, temporización
device-side.

### 3.3 Lo que sí ofrece MaaFramework para tiempo real

- `TouchDown` / `TouchMove` / `TouchUp` con `contact` y `pressure` (v5.0).
- `auto_up` en `TouchDown`/`KeyDown` (v5.10): al terminar/parar/destruir, libera
  contactos/teclas que quedaron pulsados
  (`docs/en_us/3.1-PipelineProtocol.md:1189-1192`, `:1287`).
- `MultiSwipe` con waypoints, `starting`, `end_hold`, `duration` por segmento.
- `Click`/`LongPress`/`Swipe` con `target_method` (`Gaussian`, `Uniform`,
  `UniformInset`, `Center`) para no dar siempre el mismo píxel.

Esto es útil para acciones de UI, pero **no sustituye** un planificador de
temporización fina para el rojo/verde del sedal.

### 3.4 Controlador personalizado en Python

`[VERIFICADO]` El binding Python expone `maa.controller.CustomController`
(`source/binding/Python/maa/controller.py:1483-1537`) con callbacks para:

`connect`, `connected`, `request_uuid`, `get_features`, `start_app`, `stop_app`,
`screencap`, `click`, `swipe`, `touch_down`, `touch_move`, `touch_up`,
`click_key`, `input_text`, `key_down`, `key_up`, `scroll`, `relative_move`,
`shell`, `inactive`, `get_info`.

El `screencap()` debe devolver un `numpy.ndarray` BGR; el binding lo copia a un
`ImageBuffer` (`_c_screencap_agent`, `controller.py:1754-1775`). `get_features()`
puede declarar `UseMouseDownAndUpInsteadOfClick` y
`UseKeyboardDownAndUpInsteadOfClick` (por defecto).

`[VERIFICADO]` El `CustomController` de Python funciona **en el mismo proceso**.
Además, desde el commit `b70f301` (v6.0.0) Project Interface V2 admite
`"type": "Custom"` con una **librería nativa** declarada por el proyecto
(`MaaCustomControllerCreateFromLibrary` / `CustomController.from_library`), no
con un objeto Python. El `AgentServer` sigue registrando solo Custom
Recognition/Action, no Controller (incidencia **#1271**, abierta). Por tanto:

- si ejecutamos nosotros el proceso principal, un `ScrcpyCustomController` en
  Python es la vía simple;
- si queremos que un cliente PI genérico descubra el dispositivo, habría que
  empaquetar el controlador como librería nativa (C/C++) con el ABI de plugin.

`[HIPÓTESIS]` Un `ScrcpyCustomController` de ~150 líneas podría envolver nuestro
`ScrcpyClient` y permitir que MaaFramework use nuestra captura/control. Es la vía
de integración menos invasiva; requiere probar el ABI y el rendimiento, pero no
se ha ejecutado en esta fase.

---

## 4. Visión y reconocimiento

### 4.1 TemplateMatch

`docs/en_us/3.1-PipelineProtocol.md:474-520`:

- `template`: archivo o carpeta (recursiva), relativo a `image/`.
- `threshold`: 0.7 por defecto; puede ser lista.
- `method`: `cv::TemplateMatchModes`, por defecto 5 (`TM_CCOEFF_NORMED`);
  `10001` es `TM_SQDIFF_NORMED` invertido.
- `roi` / `roi_offset`; `order_by`; `index`; `green_mask`.
- El framework escala las plantillas a 720p de referencia; esto es importante
  para nuestra tablet 16:10 y para reutilizar plantillas de MaaPetit.

### 4.2 FeatureMatch

`3.1-PipelineProtocol.md:521-572`:

- Detectores `SIFT`, `KAZE`, `AKAZE`, `BRISK`, `ORB`.
- `count` mínimo de puntos, `ratio` KNN, `green_mask`.
- Resistente a perspectiva y escala; útil para iconos/UI que cambian de tamaño
  entre 16:9 y 16:10, o para reconocer una escena sin plantilla exacta.
- `[HIPÓTESIS]` Puede ser más robusto que template matching para el botón de
  acción o el icono de caña en Android, pero es más caro y requiere validación.

### 4.3 ColorMatch

`3.1-PipelineProtocol.md:573-612`:

- `method` = código de conversión OpenCV (4 RGB, 40 HSV, 6 GRAY).
- `lower`/`upper`; `count`; `connected` (solo el bloque conectado máximo).
- `[VERIFICADO]` Es directamente aplicable a nuestra línea roja, al dorado de la
  picadura y al flotador naranja; de hecho ya usamos HSV en
  `android_vision.py`.

### 4.4 OCR

`3.1-PipelineProtocol.md:613-684`:

- Motor por defecto **PP-OCR**; carpeta `model/ocr/` con `rec.onnx`, `det.onnx`,
  `keys.txt`.
- `expected` acepta regex; `condition` compara capturas numéricas
  (`$2 > 50`); `replace`; `threshold`; `only_rec`; `color_filter` (binariza con
  un nodo ColorMatch); `engine` (`Default`/`WeChatOCR`).
- `order_by` incluye `Length` y `Expected`; `index` estilo Python.
- `[VERIFICADO]` `OCRer.cpp` aplica ROI, color filter, detección + reconocimiento,
  postproceso (`trim`, `replace`), filtro por `expected`, ordenación y
  `cherry_pick`.
- `[VERIFICADO]` `FastDeployOCRSession` usa PP-OCR (FastDeploy) con soporte de
  batch y cache; `source/MaaFramework/Vision/OCRer.cpp` y
  `Resource/FastDeployOCRSession.cpp`.
- `[A VALIDAR]` Los modelos PP-OCRv6 de MaaPetit (`resource/model/ocr/`) y un
  diccionario latino para español deberían poder cargarse; no se probó.

### 4.5 NeuralNetworkClassify / Detect

`3.1-PipelineProtocol.md:685-801`:

- **Classify**: ROI fija, modelo ONNX, `labels`, `expected`.
- **Detect**: YOLOv8/YOLOv11 ONNX; `labels`, `expected`, `threshold` (por clase),
  `order_by`, `index`.
- `[VERIFICADO]` `NeuralNetworkDetector.cpp`:
  - Lee `input_shape` del modelo (p. ej. `1×3×384×640`).
  - Letterbox con escala `min(..., 1.0)` y padding 114.
  - Interpreta salida `1×(4+C)×N` (YOLOv8), aplica NMS.
  - Lee labels de metadatos (`names`, `name`, `labels`, `class_names`) si no se
    pasan.
- `[VERIFICADO]` Nuestro `fish_det.onnx` tiene entrada `1×3×384×640` y salida
  `1×6×5040` (4 bbox + 2 clases). **Es formalmente compatible** con este nodo.
- `[A VALIDAR]` La diferencia de preprocesado (nuestro detector usa
  `INTER_LINEAR`; MaaFramework usa `INTER_AREA` al reducir) puede cambiar
  confianzas; hay que comparar detecciones sobre los mismos frames antes de
  sustituir `vision.FishDetector`.

### 4.6 Rendimiento de inferencia

`[VERIFICADO]` El framework tiene cache de inferencia por ronda de reconocimiento
(`InferenceCache`, `NeuralNetworkDetector.cpp`, `OCRer.cpp`) y batch OCR
(`FastDeployOCRSession::batch_det_and_rec`). También soporta providers de
ejecución (CPU, DirectML, WebGPU, CoreML) y, en versiones recientes, NCNN para
Android nativo.

`[VERIFICADO]` Commits relevantes: `4c08f82` “reuse neural network inference
within recognition rounds”, `1a3a119`/`c22be1f` mejoras de batch OCR,
`5f7c3d4` backend NCNN Android. Esto reduce el coste de pipelines con muchos
nodos, pero no elimina el coste de captura.

---

## 5. Pipeline y máquina de estados

### 5.1 Flujo de un nodo

`docs/en_us/3.1-PipelineProtocol.md:24-73`:

```text
entrar nodo
  → pre_wait_freezes
  → pre_delay
  → action
  → repeat (repeat_wait_freezes, repeat_delay, action) × (repeat-1)
  → post_wait_freezes
  → post_delay
  → screenshot
  → reconocer next (en orden)
  → si hit: entrar en el nodo
  → si no hit: esperar rate_limit y repetir hasta timeout
  → timeout: on_error
```

### 5.2 Campos de control

| Campo | Función | Fuente |
|---|---|---|
| `rate_limit` | mínimo ms por ronda de reconocimiento (default 1000) | `:213-215` |
| `timeout` | timeout de la lista `next` (default 20 s; `-1` infinito) | `:217-221` |
| `on_error` | nodos a ejecutar si falla el `next` o la acción | `:223-226` |
| `max_hit` | máximo de hits de un nodo | `:248-250` |
| `pre_delay` / `post_delay` | espera antes/después de la acción (default 200 ms) | `:252-258` |
| `pre_wait_freezes` / `post_wait_freezes` | esperar a que la pantalla se estabilice | `:260-267` |
| `repeat` / `repeat_delay` / `repeat_wait_freezes` | repetir acción con estabilización | `:269-281` |
| `jump_back` / `[JumpBack]` | volver al padre tras manejar un popup | `:1545-1601` |
| `anchor` / `[Anchor]` | referencia dinámica al último nodo que fijó el anchor | `:1608-1691` |
| `enabled`, `inverse`, `attach`, `focus` | habilitar/invertir/adjuntar/notificar | `:228-283` |

### 5.3 `wait_freezes`: la pieza más útil para Petit Planet

`3.1-PipelineProtocol.md:1749-1798`:

- Espera a que no haya “cambios significativos” durante `time` ms.
- `target` (ROI), `threshold` (0.95), `method` (5), `rate_limit` (1000 ms),
  `timeout` (20 s).
- Aviso importante: en regiones de baja textura (color plano, gradiente), el
  template matching no tiene información y el método 5 puede fallar por ruido;
  usar una región con textura/texto.

`[HIPÓTESIS]` Para nuestra pesca, `post_wait_freezes` sobre el botón de acción o
el HUD permitiría reemplazar sleeps fijos tras lanzar/retractar/comer. Pero en el
minijuego de tensión el cambio es continuo y rápido; no debe usarse para decidir
el release rojo. Es una herramienta para **transiciones de UI**, no para el bucle
de 50–100 ms.

### 5.4 Acciones

`3.1-PipelineProtocol.md:959-1483`: `DoNothing`, `Click`, `LongPress`, `Swipe`,
`MultiSwipe`, `TouchDown`, `TouchMove`, `TouchUp`, `Scroll`, `ClickKey`,
`LongPressKey`, `KeyDown`, `KeyUp`, `InputText`, `StartApp`, `StopApp`,
`StopTask`, `Command`, `Shell`, `Screencap`, `Custom`.

- `Click.target` puede ser `true` (lo reconocido), nombre de nodo, `[x,y]` o
  `[x,y,w,h]`; `target_method` elige el punto.
- `TouchDown.auto_up` es la red de seguridad para no dejar un dedo pulsado.
- `Command` permite ejecutar un script externo con `{IMAGE}`, `{BOX}`, etc.;
  `Shell` ejecuta en el dispositivo (solo ADB).
- `Screencap` guarda una captura en `log_dir/screencap/` para diagnóstico.

### 5.5 Custom Recognition / Custom Action

`docs/en_us/1.3-Custom&Agent.md` y `source/binding/Python/maa/`:

- **In-process**: `resource.register_custom_recognition(name, obj)` y
  `resource.register_custom_action(name, obj)` (`resource.py:412-572`). El
  pipeline los invoca con `recognition: Custom` / `action: Custom`.
- **Agent**: `AgentServer` en otro proceso, decoradores
  `@AgentServer.custom_recognition("X")` / `@AgentServer.custom_action("X")`;
  el cliente/UI hace de puente. Útil para aislar fallos y para reutilizar lógica
  Python sin bloquear el core.
- `CustomAction.run(context, argv)` recibe `task_detail`, `node_name`,
  `custom_action_param` (string JSON), `reco_detail`, `box`; puede llamar a
  `context.tasker.controller.post_*`, `context.run_recognition`,
  `context.override_pipeline`, `context.override_next`, etc.
- `CustomRecognition.analyze` recibe la imagen BGR y el ROI, y devuelve
  `box`/`detail` o `AnalyzeResult`.

`[VERIFICADO]` MaaPetit usa exactamente este mecanismo: un `CustomAction` llamado
`maapetit.fishing` que contiene toda la máquina de pesca en Python
(`agent/action/fishing.py:89` y `@agent_action`), mientras MaaFramework aporta
controller, captura, recursos y ciclo de vida del task. Es el precedente más
directo para nuestro caso.

---

## 6. Errores, parada y observabilidad

- `[VERIFICADO]` `post_stop` es asíncrono y debe poder interrumpir
  `wait_freezes`/sleep; hubo un fix específico `41ca0b4` (“post_stop 打断
  wait_freezes 与 sleep”) y `edfd82f` (“unificar estado terminal tras stop
  externo”). Aun así, la incidencia #1635 muestra un caso de bloqueo real.
- `[VERIFICADO]` Event sinks: `ResourceEventSink`, `ControllerEventSink`,
  `TaskerEventSink`, `ContextEventSink` (`event_sink.py`, `context.py`).
  `ContextEventSink` expone `on_node_transition`, `on_node_wait_freezes`,
  `on_node_next_list`, `on_node_recognition`, `on_node_action`. El callback
  incluye `task_id`, `reco_id`, `action_id`, `node`, `focus`, `pipeline`,
  `reason`, etc.
- `[VERIFICADO]` `docs/en_us/2.3-CallbackProtocol.md` define mensajes
  `Resource.Loading.*`, `Controller.Action.*`, `Tasker.Task.*`,
  `Node.Recognition.*`, `Node.Action.*`, `Node.WaitFreezes.*`, con JSON de
  detalles y razones (`completed`, `matched`, `cancelled`,
  `recognition_timeout`, etc.).
- `[VERIFICADO]` `Tasker.set_log_dir()` y las capturas de debug
  (`debug_draw_`) permiten reconstruir una ejecución. No hay un “error bundle”
  tan completo como el de ALAS, pero los eventos son más estructurados.

`[HIPÓTESIS]` Para nuestro motor, el esquema de eventos de MaaFramework es un
buen modelo de JSONL: `task`, `node`, `recognition`, `action`, `wait_freezes`,
`reason`, `elapsed`, `box`, `score`. Se puede copiar el **esquema**, no el código.

---

## 7. Linux, Android físico y ADB remoto

- `[VERIFICADO]` El core C++ se construye en Linux (`CMakeLists.txt`,
  `docs/en_us/4.1-BuildGuide.md`); el binding Python se instala con
  `pip install maafw` (`source/binding/Python/pyproject.toml`; dependencias
  `numpy`, `strenum`, `MaaAgentBinary`).
- `[VERIFICADO]` `MaaAdbControllerCreate` usa el binario `adb` y un serial; los
  métodos de captura/entrada se eligen por bitmask. `AdbDeviceFinder` reconoce
  seriales `ip:port`, hace `adb connect` con timeout de 3 s y sondea
  reachability TCP en paralelo (`source/MaaToolkit/AdbDevice/AdbDeviceFinder.cpp`).
  Por tanto, una dirección Tailscale ya conectada por `adb connect` es válida.
- `[VERIFICADO]` El descubrimiento automático de dispositivos puede equivocarse
  con emuladores (issue #1405: confunde WSABuilds con 应用宝); no es un problema
  para una tablet física si pasamos el serial explícito.
- `[VERIFICADO]` El controlador Android nativo (`MaaAndroidNativeControlUnit`)
  está pensado para ejecutarse **en** Android, no en el host; no aplica a nuestro
  VPS Linux.

---

## 8. Encaje en petit-automation

### 8.1 Lo que no conviene hacer

- **No** sustituir nuestra captura scrcpy por `AdbController`. Sería una regresión
  de latencia/throughput en Tailscale.
- **No** meter el bucle de tensión del sedal en un pipeline de nodos con
  `rate_limit`/`wait_freezes`: el minijuego requiere decisiones de ~50–100 ms y
  acciones device-side; el pipeline está pensado para transiciones de UI.
- **No** adoptar el `AgentServer` como única vía de extensión: añade un proceso y
  un protocolo; para nuestro caso, el registro in-process es suficiente.

### 8.2 Lo que sí conviene estudiar/adaptar

1. **`CustomController` en Python** envolviendo `ScrcpyClient`: permitiría usar
   MaaFramework como orquestador sin perder nuestra captura/control. Coste
   estimado: 1–2 días de prototipo; riesgo: ABI, hilos, formato BGR, resolución.
2. **Pipeline para tareas de UI**: abrir menú, equipar caña, cerrar diálogos,
   ir a la costa, comer. `wait_freezes` + `on_error` + `jump_back` reducen
   sleeps fijos y código imperativo.
3. **CustomAction para pesca**: exactamente el patrón de MaaPetit; el pipeline
   entra al nodo `Fishing` y el CustomAction ejecuta el bucle de tiempo real.
4. **OCR/NN**: usar `NeuralNetworkDetect` para `fish_det.onnx` y OCR PP-OCR para
   nombres de peces/HUD en español; validar preprocesado y modelos.
5. **Event sinks**: adoptar el esquema para nuestro JSONL de diagnóstico.

### 8.3 Decisión recomendada (resumen)

| Decisión | Recomendación | Motivo |
|---|---|---|
| Captura | **Mantener scrcpy propio** | H.264 persistente; AdbController es por captura y lento en Tailscale |
| Control | **Mantener scrcpy + añadir MaaTouch `w`** | El socket scrcpy es persistente; MaaTouch da timing device-side |
| Orquestación | **Prototipo híbrido** | MaaFramework `CustomController` + pipeline + CustomAction; no adoptar todo de golpe |
| OCR/NN | **Evaluar MaaFramework** | Ya soporta PP-OCR y YOLOv8; evita reimplementar |
| Licencia | **LGPL dinámica** | Enlace permitido; compartir modificaciones de la biblioteca |

`[HIPÓTESIS]` El híbrido “nuestro device + MaaFramework Tasker” es la opción con
mejor relación coste/beneficio para P03–P05. Para P01.5/P02, un motor Python
propio inspirado en MaaFramework/ALAS es más rápido de iterar y no añade ABI.

---

## 9. Evidencias consultadas

- `README_en.md`, `docs/en_us/1.1-QuickStarted.md`, `1.3-Custom&Agent.md`,
  `2.1-Integration.md`, `2.2-IntegratedInterfaceOverview.md`,
  `2.3-CallbackProtocol.md`, `2.4-ControlMethods.md`, `3.1-PipelineProtocol.md`,
  `5.1-Troubleshooting.md`.
- `source/MaaAdbControlUnit/Manager/{AdbControlUnitMgr,ScreencapAgent,InputAgent}.cpp`.
- `source/MaaAdbControlUnit/Input/{MaatouchInput,MinitouchInput,MtouchHelper}.cpp`.
- `source/MaaFramework/Vision/{OCRer,NeuralNetworkDetector,TemplateMatcher,FeatureMatcher,ColorMatcher}.cpp`.
- `source/MaaFramework/Resource/{FastDeployOCRSession,OrtSession,InferenceResMgr}.cpp`.
- `source/binding/Python/maa/{controller,tasker,resource,custom_action,custom_recognition,event_sink,context}.py`.
- `source/MaaToolkit/AdbDevice/AdbDeviceFinder.cpp`.
- Issues #1271, #1364, #1405, #1521, #1635.