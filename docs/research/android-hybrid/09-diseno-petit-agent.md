# Diseño conceptual de Petit Agent

## Tres construcciones incrementales

1. **Helper E04 solo.** Reutilizar el temporizador y la app neutra de medición cuando se publiquen. Definir envío/recepción, STOP y un perfil finito para B.
2. **APK de observación.** Activity de consentimiento, foreground service de captura, ImageReader, pool de cuadros/ROIs, detectores y telemetría. Funciona en sombra. H01 puede hacerse sin modelos ONNX y sin canal de toque.
3. **APK + helper.** Incorporar protocolo de objetivo y watchdog, conectar al actuador E04 auditado. C primero. Añadir inferencia, servo y marcha como módulos habilitados por perfiles, con métricas y reversiones. Una APK monolítica no aporta valor al piloto.

```mermaid
flowchart TD
  VPS["VPS: objetivos, perfiles y diagnóstico"] --> Gate["Android: sesión, lease y arbitraje"]
  Capture["MediaProjection y cuadro actual"] --> Vision["ROI, estado y modelos habilitados"]
  Vision --> Gate
  Gate --> Helper["Helper táctil: deadline, cancelar e inyectar"]
  Helper --> Game["Juego o app neutra"]
  Game --> Capture
  Gate --> Events["Telemetría y confirmaciones"]
  Events --> VPS
```

## Autoridad y estado

El dispositivo posee el lease efectivo y el reloj de ejecución. La APK reduce observaciones con semántica compatible a E03. La salida de una inferencia lleva referencia de cuadro y vigencia, sin escribir directamente en el actuador. Si varias señales se contradicen, prevalecen bloqueo y salida segura. Captura, inferencia, control y diagnóstico tienen presupuestos independientes. Mantener últimas observaciones y limitar un trabajo de inferencia pendiente por modelo. Guardar anillo corto de eventos con retención finita y agregar salud de equipo. Vigilar temperatura, FPS/intervalo de captura, CPU/GPU cuando estén disponibles, pérdidas de muestras y memoria.

El watchdog que vence un contacto opera en helper y no depende de inferencia, vídeo ni cola de métricas. La pérdida de IPC y la muerte del helper son fallos distintos. Si una muerte abrupta no deja prueba de liberación, bloquear un nuevo lease hasta verificar la inactividad del contacto o rearmar bajo supervisión. Un cambio de configuración, captura, orientación o backend separa época y requiere verificación. [Contratos de toque](04-control-tactil-y-reflejos-locales.md)

## Protocolo v1 propuesto

Canal fiable autenticado y versionado para control de misión, con telemetría/imagen en flujo acotado aparte cuando convenga. TLS de aplicación o identidad equivalente, credencial de agente por dispositivo y alcance restringido en la red privada. Autenticación y expiración también entre APK y helper. Acciones fuera del perfil, de otro dispositivo o con configuración no acreditada se rechazan. H01 puede comenzar con JSONL local, sin servicio remoto nuevo.

| Mensaje | Campos principales y responsabilidad |
| --- | --- |
| `HELLO` / `CAPABILITIES` | `protocol`, `device_id` seudónimo, `boot_id`, `session_id`, capacidades/captura/actuador, modelo y hashes, estado de contacto, referencias del reloj, versión de app/build. El VPS verifica compatibilidad. |
| `ARM` / `LEASE_GRANTED` | `request_id`, `mission_id`, `geometry_id`, hash de perfil, operaciones, intentos y duración máximos. Android emite `lease_id` y vencimiento local. Renovación con token de generación y límites. |
| `GOAL` | `message_id`, secuencia por lease, `attempt_id`, objetivo discreto («vigilar línea», «apuntar a este track», «seguir tramo hacia hito»), restricciones, referencia de observación o desafío local vigente. Se rechaza si perfil/estado previo no coincide. |
| `OBSERVATION` / `DEVICE_STATE` | `frame_id`, `seq`, fuente, epoch, `geometry_id`, tamaño/crop/rotación, marcas de reloj, calidad, estado visual, salud térmica/rendimiento/permiso y contadores. Enviar eventos críticos con ID y limitar imágenes. |
| `ACCEPTED`, `INJECTED`, `OBSERVED` / `RESULT` | Correlación por `message_id`, `gesture_id` o `attempt_id`, resultado y su evidencia. Aceptación, envío a Android y efecto visual son estados distintos. Un resultado indeterminado conserva incertidumbre. |
| `HEARTBEAT`, `CANCEL`, `STOP` | Heartbeat por lease/seq. CANCEL acota intento, STOP desarma. Terminal confirma estado de contacto o indica desconocido. Prioridad frente a nuevas órdenes y telemetría. |
| `STATE_SYNC` | Snapshot actual, último terminal y ledger acotado por IDs. Al reconectar se sincroniza estado, con proyección y contacto reconciliados, y se emite lease nuevo tras autorización. |

Los mensajes incluyen versión y ámbito. Android calcula límites con su monotónico y la vigencia de un lease/desafío local generado antes del comando. Un TTL que empieza al recibir el mensaje solo limita tiempo posterior y no acredita la edad de cola. Para B con observación VPS, mapear tiempo/dispositivo con incertidumbre acotada o usar una ventana corta de desafío emitido por Android y abortar en casos dudosos. Nunca restar relojes monotónicos crudos de sistemas distintos. E01 preserva el PTS. Su conversión sigue siendo un problema distinto.

Deduplicar por lease, generación y `message_id`, contabilizando reenvíos como consulta de resultado. Una operación nueva con orden vencido, incompatible o sin confirmación de efecto previo queda rechazada. Persistir solo terminales críticos y contador necesario durante recuperación. Poner una cola separada y finita para eventos, con descargas de diagnóstico subordinadas a los plazos. Un overflow de eventos imprescindibles invalida el intento con causa.

## Cuando se cae Tailscale o el VPS

| Estado | Respuesta |
| --- | --- |
| Observación sin misión | Sigue en sombra si el consentimiento vive, retención limitada, sin comandos. |
| B en pulso | El helper termina o cancela por máximo local aunque el VPS desaparezca. Tras interrupción, no reanuda pulso automáticamente. |
| C/D con misión activa | Al detectar pérdida o vencer heartbeat/lease, rechazar nuevos contactos y acciones peligrosas. Frenar, cancelar/liberar con semántica acreditada y pasar a pausa. El piloto no completa una tarea de larga duración sin supervisor. El tiempo entre heartbeat y detección es medido en H04. |
| Proyección o geometría perdida | Pausa y contacto resuelto, tanto con red presente como ausente. Android puede requerir nuevo consentimiento tras `onStop`. |
| Vuelve la conexión | Intercambiar estado actual, recuperar evidencia por ID, reconciliar contacto y mundo visible. Un nuevo objetivo requiere nuevo lease. Se descartan comandos viejos. |

Futuras misiones offline explícitas solo bajo política/alcance autorizados y después de N19/N22, con presupuesto finito local y parada probada. [Red directa y DERP](https://tailscale.com/docs/reference/connection-types) · [MediaProjection](https://developer.android.com/media/grow/media-projection)
