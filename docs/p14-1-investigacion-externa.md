# P14.1 — Investigación externa: apuntado, retículo y trayectorias táctiles

**Estado:** investigación offline. No se conectó la tablet ni se ejecutó el
juego. Las referencias se usaron para decidir arquitectura, no para copiar
código.

## 1. MaaPetit — referencia principal

| Dato | Valor |
| --- | --- |
| Repositorio | `https://github.com/architect9331/MaaPetit` |
| Snapshot local | `46f9914938693a2c1cf837feaf9c1f2c43732d08` (`v0.2.2-4-g46f9914`, 2026-12-08) |
| Licencia | **AGPL-3.0-only** |
| Uso | lectura; modelos/plantillas se referencian localmente, no se redistribuyen |
| Código copiado | **ninguno** |

### 1.1 Funciones y archivos estudiados

| Archivo | Línea / símbolo | Qué aporta |
| --- | --- | --- |
| `agent/coastal_vision.py` | `CastReticle` (197) | estado `hit/miss/red`, centro, score, cobertura, transiciones, brillo interior |
| `agent/coastal_vision.py` | `_classify_bobber_ring` (2861) | anillo elíptico de 72 muestras, cobertura, transiciones, clasificación sólido/discontinuo |
| `agent/coastal_vision.py` | `_refine_white_reticle` (2932) | corroboración con `reticle_cls.onnx` |
| `agent/coastal_vision.py` | `detect_cast_reticle` (2997) | high-pass de blancura, plantillas multi-escala, coarse-to-fine, anillo, rojo hueco, máscara HUD |
| `agent/coastal_vision.py` | `aim_and_cast_reticle` (3232–4120) | lazo cerrado completo de apuntado y lanzamiento |
| `agent/coastal_vision.py` | `_split_reticle_move` (1715) | divide un desplazamiento grande en trozos |
| `agent/coastal_ai.py` | `ReticleClassifierAI` (439) | recorte 192×144 → 96×96, 4 clases |
| `agent/bazaar_fishing_vision.py` | `detect_bazaar_bobber` | flotador/indicador en otra modalidad |
| `resource/model/coastal/reticle_cls.onnx` | — | clasificador de estado; **no** localizador |
| `resource/image/fishing/cast_bobber_hit.png`, `cast_bobber_miss.png` | — | plantillas del indicador |
| `agent/navigation/controller.py` | `relative_camera` | movimiento relativo de cámara con ratón (PC) |

### 1.2 Estrategia observable de `aim_and_cast_reticle`

1. Mantiene el botón izquierdo del ratón; la cámara se bloquea y los deltas del
   ratón desplazan el indicador de lanzamiento.
2. Gana sensibilidad inicial **3,2 cuentas de ratón por píxel** de retículo
   (1280×720). Se autocorrige con `0.55·anterior + 0.45·observado` cuando el
   movimiento enviado y el desplazamiento observado son suficientes; limita a
   `[0.35, 12.0]` y persiste entre lanzamientos.
3. Corrige con zonas de aproximación: >150 px usa 0.85 del error; 75–150 px,
   0.68; <75 px, 0.55. Los topes por eje bajan con la distancia.
4. Si el retículo está a ≤34 px del pez pero sigue discontinuo, hace una
   micro-exploración de 6 direcciones alrededor del ancla (radio ×1.35 para
   peces grandes). Si tras agotar la exploración no hay `solid`, cancela como
   `on_target_miss`.
5. Estima velocidad del pez con EMA (0.5/0.5), la limita a 220 px/s y aplica un
   adelanto de ~0.45 s, con tope de 42 px. Si no hay observación reciente,
   decae la velocidad.
6. Detecta saturación de alcance: si envía un movimiento grande y el retículo
   apenas se mueve durante 3 pasos, cancela `out_of_range`.
7. Al confirmar `hit` (anillo sólido) suelta inmediatamente. Antes puede hacer
   un único “centering nudge” de 14–78 px con rollback si pierde el sólido, y un
   “lead nudge” si el pez se mueve.
