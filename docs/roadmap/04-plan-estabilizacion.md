# Estabilización hasta una pesca repetible

La CLI de `scripts/fish_semiauto.py` es el punto de entrada de las fases. El modo manual significa que la persona posiciona, apunta y lanza y el motor opera desde una línea verificada. Los perfiles de pruebas futuras solo actúan donde esté permitido y con coordinación de la tablet. [Evidencia y pruebas](07-validacion-experimental.md) · [Procedencia y operación](08-riesgos-y-licencias.md).

## E00 — Línea base offline reproducible

**Objetivo y problema.** Crear un caso de reproducción para `live_auto_03` y un inventario de activos. Hoy el analizador lee eventos pero no reconstruye observaciones, acciones ni sus límites temporales. **Depende de:** SHA auditado y artefactos existentes. **Superficie:** `scripts/fish_semiauto.py --analyze`, `summarize_run`, `artifacts/fishing/`, procedencia de dependencias.

**Implementación.**
1. Fijar manifiesto de run con SHA, configuración, resolución, versión/hash de modelos y plantillas, identificador de tramo/dispositivo anonimizado, y cobertura de frames. Registrar «ausente» para activos fuera del snapshot.
2. Separar resultados observados y etiquetas históricas. Leer los 71 eventos y enlazar los 24 JPG por secuencia/tag; permitir reproducir el orden con reloj virtual monotónico. Ofrecer análisis de eventos y observación por frames como modalidades distintas. `--analyze` no debe arrancar transporte ni necesitar modelos.
3. Calcular denominadores y separar duración host, duración Android no medida y huecos. Verificar coincidencia de la suma con el resumen y guardar las divergencias semánticas. Redactar solicitudes concretas de nuevas evidencias V00/V04/V05. Revisar `NOTICE`/origen de los componentes con los criterios de 08.

**Riesgos y alternativa.** Los JPEG son discontinuos y algunos tienen overlay. Usar replay de eventos para cronología y muestras visuales para capacidad del detector. Un log antiguo no permite inferir un evento entre cuadros.

**Validación y aceptación.** Un análisis sin dispositivo muestra un lanzamiento, una picadura, dos detecciones rojas, 10,54 s de recobrado, resultado antiguo `caught` y cero verdaderos confirmados en el registro. Los cuatro pulsos del segundo tramo coinciden con el JSONL y el resultado real es indeterminado. Un modelo ausente tiene estado explícito y los campos sin marca temporal separada se declaran desconocidos. **Bloquea:** exigir teléfono, perder intentos, equiparar `caught` a captura o carecer de una traza apta para comparar E01–E07.

## E01 — Captura y reloj de cuadros

**Objetivo y problema.** Estabilizar identidad PTS→cuadro y geometría. **Depende de:** E00. **Superficie:** `src/petit/scrcpy.py`, `FramePacket`, `LatencyTracker`, `scripts/bench_capture.py`, `scripts/measure_latency.py`.

**Implementación.**
1. Preservar H.264 y handshake v5.0.1. Capturar metadatos de paquete a recepción y entregar `AVPacket` con tiempo base explícita al decodificador. Empezar por PyAV y contrastar flags/config con cliente oficial. Si la instalación es un bloqueo, evaluar framing con FFmpeg y timestamp preservado; dejar explícitamente sin medición de edad el backend viejo.
2. Publicar cuadros inmutables con `session_id/geometry_id`, PTS real, recepción cuando sea asociable y `decode_mono`. Cada nuevo stream reinicia el epoch y los cálculos relativos. Evitar pausar el decode de referencias H.264 arbitrariamente, descartando primero resultados visuales ya decodificados.
3. Marca EOF o error de formato y suspende entrada. Al ver resize, abortar y requerir inicialización explícita o reconstruir el decodificador y transformación antes de rearmar. Acotar la limpieza al PID/recursos de la sesión propietaria con una exclusión de dispositivo cooperativa.
4. Dejar edad absoluta opcional con incertidumbre, si se valida qué reloj usa el PTS. Ajustar benchmarks a seq y monotónico sin mezclar reloj de pared.

**Riesgos y alternativa.** Formatos y buffering dependen de MediaCodec y libavcodec. Un fixture H.264 ayuda a verificar asociación, y una traza del scrcpy real sin imágenes privadas prueba protocolo. Usar pérdida explícita de metadato cuando un PTS no sea identificable.

**Validación y aceptación.** V01 prueba un clip conocido, SPS/PPS, reordenamiento, corte, tamaños y cambio de reloj de pared. Los cuadros comparados preservan PTS real o declaran ausencia, no se acepta un toque con geometría vencida y el perfil inicial 1024×640/12/900 kbps conserva control y visualización en un smoke posterior coordinado. **Bloquea:** PTS conjeturado, reloj no monotónico en plazos, frame vivo tras EOF o cleanup global que afecte otras sesiones.

