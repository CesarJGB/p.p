# P11 — Investigación externa, procedencia y licencias

Consulta: **2026-12-09**, sin tablet, ADB, scrcpy ni ejecución del juego. Los
commits externos se fijan para que las referencias no dependan de `main`.
Cuando solo se leyó el checkout local, se indica.

## 1. Documentos previos del proyecto (aprovechados, no repetidos)

Antes de esta fase existían tres ramas de investigación. Se reutilizaron sus
conclusiones y referencias:

| Rama | Commit | Contenido usado |
| --- | --- | --- |
| `research/maapetit-fishing-deep-dive` | `7d5930c4398a6c0d80e55cdd9be22997785846b0` | pesca, detección/selección de peces, apuntado, matriz de portabilidad |
| `research/android-hybrid-architecture` | `c0f367d1b6e83b6c10af64d4340fb8ae34645e7f` | inferencia Android, captura local, reparto VPS/Android, riesgos |
| `docs/auditoria-pesca-autonoma-20261208` | `def4c13f5f8551c430d52141e9ed4977284ebffe` | auditoría técnica y roadmap de pesca autónoma |

No se copió código de esas ramas. Sus documentos siguen siendo la referencia
para la comparación de arquitecturas; este documento añade lo específico de
P11: auditoría del modelo, decisión de tracker y estado de portabilidad.

## 2. MaaPetit — referencia principal

