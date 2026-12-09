# Historial y lecciones

Consulta a commits de agent/action/coastal_fishing.py, primera página de issues state=all y releases. main consultado coincide con SHA de referencia; no se observó otra rama de origen. No se hizo revisión exhaustiva de diffs, comentarios y paginación. Traducción/resumen de títulos y mensajes, no validación de resultados físicos.

| Evidencia | Aprendizaje |
|---|---|
| [fae9e70](https://github.com/architect9331/MaaPetit/commit/fae9e702698810478c4b7a07a4808f6cf7692f63), [092233e](https://github.com/architect9331/MaaPetit/commit/092233ee425235a06050b2b536becffcc2abb346), 8 dic 2026 | Evitar consumir prematuramente saltos de VO en muelle, reprobar pose cerca; complementar pose 3-DOF con BEV VO y limitar extrapolación por latencia. |
| [457dbfa](https://github.com/architect9331/MaaPetit/commit/457dbfa7035f17ded38e5114ca66f1ddd162f603) | Progreso por pose evita falso atasco en arena lisa. |
| [c2d2d9c](https://github.com/architect9331/MaaPetit/commit/c2d2d9cdf74e141e7469d0fb0c180d4118a6f960), [b414e5a](https://github.com/architect9331/MaaPetit/commit/b414e5a47563da103beba4b381c9c6f63dcd6645) | Añadir keyframes nocturnos, ampliar atlas en varias luces, mejorar fallback y pitch. |
| [d222ea0](https://github.com/architect9331/MaaPetit/commit/d222ea0d6a2d4c08db0cca2f59820bea85b47ac6), [be63292](https://github.com/architect9331/MaaPetit/commit/be632922e79842202f5bf1786fd46c872931f487) | Escaneo 360 debe compensar DPI; restaurar pasos exactos y elevar horizonte progresivamente. |
| [PR 100](https://github.com/architect9331/MaaPetit/pull/100) / [88](https://github.com/architect9331/MaaPetit/issues/88) | Parada por captura o duración; no confundir caña recogida con pez. |
| [PR 97](https://github.com/architect9331/MaaPetit/pull/97) | Modal de resumen de amigos bloqueaba pesca; precheck visual barato + OCR del título, cerrar y recuperar. |
| [PR 107](https://github.com/architect9331/MaaPetit/pull/107) | Máscara HUD y retículo deben ser precisas; objetivo inferior izquierdo necesita refinamiento y reidentificación tras cambio de cámara. No afirmar que todas las modificaciones del PR están en el SHA sin verificar diff. |
| [Issue 119](https://github.com/architect9331/MaaPetit/issues/119) | Reporte v0.2.2: apariencia nueva de puente/muelle altera navegación. |
| [Issue 92](https://github.com/architect9331/MaaPetit/issues/92) | Isla nivel7, patrulla derecha→izquierda confunde muelle con obstáculo y vuelve. |
| [Issue 83](https://github.com/architect9331/MaaPetit/issues/83) | Costa rocosa: bucle repetido sin progreso, giro y pequeño desvío. |
| [Issue 84](https://github.com/architect9331/MaaPetit/issues/84) | Diálogo de captura especial bloquea automatización. |
| [v0.1.14](https://github.com/architect9331/MaaPetit/releases/tag/v0.1.14) / [v0.1.15](https://github.com/architect9331/MaaPetit/releases/tag/v0.1.15) | Correcciones de recast al volver idle y falso rojo por arena húmeda, ropa y puente. |
| [v0.1.16](https://github.com/architect9331/MaaPetit/releases/tag/v0.1.16) | Introduce modelos offline para distintas luces; mejora declarada, no benchmark independiente. |
| [v0.2.2](https://github.com/architect9331/MaaPetit/releases/tag/v0.2.2) | Última release listada; no implica identidad exacta del tag con main. |

Conclusión: los fallos de navegación y tensión tienen causas observables y regresiones específicas. Usar evidencia de cada caso para fixtures, no copiar únicamente constantes. No se confirmó estado actual de resolución de cada issue ni cobertura total de todas las costas.
