# Resultados experimentales — Fase 2 (Petit Automation)

Todas las cifras provienen de ejecuciones reales contra la tablet
SM-X810 (Galaxy Tab S9, Android 16) vía ADB sobre Tailscale.

## 1. Enlace ADB / Tailscale

| Métrica | Valor |
|---|---|
| RTT (ping) | 176–222 ms (mediana ≈ 207 ms) |
| Transferencia `adb shell dd` 4 MB | 480 KB/s (≈3.8 Mbit/s) |
| `adb pull` de un PNG 3.6 MB | 1.0 MB/s |
| `screencap -p` 2800×1752 a `/sdcard` | ~50 s (codificación PNG en CPU del dispositivo) |
| `screencap` raw a `/sdcard` | 229 ms en el dispositivo, pero 19.6 MB → ~40 s de transferencia |

Conclusión: la captura por `screencap` es inviable para tiempo real en este enlace
(1 fotograma cada ~40–60 s). Es obligatorio comprimir en el dispositivo.

## 2. Captura en tiempo real (cliente scrcpy propio)

Implementado en `src/petit/scrcpy.py`: se lanza `scrcpy-server` por `app_process`,
se abren dos sockets (`video`, `control`) vía `adb forward`, se parsea el framing
H.264 (cabecera de 12 B, flags en los bits altos del PTS) y se decodifica con
`ffmpeg` a `bgr24`. El hilo consumidor guarda **solo el último fotograma** (sin
acumular retraso).

| Configuración | fps | kbps | deriva (`wall−pts`) | intervalo mediano | intervalo p90 |
|---|---|---|---|---|---|
| 1280×800 @12, 1.5 Mbps | 4.2 | 873 | **2.54 s** | 5 ms | 1278 ms |
| 1280×800 @15, 2.5 Mbps | 7.9 | 695 | 0.65 s | 5 ms | 535 ms |
| 1024×640 @15, 1.5 Mbps | 7.8 | 556 | 0.11 s | 10 ms | 324 ms |
| **1024×640 @12, 0.9 Mbps** | **7.2–12.0** | **484–870** | **−0.02 … 0.1 s** | **124 ms** | **335 ms** |
| 800×500 @15, 0.9 Mbps | 3.6 | 466 | 2.80 s | 5 ms | 727 ms |
| 640×400 @15, 0.7 Mbps | 4.7 | 550 | 0.64 s | 5 ms | 864 ms |

Configuración elegida: **1024×640, max_fps=12, 900 kbps**. Es la única con
`pts_slope ≈ 1.00`, es decir, sin acumulación de retraso, y con llegada regular
de fotogramas (124 ms) en lugar de ráfagas.

Arranque del cliente: 4.5–7.3 s (incluye `adb push` del server y el handshake).
Latencia de ida y vuelta medida con estímulo visual (toque → cambio en pantalla):
**≈ 700 ms** con sondeo de 50 ms (cota superior; incluye la animación del juego).

## 3. Modelos ONNX en CPU (6 vCPU EPYC 9534, sin GPU)

| Modelo | Entrada | Salida | Carga | Latencia mediana | p90 |
|---|---|---|---|---|---|
| `fish_det.onnx` | 1×3×384×640 | 1×6×5040 (4 bbox + 2 clases) | **0.086 s** | **34 ms** | 42 ms |
| `coastal_seg.onnx` | 1×3×192×320 | 1×3×192×320 (softmax por píxel) | <0.1 s | **15–18 ms** | — |
| `reticle_cls.onnx` | 1×3×96×96 | 1×4 (`none/miss/solid/red`) | <0.1 s | — | — |
| `ocr/det.onnx` + `rec.onnx` | dinámica | 18710 clases (PP-OCRv6) | — | no usado | — |

`onnxruntime` 1.32 CPU es el motor elegido (OpenCV DNN 5.1 también carga los modelos,
pero ORT es más rápido y ya es el que MaaPetit prefiere cuando está disponible).

## 4. Reconocimiento visual sobre capturas Android reales

