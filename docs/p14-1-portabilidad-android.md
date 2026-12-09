# P14.1 — Portabilidad Android y reparto híbrido

**Estado:** diseño y vectores; **no** se ejecutó nada en la Galaxy Tab S9. No se
elige runtime definitivo ni se declara rendimiento móvil.

## 1. Separación de responsabilidades

| Responsabilidad | Módulo canónico | Dependencias | Candidato Android |
| --- | --- | --- | --- |
| Captura | E01 `scrcpy.py`/`video.py` | scrcpy, PyAV | MediaProjection + ImageReader |
| Identidad de cuadro | `perception/types.FrameIdentity` | stdlib | mismo contrato |
| Detección de peces | `perception/detector.py` | OpenCV/NumPy/ORT | ORT Mobile o C++/JNI |
| Seguimiento | `perception/tracker.py` | stdlib | Kotlin/C++ |
| Selección | `perception/selector.py` | stdlib | Kotlin/C++ |
| Movimiento de cámara | `orientation/motion.py` | OpenCV/NumPy | OpenCV Android |
| Orientación P12 | `orientation/controller.py` | stdlib + P11 | Kotlin |
| **Reconocimiento del retículo** | `aiming/reticle.py` | OpenCV/NumPy (+ORT opcional) | OpenCV Android o C++/JNI |
| **Relación pez↔retículo** | `aiming/relation.py` | stdlib | Kotlin |
| **Controlador P14.1** | `aiming/controller.py` | stdlib | Kotlin |
| **Construcción de trayectoria** | `aiming/joystick.py`, `trajectory.py` | stdlib | Kotlin |
| **Coordinación** | `aiming/coordinator.py` | stdlib | Kotlin |
| **Actuación** | `actuator.LocalAndroidTrajectoryActuator` + `E04Touch` | Android | ya local |
| Diagnóstico | JSON/JSONL | stdlib | mismo esquema |

No se crea una segunda política. Un puerto debe ser una implementación del
mismo contrato, validada con los vectores de `artifacts/p14-1/vectors/`.

## 2. Qué gana y qué cuesta mover a Android

### 2.1 Por qué el lazo cerrado se beneficia de estar en el dispositivo

El lazo P14.1 tiene una cadencia de corrección de cientos de ms. Si la captura,
la detección del retículo, el cálculo de error y la ejecución táctil están en
dispositivos distintos, cada corrección acumula:

- captura → red → detección → red → decisión → red → actuador;
- latencia variable del enlace;
- riesgo de asociar una respuesta visual a una acción ya vieja.

Mantener captura + retículo + error + trayectoria en el mismo dispositivo
reduce el lazo y permite que el actuador local espere la observación local. No
obstante, **no se ha medido** esa mejora en la tablet.

### 2.2 Reparto propuesto (provisional)

| Opción | Descripción | Estado |
| --- | --- | --- |
| A. Todo VPS | una implementación, replay fácil; vídeo por Tailscale | usado en P14.1 |
| B. Percepción local, política VPS | Android detecta retículo/pez y envía estados; VPS decide | recomendado a medio plazo |
| B2. Percepción + control local | Android detecta, mide error, decide y ejecuta; VPS supervisa | el más prometedor para el lazo fino |
| C. Todo local | sin VPS | no implementado |

No se adopta C ni se elige ORT Mobile/OpenCV Android hasta medir.

## 3. Qué se puede ejecutar ya en Android

### 3.1 Actuador

Sí. `E04Touch` v3 se compila offline y ejecuta trayectorias con temporización
local. Requisitos: jar desplegado, `app_process` como UID shell y autorización
de pruebas físicas (hoy deshabilitada).

### 3.2 Controlador y relación

Sí, en Kotlin/C++ sin dependencias pesadas:

- `aiming/controller.py`, `relation.py`, `joystick.py`, `coordinator.py`,
  `trajectory.py` son stdlib.
- El coste medido en el VPS es ~47 µs por decisión; el coste real en la tablet
  sería despreciable frente a la percepción.
- Deben portarse con los mismos estados, límites y vectores.

### 3.3 Reconocimiento del retículo

Es la pieza más costosa. En el VPS (1024×640, CPU, sin tabla):

| Medición | Valor |
| --- | --- |
| Adquisición inicial, sin clasificador | 292 ms media, 311 ms p95 |
| Seguimiento con ROI local, sin clasificador | 64 ms media, 76 ms p95 |
| Adquisición con clasificador | 296 ms media |
| Controlador | ~47 µs |

Opciones:

- **OpenCV Android**: `matchTemplate`, `findContours`, `fitEllipse`,
  `HoughLinesP`, `resize`, `cvtColor`, `GaussianBlur`; buffers `Mat`
  reutilizados; evitar conversiones a `Bitmap`.
- **C++/JNI**: mover high-pass, plantillas, componentes y verificación elíptica
  a C++ si Kotlin/OpenCV no cumple p95.
- **ROI local**: imprescindible; la búsqueda global solo en adquisición o
  pérdida.
- **Clasificador**: ORT Mobile si el modelo está disponible; no es
  imprescindible para localizar, pero mejora la especificidad (en los negativos
  reales, el clasificador eliminó el falso positivo de punta de caña).

El detalle de la variante de retículo (anillo + componentes + clasificador) es
el mismo que en Python; no se inventa un modelo nuevo.

## 4. Runtime y herramientas

| Tecnología | Estado | A favor | En contra | Decisión |
| --- | --- | --- | --- | --- |
| OpenCV Android | candidato | mismas operaciones que el VPS; maduro | tamaño; JNI; gestión de buffers | probar primero para retículo |
| ORT Mobile CPU | candidato | mismo `reticle_cls.onnx`; AAR oficial | tamaño; hilos compiten con el juego | probar con el clasificador |
| ORT XNNPACK | variante | kernels ARM | particiones/overhead | comparar p95 |
| ORT QNN/Hexagon | avanzado | NPU Qualcomm | SDK/firmware/operadores | solo si CPU no cumple |
| ncnn | alternativa | ligero, Vulkan | conversión y revalidación | evaluar si ORT no rinde |
| LiteRT | alternativa | ecosistema Google | conversión | evaluar |
| Kotlin | recomendado para política | stdlib, testeable, pequeño | requiere portar contratos | sí para control/relación/coordinación |
| C++/JNI | recomendado para visión pesada | control de memoria/SIMD | complejidad | sí si OpenCV Kotlin no cumple |
| Java puro | no para visión | simple | sin OpenCV | solo actuador/contrato |

No se elige un runtime definitivo ni se declara p95 de la Galaxy Tab S9.

## 5. Vectores de referencia portables

Generados por [`scripts/p14_1_vectors.py`](../scripts/p14_1_vectors.py):

| Archivo | Contenido |
| --- | --- |
| `reticle.json` | 3 imágenes controladas (sólido/discontinuo/rojo), hash, identidad, posición/estado esperados, tolerancia 5 px |
| `relation.json` | 12 casos de política/punto, error, dirección, incertidumbre, abstención |
| `controller.json` | escenario lineal y signo contrario, paso a paso, estado/error/ganancia |
| `joystick.json` | 5 modos, puntos, duración, longitud, corrección por error |
| `actuator_protocol.json` | comandos, ACKs, rechazos y garantías |
| `manifest.json` | SHA-256 de cada vector y notas |

Tolerancias propuestas:

- posición de retículo: 5 px a 1024×640;
- flotantes de error/ganancia: `1e-5` absoluto o `1e-3` relativo;
- estados/acciones/motivos: exactos;
- trayectoria: 3 px por punto.

Los vectores se generaron con la implementación Python; su valor es la
**equivalencia entre implementaciones**, no una validación independiente de
precisión.

## 6. Protocolo de paridad

1. Congelar el commit y el `manifest.json`.
2. Implementar el puerto con las mismas estructuras y constantes.
3. Ejecutar los vectores y comparar con tolerancias.
4. Ejecutar el replay controlado con los mismos cuadros y comparar
   `state/action/reason/error/gain/trajectory`.
5. Medir en hardware: captura, retículo, control, trayectoria, p50/p95.
6. Solo entonces decidir reparto y runtime.

## 7. Medidas pendientes en la tablet

- captura MediaProjection/ImageReader (rowStride, copia, formato);
- retículo: adquisición y seguimiento con ROI local, 1/2/4 hilos;
- clasificador ORT CPU/XNNPACK;
- ruta completa captura→retículo→error→decisión→trayectoria;
- memoria, batería, temperatura y throttling en sesiones de 30+ min;
- competencia con el render del juego;
- latencia y pérdida de eventos del actuador;
- recepción real del gesto por el juego (no solo ACK de Android).

Sin estas medidas no se declara portabilidad completada ni rendimiento.

## 8. Estado actual

- Contrato y vectores: listos.
- Actuador local: compilado y verificado offline; ejecución física deshabilitada.
- Reconocimiento/control: implementados y validados offline.
- Runtime Android: **no decidido**.
- Reparto híbrido: **no implementado**; solo diseñado.
