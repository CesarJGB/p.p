# P12 — Portabilidad a Android (Galaxy Tab S9, Snapdragon 8 Gen 2)

**Estado:** análisis y separación de capas; **no** se implementó una migración
ni se ejecutó nada en la tablet. La decisión de runtime sigue abierta hasta
medir en hardware. P12 entrega vectores de referencia para comparar un futuro
puerto.

## 1. Principio: una política canónica, varios despliegues

| Responsabilidad | Módulo canónico | Dependencias | Candidato Android |
| --- | --- | --- | --- |
| Adquisición | `scrcpy.py`/`video.py` (E01) | scrcpy, PyAV | MediaProjection + ImageReader |
| Identidad de cuadro | `perception/types.FrameIdentity` | stdlib | mismo contrato generado por el capturador |
| Inferencia de peces | `perception/detector.OnnxFishDetector` | OpenCV/NumPy/ORT | ORT Mobile CPU |
| Seguimiento | `perception/tracker.FishTracker` | stdlib | Kotlin/C++ (pequeño) |
| Selección | `perception/selector.FishSelector` | stdlib | Kotlin/C++ (pequeño) |
| Movimiento de cámara | `orientation/motion.py` | OpenCV/NumPy | OpenCV Android o C++/JNI |
| Control de orientación | `orientation/controller.py` | stdlib + contrato P11 | Kotlin (recomendado) |
| Actuación | `orientation/actuator.py` | stdlib | virtual ahora; E04 futuro |
| Diagnóstico | JSON/JSONL de replay | stdlib | mismo esquema |

No se crea una segunda implementación de la política. Si se porta, debe ser un
**puerto del mismo contrato** validado con los vectores de
`artifacts/p12/vectors/`.

`petit.orientation.controller` y `types` no importan OpenCV: el paquete carga
`motion` de forma diferida, así que un consumidor stdlib (Kotlin/C++ o una
prueba de contrato) no paga por OpenCV. La estimación de movimiento sí lo
importa cuando se usa.

## 2. Vectores de referencia portables

Generados por [`scripts/p12_vectors.py`](../scripts/p12_vectors.py):

| Archivo | Entradas | Salidas esperadas |
| --- | --- | --- |
| `tracking.json` | cuadros, bbox, confianza, `CameraMotionHint` | estado/centro/velocidad del track, `velocity_comparable`, edades |
| `selection.json` | detecciones fixture + identidad live | `selection_status`, `target_id`, `actionable`, motivo |
| `motion.json` | imágenes `base.png`, `shifted.png`, `flat.png` + config | `dx/dy`, estado, inliers, calidad |
| `visual_error.json` | posición + `VisualSpace` | error, magnitud, `within_deadband`, `within_exit_band` |
| `orientation.json` | posiciones, tiempos, `world_state`, movimiento | estado, acción, motivo, delta de comando, ganancia, transiciones |
| `manifest.json` | configuración completa | `policy_digest` |

`policy_digest` actual: `4ec52b69d5097754f999b82a87fb56e1d8dabcda79b24ca8bd7bc4b3cbbacc0a`.
Si un puerto cambia una constante de política, el digest cambia: es la señal
para revisar si la divergencia es intencionada.

Tolerancias propuestas (en `manifest.json`):

- flotantes: `1e-5` absoluto;
- velocidad: `1e-4` absoluto;
- delta de comando: `1e-5` absoluto;
- estado/acción/motivo: exacto.

Los vectores son generados por la implementación Python; su valor es la
**equivalencia entre lenguajes**, no una validación independiente de precisión.

## 3. Qué puede ejecutarse en Android

### 3.1 Controlador y máquina de estados — **Kotlin, sí**

- Solo usa `math`, dataclasses y el contrato P11; no depende de OpenCV.
- Coste medido en el VPS: despreciable (microsegundos por decisión).
- Es la pieza con más valor de latencia: decide y produce comandos.
- Debe portarse con los mismos estados, límites y vectores de
  `orientation.json`.

### 3.2 Tracker y selector — **Kotlin/C++, sí**

- Estandard library; el coste medido es de 0,09/0,08 ms en el VPS.
- Si se portan, se elimina el envío de tracks por red.
- Mantener la misma asociación, histéresis y contrato `AimTarget`.

### 3.3 Estimación de movimiento — **OpenCV Android o C++**

- `goodFeaturesToTrack`, `calcOpticalFlowPyrLK`, `estimateAffinePartial2D` y
  `warpAffine` están en OpenCV Android.