## E02 — Diagnóstico fuera del plazo táctil

**Objetivo y problema.** Eliminar JPEG, disco y consola del camino de picadura/rojo y medir presión. **Depende de:** E00, contrato de E01 para integrar. **Superficie:** `RunRecorder`, `SemiAutoFisher._save/_wait_bite/_reel`, flags de CLI.

**Implementación.**
1. Capturar marcas al ocurrir el evento y encolar un mensaje corto. Encolar imágenes seleccionadas por referencia de cuadro inmutable; escritor único hace overlay, codificación y persistencia. Limitar cola/ring por memoria y ventanas de evento, y reportar descartes.
2. Mantener eventos terminales y liberación como prioridad. Si no hay capacidad, marcar «diagnóstico incompleto» sin afectar actuador. Consolidar cierre de resumen en salida segura. Garantizar que `--no-record` omite copia/codificación/escritura de imágenes.
3. Medir `detect_end→intent_enqueued`, `scheduled_up→sent_up` y `enqueue→written` con reloj monotónico, incluyendo saturación y errores del escritor.

**Riesgos y alternativa.** Cola ilimitada sube memoria y edad. Un único worker con reemplazo de cuadros opcionales basta; usar proceso separado solo si contención de CPU/GIL afecta los plazos comprobados.

**Validación y aceptación.** V02 reproduce la misma traza con grabador normal, lento, lleno y desconectado. El orden y terminales coinciden, el bloqueo del escritor no desplaza el UP programado fuera del presupuesto, `--no-record` deja cero trabajo de imagen, y descartes quedan visibles. **Bloquea:** I/O de diagnóstico en el deadline del actuador, datos terminales silenciosamente perdidos o cola sin límite.

## E03 — Estados observables y cierre conservador

**Objetivo y problema.** Establecer una sola fuente de verdad para autorizar acciones y clasificar el final. **Depende de:** E00, E01 para fresco/epoch, E02 para instrumentación. **Superficie:** `Phase`, `FramePacket`, `attempt/run/_result`, `AndroidFishingVision`.

**Implementación.**
1. Distinguir estado de mundo de resultado del intento. Señales afirmativas para mundo libre, caña, línea lanzada, picadura, minijuego y bloqueo. Tratar transición y desconocido como observaciones sin privilegio de actuación. HUD libre requiere ausencia de señales incompatibles y confirmación con cuadros únicos.
2. Dentro de recobrado, vista lateral + botón de recobrado, línea o señal de fase vigente dominan el HUD de herramientas. Cuando desaparece minijuego, soltar, entrar a transición y abrir la ventana de resultados. Cambiar `caught` histórico por un resultado indeterminado hasta evidencia de E07.
3. Toda acción declara estado anterior, seq/epoch y estado esperado. Al expirar una acción, pausar y registrar causa. No asumir lanzamiento por HUD oculto, ni retraer ante frame vencido/desconocido.
4. Completar todo registro de intento, incluidos cancelación, sin picadura y STOP. Derivar contadores de resultados y llevar compatibilidad de lectura para JSONL anterior.

**Riesgos y alternativa.** En la primera entrega algunas clases tendrán cobertura insuficiente; devolver indeterminado. Para persistencia de señal usar duración y secuencias únicas, con presupuesto medido, evitando que un requisito fijo de cuadros pierda un evento corto.

**Validación y aceptación.** V02/V04 verifican duplicados, overlay, HUD falso, caída de vídeo, transición y una secuencia terminal de cada tipo disponible. `live_auto_03` cierra como indeterminado, con un solo terminal, sin recast ni retract sobre estado opaco. Si aún faltan ejemplos con clase positiva, el replay contractual valida cuándo se permitiría una y E07 debe aportar el positivo real. **Bloquea:** un idle suma captura, un STOP deja gesto activo, falta un registro de intento o un frame repetido habilita la transición.

## E04 — Política única de recobrado y actuador medible

**Objetivo y problema.** Resolver F02/F04/F06. **Depende de:** E01–E03. **Superficie:** `semiauto._reel/_press/_release`, `fishing.ReelController`, `scripts/auto_fishing*.py`, `scrcpy` y adaptador de backend de entrada.

