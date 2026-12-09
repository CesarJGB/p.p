# Informe de validación E03 — V02/V04

**Fecha:** 2026-12-08 (America/Monterrey)
**Rama:** `e03/estados-observables`
**SHA inicial:** `f26ea480305f45e566251536bee36ce2a190269b`
**SHA final:** commit de entrega (ver `git log -1` y el SHA remoto)
**Tablet:** Samsung Galaxy Tab S9 (SM-X810), ADB sobre Tailscale
**Perfil:** 1024×640, 12 FPS solicitados, 900 kbps

> Convención: todas las latencias de este informe son del **host**
> (`CLOCK_MONOTONIC`) o aritmética relativa de PTS. No se presentan como
> latencias efectivas de Android. El UP se registra como **enviado**, no
> confirmado por el receptor; la medición del receptor es E04/V03.

## 1. Resumen

| Bloque | Resultado |
| --- | --- |
| E01 físico (smoke de captura) | PASS: 7/7 comprobaciones; 93 frames observados, 113 decodificados, PTS verificado 113/113. |
| E01 físico (guard) | PASS: 13/13; frames vencidos bloqueados, EOF invalida el último cuadro, recuperación con sesión nueva, limpieza por `scid`. |
| E02 físico A/B | PASS: 15/15; `--no-record` deja 0 trabajo de imagen; producto no bloqueado; UP antes del vaciado. |
| E03 contrato/replay | PASS: 87/87 checks; `live_auto_03` → `indeterminate`, 1 terminal, 0 capturas. |
| E03 físico de estados | PASS: 8/8 transiciones reales; hoja de contactos y timeline. |
| E03 vivo | Parcial: `no_bite` y STOP cierran un terminal; recobrado completo no ejercitado (ver §6). |
| Regresiones | E00 PASS; E01 54/54; E02 48/48. |

## 2. E01 — smoke físico de captura

Comando:

```bash
PYTHONPATH=src .venv/bin/python scripts/e01_smoke_capture.py \
  --authorized --seconds 12 --size 1024 --fps 12 --bitrate 900000 \
  --serial <serial> --out artifacts/e01/smoke
```

| Medición | Valor |
| --- | --- |
| Resolución negociada | 1024×640 (H.264) |
| Frames vistos por el consumidor | 93 en 12 s (~7.75 fps efectivos; el escenario es estático y el encoder no emite a 12 fps) |
| Frames decodificados/publicados | 113 |
| Identidad PTS | `verified=113`, `missing=0`, `ambiguous=0`, `unmapped=0` |
| `recv_gaps_ms` | p50 0.023, p90 0.13, max 2488.69 (ráfagas + huecos de enlace) |
| `decode_gaps_ms` | p50 2.573, p90 4.229, max 2453.616 |
| Huecos de stream | 8, máximo 2488.69 ms |
| Keyframe / config | 1 / 1 |

Informe: [`smoke_report.json`](../artifacts/e01/smoke/smoke_report.json).

**Lectura:** la identidad PTS→cuadro es 100 % verificada y la geometría coincide
con el stream. Los huecos de recepción son del enlace/escena, no de una latencia
de Android. El percentil de `decode_to_consume` del smoke no se usa como edad de
frame: el consumidor relee el mismo slot latest-only muchas veces.

## 3. E01 — guard físico (vencido, pérdida, recuperación, limpieza)

Comando:

```bash
PYTHONPATH=src .venv/bin/python scripts/e01_physical_guard.py \
  --authorized --serial <serial>
```

| Comprobación | Resultado |
| --- | --- |
| Perfil 1024×640 | ✅ |
| Secuencia monotónica | ✅ |
| `recv_mono` y `decode_mono` monotónicos | ✅ |
| PTS no decreciente | ✅ |
| Identidad PTS verificada | ✅ |
| Transformación normalizada→píxel (acción 894,490; ROI dentro de 1024×640) | ✅ |
| Frame con edad > 0 s rechazado por `actionable_frame` | ✅ |
| Matar solo el server propio → EOF y `latest_frame=None` | ✅ |
| Acción bloqueada tras pérdida | ✅ |
| Recuperación con `session_id` nuevo y frame accionable | ✅ |
| Limpieza acotada al `scid` propio | ✅ |
| Sin servidores propios tras cerrar | ✅ |

| Medición | Valor |
| --- | --- |
| `recv_to_decode_ms` (muestra) | 1.1–11.1 ms |
| Detección de pérdida | 1.2–2.5 s (sondeo de 100 ms tras matar el server) |
| Estado tras pérdida | `eof`; `latest_after_loss=true` (no queda cuadro “fresco”) |

Se observó un servidor scrcpy ajeno en la tablet (PID externo) que cambió de PID
por su cuenta. El guard **no lo mató**: la limpieza se verificó por `scid` y por
los PIDs propios. Informe:
[`guard_report.json`](../artifacts/e01/physical_guard/guard_report.json).

## 4. E02 — A/B físico grabación vs `--no-record`

Comando:

```bash
PYTHONPATH=src .venv/bin/python scripts/e02_physical_ab.py \
  --authorized --serial <serial>
```

Dos pares en órdenes opuestos (A→B y B→A), misma escena, mismo perfil y un tap
benigno al suelo en el mismo instante relativo. El tap no abre menús ni compra
nada.

