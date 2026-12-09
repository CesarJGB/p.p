# E04 — Política única de recobrado y actuador medible

**Estado:** PASS de E04 en mecanismo, actuador y V03 física. La corrección de
caducidad del protocolo PULSE se documenta en
[`e04-1-caducidad-actuador.md`](e04-1-caducidad-actuador.md). El backend A
(scrcpy remoto) **no** queda habilitado para uso autónomo; el backend B
(temporización local Android) es el seleccionado. No se implementó E05 ni
posteriores. No se modificó `main`.

| Dato | Valor |
| --- | --- |
| Rama | `e04/actuador-recobrado` |
| Punto de partida obligatorio | `6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf` (`e03/estados-observables`) |
| Commit E03 incorporado | `381e74c` (test-only de E03, cherry-pick de `7e87054`) |
| SHA final | el commit de entrega; ver `artifacts/e04/validation_report.md` y `git rev-parse e04/actuador-recobrado` |
| Política canónica | [`src/petit/recovery.py`](../src/petit/recovery.py) |
| Actuador | [`src/petit/actuator.py`](../src/petit/actuator.py) |
| Integración viva | [`src/petit/semiauto.py`](../src/petit/semiauto.py) |
| CLI | [`scripts/fish_semiauto.py`](../scripts/fish_semiauto.py) (`--actuator local` por defecto) |
| Helper Android | [`android/e04_touch/java/petit/e04/E04Touch.java`](../android/e04_touch/java/petit/e04/E04Touch.java) |
| App neutra V03 | [`android/e04_neutral/java/petit/e04/neutral/MainActivity.java`](../android/e04_neutral/java/petit/e04/neutral/MainActivity.java) |
| Medición A/B | [`scripts/e04_measure_ab.py`](../scripts/e04_measure_ab.py) |
| Verificador E04 | [`scripts/e04_verify.py`](../scripts/e04_verify.py) |
| Evidencia física | [`artifacts/e04/physical/`](../artifacts/e04/physical/) |
| Informe de validación | [`artifacts/e04/validation_report.md`](../artifacts/e04/validation_report.md) |

## 1. Alcance y defectos que corrige

E04 resuelve los defectos de la auditoría que impedían usar el recobrado como
mecanismo medible:

| ID | Defecto | Corrección E04 |
| --- | --- | --- |
| F02 | Pulsos fuera de tiempo: `held_ms` se medía entre retornos de `sendall`, sin plazo explícito ni evidencia del receptor. | El actuador exige duración finita y plazo absoluto; V03 mide `MotionEvent` DOWN/UP/CANCEL en Android. |
| F04 | El heartbeat del recobrado cortaba el enganche (primer UP a ~450 ms). | `HOOKSET` es una fase propia con deadline absoluto; ignora heartbeat y tensión. Solo STOP, stream/sesión/geometría inválidos o estado opaco pueden acortarla. |
| F06 | Dos recobrados ejecutables (`SemiAutoFisher` y `fishing.ReelController`). | `SemiAutoFisher` + `RecoveryPolicy` es la única política. `ReelController` quedó como puerta que lanza `ParallelRecoveryRemoved`; `auto_fishing*.py` se limita a diagnóstico de apuntado y no ejecuta recobrado. |

## 2. Política canónica

`RecoveryPolicy` separa explícitamente:

1. **Enganche (`HOOKSET`)**: un hold finito. Su deadline es
   `inicio + hookset_s`, no “el siguiente cuadro”. No atiende tensión ni
   heartbeat. Ignora la señal de tensión por diseño; la única salida anticipada
   es seguridad (STOP, pérdida de stream, sesión/geometría inválida, estado
   opaco, fin del minijuego).
2. **Recobrado (`REELING`)**: hold finito por segmento. La tensión puede pedir
   una descarga anticipada; si no, el segmento termina en su deadline absoluto.
3. **Descarga de tensión (`RELEASE_PENDING` con razón `tension_release`)**:
   se pide UP/CANCEL y se espera resultado explícito del actuador.
4. **Contacto liberado (`CONTACT_RELEASED`)**: se registra la entrega del UP y
   el frame de liberación. Para A la entrega es `transport_sent`; nunca se
   convierte en “recibido por Android”.
5. **Pausa segura (`SAFE_PAUSE`)**: no se vuelve a presionar hasta que pase el
   plazo **y** exista un cuadro nuevo respecto del release. Un cuadro repetido,
   viejo o duplicado no habilita rehold.
