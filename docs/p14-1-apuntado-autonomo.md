# P14.1 — Apuntado fino autónomo del anzuelo

**Estado:** PASS offline. **No se utilizó la tablet, ADB, scrcpy, el juego ni
inyección táctil real.** El reconocimiento del retículo se validó con
composiciones controladas y con negativos reales; no hay anotaciones de
retículos reales suficientes para declarar precisión/recall.

| Dato | Valor |
| --- | --- |
| SHA inicial | `ed505efd08f231cd239da54606d0cb7c4528adb3` |
| SHA de implementación | `3c5f2b374e3ff56cb5c7e603d4b17faa95f66b18` |
| Rama | `p14-1/apuntado-autonomo-anzuelo` |
| Verificador | [`scripts/p14_1_verify.py`](../scripts/p14_1_verify.py) |
| Replay | [`scripts/p14_1_replay.py`](../scripts/p14_1_replay.py) |
| Vectores | [`artifacts/p14-1/vectors/`](../artifacts/p14-1/vectors/) |
| Tablet / juego | **no usados** |

## 1. Qué se auditó y qué representa cada indicador

La auditoría cruzó el código y los recursos existentes con las capturas de
`manual1/2`, `aim1/2`, `cast2/3`, `bite1` y `live_auto_03`.

| Indicador | Qué es | Evidencia | Uso en P14.1 |
| --- | --- | --- | --- |
| **Indicador de lanzamiento** (`CastReticle`) | Marca mundial del punto de caída; anillo blanco sólido/discontinuo, o rojo sobre tierra | `reticle_cls.onnx` (none/miss/solid/red), plantillas `cast_bobber_hit/miss.png`, `config/templates/reticle_ring.png`, `coastal_vision.detect_cast_reticle` | **Retículo de apuntado** de P14.1 |
| **Flotador/bobber tras el lanzamiento** | Objeto físico en el agua; no es el punto de caída | `android_vision.detect_bobber`, capturas `after_aim2.png` | Excluido; puede confundirse |
| **Anzuelo/picada** | Icono dorado de picada | `bite_icon.png` | Excluido; pertenece a P13/E05 |
| **Centro del pez** | Centro del bbox/segmentation del pez | P11 `AimTarget.position_norm` | Punto de aproximación **configurable**, no verdad física |
| **Punto útil de aproximación** | Centro, predicción, offset o punto de región | MaaPetit usa centro + adelanto; P14.1 lo hace política | Configurable; pendiente de calibrar |
| **Zona de lanzamiento / alcance** | Región donde el juego permite lanzar | No modelada; MaaPetit detecta saturación del ratón y `red` | `reach_unknown`; no se declara alcance |
| **Anillo de carga del botón** | Arco circular alrededor del botón de acción | `cast3/f_004.jpg` | Excluido por geometría/HUD |
| **Mira de pies / marcador amarillo** | Indicador de posición del jugador | capturas `manual*` | Excluido por la caja del personaje |
| **HUD/texto/iconos** | Texto de misión, iconos superiores, botones | capturas reales | Máscaras de exclusión |
| **Reflejos/olas** | Arcos blancos del agua | negativos reales | Rechazados por anillo + clasificador |

### 1.1 Acreditado vs hipótesis

**Acreditado por evidencia existente**

- `reticle_cls.onnx` clasifica un recorte en `none/miss/solid/red`; **no
  localiza**. Su salida no contiene coordenadas.
- `ReticleFinder` localiza una plantilla de arco; por sí sola produce falsos
  positivos (p. ej. punta de caña, pelo, olas).
- `cast_bobber_hit/miss.png` se usaron en el port anterior con coincidencias
  0,57–0,87 sobre el indicador; las plantillas son de MaaPetit y no se
  redistribuyen.
- El indicador puede ser sólido, discontinuo o rojo; el rojo significa punto
  inválido/tierra según la semántica de MaaPetit.
- En Android el dedo mueve el indicador pero se satura (~0,2 px/px en X en las
  medidas previas); el movimiento horizontal grande requiere rotar la cámara.

**Hipótesis / pendiente de calibración**

