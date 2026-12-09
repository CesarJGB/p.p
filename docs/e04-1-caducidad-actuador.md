# E04.1 — Caducidad del actuador Android

**Estado:** PASS offline (24/24 comprobaciones). La corrección es pequeña y
focalizada: no rediseña `RecoveryPolicy`, no recalibra el recobrado y no
reactiva el backend A para autonomía. **No se utilizó la tablet, ADB, scrcpy ni
el juego.**

| Dato | Valor |
| --- | --- |
| Punto de partida obligatorio | `99d30b6a9ded8c8e9ac043238acc85ce37890089` |
| Rama | `p11/percepcion-autonoma-peces` |
| Helper | [`android/e04_touch/java/petit/e04/E04Touch.java`](../android/e04_touch/java/petit/e04/E04Touch.java) |
| Decisión pura | [`PulseValidity.java`](../android/e04_touch/java/petit/e04/PulseValidity.java) |
| Relación de relojes | [`src/petit/clock_sync.py`](../src/petit/clock_sync.py) |
| Actuador | [`src/petit/actuator.py`](../src/petit/actuator.py) |
| Verificador | [`scripts/e04_1_verify.py`](../scripts/e04_1_verify.py) |
| Evidencia | [`artifacts/e04/e04_1_report.json`](../artifacts/e04/e04_1_report.json) |
| Build offline | `artifacts/e04/build/e04touch.jar` (JDK 17 + Android SDK 35) |

## 1. Defecto corregido

`LocalAndroidActuator.begin_hold()` ya comprobaba el plazo en el VPS, pero el
protocolo `PULSE` de E04 no enviaba ningún límite temporal. El helper Android
recibía coordenadas y duración y ejecutaba `DOWN` sin poder saber si el comando
había caducado durante el transporte o mientras esperaba turno. Un `CANCEL`
tampoco podía retirar un `PULSE` que aún estaba pendiente.

## 2. Protocolo v2

```
E04 READY <token> <max_x> <max_y> <max_pulse_ms> <pid> <sdk> v2 \
    <max_clock_uncertainty_ms> <max_validity_lead_ms>
E04 PONG <uptime_ms> <active> <ping_id>
E04 ACCEPTED <id> <uptime_ms> <duration_ms> <expiry_uptime_ms>
E04 DOWN <id> <down_uptime_ms> <down_ok> <duration_ms>
E04 UP <id> <down_uptime_ms> <up_uptime_ms> <reason> <up_ok>
E04 CANCELLED <id> <pending|pending_stop|none>
E04 REJECT <id> <reason>
E04 BUSY <id>
E04 BYE <reason>

PULSE  <token> <id> <x> <y> <duration_ms> <expiry_uptime_ms> <uncertainty_ms>
CANCEL <token> <id>
STOP   <token>
PING   <token> <ping_id>
```

Cambios de seguridad:

1. **Sin campos de vigencia no hay tacto.** Un `PULSE` v1 (6 campos) recibe
   `REJECT -1 missing_validity`; un host antiguo no puede inyectar mediante el
   helper nuevo.
2. **Deadline absoluto en uptime Android.** No se envía un reloj del host ni se
   reinicia la duración al recibir. El helper compara `SystemClock.uptimeMillis`
   con `expiry_uptime_ms`.
3. **Doble comprobación.** Se rechaza al parsear y otra vez inmediatamente antes
   de `DOWN` (el comando pudo esperar detrás de un contacto activo o de un
   `inject` lento).
4. **Incertidumbre acotada.** El helper rechaza `clock_unverified` si la anchura
   del intervalo supera su límite y `validity_too_far` si el deadline cae fuera
   del sobre máximo.
5. **Cancelación de pendientes.** `CANCEL` retira el `PULSE` pendiente antes de
   que pueda iniciar contacto; `STOP`/EOF hacen lo mismo y liberan el contacto
   activo.
6. **ACK explícito y resultado conservador.** Un `REJECT expired` se traduce a
   `ExecutionStatus.EXPIRED` con `contact_state=UP`; nunca se declara contacto
   creado.

## 3. Relación entre relojes

No se comparan directamente los relojes monotónicos. El host hace tres
intercambios `PING`/`PONG` y, para cada uno, registra `t0` antes de escribir y
`t3` al leer la respuesta. El helper lee su uptime `a` en algún instante
`t2 ∈ [t0, t3]`. Si `android(t) = host(t) + theta`:

```
a - t3  <=  theta  <=  a + 1 ms - t0
```

La intersección de las tres muestras es un intervalo conservador; no presupone
un enlace simétrico. Se ensancha por deriva (`500 ppm` por defecto) y se
considera inválido si:

- no hay muestras o falta un `PONG`;
- la intersección es negativa (relojes/transporte inconsistentes);
- la incertidumbre supera `300 ms` (configurable).

El deadline Android que se envía usa el **límite inferior** de `theta`, de modo
que si Android aún no lo ha alcanzado, el host tampoco ha alcanzado su deadline.
Antes de escribir, el host exige que incluso la lectura Android más tardía
posible siga siendo anterior al deadline; si el margen lo absorbe la
incertidumbre, **se abstiene y no envía el `PULSE`**.