6. **Terminal**: `DONE`, `STOPPED` o `FAULT`. En `FAULT` el estado del contacto
   es desconocido y no se permite otro DOWN.

Los plazos se comprueban cada ~4 ms con `run_recovery`, no con la llegada de
vídeo. La política no depende de que llegue un cuadro para liberar; la
percepción solo se consume como última observación vigente.

### 2.1 Configuración provisional, no reglas del juego

`RecoveryConfig.lab_neutral()` usa pulsos cortos para V03. El perfil
`game_provisional_uncalibrated()` conserva 1,10 s / 450 ms / 140 ms **solo**
como una envolvente provisional etiquetada, para poder ejercitar el mecanismo
bajo supervisión. No se presentan como reglas definitivas: E05/E06 poseen la
calibración de picadura y tensión.

El CLI usa por compatibilidad el perfil que lee las constantes históricas, pero
la política los trata como *límites provisionales* y los acota con
`max_hold_s`/`max_pulse_ms`. La alternativa `--recovery-profile lab` usa el
perfil corto del receptor neutro.

### 2.2 Observaciones del juego real que la interfaz debe conservar

Durante la auditoría se observaron dos modalidades de peces:

- **sin gestión de tensión**: se conserva el icono habitual de la caña y una
  señal amarilla alrededor;
- **con gestión de tensión**: cambia el icono de la caña y el hilo presenta
  colores distintos, incluidos blanco, amarillo y rojo.

E04 conserva esa información como contexto de diseño: `RecoverySample` ya
transporta una observación booleana de tensión y la política tiene una fase de
descarga, pero **no** clasifica peces, no calibra colores ni decide qué modalidad
está activa. Esa clasificación y calibración pertenecen a E05/E06. Tampoco se
derivan reglas de 1,10 s / 450 ms / 140 ms a partir de estas observaciones.

### 2.3 Invariantes

- Un solo comando en vuelo: `RecoveryPolicy` no emite otro hasta resolver el
  anterior.
- Un solo propietario del contacto: el actuador rechaza un segundo DOWN.
- Ningún rehold sobre frame repetido o anterior al release.
- STOP, stream perdido, sesión/geometría cambiada y timeout invalidan el
  rehold antes de evaluar una acción nueva.
- El UP de seguridad no depende del grabador, de inferencia, de escritura de
  imágenes ni de la llegada de vídeo.

## 3. Actuador común

`TouchActuator` define `begin_hold`, `end_hold`, `force_release`, `tap`,
`update_geometry`, `health` y capacidades declaradas. Cada resultado incluye
`status`, `delivery`, `contact_state`, tiempos de host y, para B, tiempos
Android del helper. La distinción es explícita:

| `delivery` | Qué prueba | Qué no prueba |
| --- | --- | --- |
| `transport_sent` | el VPS escribió el mensaje scrcpy | que Android lo recibiera o lo ejecutara |
| `helper_accepted` | `InputManager.injectInputEvent` devolvió `true` | que la app/en el juego lo recibiera o reaccionara |
| `android_observed` | solo lo aporta la app neutra V03 | no se inventa en el actuador |

### 3.1 Backend A — scrcpy remoto saneado

Conserva el socket de control y añade:

- deadline y duración máxima explícitos;
- lock de propietario único;
- watchdog de host que libera si el UP no se pidió a tiempo;
- rechazo de acciones vencidas;
- liberación prioritaria (`force_release`);
- resultado de error de transporte, sin declarar liberado.

Limitaciones medidas: no puede liberar si se pierde el enlace; V03 lo demostró
cerrando el socket de control con un pulso activo. El contacto quedó abajo, no
llegó UP y una inyección nueva fue rechazada hasta recuperar el dispositivo con
un tap del sistema. **A no se habilita para uso autónomo.**

### 3.2 Backend B — temporización local Android

Se evaluó MaaTouch (Apache-2.0). Su implementación upstream no proporciona ACK
por lote, no tiene caducidad, no ofrece cancelación preemptiva y su EOF de stdin
no libera un contacto activo. ALAS añade una extensión `s`/sync fuera de
upstream, que tampoco es una confirmación del receptor. Por eso E04 usa un
helper mínimo propio, `petit.e04.E04Touch`, ejecutado con `app_process` como
UID shell (la misma identidad que usa scrcpy para inyectar):