| Detector | Resultado |
|---|---|
| `fish_det.onnx` sobre frame Android 1024×640 | detecta la silueta de pez con **conf 0.83–0.85**; FPs en iconos de UI del borde derecho (filtrables por ROI) |
| `cast_bobber_hit.png` (retículo) | match **0.572–0.866** en el centro del indicador; sin retículo, máximo 0.469 (< umbral 0.52) |
| `coastal_seg.onnx` | separa océano/tierra correctamente en la vista de costa |
| Flotador (color) | detectado de forma estable (componente rojo 8–400 px en el agua) |
| Anzuelo de picadura | **no se observó ninguna picadura real** en las pruebas (ver §5) |

Evidencia visual: `artifacts/vision/det_*.png` (detecciones dibujadas),
`artifacts/burst/cast3_throw.jpg` (secuencia de lanzamiento),
`artifacts/frames/after_aim2.png` (flotador en el agua).

## 5. Acciones ejecutadas sobre el juego

| Acción | Estado | Evidencia |
|---|---|---|
| Abrir/cerrar el teléfono del juego | ✅ | `artifacts/frames/ui_back.png` |
| Equipar caña (ya venía equipada) | ✅ (sin automatizar) | capturas |
| Mantener el botón de acción (carga) | ✅ | `artifacts/burst/cast3/f_004.jpg` (anillo de carga) |
| Lanzar la caña (hold 0.42–0.45 s) | ✅ | `artifacts/frames/after_aim2.png` |
| Retraer la línea | ✅ | ciclos del runner |
| Mover al personaje (joystick) | ✅ | `artifacts/frames/after_move.png` |
| Rotar la cámara | ✅ (arrastre lateral) | `artifacts/runs/cam_*/cam_*.jpg` |
| Picadura detectada | ❌ | nunca hubo pez junto al flotador |
| **Captura de pez** | ❌ | — |

**Intentos de pesca automáticos: 3 ejecuciones, 8 lanzamientos, 0 picaduras, 0 capturas.**

## 6. Bloqueos identificados

1. **Precisión de apuntado.** El indicador de caída se desplaza ≈0.2 px por px de
   dedo en horizontal y se satura; los lanzamientos caían a 200–310 px del pez.
   El ajuste iterativo por realimentación del flotador no converge por la saturación.
   La solución correcta es **rotar la cámara** para llevar el pez al punto de reposo
   del indicador; la rotación sí funciona, pero el punto de anclaje elegido
   (0.62, 0.42) no siempre es zona de cámara (2 de 4 arrastres no movieron la escena).
2. **Cinemática de inactividad.** Tras unos minutos quieto, el juego entra en
   "Contemplar las estrellas" (zoom al personaje) y bloquea el apuntado; es un estado
   no reconocido por el prototipo, que debe abortar por seguridad.
3. **Sin muestras de picadura.** No se ha podido grabar una picadura real, así que
   la adaptación del `bite_icon` (escalas, posición) está sin validar en vivo.
4. **Enlace lento (207 ms RTT, ~4 Mbit/s).** Suficiente para 8–12 fps, pero cualquier
   control reactivo fino (tensión del hilo) tiene ~100 ms de retardo de ida.

## 7. Siguientes pasos propuestos

1. Sustituir el apuntado por **rotación de cámara en bucle cerrado** sobre la posición
   del pez (ya esbozado en `scripts/auto_fishing2.py`), calibrando la zona de cámara
   válida y la ganancia por sesión.
2. **Grabar una picadura real** (demo manual) para fijar la escala del `bite_icon` y el
   umbral CC; validar `detect_red_line` con la línea roja real.
3. Detección de estado global (idle / cinemática / diálogo / pesca) con un clasificador
   barato para no actuar nunca en un estado no reconocido.
4. Portar `ensure_fishing_rod_equipped` (botón de herramienta ya localizado).
5. OCR en español para el nombre del pez (los modelos PP-OCR sirven; hace falta el
   diccionario latino y ROIs móviles).