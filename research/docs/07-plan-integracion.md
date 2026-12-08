# 07 — Plan de integración por fases

Ordenado por **impacto real**, **dependencias** y **dificultad**. Cada fase es
pequeña, independiente y tiene un criterio de aceptación verificable. No se
propone implementar nada en esta fase de investigación.

---

## Fase 0 — Instrumentación y línea base (0,5–1 día)

**Objetivo:** saber exactamente qué falla antes de cambiar código.

- Grabar 5–10 lanzamientos manuales con el modo diagnóstico actual (JSONL +
  frames de evento + ring buffer).
- Anotar manualmente por intento: hora de lanzamiento, picadura, entrada en
  rojo, salida de rojo, resultado, causa de fallo.
- Medir: intervalos de frames, edad de frame en la decisión de rojo, latencia
  toque→cambio visual, fps, eventos rojos.
- Revisar los frames de la vista lateral y del gauge; identificar la señal de
  “minijuego” y la de “captura/escape”.

**Entregable:** `artifacts/fishing/baseline_<fecha>/` + tabla de fallos.
**Aceptación:** 5 intentos etiquetados; causa de cada rotura identificada.
**Dependencias:** ninguna. **Riesgo:** bajo.

> Esta fase no requiere tocar la tablet más de lo que ya hace el agente de pesca;
> se puede hacer con las capturas existentes y una sesión corta coordinada.

---

## Fase 1 (P01.5) — Recobrado fiable (2–4 días)

**Objetivo:** capturar al menos un pez real sin intervención tras el lanzamiento,
sin romper la línea por timing.

1. **Timing device-side**
   - Implementar `MaaTouchDevice` (upstream Apache-2.0) o un daemon compatible
     con `w ms`.
   - `hold/pulse` en un solo batch: `d → w hold → u → c`; release
     `u → w release → d → c`.
   - Fallback a scrcpy si MaaTouch no arranca.
2. **Línea roja**
   - Portar `RoundLineLock`, `ignore_segments`, pico local y ROI ampliada
     (0.04,0.06,0.92,0.80).
   - Excluir gauge/HUD de la ROI.
   - Soportar líneas cortas (<130 px).
3. **Estado del minijuego**
   - Detector de vista lateral/gauge (plantilla/color).
   - Prioridad: diálogo/toast > vista lateral > HUD idle.
   - No terminar el recobrado por un panel crema transitorio.
4. **Resultado**
   - Toast de captura/escape y diálogo; guardar frames.
   - No declarar captura sin evidencia positiva.
   - Retractar/volver a idle de forma segura.
5. **Heartbeat adaptativo**
   - Solo con frames viejos o rojo incierto; guarda anti-recast antes de
     re-pulsar; máximo hold 0.45 s.

**Entregable:** `scripts/fish_semiauto.py` estable + run con captura.
**Aceptación:**
- ≥1 captura real con evidencia (toast/diálogo/HUD).
- 0 roturas por timing en 5 intentos.
- 0 recasts accidentales.
- Retorno a `IDLE` seguro en todos los intentos.
**Dependencias:** Fase 0. **Esfuerzo:** M. **Riesgo:** MaaTouch/Android 16;
mitigación fallback scrcpy.

---

## Fase 2 (P02) — Apuntado y lanzamiento autónomo (4–6 días)

**Objetivo:** lanzar cerca de un pez sin intervención manual.

1. Integrar `fish_det.onnx` + `coastal_seg.onnx` en el estado de pesca.
2. Seleccionar pez (normal/dorado) y comprobar distancia/agua.
3. Rotar la cámara con servo proporcional hasta el punto de reposo del
   indicador; no arrastrar el retículo más allá de la saturación.
4. Usar `reticle_cls.onnx`/plantillas para confirmar `solid`; cancelar en `red`.
5. Confirmar flotador cerca del pez; si no, retractar y reintentar.
6. Medir distancia flotador-pez y tasa de picadura.

**Entregable:** `scripts/fish_auto.py` (o modo `--auto-aim`).
**Aceptación:** 10 lanzamientos, ≥7 con flotador a <80 px del pez, ≥3 picaduras.
**Dependencias:** Fase 1. **Esfuerzo:** L. **Riesgo:** saturación del dedo;
validar en tablet.

---

## Fase 3 (P03) — Patrulla costera (5–8 días)

**Objetivo:** recorrer la costa, detectar peces, parar, pescar y continuar.

1. Segmentación océano/tierra (modelo) y lado del océano.
2. *Pure pursuit* sobre la línea de costa; control de cámara/joystick.
3. Detección de peces y parada; integración con Fase 2.
4. Detección de bloqueo (piedra, muelle, final de playa):
   - medir movimiento de la escena,
   - sidestep/ turnaround,
   - evitar mar.
5. Comida: si hambre 0, comer antes de seguir.
6. Límites: tiempo, capturas, bolsa llena.

**Entregable:** `scripts/patrol.py`.
**Aceptación:** 10 min de patrulla sin intervención, ≥3 picaduras, 0 atascos
irrecuperables.
**Dependencias:** Fases 1–2. **Esfuerzo:** L. **Riesgo:** navegación Android;
mucho que calibrar.

