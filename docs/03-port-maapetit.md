# Port de MaaPetit (PC/Windows) a Android — Fase 2

## 1. Qué se ha reutilizado, qué se ha adaptado y qué es nuevo

| Componente de MaaPetit | Ubicación | Estado en nuestro port | Notas |
|---|---|---|---|
| Modelo `fish_det.onnx` (YOLOv8n 640×384, 2 clases) | `resource/model/fish/` | **Reutilizado tal cual** | Entrada `1×3×384×640`, salida `1×6×5040`. Funciona sobre capturas Android (ver §3). |
| Modelo `coastal_seg.onnx` (MobileNetV2-FPN 320×192) | `resource/model/coastal/` | **Reutilizado** (medido) | 15–18 ms. Clases 0=tierra, 1=océano, 2=madera. |
| Modelo `reticle_cls.onnx` (96×96 → 4 clases) | `resource/model/coastal/` | **Reutilizado** (adaptado) | Clases `none/miss/solid/red`; nuestro `ReticleClassifier.classify_at()` recorta 192×144 y reescala. |
| Plantilla `bite_icon.png` (anzuelo dorado) | `resource/image/fishing/` | **Reutilizada** con pirámide ampliada | `detect_bite` portado con pre-filtro dorado + 8 escalas (ampliado a 10 para la escala móvil). |
| Plantillas `cast_bobber_hit/miss.png` | `resource/image/fishing/` | **Reutilizadas** | Validado: match 0.572–0.866 en el centro del indicador de lanzamiento Android. |
| `run_reel_loop` (máquina de estados de recobrado) | `fishing_vision.py:1479-1837` | **Portado** → `src/petit/fishing.py:ReelController` | Mismos tiempos: lift 1.10 s, rojo 0.16 s hold / 0.045 s release, debounce 0.35 s, salida por HUD idle 2 frames ≥0.80 s. |
| `detect_red_line` (línea de tensión) | `fishing_vision.py:1031-1223` | **Portado** → `android_vision.detect_red_line` | 5 máscaras HSV + HoughLinesP(22/55/16) + rechazos por grosor/cresta/continuidad (9 bins). |
| `aim_and_cast_reticle` (apuntado con retículo) | `coastal_vision.py:3232-4120` | **Adaptado parcialmente** | El bucle de servo con `gain=3.2` y deltas de ratón no aplica: en Android el arrastre es táctil y el desplazamiento se satura. Se sustituyó por calibración por flotador/rotación de cámara. |
| `is_idle_hud` / `is_cast_line_active` | `fishing_vision.py:1268-1352` | **Reimplementado equivalente** | El HUD móvil no tiene badge `Tab`: comparamos el icono del botón de acción (NCC>0.90) contra una captura del estado idle. |
| `game_view.py` (normalización 1280×720) | `game_view.py` | **Sustituido** | Android es 16:10 (2800×1752). Todas nuestras ROIs son fracciones del frame. |
| `game_keys.py` / control Win32 (SendInput) | `game_keys.py`, `navigation/controller.py` | **Sustituido** por capa de compatibilidad | Captura: cliente scrcpy propio. Entrada: socket de control scrcpy (touch DOWN/MOVE/UP). |
| `ensure_fishing_rod_equipped` (rueda de herramientas) | `fishing_vision.py:2195-2332` | **No portado (todavía)** | En la tablet la caña ya estaba equipada; el botón de herramienta está localizado en (0.898, 0.554). |
| OCR de nombre/rareza (`recognize_catch_info`) | `fishing_vision.py:396-484` | **No portado** | Los modelos PP-OCR están; haría falta adaptar ROIs y el idioma de la UI (el juego está en español). |

## 2. Flujo completo reconstruido (y su correspondencia Android)

```
[1] preflight      fishing.py:285-375        -> comprobar estado (HUD idle, sin diálogos)
[2] elegir pez     coastal_vision:1805-2582  -> fish_det.onnx sobre el frame Android
[3] apuntar+lanzar coastal_vision:3232-4120  -> hold del botón + arrastre + release
[4] confirmar      fishing.py:531-545        -> flotador rojo/blanco detectado en el agua
[5] esperar picada fishing.py:599-640        -> bite_icon multi-escala (CC≥0.78, SQ≥0.70)
[6] recobrar       fishing_vision:1479-1837  -> hold continuo + micro-soltadas si rojo
[7] resultado      fishing.py:737-868        -> toast izquierdo / vuelta del HUD idle
```

Constantes portadas literalmente (no "mejoradas"): `INITIAL_LIFT_HOLD_S=1.10`,
`RED_HOLD_S=0.16`, `RED_RELEASE_S=0.045`, `RED_CLEAR_CONFIRM_FRAMES=1`,
`RED_EVENT_DEBOUNCE_S=0.35`, `_RED_ENTRY_MIN_HOLD_S=0.08`, `reel_timeout=45`,
`bite_timeout=18`, `cast_hold=0.35`.

## 3. Diferencias PC ↔ Android verificadas experimentalmente

| Aspecto | PC (MaaPetit) | Android (medido) |
|---|---|---|
| Resolución de referencia | 1280×720 normalizado (16:9) | 2800×1752 nativo (16:10); capturamos 1024×640 |
| Lanzar | mantener LMB `cast_hold` y soltar | **mantener el botón de acción** (0.874, 0.766) y soltar: idéntico concepto |
| Apuntar | deltas de ratón mueven el retículo, ganancia 3.2 px ratón/px retículo | el dedo mueve el indicador **pero se satura** (~0.2 px/px en X); apuntar en horizontal exige **rotar la cámara** |
| Indicador de caída | plantillas `cast_bobber_*` (30×36) | mismas plantillas, escaladas ×0.9–2.8; match 0.57–0.87 |
| HUD idle | badge `Tab` o icono de caña desplazado | icono del botón de acción; comparación NCC |
| Cámara | bloqueada mientras se apunta | igual (se bloquea al mantener) |
| Botón de acción | LMB | círculo grande inferior derecho; se convierte en "stick" al mantener |
| Joystick | WASD | zona izquierda; arrastre flotante |
| Cinemática de inactividad | — | **"Contemplar las estrellas"**: zoom al personaje que bloquea el apuntado |
| Idioma de UI | chino | español (los keywords OCR de MaaPetit no sirven) |

## 4. Por qué no se reutilizó el pipeline de MaaFramework

`maafw` ejecuta *pipelines* JSON con tareas y controladores de ventana Win32. En Android
el controlador sería `AdbController`, pero los nodos de `tasks/Fishing.json` son
reconocimientos de imagen 1280×720 con acciones de teclado/ratón; portarlos exige
reescribir todos los ROIs y las acciones, y aun así el control táctil (multitouch,
mantener pulsado y arrastrar) no está expuesto por los nodos. Se optó por reutilizar
los **algoritmos y modelos** (el valor real) y sustituir solo la capa de E/S.