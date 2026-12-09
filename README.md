# p.p — Petit Planet Automation (snapshot para auditoría)

Repositorio de auditoría técnica de **Petit Automation**, un proyecto de
automatización visual de *Petit Planet* (星布谷地) en una tablet Android real,
con captura scrcpy H.264, control táctil y visión OpenCV/ONNX.

Este snapshot se ha preparado para revisar **qué hay, qué funciona y qué falta**
y para plantear las siguientes fases. **No incluye** el entorno virtual, el clon
de referencia de MaaPetit, los modelos ONNX ni las grabaciones masivas.

## Por dónde empezar

1. [`AUDIT.md`](AUDIT.md) — guía de auditoría: mapa del código, estado real,
   fallos conocidos, evidencias y preguntas abiertas.
2. [`docs/04-resultados.md`](docs/04-resultados.md) — resultados medidos en la
   tablet (RTT, fps, latencias, modelos, intentos de pesca).
3. [`docs/03-port-maapetit.md`](docs/03-port-maapetit.md) — qué se reutilizó de
   MaaPetit y qué se adaptó.
4. [`research/README.md`](research/README.md) — investigación comparativa de
   MaaFramework, ALAS y MaaPetit, con propuesta de motor y plan por fases.
5. [`docs/README-proyecto.md`](docs/README-proyecto.md) — README original del
   proyecto (Fase 2).
6. [`docs/e00-linea-base-offline.md`](docs/e00-linea-base-offline.md) — E00:
   replay offline del run `live_auto_03`, manifiesto y criterios V00.
7. [`docs/e01-captura-reloj-cuadros.md`](docs/e01-captura-reloj-cuadros.md) —
   E01: PTS H.264 con PyAV, contrato de cuadro, geometría/sesión y V01.
8. [`docs/e02-diagnostico-asinc.md`](docs/e02-diagnostico-asinc.md) —
   E02: grabador asíncrono, colas acotadas, presupuesto de UP y V02.
9. [`docs/e03-estados-observables.md`](docs/e03-estados-observables.md) —
   E03: estado observable único, autorización de acciones y cierre conservador.
10. [`docs/e04-actuador-recobrado.md`](docs/e04-actuador-recobrado.md) —
   E04: política única de recobrado, actuador medible A/B y V03 física.
11. [`docs/e04-1-caducidad-actuador.md`](docs/e04-1-caducidad-actuador.md) —
   E04.1: deadline Android, relojes acotados, cancelación de pendientes.
12. [`docs/p11-percepcion-peces.md`](docs/p11-percepcion-peces.md) —
   P11: detector canónico, tracker, selector y contrato para P12/P14.
13. [`docs/p11-investigacion-externa.md`](docs/p11-investigacion-externa.md) y
   [`docs/p11-portabilidad-android.md`](docs/p11-portabilidad-android.md) —
   procedencia, licencias y decisión abierta de runtime móvil.
14. [`docs/p11-1-integridad-temporal.md`](docs/p11-1-integridad-temporal.md) —
   P11.1: tiempo de observación, caducidad post-inferencia y frontera temporal.
15. [`docs/p12-orientacion-camara.md`](docs/p12-orientacion-camara.md) —
   P12: movimiento de cámara, controlador de orientación y contrato P14.
16. [`docs/p12-investigacion-externa.md`](docs/p12-investigacion-externa.md) y
   [`docs/p12-portabilidad-android.md`](docs/p12-portabilidad-android.md) —
   MaaPetit/OpenCV/IBVS y reparto Android, con vectores portables.
17. [`docs/p12-1-integridad-orientacion.md`](docs/p12-1-integridad-orientacion.md) —
   P12.1: asociación temporal acción/respuesta y vigencia de `P14Handoff`.
18. [`docs/p14-1-apuntado-autonomo.md`](docs/p14-1-apuntado-autonomo.md) —
   P14.1: retículo, error visual, controlador fino, joystick y coordinación.
19. [`docs/p14-1-investigacion-externa.md`](docs/p14-1-investigacion-externa.md),
   [`docs/p14-1-actuador-trayectorias.md`](docs/p14-1-actuador-trayectorias.md) y
   [`docs/p14-1-portabilidad-android.md`](docs/p14-1-portabilidad-android.md) —
   MaaPetit/MaaTouch/scrcpy, extensión DOWN/MOVE/UP y reparto híbrido.
20. [`artifacts/p14-1/validation_report.md`](artifacts/p14-1/validation_report.md) —
   informe integrado P12.1 + P14.1.

## Estado en una frase