- Tamaño, color y forma exactos del indicador en cada mapa, hora y resolución.
- Correspondencia exacta entre `solid` y “pez real” en la versión actual.
- Punto óptimo de aproximación (centro, cabeza, región, adelanto).
- Ganancia dedo→indicador, saturación, latencia y zona activa.
- Alcance de lanzamiento y validez física.

## 2. Arquitectura implementada

```
P11 PerceptionResult ─┐
P12 P14Handoff ───────┼─► AimCoordinator ─► AimController ─► AimDecision
ReticleObservation ───┘        │                 │
                               │                 └─► TouchTrajectory (declarativa)
                               └─ propiedad única del contacto
ReticleRecognizer ─────────────┘
```

| Módulo | Responsabilidad |
| --- | --- |
| [`aiming/types.py`](../src/petit/aiming/types.py) | `ReticleObservation`, `AimRelation`, `AimCorrection`, `AimDecision`, `AimHandoff` (P14.2), estados |
| [`aiming/reticle.py`](../src/petit/aiming/reticle.py) | Localización + clasificación + seguimiento + abstención |
| [`aiming/relation.py`](../src/petit/aiming/relation.py) | Error pez↔retículo, incertidumbre conjunta, políticas de punto |
| [`aiming/controller.py`](../src/petit/aiming/controller.py) | Lazo cerrado, zona muerta, histéresis, límites, presupuestos, recuperación |
| [`aiming/joystick.py`](../src/petit/aiming/joystick.py) | Contrato de joystick y construcción de trayectorias |
| [`aiming/coordinator.py`](../src/petit/aiming/coordinator.py) | Coordinación P12/P14.1 y propiedad única |
| [`aiming/plant.py`](../src/petit/aiming/plant.py) | Planta virtual para validación; **no** es el juego |
| [`trajectory.py`](../src/petit/trajectory.py) | Contrato portable DOWN/MOVE/UP |

## 3. Reconocimiento canónico del retículo

### 3.1 Entradas y salidas

Entrada: frame BGR + `FrameIdentity`. Salida: `ReticleObservation` con
`detected`, `state`, `position_norm`, `bbox_norm`, `confidence`,
`uncertainty_norm`, `observation_mono`, `valid_until_mono`, identidad de cuadro,
`track_id`, `tracked`, procedencia y motivos de rechazo.

`state=unknown`/`detected=False` es una salida de primera clase. El reconocedor
no devuelve una posición inferida solo de una etiqueta del clasificador.

### 3.2 Evidencias combinadas

1. **Máscara HUD**: texto de misión, iconos superiores, columna de acción y
   franja inferior.
2. **Supresión del personaje**: caja normalizada provisional.
3. **High-pass de blancura** (`V - 0.45·S` menos su blur) para resaltar el anillo
   sobre agua.
4. **Plantilla de arco** multi-escala (`config/templates/reticle_ring.png`).
5. **Componentes conectados + `fitEllipse`** para centros estructurales;
   cierres morfológicos para anillos discontinuos.
6. **Verificación elíptica**: cobertura angular, contraste frente a interior y
   exterior, transiciones (sólido vs discontinuo), fracción blanca/roja.
7. **Rechazo de línea**: una caña/línea que atraviesa el centro se rechaza; es
   un falso positivo observado (punta de caña en `live_auto_03`).
8. **Clasificador ONNX existente** (`reticle_cls.onnx`) como corroboración/veto;
   nunca como localizador. Si el modelo no está presente, se degrada a
   geometría y se documenta.

### 3.3 Seguimiento y abstención

- ROI local alrededor de la última posición: la adquisición inicial es más
  costosa, el seguimiento baja a decenas de ms.
- Identidad distinta → se borra el track.
- Salto temporal grande sin evidencia fuerte → `unknown`.
- Cuadro sin tiempo acreditado → `unknown`.
- Sin candidato / estado ambiguo / puntuación baja → `unknown` con motivo.

### 3.4 Resultados medidos (VPS, 1024×640; **no** tablet)

