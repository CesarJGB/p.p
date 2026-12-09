# P11 — Portabilidad a Android (Galaxy Tab S9, Snapdragon 8 Gen 2)

**Estado:** análisis y separación de capas; **no** se implementó una migración
ni se ejecutó nada en la tablet. La decisión de runtime y de reparto queda
abierta hasta medir en hardware.

## 1. Principio: una lógica canónica por responsabilidad

P11 separa conceptual y físicamente:

| Responsabilidad | Módulo canónico | Dependencias actuales | Candidato Android |
| --- | --- | --- | --- |
| Adquisición de cuadros | `scrcpy.py` / `video.FrameGrabber` (E01) | scrcpy, PyAV | MediaProjection + ImageReader |
| Identidad de cuadro/sesión/geometría/época | `perception.types.FrameIdentity` | stdlib | mismo contrato, generado desde el capturador |
| Preproceso | `perception.detector.OnnxFishDetector` | OpenCV, NumPy | OpenCV Android o JNI; buffers reutilizados |
| Inferencia | `OnnxFishDetector` | ONNX Runtime CPU | ORT Mobile CPU / ncnn / LiteRT (abierto) |
| Postproceso | `postprocess_detections` | NumPy/CV mínimo | misma lógica, preferiblemente Kotlin/C++ con vectores de oro |
| Seguimiento | `perception.tracker.FishTracker` | stdlib | puerto Kotlin/C++ o ejecución en VPS |
| Selección | `perception.selector.FishSelector` | stdlib | puerto Kotlin/C++ o ejecución en VPS |
| Diagnóstico | `PerceptionResult.as_dict` + replay | stdlib/JSON | mismo esquema JSON |
| Control táctil | `actuator.LocalAndroidActuator` + E04Touch | adb/app_process | E04 ya es local; no se toca en P11 |

No se crea una segunda implementación de percepción para Android. Si se porta,
debe ser un **puerto del mismo contrato** con vectores de oro (JSON de entrada y
salida) generados por la implementación Python. El tracker y el selector son
stdlib y pequeños; son los primeros candidatos a portar o a dejar en el VPS.

## 2. Compatibilidad del modelo actual

`fish_det.onnx` (auditado con ONNX Runtime 1.32.0):

| Aspecto | Valor | Implicación móvil |
| --- | --- | --- |
| Opset / IR | 12 / 7 | ORT Mobile y ncnn/LiteRT requieren conversión y validación |
| Entrada | FP32 `1×3×384×640` fija | sin formas dinámicas; buen encaje para CPU/NPU |
| Salida | FP32 `1×6×5040` | 30 240 floats ≈ 121 KiB por frame; postproceso barato |
| Tamaño | 12.7 MB | aceptable en APK/AAB; no requiere descarga en runtime |
| Operadores | Conv, Sigmoid, Mul, Resize, Split, Reshape, Softmax, Slice, MaxPool, Add/Div/Sub, Concat, Transpose | comunes; evitar proveedores que partitionen en exceso |
| Clases | 2 | sin OCR ni especies; no se inventan etiquetas |

No hay versión cuantizada ni INT8 validada. Cualquier INT8/FP16 requiere
calibración con escenas reales y comparación contra FP32; no se hizo.

## 3. Coste medido y coste desconocido

Medido en el VPS (Linux, ONNX Runtime CPU, `manual2` 1 035 frames):

- inferencia p50 **38.2 ms**, p95 48.0 ms;
- preproceso p50 1.24 ms; postproceso p50 1.40 ms;
- tracker p50 0.09 ms; selector p50 0.08 ms;
- total p50 41.1 ms;
- RSS del proceso ≈153 MiB (incluye Python, OpenCV y ORT).

Estas cifras **no** son de la tablet. En la Galaxy Tab S9 (Snapdragon 8 Gen 2)
hay que medir, como mínimo:

- latencia de captura MediaProjection + ImageReader (incluido `rowStride`);
- tiempo de copia/convert de RGBA a RGB y letterbox;
- inferencia ORT CPU con 1/2/4 hilos y, si se prueba, XNNPACK/QNN;
- p50/p95 de la ruta completa, no solo del modelo;
- memoria, batería, temperatura y throttling en sesiones de 30+ minutos;
- competencia con el render del juego (GPU/CPU) y con el compositor.

Sin esas medidas no se elige runtime. La alternativa conservadora es mantener
la inferencia en el VPS y enviar al dispositivo solo el contrato de percepción
(o ejecutar allí tracker/selector baratos).

