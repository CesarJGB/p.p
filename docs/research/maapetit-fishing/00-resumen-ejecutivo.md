# Resumen ejecutivo — MaaPetit Fishing Deep Dive

Fecha: 2026-12-08. Investigación estática, **PARCIAL**, sin ejecución física, sin cambios de implementación.

MaaPetit main: `46f9914938693a2c1cf837feaf9c1f2c43732d08` (mismo SHA que el antecedente). p.p main: `3c828a462f4f050deb0082b248195833c41b18e9`. Comparación técnica de p.p: E02 `f26ea480305f45e566251536bee36ce2a190269b`; E03 no aparece en la lista de ramas consultada. El pescado capturado en E03 es información del usuario, no resultado reproducido aquí.

## Descubrimientos prioritarios

1. El perfil predeterminado `contour_2d` implementa seguimiento local de una isolínea del campo de distancias a mar y muelles, no una ruta GPS ni una simple detección de azul. [agent/coastal_vision.py:1478-1677](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L1478-L1677)
2. Utiliza dos máscaras diferentes: agua profunda para detectar peces, agua extendida con espuma para navegación. Mezclarlas aumenta falsos positivos o colisiones. [agent/coastal_vision.py:1284-1351](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L1284-L1351)
3. Los modelos son solo una parte: filtros de proximidad a agua, HUD, muelle, verificación temporal, cámara y retículo cierran el lazo. [agent/coastal_vision.py:1805-1893](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L1805-L1893)
4. La navegación dispone de atlas local de muelle, odometría visual, giro y recuperación por mapa visible. No se demuestra cobertura completa de todas las islas. [agent/action/coastal_fishing.py:4606-4777](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L4606-L4777)
5. El control de tensión de referencia no bifurca por dos iconos de especie: reacciona al segmento rojo, no al nombre. El modo SDR mantiene pulsación continua cuando no hay rojo; HDR añade pulsos preventivos. [agent/fishing_vision.py:1479-1839](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L1479-L1839)
6. E02 ya implementa captura con identidad, control de frescura, grabación asíncrona, detección de línea y pulsos. No copiar de nuevo todo el bucle. Prioridad: comprobar qué faltó en E03, trasladar aislamiento de fondos rojos y cierre robusto de ronda; después patrulla pura. [src/petit/semiauto.py:638-808](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/src/petit/semiauto.py#L638-L808)

**Límites:** no inspección binaria de ONNX/NPZ, no hash cruzado de bytes, no pruebas de ejecución, no cobertura exhaustiva de historial, no E03 accesible. Las cifras descritas por autores se distinguen de mediciones propias (ninguna). No afirmar que todo funciona en Android ni que una ruta es universal. No se realizó análisis jurídico por instrucción del propietario.