- Reutilizar `Mat` y buffers; evitar convertir cada frame a `Bitmap`.
- Coste VPS: 5,5–7,1 ms a 320 px de ancho (CPU). En la tablet hay que medir
  con el juego en primer plano y 1/2/4 hilos.
- Alternativa: mantenerla en el VPS y enviar solo el `CameraMotionEstimate`
  (decenas de bytes) si el enlace lo permite.

### 3.4 Inferencia — **ORT Mobile como candidato inicial**

- `fish_det.onnx` es opset 12, FP32, `1×3×384×640`, salida `1×6×5040`,
  operadores comunes. Encaja en ORT Mobile CPU.
- No se decide runtime hasta medir en la Galaxy Tab S9: latencia p50/p95,
  memoria, batería, temperatura y competencia con el render del juego.
- Alternativas documentadas: ORT XNNPACK, ORT QNN/Hexagon, ncnn, LiteRT.
  No se añade ninguna dependencia en P12.

### 3.5 Captura y actuación

- MediaProjection + ImageReader exige consentimiento y lidia con `rowStride`;
  una copia ingenua puede costar más que la inferencia.
- La inyección táctil sigue siendo la restricción: una app normal no puede
  inyectar en otra. E04 usa `app_process` como UID shell.
- P12 **no** añade actuador real; el contrato DOWN/MOVE/UP futuro debe reusar
  las garantías de E04.1 (deadline, ACK, watchdog, STOP, liberación).

## 4. Reparto de procesamiento

| Opción | Ventaja | Coste | Estado |
| --- | --- | --- | --- |
| A. Todo en VPS (actual) | una implementación, replay fácil | vídeo por Tailscale, latencia variable | usado en P12 |
| B. Percepción local, decisiones en VPS | sin transferir vídeo; lazo más corto | portar detector/postproceso; CPU compartida | recomendado a medio plazo |
| C. Todo local | mínima latencia, sin VPS | daemon/app, permisos, energía, inyección | no implementado |

Recomendación provisional: **A** para el desarrollo actual, con el contrato y
los vectores preparados para **B**. No adoptar C sin medidas de latencia,
memoria y energía en la tablet.

## 5. Coste de transferir cuadros vs estados

- Un cuadro 1024×640 RGB son ≈1,9 MB sin comprimir; el H.264 de scrcpy ya lo
  comprime, pero sigue siendo el mayor coste de red.
- `CameraMotionEstimate` + `PerceptionResult` + `OrientationDecision` son
  kilobytes; el controlador y el tracker pueden vivir en el VPS sin enviar
  imágenes.
- Si la inferencia va a Android, enviar solo detecciones/tracks reduce el
  enlace a estados; el VPS puede seguir haciendo replay/diagnóstico.
- El presupuesto de P12 es de decenas de ms; la latencia real del enlace
  (E04 midió ~200 ms de RTT) domina. Por eso el lazo debe ser asíncrono y
  esperar una **observación nueva**, no un ACK.

## 6. Memoria, batería y temperatura

No medido en la tablet. Para una migración habría que medir:

- RSS/Java heap del proceso con ORT + OpenCV;
- memoria de los buffers de cámara y de los `Mat` reutilizados;
- batería y temperatura en sesiones de 30+ minutos con el juego en primer
  plano;
- throttling del Snapdragon 8 Gen 2 y su efecto en p95;
- competencia de CPU/GPU con el compositor del juego.

Sin esas cifras no se elige runtime ni se promete una latencia.

## 7. Protocolo de paridad Python ↔ Android

1. Congelar `policy_digest` y los vectores del commit.
2. Implementar el puerto con las mismas estructuras y constantes.
3. Ejecutar los vectores y comparar con tolerancias.
4. Ejecutar un replay corto con los mismos cuadros y comparar la traza
   (`state`, `action`, `reason`, `delta`, `gain_estimate`).
5. Solo entonces medir en hardware; una diferencia de latencia no se compensa
   cambiando la política, se documenta.

## 8. Qué falta para una migración real

1. Medir captura local (MediaProjection/ImageReader) sin inferencia.
2. Medir ORT CPU con el modelo actual y 1/2/4 hilos, con el juego delante.
3. Medir OpenCV Android para LK/RANSAC a 320 px.
4. Comparar paridad con los vectores P11/P12.
5. Medir p50/p95 de captura→detección→tracker→movimiento→control.
6. Medir 30 min de memoria, batería y temperatura.
7. Decidir reparto A/B/C.
8. Diseñar y validar la extensión DOWN/MOVE/UP de E04.1 antes de cualquier
   actuación real.

Nada de esto se ejecutó en P12; la tablet no se usó.