**Implementación.**
1. Definir política canónica desde `SemiAutoFisher`: modo enganche (límite, éxito visible y guardas), recobrado, descarga de rojo, liberado y pausa segura. Timeouts absolutos monotónicos. El motor táctil vence DOWN/UP desde la solicitud o inyección correspondiente, no desde el próximo frame. Percepción se consume como última observación vigente.
2. Un solo dueño del toque. Rechazar acciones obsoletas y presupuestar cada hold. STOP/pérdida/timeout y sesión inválida invalidan cualquier rehold antes de la rama de rojo. UP o cancelación en fallos y al recuperar, con resultado de entrega explícito. Cambiar scripts antiguos para delegar o ejecutar solo diagnóstico de apuntado.
3. Medir A remoto con reloj independiente y B con un lote DOWN/espera/UP en MaaTouch (o backend local mínimo). No permitir colas de pulsos abiertos. Revalidar geometría y comprobar fin de lote/cancelación o detener. Probar bajo atraso de vídeo y pérdida de transporte.
4. Separar máximos y objetivos de cada fase. No transportar 1,10/0,45/0,14 s como constantes finales. Provisionalmente usar pulsos finitos bajo supervisión, y fijar ventanas de juego en E05/E06.

**Riesgos y alternativa.** Reset oficial de MaaTouch sin expulsión de colas y ACK insuficiente no pasan un gate autónomo. Si A no libera bajo desconexión, queda solo para evaluación supervisada. Si A/B cumplen duración pero falla reacción, activar piloto C. [Comparación](03-arquitectura-objetivo.md).

**Validación y aceptación.** V02/V03 registran duración efectiva en Android, start de comando y STOP en cada mitad de pulso, error de envío, duplicado y pérdida. Una secuencia de captura persistente no causa rehold con frame viejo. Existe una sola implementación ejecutable de recobrado y un informe explícito de compatibilidad de A/B. Los pulsos se acotan por el límite provisional comprobado en app neutra y se recalibran con juego en E06. **Bloquea:** contactos sin UP/cancelamiento en fallo probado, primer heartbeat que contradice la fase de enganche o ninguna medición del receptor.

## E05 — Picadura y enganche observable

**Objetivo y problema.** Convertir el positivo aislado en un detector con oportunidad temporal y control de falsos enganches. **Depende de:** E03–E04 y activo permitido. **Superficie:** `AndroidFishingVision.detect_bite/detect_bobber`, `_wait_bite`, enganche E04.

**Implementación.**
1. Exigir línea activa por estado y una pista de flotador o señal alternativa validada. Evaluar coincidencia dorada multiescala restringida por agua/posición conocida, con búsqueda ampliada si la pista se pierde dentro de una fase aún válida. Fallar explícitamente si falta plantilla.
2. Etiquetar comienzo/fin de icono, resplandores, UI dorada, flotador sin picadura y entrada lateral. Comparar un único positivo fuerte con persistencia corta bajo gaps reales. Consumir una picadura una vez por `attempt_id`.
3. Registrar cue inicial, decisión, DOWN y primera vista de recobrado. Usar la marca del detector previa a cualquier trabajo de escritura. Medir misses y eventos tardíos antes de variar thresholds.

**Riesgos y alternativa.** Un ROI demasiado estrecho reproduce el fallo histórico de enmascarar el icono cerca del flotador. Una confirmación por muchos cuadros excede la ventana. La señal de vista lateral ayuda a validar el enganche, aunque aparece después de decidir.

**Validación y aceptación.** V04 reproduce el positivo publicado y negativos etiquetados de HUD/agua/evento y distingue detección de éxito de enganche. Una prueba focal registra ventana de señal y acción con margen medible. La ausencia de plantilla impide armar. **Bloquea:** toque con línea sin acreditar, disparo repetido, pérdida del positivo conservado o ventana física indeterminada para escoger el perfil.

## E06 — Tensión y temporización según Android

**Objetivo y problema.** Observar la tensión a tiempo y evitar confundir «no detecté» con línea segura. **Depende de:** E04, E05 para ensayos de juego, E03 para estado lateral. **Superficie:** `detect_red_line`, detector ROI/geométrico y política de recobrado.

**Implementación.**
1. Etiquetar rojo activo, no rojo comprobado, oclusión y rojo de fondo en vistas reales. Establecer a priori el tramo entre caña/flotador y excluir interfaz. Usar continuidad y estabilidad por intento con invalidación al cambiar vista. Usar Hough general solo cuando el ROI estrecho no cubra la señal y haya presupuesto.
2. Validar sobre negativos ropa, decoración y partículas, guardando tiempos de CPU y primer cuadro útil. Aplicar decisiones con histéresis temporal y distinguir `UNKNOWN` de claro.
3. Con operador, medir ventana desde señal de tensión hasta necesidad de soltar y rango de descanso útil. Alternar perfiles A/B con misma táctica; separar error de detección, latencia de reacción y duración efectiva. Dejar explícito que una rotura requiere señal propia de E07.
4. Probar C limitada si no cabe la percepción remota. Fijar máximos de enganche/rojo, duración de liberación y frescura en configuración auditable por dispositivo, sustentados por los intervalos observados y su incertidumbre.

