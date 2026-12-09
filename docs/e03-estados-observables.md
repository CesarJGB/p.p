# E03 — Estados observables y cierre conservador

**Estado:** PASS en contrato, replay y evidencia física de estados; integración
en vivo del recobrado **no ejercitada de extremo a extremo** (limitación
documentada, no bloqueante para E03). No se implementó E04 ni posteriores, no se
rediseñó la política de recobrado, no se recalibraron detectores de E05/E06/E07
y no se tocó `main`.

| Dato | Valor |
| --- | --- |
| SHA inicial (E02) | `f26ea480305f45e566251536bee36ce2a190269b` |
| Rama | `e03/estados-observables` |
| SHA final | el commit de entrega (un commit no contiene su propio hash) |
| Contrato | [`src/petit/observable.py`](../src/petit/observable.py) |
| Adaptador visual | [`src/petit/state_vision.py`](../src/petit/state_vision.py) |
| Replay | [`src/petit/e03_replay.py`](../src/petit/e03_replay.py) |
| Integración viva | [`src/petit/semiauto.py`](../src/petit/semiauto.py) |
| Verificador | [`scripts/e03_verify.py`](../scripts/e03_verify.py) |
| Informe V02/V04 | [`artifacts/e03/e03_report.json`](../artifacts/e03/e03_report.json) |
| Replay `live_auto_03` | [`artifacts/e03/live_auto_03_replay/`](../artifacts/e03/live_auto_03_replay/) |
| Evidencia física E03 | [`artifacts/e03/physical/transitions_01/`](../artifacts/e03/physical/transitions_01/) |
| Informe de validación | [`artifacts/e03/validation_report.md`](../artifacts/e03/validation_report.md) |

## 1. Alcance y defectos que corrige E03

La auditoría de E02 encontró que el estado del mundo y el resultado del intento
estaban mezclados. E03 separa ambos y corrige:

| ID | Defecto en el árbol E02 | Corrección E03 |
| --- | --- | --- |
| E03-A | `_reel()` ponía `outcome="caught"` cuando reaparecía el HUD de herramienta; `_result()` incrementaba `catches` con `idle_hud` o `catch_toast`. Un regreso a idle valía como captura. | El HUD libre solo cierra el minijuego y abre la ventana de resultado. La captura confirmada exige evidencia positiva acreditada por E07; E03 nunca la emite. |
| E03-B | Varias salidas de `attempt()` (`cast_cancelled`, `bite_timeout`, `stopped`, `cast_pkt is None`) retornaban sin añadir el intento al resumen ni cerrar resultado. | `AttemptLedger` abre un intento al entrar y toda rama llama a `_finalize_attempt()`; el `run()` final cierra cualquier intento abierto tras liberar el contacto. |
| E03-C | El recobrado decidía con `_is_idle()` y repetía hold/release sobre el mismo `seq`; `_auto_retract()` tocaba sin declarar estado ni comprobar sesión/geometría. | Toda acción declara estado previo, `frame_id`, `seq`, sesión, geometría, época, estado esperado y plazo. `UNKNOWN`, `TRANSITION` y `BLOCKED` no autorizan acciones; un frame repetido no habilita transición. |
| E03-D | `PREFLIGHT` solo esperaba el badge de herramienta; no distinguía mundo libre, caña equipada, línea lanzada ni minijuego. Si la línea ya estaba lanzada, la sesión esperaba una transición que nunca ocurriría. | `ObservableWorld` reduce señales a un estado único. `preflight()` adopta `LINE_CAST`/`BITE`/`REELING` observados y el modo manual adopta una línea sostenida tras 2 s **solo para vigilar la picadura**, sin autorizar gestos. |
| E03-E | El resultado se infería de idle/toast; no había clases separadas ni cierre único verificable. | `classify_result()` separa captura confirmada, escape, rotura, sin picadura, cancelación e indeterminado; el terminal se deriva de evidencia y el contador de capturas sale del ledger. |

