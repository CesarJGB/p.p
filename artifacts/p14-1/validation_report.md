# P12.1 + P14.1 — Informe de validación offline

**Veredicto:** PASS en el alcance offline. **No se utilizó la tablet, ADB,
scrcpy, Petit Planet ni inyección táctil real.** No se declara ningún
comportamiento físico del juego.

| Dato | Valor |
| --- | --- |
| SHA inicial obligatorio | `ed505efd08f231cd239da54606d0cb7c4528adb3` |
| Rama | `p14-1/apuntado-autonomo-anzuelo` |
| SHA de implementación | `3c5f2b374e3ff56cb5c7e603d4b17faa95f66b18` |
| SHA final de la rama | el commit de documentación que contiene este informe; se verifica con `git rev-parse p14-1/apuntado-autonomo-anzuelo` y contra el remoto |
| P12.1 F01/F02 | 17/17 |
| Regresión P12 | 28/28 |
| P14.1 | 27/27 |
| Actuador Android | 19/19 |
| Vectores | 5 JSON + imágenes + manifiesto |
| Tablet / juego | **no usados** |

La tabla de SHA se actualiza en el commit final; un commit no puede contener su
propio hash.

## 1. Correcciones P12.1

### F01 — asociación acción/respuesta

- `ActionTimeline` separa propuesta, envío, aceptación, inicio, finalización y
  respuesta.
- Solo se consume una observación si el gesto tiene final conocido y la
  **captura** es posterior a ese final.
- `decode_mono` no acredita captura. Se añadieron `capture_mono`,
  `capture_time_source`, `max_capture_to_decode_s` y `recv_mono` a
  `FrameIdentity`.
- Se rechazan cuadros anteriores, repetidos, fuera de orden, vencidos, de otra
  identidad/objetivo o posiblemente capturados durante el gesto.
- La ganancia solo se aprende de una respuesta acreditada.
- STOP/FAULT cancelan el timeline sin inventar un final.

### F02 — vigencia de `P14Handoff`

- `handoff()` recalcula visibilidad, centrado, estabilidad y alineación.
- `available_at()`/`consume()` reevalúan en el consumidor.
- STOP, FAULT, pérdida de objetivo, cambio de identidad/geometría/época y
  caducidad invalidan la evidencia habilitante.
- `alignment` solo contiene evidencia actual; `historical_alignment` es
  diagnóstico y no habilita P14.

Evidencia: [`p12_1_verify_report.json`](../p12/p12_1_verify_report.json),
[`docs/p12-1-integridad-orientacion.md`](../../docs/p12-1-integridad-orientacion.md).

## 2. Arquitectura P14.1

```
P11 PerceptionResult ─┐
P12 P14Handoff ───────┼─► AimCoordinator ─► AimController ─► AimDecision
ReticleRecognizer ────┘        │                 │
                               │                 └─► TouchTrajectory
                               └─ propiedad única del contacto
```

| Módulo | Responsabilidad |
| --- | --- |
| `src/petit/aiming/reticle.py` | high-pass + plantilla + componentes + elipse + clasificador + ROI local + abstención |
| `src/petit/aiming/relation.py` | error pez↔retículo, incertidumbre, políticas de punto |
| `src/petit/aiming/controller.py` | lazo cerrado, zona muerta, histéresis, límites, recuperación, ganancia |
| `src/petit/aiming/joystick.py` | contrato de joystick y trayectorias |
| `src/petit/aiming/coordinator.py` | coordinación P12/P14.1 y propiedad única |
| `src/petit/aiming/plant.py` | planta virtual (simulación, no juego) |
| `src/petit/aiming/types.py` | contratos y `AimHandoff` P14.2 |
| `src/petit/trajectory.py` | contrato portable DOWN/MOVE/UP |
| `src/petit/actuator.py` | `LocalAndroidTrajectoryActuator` (reusa E04.1) |
| `android/e04_touch/.../E04Touch.java` | protocolo v3 con trayectoria local |

## 3. Reconocimiento del retículo

- Indicador canónico: marca de aterrizaje del lanzamiento; estados
  `solid/miss/red`; no es el flotador, el anzuelo de picada, el HUD, la punta de
  caña ni el marcador de pies.