- Repositorio: <https://github.com/architect9331/MaaPetit>
- Commit consultado: `46f9914938693a2c1cf837feaf9c1f2c43732d08`
  (<https://github.com/architect9331/MaaPetit/tree/46f9914938693a2c1cf837feaf9c1f2c43732d08>)
- Licencia: **AGPL-3.0-only** (`LICENSE`, `THIRD_PARTY_NOTICES.md`).
- No se incorporó código, ni modelos, ni plantillas al repositorio; los pesos se
  usan localmente como artefactos de referencia y no se redistribuyen.

### 2.1 Detección

[`agent/coastal_ai.py#L127-L305`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_ai.py#L127-L305)
`FishDetectorAI`: YOLOv8n de dos clases (normal / borde dorado), entrada
640×384, letterbox gris 114, BGR→RGB `/255`, salida `(N, 4+C)`, transposición si
la primera dimensión es menor, argmax de clase, NMS IoU 0.45 y umbrales
0.28/0.35. Después aplica:

- [`agent/coastal_vision.py#L1805-L1893`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L1805-L1893):
  umbrales adaptativos, máscara HUD, `max_y`, exclusión de agua a 22 px,
  rechazo de oro compacto asociado a un beacon;
- [`agent/coastal_vision.py#L137-L170`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L137-L170):
  `select_fish_shadows` con políticas `all`, `gold_priority`, `gold_only`;
- [`agent/coastal_vision.py#L178-L197`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L178-L197):
  `reacquire_nearby_fish`, misma clase, radio 145 px, hasta 3 capturas
  separadas 150 ms.

### 2.2 Selección y confirmación

- [`agent/action/coastal_fishing.py#L3662-L3720`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L3662-L3720):
  filtra `130 ≤ cy ≤ 565` y distancia al avatar `≤ 515`, ordena por distancia y
  confianza, exige dos avistamientos cercanos y frena el avance.
- [`agent/action/coastal_fishing.py#L819-L887`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L819-L887):
  verificación multiángulo; en la función leída se elige `f2[0]`, por lo que no
  hay garantía matemática de que sea el mismo individuo.
- [`agent/action/coastal_fishing.py#L125-L138`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L125-L138):
  cooldowns de cancelación (0.35 s sin retículo, 1.5 s fallo en objetivo,
  2.4 s otros).

**Lectura:** MaaPetit no mantiene un tracker global de identidad multi-pez; usa
detección por frame, relectura cercana y verificación de ángulo. Nuestra
decisión de añadir identidad temporal con histéresis cubre un hueco real, sin
copiar su implementación.

## 3. MaaFramework

- Repositorio: <https://github.com/MaaXYZ/MaaFramework>
- Commit local consultado: `cb46cdb72ea81695e5c6961e19cca24456d043fd`
  (upstream en la consulta: `52fbc7384f431d6490fafab71d04e60b785c1be9`).
- Licencia: **LGPL-3.0** (`LICENSE.md`).
- Interés: [`source/MaaFramework/Vision/InferenceSession.h`](https://github.com/MaaXYZ/MaaFramework/blob/cb46cdb72ea81695e5c6961e19cca24456d043fd/source/MaaFramework/Vision/InferenceSession.h)
  define una abstracción `InferenceSession` con motores **ONNXRuntime** y
  **NCNN**; [`NeuralNetworkDetector.cpp`](https://github.com/MaaXYZ/MaaFramework/blob/cb46cdb72ea81695e5c6961e19cca24456d043fd/source/MaaFramework/Vision/NeuralNetworkDetector.cpp)
  implementa detección YOLO con NMS y metadatos.
- **No adoptado**: su pipeline JSON, controladores de ventana y semántica de
  tareas no encajan con el control táctil Android de este proyecto. Se
  aprovecharon las ideas de separación detector/postproceso y de caché de
  inferencia, no código.

## 4. ALAS y MaaTouch

- ALAS: <https://github.com/LmeSzinc/AzurLaneAutoScript>, commit
  `4c00b7dbd68a9be8c88679e5f6c2e370b4bb27b5`, **GPL-3.0**. Se consultó su
  integración de MaaTouch/minitouch; no se incorporó código.
- MaaTouch: <https://github.com/MaaAssistantArknights/MaaTouch>, commit
  `a1e003ccef0fd039b9ae7263179e3de74ce654e4`, **Apache-2.0**. Su comando `w ms`
  duerme en el dispositivo, pero no hay ACK por lote, caducidad, cancelación
  preemptiva ni liberación en EOF. E04 ya lo evaluó y construyó su helper; P11
  no lo necesita.

## 5. Tracking ligero: ByteTrack, SORT, OC-SORT

| Proyecto | Commit | Licencia | Qué aporta | Decisión P11 |
| --- | --- | --- | --- | --- |
| [ByteTrack](https://github.com/FoundationVision/ByteTrack) | `d1bf0191adff59bc8fcfeaa0b33d3d1642552a99` | MIT | asociación de detecciones de baja puntuación, Kalman, trayectorias | no adoptado: 1–3 peces y 7–12 fps no justifican la complejidad; no hay modelo de apariencia |
| [SORT](https://github.com/abewley/sort) | `2236dff5019565958b84df7d871d41cc1db58ac7` | **GPL-3.0** | Kalman + Hungarian + IoU | no adoptado: licencia y coste |
| [OC-SORT](https://github.com/noahcao/OC_SORT) | `8462e7e729a93ccd3bd995c0a79a890336cb3a0b` | MIT | asociación centrada en observación/momentum, mejor recuperación | no adoptado: misma complejidad; su idea de no extrapolar a ciegas se refleja en el límite de predicción de 0.20 s |

El tracker P11 es original: puerta de centro dependiente de `dt`, IoU,
compatibilidad de clase, predicción acotada, último centro como respaldo,
pérdida/reaparición y reset por sesión/geometría/época. Se eligió por
auditabilidad y porque el selector ya aporta la capa de decisión.

## 6. Runtimes de inferencia móvil

- [ONNX Runtime](https://github.com/microsoft/onnxruntime), commit
  `f149721e558285aa2d37f3f1309bb4c7b589e29a`, **MIT**. Versión usada en el VPS:
  1.32.0. Documentación móvil:
  <https://onnxruntime.ai/docs/tutorials/mobile/>. Candidato inicial para
  Android CPU; el modelo es opset 12, FP32, formas fijas y operadores comunes.
- [ncnn](https://github.com/Tencent/ncnn), commit
  `3c87e84f0cfe95f143bff14810a0deca4cbc90a9`, licencia BSD-3 (GitHub la marca
  `NOASSERTION` por componentes adicionales; revisar `LICENSE` y
  `THIRD_PARTY`). Requiere conversión ONNX→ncnn y revalidar operadores.
- [LiteRT](https://github.com/google-ai-edge/LiteRT), commit
  `5405d48d489d42064f0f61e2a72b89eea807998a`, **Apache-2.0**. Requiere
  conversión y revalidación de formas/precisión.
- **No se adopta ninguno** en P11. La decisión queda abierta hasta medir en la
  Galaxy Tab S9; ver [`p11-portabilidad-android.md`](p11-portabilidad-android.md).

## 7. Captura y control Android

- [MediaProjection](https://developer.android.com/media/grow/media-projection)
  y [ImageReader](https://developer.android.com/reference/android/media/ImageReader):
  captura de pantalla con `RGBA_8888`, posible `rowStride`/padding, copia a
  RGB, resolución y cadencia variables. No se ejecutó en dispositivo.
- [InputManager/injectInputEvent](https://developer.android.com/reference/android/hardware/input/InputManager)
  requiere privilegios/identidad adecuada; el helper E04 usa `app_process` como
  UID shell, no una app normal. La inyección táctil sigue siendo la restricción
  principal para una migración Android.
- El proyecto ya tiene E01 (PTS), E02 (diagnóstico asíncrono) y E04 (actuador
  local medido). P11 no los sustituye.

## 8. Qué se reutilizó y qué no

| Elemento | Procedencia | Uso en P11 | Licencia/estado |
| --- | --- | --- | --- |
| `fish_det.onnx` (contrato) | MaaPetit, resource/model | inferencia local con el mismo contrato | pesos no redistribuidos; derechos sin resolver; AGPL declarada por Ultralytics |
| Letterbox / umbrales por clase / NMS | MaaPetit `coastal_ai.py` | reimplementado en `perception/detector.py` | idea/algoritmo, sin copia literal |
| Gate de agua/HUD/oclusor | MaaPetit `coastal_vision.py` + detector de flotador propio | `postprocess_detections` | reimplementación propia |
| Relectura cercana 145 px/3×150 ms | MaaPetit `reacquire_nearby_fish` | generalizada a pérdida/reaparición con tiempo real | idea, no código |
| `detect_bobber` existente | p.p (`android_vision.py`) | oclusor de contexto en replay | código propio del proyecto |
| ByteTrack/SORT/OC-SORT | externos | solo referencia conceptual | no incorporados |
| MaaFramework/ALAS/MaaTouch | externos | solo referencia | no incorporados |
| ORT/ncnn/LiteRT | externos | ORT ya está en requirements; los otros solo evaluación | no añadidos |

## 9. Licencias y límites de evidencia

- El repositorio **no declara licencia de proyecto** (`NOTICE.md`).
- MaaPetit es AGPL-3.0-only; sus modelos/plantillas no se redistribuyen. No se
  copió código AGPL a `src/petit/perception/`.
- ByteTrack/OC-SORT (MIT) y SORT (GPL-3.0) no se incorporaron; no hay obligación
  nueva por ellas.
- No se auditó legalmente la licencia de los pesos. La ficha del modelo declara
  AGPL-3.0 de Ultralytics; el uso/redistribución requiere revisión del titular.
- Las cifras de P11 son offline. No se declaran latencias, FPS, precisión ni
  consumo de la tablet.