## 2. Máquina de estados observables

`WorldState` es el estado del mundo; **no** depende del resultado del intento.

| Estado | Señal afirmativa mínima | ¿Acción autónoma? |
| --- | --- | --- |
| `FREE_CONFIRMED` | Badge de herramienta crema ≥ 0.20 y ausencia de línea/picadura/minijuego/overlay, en ≥ 2 cuadros únicos. | Sí (lanzar/retraer con declaración). |
| `ROD_EQUIPPED` | Badge oculto, icono de acción sin cambio, sin línea/minijuego, en ≥ 2 cuadros únicos. | Sí, solo para acciones declaradas. |
| `LINE_CAST` | Flotador/line visible, o resultado de un lanzamiento autorizado + continuidad de caña oculta sin HUD libre. | Sí, con declaración. |
| `BITE` | `bite_glow` del botón de acción ≥ 0.12 (o icono dorado si la plantilla existe). | Sí: hookset declarado, una vez. |
| `REELING` | Vista lateral, botón de recobrado, línea o tensión roja; el HUD genérico queda subordinado. | Sí: hold/release de la política vigente. |
| `TRANSITION` | Ventana abierta tras desaparecer el minijuego, o estado candidato aún sin confirmar. | **No.** |
| `BLOCKED` | Overlay/panel incompatible. | **No.** |
| `UNKNOWN` | Sin señal, frame vencido, stream perdido, identidad temporal inválida o señales contradictorias. | **No.** |

### 2.1 Prioridad de señales

Durante `REELING` mandan `reel_side_view`, `reel_button`, `reel_line` y
`red_tension`. Si el HUD genérico dice “libre” a la vez, se registra
`hud_free_vs_reel` como conflicto y **no** se cierra el minijuego ni se cuenta
una captura. Un HUD libre con línea o picadura tampoco produce
`FREE_CONFIRMED`; se registra el conflicto y gana la señal específica.

### 2.2 Persistencia y cuadros únicos

- `FREE_CONFIRMED`, `ROD_EQUIPPED` y `LINE_CAST` exigen `confirm_frames` (2 por
  defecto) cuadros con `frame_id`/`seq` distintos.
- `BITE` y `REELING` exigen una señal fuerte; no se exige una ventana fija que
  pudiera perder un evento corto.
- Un `frame_id`/`seq` repetido devuelve `duplicate=True`, no incrementa la
  racha, deja `actionable=False` y no puede completar una transición.
- Un frame con `time_valid=False`, `geometry_valid=False`, estado de stream no
  vivo o edad > `max_frame_age_s` se reduce a `UNKNOWN`; nunca se reutiliza como
  “fresco”.

## 3. Señales visuales y evidencia real

`StateVision` implementa el adaptador; no recalibra E05/E06/E07.

| Señal | Medición | Evidencia real |
| --- | --- | --- |
| `hud_free` | Fracción crema del badge (E01/E02). | 0.454–0.460 libre; 0.000 con caña/línea/minijuego. |
| `bite_glow` | Fracción amarilla en el botón de acción. | 0.00 en reposo; 0.21–0.36 en picadura real. |
| `action_similarity` | NCC del icono de acción contra `config/templates/action_idle.png`. | 0.92–0.93 en reposo/equipada; 0.43–0.63 en picadura/tensión; 0.20 en rojo. |
| `reel_side_view` | Brillo medio del 15 % superior + fracción de cielo. | 215/0.047 en vista lateral; 133–160/0.014–0.052 en tercera persona. |
| `reel_button` | Icono cambiado + brillo blanco del botón. | 0.21 de blanco en tensión; 0.06 en reposo. |
| `red_tension` | `detect_red_line` existente (E06), sin cambiar umbrales. | Positivo en vivo durante el intento físico; un JPEG guardado no lo reprodujo (ver limitaciones). |
| `blocking_overlay` | Oscurecimiento global conservador. | Sin ejemplo físico; contrato probado offline. |

