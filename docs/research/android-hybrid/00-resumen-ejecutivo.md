# Resumen ejecutivo

Conviene mover a Android **el trabajo cuyo resultado vence antes de que el VPS pueda observar y actuar con margen**. La primera ganancia que merece aislarse es la duración del contacto, objetivo de E04. La siguiente candidata es una captura local de regiones pequeñas con reflejos de picadura y tensión. El apuntado merece un controlador independiente de su lugar de ejecución. Una vez calibrado el joystick y cruzada la comparación, es el candidato más sólido para un bucle local continuo.

| Pregunta | Respuesta |
| --- | --- |
| **1. ¿Trasladar procesamiento?** | Sí, de forma selectiva y progresiva. Validar B en E04. Adoptar C si una ruta local aporta margen o precisión reproducible. D se introduce por controlador, empezando por el apuntado cuando esté listo. |
| **2. ¿Qué resuelve?** | B reduce la exposición de la duración de DOWN/UP a la red. C elimina codificación, transmisión de vídeo, decode H.264 y retorno de control del bucle visual local. La latencia restante incluye composición, adquisición, detector, inyección y respuesta del juego. |
| **3. ¿Qué reconocimiento mejora?** | Mayor oportunidad de observar picadura y cambio de botón, sedal delgado y sus colores, retículo/centro y movimiento de sombras. La calidad de imagen puede mejorar. Un cuadro local reciente sigue exigiendo un detector calibrado y un juego que emita cuadros a esa cadencia. |
| **4. ¿Qué queda en el VPS?** | Planificación, ruta por hitos, recuperación de alto nivel, OCR pesado, entrenamiento/evaluación, diagnóstico, almacenamiento, tablas de configuración y los ONNX de sondeo mientras su port no gane la comparación. |
| **5. ¿Cuál es el mínimo medible?** | Actuador de pulso finito de E04, con app neutra que observe recepción y STOP. Mínimo perceptivo posterior: MediaProjection + ImageReader en sombra, dos ROIs y eventos temporales, comparados con el mismo detector por scrcpy. |
| **6. ¿Qué se puede reutilizar?** | Contratos E01–E03, captura de diagnóstico scrcpy v5.0.1, la semántica de lote de MaaTouch, OpenCV y ORT CPU. De MaaPetit, reutilizar como diseño la separación entre localizar/clasificar retículo, seguimiento y servo, y la separación de máscaras. Para los pesos se verificaron grafos de referencia en CPU y queda pendiente acreditar procedencia y paridad del binario de uso. |
| **7. ¿Qué aporta a pesca y patrulla?** | En pesca, observaciones más recientes para enganchar, descargar tensión y corregir la caída. En patrulla, frenar y mantener carril con observaciones actuales. El VPS puede elegir tramo y administrar cobertura. La habilidad de navegar se demuestra en N15–N18 con contraste de obstáculos y recuperación. |
| **8. ¿Arquitectura recomendada?** | B como base inmediata si pasa E04, C como primer objetivo híbrido y D selectivo para apuntado y seguridad de marcha. El sistema mantiene una autoridad táctil única por lease y vuelve a pausa segura cuando pierde imagen, geometría o autorización. |
| **9. ¿Qué evidencia falta?** | Tiempo efectivo Android de DOWN/UP y pérdida, ventana real de cada señal, comparación reciente A/B/C por p50/p90/p95, precisión por escena y modo, error de caída, FPS/jank del juego, memoria, energía y estabilidad térmica. Los 207 ms y 700 ms históricos son referencias de otro perfil y medición. |
| **10. ¿Qué sigue después de E04?** | **E05 — Picadura y enganche observable.** Cerrar el receptor y seguridad de E04, medir ventana de señal y margen de E05. En paralelo, preparar corpus E07 y un piloto de captura en sombra. Si B cumple duración y falla oportunidad de reacción, habilitar el ensayo C antes de cerrar E06. |

## Qué define el éxito

La unidad para pesca es un evento visual **oportunamente observado** que causa un evento de entrada recibido, dentro de una ventana acreditada. Para apuntado el resultado es la **caída observada** del flotador respecto del objetivo, con denominadores de adquisición, cancelación, lanzamiento y éxito. Para patrulla, cubrir hitos y parar dentro de tierra acreditada en curvas u obstáculos.

El primer gasto de ingeniería se acota a obtener esas comparaciones. Los proveedores acelerados, navegación avanzada y un agente completamente local se habilitan con evidencia adicional. [Auditoría](01-auditoria-arquitectura-actual.md) · [Experimentos y compuertas](10-plan-validacion-experimental.md) · [Roadmap](11-roadmap-revisado.md)
