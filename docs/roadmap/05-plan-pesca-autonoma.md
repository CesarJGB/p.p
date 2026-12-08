# Pesca autónoma de punto fijo

El primer objetivo es completar el ciclo iniciado en una orilla conocida. Construir cada acción como «observar → actuar una vez con plazo → confirmar cambio». Usar coordenadas fraccionarias solo como límites de búsqueda o anclas de una geometría validada. La transformación cámara/display y el identificador de objetivo se transportan entre fases. El recobrado es el de E04–E09. [Estabilización](04-plan-estabilizacion.md) · [Pruebas](07-validacion-experimental.md).

## P10 — Reconocer entorno y equipar caña

**Objetivo y problema.** Acreditar que el juego está operativo y que la caña es la herramienta activa. El badge actual no identifica herramienta. **Depende de:** E03–E04. **Superficie:** `AndroidFishingVision`, preflight de `semiauto`, referencias `artifacts/frames/rod_equipped_2.png` y `wheel_after2.png`, actuador.

**Implementación.** Inventariar HUD libre, caña equipada, otras herramientas, rueda, menú, cinemática y bloqueos. Si la caña ya está acreditada, continuar sin gesto. Si el HUD está libre, localizar el control de herramientas dentro del layout, abrir y confirmar rueda. Identificar icono de caña por plantilla permitida o detector contextual y tocar solo si hay una selección inequívoca. Verificar cambio en HUD y cierre de rueda. Frente a estado opaco, detener con causa.

**Riesgos y alternativas.** La rueda puede cambiar posición/icono o abrir otro menú. Preferir señales de contexto y geometría antes de reintento. Una caña equipada manualmente sirve para aislar las pruebas P11–P13, con precondición explícita.

**Validación y aceptación.** V07 reproduce caña ya equipada, otra herramienta, rueda y pantalla bloqueada. En prueba autorizada, una transición desde otra herramienta confirma icono activo. Si falta caña, termina sin lanzamiento. **Bloquea:** elegir por posición de rueda sin evidencia, aceptar on/off incorrecto o tocar desde menú no identificado.

## P11 — Detectar, seguir y seleccionar peces elegibles

**Objetivo y problema.** Convertir boxes aisladas en un objetivo estable por intento. **Depende de:** E01, E00 para modelos y N15 para usar máscara costera final. Puede comenzar offline con ROI de agua del detector vigente. **Superficie:** `vision.FishDetector`, `scripts/auto_fishing.py:find_fish`, nueva política de selección dentro del flujo de pesca.

**Implementación.**
1. Fijar umbral por escena etiquetada y aplicar máscara de agua, exclusión de HUD, tamaño/profundidad aparente y ROI de trayecto de lanzamiento. Mantener ONNX en el VPS con cadencia adaptada a necesidad de navegación.
2. Asociar cuadros de la misma generación por desplazamiento compatible con movimiento de cámara y pez. Expirar la pista si se ocluye y la reidentificación es ambigua. Identificar duplicados y falsos candidatos de espuma/sombra/íconos.
3. Ordenar por confianza temporal, factibilidad de lance y coste de reposicionamiento. Conservar `target_id` hasta captura, pérdida o cancelación. No cambiar objetivo al aparecer otro más centrado.

**Riesgos y alternativas.** Los puntos negros pueden confundirse con decorado y los pesos no están incluidos. Usar dataset anotado de agua/no pez y un detector simple de movimiento/contraste como comparador o reemplazo si no se autorizan pesos. Umbral y seguimiento se calibran por secuencia, separando escenas entre calibración y evaluación.

**Validación y aceptación.** V07 incluye pez único, dos peces que se cruzan, ausencia y falsos positivos de HUD. La pista elegida se conserva o expira con razón verificable. **Bloquea:** saltos de identidad durante la alineación o objetivo sobre UI/tierra.

## P12 — Orientación de cámara en bucle cerrado

**Objetivo y problema.** Corregir saturación táctil y la ganancia X incorrecta de `auto_fishing2.py`. **Depende de:** P11, E04 y HUD libre E03. **Superficie:** `CameraAimRun` como referencia, transformaciones de `vision.py`, actuador de swipe.

**Implementación.** Calibrar zonas de arrastre válidas entre anclas observadas del HUD. Medir signo, zona muerta, ganancia y saturación con dos sentidos de gesto y movimiento de fondo, en lugar de estimarla con otro pez. Tras swipe acotado, esperar cuadro posterior y asentamiento medido por fondo. Recalcular error 2D respecto de zona alcanzable del retículo, identificar si queda error de distancia o si el pez abandona la ventana. Si una acción aumenta error, corregir calibración una vez con presupuesto de progreso; si sigue sin converger, detener, reposicionar o descartar.