## 4. Reparto de procesamiento: opciones

### A. Todo en VPS (estado actual)

- Captura scrcpy → frames al VPS → detector/tracker/selector → comandos táctiles.
- Ventaja: una sola implementación, depuración y replay fáciles.
- Coste: vídeo por Tailscale, latencia variable (E04 midió ~200 ms de RTT y
  frames de 124 ms p50, p90 335 ms) y dependencia de enlace.
- P11 ya produce un contrato que permite a P12/P14 consumir sin conocer el
  detector.

### B. Percepción local, decisiones en VPS

- Android captura, preprocesa e infiere; envía **solo detecciones/tracks** (no
  imágenes) al VPS.
- Ventaja: elimina la transferencia de vídeo y reduce el lazo de apuntado.
- Coste: portar detector/postproceso, permisos de captura, CPU/GPU compartida
  con el juego, y mantener paridad numérica con los vectores de oro.
- El contrato `PerceptionResult`/`AimTarget` ya es JSON y no depende de OpenCV.

### C. Todo local

- Captura + inferencia + tracker + selector + control en Android.
- Ventaja: mínima latencia y funciona sin VPS.
- Coste: mayor complejidad de app/daemon, permisos, inyección táctil, energía y
  actualizaciones. No se implementa en P11.

Recomendación provisional: **A** para el desarrollo actual, con el contrato P11
preparado para **B**; no adoptar C sin medidas de latencia/consumo.

## 5. Captura en Android: restricciones reales

- **MediaProjection** exige consentimiento del usuario y una sesión activa;
  Android 14+ añade restricciones/indicadores. No es un canal invisible.
- **ImageReader** entrega `Image` con `rowStride`/`pixelStride`; una copia
  ingenua a `Bitmap` puede costar más que la inferencia. Hay que reutilizar
  buffers y evitar `copyPixelsToBuffer` por frame si se puede.
- Resolución y orientación pueden cambiar; la identidad de geometría de E01/
  E03 debe regenerarse y el tracker resetearse.
- La captura local compite con el render del juego; el frame rate efectivo no
  es el nominal.
- **Inyección táctil**: una app normal no puede inyectar en otra app. E04 usa
  `app_process` como UID shell; eso sigue siendo una restricción de despliegue
  (ADB, root o un servicio privilegiado). MediaProjection no concede permiso de
  entrada.
- El helper E04 ya tiene temporización local, ACK, watchdog y liberación; P11 no
  lo modifica.

## 6. Runtime: alternativas y criterio

| Runtime | Estado | A favor | En contra | Decisión |
| --- | --- | --- | --- | --- |
| ONNX Runtime Mobile CPU | candidato inicial | mismo modelo/ops; FP32; CPU EP estable; AAR oficial | tamaño de la librería; hilos compiten con el juego; sin NPU | probar primero en hardware |
| ORT XNNPACK | variante CPU | kernels optimizados ARM | particiones/overhead; no es NPU | comparar p95 total |
| ORT QNN / Hexagon | candidato avanzado | NPU/GPU Qualcomm | SDK, firmware, licencia, cobertura de operadores | solo si CPU no cumple |
| ncnn | alternativa | ligero, Vulkan, usado en MaaFramework | conversión ONNX→ncnn y revalidación | evaluar si ORT no rinde |
| LiteRT | alternativa | ecosistema Google, GPU/NPU Qualcomm | conversión y validación de operadores | evaluar si hay beneficio medido |
| PyTorch Mobile / otro | no considerado | — | no hay modelo en ese formato | descartado |

Criterio de aceptación futuro: paridad de detecciones con el contrato (mismos
centros/clases dentro de tolerancia), p95 de ruta completa menor que el
presupuesto de P12, memoria/energía aceptables y ninguna regresión de seguridad
táctil. Sin esas medidas, la decisión sigue **abierta**.

## 7. Qué falta para una migración real

1. Medir captura local (MediaProjection/ImageReader) sin inferencia.
2. Medir ORT CPU con el modelo actual y 1/2/4 hilos, con el juego en primer plano.
3. Comparar paridad numérica contra los vectores de oro P11.
4. Medir p50/p95 de captura→detección→tracker→selector.
5. Medir 30 min de memoria, batería y temperatura.
6. Decidir reparto A/B/C y, solo entonces, implementar el puerto.
7. Validar inyección táctil y permisos en el dispositivo autorizado.

Nada de esto se ejecutó en P11; la tablet no se usó.