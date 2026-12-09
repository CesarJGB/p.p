# E04 — Informe de validación

**Veredicto: PASS de E04** en política única, actuador medible y V03 física.
Backend B (local Android) seleccionado y habilitado; backend A (scrcpy remoto)
**no habilitado para autonomía** por no liberar ante pérdida de enlace y por su
error de duración en pulsos cortos. No se acredita captura de juego: eso
pertenece a E05–E08. La corrección posterior de caducidad del protocolo PULSE
(E04.1) se valida por separado en
[`../../docs/e04-1-caducidad-actuador.md`](../../docs/e04-1-caducidad-actuador.md)
y [`e04_1_report.json`](e04_1_report.json); no modifica las mediciones físicas de
este informe.

| Campo | Valor |
| --- | --- |
| Fecha | 2026-12-08 (America/Monterrey) |
| Rama | `e04/actuador-recobrado` |
| SHA inicial obligatorio | `6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf` |
| Commit E03 incorporado | `381e74c` (cherry-pick test-only de `7e87054`) |
| SHA final | ver `git rev-parse e04/actuador-recobrado`; se registra también en el commit de entrega |
| Remoto | `origin` → `git@github.com:CesarJGB/p.p.git` |
| `main` | no modificado |

## 1. Entorno físico

| Dato | Valor |
| --- | --- |
| Dispositivo | Samsung Galaxy Tab S9 (`SM-X810`, `gts9pwifixx`) |
| Android | 16 / SDK 36 / `BP4A.251205.006` |
| Pantalla física | 1752×2800, densidad 340 |
| Enlace | ADB sobre Tailscale; `tailscale ping` 260 ms en la comprobación de contexto |
| Captura | scrcpy 5.0.1, 1024×640, 12 fps, 900 kbps |
| App receptora | `petit.e04.neutral` (propia, instrumentada, debuggable) |
| Helper B | `petit.e04.E04Touch` bajo `app_process`, UID shell |
| Sesión | una sola sesión scrcpy; app reiniciada entre backends; sin otro proceso de control |

## 2. Comprobaciones ejecutadas

| Comprobación | Resultado |
| --- | --- |
| `scripts/e04_verify.py` | **82/82**, 0 fallos |
| `scripts/e01_verify.py` | 54/54, PASS |
| `scripts/e02_verify.py` | 48/48, PASS (un check estático adaptado a `RecoveryPolicy`; comportamiento intacto) |
| `scripts/e03_verify.py` | 87/87, PASS |
| `scripts/e04_measure_ab.py` A/B 40 pulsos/backend | 40/40 contactos cerrados por backend |
| STOP/CANCEL y EOF B | sin contacto activo |
| `scripts/e04_policy_physical.py` (política real + B + percepción sintética) | hookset 1100 ms, recobrado 450 ms, 0 contactos |
| Pérdida de socket A | contacto activo; A deshabilitado |
| Carga de diagnóstico | B p95 1,0 ms; A degradado |

Comandos:

```bash
PYTHONPATH=src .venv/bin/python scripts/e04_verify.py
PYTHONPATH=src .venv/bin/python scripts/e01_verify.py
PYTHONPATH=src .venv/bin/python scripts/e02_verify.py
PYTHONPATH=src .venv/bin/python scripts/e03_verify.py
PYTHONPATH=src .venv/bin/python scripts/e04_measure_ab.py \
  --serial <serial> --count 40 --durations 80,140,200,300,450 \
  --out artifacts/e04/physical/ab_01 --tests
```

## 3. Resultado A/B principal

40 pulsos por backend, duraciones 80/140/200/300/450 ms. La duración efectiva
sale de `MotionEvent.eventTime` UP−DOWN en la app neutra; no del reloj del VPS.

| Métrica | A scrcpy | B local |
| --- | --- | --- |
| Error absoluto p50 | 4,5 ms | 0,0 ms |
| Error absoluto p90 | 98,0 ms | 0,0 ms |
| Error absoluto p95 | 98,05 ms | **1,0 ms** |
| Error absoluto máximo | **123,0 ms** | **1,0 ms** |
| Overshoot máximo | 123,0 ms | 1,0 ms |
| Contactos sin UP | 0/40 | 0/40 |
| Helper→app (Android) p95 | no medible | 0,0 ms |
| Host llamada→ACK p50 / p95 | 0,4 / 0,8 ms | 351,7 / 463,0 ms |

Pulsos cortos: A pidió 80 ms y ejecutó 175–178 ms (suelo práctico ~173–178 ms);
B ejecutó 80–81 ms. A pidió 140 ms y ejecutó 173–206 ms; B 140 ms exactos.

## 4. Seguridad

| Escenario | A | B |
| --- | --- | --- |
| STOP con pulso de 1500 ms, UP/CANCEL a los 150 ms | UP; 172 ms Android; sin contacto | CANCEL ACK; 518 ms Android; sin contacto |
| Pérdida de enlace con pulso activo | **sin UP; contacto activo**; nueva inyección `rejected`; recuperación externa `input tap` → `accepted` | EOF de stdin → UP; 515 ms Android < máximo local 1200 ms; sin contacto |

La pérdida de enlace de A se midió cerrando su socket de control. El contacto
quedó abajo, no hubo UP y el dispositivo rechazó un DOWN nuevo hasta el tap
externo de recuperación. Es evidencia de fallo, no un mecanismo de seguridad.