**Riesgos y alternativas.** Joystick invisible, UI o bloqueo de cámara durante carga. Detectarlos como no progreso. Para comparar la ganancia, usar flujo de fondo y punto de referencia visual. Aplazar modelo geométrico 3D hasta que quede probado un caso que lo necesite.

**Validación y aceptación.** V07 prueba objetivos a ambos lados, inversión de movimiento, gesto sin efecto, oclusión y dos peces. El error se reduce tras acciones verificadas hasta la ventana 2D calibrada o se devuelve una causa. **Bloquea:** aprobación solo por eje X, cámara sin movimiento aceptada, bucle oscilatorio o uso de cuadro previo.

## P13 — Posicionamiento corto en tierra

**Objetivo y problema.** Alcanzar una pose lanzable cuando la cámara no corrige alcance o profundidad. **Depende de:** P11–P12 y una máscara navegable validada en N15. **Superficie:** joystick/actuador, estimación de pies, pista de objetivo, máscara tierra/agua.

**Implementación.** Localizar pies aproximados y zona de marcha visible. Evaluar pequeños pasos laterales/en profundidad exclusivamente sobre tierra conocida con margen al borde según incertidumbre. Soltar joystick, comprobar desplazamiento independiente del giro y volver a observar pez y retículo. Abandonar objetivo si queda fuera de alcance, se pierde, el suelo útil desaparece o vence el presupuesto.

**Riesgos y alternativas.** El error por perspectiva hace que píxeles equivalentes representen distancias diferentes. Usar área factible aprendida de lances observados y producir pasos cortos con progreso verificado. Posición inicial preparada es la alternativa para validar P14 sin habilitar desplazamiento autónomo cuando el borde todavía no se modela.

**Validación y aceptación.** V07 demuestra estancia segura, acercamiento que restaura alcance y bloqueo que obliga a abandonar. La máscara/posición coexisten en la misma vista. **Bloquea:** maniobra cerca de borde desconocido, desplazamiento sin confirmación, o arrastrar objetivo viejo tras cambio de cámara.

## P14 — Lanzar y comprobar colocación

**Objetivo y problema.** Completar pesca autónoma desde un punto conocido, verificando un lanzamiento útil. El lanzamiento recto histórico no vincula objetivo y flotador. **Depende de:** P10–P13, E09. **Superficie:** `semiauto._auto_cast/_wait_landing`, `ReticleFinder`, `ReticleClassifier`, `detect_bobber`, actuador.

**Implementación.**
1. Confirmar caña, objetivo y geometría vigentes. Iniciar carga con límite independiente. Validar retículo de acierto y cercanía a agua/objetivo con umbral derivado del alcance y zonas donde se observaron lances útiles. Si salir de la carga es por soltar, modelar ese caso como lanzamiento inevitable y pasar a verificación/retract seguro.
2. Soltar, observar trayectoria o `cast_line_active`, identificar flotador en agua y vincularlo a la misma pista. Si perdió objetivo o cae fuera de la ventana que permite picadura, retraer una vez ante línea confirmada. Verificar regreso antes de cualquier reintento.
3. Si aterrizaje correcto, transferir ingreso de intento a la secuencia E05–E07. Reintentos comparten límite acumulado. Conservar razones de lanzamiento, cancelación, pérdida, espera y retorno.

**Riesgos y alternativas.** Retículo se ve distinto según zoom; obtener pares retículo–aterrizaje en varios lances antes de generalizar. Color rojo puede ser otro elemento, por lo que se usa persistencia, agua y línea. Si la caída es buena pero el pez se aleja, conservar `objetivo perdido` como observación y no declarar fallo del actuador.

**Validación y aceptación.** V07 compara lances acertados/fuera de alcance y cancelación con liberación. Una secuencia autorizada sin toque humano desde la selección produce caída apta y captura positiva mediante E07. La validación por componente acepta aterrizaje y entrega correcta aun si el pez no pica, pero el hito de pesca autónoma requiere un ciclo completo positivo. **Bloquea:** contar lanzamiento sin caída, programar nuevo lance sin línea retirada, pérdida de la identidad de pez o falta de captura positiva para integrar un resultado de extremo a extremo.