- Localización: high-pass de blancura, plantilla de arco multi-escala,
  componentes conectados + `fitEllipse`, verificación elíptica, rechazo de
  línea, supresión de HUD/personaje.
- Clasificación: geometría (cobertura, contraste, transiciones, rojo) y
  `reticle_cls.onnx` como corroboración/veto. El modelo no localiza.
- Seguimiento: ROI local, cambio de identidad borra el track, salto no
  justificado → `unknown`.
- Salida desconocida cuando no hay evidencia.

Resultados:

| Prueba | Resultado |
| --- | --- |
| Composiciones controladas sólido/discontinuo/rojo | 3/3, error ≤1,7 px |
| Negativos reales (30 cuadros sin retículo, con clasificador) | 0 detecciones |
| Identidad distinta | track nuevo, no continuidad |
| Cuadro vencido/sin tiempo | abstención |
| Caja del personaje | supresión |
| Adquisición (VPS, 1024×640) | 292 ms media, 311 ms p95 |
| Seguimiento ROI local | 64 ms media, 76 ms p95 |
| Controlador | ~47 µs |

No hay anotaciones reales de retículo suficientes para declarar
precisión/recall. Las composiciones controladas no son evidencia del juego.

## 4. Relación y controlador

- Relación solo con el mismo cuadro por defecto; desfase explícito y acotado si
  se habilita.
- Error, dirección, incertidumbre conjunta, calidad y vigencia.
- Políticas: centro, predicción, offset fijo, región más cercana.
- Zona muerta + histéresis; máximo de intentos/correcciones/tiempo; paso mínimo
  y máximo; ganancia adaptativa; no-progress, respuesta contraria, oscilación;
  pérdida/recuperación de objetivo y retículo; abstención; reorientación.
- La aceptación del actuador no es evidencia de movimiento; la ganancia solo se
  aprende de una observación posterior acreditada.

Escenarios de planta virtual:

| Escenario | Resultado |
| --- | --- |
| Lineal | `ALIGNED_ESTIMATED`, 4 correcciones, error 0 |
| Ganancia desconocida 0,45/0,20 | adapta y converge (error 0,0049) |
| No lineal | converge (error 0,0033) |
| Acoplamiento | converge (error 0,0005) |
| Retardo 180 ms | converge |
| Signo contrario | abstención `opposite_aim_response` |
| Sin efecto | abstención `no_progress` |
| Error grueso | `REORIENTATION_REQUEST` |
| Pérdida de retículo | recuperación y abstención |
| Pez en movimiento | converge o se abstiene |
| Duplicados | no se consumen |
| Cambio de geometría | reinicia identidad |
| Cambio de objetivo | presupuesto de sesión preservado |
| Cancelación | STOP limpia pendiente |
| Coordinación | un propietario; P12→P14.1 verificado |

## 5. Replay

### Controlado

Composición de un anillo sintético sobre un frame real, con planta virtual.
**No es evidencia del juego.**

- 14 cuadros, 4 correcciones, estado final `ALIGNED_ESTIMATED`.
- Error final 0,0022; error de localización máximo 1,62 px.
- Ganancia aprendida [0,2488, 0,2510]; 8 evidencias.
- Contact sheet y traza en [`replay/controlled/`](replay/controlled/).

### Registrado

Frames reales sin retículo:

- 0 detecciones.
- Estado final `RETICLE_RECOVERY`; no se fabrica alineación.
- Evidencia en [`replay/recorded/`](replay/recorded/).

## 6. Actuador Android

- Protocolo v3: `READY` ampliado, `TRAJECTORY`, `MOVE`, `ACCEPTED`, `DOWN`,
  `UP`, `CANCEL`, `STOP`, `PING/PONG`, `BYE`.
- `PULSE` v2 intacto.
- Temporización local de MOVE/UP; deadline absoluto; watchdog; EOF/STOP/CANCEL;
  propietario único; geometría/puntos/duración; no declarar liberado si UP
  falla; no iniciar con contacto desconocido.
- Compilado offline con JDK 17 + `d8`; jar en
  [`../e04/build/e04touch.jar`](../e04/build/e04touch.jar).
- Verificación: [`actuator/p14_1_actuator_report.json`](actuator/p14_1_actuator_report.json)
  — 19/19.