La plantilla `action_idle.png` y las de picadura/tensión se capturaron de la
tablet y se guardan en `config/templates/`. El detalle de cada frame está en
[`timeline.json`](../artifacts/e03/physical/transitions_01/timeline.json).

## 4. Autorización de acciones

`ActionDeclaration` declara, para cada gesto:

- acción (`cast`, `hookset`, `hold`, `release`, `retract`, `recast`, `tap`,
  `stop`);
- estado anterior y estado esperado;
- `frame_id`, `seq`, `session_id`, `geometry_id`, `epoch_id`;
- `created_mono`, `deadline_mono`, `max_duration_s` y motivo.

`ActionGate` deniega:

| Condición | Resultado |
| --- | --- |
| Estado `UNKNOWN`/`TRANSITION`/`BLOCKED` | `denied_opaque` / `denied_transition` |
| Snapshot no accionable | `denied_state` |
| `frame_id`/`seq` repetido | `denied_duplicate_frame` |
| Plazo vencido | `denied_expired` |
| Frame distinto del observado | `denied_stale_frame` |
| Sesión, geometría o época cambiadas | `denied_session` / `denied_geometry` / `denied_epoch` |
| Estado declarado ≠ observado | `denied_state_mismatch` |
| Estado esperado opaco | `denied_expected_state` |

`release` y `stop` son acciones de seguridad: se permiten incluso con estado
opaco, porque soltar es la respuesta segura. Su resultado se registra como
`release_confirmation="sent"` y `release_confirmed=false`. **Enviar el UP no
prueba que Android lo recibió**; la medición del receptor pertenece a E04/V03.

## 5. Resultados conservadores

`AttemptOutcome` tiene seis clases terminales:

| Clase | Evidencia requerida |
| --- | --- |
| `confirmed_catch` | Señal positiva **acreditada por E07** (`positive_accredited=True` y `E07_POSITIVE_ACCREDITED`). E03 la mantiene desactivada. |
| `escaped` | Señal explícita de escape. |
| `line_broke` | Señal explícita de rotura. |
| `no_bite` | Ventana de picadura agotada sin picadura. |
| `cancelled` | Cancelación del intento antes del enganche. |
| `indeterminate` | Cualquier otro caso: STOP, error, desconexión, ventana sin evidencia, evidencia contradictoria o positivo no acreditado. |

Reglas conservadoras:

- Idle HUD, desaparición del minijuego y toast genérico **no** son captura.
- Escape + rotura simultáneos → `indeterminate` (no se elige uno).
- Positivo sin acreditación E07 → `indeterminate` con razón
  `positive_not_accredited_by_e07`.
- Un intento tiene **exactamente un** terminal; un segundo `finish()` se ignora
  y se cuenta como `duplicate_terminals`.
- Los contadores se derivan del ledger: `catches`, `escapes`, `line_breaks`,
  `no_bite`, `cancelled`, `indeterminate`, `terminals`,
  `one_terminal_per_attempt`.

## 6. Integración en vivo

`SemiAutoFisher` usa el contrato en:

- `preflight()`: confirma mundo libre o adopta un estado ya en curso.
- `_wait_manual_cast()`: observa `LINE_CAST`/`BITE`/`REELING`; en manual, una
  caña sostenida ≥ 2 s se adopta como línea provisional **solo para vigilar la
  picadura**.
- `_wait_bite()`: usa el icono dorado existente o, si la plantilla no está
  disponible, el `bite_glow` del botón como señal de estado; no cambia los
  umbrales de E05.
- `_reel()`: el minijuego termina cuando el mundo vuelve a `FREE_CONFIRMED`, no
  cuando un frame suelto parece idle; al terminar libera, entra en `TRANSITION`
  y abre la ventana de resultado. Conserva la política de hold/release y los
  tiempos existentes.
- `_result()`: observa una ventana de 6 s, clasifica con `classify_result()` y
  registra `toast_candidate` sin promoverlo a captura.
