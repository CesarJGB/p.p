# MaaPetit — investigación de pesca autónoma

**Estado: parcial, utilizable como referencia de ingeniería estática.** 2026-12-08. MaaPetit `46f9914938693a2c1cf837feaf9c1f2c43732d08`; comparación E02 `f26ea480305f45e566251536bee36ce2a190269b`; base de publicación main `3c828a462f4f050deb0082b248195833c41b18e9`. E03 en curso, no visible en ramas remotas consultadas. Se eligió main para la rama documental para no arrastrar cambios de implementación de E01/E02.

## Índice
- [00-resumen-ejecutivo.md](00-resumen-ejecutivo.md)
- [01-arquitectura-pesca-maapetit.md](01-arquitectura-pesca-maapetit.md)
- [02-percepcion-mar-y-segmentacion.md](02-percepcion-mar-y-segmentacion.md)
- [03-navegacion-y-patrulla-costera.md](03-navegacion-y-patrulla-costera.md)
- [04-deteccion-y-seleccion-de-peces.md](04-deteccion-y-seleccion-de-peces.md)
- [05-aproximacion-apuntado-lanzamiento.md](05-aproximacion-apuntado-lanzamiento.md)
- [06-minijuego-tension-y-captura.md](06-minijuego-tension-y-captura.md)
- [07-autonomia-y-recuperacion.md](07-autonomia-y-recuperacion.md)
- [08-historial-y-lecciones-aprendidas.md](08-historial-y-lecciones-aprendidas.md)
- [09-matriz-de-portabilidad.md](09-matriz-de-portabilidad.md)
- [10-estrategia-de-port.md](10-estrategia-de-port.md)
- [11-referencias-tecnicas-y-licencias.md](11-referencias-tecnicas-y-licencias.md)

Lectura recomendada: 00 → 06 para cierre de captura, después 02 → 03 → 04 → 05 para patrulla y 09 → 10 para port. Evidencia diferenciada entre código leído, comentario/manual, reporte comunitario y propuesta. No afirmar PASS físico ni exhaustividad. El perfil contour_2d, segmentación doble y control de tensión son los mayores hallazgos. No se usó tablet, ADB ni se modificó implementación.
