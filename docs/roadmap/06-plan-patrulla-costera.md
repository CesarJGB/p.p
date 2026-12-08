# Patrulla costera, recuperación y operación prolongada

Primera rebanada vertical: arrancar en tramo de playa reconocible, caminar por tierra en ida y vuelta, detenerse ante candidato y reanudar al terminar el intento. Ampliar a costas conectadas con giros y obstáculos solo después de medir cobertura y recuperación. «Toda la costa» requiere evidencias de recorrer los tramos accesibles del área prevista, distinguir ramificaciones/pasos no navegables y volver a un hito fiable. Una escena desconocida termina en pausa con contactos liberados. No asumir mapa global, minimapa consultable, ni GPS del juego.

## N15 — Interpretar costa y terreno navegable

**Objetivo y problema.** Identificar borde útil y espacio de marcha sin coordenadas del mundo. La segmentación costera solo se ha reportado en pruebas previas. **Depende de:** E00–E01. **Superficie:** `vision.py`, `coastal_seg.onnx` solo si se resuelve licencia, máscara consumida por P11/P13.

**Implementación.** Comenzar con escenas propias etiquetadas de playa, agua, madera, acantilado, oclusión y zonas sin costa. Comparar ONNX autorizado contra un baseline visual simple. Restringir la confianza a tierra conectada a pies y ajustar línea costera local desde esa área. Entregar borde, tangente, normal hacia agua, distancia conservadora desde pies, confianza y región desconocida. Validar geometría antes de estimar dirección.

**Riesgos y alternativas.** Madera puede ser muelle transitable o barrera y arena coloreada puede confundirse con agua. Clasificar «madera/no evaluado» y no otorgarle transitabilidad hasta N17. No usar distancia en píxeles como metros sin calibración.

**Validación y aceptación.** V08 revisa segmentos etiquetados y orientación agua/tierra en ambos sentidos. No hay corredor seguro falso en escenarios de borde o madera del corpus. Un frame sin costa devuelve estado explícito. **Bloquea:** incertidumbre sin representación o salida de marcha al agua en replay.

## N16 — Localizar costa y seguir un tramo

**Objetivo y problema.** Pasar de joystick manual a navegación de corredor con realimentación y progreso. **Depende de:** N15, E04 y E03. **Superficie:** joystick/stops de scrcpy, estimación de movimiento, planificador costero.

**Implementación.** Si ya ve tierra y borde, alinear vista y elegir sentido. Si comienza cerca de un hito conocido con costa fuera de cuadro, hacer un barrido presupuestado y observar. Si desconoce el interior, navegar solo por hitos/ruta corta calibrada o detener; extender búsqueda a nuevos puntos solo al comprobar transitabilidad. Planificar la tangente del borde con offset hacia tierra y límites de distancia al agua. Modular pasos según espacio seguro y edad. Tras cada gesto, usar desplazamiento de suelo/pies y cambio de landmarks para confirmar avance. Guardar hito aproximado, borde a la izquierda/derecha y dirección con confianza.

**Riesgos y alternativas.** Flujo óptico en oleaje, perspectiva o cámara movida produce avance falso. Medir tierra estática y separar giros de traslación. Una ruta guiada entre landmarks visuales es una alternativa de alcance inicial si el borde es intermitente.

**Validación y aceptación.** V08 recorre un tramo observado en ambos sentidos, registra avance y paradas, mantiene margen de tierra según el error calibrado y detiene al perder costa. **Bloquea:** seguimiento de borde con cuadros viejos, avance sin confirmación o incapacidad de reconstruir sentido tras cada parada.

## N17 — Extremos, muelles y cobertura

**Objetivo y problema.** Recuperar estancamientos y evitar ciclos en un rincón. **Depende de:** N16. **Superficie:** planificador de tramo, labels de terreno, mapa ligero por hitos, supervisor.