- `_press()`/`_release()`: declaran y autorizan DOWN; el UP se registra como
  enviado. `_auto_retract()` se bloquea en estados opacos.
- `run()`: libera el contacto, cierra el intento abierto si lo hay y solo
  después vacía el grabador.

## 7. Validación

### 7.1 Verificador dirigido

[`scripts/e03_verify.py`](../scripts/e03_verify.py): **87/87 checks**, 0 fallos.
Cubre:

- persistencia con cuadros únicos y bloqueo de transición por duplicado;
- HUD falsamente libre con línea/picadura/minijuego; overlays; señales
  contradictorias;
- frame vencido, stream perdido, tiempo/geometría inválidos;
- expiración, cambio de sesión/geometría/época, frame viejo, duplicado;
- acciones autónomas denegadas en `UNKNOWN`/`TRANSITION`/`BLOCKED` y release/stop
  permitidos;
- release “sent” ≠ “confirmed”, y un fallo de transporte se registra como `failed`, no como enviado;
- las seis clases de resultado y el ledger de terminal único;
- señales reales sobre los 8 frames físicos;
- STOP con contacto activo: UP enviado y un terminal;
- transición real de `_reel`: al desaparecer el minijuego libera, entra en
  `TRANSITION` y registra el UP como enviado, sin captura;
- contratos estáticos del código vivo;
- replay de `live_auto_03` y de trazas sintéticas para `no_bite`, `cancelled`,
  `stopped`, `error` y positivo no acreditado.

### 7.2 `live_auto_03`

Replay derivado en
[`artifacts/e03/live_auto_03_replay/`](../artifacts/e03/live_auto_03_replay/):

- 71 eventos, SHA-256 `81e0b5d0…b9efe`;
- etiqueta histórica `caught` **preservada**, no promovida;
- terminal único `indeterminate` (`insufficient_evidence`);
- 0 capturas confirmadas;
- 0 acciones sobre estados opacos;
- 16 reholds históricos sobre el mismo `seq` marcados como
  `denied_duplicate_frame` (el contrato E03 no los habría permitido).

### 7.3 Evidencia física de estados

[`transitions_01`](../artifacts/e03/physical/transitions_01/) contiene 8 frames
reales de la tablet (SM-X810, 1024×640, 12/900k) y
[`contact_sheet.png`](../artifacts/e03/physical/transitions_01/contact_sheet.png):

| Frame | Estado observado | Evidencia |
| --- | --- | --- |
| `001_free_idle` | `free_confirmed` | `hud_free=0.459` |
| `002_rod_equipped` | `rod_equipped` | badge oculto, icono sin cambio |
| `003_aim` | `rod_equipped` | igual, sin línea |
| `004_line_cast` | `line_cast` | lanzamiento autorizado + caña oculta |
| `005_bite_gold` | `bite` | `bite_glow=0.213` |
| `006_tension_icon` | `reeling` | icono cambiado, `similarity=0.632` |
| `007_reeling_red` | `reeling` | vista lateral + botón + tensión |
| `008_result_free` | `free_confirmed` | `hud_free=0.460` |

El operador observó una captura real durante este intento. E03 la conserva como
**observación manual para E07** y mantiene el terminal del motor en
`indeterminate`. No se inventa evidencia positiva.

### 7.4 Sesiones vivas E03

- `live_attempt_e03c`: línea adoptada, 30 s sin picadura → un terminal
  `no_bite`, 0 capturas, 0 eventos táctiles.
- `live_stop_e03`: STOP antes de lanzar → un terminal `indeterminate`, 0
  capturas, sin contacto activo.
- La sesión de recobrado completo con el código E03 no llegó a ejecutarse: los
  peces no picaron en las ventanas probadas. La política de recobrado es E04 y
  la picadura/enganche E05; no se fuerza una captura para “cerrar” E03.

### 7.5 Regresiones