- como máximo un pulso en vuelo; un segundo `PULSE` responde `BUSY`;
- un comando `PULSE` ejecuta DOWN, espera local con `SystemClock.uptimeMillis`
  y UP; no hay cola de pulsos;
- duración máxima dura (`max_pulse_ms`), rechazo de coordenadas fuera de
  geometría;
- `CANCEL` verifica y responde con UP y razón;
- `STOP`/EOF de stdin liberan el contacto y terminan el proceso;
- un watchdog local inyecta UP si el hilo de control se retrasa;
- ACK `DOWN`/`UP` con uptime Android propio;
- token de sesión por proceso; comandos de otra sesión se ignoran.

El helper no afirma que la app haya recibido el evento. V03 mide esa recepción
en la app neutra y muestra `helper_down_ms == MotionEvent.eventTime` para los
40 pulsos (0 ms de diferencia en el reloj Android).

## 4. Medición V03

### 4.1 Montaje

- Samsung Galaxy Tab S9 (`SM-X810`), Android 16 / SDK 36, 1752×2800 físico.
- scrcpy 5.0.1, captura 1024×640, 12 fps, 900 kbps (perfil medido del juego).
- App neutra instrumentada `petit.e04.neutral`: fondo verde con contacto,
  registro JSONL de `MotionEvent` DOWN/UP/CANCEL con `eventTime`,
  `SystemClock.uptimeMillis`, coordenadas, `downTime`, presión y foco.
- Una única sesión scrcpy; se reinicia la app neutra entre backends para
  aislar el log. No había otro proceso de control.
- Enlace Tailscale; `tailscale ping` observado 260 ms en la comprobación de
  contexto (no se usa como latencia de evento).

### 4.2 Separación de relojes

- **Android**: `event_time_ms` de DOWN/UP; la duración efectiva es
  `UP.eventTime − DOWN.eventTime`. Es independiente del reloj del VPS.
- **Helper B**: `down_uptime_ms`/`up_uptime_ms` del helper, mismo reloj Android.
  La diferencia helper→app se mide sin mezclar relojes.
- **Host**: `sendall`/retorno de llamada, en `CLOCK_MONOTONIC` del VPS.
- **A**: no hay timestamp del servidor scrcpy; el inicio solo puede expresarse
  como diferencia relativa tras restar el mínimo offset host/Android. Se
  etiqueta `relative_start_ms`, nunca como latencia absoluta.
- El vídeo se mide aparte: tiempo desde la llamada/deadline del host hasta el
  primer cuadro decodificado con cambio de color, y gaps/duplicados del
  consumidor. Incluye codificación, red, decodificación e intervalo de cuadro.

### 4.3 Pulsos

40 pulsos por backend, duraciones 80/140/200/300/450 ms, coordenadas
fraccionarias, gap 350 ms. Evidencia:
[`ab_01/`](../artifacts/e04/physical/ab_01/).

| Métrica (Android) | A scrcpy | B local |
| --- | --- | --- |
| Duración solicitada vs efectiva, error absoluto p50 | 4,5 ms | 0,0 ms |
| Error absoluto p90 | 98,0 ms | 0,0 ms |
| Error absoluto p95 | 98,05 ms | **1,0 ms** |
| Error absoluto máximo | **123,0 ms** | **1,0 ms** |
| Overshoot p95 | 98,05 ms | 1,0 ms |
| Overshoot máximo | 123,0 ms | 1,0 ms |
| Contactos sin UP en la ventana | 0/40 | 0/40 |
| Aviso al receptor (helper→app) p95 | no medible | 0,0 ms |
| Host: llamada→ACK p50 | 0,4 ms | 351,7 ms |
| Host: llamada→ACK p95 | 0,8 ms | 463,0 ms |
| Inicio relativo p95 (offset mínimo eliminado) | 16,7 ms | no aplica (timestamps Android) |

Desglose por duración (error medio, mínimo/máximo):

| Solicitado | A | B |
| --- | --- | --- |
| 80 ms | +99,9 ms (93…123) | +0,2 ms (0…1) |
| 140 ms | +39,1 ms (33…66) | 0,0 ms (0…0) |
| 200 ms | +0,6 ms (0…1) | 0,0 ms (0…0) |
| 300 ms | +1,0 ms (−1…4) | +0,1 ms (0…1) |
| 450 ms | +2,9 ms (−42…43) | 0,0 ms (0…0) |

