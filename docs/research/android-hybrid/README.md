# Petit Planet Automation — Arquitectura híbrida Android/VPS

Investigación de código, documentación y modelos en CPU de laboratorio. La comparación de alternativas en la tablet queda especificada en el plan experimental. El corte del repositorio se hizo el 8 de diciembre de 2026, hora de Monterrey.

**Decisión.** Terminar E04/V03 y usar el mejor actuador acreditado para E05. Si todavía falta margen para picadura o sedal, medir captura local en sombra y luego un reflejo con ROI. Diseñar el apuntado como módulo intercambiable desde P11–P14 y llevar el bucle rápido a Android cuando la comparación justifique el cambio.

Las pruebas de actuación se plantean en una app neutra o en un entorno expresamente autorizado. La validación pasiva, el replay y la medición de carga del juego pueden avanzar de forma independiente. [Alcance y reglas de juego limpio](12-riesgos-licencias-y-limitaciones.md)

| Documento | Contenido |
| --- | --- |
| [00 · Resumen ejecutivo](00-resumen-ejecutivo.md) | Respuestas a las diez preguntas y decisión |
| [01 · Auditoría actual](01-auditoria-arquitectura-actual.md) | Cadena temporal, estados, hallazgos y límites |
| [02 · Captura Android](02-captura-local-android.md) | MediaProjection, scrcpy, buffers y captura comparada |
| [03 · Inferencia y visión](03-inferencia-y-procesamiento-visual.md) | Inventario ONNX real, runtime, señales visuales y criterios de portabilidad |
| [04 · Actuación y reflejos](04-control-tactil-y-reflejos-locales.md) | E04, gestos, exclusividad y cancelación |
| [05 · Apuntado](05-apuntado-y-seguimiento-local.md) | Servo, calibración, saturación y lanzamiento |
| [06 · Referencias externas](06-proyectos-y-tecnologias-externas.md) | Repositorios, licencias, actividad y experiencias |
| [07 · Alternativas](07-alternativas-arquitectonicas.md) | A–E y rutas intermedias |
| [08 · Matriz de ubicación](08-matriz-distribucion-procesamiento.md) | Android, VPS y funciones compartidas, incluida patrulla |
| [09 · Petit Agent](09-diseno-petit-agent.md) | Diseño y protocolo, autoridad y reconexión |
| [10 · Validación A/B](10-plan-validacion-experimental.md) | Corpus, métodos, umbrales y selección |
| [11 · Roadmap revisado](11-roadmap-revisado.md) | Dependencias, reversión y siguiente fase |
| [12 · Riesgos y licencias](12-riesgos-licencias-y-limitaciones.md) | Restricciones, atribución y pendientes |

| Fuente fijada | Revisión |
| --- | --- |
| p.p, base de publicación en main | [`3c828a462f4f050deb0082b248195833c41b18e9`](https://github.com/CesarJGB/p.p/commit/3c828a462f4f050deb0082b248195833c41b18e9) |
| p.p, implementación E03 solicitada | [`6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf`](https://github.com/CesarJGB/p.p/commit/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf) |
| p.p, evidencia actualizada E03 | [`7e87054cc1c5bcfacdec21cdb50d18141ef243b4`](https://github.com/CesarJGB/p.p/commit/7e87054cc1c5bcfacdec21cdb50d18141ef243b4) |
| p.p, roadmap original | [`def4c13f5f8551c430d52141e9ed4977284ebffe`](https://github.com/CesarJGB/p.p/tree/def4c13f5f8551c430d52141e9ed4977284ebffe/docs/roadmap) |
| p.p, investigación MaaPetit | [`7d5930c4398a6c0d80e55cdd9be22997785846b0`](https://github.com/CesarJGB/p.p/tree/7d5930c4398a6c0d80e55cdd9be22997785846b0/docs/research/maapetit-fishing) |
| MaaPetit, código y modelos de referencia | [`46f9914938693a2c1cf837feaf9c1f2c43732d08`](https://github.com/architect9331/MaaPetit/tree/46f9914938693a2c1cf837feaf9c1f2c43732d08) |

**Cómo se califica la evidencia.** «Medido en p.p» se refiere a un artefacto publicado del proyecto. «Inspección» indica lectura de código o comprobación de formatos. «Smoke CPU» significa inferencia en el entorno de auditoría. «Propuesto» e «hipótesis» requieren validación. La instalación de una app de prueba E04 es contexto aportado por el operador. La búsqueda de ramas, commits y PR del remoto no aportó un SHA, código ni informe V03 de E04. Incorporar ese informe al iniciar E05, especialmente la medición del receptor y las pruebas de pérdida.
