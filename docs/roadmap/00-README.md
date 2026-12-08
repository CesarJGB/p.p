# Petit Planet Automation · Auditoría y hoja de ruta

**Base auditada:** [`3c828a462f4f050deb0082b248195833c41b18e9`](https://github.com/CesarJGB/p.p/commit/3c828a462f4f050deb0082b248195833c41b18e9), punta publicada de `main` al iniciar la auditoría del 8 de diciembre de 2026. Las ramas y el código local que DeepSeek pudiera tener en curso quedan fuera de la evidencia de este SHA. La validación física queda para las fases de implementación.

## Decisión

El repositorio acredita que el control Android y el vídeo continuo permitieron lanzar, detectar una picadura real y entrar al recobrado. El único intento completo publicado termina con **cero capturas confirmadas**. El resultado interno `caught` de ese intento representa una salida heurística del recobrado. Los cuadros con sedal rojo y un cuadro tardío con vista de espera dejan indeterminada la causa final.

La ruta propuesta conserva scrcpy/H.264 y el motor Python en el VPS. Primero corrige las marcas temporales, los resultados y el ciclo táctil. Compara después **A**, el motor remoto estabilizado, con **B**, visión remota y pulsos finitos temporizados en Android. **C**, percepción local de picadura o tensión, se justifica si la latencia observada de adquisición/decisión no cabe en la ventana del juego aun con pulsos locales. **D**, ejecución predominantemente local, queda fuera de la ruta inicial.

La primera fase es **E00 — Línea base offline reproducible**. Debe reconstruir los hechos del intento `live_auto_03`, enumerar activos y procedencia, y fijar cómo se medirá cada tramo antes de retocar umbrales o constantes. El siguiente hito visible es **E08 — Primera captura verificable**. La patrulla se prueba por separado de la pesca y se integra cuando ambas cierran sus ciclos.

## Documentos

| Documento | Uso |
| --- | --- |
| [01 · Auditoría técnica](01-auditoria-tecnica.md) | F01–F07, hallazgos adicionales, trazas y referencias fijas |
| [02 · Investigación externa](02-investigacion-externa.md) | Código, historial e incidencias aguas arriba y decisión de reutilización |
| [03 · Arquitectura objetivo](03-arquitectura-objetivo.md) | Alternativas A–D, contratos, latencias y decisiones experimentales |
| [04 · Estabilización](04-plan-estabilizacion.md) | E00–E09, desde la línea base hasta el recobrado repetible |
| [05 · Pesca autónoma](05-plan-pesca-autonoma.md) | P10–P14, caña, objetivos, cámara, posicionamiento y lanzamiento |
| [06 · Patrulla costera](06-plan-patrulla-costera.md) | N15–N22, navegación, integración, recursos y ejecución prolongada |
| [07 · Validación experimental](07-validacion-experimental.md) | Corpus, instrumentación y pruebas físicas mínimas |
| [08 · Riesgos y licencias](08-riesgos-y-licencias.md) | Procedencia, obligaciones, privacidad y condiciones de operación |
| [09 · Roadmap maestro](09-roadmap-maestro.md) | 23 fases, dependencias, hitos y partes aplazables |

**Ruta crítica de estabilización:** E00 → E01 → E02 → E03 → E04 → E05/E06 → E07 → E08 → E09. En paralelo técnico, se pueden etiquetar peces y costas después de E00 y preparar navegación en replay tras E02. Las primeras pruebas integradas requieren el circuito de pesca P10–P14 y la patrulla N15–N18. N19–N22 cierran reanudación, recursos y autonomía prolongada. Las dependencias precisas están en el [roadmap maestro](09-roadmap-maestro.md).

**Lectura de evidencia.** «Verificado» se refiere a código, historial o artefactos inspeccionados. «Reportado» identifica una medición histórica que carece de traza completa publicada. «Hipótesis» requiere datos adicionales. Los criterios «aceptación» son condiciones de fases futuras. La política de juego y la autorización para operar deben comprobarse antes de habilitar pruebas autónomas en el servicio en vivo. [Riesgos y licencias](08-riesgos-y-licencias.md).
