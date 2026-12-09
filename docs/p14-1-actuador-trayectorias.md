# P14.1 — Extensión del actuador Android: trayectorias DOWN/MOVE/UP

**Estado:** compilado y verificado offline. **Ejecución física deshabilitada.**
No se usó la tablet, ADB, scrcpy ni el juego.

| Dato | Valor |
| --- | --- |
| Helper | [`android/e04_touch/java/petit/e04/E04Touch.java`](../android/e04_touch/java/petit/e04/E04Touch.java) |
| Contrato host | [`src/petit/actuator.py`](../src/petit/actuator.py) → `LocalAndroidTrajectoryActuator` |
| Contrato portable | [`src/petit/trajectory.py`](../src/petit/trajectory.py) |
| Verificador | [`scripts/p14_1_actuator_verify.py`](../scripts/p14_1_actuator_verify.py) |
| Informe | [`artifacts/p14-1/actuator/p14_1_actuator_report.json`](../artifacts/p14-1/actuator/p14_1_actuator_report.json) |
| Resultado | 19/19 comprobaciones |

## 1. Principio

E04.1 implementa un `PULSE` finito: DOWN, espera local y UP. P14.1 necesita
DOWN/MOVE/UP con una trayectoria acotada. La extensión **reutiliza el mismo
proceso, token, reloj Android, lector, propietario y caminos de
CANCEL/STOP/EOF**; no hay un segundo sistema de inyección.

La diferencia esencial con scrcpy remoto es que los MOVE y el UP se temporizan
**localmente en Android**. Si el VPS pierde el enlace, el helper no queda
esperando mensajes: termina por deadline, watchdog o EOF.

## 2. Protocolo v3

`READY` mantiene los campos v2 y añade dos capacidades:

```
E04 READY <token> <max_x> <max_y> <max_pulse_ms> <pid> <sdk> 3 \
    <max_clock_uncertainty_ms> <max_validity_lead_ms> \
    <max_trajectory_ms> <max_points>
```

Comandos:

```
PULSE      <token> <id> <x> <y> <duration_ms> <expiry_uptime_ms> <uncertainty_ms>
TRAJECTORY <token> <id> <duration_ms> <expiry_uptime_ms> <uncertainty_ms> \
           <n> <x0> <y0> ... <x(n-1)> <y(n-1)>
CANCEL     <token> <id>
STOP       <token>
PING       <token> <ping_id>
```

`PULSE` conserva exactamente la semántica v2. Un host v3 acepta helpers v2
(sin trayectoria) y v3; un helper v3 acepta `PULSE` y `TRAJECTORY`.

Respuestas:

```
E04 ACCEPTED <id> <uptime_ms> <duration_ms> <expiry_uptime_ms>
E04 DOWN <id> <down_uptime_ms> <ok> <duration_ms>
E04 MOVE <id> <uptime_ms> <x> <y> <ok>
E04 UP <id> <down_uptime_ms> <up_uptime_ms> <reason> <up_ok>
E04 CANCELLED <id> <pending|pending_stop|none>
E04 BUSY <id>
E04 REJECT <id> <reason>
E04 PONG <uptime_ms> <active> <ping_id>
E04 BYE <reason>
```

## 3. Garantías implementadas

| Garantía | Implementación |
| --- | --- |
| Un comando vencido no inicia DOWN | `PulseValidity.rejectReason` al parsear y de nuevo inmediatamente antes de DOWN |
| Una trayectoria cancelada no inicia/continúa | tombstone `CANCELLED_PENDING`; `CANCEL_ID` fuerza UP en el bucle local |
| Sin contactos solapados | `PENDING` CAS + `active`; segundo comando → `BUSY` |
| Temporización local de MOVE/UP | interpolación por longitud de polilínea con `SystemClock.uptimeMillis`; `deadlineUptime = down + duration` |
| Pérdida de enlace | EOF/STOP liberan; watchdog libera si se excede el deadline +60 ms |
| Geometría | todas las coordenadas se validan contra `max_x/max_y` antes de DOWN |
| Duración/puntos | `duration <= max_trajectory_ms`, `2 <= n <= max_points`, longitud > 0 |
| Trayectoria no indefinida | deadline local + máximo de eventos MOVE (400) |
| No declarar liberado si UP falla | `UP ... up_ok=false`; el host devuelve `TRANSPORT_ERROR` y `contact_state=UNKNOWN` |
| No iniciar si el contacto es desconocido | `LocalAndroidTrajectoryActuator._contact_unknown` rechaza |
| PULSE v2 | rama intacta; verificado en el mismo helper |
| Sin scrcpy remoto de fallback | el host exige protocolo v3 y no llama a scrcpy |

