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

## Estado en una frase

La captura y el control funcionan; la detección de peces, la picadura y el
lanzamiento están portados; **la captura real de un pez sigue sin completarse**
por fallos durante el minijuego de tensión (rotura de línea y falso fin de
recobrado). El detalle está en `AUDIT.md` y `docs/04-resultados.md`.

## Estructura

```
src/petit/          scrcpy, visión, detectores Android, recobrado, semiauto
scripts/            sesión interactiva, benchmarks, prototipos de pesca
config/templates/   plantillas propias (retículo)
docs/               arquitectura, port y resultados medidos
artifacts/          evidencias seleccionadas (UID enmascarado)
research/           investigación externa (docs + notas de issues)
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
física de E01 sigue pendiente y E02 no la cierra.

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