# Alternativas arquitectónicas

| Perfil | Percepción / decisión / toque | Beneficio esperado, sujeto a medición | Costes y comportamiento bajo fallo |
| --- | --- | --- | --- |
| **A** | Vídeo scrcpy y OpenCV/ONNX, política y DOWN/MOVE/UP en VPS. | Carga inferencial fuera de Android y máximo aprovechamiento de E01–E03. Fácil iterar y analizar. Puede bastar para fases lentas con un enlace estable. | Ventanas cortas expuestas a sesgo de edad, cola y dos trayectos. Tiempo DOWN/UP vulnerable a jitter. No armar si V03 no confirma cierre seguro. |
| **B** | A con ejecución y temporizador del gesto en Android. | Duración finita y menor variabilidad en UP, tolera caída entre DOWN y UP mientras el helper sobrevive. Cambio mínimo. | DOWN sigue llegando desde VPS, igual compresión y antigüedad. Agrega canal/adaptador, confirmación y watchdog. |
| **C** | Captura ROI, estado crítico y reflejos en Android. Visión pesada, misión y planificación en VPS. Toque único local. | Elimina ida/vuelta y codec del reflejo. Puede recuperar eventos pequeños y breves. Carga local acotada. | MediaProjection, permisos, ciclo de sesión y coste de copia. Exige concordancia entre estado local y objetivo remoto, y instrumentación propia. |
| **D** | C más seguimiento, servo, ONNX seleccionado y marcha reactiva Android. Gestión y estrategia VPS. | Joystick con observación reciente y reacción ante pérdida de pista/obstáculo. Menos datos vivos transmitidos y menor dependencia de una misión remota cuadro a cuadro. | Consumo, contención con el juego, contratos de modelos y más estados de recuperación. Desplegar por módulo según paridad y compuerta. |
| **E** | Captura, decisión, gestos, ruta, validación y diagnóstico en Android. | Sin VPS para operar una vez iniciada una sesión, si el juego y la app siguen accesibles y habilitados. | Complejidad alta, soporte del SDK/firmware, batería, almacenamiento, recuperación de proyección y dependencia del juego/red propia. Lo estratégico tolera VPS y la ganancia adicional de latencia frente a D es menor en el lazo ya local. |

## Caminos intermedios

| Experimento | Reuso y pregunta | Orden |
| --- | --- | --- |
| A afinado | Instrumentar cola y edad, enlace USB/local cuando exista y perfiles de resolución/bitrate, manteniendo reloj de E01. Distinguir red de limitaciones del detector. | Control A0/A1 de H01. |
| B con helper E04 | Pulso y cancelación finitos. Reusar scrcpy, política y fixture receptor. | Primera adopción, si pasa V03. |
| Imagen local en sombra | MediaProjection→ImageReader, ROI y eventos de paralelismo sin comandos nuevos. Comparar con la misma percepción por scrcpy. | H01, puede empezar con corpus offline. |
| Decodificar vídeo localmente | MediaCodec local para consumir el stream en el dispositivo, opcionalmente espejo remoto. Conserva degradación, ayuda a aislar el coste de red y evita reimplementar captura a costa de doble trabajo de codec. | Solo si ayuda a explicar el efecto de compresión/red en H01. |
| B + control remoto por pasos | En vez de MOVE continuo a ciegas, calibrar retículo con paso finito y confirmación fresca. | Referencia de P12–P14 cuando autorice la fase física. |
| C + detector de sondeo remoto | VPS infiere objetivo con edad conocida. Android revalida pista y ejecuta servo cuando hay visuales suficientes. Aceleración de ORT queda aislada. | H03 si la reacquisición y la asociación son fiables. |
| D reducido térmicamente | Modo dinámico entre objetivos, con inferencia más lenta de pez/costa o emplazamiento VPS. Desarmar, reconciliar y negociar nuevo lease antes de cambiar autoridad. | H04 cuando haya métricas sostenidas. |

**Selección.** Mantener A como control experimental y ruta de diagnóstico. B requiere prueba de receptor y pérdida. Evaluar C solo para señal cuyo tiempo de reacción o calidad de imagen quede corto, o para reducción comprobable de pérdida. D se limita a los controladores con beneficio medido. E queda como referencia hasta que autonomía sin VPS tenga una necesidad funcional y pueda sostenerse en Android. [Compuertas de adopción](10-plan-validacion-experimental.md)