**Implementación.** Detectar bloqueo por falta de desplazamiento después de gestos confirmados, borde cortado o desviación de la trayectoria segura. Secuencia observable: soltar, reobservar, intentar realineación acotada, vuelta o rodeo corto por terreno confirmado. Marcar hito/tramo bloqueado con motivo y registrar cobertura relativa por pasada. Probar primero extremos y giros; incorporar tipos de muelle uno por vez. Para cerrar circuito de costa, registrar visitas y retorno al hito con tolerancia basada en repetición, e inventariar las ramas no cubiertas.

**Riesgos y alternativas.** Arena lisa simula estancamiento visual, cambios de iluminación afectan hitos. Fusionar dos señales de progreso y retornar por último hito fiable al perder pose. Aplazar atlas/odometría de muelle hasta que un tramo pague su coste.

**Validación y aceptación.** V08 alcanza final, gira y retoma sentido inequívoco en un tramo. Un obstáculo conocido se rodea o se evita con motivo y ningún bucle infinito. La cobertura reporta tramos completados y pendientes. **Bloquea:** giro repetido sin progreso, colisión con zona desconocida o reporte de toda la costa sin mapa de cobertura comprobado.

## N18 — Integrar buscar, pescar, reanudar

**Objetivo y problema.** Cerrar el ciclo autónomo sin que conducción, cámara y caña compitan. **Depende de:** E09, P14, N16–N17. **Superficie:** supervisor/coordinador de pesca, pipeline de peces, patrulla y telemetría.

**Implementación.** Alternar `PATRULLA`, `PAUSA_OBJETIVO`, `PESCA`, `REVALIDAR_RUTA`. Ante candidato confirmado, soltar joystick, verificar detención y transferir autoridad al intento. Si hay captura, escape, rotura o indeterminado, reanudar solo tras HUD libre, línea recogida y hito/dirección recuperados. Usar marca temporal de intento/posición para descartar candidatos agotados o fallidos repetidos. Mantener una búsqueda de baja carga durante marcha y subir detalle al detenerse.

**Riesgos y alternativas.** Reanudar desde pose anterior después de rotar la cámara invierte lado de agua. Reconstruir tangente y dirección actual. Si fallo deja sedal o UI ambiguos, N19 gobierna; el primer perfil puede pausar y pedir rearme.

**Validación y aceptación.** V09 demuestra patrulla→detención→objetivo→captura confirmada→marcha y, en otro caso, intento fallido→salida segura→marcha o parada explicada. Solo un componente tiene control por transición. **Bloquea:** confundir objetivo viejo con uno nuevo, contar pez sin evidencia o marcha con línea o contacto activos.

## N19 — Recuperación y parada de sesión

**Objetivo y problema.** Evitar que desconexión, pausa del juego o cambio de orientación deriven en toque ciego. **Depende de:** guardas E01–E04 para diseño, N18 para integración. **Superficie:** watchdog, supervisor, lease de control, estados de UI y diagnóstico.

**Implementación.** Tipar EOF, feed estancado, orientación nueva, foco perdido, diálogo/cinemática, aplicación cerrada, STOP y fallos del actuador. Cancelar y liberar localmente en cuanto el lease venza; invalidar comandos y observaciones anteriores. Reingresar por estado reconocido con la caña verificada, sin asumir que el anterior intento llegó a término. Solo cerrar diálogos conocidos que tengan acción de salida inequívoca y sin efectos sobre cuenta/objetos. Presupuestar reintentos por causa, salida explícita cuando se agoten, con enlace al último intento sin fotos sensibles.

**Riesgos y alternativas.** La captura puede revocarse, la tablet bloquearse o el actuador seguir vivo sin conexión. Diferenciar reconexión de canal de permiso de actuación. Recuperación de bloqueo/desbloqueo/acceso a cuenta requiere operador.

**Validación y aceptación.** V09 reproduce fallos en marcha y recobrado, rotación, diálogo, obsolescencia de leases y STOP. No queda puntero activo ni se ejecutan comandos tardíos. Recuperables reanudan desde nueva observación, el resto pausa. **Bloquea:** liberación en Android no acreditada, estado persistido con puntero asumido limpio o reinicio en cascada.