- Ejecución física: **deshabilitada**. Ningún evento llegó a un dispositivo.

## 7. Coordinación y contrato P14.2

`AimCoordinator` garantiza un solo propietario del contacto. P14.1 no actúa en
picada, recobrado, lanzamiento activo, transición, bloqueo o estado
desconocido. Si P14.1 pide reorientación, devuelve el control a P12.

`AimHandoff` entrega a P14.2:

- pez detectado/seguido/visible;
- retículo detectado/seguido/estado;
- error residual, alineación estimada, estabilidad, incertidumbre;
- alcance desconocido (potencial/acreditado en `False`);
- estado del actuador/contacto y vigencia de la evidencia;
- `launch_readiness`;
- `physical_launch_authorized=False` siempre.

Una alineación visual no es un lanzamiento válido. P14.2 no se implementó.

## 8. Tecnologías externas estudiadas

- **MaaPetit** (`46f9914`, AGPL-3.0): `aim_and_cast_reticle`,
  `detect_cast_reticle`, `ReticleClassifier`, plantillas, ganancia 3,2 de ratón,
  zonas, adelanto, micro-exploración, saturación, rollback y cancelación en
  `red`. Se reutilizaron ideas, no código ni constantes de ratón.
- **MaaTouch** (`a1e003c`, Apache-2.0): protocolo minitouch; no tiene deadline,
  ACK ni liberación en EOF; no incorporado.
- **MaaFramework** (`cb46cdb`, LGPL-3.0): controladores ADB; no apto para el
  lazo local; no incorporado.
- **ALAS** (`4c00b7d`, GPL-3.0): abstracción de dispositivo, benchmark,
  reintentos; ideas, no código.
- **scrcpy 5.0.1** (Apache-2.0): control touch remoto sin garantía de UP local;
  no se usa como fallback autónomo.
- **OpenCV** (Apache-2.0), **ONNX Runtime** (MIT), **ncnn/LiteRT** (alternativas)
  y **control visual IBVS/P incremental**: ver
  [`docs/p14-1-investigacion-externa.md`](../../docs/p14-1-investigacion-externa.md).

## 9. Parámetros pendientes de calibración

- Tamaño/forma/color real del indicador por mapa, hora y resolución.
- Umbrales de anillo/contraste/cobertura y peso del clasificador.
- Ganancia dedo→indicador por eje, saturación, zona activa y radio útil.
- Latencia indicador→frame y captura→decode.
- Política de punto objetivo (centro/cabeza/región/adelanto).
- Zona muerta, histéresis, máximo de correcciones y tiempo.
- Semántica exacta de `solid` y su relación con un lanzamiento válido.
- Alcance y validez de aterrizaje.

No se bloquea la entrega por estos valores: el controlador se abstiene y no
autoriza lanzamiento físico.

## 10. Portabilidad Android

- Contratos y vectores listos; actuador local compilado.
- Runtime móvil **no decidido**; no se declara rendimiento en la Galaxy Tab S9.
- Reparto híbrido propuesto, no implementado.
- Detalle: [`docs/p14-1-portabilidad-android.md`](../../docs/p14-1-portabilidad-android.md).

## 11. Reproducir

```bash
PYTHONPATH=src .venv/bin/python scripts/p12_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p12_verify.py
PYTHONPATH=src .venv/bin/python scripts/p14_1_verify.py
PYTHONPATH=src .venv/bin/python scripts/p14_1_replay.py --mode both
PYTHONPATH=src .venv/bin/python scripts/p14_1_vectors.py
PYTHONPATH=src .venv/bin/python scripts/p14_1_actuator_verify.py
JAVA_HOME=~/tools/e04-sdk/jdk ANDROID_HOME=~/tools/e04-sdk \
  bash scripts/e04_build_android.sh
```

## 12. Confirmación de política offline

No se conectó la Galaxy Tab S9, no se ejecutó ADB contra el dispositivo, no se
abrió scrcpy real, no se inyectaron eventos táctiles reales, no se ejecutó Petit
Planet, no se generaron capturas nuevas del juego y no se instaló ni modificó
nada en la tablet. Los frames usados son recursos existentes; los pesos ONNX se
usan localmente y no se redistribuyen.