| Medición | Valor |
| --- | --- |
| Adquisición inicial, sin clasificador | 292 ms media, 311 ms p95 |
| Seguimiento con ROI local, sin clasificador | 64 ms media, 76 ms p95 |
| Adquisición con clasificador | 296 ms media |
| Controlador | ~47 µs por decisión |
| Negativos reales (30 cuadros sin retículo, con clasificador) | 0 detecciones |
| Localización en composiciones controladas | error ≤ 1,7 px |

Estas cifras son de CPU del VPS con anillo sintético. No son rendimiento de la
Galaxy Tab S9 ni recall real.

## 4. Relación pez↔retículo

`compute_relation` exige el **mismo cuadro** por defecto. Solo si el integrador
habilita `require_same_frame=False` y aporta un `max_frame_skew_s` positivo se
admite un desfase acotado; el motivo y la incertidumbre se registran. Rechaza:

- retículo no detectado/estado desconocido;
- objetivo no seleccionado/confirmado;
- identidad/sesión/geometría/época distintas;
- cuadros distintos sin autorización;
- relación vencida o del futuro;
- confianza insuficiente.

Salidas: posición observada del pez, punto objetivo, posición del retículo,
error horizontal/vertical, magnitud, dirección de corrección, incertidumbre
conjunta, calidad de alineación, `within_deadband`, `reticle_inside_target_region`
y vigencia.

Políticas de punto objetivo (todas provisionales):

| Política | Punto |
| --- | --- |
| `bbox_center` | centro observado del pez (base de MaaPetit) |
| `predicted_center` | predicción P11, opcionalmente escalada a `lead_time_s` |
| `fixed_offset` | centro + offset configurado |
| `region_nearest` | punto de la región del pez más cercano al retículo |

No se presupone que el centro sea el punto físico óptimo.

## 5. Controlador de lazo cerrado

Estados: `WAITING_ORIENTATION`, `TARGET_ACQUISITION`, `RETICLE_SEARCH`,
`ERROR_EVALUATION`, `CORRECTION_READY`, `ACTION_PENDING`,
`AWAITING_OBSERVATION`, `REEVALUATION`, `TARGET_RECOVERY`,
`RETICLE_RECOVERY`, `REORIENTATION_REQUEST`, `ALIGNED_ESTIMATED`,
`ABSTAINED`, `STOPPED`, `FAULT`.

Ciclo:

1. adquirir pez válido;
2. confirmar handoff P12 vigente;
3. localizar retículo;
4. calcular relación/error;
5. proponer corrección acotada;
6. esperar finalización del gesto;
7. esperar observación posterior acreditada;
8. reevaluar;
9. ajustar;
10. confirmar alineación o abstenerse.

Implementa:

- zona muerta y banda de salida con histéresis;
- máximo de intentos, correcciones y tiempo;
- paso mínimo/máximo por eje y vector;
- ganancia firmada adaptativa ligera (sin PID/MPC);
- presupuesto de sesión que no se reinicia al cambiar de objetivo;
- detección de ausencia de progreso, respuesta contraria y oscilación;
- pérdida/recuperación de objetivo y retículo;
- abstención ante incertidumbre;
- solicitud de reorientación cuando el error es grueso o el indicador se satura;
- `ALIGNED_ESTIMATED` solo tras observaciones frescas consecutivas.

La ganancia solo se aprende de una observación **posterior al gesto y
acreditada**; la aceptación del backend no enseña nada.

### 5.1 Joystick y trayectoria

[`aiming/joystick.py`](../src/petit/aiming/joystick.py) distingue:

| Modo | Origen/radio provisional | Efecto esperado |
| --- | --- | --- |
| `camera_drag` | zona central | rotar cámara (P12) |
| `character_move` | joystick izquierdo | mover personaje |
| `aim_indicator_drag` | botón de acción (0,874, 0,766) | desplazar el indicador de lanzamiento |
| `stationary` | botón de acción | contacto sin desplazamiento |

Una trayectoria contiene puntos normalizados, duración, deadline, identidad,
propietario y fase. Se valida contra geometría, zona activa, número de puntos,
duración, longitud y deadline. **Generar un gesto no demuestra que el juego
responda**: la respuesta solo se acredita con una observación posterior.