| Fase | Resultado |
| --- | --- |
| E00 | PASS (26/26, informe previo) |
| E01 | 54/54 PASS offline |
| E02 | 48/48 PASS offline |
| E03 | 87/87 PASS |

## 8. Criterios de aceptación

| Criterio | Resultado |
| --- | --- |
| El HUD libre no incrementa capturas sin evidencia positiva | ✅ Código y tests; `catches` solo desde terminal acreditado. |
| Un cuadro duplicado no habilita una transición | ✅ `duplicate` no avanza racha; gate lo deniega. |
| Una acción no usa sesión/geometría/cuadro vencidos | ✅ Gate + tests de expiración/cambio. |
| STOP libera el contacto | ✅ Release siempre permitido; probado con contacto activo. |
| Todo intento tiene terminal | ✅ Ledger + cierre en todas las ramas + `run()` finally. |
| Como máximo un terminal por intento | ✅ Segundo `finish` ignorado y contado. |
| No hay acciones autónomas en estados desconocidos | ✅ Denegadas en `UNKNOWN`/`TRANSITION`/`BLOCKED`. |
| `live_auto_03` deja de ser captura exitosa | ✅ `indeterminate`, 0 confirmadas. |

**Veredicto:** E03 **PASS** en contrato, replay, evidencia física de estados y
cierre conservador. Queda como limitación la ejecución en vivo completa del
recobrado con el nuevo código; pertenece a E04/E05 y no se simula aquí.

## 9. Limitaciones y trabajo pendiente

1. **Plantilla de picadura ausente.** `research/MaaPetit/.../bite_icon.png` no
   está en el snapshot; `detect_bite()` no puede cargar la plantilla. E03 usa el
   `bite_glow` del botón como señal de estado, sin cambiar los umbrales de E05.
   E05 debe restaurar/calibrar la plantilla y validar la ventana.
2. **Flotador blanco/pequeño.** `detect_bobber()` está calibrado para un flotador
   naranja; el flotador real de estos frames es pálido y a veces no se detecta.
   Por eso el modo manual adopta una línea sostenida solo para vigilar; no se
   autoriza ningún gesto con esa adopción.
3. **Vista lateral heurística.** `reel_side_view` usa el brillo del tercio
   superior; calibrado con una escena. E05/E06 deben validarlo con más escenas,
   brillo y oclusión.
4. **Línea roja y JPEG.** `detect_red_line` fue positivo en vivo, pero un JPEG
   guardado del mismo instante no lo reprodujo; la compresión/tono delgada es
   sensible. E06 es la fase que debe medir esta señal, no E03.
5. **Sin ejemplos físicos de escape, rotura ni overlay.** Las clases y el
   bloqueo se validan offline con el contrato y trazas sintéticas; no se
   presentan como hechos del juego.
6. **Latencia.** No se presentan latencias del host como latencias efectivas de
   Android. El UP se registra como enviado, no confirmado por el receptor.
7. **Recobrado en vivo.** No se completó un intento con recobrado bajo el código
   E03; la política de recobrado no se rediseñó (E04).

## 10. Reproducir

```bash
# Verificador dirigido E03 (offline)
PYTHONPATH=src .venv/bin/python scripts/e03_verify.py

# Replay de live_auto_03
PYTHONPATH=src .venv/bin/python scripts/e03_replay.py \
    artifacts/fishing/live_auto_03 --out artifacts/e03/live_auto_03_replay

# Timeline y hoja de contactos con los frames físicos
PYTHONPATH=src .venv/bin/python scripts/e03_physical_states.py

# E01 físico: identidad, vencido, pérdida, recuperación y limpieza
PYTHONPATH=src .venv/bin/python scripts/e01_physical_guard.py \
    --authorized --serial <serial>

# E02 físico A/B (grabación vs --no-record, ambos órdenes)
PYTHONPATH=src .venv/bin/python scripts/e02_physical_ab.py \
    --authorized --serial <serial>
```