La captura y el control funcionan; la detección de peces, la picadura y el
lanzamiento están portados. E03 fija un estado observable único y un cierre
conservador: un regreso al HUD libre ya **no** cuenta como captura. E04 fija una
única política de recobrado y selecciona el backend local Android tras medir
A/B: error de duración p95 de 1 ms frente a 98 ms del scrcpy remoto, y
liberación local en STOP/EOF. La **captura automatizada verificable** sigue
pendiente de E05–E08; la captura observada en E03 se conserva como evidencia
manual para E07. E04.1 añade un deadline Android acotado y cancelación de
comandos pendientes. P11 implementa percepción, seguimiento y selección
**offline**; P11.1 corrige la procedencia temporal de las observaciones y la
caducidad durante la inferencia. P12 añade estimación de movimiento de cámara,
un controlador de orientación de lazo cerrado con actuador virtual, abstención
y un contrato estable para P14. P12.1 corrige la asociación temporal
acción/respuesta y la vigencia del handoff. P14.1 añade reconocimiento del
retículo, error visual pez↔retículo, guiado incremental, coordinación P12/P14.1,
un contrato para P14.2 y una extensión Android DOWN/MOVE/UP compilada y
verificada offline. La efectividad dentro del juego, el lanzamiento (P14.2) y la
calibración física siguen pendientes. El detalle está en `AUDIT.md`,
`docs/04-resultados.md`, `docs/e03-estados-observables.md`,
`docs/e04-actuador-recobrado.md`, `docs/p11-percepcion-peces.md`,
`docs/p11-1-integridad-temporal.md` y `docs/p12-orientacion-camara.md`.

## Estructura

```
src/petit/            scrcpy, visión, detectores Android, recobrado, semiauto
src/petit/perception/ detector, tracker, selector y contrato P11
src/petit/orientation/ movimiento de cámara, controlador y actuador virtual P12
src/petit/aiming/     retículo, relación pez↔retículo, controlador fino y coordinación
src/petit/trajectory.py contrato portable de trayectoria táctil
scripts/              sesión interactiva, benchmarks, replays y verificadores
config/templates/     plantillas propias (retículo)
docs/                 arquitectura, port y resultados medidos
artifacts/            evidencias seleccionadas (UID enmascarado)
research/             investigación externa (docs + notas de issues)
```

## E00 — análisis offline (sin tablet)

El replay de un run grabado no necesita ADB, scrcpy, tablet ni modelos ONNX.
Usa solo la biblioteca estándar:

```bash
PYTHONPATH=src python3 scripts/fish_semiauto.py \
  --analyze artifacts/fishing/live_auto_03 --check
python3 scripts/e00_verify.py
```

Genera `manifest.json`, `analysis.json` y `replay.jsonl` dentro del run. El
detalle y las limitaciones están en
[`docs/e00-linea-base-offline.md`](docs/e00-linea-base-offline.md).

## E01 — captura y reloj de cuadros (offline)

La decodificación H.264 usa PyAV con PTS explícito; no hay subproceso FFmpeg ni
PTS “prestado”. El verificador V01 no necesita tablet:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
PYTHONPATH=src .venv/bin/python scripts/e01_verify.py
```

Evidencia en `artifacts/e01/v01_report.json`; diseño y límites en
[`docs/e01-captura-reloj-cuadros.md`](docs/e01-captura-reloj-cuadros.md).

## E02 — diagnóstico fuera del plazo táctil (offline)

El grabador de diagnóstico (`JSONL`, overlay, JPEG y disco) corre en un único
hilo escritor con colas acotadas. La detección y la liberación solo encolan
marcas y referencias de cuadro; `--no-record` elimina todo el trabajo de imagen.
La validación V02 reproduce la misma traza con escritor normal, lento, saturado,
con errores, desconectado y sin grabación:

```bash
PYTHONPATH=src .venv/bin/python scripts/e02_verify.py --keep-trace
```

Evidencia en `artifacts/e02/`; diseño, métricas y límites en
[`docs/e02-diagnostico-asinc.md`](docs/e02-diagnostico-asinc.md). La compuerta
física de E01 se ejecutó en E03 y está documentada en
[`artifacts/e01/physical_guard/`](artifacts/e01/physical_guard/) y en el
[informe de validación E03](artifacts/e03/validation_report.md).

## E03 — estados observables y cierre conservador

Una única representación del mundo (`free_confirmed`, `rod_equipped`,
`line_cast`, `bite`, `reeling`, `transition`, `blocked`, `unknown`) autoriza o
deniega cada gesto. Toda acción declara estado previo, `frame_id`, `seq`,
sesión, geometría, época, estado esperado y plazo. Un cuadro repetido no avanza
la persistencia; un estado opaco no permite acciones. El resultado del intento
se separa del estado del mundo y solo una evidencia positiva acreditada por E07
podría producir `confirmed_catch`; E03 devuelve `indeterminate` cuando falta
evidencia.

```bash
PYTHONPATH=src .venv/bin/python scripts/e03_verify.py
PYTHONPATH=src .venv/bin/python scripts/e03_replay.py \
    artifacts/fishing/live_auto_03 --out artifacts/e03/live_auto_03_replay
