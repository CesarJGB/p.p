# Matriz de distribución de procesamiento

«Dinámica» significa cambiar perfil en un estado neutro acreditado con nuevo lease y geometría. «Ambos» indica productor/consumidor o implementaciones de referencia y destino, con una autoridad efectiva por intento.

| Componente | Ubicación inicial → objetivo | Razón y criterio de cambio |
| --- | --- | --- |
| Captura de análisis | VPS recibe H.264 → Android adquiere ROI sin codec | Reducir edad y pérdida de señales cortas si H01 pasa. |
| Captura diagnóstica | Ambos | El VPS recibe stream/miniaturas opcionales y captura local puede detener exportación bajo carga. No bloquea reflejos. |
| Reloj, historia de marcos, proyección | Ambos | Android es autoridad de deadline, pantalla/transformación y salud de captura. VPS conserva correspondencia de fuentes y evidencia. |
| Preprocesamiento, HUD y bloqueo | VPS → Android para ROIs críticas | Frescura para revocar. Detectores y replay en ambos para paridad. Resultados remotos de otras fuentes observan, no autorizan toques durante C/D. |
| Detección de picadura/enganche | VPS en E05 → Android si H02 logra margen | Ventana breve, coste bajo de patrones/ROI. Revisión de precisión sigue en VPS. |
| Reconocimiento de tensión, modo e hilo | VPS en E06 → Android selectivo | Ventana de liberación y colores sensibles. Persistencia por timestamps, modo desconocido pausa. |
| Política/timing de toque | VPS decide, Android agenda en B → Android refleja en C/D | Un dueño, lease, rechazo de vencidas y final independiente del jitter. |
| Detección ONNX de sombra | VPS → dinámica | Cadencia moderada bastaría en búsqueda si geometría y edad son compatibles. Pasar a Android para reacquisición durante apuntado si H03 dice que es crítico. |
| Seguimiento de pez y retículo | Ambos para calibrar → Android | Frames recientes y feedback continuo. Localizador y clasificador de retículo se evalúan por separado. |
| Servo de cámara y joystick | VPS por pasos → Android condicionado | La fase y la edad del error determinan el control. Deben mejorar el MOVE efectivo y las caídas útiles. |
| Confirmación de caída, captura, escape o rotura | Ambos | La observación tardía se conserva en Android, el ledger canónico puede cerrar en VPS con señal válida de E07. Detener recobrado en dispositivo según señales acreditadas. |
| OCR y resultados de HUD | VPS primero | Operación episódica. Recorte y bloqueo básico local. OCR local eventual solo si una confirmación requiere plazo estricto y pasa H04. |
| Segmentación costa/suelo y máscara de riesgo | VPS N15 → dinámica | A baja frecuencia, transmitir descriptores con TTL. Si no hay evidencia fresca mientras se mueve, el detector de seguridad se vuelve local o se para. |
| Flujo óptico, marcha corta, freno | VPS lento/N16 → Android si H04 | Efecto inmediato de pérdida y obstáculos, más importante que planificar un mapa. Conservar referencias en VPS. |
| Rutas, hitos, sentido y cobertura | VPS | Objetivos discretos. Persistir progreso, ordenar tramos, buscar recursos o retorno sin exigir revisión de cada MOVE. |
| Recuperación y watchdog | Ambos | Android libera y frena, VPS diagnostica y decide reinicio. Sin replay automático de gestos pendientes. |
| Energía del juego, alimentación e inventario | VPS orquesta → Android verifica | Operaciones lentas con evidencia de inicio/fin y deduplicación en N20/N21. Gating local impide toque sobre interfaz no esperada. |
| Temperatura, memoria y FPS | Android mide, VPS agrega | Degradación adaptativa de detector/telemetría. Menos frecuencia opcional antes de perder garantías de latencia del gesto. |
| Configuración, corpus y replay | VPS | Versionado reproducible, anotación, análisis multiintento y comparación. Copia verificada del perfil activo en Android. |

## Patrulla costera

En N15, construir dos máscaras distintas, agua profunda para peces y agua extendida/espuma más muelle para borde de navegación. Estimar tierra conectada con margen de incertidumbre. La etiqueta `other` sola no prueba transitabilidad. En N16, seguir un tramo y mantener el agua a un lado, con campo de distancias y tangente. En Android, corregir joystick de marcha con pose visual corta y parar si agua, borde u obstáculo envejecen. VPS recibe hitos, actualiza cobertura y decide cambio de tramo. N17 añade muelles/extremos con regreso a una referencia observada en pantalla. N18 arbitra buscar → parar → pescar → reobservar hito → retomar sentido. Falsas barreras, cámara que gira, avatar oculto y transitabilidad bajo espuma son casos del corpus. [Roadmap N15–N22](https://github.com/CesarJGB/p.p/blob/def4c13f5f8551c430d52141e9ed4977284ebffe/docs/roadmap/06-plan-patrulla-costera.md) · [MaaPetit: patrulla](https://github.com/CesarJGB/p.p/blob/7d5930c4398a6c0d80e55cdd9be22997785846b0/docs/research/maapetit-fishing/03-navegacion-y-patrulla-costera.md)

Un criterio geométrico para caminar: el margen a la zona no acreditada debe superar el desplazamiento estimado por edad de la observación más plazo de parada, con incertidumbre y medida en el mismo plano de imagen. Cuando la escena no admite esa estimación conservadora, frenar. Ayuda tanto en VPS como local. H04 mide margen, porcentaje de tiempo útil, paradas correctas, contactos resueltos y cobertura.