## 6. Coordinación P11/P12/P14.1

`AimCoordinator` mantiene un único propietario del contacto:

- `ORIENTATION` mientras P12 adquiere/orienta;
- transferencia a `AIM` solo si el handoff está vigente, el estado es `aiming` y
  no hay gesto de P12 en vuelo;
- P14.1 conserva la propiedad mientras su gesto está pendiente;
- si P14.1 pide reorientación, libera el contacto y devuelve el control a P12;
- si pierde objetivo/retículo o el estado no es aimable, se abstiene;
- nunca hay dos propuestas táctiles simultáneas.

Estados bloqueados: picada, recobrado, lanzamiento activo, transición, bloqueo
y desconocido. El estado `aiming` debe ser declarado por el integrador; P14.1 no
lo infiere.

## 7. Contrato entregado a P14.2

`AimController.handoff()` devuelve `AimHandoff` con:

- pez detectado / seguido / visible;
- retículo detectado / seguido / estado;
- error residual y magnitud;
- alineación estimada, estabilidad e incertidumbre;
- alcance desconocido / potencial / acreditado (hoy: desconocido, `False`,
  `False`);
- estado del actuador y del contacto;
- vigencia de la evidencia y edad;
- `launch_readiness` (`NOT_READY`, `VISUAL_ALIGNED_ESTIMATED`,
  `SOLID_LOCK_ESTIMATED`, `CALIBRATION_PENDING`);
- `physical_launch_authorized=False` siempre.

Una alineación visual **no** equivale a lanzamiento válido. P14.2 es quien debe
implementar la liberación, el lanzamiento y la confirmación de aterrizaje.

## 8. Resultados offline

| Comprobación | Resultado |
| --- | --- |
| P14.1 semántica | 27/27 |
| Planta lineal | converge, 4 correcciones |
| Ganancia desconocida 0,45/0,20 | adapta y converge |
| No lineal / acoplamiento / retardo | converge dentro del presupuesto |
| Signo contrario | se abstiene (`opposite_aim_response`) |
| Sin efecto | se abstiene (`no_progress`) |
| Error grueso | solicita reorientación |
| Pérdida de retículo | recuperación y abstención |
| Pez en movimiento | converge o se abstiene |
| Cuadros duplicados | no se consumen |
| Cambio de geometría | reinicia identidad |
| Cancelación durante trayectoria | STOP limpia el pendiente |
| Coordinación | un solo propietario; transición P12→P14.1 verificada |
| P14.2 | visual solamente; lanzamiento físico no autorizado |

Replay controlado: 14 cuadros, 4 correcciones, estado final
`ALIGNED_ESTIMATED`, error 0,0022, error de localización ≤1,7 px. Replay
`recorded`: 0 detecciones, recuperación/abstención sin alineación fabricada.

## 9. Parámetros pendientes de calibración física

- tamaño/forma/color del indicador por mapa y hora;
- umbrales de cobertura/contraste del anillo;
- ganancia dedo→indicador por eje y saturación;
- zona activa y radio útil del botón;
- latencia indicador→frame y captura→decode;
- política de punto objetivo (centro vs cabeza/región/adelanto);
- zona muerta, histéresis y máximo de correcciones;
- semántica exacta de `solid` y su relación con un lanzamiento válido;
- alcance y validez de aterrizaje.

No se bloquea P14.1 por estos valores: el controlador se abstiene cuando no hay
evidencia y no declara lanzamiento físico.

## 10. Reproducir

```bash
PYTHONPATH=src .venv/bin/python scripts/p14_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p14_1_replay.py --mode both
PYTHONPATH=src .venv/bin/python scripts/p14_1_vectors.py
PYTHONPATH=src .venv/bin/python scripts/p14_1_actuator_verify.py
```

El clasificador se carga desde `research/MaaPetit/resource/model/coastal/` si
existe; no se redistribuye. Sin él, el reconocedor funciona con geometría y
puede aceptar un falso positivo de punta de caña (documentado).