```

`live_auto_03` cierra como `indeterminate`, con un terminal, cero capturas
confirmadas y cero acciones sobre estados opacos. Diseño y límites en
[`docs/e03-estados-observables.md`](docs/e03-estados-observables.md).

## E04 — recobrado único y actuador medible

`SemiAutoFisher` es la única política ejecutable. Separa enganche, recobrado,
descarga de tensión, contacto liberado y pausa segura con deadlines monotónicos
absolutos. El `ReelController` antiguo ya no ejecuta: lanza
`ParallelRecoveryRemoved`; los prototipos de apuntado se detienen antes del
recobrado.

V03 comparó dos backends sobre una app Android neutra instrumentada:

- **A, scrcpy remoto saneado:** error absoluto p95 98 ms, máximo 123 ms; no
  libera si se pierde el socket de control.
- **B, temporización local Android (`app_process` + helper propio):** error
  absoluto p95 1 ms, máximo 1 ms; libera en STOP/CANCEL y EOF.

**Backend seleccionado: B.** A queda deshabilitado para autonomía. Ver
[`docs/e04-actuador-recobrado.md`](docs/e04-actuador-recobrado.md) y
[`artifacts/e04/validation_report.md`](artifacts/e04/validation_report.md).

```bash
# Verificador E04 (offline)
PYTHONPATH=src .venv/bin/python scripts/e04_verify.py

# Regresiones E01–E03
PYTHONPATH=src .venv/bin/python scripts/e01_verify.py
PYTHONPATH=src .venv/bin/python scripts/e02_verify.py
PYTHONPATH=src .venv/bin/python scripts/e03_verify.py

# Construir APK neutro y helper (requiere JDK 17 + Android SDK en userspace)
ANDROID_HOME=$HOME/tools/e04-sdk JAVA_HOME=$HOME/tools/e04-sdk/jdk \
  ./scripts/e04_build_android.sh

# Pesca semiautomática con el backend seleccionado
PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --mode manual
```

## E04.1 — caducidad del actuador (offline)

`PULSE` v2 lleva un deadline absoluto de `SystemClock.uptimeMillis` y la
incertidumbre del reloj; el helper rechaza comandos vencidos, no acreditados o
fuera del sobre, y `CANCEL` retira también un pulso pendiente. No requiere
tablet:

```bash
JAVA_HOME=$HOME/tools/e04-sdk/jdk \
PYTHONPATH=src .venv/bin/python scripts/e04_1_verify.py
```

Evidencia: [`artifacts/e04/e04_1_report.json`](artifacts/e04/e04_1_report.json).

## P11 — percepción de peces (offline)

`src/petit/perception/` contiene el detector canónico (ONNX), el tracker y el
selector, con un contrato JSON para P12/P14. El replay usa frames existentes y
no necesita tablet:

```bash
PYTHONPATH=src .venv/bin/python scripts/p11_verify.py

PYTHONPATH=src .venv/bin/python scripts/p11_replay.py \
  --frames /ruta/a/manual2 --source-name manual2 \
  --out artifacts/p11/replay_manual2 \
  --model /ruta/a/fish_det.onnx --timestamps mtime \
  --bobber-occluder --annotate-every 50 --export-frames 8
```

Sin pesos, el replay puede usar la caché publicada:

```bash
PYTHONPATH=src .venv/bin/python scripts/p11_replay.py \
  --frames /ruta/a/manual2 --source-name manual2 \
  --out /tmp/p11_cache \
  --detections artifacts/p11/replay_manual2/detections_cache.json
```

Evidencia y límites: [`artifacts/p11/validation_report.md`](artifacts/p11/validation_report.md)
y [`docs/p11-percepcion-peces.md`](docs/p11-percepcion-peces.md). No se declara
precisión ni efectividad in-game: no hay anotaciones de referencia.

## Ejecución (requiere tablet, ADB y modelos)

El código asume `adb` en el PATH, un `scrcpy-server` 5.0.1 en
`~/tools/scrcpy-linux-x86_64-v5.0.1/`, y los modelos de MaaPetit en
`research/MaaPetit/resource/model/` (no incluidos por tamaño/licencia). PyAV
incluye su propio FFmpeg; no se usa el binario `ffmpeg` del sistema para
decodificar.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
adb devices -l
PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --mode manual
```

No ejecute esto sin coordinarlo con quien esté usando la tablet: el proyecto
controla un dispositivo físico.

## Privacidad

Las capturas incluidas tienen el **UID del juego enmascarado**. No se incluyen
logs con direcciones, seriales ADB ni credenciales. Aun así, revise
`artifacts/` antes de hacer público cualquier derivado.

## Licencias

El proyecto **no declara una licencia** en este snapshot. MaaPetit es
AGPL-3.0-only y se usa solo como referencia local; MaaFramework es LGPL-3.0;
MaaTouch es Apache-2.0. Los modelos y plantillas de terceros no se redistribuyen
aquí. Ver [`NOTICE.md`](NOTICE.md).