## 4.1 Traza física de la política

[`physical/policy_01/`](physical/policy_01/) no es una captura de juego: usa la
política canónica y el backend B reales con observaciones sintéticas
REELING→FREE. En Android el primer pulso duró **1100 ms** (no el heartbeat de
450 ms), el segmento siguiente **450 ms** y un tercero se cortó a **183 ms** al
pasar a libre; 3 holds, 3 releases, terminal `minigame_ended` y 0 contactos
activos. Es la comprobación física de F04 y del
cierre de contactos de la política.

## 5. Vídeo y diagnóstico

- `ab_01`: 226/343 cuadros; gaps p50 ~170 ms, p95 ~210 ms; máximos 373/879 ms;
  0/3 congelaciones >500 ms; duplicados 0,305/0,545 (incluye escena estática).
- Respuesta visual al DOWN p95 440/501 ms; al UP p95 373/370 ms. Es pipeline
  VPS+scrcpy, no latencia de inyección.
- Carga de diagnóstico `ab_load_01`: B p95 1,0 ms; A p95 126,9 ms, máximo
  495 ms, 28/30 pulsos emparejados en la ventana. Prueba focal A-only
  `ab_load_a_delay`: p95 59,9 ms, máximo 72 ms. La carga no movió a B; A fue
  variable y peor.

## 6. Evidencia original

| Fichero | Contenido | SHA-256 |
| --- | --- | --- |
| [`e04_report.json`](e04_report.json) | verificador E04 82/82 | `32ffa71a87f0…` |
| [`physical/ab_01/ab_report.json`](physical/ab_01/ab_report.json) | A/B 40 pulsos + STOP/EOF | `acea8d1e39a6…` |
| [`physical/ab_01/android_events_a.jsonl`](physical/ab_01/android_events_a.jsonl) | DOWN/UP/CANCEL Android A | `a089184516a3…dfae` |
| [`physical/ab_01/android_events_b.jsonl`](physical/ab_01/android_events_b.jsonl) | DOWN/UP/CANCEL Android B | `eb98cfb2eb94…c6ad` |
| [`physical/transport_loss_a/ab_report.json`](physical/transport_loss_a/ab_report.json) | pérdida de socket A | `f9874d9f1a31…` |
| [`physical/ab_load_01/ab_report.json`](physical/ab_load_01/ab_report.json) | carga de diagnóstico | `2719e3b18192…` |
| [`physical/ab_load_a_delay/ab_report.json`](physical/ab_load_a_delay/ab_report.json) | A-only con espera de 40 s | ver fichero |
| [`physical/policy_01/policy_report.json`](physical/policy_01/policy_report.json) | política real + B + observación sintética | `a52161dcf5c6…` |
| [`physical/policy_01/android_events.jsonl`](physical/policy_01/android_events.jsonl) | eventos Android de la traza de política | `0b9fc7be4049…` |
| [`regressions.txt`](regressions.txt) | salida de E01–E04 en la corrida final | `869beb1f26a9…` |
| [`build/SHA256SUMS`](build/SHA256SUMS) | APK y jar del helper | ver fichero |

Las trazas `host_trace_a/b.jsonl` conservan las llamadas del VPS por separado.
Los ficheros de carga de diagnóstico no se conservan (temporales); el informe
guarda el número de líneas y las métricas. No se presentan como evidencia
capturas del juego nuevas ni pesos/modelos.

## 7. Criterios de aceptación

| Criterio | Resultado |
| --- | --- |
| Una única política ejecutable | ✅ `RecoveryPolicy`; `ReelController` lanza y los scripts de apuntado no recobran |
| Temporización efectiva medida en Android | ✅ 40 pulsos/backend, `MotionEvent` UP−DOWN |
| Comparación A/B objetiva documentada | ✅ `ab_01` + informes |
| STOP y pérdida no dejan contactos (backend seleccionado) | ✅ B STOP/EOF sin contacto |
| A no queda habilitado si falla | ✅ pérdida A deja contacto; A deshabilitado |
| Sin reholds sobre frames vencidos/duplicados | ✅ política + verificador + E03 |
| Enganche no interrumpido por heartbeat | ✅ prueba determinista + traza física 1100 ms |
| Garantías E03 conservadas | ✅ 87/87 |
| Pulsos acotados y resultado explícito | ✅ `max_pulse_ms`, ACK/`delivery`, watchdog |

## 8. Limitaciones declaradas

1. No hubo captura de juego con el nuevo recobrado. La evidencia es de app
   neutra; E05/E06/E08 deberán acreditarla.
2. B tiene ACK de DOWN tardío (~0,35 s p50 en el host) y CANCEL remoto de
   ~180 ms; el máximo local es la garantía, no el deadline del host. E06 debe
   decidir si la tensión cabe o requiere detección local.
3. Los perfiles 1,10 s / 450 ms / 140 ms son provisionales y no reglas del
   juego.
4. A se conserva solo como comparador/diagnóstico; no debe usarse autónomamente.
5. La carga de diagnóstico extrema mostró variabilidad de A y una ventana de
   lectura incompleta; se declara tal cual, sin convertirla en una tasa.

**Veredicto:** **PASS de E04**. La entrega no acredita una captura ni sustituye
la calibración de E05–E07.