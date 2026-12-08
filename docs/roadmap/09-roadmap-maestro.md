# Roadmap maestro · 23 fases

El identificador de cada fase es estable. Las dependencias indican compuertas de capacidad, además de dependencias de trabajo. Se permite preparar corpus y diseños en paralelo cuando no se actúe sobre la tablet, y coordinar toda prueba física con el propietario de la sesión. [Arquitectura](03-arquitectura-objetivo.md) · [Validación](07-validacion-experimental.md) · [Uso permitido y licencias](08-riesgos-y-licencias.md).

| ID | Entrega | Depende de | Evidencia mínima |
| --- | --- | --- | --- |
| [E00](04-plan-estabilizacion.md#e00--línea-base-offline-reproducible) | Base offline e inventario | SHA y artefactos | V00, conteos, cronología y activos faltantes explícitos |
| [E01](04-plan-estabilizacion.md#e01--captura-y-reloj-de-cuadros) | Captura, identidad y geometría | E00 | V01, PTS exacto o desconocido, EOF/resize |
| [E02](04-plan-estabilizacion.md#e02--diagnóstico-fuera-del-plazo-táctil) | Grabador fuera de la ruta crítica | E00, contrato E01 | V02, mismo terminal y release con disco lento |
| [E03](04-plan-estabilizacion.md#e03--estados-observables-y-cierre-conservador) | Estado y resultados básicos | E01–E02 | V02/V04, idle sin éxito y sin acciones ambiguas |
| [E04](04-plan-estabilizacion.md#e04--política-única-de-recobrado-y-actuador-medible) | Actuador único y decisión preliminar A/B | E01–E03 | V02/V03, duración y release en Android |
| [E05](04-plan-estabilizacion.md#e05--picadura-y-enganche-observable) | Picadura y enganche | E03–E04 | V04, positivo más negativos y ventana |
| [E06](04-plan-estabilizacion.md#e06--tensión-y-temporización-según-android) | Tensión, tiempos y compuerta C | E03–E05 | V04–V06, márgenes en el perfil elegido |
| [E07](04-plan-estabilizacion.md#e07--confirmación-positiva-de-resultado) | Resultado positivo fiable | E02–E03 | V04, signo positivo manual y cero falsas capturas históricas |
| [E08](04-plan-estabilizacion.md#e08--primera-captura-verificable) | Primera captura del motor | E05–E07 | V06, resultado positivo atribuido |
| [E09](04-plan-estabilizacion.md#e09--semiautomático-repetible) | Capturas repetibles y fallo recuperable | E08 | V06, varios arranques y fallo documentado |
| [P10](05-plan-pesca-autonoma.md#p10--reconocer-entorno-y-equipar-caña) | Verificar y equipar caña | E03–E04 | V07, rueda, herramienta activa y casos de abstención |
| [P11](05-plan-pesca-autonoma.md#p11--detectar-seguir-y-seleccionar-peces-elegibles) | Identidad y selección de objetivo | E00–E01, N15 final | V07, pista conservada, negativos descartados |
| [P12](05-plan-pesca-autonoma.md#p12--orientación-de-cámara-en-bucle-cerrado) | Cámara en lazo cerrado | P11, E03–E04 | V07, error 2D y signo verificados |
| [P13](05-plan-pesca-autonoma.md#p13--posicionamiento-corto-en-tierra) | Aproximación por tierra | P11–P12, N15, E04 | V07, avance seguro e interrupción |
| [P14](05-plan-pesca-autonoma.md#p14--lanzar-y-comprobar-colocación) | Lanzar, verificar y pescar en punto fijo | P10–P13, E09 | V07, caída útil y captura positiva |
| [N15](06-plan-patrulla-costera.md#n15--interpretar-costa-y-terreno-navegable) | Borde y tierra conectada | E00–E01 | V08, máscara segura con desconocido |
| [N16](06-plan-patrulla-costera.md#n16--localizar-costa-y-seguir-un-tramo) | Localizar y seguir tramo | N15, E03–E04 | V08, marcha y sentido verificados |
| [N17](06-plan-patrulla-costera.md#n17--extremos-muelles-y-cobertura) | Extremos y cobertura | N16 | V08, retorno, giro y obstáculos acotados |
| [N18](06-plan-patrulla-costera.md#n18--integrar-buscar-pescar-reanudar) | Primer ciclo integrado | E09, P14, N16–N17 | V09, captura/retorno y fallo previsto |
| [N19](06-plan-patrulla-costera.md#n19--recuperación-y-parada-de-sesión) | Recuperación de sesión con lease | E01–E04 para diseño, N18 para integración | V09, pérdida y STOP verificados |
| [N20](06-plan-patrulla-costera.md#n20--energía-y-alimentación) | Alimentación controlada | N19, P10 | V10, transición autorizada y sin doble consumo |
| [N21](06-plan-patrulla-costera.md#n21--inventario-y-capacidad) | Inventario y parada por capacidad | N19, E07 | V10, bolsa llena causa parada |
| [N22](06-plan-patrulla-costera.md#n22--ejecutar-prolongado-con-límites-y-evidencia-de-cobertura) | Sesión prolongada y retorno | N18–N21 | V10, cobertura, presupuesto y cierre |

## Secuencia de implementación propuesta

1. **Primera asignación a DeepSeek o Codex: E00.** Usar la rama de trabajo que corresponda a su sesión y registrar el SHA de partida vigente. Comparar cambios recientes contra la línea base. Entregar manifiesto y replay mínimo sin conexión usando el caso `live_auto_03` para reproducir la contradicción. Esta fase no requiere tocar la tablet ni corregir niveles de rojo.
2. **Hito 1, estabilización.** E01, E02 y E03. Con esas entradas, E04 corrige plazos y conserva un solo controlador. E05 y E06 calibran el minijuego, E07 completa la confirmación de resultados. Capturar positivo E08 y confirmar repetibilidad E09. Preparar corpus de E07 en paralelo desde E03.
3. **Hito 2, pesca de punto fijo.** P10 para herramienta. N15 para piso/borde e integración con P11 de objetivos y P13 de marcha. P12 ya puede calibrarse con escena y objetivo conocidos. P14 verifica que la solución se pone a pescar ella sola. P10–P13 se pueden trabajar mientras E08/E09 se validan, con supervisión de la única tablet.
4. **Hito 3, patrulla de un tramo.** N16–N17 se prueban sin caña y N18 une ambas capacidades. Se considera un circuito completo cuando puede retomar un hito después de un intento y continuar con sentido conocido. La ampliación a toda la costa exige añadir tramos abordables y evidencias de cobertura.
5. **Hito 4, autonomía prolongada.** N19 cierra recuperación, N20 y N21 recursos, N22 presupuestos y repetición. Para operación en vivo rige la autorización de [08](08-riesgos-y-licencias.md).

**Aplazables hasta justificación medible:** OCR de nombre/rareza si ya hay señal positiva suficiente, atlas y pose 3D de muelles, planner global, migración MaaFramework, percepciones ONNX en tablet, motor Android completo, navegación en múltiples mapas, autoorganización avanzada de inventario. No aplazar identidad de frames, evidencia positiva, control finito ni recuperación de contactos.

**Salida por fase:** paquete de evidencia y decisión de compuerta. Si un paso depende de una prueba física pendiente, avanzar en corpus, reproducción o componentes independientes y conservar la fase como pendiente de acreditación física.