La relación está ligada al proceso/token del helper. Un reinicio, un token
nuevo o un `READY` sin `v2` obligan a sincronizar de nuevo; no se reutiliza un
offset viejo. Si la relación tiene más de `clock_sync_max_age_s` (30 s por
defecto), se vuelve a sincronizar antes del siguiente comando.

## 4. Garantías preservadas

- Duración máxima local (`max_pulse_ms`) y watchdog local intactos.
- Un solo contacto en vuelo y propietario exclusivo.
- `ACCEPTED`/`DOWN`/`UP` con uptime Android; `UP` local, no depende de un
  segundo mensaje del VPS.
- Liberación ante `STOP`/EOF; si el contacto estaba activo se inyecta `UP`.
- `CANCEL` de un contacto activo sigue esperando el `UP` real; un `CANCEL`
  pendiente devuelve `CANCELLED` y no crea contacto.
- Backend B sigue siendo el principal; el backend A no se habilita para
  autonomía.
- `RecoveryPolicy`, perfiles y calibración de recobrado no se modificaron.

## 5. Verificación offline

`scripts/e04_1_verify.py` tiene dos partes:

1. **Helper real en JVM.** Compila `E04Touch.java` + `PulseValidity.java` con
   stubs Android (`tests/e04_stub/java`) y ejecuta el protocolo por stdin. Los
   eventos inyectados se registran en el stub de `InputManagerGlobal`, por lo
   que se puede afirmar que **no hubo `DOWN`** en los rechazos.
2. **Host real + helper falso.** `LocalAndroidActuator` se conecta mediante el
   seam de test `spawn=` a un helper Python con origen de reloj desplazado,
   latencia `PONG` y retraso de ejecución configurables. Se prueban la
   intersección, la abstención por incertidumbre, la resincronización y la
   cancelación antes de `DOWN`.

Resultado: **24/24 PASS**. Escenarios cubiertos:

| Escenario | Resultado |
| --- | --- |
| Pulse fresco | `ACCEPTED` + `DOWN` + `UP completed`, duración local |
| Expiración al recibir | `REJECT expired`, cero `DOWN` |
| Deadline absorbido por incertidumbre | `EXPIRED` en host, ningún `PULSE` enviado |
| `PONG` con retardo amplio | `clock_uncertainty_too_large`, apertura fallida |
| Cancelar pendiente | `CANCELLED pending`, cero `DOWN`, `begin_hold` termina |
| `STOP` con contacto activo | `UP stop`, `BYE stop` |
| `CANCEL` sin pendiente y `PULSE` posterior con el mismo id | tombstone: `REJECT cancelled`, cero `DOWN` |
| `PULSE` v1 sin vigencia | `REJECT missing_validity` |
| Reloj no acreditado | `REJECT clock_unverified` |
| Vigencia fuera del sobre | `REJECT validity_too_far` |
| Relación de reloj obsoleta | resincronización (6 PING) antes del comando |

La verificación pura `PulseValidityCheck` añade 10/10 casos de frontera
(deadline exacto, expiry negativo, incertidumbre negativa, recheck de
ejecución).

## 6. Reproducir

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

JAVA_HOME=$HOME/tools/e04-sdk/jdk \
PYTHONPATH=src .venv/bin/python scripts/e04_1_verify.py

# Build Android local (sin tablet)
ANDROID_HOME=$HOME/tools/e04-sdk JAVA_HOME=$HOME/tools/e04-sdk/jdk \
  ./scripts/e04_build_android.sh
```

## 7. Limitaciones

- No se ejecutó en la tablet ni contra Petit Planet. Acredita el protocolo, el
  rechazo de comandos vencidos y la cancelación, no la reacción del juego.
- La incertidumbre real del enlace Tailscale no se midió en esta fase. En el
  helper falso se simularon retardos; el límite de 300 ms es una configuración
  conservadora, no una medición física nueva.
- El coste de tres `PING` al abrir el helper no se midió en hardware; en el
  host offline fue de decenas de ms con el helper local. En un enlace real hay
  que confirmar que la incertidumbre queda por debajo del límite y que el
  arranque sigue dentro de `startup_timeout_s`.
- La corrección no cambia la política de recobrado ni la ventana de tensión;
  esos siguen siendo E05/E06.
---

## Nota P14.1 — extensión v3 compatible

P14.1 añade `TRAJECTORY` (DOWN/MOVE/UP local) al mismo helper. El protocolo
`READY` pasa a v3 e incluye `max_trajectory_ms`/`max_points`; el host acepta
helpers v2 y v3. Los comandos `PULSE`, `CANCEL`, `STOP`, `PING` y las garantías
de deadline/reloj/liberación de E04.1 se conservan sin cambios. La ejecución
física sigue deshabilitada. Detalle en
[`p14-1-actuador-trayectorias.md`](p14-1-actuador-trayectorias.md).
