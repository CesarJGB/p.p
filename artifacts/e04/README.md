# Evidencia E04 / V03

Este directorio contiene el paquete de evidencia de E04. No incluye modelos,
pesos, capturas nuevas del juego ni registros con identificadores personales.

## Contenido

| Ruta | Qué es |
| --- | --- |
| `e04_report.json` | Salida del verificador dirigido E04 (offline, 82 checks). |
| `validation_report.md` | Informe de validación, criterios y veredicto. |
| `build/e04-neutral.apk` | App neutra instrumentada usada en V03. |
| `build/e04touch.jar` | Helper local Android usado por el backend B. |
| `build/SHA256SUMS` | Hashes de APK y jar medidos. |
| `physical/ab_01/` | A/B principal: 40 pulsos por backend + STOP/EOF. |
| `physical/ab_01/android_events_a.jsonl` | Eventos Android originales de A (DOWN/UP/CANCEL). |
| `physical/ab_01/android_events_b.jsonl` | Eventos Android originales de B. |
| `physical/ab_01/host_trace_a.jsonl` | Llamadas del VPS a A, en reloj del host. |
| `physical/ab_01/host_trace_b.jsonl` | Llamadas del VPS a B. |
| `physical/transport_loss_a/` | Pérdida del socket de control A con pulso activo. |
| `physical/ab_load_01/` | A/B con carga de diagnóstico en el host. |
| `physical/ab_load_a_delay/` | A-only con carga y espera de 40 s para capturar eventos tardíos. |
| `physical/policy_01/` | Política canónica real + backend B + percepción sintética; hookset 1100 ms, recobrado 450 ms. |
| `regressions.txt` | Salida final de los verificadores E01–E04. |

## Relojes

- `android_events_*.jsonl`: `event_time_ms` es `MotionEvent.getEventTime()` en
  Android; `uptime_ms` es el callback. La duración efectiva es la diferencia de
  `event_time_ms`.
- `host_trace_*.jsonl`: `*_mono` es `CLOCK_MONOTONIC` del VPS. No se mezcla con
  el uptime Android.
- `helper_to_app_down_ms` solo existe para B y usa exclusivamente reloj Android.

## Reproducir

Ver [`../../docs/e04-actuador-recobrado.md`](../../docs/e04-actuador-recobrado.md).
El script `scripts/e04_measure_ab.py` reinicia la app neutra entre backends y
exige una única sesión scrcpy. No ejecutar dos instancias.

## Nota sobre A

El backend A no libera el contacto al perderse el socket de control
(`transport_loss_a`): el escenario se conserva como evidencia del fallo y A no
está habilitado para uso autónomo. No se ocultó ni se reintentó hasta obtener
un resultado favorable.