| Métrica | A grabación | B `--no-record` |
| --- | --- | --- |
| Frames guardados (par AB) | 107 | 0 |
| Directorio `frames/` | sí | no |
| Eventos JSONL | sí | sí |
| Llamada de productor p90 | 0.102 ms (AB) / 0.111 ms (BA) | 0.056 ms (AB) / 0.059 ms (BA) |
| Llamada de productor máx | 0.216 / 0.670 ms | 0.095 / 0.150 ms |
| `enqueue_to_written` p90 | 4.61 / 3.93 ms | — |
| `image_write_ms` p90 | ~2.4 ms | — |
| Cierre/vaciado | 14.69 / 9.76 ms | 1.07 / 1.19 ms |
| Diagnóstico completo | sí | sí (sin imágenes) |
| Descartes/errores E/S | 0 / 0 | 0 / 0 |
| UP antes del vaciado | sí | sí |

**Efecto del orden:** el delta de huecos de consumo p90 fue +147 ms en AB y
+3 ms en BA; es decir, **no hay una penalización consistente de la grabación**.
El productor no se bloquea y el UP programado no se desplaza. El cierre de A es
mayor porque vacía 107 JPEG, siempre **después** del UP.

Informe: [`ab_report.json`](../artifacts/e02/physical_ab/ab_report.json).

## 5. E03 — contrato, replay y frames reales

### 5.1 Verificador dirigido

```bash
PYTHONPATH=src .venv/bin/python scripts/e03_verify.py
```

**87/87 checks, 0 fallos.** Informe:
[`e03_report.json`](../artifacts/e03/e03_report.json).

Categorías cubiertas: persistencia/duplicados, HUD falso libre, prioridad de
recobrado, overlays, contradicciones, frame vencido, pérdida de vídeo,
expiración, cambio de sesión/geometría/época, acciones en estados opacos,
release enviado vs confirmado (incluido fallo de transporte), seis clases terminales, ledger de terminal único,
STOP con contacto, transición real de `_reel` (release + `TRANSITION`, sin captura), señales sobre frames reales, contratos estáticos y replay.

### 5.2 `live_auto_03`

```bash
PYTHONPATH=src .venv/bin/python scripts/e03_replay.py \
  artifacts/fishing/live_auto_03 --out artifacts/e03/live_auto_03_replay
```

| Dato | Valor |
| --- | --- |
| Eventos | 71 |
| SHA-256 de `events.jsonl` | `81e0b5d0b715f5a545dc188e30a4e6b7d71c0f274b863d01d68d0116176b9efe` |
| Etiqueta histórica | `caught` (preservada, no promovida) |
| Terminal | `indeterminate` (`insufficient_evidence`) |
| Terminales | 1 |
| Capturas confirmadas | 0 |
| Acciones sobre estado opaco | 0 |
| Reholds sobre el mismo `seq` | 16, marcados `denied_duplicate_frame` |
| Retract/recast | 0 |

### 5.3 Frames y timeline físicos

[`transitions_01/timeline.json`](../artifacts/e03/physical/transitions_01/timeline.json)
y [`contact_sheet.png`](../artifacts/e03/physical/transitions_01/contact_sheet.png).

| Frame | Estado | Evidencia |
| --- | --- | --- |
| 001 | `free_confirmed` | `hud_free=0.459` |
| 002 | `rod_equipped` | badge oculto; icono sin cambio |
| 003 | `rod_equipped` | igual, sin línea |
| 004 | `line_cast` | lanzamiento autorizado + caña oculta |
| 005 | `bite` | `bite_glow=0.213`; `similarity=0.433` |
| 006 | `reeling` | `bite_glow=0.242`; `similarity=0.632` |
| 007 | `reeling` | vista lateral; `similarity=0.197`; botón de recobrado |
| 008 | `free_confirmed` | `hud_free=0.460` |

El operador observó una captura real en este intento. Se guarda como
observación manual (`positive_source="operator_observation"`) y el terminal del
motor sigue `indeterminate` porque E03 no acredita el positivo. E07 es la fase
que debe aportar la señal positiva calibrada.

### 5.4 Sesiones vivas

| Sesión | Resultado |
| --- | --- |
| `live_attempt_e03c` | Línea adoptada; 30 s sin picadura → 1 terminal `no_bite`, 0 capturas, 0 toques. |
| `live_stop_e03` | STOP antes de lanzar → 1 terminal `indeterminate`, 0 capturas, sin contacto. |

Evidencia: [`live_attempt_e03c/`](../artifacts/e03/physical/live_attempt_e03c/),
[`live_stop_e03/`](../artifacts/e03/physical/live_stop_e03/).

## 6. Limitaciones de la evidencia

1. **Recobrado completo en vivo no ejercitado con el código E03.** Las ventanas
   probadas no tuvieron picadura; la política de recobrado es E04 y la
   picadura/enganche E05. No se fuerza una captura para aparentar cierre.
2. **Plantilla de picadura ausente** en el snapshot; el detector `detect_bite`
   no carga. E03 usa el brillo dorado del botón como señal de estado, sin tocar
   umbrales de E05.
3. **Flotador pálido/pequeño**: `detect_bobber` puede fallar; el modo manual
   adopta la línea sostenida solo para vigilar la picadura, sin autorizar gesto.
4. **Vista lateral** calibrada con una escena; E05/E06 deben ampliar.
5. **Rojo y JPEG**: positivo en vivo, no reproducido en un JPEG guardado;
   sensibilidad de compresión/tono. E06.
6. **Sin ejemplos físicos** de escape, rotura y overlay; clases y bloqueo
   validados offline con el contrato.
7. **Latencia**: no se midió el receptor Android; solo el envío del UP.

## 7. Veredicto

**E03 PASS** en contrato, replay, evidencia física de estados y cierre
conservador. Las limitaciones §6 son de percepción/recobrado (E04–E07) y están
documentadas; ninguna de las condiciones de aceptación de E03 queda violada por
la evidencia recogida.