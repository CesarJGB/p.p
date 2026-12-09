# Riesgos, licencias y limitaciones

## Límites de operación

El [aviso de juego limpio de HoYoverse, 1 de diciembre de 2026](https://planet.hoyoverse.com/en-us/news/detail/167485), incluye scripts y herramientas que simulan acciones entre las conductas prohibidas cuando afectan el juego limpio. La autorización de ADB o MediaProjection se refiere al dispositivo. Para pruebas de actuación se usa app neutra, simulación y un entorno de juego expresamente autorizado si existe. La investigación se limita a la pantalla visible y a control externo documentado. No requiere memoria, modificación del cliente, alteración de la red del juego ni evasión. Se preservan sesiones activas de otros procesos. La [política de uso de accesibilidad de Google Play](https://support.google.com/googleplay/android-developer/answer/10964491?hl=en) agrega restricciones de distribución que hacen inapropiado basar el agente autónomo en ese servicio.

| Riesgo | Evidencia o exposición | Mitigación y respuesta |
| --- | --- | --- |
| CPU/GPU y temperatura | Juego, capturador y modelos compiten. Incluso el análisis en CPU usa parte del presupuesto de memoria y ancho de banda. | Captura ROI, hilos acotados, inferencia a cadencias por fase, calor/jank y PSS por ventana. Si empeora, desactivar exports y bajar cadencia opcional, degradar a VPS en reposo o pausar. |
| Consumo de batería | Uso continuo de pantalla, Wi-Fi, compositor y aceleradores. Con carga cambia el estado térmico. | Medir mAh/Wh y estado de carga en bloques. Registrar temperatura/ambiente y límites de pausa, acotar sesiones por presupuesto. |
| Revoke o reinicio | MediaProjection actual requiere consentimiento por sesión. El helper shell depende de versión/sesión y proceso. | `onStop`, watchdog local, heartbeat y reconciliación. Prueba de muerte y reinicio en neutro con contacto activo. Acreditar soporte en cada actualización de Android/One UI. |
| Toque accidental | DOWN viejo, mezcla de escritores, UP que equivale a lanzamiento, falso HUD, retículo engañoso. | Identidad geométrica/epoch, propietario único, STOP prioritario, pruebas de cancelación y terminal indeterminado si no puede verificarse. |
| Permisos/hardware | API privada shell, cambios en MediaCodec/driver y compatibilidad ABI. | Usar API pública para captura, adaptar helper mínimo, fijar SHA/binario nativo y repetir V03/H01 con cada firmware o versión importante. |
| Privacidad/canal | Pantalla y logs pueden contener UID de juego, chat, notificaciones, IDs de sesión o credenciales. | App individual cuando esté disponible, retención breve, recortar/anonimizar evidencia, secreto por sesión, canal autenticado, endpoints acotados y sin shell remoto. No subir trazas en bruto. |
| Modelos o plantillas fuera de dominio | Cambios de UI, idioma, render, HDR, dimensiones, señales de rareza. | Hash, corpus fijo y holdout por sesión. Devolver desconocido ante contradicción. Cambio de UI es motivo para revalidar. |
| Deriva de alcance | App monolítica, fork o dependencia de NPU prematuros hacen más lento cada cambio. | Gating por experimento y opción de desmontar cada adaptador. Conservar resultado de V03 y reuso E01–E03. |

## Procedencia y redistribución

| Activo | Régimen identificado | Decisión documental |
| --- | --- | --- |
| p.p | El snapshot no declara LICENSE, según NOTICE y árbol auditado. | Cambios documentales propios. Si el titular decide distribuir un binario o aceptar código de terceros, revisar términos de cada dependencia y política de licencias del repo. |
| MaaPetit | Código AGPL-3.0-only. Avisos de terceros conservan derechos de modelos, imágenes y componentes. | Referenciar diseño y archivos por URL/SHA. Copia o modificación de código exige evaluación del régimen aplicable. Separar un proceso no establece por sí solo una conclusión de licencia. |
| Pez / costa / retículo ONNX | Archivos exactos del upstream inspeccionados. No se encontró en el aviso principal una licencia explícita individual para esos tres pesos ni cadena de datos de entrenamiento. | Inventario con hashes. Antes de empaquetar, obtener aclaración de procedencia/redistribución. Si no es viable, conservar pesos de uso autorizado fuera de la APK, o entrenar con datos de procedencia propia. El smoke no publica pesos. |
| Plantilla de picadura y material del juego | El aviso atribuye el icono a XXB GPL-3.0 y distingue derechos de las imágenes del juego. | Usar corpus autorizado y detector/plantilla de procedencia documentada. E03 informa plantilla ausente. |
| scrcpy y MaaTouch | Apache-2.0 en los SHA consultados. | Mantener avisos aplicables y registrar cambios de los builds distribuidos. Preferir una capa pequeña sobre componentes mantenidos. |
| MaaFramework y ALAS | LGPL-3.0 para MaaFramework y GPL-3.0 para ALAS, según revisiones documentadas. | Referencias de diseño. Auditar obligaciones si la decisión cambia a enlazado/redistribución. |
| ORT/OpenCV/LiteRT, OCR y QNN | ORT MIT. OpenCV y LiteRT Apache-2.0 para versiones consultadas. MaaCommonAssets MIT y procedencia PaddleOCR Apache-2.0 del OCR de referencia. Paquetes QNN/firmware/plugins requieren verificación de sus términos. | Inventario por versión, build y activo. No trasladar permisos OCR a los tres pesos de pesca. Fijar licencias y hashes de artefactos nativos antes de publicar otro tipo de entregable. |

[NOTICE p.p](https://github.com/CesarJGB/p.p/blob/3c828a462f4f050deb0082b248195833c41b18e9/NOTICE.md) · [Avisos MaaPetit](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/THIRD_PARTY_NOTICES.md) · [Licencia MaaPetit](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/LICENSE) · [AGPL-3.0, texto](https://spdx.org/licenses/AGPL-3.0-only.html) · [QNN EP](https://onnxruntime.ai/docs/execution-providers/QNN-ExecutionProvider.html)

## Límites de la evidencia

- E04 estaba en curso según el encargo. No se encontró un SHA, informe receptor ni commits/PR E04 publicados al corte. El protocolo propuesto depende del resultado de V03, incluido el control si muere la sesión. La instalación E04 citada por el operador no acredita el receptor.
- La prueba de modelos fue una inferencia CPU offline con su huella y forma. No acredita accuracy, eficiencia energética, compatibilidad de QNN ni comportamiento con GPU compartida o versión Android. Los modelos efectivos del VPS se compararán por hash.
- El origen del timestamp, la cadencia de ImageReader, la compatibilidad de la proyección de una app y el mapeo de Android requieren prueba en el equipo objetivo. Diferenciar game FPS y FPS de captura.
- La mejora visual y los límites de error, duración, energía y temperatura son hipótesis o compuertas de diseño. El corpus E03 y mediciones históricas se mantienen como punto de comparación, con su alcance.