## N20 — Energía y alimentación

**Objetivo y problema.** Sostener la sesión con comida permitida y preservar decisiones del usuario. **Depende de:** N19 y P10. **Superficie:** visión de recursos e IU, supervisor y política de consumo.

**Implementación.** Distinguir energía/hambre/indicador de bloqueo real por acciones, validando términos de UI en la tablet. Consultar solo en momento sin caña activa ni marcha. Permitir únicamente alimento/acción aprobada por configuración y verificable. Proteger contra consumo doble comparando estado y cantidad antes y después. Si comida no disponible, tipo desconocido o no se acredita cambio, detener con causa.

**Riesgos y alternativas.** Animaciones, prompts de sobreconsumo, alimentos valiosos y menús de compra. El primer perfil solo avisa y para. Nunca comprar ni confirmar un prompt genérico.

**Validación y aceptación.** V10 verifica bajo nivel con alimento permitido, normal, sin alimento, menú ambiguo y desconexión durante acción. Cada consumo validado mejora el indicador esperado o termina en revisión. **Bloquea:** segunda acción sin verificar la primera o un toque sobre compra/elemento no autorizado.

## N21 — Inventario y capacidad

**Objetivo y problema.** Evitar perder peces o realizar cambios irreversibles ante bolsa llena. **Depende de:** N19 y E07. **Superficie:** estado de bolsa/slots, política de inventario, supervisor.

**Implementación.** Reconocer bolsa llena y capturas afectadas; separar detección de menú de capacidad real. Verificar inventario solo en reposo. Implementar parada por capacidad como modo por defecto. Si se acuerda una acción reversible, limitarla a objetos/clases permitidos y verificar inventario y destino tras cada toque. Guardar resumen de cambios y razón de parada.

**Riesgos y alternativas.** OCR numérico, objetos equipados, redondeo de UI o inventario que cambia con recompensa. Con señal incierta, detener. Gestión destructiva por valor/especie queda fuera de la primera versión de patrulla.

**Validación y aceptación.** V10 cubre capacidad normal, bolsa llena, fallo de lectura y apertura de UI incorrecta. No se lanza cuando capacidad no verificable según política y no hay acciones irreversibles. **Bloquea:** descarte/venta sin autorización o pérdida de trazabilidad de una captura.

## N22 — Ejecutar prolongado con límites y evidencia de cobertura

**Objetivo y problema.** Demostrar continuidad con presupuesto explícito y capacidad de detener. **Depende de:** N18–N21. **Superficie:** supervisor, perfil de parada, monitoreo de recurso y sesión, registro de cobertura.

**Implementación.** Arrancar con ruta validada, límites de tiempo, distancia/sectores y capturas positivas, y máquina recuperable. Acotar temperatura/batería según medición bajo carga y condiciones de la sesión aprobada. Mantener salud de control y captura. Registrar piezas de cobertura, intentos y eventos de recursos. Liberar y cerrar al primero de los límites alcanzados, con resultado verificable. Escalar de un ciclo de retorno y otra sesión independiente al horizonte real que se quiera operar.

**Riesgos y alternativas.** Un tramo corto estable no demuestra isla completa ni toda la noche. Mantener límites conservadores y etiquetar zonas ensayadas. Considerar C/D solo ante causas cuantificadas que no soporta la topología elegida.

**Validación y aceptación.** V10 ejecuta un circuito de la ruta declarada con intentos confirmados y retorno, demuestra parada del presupuesto, simulación de fallo y una sesión autorizada que cubra el horizonte objetivo. Los consumos no crecen sin cota ni degradan el lazo fuera del presupuesto. **Bloquea operación desatendida:** autorización ausente, calor/recurso fuera de margen, zonas no mapeadas, recuperación insegura o no poder acreditar parada limpia.