8. Para cancelar, arrastra el indicador a tierra (`red`) antes de soltar.
9. En modo estacionario, si no hay pez, barre el agua y vuelve a agua válida
   antes de soltar.

### 1.3 Qué es específico de PC y qué se puede trasladar

| Componente | PC | Traslado a Android |
| --- | --- | --- |
| Entrada | deltas de ratón | **No**: gesto táctil con saturación y zona activa |
| Ganancia 3,2 | cuentas de ratón | **No**: ganancia dedo→indicador, desconocida |
| Cámara bloqueada con LMB | sí | Sí conceptualmente, pero el botón táctil se comporta como stick |
| Adelanto del pez | sí | Sí, como política configurable |
| Micro-exploración | sí | Sí, acotada por presupuesto |
| Detección de saturación | sí | Sí, pero con umbral táctil |
| Cancelar en `red` | sí | Sí, si el estado `red` es observable |
| Clasificador 4 clases | sí | Sí, si el modelo se puede ejecutar localmente |
| Plantillas del indicador | sí | Sí, con revalidación de escala Android |

**Decisión:** se reutilizan las *ideas* (anillo + clasificador, zonas, adelanto,
micro-exploración, saturación, rollback), no las constantes de ratón ni el
código AGPL. La implementación de P14.1 es original y normalizada.

### 1.4 Localización vs clasificación

`ReticleClassifierAI` recibe un recorte y devuelve una etiqueta; no devuelve
coordenadas. `CastReticle` sí contiene `cx/cy`, pero se obtiene de la búsqueda
de plantilla/anillo, no del clasificador. P14.1 mantiene esa separación:
`ReticleClassifier` solo corrobora/veta el estado; la posición sale de
high-pass + plantilla + componentes + elipse.

## 2. MaaTouch

| Dato | Valor |
| --- | --- |
| Repositorio | `https://github.com/MaaAssistantArknights/MaaTouch` |
| Snapshot local | `a1e003ccef0fd039b9ae7263179e3de74ce654e4` (2024-03-08) |
| Licencia | **Apache-2.0** |
| Uso | referencia de protocolo/inyección; **no incorporado** |

- Implementa el protocolo minitouch: `d id x y pressure`, `m id x y pressure`,
  `u id`, `w ms`, teclas, reset/commit; hasta 10 punteros.
- Inyecta con `InputManager.injectInputEvent` por reflexión.
- No ofrece deadline absoluto, ACK de ejecución, cancelación preemptiva ni
  liberación garantizada en EOF. Por eso E04.1 no lo adoptó y P14.1 tampoco.
- Se aprovechó la lección: la temporización debe vivir en el dispositivo y el
  contacto debe tener un propietario único.

## 3. MaaFramework

| Dato | Valor |
| --- | --- |
| Snapshot local | `cb46cdb72ea81695e5c6961e19cca24456d043fd` (`v6.0.0-4`) |
| Licencia | **LGPL-3.0** |
| Uso | comparación de controladores ADB; **no incorporado** |

- Prioridad de entrada ADB: `EmulatorExtras > Maatouch > MinitouchAndAdbKey >
  AdbShell`.
- Captura por `screencap`/gzip/netcat/minicap; para un lazo de 8–12 fps sobre
  Tailscale es peor que el stream H.264 persistente de E01.
- No expone una trayectoria táctil local con deadline y ACK como la que P14.1
  necesita.
- Se adoptó la idea de separar controlador/dispositivo y de tener watchdogs;
  no se usó su API ni su pipeline.

## 4. ALAS (AzurLaneAutoScript)

| Dato | Valor |
| --- | --- |
| Snapshot local | `4c00b7dbd68a9be8c88679e5f6c2e370b4bb27b5` |
| Licencia | **GPL-3.0** |
| Uso | referencia de arquitectura; **no incorporado** |

- `Device` compone captura + control + app; benchmark de métodos y timers de
  bloqueo.
- Usa scrcpy/PyAV para stream continuo y “último frame”, igual que E01.
- Reintentos clasificados y `RequestHumanTakeover`; buenas ideas para el
  coordinador, no código.

## 5. scrcpy 5.0.1