A muestra un **suelo práctico de ~173–178 ms** para pulsos cortos: pedir 80 ms
produjo ~178 ms. B respeta 80 ms con error ≤1 ms. Esto es exactamente el fallo
F02 que E04 debía resolver.

### 4.4 STOP, CANCEL y pérdida de enlace

Escenarios en [`ab_01/ab_report.json`](../artifacts/e04/physical/ab_01/ab_report.json)
y [`transport_loss_a/`](../artifacts/e04/physical/transport_loss_a/).

| Escenario | A | B |
| --- | --- | --- |
| STOP durante pulso de 1500 ms (host pide UP/CANCEL a los 150 ms) | UP; duración Android 172 ms; sin contacto | CANCEL con ACK; duración Android 518 ms; sin contacto |
| Pérdida del enlace con pulso activo | **sin UP; contacto activo**; nueva inyección rechazada; recuperación externa con `input tap` | EOF de stdin libera; duración Android 515 ms (por debajo del máximo local 1200 ms); sin contacto |
| Probe tras pérdida | `rejected` | no aplica |
| Probe tras recuperación externa | `accepted` | no aplica |

Conclusión de seguridad: A no cumple liberación ante pérdida; B sí, porque el
UP es local y el EOF/STOP lo fuerza. El coste de B es que el CANCEL remoto de
tensión tarda ~180 ms en volver (ACK de `end_hold` 181,7 ms en el escenario
STOP); E04 no lo usa como único mecanismo de seguridad: el pulso local ya tiene
un máximo duro y un UP local.

### 4.5 Traza física de la política (F04)

[`policy_01/`](../artifacts/e04/physical/policy_01/) ejecuta la política
canónica real con el backend B sobre la app neutra, sustituyendo únicamente la
percepción por observaciones sintéticas REELING→FREE (no es una captura de
juego). Resultado Android:

- primer pulso de enganche: **1100 ms** (el heartbeat ya no lo corta a ~450 ms);
- siguiente segmento de recobrado: **450 ms**;
- un tercer segmento se corta a **183 ms** cuando el mundo pasa a libre
  (`minigame_ended`), que es la salida esperada;
- 3 holds, 3 releases, terminal `minigame_ended`, **0 contactos activos**.

La liberación normal espera el UP local del helper en lugar de competir con él
enviando un CANCEL; por eso el segmento mide 450 ms y no 429 ms.

### 4.6 Vídeo, duplicados y saturación

En `ab_01` el consumidor registró 226 cuadros (A) y 343 (B), con gaps p50
~170 ms, p95 ~210 ms, máximo 373/879 ms y 0/3 congelaciones >500 ms. La
fracción de cuadros duplicados fue 0,305 (A) y 0,545 (B); el receptor neutro
tiene fondos estáticos, por lo que los duplicados incluyen la escena quieta, no
solo pérdida de vídeo. La respuesta visual al DOWN fue p50 338/341 ms y p95
440/501 ms; al UP p50 129/135 ms y p95 373/370 ms. Son medidas del pipeline
VPS+scrcpy, no de la inyección Android.

Saturación de diagnóstico ([`ab_load_01/`](../artifacts/e04/physical/ab_load_01/)):
con 66.630/89.520 líneas de carga de host, B mantuvo error absoluto p95 1,0 ms;
A subió a p95 126,9 ms y máximo 495 ms, y su ventana de lectura solo emparejó
28/30 pulsos, con un contacto sin UP. En la prueba focal A-only con 40 s de
espera ([`ab_load_a_delay/`](../artifacts/e04/physical/ab_load_a_delay/)) A
quedó en p95 59,9 ms y máximo 72 ms; B no se repitió en esa corrida. La lectura
honesta es: **la carga de diagnóstico no movió la duración local de B y sí
degradó la de A**, con alta variabilidad de A entre corridas.

## 5. Backend seleccionado

**B — temporización local Android**, por estas garantías medidas:

1. duración efectiva en Android con error p95 1 ms y máximo 1 ms en 40 pulsos;
2. UP local, no dependiente de un segundo mensaje del VPS;
3. liberación ante EOF/STOP con contacto cerrado en el escenario validado;
4. ACK explícito DOWN/UP y un solo pulso en vuelo;
5. watchdog y máximo duro locales;
6. recepción en la app neutra a 0 ms del timestamp del helper (mismo reloj).

