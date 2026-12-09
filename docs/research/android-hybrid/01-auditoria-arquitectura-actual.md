# Auditoría de la arquitectura actual

## Ruta de una reacción

```mermaid
flowchart TD
  Render["Juego y compositor Android"] --> Codec["Superficie virtual, MediaCodec H.264"]
  Codec --> Transport["Socket de vídeo, ADB y Tailscale"]
  Transport --> Decode["Cola de paquetes, PyAV y BGR"]
  Decode --> Vision["Último cuadro, detector y estado E03"]
  Vision --> Intent["Política de gesto y validación de plazo"]
  Intent --> Control["Socket de control, ADB y Tailscale"]
  Control --> Input["Transformación e inyección Android"]
  Input --> Result["Juego recibe entrada y presenta respuesta"]
```

| Etapa | Implementación y efecto | Evidencia |
| --- | --- | --- |
| Captura/codec | `ScrcpyClient.start` sube y lanza scrcpy-server v5.0.1 con `app_process`, abre vídeo/control por un forward de ADB, negocia resolución y parámetros. Android compone a una superficie, el codec produce paquetes. `max_fps` limita la emisión y la escena puede resultar en menos cuadros únicos. | [Cliente](https://github.com/CesarJGB/p.p/blob/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf/src/petit/scrcpy.py#L222-L299), [servidor](02-captura-local-android.md) |
| Transporte/decode | `_net_loop` distingue cabecera de sesión/config/media, lee payload completo y registra recepción. `FrameGrabber` encola paquetes para mantener referencias H.264 y `H264Decoder` asocia PTS verificado y convierte a BGR. La cola admite 120 elementos por omisión y ejerce backpressure cuando llena. El consumidor ve un único cuadro publicado, aunque socket, codec y cola ya hayan retenido otros. | [Recepción](https://github.com/CesarJGB/p.p/blob/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf/src/petit/scrcpy.py#L418-L467), [cola](https://github.com/CesarJGB/p.p/blob/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf/src/petit/video.py#L762-L892) |
| Percepción | `StateVision` reúne señales de HUD, botón, flotador y recobrado, con trabajo por fase. E03 usa brillo/plantilla para picadura según disponibilidad. ONNX de pez y retículo vive en `vision.py`. El segmentador costero es un modelo de referencia medido y existe en MaaPetit. En el recobrado canónico E03 los tres ONNX no constituyen una cadena por cuadro. | [StateVision](https://github.com/CesarJGB/p.p/blob/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf/src/petit/state_vision.py#L69-L193), [visión](https://github.com/CesarJGB/p.p/blob/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf/src/petit/vision.py) |
| Decisión | E03 conserva estado único y ledger. La declaración une frame/seq/sesión/geometría/época, estado previo, esperado y plazo. Se deniega si hay bloqueos, transición, obsolescencia o reuso indebido. E02 saca JPEG/overlay/disco de este camino. | [E03](https://github.com/CesarJGB/p.p/blob/7e87054cc1c5bcfacdec21cdb50d18141ef243b4/docs/e03-estados-observables.md), [E02](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/docs/e02-diagnostico-asinc.md) |
| Actuación y resultado | E03 convierte a coordenadas de geometría activa y `sendall` entrega al socket. El servidor usa el mapeo de pantalla y envía eventos al sistema de entrada. El retorno de envío es una marca VPS. La ventana hasta el primer cambio observable añade el despacho, muestreo del juego, render y captura. | [Envío](https://github.com/CesarJGB/p.p/blob/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf/src/petit/scrcpy.py#L515-L599), [liberación](https://github.com/CesarJGB/p.p/blob/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf/src/petit/semiauto.py#L587-L640) |

## Tiempos que importan

- **Edad al actuar** = recepción efectiva del gesto en Android menos instante de contenido de la observación que lo autorizó. En A hacen falta un reloj común verificado o un intervalo con incertidumbre. E01 comprueba identidad de PTS, no su offset frente al VPS. Su guarda basada en `now-decode_mono` evita reutilizar cuadros sin nueva publicación pero admite un cuadro viejo que acaba de salir de una cola. La deriva frente a PTS relativo mide acumulación, no edad absoluta. [Contrato temporal](https://github.com/CesarJGB/p.p/blob/08cdce76992f485bec9b4cfcb8dc04e619a31d77/docs/e01-captura-reloj-cuadros.md)
- **Reacción visual** = primer instante en que la señal existe en la imagen de referencia → evento táctil recibido. Desglosar espera del primer frame, captura/composición, codec, enlace, colas, conversión, reconocimiento/decisión, transporte de control y despacho Android. **Respuesta visible** añade consumo del juego y presentación de la consecuencia. **Duración efectiva** = UP o CANCEL recibido menos DOWN recibido. Medir las tres por separado.
- **207 ms RTT** es la mediana histórica (176–222 ms), no dos tramos conocidos ni un mínimo para cada acción. En una reacción remota viaja vídeo en una dirección y control en la otra. Su aporte puede ser de orden RTT en un escenario simétrico, con colas independientes y ráfagas. Basta un hueco de cuadros para dominar la latencia aunque el ping sea bueno.
- **Identidad PTS en E03.** 113/113 cuadros publicados verificados en el smoke, 93 consumidos en 12 s. Ocho huecos de stream, máximo de recepción ~2,489 ms. En V01 físico la muestra recepción→decode fue 1.1–11.1 ms y pérdida observada 1.2–2.5 s con sondeo manual. No se atribuyeron por separado esos huecos a escena, encoder o enlace. E02 A/B de grabación deja p90 del productor por debajo de 0.12 ms y UP precede al vaciado. [Informe E03](https://github.com/CesarJGB/p.p/blob/7e87054cc1c5bcfacdec21cdb50d18141ef243b4/artifacts/e03/validation_report.md)
- **Captura histórica a 1024×640, 12 fps solicitados y 900 kbps.** 7.2–12 fps, intervalo p50 124 ms y p90 335 ms, deriva relativa −20 a 100 ms. Toque a cambio visible ~700 ms con sondeo de 50 ms y animación. Se midió con la arquitectura previa al contrato E01. Históricamente `screencap` raw tardó ~229 ms al dispositivo y ~40 s para transferir a ese enlace. [Resultados históricos](https://github.com/CesarJGB/p.p/blob/3c828a462f4f050deb0082b248195833c41b18e9/docs/04-resultados.md)

## Evidencia y límites

| Tema | Confirmado | Pregunta abierta |
| --- | --- | --- |
| Resultado de pesca | Operador observó una captura en la secuencia E03. El motor conservó `indeterminate`. El viejo `live_auto_03` tiene un terminal y cero capturas confirmadas. E03 valida transiciones y contrato con 87/87 en el HEAD publicado. | E07 acredita captura, escape y rotura, E08 comprueba atribución al motor. |
| Liberación | E03 distingue envío fallido, envío correcto y recepción sin confirmar. Al perder sesión/stream se invalidan acciones. Un UP intentado tras fallo del socket sigue sin garantía. | E04/V03 mide eventos en receptor y compara remoto/local. Código e informe E04 sin publicación al corte, prueba de instalación mencionada por el operador. |
| Apuntado | `_auto_cast` valida estado y ejecuta hold/release por tiempo. No recibe un `target_id` ni usa la posición de retículo para autorizar la caída. Un experimento anterior obtuvo ~0.2 px/px en horizontal con saturación y errores de 200–310 px. | Calibrar ambos ejes, cruzamientos, desplazamiento de cámara e inicio/fin del gesto. La latencia puede agravar el error, pero el cierre visual es la capacidad ausente. [`_auto_cast`](https://github.com/CesarJGB/p.p/blob/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf/src/petit/semiauto.py#L788-L810) |
| Calidad visual | Rojo observado en vivo y ausente en una captura JPEG de evidencia. Flotador pálido y plantilla ausente limitan reconocimiento. | No se ha aislado cuánto corresponde a H.264, escala, carta de color, anotación o JPEG. Probar imágenes emparejadas antes de cambiar umbrales. |
| Coste | VPS 6 vCPU: pez 34 ms p50/42 ms p90 históricos. Segmentación 15–18 ms p50 reportados. Retículo sin latencia publicada. | Desglosar preproceso, inferencia y postproceso con carga y versión reproducible. Android carece de medición para estos tres modelos. |

Picadura→enganche, rojo→liberación y corrección de joystick son rutas sensibles a la cola. Diagnóstico, OCR de resultado una vez guardado el frame, selección estratégica de tramo y edición de configuración toleran procesamiento remoto. El clasificador de HUD y geometría tiene una parte local cuando autoriza o revoca contactos rápidos. [Distribución](08-matriz-distribucion-procesamiento.md)