## 4. Interpolación local

La polilínea se recorre por longitud acumulada. En cada tick:

1. `progress = (now - down) / duration`;
2. se busca el segmento por distancia;
3. se interpola la posición;
4. se inyecta `ACTION_MOVE` si cambió el píxel y han pasado ≥7 ms;
5. al llegar al deadline se inyecta el punto final (si hace falta) y se hace UP.

El helper emite un ACK `MOVE` por cada inyección; el host los cuenta, pero no
los necesita para continuar. La longitud máxima de 400 eventos evita un bucle
de contacto indefinido.

## 5. Host: `LocalAndroidTrajectoryActuator`

Es una subclase de `LocalAndroidActuator`; reutiliza `open`, `_send`,
`_dispatch`, `_expiry_for_deadline`, `_wait_up`, `force_release`, `close` y el
sincronizador de reloj. Añade:

- `execute_trajectory(trajectory, deadline_mono, wait=True)`;
- `cancel_trajectory(action_id)`;
- validación de identidad, geometría, duración, puntos, deadline y contacto;
- `MOVE` en `_dispatch`;
- `health()` con capacidades de trayectoria y `contact_unknown`.

Estados de resultado: `ACCEPTED` (DOWN), `COMPLETED` (UP correcto),
`TRANSPORT_ERROR` (UP falló), `REJECTED`, `EXPIRED`, `BUSY`, `TIMEOUT`.

## 6. Verificación offline

`scripts/p14_1_actuator_verify.py` compila el helper real con stubs de Android y
lo ejecuta en una JVM normal. Comprueba:

- READY v3 y compatibilidad PULSE v2;
- DOWN + varios MOVE + UP completado, tiempos monótonos y dentro de geometría;
- comando vencido → REJECT, sin DOWN;
- CANCEL/STOP/EOF durante trayectoria → UP y sin MOVE posterior;
- fallo de MOVE → UP con `move_failed`;
- fallo de UP → `up_ok=false`, host `UNKNOWN` y siguiente comando rechazado;
- punto fuera de geometría y exceso de puntos → REJECT;
- segundo comando durante contacto → BUSY;
- host: trayectoria válida, deadline, CANCEL, BUSY, identidad/geometría,
  duración máxima, UP fallido.

Resultado: **19/19 PASS**. No se inyectó ningún evento real: los stubs imprimen
`STUB_INJECT` y no hay dispositivo.

## 7. Compilación

```bash
JAVA_HOME=~/tools/e04-sdk/jdk \
ANDROID_HOME=~/tools/e04-sdk \
bash scripts/e04_build_android.sh
```

Genera `artifacts/e04/build/e04touch.jar` y `e04-neutral.apk` con `d8`, sin
Gradle y sin red. El SHA-256 se actualiza en `artifacts/e04/build/SHA256SUMS`.
En esta entrega: `e04touch.jar` = `8c8cb943a9ab8f69a9c520eec3245b55ee3aa25760edf59ba8409661d87cf590`.

Verificación:

```bash
PYTHONPATH=src .venv/bin/python scripts/p14_1_actuator_verify.py
```

## 8. Ejecución física

Sigue **deshabilitada**. El helper no se ha lanzado en la tablet. Para una fase
futura se necesitará:

1. autorización explícita de pruebas físicas;
2. despliegue del jar y permiso de `app_process` como UID shell;
3. calibración de coordenadas, radio, ganancia y latencia;
4. observación de que el juego recibe el gesto (no basta el ACK de
   `InputManager`);
5. pruebas de CANCEL/STOP/EOF con un receptor neutro antes de usarlo en pesca.

El ACK significa que Android aceptó el evento, no que el juego lo procesó.