A queda **deshabilitado para autonomía** y solo se conserva como comparador o
diagnóstico supervisado. No se hace fallback silencioso: el CLI por defecto es
`--actuator local`; `--actuator scrcpy` es una elección explícita.

Limitaciones de B que E05/E06 deben resolver:

- el ACK de DOWN tarda ~200–460 ms en el host, así que el reloj lógico de la
  política empieza después de la inyección; el máximo local del helper es la
  garantía de duración, no el deadline del host;
- el CANCEL remoto de tensión tarda ~180 ms; no sirve para ventanas de tensión
  de 140 ms. E06 debe bajar el segmento, medir la ventana real o mover la
  decisión de tensión al dispositivo;
- `max_pulse_ms` y los perfiles siguen siendo provisionales;
- la app neutra no es el juego: acredita inyección/recepción Android, no la
  reacción visual del juego.

## 6. Integración con E03

Se preservan sin cambios de contrato:

- `WorldState`, `ActionGate`, `AttemptLedger`, identidad de cuadro/sesión/
  geometría/época y bloqueo de frames vencidos o repetidos;
- abstención en `UNKNOWN`/`TRANSITION`/`BLOCKED`;
- un terminal por intento y confirmación conservadora de capturas (E07 sigue
  desactivado);
- `_release` sigue registrando `release_confirmation` y
  `release_confirmed=false`; el valor `helper_accepted` de B no se presenta
  como confirmación del juego;
- `run()` libera el contacto antes de cerrar el grabador.

El verificador E03 sigue en 87/87. El verificador E02 se adaptó en un único
check estático para aceptar el deadline absoluto de `RecoveryPolicy` en lugar
de las cadenas del bucle anterior; sus comprobaciones de comportamiento no
cambiaron.

## 7. Reproducir

```bash
# Dependencias Python
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Verificador E04 (offline)
PYTHONPATH=src .venv/bin/python scripts/e04_verify.py

# Regresiones
PYTHONPATH=src .venv/bin/python scripts/e01_verify.py
PYTHONPATH=src .venv/bin/python scripts/e02_verify.py
PYTHONPATH=src .venv/bin/python scripts/e03_verify.py

# Android (requiere JDK 17 y Android SDK build-tools/platform en userspace)
ANDROID_HOME=$HOME/tools/e04-sdk JAVA_HOME=$HOME/tools/e04-sdk/jdk \
  ./scripts/e04_build_android.sh
adb install -r artifacts/e04/build/e04-neutral.apk
adb push artifacts/e04/build/e04touch.jar /data/local/tmp/e04touch.jar

# V03 A/B (una sola sesión; reinicia la app neutra entre backends)
PYTHONPATH=src .venv/bin/python scripts/e04_measure_ab.py \
  --serial <serial> --count 40 --durations 80,140,200,300,450 \
  --out artifacts/e04/physical/ab_01 --tests
```

El script `e04_measure_ab.py` es el único que debe abrir la tablet para E04.
No ejecutar dos instancias ni otro scrcpy al mismo tiempo.

## 8. Licencias y procedencia

- Código E04 (política, actuador, helper Java, app neutra, harness): original de
  este repositorio; no se copió código de MaaPetit, ALAS ni MaaTouch.
- MaaTouch fue **evaluado** (Apache-2.0) y no incorporado; su falta de ACK,
  caducidad, cancelación preemptiva y liberación en EOF está documentada en
  `docs/02-investigacion-externa.md` y motivó el helper mínimo.
- scrcpy se conserva como transporte (Apache-2.0) con su aviso ya existente.
- Los artefactos no incluyen pesos, modelos ni capturas del juego nuevas; la
  app neutra es propia.

## 9. Limitaciones y preparación para E05

- No se ejecutó una captura de juego con el nuevo recobrado; E04 acredita el
  mecanismo en app neutra, no una picadura/captura real.
- No se recalibraron picadura, tensión, ventana de reacción ni confirmación
  positiva: son E05–E07.
- La latencia de CANCEL de B y el inicio real del pulso deben entrar en el
  presupuesto de E06; no se deben heredar 1,10 s / 450 ms / 140 ms como reglas.
- A queda como comparador; cualquier uso suyo debe ser diagnóstico supervisado
  y con liberación externa disponible.
- Próximo paso E05: restaurar/calibrar la señal de picadura y la ventana de
  enganche usando la duración efectiva ya medida; E06: decidir si la tensión
  cabe en el presupuesto de B o requiere detección local.