# P12 — Investigación externa, procedencia y licencias

**Consulta:** 2026-12-09. Sin tablet, ADB, scrcpy ni ejecución del juego. Los
commits se fijan para que las referencias no dependan de `main`.

## 1. Documentos previos del proyecto

Se reutilizaron las conclusiones ya almacenadas, sin repetir la investigación:

| Rama | Commit | Uso |
| --- | --- | --- |
| `research/maapetit-fishing-deep-dive` | `7d5930c4398a6c0d80e55cdd9be22997785846b0` | pesca, apuntado, matriz de portabilidad |
| `research/android-hybrid-architecture` | `c0f367d1b6e83b6c10af64d4340fb8ae34645e7f` | reparto Android/VPS, captura local |
| `docs/auditoria-pesca-autonoma-20261208` | `def4c13f5f8551c430d52141e9ed4977284ebffe` | auditoría y roadmap |

También se aprovecharon
[`docs/p11-investigacion-externa.md`](p11-investigacion-externa.md) y
[`docs/03-port-maapetit.md`](03-port-maapetit.md). Este documento añade lo
específico de P12: orientación de cámara, movimiento global y control.

## 2. MaaPetit — referencia principal

- Repositorio: <https://github.com/architect9331/MaaPetit>
- Commit consultado: `46f9914938693a2c1cf837feaf9c1f2c43732d08`
  (<https://github.com/architect9331/MaaPetit/tree/46f9914938693a2c1cf837feaf9c1f2c43732d08>)
- Licencia: **AGPL-3.0-only**. No se copió código, modelo, plantilla ni texto
  al repositorio.

### 2.1 Diferencia esencial: PC con ratón, no Android táctil

MaaPetit controla el cliente de PC. Su cámara se mueve con **movimiento
relativo de ratón**, no con un arrastre táctil Android:

- [`agent/navigation/controller.py#L1017-L1038`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/navigation/controller.py#L1017-L1038)
  `relative_camera(controller, dx, dy)`: valida `type(dx) is int`,
  `|dx| <= MAX_CAMERA_PIXELS=8192`, `|dy| <= 300`; prefiere
  `controller.post_relative_move` y cae a `SendInput` de Win32.
- No hay DOWN/MOVE/UP táctil ni deadline Android; no es trasladable
  directamente a `E04Touch`.

Por eso P12 **no** reutiliza su ganancia ni sus constantes. Solo reutiliza
ideas de control: pasos acotados, verificación multiángulo y restauración del
yaw.

### 2.2 Orientación y verificación multiángulo

- [`agent/action/coastal_fishing.py#L802-L820`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L802-L820)
  `_pitch_to_top_down`: varios `relative_camera(..., 0, dy_step)` para llevar
  el pitch al cenital. La cámara es un estado que se **fuerza y se restaura**,
  no un gesto único.
- [`agent/action/coastal_fishing.py#L823-L887`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L823-L887)
  `_verify_fish_multi_angle`: gira ±65 unidades, vuelve a capturar, exige que
  la sombra de pez persista en océano profundo y restaura el yaw si no.
  Es una **verificación activa de identidad/realidad**, no un simple umbral.
- [`agent/action/coastal_fishing.py#L1180-L1195`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L1180-L1195)
  `_unwind_yaw`: deshace el yaw acumulado en bloques seguros de ≤240 px.
- Barrido de costa: [`#L1340-L1425`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L1340-L1425)
  alterna pasos de cámara y búsqueda, con cancelación por STOP/duración.

**Lectura P12:** el control de cámara debe ser incremental, con pasos
acotados, restauración/abstención y verificación con una observación nueva. No
se copió la verificación multiángulo (P12 no tiene un modelo de oclusión/
reflejo equivalente), pero su principio está en la abstención y en la
necesidad de nueva evidencia.

### 2.3 Apuntado con retículo (no es P12)

- [`agent/coastal_vision.py#L3232-L3600+`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L3232)
  `aim_and_cast_reticle`: mantiene el botón izquierdo, **la cámara se bloquea**
  y el ratón mueve el **retículo 2-D**. Aprende `gain_x/gain_y` (semilla 3.2
  px de ratón por px de retículo), aplica un *lead* predictivo acotado,
  hace *fast-fail* si el retículo cubre el candidato sin ponerse sólido y
  cancela arrastrando a tierra (`red`).
- [`agent/coastal_vision.py#L2997-L3217`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L2997-L3217)
  `detect_cast_reticle`: plantillas + HSV + `ReticleClassifier`, máscara HUD,
  búsqueda local con *hint* (≈5 ms frente a ≈225 ms), escala y anillo.
- [`agent/coastal_vision.py#L1715-L1725`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L1715-L1725)
  `_split_reticle_move`: parte deltas verticales >260 px en dos pasos legales
  para el límite `|dy| <= 300` de `relative_camera`.

**Diferencia con Petit Planet Android:** en el proyecto Android el dedo mueve
el indicador de caída pero se satura (~0,2 px/px) y el apuntado horizontal
exige **rotar la cámara** antes del lanzamiento. El lazo de retículo de
MaaPetit es, por tanto, P14 (apuntado fino), no P12 (orientación). Su ganancia
3.2 **no** se importa.

### 2.4 Movimiento global y estabilización

MaaPetit sí contiene estimación de movimiento global, útil como referencia de
diseño:

- [`agent/coastal_vision.py#L2620-L2642`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L2620-L2642)
  `phaseCorrelate` con ventana Hann para una traslación coherente bajo el agua;
  si la respuesta es alta y el desplazamiento ≤2,5 px, lo trata como estable.
- [`agent/coastal_vision.py#L2644-L2760`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L2644-L2760)
  `extract_shore_features` + `match_shore_progress`: **ORB + RANSAC
  `estimateAffinePartial2D`**, máscara de HUD/océano/jugador, reparto espacial
  de inliers (≥4 celdas de 48×48, span ≥120 px) y rechazo de escala fuera de
  `[0.85, 1.18]`.
- [`agent/coastal_pier_pose.py`](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_pier_pose.py)
  odometría visual con SIFT/BEV, `estimateAffinePartial2D`, rechazo de saltos
  (`max_step_yaw_deg=45`, `max_step_px=220`, escala `[0.82, 1.22]`) y
  anclajes para limitar deriva.

**Qué se aprovechó:** RANSAC sobre correspondencias, máscaras de exclusión,
rechazo de transformaciones implausibles y comprobación de que los inliers
estén distribuidos. **Qué no:** ORB/SIFT/BEV (más coste y complejidad de la
necesaria para un frame a frame pequeño), `phaseCorrelate` como estimador
principal (sensible a escenas dinámicas y sin inliers auditables) y las
constantes de MaaPetit.

### 2.5 Decisión sobre MaaPetit

| Elemento | Uso en P12 |
| --- | --- |
| `relative_camera` acotado | idea de paso máximo y rechazo de deltas ilegales |
| Multiángulo y restauración de yaw | idea de verificación/abstención |
| `_split_reticle_move` | idea de partir trayectorias largas |
| ORB+RANSAC+máscaras | referencia para el estimador; P12 usa LK+RANSAC |
| `aim_and_cast_reticle` | reservado a P14; no implementado |
| Constantes (3.2, 65/240 px, 8192) | **no** transferidas |

## 3. MaaFramework, ALAS y MaaTouch

- [MaaFramework](https://github.com/MaaXYZ/MaaFramework), commit local
  `cb46cdb72ea81695e5c6961e19cca24456d043fd`, **LGPL-3.0**. Su
  `InferenceSession` abstrae ONNX Runtime y NCNN; su pipeline JSON no encaja
  con el control táctil Android. No se incorporó código.
- [ALAS](https://github.com/LmeSzinc/AzurLaneAutoScript), commit
  `4c00b7dbd68a9be8c88679e5f6c2e370b4bb27b5`, **GPL-3.0**. Usa
  MaaTouch/minitouch; no se incorporó código.
- [MaaTouch](https://github.com/MaaAssistantArknights/MaaTouch), commit
  `a1e003ccef0fd039b9ae7263179e3de74ce654e4`, **Apache-2.0**. No ofrece ACK por
  lote, caducidad, cancelación preemptiva ni liberación en EOF; E04 ya lo
  evaluó y construyó su helper. P12 no lo usa.

## 4. OpenCV — funciones evaluadas

| Función | Uso P12 | Coste | Licencia |
| --- | --- | --- | --- |
| `goodFeaturesToTrack` (Shi-Tomasi) | sí, características dispersas | bajo | Apache-2.0 (OpenCV 4.5+; 5.x Apache-2.0) |
| `calcOpticalFlowPyrLK` | sí, flujo piramidal + FB check | bajo-medio | idem |
| `estimateAffinePartial2D` + RANSAC | sí, similitud 4-DOF | bajo | idem |
| `estimateAffine2D` | opción de config, no por defecto | bajo | idem |
| `phaseCorrelate` | no adoptado como principal | bajo | idem |
| ORB + BFMatcher + RANSAC | no adoptado; referencia | medio | idem |
| Farnebäck `calcOpticalFlowFarneback` | no adoptado | alto (denso) | idem |
| `warpAffine` | solo replay controlado | bajo | idem |

**LK vs Farnebäck:** LK disperso es más barato y da correspondencias con
verificación forward-backward; Farnebäck es denso, más caro y difícil de
auditar para máscaras/outliers. Para 320 px de ancho y 1–3 peces, LK es
suficiente.

**ORB vs LK:** ORB aporta invariancia a rotación/escala y funciona mejor con
desplazamientos grandes o cambios de perspectiva; a cambio, extrae descriptores
y hace *matching* más caro, y en escenas de agua/textura repetitiva produce
correspondencias ambiguas. P12 necesita el desplazamiento **pequeño** entre
cuadros consecutivos; LK es la opción ligera. ORB queda como alternativa si se
mide que LK falla con paneos rápidos.

**RANSAC:** adoptado a través de `estimateAffinePartial2D`; no se implementó
RANSAC propio. El respaldo de traslación usa mediana + MAD, que es un rechazo
robusto de outliers más simple y auditable.

## 5. Control visual (IBVS) y controladores

- **IBVS clásico** requiere una matriz de interacción y una calibración
  cámara-superficie. En un juego 3-D con FOV, pitch y zoom variables no se
  dispone de ese modelo; P12 usa un lazo proporcional incremental en el plano
  de imagen, que es la forma más simple de IBVS basada en imagen.
- **P** es suficiente: el error se reduce con pasos acotados y la ganancia se
  estima de la respuesta observada. **PID** añadiría un término integral que
  acumula error mientras la cámara responde con latencia y un derivativo sobre
  una señal ruidosa; sin una planta calibrada no hay justificación.
- **Modelos predictivos** (Kalman del estado cámara-pez) requerirían un modelo
  de transición y calibración; P11 ya aporta una predicción acotada del pez,
  pero P12 no la usa como realimentación de control.
- **Control adaptativo:** solo la ganancia escalar firmada
  (`scene_shift / finger_delta`), con EMA y límites. Es el mínimo necesario
  porque la relación táctil→rotación es desconocida y probablemente no lineal.

## 6. Android: procesamiento visual y ejecución

- [ONNX Runtime Mobile](https://onnxruntime.ai/docs/tutorials/mobile/),
  **MIT**: candidato inicial; el modelo es opset 12, FP32, formas fijas y
  operadores comunes. No se adopta como decisión definitiva.
- [OpenCV Android](https://opencv.org/android/), **Apache-2.0**: dispone de
  `goodFeaturesToTrack`, `calcOpticalFlowPyrLK`, `estimateAffinePartial2D` y
  `warpAffine`; permite reutilizar buffers (`Mat`) y evitar copias.
- **Kotlin/C++**: el controlador y el tracker/selector son stdlib y pequeños;
  son los primeros candidatos a puerto Kotlin. La estimación de movimiento
  puede quedarse en C++/JNI con OpenCV.
- **JNI** solo se justifica si la estimación o el preproceso dominan el
  presupuesto; añade complejidad de build y de depuración.
- **MediaProjection/ImageReader**: captura local con `rowStride`, permisos y
  copia; no se midió. El reparto recomendado sigue siendo híbrido, no una
  migración completa.
- **Inyección táctil**: sigue siendo la restricción principal; E04 usa
  `app_process` como UID shell. P12 no la modifica.

Detalle de reparto y vectores en
[`p12-portabilidad-android.md`](p12-portabilidad-android.md).

## 7. Licencias y límites de evidencia

- MaaPetit: **AGPL-3.0-only**; solo lectura. No se copió código.
- MaaFramework: **LGPL-3.0**; no incorporado.
- ALAS: **GPL-3.0**; no incorporado.
- MaaTouch: **Apache-2.0**; no incorporado.
- OpenCV: **Apache-2.0**; ya es dependencia del proyecto.
- ONNX Runtime: **MIT**; ya es dependencia.
- ByteTrack/SORT/OC-SORT: no se usan en P12; el tracker es P11.
- El repositorio no declara licencia de proyecto (`NOTICE.md`); los pesos ONNX
  no se redistribuyen.

**Límite de evidencia:** no existe una grabación de rotación real de cámara en
los recursos publicados. Las cifras de P12 son de estimación sobre cuadros
existentes y de transformaciones controladas; no acreditan la sensibilidad del
juego ni la latencia del lazo físico.

## 8. Commits y archivos consultados

| Proyecto | Commit | Archivos/funciones |
| --- | --- | --- |
| MaaPetit | `46f9914938693a2c1cf837feaf9c1f2c43732d08` | `agent/navigation/controller.py` (`relative_camera`, `MAX_CAMERA_PIXELS`), `agent/action/coastal_fishing.py` (`_pitch_to_top_down`, `_verify_fish_multi_angle`, `_unwind_yaw`, bucle de apuntado), `agent/coastal_vision.py` (`aim_and_cast_reticle`, `detect_cast_reticle`, `_split_reticle_move`, `phaseCorrelate`, `extract_shore_features`, `match_shore_progress`), `agent/coastal_pier_pose.py` |
| MaaFramework | `cb46cdb72ea81695e5c6961e19cca24456d043fd` | `source/MaaFramework/Vision/InferenceSession.h`, `NeuralNetworkDetector.cpp` |
| ALAS | `4c00b7dbd68a9be8c88679e5f6c2e370b4bb27b5` | integración MaaTouch/minitouch |
| MaaTouch | `a1e003ccef0fd039b9ae7263179e3de74ce654e4` | protocolo de entrada |
| OpenCV | 5.1.0 en el VPS | `goodFeaturesToTrack`, `calcOpticalFlowPyrLK`, `estimateAffinePartial2D`, `warpAffine` |
| ONNX Runtime | 1.32.0 en el VPS | CPUExecutionProvider |

## 9. Qué se reutilizó y qué no

| Elemento | Procedencia | Uso P12 | Licencia/estado |
| --- | --- | --- | --- |
| Paso acotado + restaurar yaw | MaaPetit | idea de control incremental | no copiado |
| Verificación con nueva observación | MaaPetit | abstención/`AWAITING_OBSERVATION` | no copiado |
| Máscaras HUD/agua/jugador | MaaPetit + proyecto | `CameraMotionConfig.exclusion_norm` | reimplementado |
| ORB+RANSAC | MaaPetit/OpenCV | referencia; P12 usa LK+RANSAC | OpenCV Apache-2.0 |
| `relative_camera` y constantes | MaaPetit | **no** (PC/ratón) | no aplicable |
| `aim_and_cast_reticle` | MaaPetit | **no** (P14) | AGPL, no copiado |
| `fish_det.onnx` | MaaPetit | P11, no modificado | pesos no redistribuidos |
| ORT Mobile / OpenCV Android | externos | evaluación de portabilidad | no adoptados aún |