---

## Fase 4 (P04) — Comida e inventario (3–5 días)

**Objetivo:** no quedarse sin energía y detectar bolsa llena.

1. Portar `FoodVision` (HUD `[Z]`, hambre 0, slot configurado/vacío) a 1024×640.
2. `perform_safe_eat`: no comer durante picada; cancelar diálogo de saciedad.
3. OCR español para “sin fuerza”, “bolsa llena”, nombre de pez.
4. Contador de inventario y parada segura.

**Entregable:** módulo `food.py` + integración.
**Aceptación:** 10 comidas sin atascos; detecta bolsa llena; no come en picada.
**Dependencias:** Fase 1 (para el estado de pesca). **Esfuerzo:** M.
**Riesgo:** OCR español/ROIs móviles.

---

## Fase 5 (P05) — Scheduler, recuperación y 24/7 (4–6 días)

**Objetivo:** ejecución prolongada sin intervención.

1. Page graph + `ui_goto/ui_ensure` (modelo ALAS).
2. Popup handlers: mapa, llamada, amistad, anuncio, nueva captura.
3. Stuck detection: timers + historial de estados/acciones.
4. Reconnect: scrcpy con backoff; 3 fallos → human takeover.
5. Error bundle: últimas N capturas + log + metadatos.
6. Scheduler: next_run, failure budget, espera segura, liberar scrcpy.

**Entregable:** `engine/` + `run_forever.py`.
**Aceptación:** 2 h de ejecución con tareas periódicas, sin fugas de memoria,
errores recuperables.
**Dependencias:** Fases 1–4. **Esfuerzo:** L. **Riesgo:** complejidad; empezar
con 3–4 tareas.

---

## Fase 6 (P06, opcional) — Spike MaaFramework híbrido (3–4 días)

**Objetivo:** evaluar si MaaFramework acelera la madurez del motor.

1. `ScrcpyCustomController` (Python) envolviendo `ScrcpyClient`.
2. Pipeline mínimo: abrir menú → equipar caña → ir a la costa.
3. Medir: startup, latencia, CPU/mem, estabilidad, facilidad de autoría.
4. Comparar con `PetitEngine`.

**Entregable:** informe + prototipo desechable.
**Aceptación:** decisión go/no-go documentada.
**Dependencias:** Fase 1 estable. **Esfuerzo:** M. **Riesgo:** ABI LGPL,
captura custom.

---

## Fase 7 (P07) — Endurecimiento y multi-resolución (continuo)

- Probar 1600×1000 y 1024×640; ROIs fraccionarias/plantillas escaladas.
- Feature matching para iconos que cambian de tamaño.
- Tests offline con frames grabados.
- Métricas y alertas.
- Documentar licencias y dependencias.

---

## Métricas/KPIs

| Métrica | Objetivo P01.5 | Objetivo P03 |
|---|---|---|
| Tasa de picadura por lanzamiento | ≥50% | ≥70% |
| Capturas por hora | ≥1 | ≥5 |
| Roturas por timing | 0 en 5 intentos | <5% |
| Falsos idle | 0 | 0 |
| Recasts accidentales | 0 | 0 |
| Tiempo hasta captura | <30 s | <25 s |
| CPU del bucle | <1 core | <1,5 core |
| Memoria | <500 MB | <800 MB |
| Recuperación de popup | — | >95% |
| Duración sin intervención | 1 sesión | 2 h |

---

## Orden recomendado y dependencias

```
F0 ──> F1 (P01.5) ──> F2 (P02) ──> F3 (P03) ──> F5 (P05)
                         └──> F4 (P04) ──┘
F1 ──> F6 (spike MaaFramework, opcional)
```

- **F1 primero**: sin captura real repetible, todo lo demás es prematuro.
- **F2 después**: sin apuntado, la tasa de picaduras es baja.
- **F3/F4** pueden solaparse si hay dos personas/agentes.
- **F5** al final: el scheduler necesita que las tareas sean estables.

---

## Qué no hacer todavía

- No reescribir la captura scrcpy.
- No adoptar MaaFramework completo antes del spike.
- No implementar patrulla antes de que P01.5 sea estable.
- No añadir OCR/ML generativo al bucle de tiempo real.
- No copiar código AGPL/GPL.
- No hacer pruebas masivas en la tablet; una sesión corta por fase.

---

## Próximas 3 acciones concretas

1. **F0**: ejecutar una sesión de 5 lanzamientos con el diagnóstico actual y
   etiquetar los fallos (coordinado con el agente de pesca; sin tocar la tablet
   desde esta investigación).
2. **F1**: implementar `MaaTouchDevice` con `hold/pulse` device-side y probar
   offline con un `FakeClient`; después, una prueba real de 3 lanzamientos.
3. **F1**: portar `RoundLineLock`/`ignore_segments` y el detector de vista
   lateral; medir falsos positivos/negativos sobre los frames de F0.