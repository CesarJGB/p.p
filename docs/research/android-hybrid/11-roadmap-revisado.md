# Roadmap revisado

Se preservan los identificadores E00–N22. H01–H04 son experimentos nuevos y reversibles, sin convertirse en bloqueos de todo el proyecto. Las pruebas de actuación se ejecutan en app neutra o en entorno autorizado. Esta rama documenta exclusivamente. [Roadmap de 23 fases](https://github.com/CesarJGB/p.p/blob/def4c13f5f8551c430d52141e9ed4977284ebffe/docs/roadmap/09-roadmap-maestro.md)

| Trabajo | Orden y dependencias | Salida, reversión o abandono |
| --- | --- | --- |
| E00–E03 | Mantener evidencia publicada. Reusar `offline.py`, `video.py`, `recording.py`, `observable.py`, `state_vision.py`, el CLI y el ledger. | Reusar sus contratos al introducir otra fuente de cuadros. H01 implementaría adaptador con nueva identidad, dejando disponible el cliente actual. |
| E04 | Continuar la rama de Codex. Capturar informe V03, versión de app/helper y medición en receptor. Dueño único de entrada y política canónica. | Acreditar A/B y qué pasa si el receptor desaparece. Usar B solo si ofrece suficiente garantía y mejora frente a A. |
| **E05** | **Siguiente fase después de E04.** Picadura y enganche, usando el actuador acreditado. Etiquetar ventana, botón/anzuelo, negativos y primera vista lateral. | Una sola reacción por intento, margen medido, enganche observable. Preparar H01 en paralelo con captura pasiva/corpus. Si hay señal pobre, corregir detector antes de inferir causa de red. |
| E06 | Tensión, signos de modo y temporización Android. Comparar recobrado directo y con descarga. Preparar H02 si retardo/jitter sigue incumpliendo la ventana. | Baseline de E06/V05–V06 por modo. Localizar solo reflejo que falla por edad/red, con flag por perfil. |
| E07–E09 | Adelantar corpus E07 en paralelo con E04/E05, sin reclamar captura. E08 y E09 mantienen resultado positivo y repetitividad. | Terminal atribuido y evidencia positiva, fallo recuperado. La ubicación del runtime no cambia esta condición. |
| H01 | Desde E04 terminando, corpus offline y diseño. Captura local en sombra cuando haya turno de tablet. Adoptar MediaProjection solo con evidencia de calidad/edad y perfil de recursos. | APK de captura separada, prescindible. Revertir a scrcpy si permiso/vida útil o carga supera beneficio. |
| H02 | Tras E04, ventana E05/E06 y H01. Detector/gesto candidatos en app neutra, luego activación autorizada y una misión limitada. | C en el reflejo elegido. Usar B si H02 no gana o introduce incertidumbre. |
| P10–P14 / H03 | Adelantar diseño de track y servo, corpus y calibración. N15, P11 y P12 desembocan en P13/P14 según el roadmap. Probar el lazo local H03 tras caracterizar joystick y seguridad de CANCEL. P14 conserva E09. | Un servo intercambiable, adopción local por comparación base. No adelantar servo a caída si falta pista, mapa de retículo o semántica de cancelación. |
| N15–N18 / H04 | N15 de máscaras y costa puede estudiarse en paralelo. N16 y N17 validan patrulla y paradas antes de combinar con P14/E09 en N18. H04 mide inferencia/marcha sobre capacidades ya definidas. | Pasar a D por controlador concreto. Mantener costa/ONNX remotos o dinámicos si presupuesto térmico o FPS falla. |
| N19–N22 | Adelantar diseño de recuperación, leases y liberación en E04. Conservar gates de retorno, alimento/inventario, cobertura y duración. | Resuelta la pérdida, evitar reejecución de gestos. E completamente local solo si aparece una necesidad medible y se acredita la sesión sin VPS. |

## Especificación de la siguiente fase

E05 parte del SHA de E04, informe receptor V03 con error de pulso y pérdida, perfil acreditado, `FramePacket/geometry`, activos visuales autorizados o detector de referencia y corpus del botón/flotador. E05 entrega un detector con negativos y modos, un evento con ID por intento, las marcas desde el primer estímulo hasta la primera vista de recobrado, el margen y el contrato ante señales negativas u obsoletas. Preparar señales de resultado E07 en paralelo. H01 queda listo para explicar si una señal perdida se debe a compresión o edad. La política de E06 calibrará el recobrado una vez confirmado el enganche.

## Decisiones ante resultados inconclusos

- Si B tiene buen `UP` y el enganche llega tarde, cruzar H01/H02 con misma señal y política. Si el positivo nunca se identifica aun en imagen local, dedicar el siguiente ensayo a percepción.
- Si el servo remoto se satura igual que Android, corregir pose inicial, alcance/calibración o candidato del retículo. H03 no se declara aprobado por emitir más MOVE.
- Si desaparecen las ventajas con grabación deshabilitada o una red mejor, mantener la opción más simple que pase bajo la red peor que realmente se utilizará.
- Si un proveedor acelerado exige conversiones sin paridad, reducir frecuencia, dejar CPU o mantener VPS. Los escenarios raros no justifican un fork hasta aislar su causa.
