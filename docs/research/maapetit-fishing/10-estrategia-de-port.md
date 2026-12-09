# Estrategia incremental

No cambiar automáticamente el plan E00–E03. E03 está en curso y no se observó rama remota. Las siguientes etapas se nombran por capacidad (propuesta, no IDs de fases existentes confirmadas).

| Orden / fase candidata | Origen / dependencia | Adaptación / beneficio | Validación mínima y riesgo |
|---|---|---|---|
| 0 E03 al cierre | run_reel_loop; E01/E02 | Mantener captura/identidad/diagnóstico; comparar RoundLineLock y ignore_segments; separar A/B como hipótesis | Replay de captura real, falso rojo, falta de cuadros; una captura no prueba robustez. |
| 1 percepción costera offline | CoastalSegmenterAI, extend_ocean_with_surf, FishDetectorAI | Mismo ORT, dos máscaras, filtros de agua/muelle/HUD, avatar real | Clips día/noche, playa/muelle, interior. No acciones físicas. Hash y perfiles de geometría. |
| 2 planner puro | plan_coastal_contour_2d | Port matemático sin dependencia de Maa; salida bearing/preview/clearance/confianza | Fixtures de recta, curva, bahía, península, muelle, costa perdida. Evaluar sentido y margen. |
| 3 patrulla sin pesca | contour_2d_steer_step y movimiento | Adaptador táctil; caminar sin sprint, cámara top-down, control con realimentación | Tablet tras coordinación E03: recta, curva, parada; distancia útil al agua, no ir a ciegas. |
| 4 integración objetivo | detect_fish_shadows, _verify_fish_multi_angle | Parar, confirmar, objetivo reanclado tras giro; acoplar captura estable de E03 | Varios ciclos caminar→pez→captura→retorno; evitar falsos objetivos y loops. |
| 5 obstáculos | analyze_pier_obstacle, ORB/MAD, guarded walk, turnaround | Detección de muelle/atasco, desvíos cortos, presupuesto de recuperación | Probar ambos lados, roca, pérdida de costa; detener seguro. Atlas 3-DOF solo si fallback insuficiente. |
| 6 recuperación por mapa | map_return.py, beacon_nav.py | Adaptar M a UI móvil, flecha/OCR español, navegación acotada | Inicio lejos de costa y recuperación después de desvío; limpiar marcador. |
| 7 autonomía larga | FoodVision, stop policy, popups, stats | Comer con HUD idle, límites, resultado robusto, logs | Ensayo acotado con fallos de energía/inventario/popup/ausencia de peces; no prometer duración ilimitada. |

Punto clave: fases 1 y 2 se pueden investigar offline en rama propia sin interferir con E03; ejecución física secuencial. Congelar contratos de frame/acción, adaptar actuadores por separado. No instalar MaaFramework para portar un algoritmo de NumPy/OpenCV. No incorporar sprint, atlas o mapa antes de tener patrulla local estable. Evidencia upstream: código de referencia y reportes históricos, no benchmarks nuevos.

Criterios de aceptación por módulo: entrada válida identificada; salida explicable con métricas; cancelación segura; evidencia mínima con cuadros reales; si no se cumple, registrar unknown y no emitir acción. Para completar investigación: inspeccionar grafo ONNX y hashes, leer ramas restantes de aim/vision y pipeline, contrastar issues/PRs con diffs, verificar E03 publicado y calibrar comportamiento A/B en tablet cuando el propietario lo autorice.