**Riesgos y alternativa.** Un tracking rígido pierde línea on/off y la compresión puede modificar HSV. Acotar exposición temporal cuando la percepción no confirma. Si no existe una ventana observada segura, no declarar un perfil apto.

**Validación y aceptación.** V04–V06 demuestran rojo en los dos cuadros publicados, ausencia de pulsos en negativos y deadlines bajo pérdida de frames. Un informe explica qué perfil cabe en el margen de Android. **Bloquea:** actuar ante estado desconocido, rehold ciego, falsos rojos que cortan el enganche, o presión observada sin límites inferibles.

## E07 — Confirmación positiva de resultado

**Objetivo y problema.** Acreditar captura, escape y rotura por señales distintas. **Depende de:** E03, E02 y una demostración manual. Corpus puede prepararse en paralelo a E04–E06. **Superficie:** `score_catch_toast`, observación de resultado, resumen de intento.

**Implementación.**
1. Obtener ejemplos consecutivos sin overlays en ROIs relevantes (captura genuina, escape/rotura si distinguibles, retorno libre, notificación ajena y transición). Registrar manualmente causa y momento. Preservar la ventana alrededor de la última acción, desde antes de perder la vista lateral.
2. Emitir captura solo ante una señal visual de pez calibrada, por ejemplo panel o aviso con contexto/ícono de pez y evidencia legible en español, o un incremento verificable de una especie atribuida al mismo intento. Una validación humana del paquete basta para el hito E08, con ruta automática ya capaz de señalar la evidencia. Un score genérico de bordes sirve como pre-filtro.
3. Usar clase de fallo específica solo si el vídeo o resultado permite distinguirla. Evidencia de captura anterior, duplicada o notificación de otro objeto no cambia el terminal. Registrar si la ventana tiene huecos que impiden verificar.

**Riesgos y alternativa.** Overlay de misión, botín ajeno o inventarios fuera de la sesión introducen falsos positivos. Conservar incertidumbre y permitir revisión visual offline con el intento ya cerrado.

**Validación y aceptación.** El conjunto positivo manual queda identificado y ambos casos negativos, `live_auto_03` y HUD/aviso ajeno, contabilizan cero. El reporte diferencia indeterminado de rotura y escape. **Bloquea:** falta de un positivo etiquetado, reconocimiento de cualquier notificación como captura o evidencias sin secuencia/identidad de intento.

## E08 — Primera captura verificable

**Objetivo y problema.** Probar extremo a extremo de picadura a resultado con lanzamiento humano. **Depende de:** E05–E07 y un backend calificado. **Superficie:** CLI semiauto, manifiesto, recapitulación V06.

**Implementación.** Armar con operador, comprobar cámara y caña, lanzar manualmente en un punto conocido, ejecutar un intento bajo el perfil elegido. Guardar cuadro de picadura, inicio lateral, tensión, eventos DOWN/UP y evidencia positiva de la especie/resultado. Cerrar observación y verificar contacto libre. Revisar el paquete offline y reproducir eventos.

**Riesgos y alternativa.** El pez puede no picar y debe constar como tal. Si falla, revisar una causa por intento según segmentos medidos; no retocar cuatro umbrales a la vez ni llamar captura al regreso de HUD.

**Validación y aceptación.** Un primer intento automático desde la picadura acredita pez con señal positiva, sin intervención táctil humana durante recobrado, cierre con contactos libres y paquete comprobable. **Bloquea:** demostración manual confundida con éxito del motor, resultado solo por contador o captura sin trazabilidad.

## E09 — Semiautomático repetible

**Objetivo y problema.** Demostrar repetición y recuperación antes de depender del recobrado desde patrulla. **Depende de:** E08. **Superficie:** CLI semiauto, rearmado, resúmenes y perfil del actuador.

**Implementación.** Repetir el flujo en sesiones independientes con inicio real nuevo y, si el corpus lo permite, geometría/condiciones de visibilidad distintas. Incluir una picadura con éxito y un fallo representativo seguido de estado seguro para el siguiente lanzamiento manual. Presupuestar número de intentos y duración a nivel de sesión. Documentar intentos, fallos, indeterminados, capturas y huecos sin descartar casos.

**Riesgos y alternativa.** Resultados próximos pueden compartir mismo pez, entorno y derrota de detector. Sesiones independientes evidencian que el arranque en frío y el reset no dependen del estado residual. El tamaño inicial solo avala repetibilidad demostrada bajo el perfil; una tasa general requiere muestras independientes planificadas cuando sea una meta de operación.

**Validación y aceptación.** V06 confirma capturas positivas al repetir desde un segundo arranque y recuperación de un fallo representativo antes de otro intento. Cero falsos éxitos y ninguna reactivación a ciegas en el corpus y ventanas probadas. **Bloquea:** éxito único, reasignación de evidencia a intento siguiente, perfil sin liberación segura o fallos repetidos sin causa observable.