| Dato | Valor |
| --- | --- |
| Proyecto | `https://github.com/Genymobile/scrcpy` |
| Versión fijada | `v5.0.1` |
| Licencia | **Apache-2.0** |
| Uso | captura/control existente de E01; no se reactiva como fallback autónomo |

- El protocolo de control inyecta eventos `ACTION_DOWN/MOVE/UP` con pointer id,
  posición y presión; el host debe enviar cada MOVE.
- Si el socket desaparece, scrcpy **no garantiza** un UP en el dispositivo; el
  servidor puede quedar con el contacto. Por eso P14.1 exige ejecución local.
- E01 ya fija las constantes del protocolo y no se modifican aquí.

## 6. Inyección Android

- `InputManagerGlobal.injectInputEvent(InputEvent, mode)` (SDK 34+) o
  `InputManager` por reflexión en versiones anteriores.
- `MotionEvent.obtain(downTime, eventTime, action, ...)` con
  `SOURCE_TOUCHSCREEN`.
- Requiere UID shell / `app_process`; una app normal no puede inyectar en otra.
- `SystemClock.uptimeMillis()` es la base local para deadlines y eventos.
- El helper E04.1 ya usa este camino; P14.1 solo añade la rama de trayectoria.

## 7. OpenCV, ORT Mobile y control visual

| Tecnología | Licencia | Decisión |
| --- | --- | --- |
| OpenCV (Python/Android) | Apache-2.0 | usada en el reconocedor y el replay; bucles `matchTemplate`, `findContours`, `fitEllipse`, `HoughLinesP`, máscaras |
| ONNX Runtime CPU/Mobile | MIT | usado en el VPS para `fish_det`/`reticle_cls`; Mobile sigue siendo candidato, no decisión |
| ORT XNNPACK/QNN | MIT / Qualcomm | no evaluados en hardware; no se elige |
| ncnn | BSD-3 (revisar) | alternativa si ORT no rinde; no incorporado |
| LiteRT | Apache-2.0 | alternativa; no incorporada |
| IBVS / servoing visual | — | se usa un control incremental P con ganancia adaptativa; no PID/MPC sin planta calibrada |
| Seguimiento de objetos pequeños | — | ROI local + filtro de identidad/edad; no se añade un tracker genérico |

No se declara rendimiento en la Galaxy Tab S9. Las medidas de P14.1 son del VPS
y de un anillo sintético.

## 8. Decisiones de reutilización y licencias

| Arte | Licencia | ¿Se copia? | Decisión |
| --- | --- | --- | --- |
| Código MaaPetit | AGPL-3.0 | No | reimplementación conceptual |
| `reticle_cls.onnx` | AGPL-3.0 (asset del proyecto) | No redistribuido | se referencia en local si existe |
| `cast_bobber_*.png` | AGPL-3.0 | No redistribuido | plantillas opcionales en local |
| `config/templates/reticle_ring.png` | proyecto | Sí (ya versionado) | plantilla base |
| MaaTouch | Apache-2.0 | No | referencia de protocolo |
| MaaFramework | LGPL-3.0 | No | referencia de controladores |
| ALAS | GPL-3.0 | No | referencia de arquitectura |
| scrcpy | Apache-2.0 | No | cliente existente de E01 |
| OpenCV / ORT / NumPy | Apache/MIT/BSD | vía dependencias | uso normal |

Si en el futuro se redistribuyen modelos o plantillas de MaaPetit junto con este
proyecto, debe revisarse la compatibilidad AGPL-3.0 antes de publicar. P14.1 no
lo hace: el repositorio solo contiene código original y la plantilla
`reticle_ring.png` ya existente.

## 9. Huecos de investigación

- No hay una secuencia real anotada de retículo sólido/discontinuo/rojo en
  Android; no se puede declarar precisión/recall.
- No se conoce la reacción exacta del juego a una trayectoria táctil.
- No se ha medido la latencia indicador→frame en la tablet.
- No se ha validado el clasificador con recortes Android actuales.
- No se ha elegido runtime móvil ni reparto híbrido definitivo.

Estos huecos se documentan; no se rellenan con constantes de PC.
