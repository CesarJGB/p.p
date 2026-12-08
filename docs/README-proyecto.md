> Nota de auditoría: este README es el original del proyecto. El clon de
> MaaPetit, los modelos ONNX y las grabaciones no se incluyen en este repo;
> consulte `AUDIT.md` y `NOTICE.md`.

# Petit Automation — Fase 2

Reconocimiento visual y automatización de **Petit Planet** (星布谷地) en Android,
usando la tablet real vía ADB/Tailscale y reutilizando los modelos, plantillas y
algoritmos de [MaaPetit](../research/MaaPetit) (referencia de solo lectura, AGPL-3.0).

## Estado

| Capacidad | Estado |
|---|---|
| Captura headless en tiempo real (scrcpy + ffmpeg) | ✅ 1024×640, 8–12 fps, sin deriva |
| Control táctil de baja latencia (socket de control scrcpy) | ✅ tap / hold / drag / multitouch |
| Detección de peces (`fish_det.onnx`) | ✅ conf 0.83–0.85 sobre frames Android |
| Lanzamiento de caña (hold + release) | ✅ |
| Retracción de línea | ✅ |
| Apuntado al pez | ⚠️ parcial (limitación medida, ver docs/04) |
| Detección de picadura / recobrado con tensión | ⚠️ portado, sin validar en vivo |
| **Primera captura automatizada** | ❌ pendiente |

Detalle completo en [`docs/04-resultados.md`](docs/04-resultados.md) y
[`docs/03-port-maapetit.md`](docs/03-port-maapetit.md).

## Estructura

```
src/petit/
  scrcpy.py          cliente scrcpy propio: vídeo H.264 + control táctil
  vision.py          fish_det / reticle_cls, dibujo de diagnósticos
  android_vision.py  detectores portados: flotador, anzuelo, línea roja, toast
  fishing.py         ReelController (run_reel_loop portado) + Layout
scripts/
  session.sh         arranca/detiene la sesión interactiva persistente
  live_session.py    servidor JSON: snap, tap, swipe, burst, seq, aimrec
  ctl.py             cliente de la sesión
  probe_capture.py   fps / latencia / deriva de una configuración
  bench_capture.py   barrido de configuraciones de captura
  montage.py         hoja de contactos de un burst
  analyze_burst.py   perfil temporal de cambios (localiza eventos)
  auto_fishing.py    prototipo 1: lanzar por arrastre + picadura + recobrado
  auto_fishing2.py   prototipo 2: apuntar rotando la cámara
config/templates/    plantillas propias (retículo)
artifacts/           capturas, bursts y ejecuciones (evidencia)
docs/                arquitectura, port y resultados
logs/                registros de sesión
```

## Entorno

```bash
cd ~/petit-automation
python3 -m venv .venv
.venv/bin/pip install numpy opencv-python-headless onnx onnxruntime scipy
adb devices -l          # debe listar la tablet
```

## Reproducir

```bash
# 1) Medir la captura (fps, bitrate, deriva)
PYTHONPATH=src .venv/bin/python scripts/probe_capture.py --seconds 12 --out artifacts/capture/probe
PYTHONPATH=src .venv/bin/python scripts/bench_capture.py --seconds 8 --out artifacts/capture/bench

# 2) Sesión interactiva (para explorar la UI)
./scripts/session.sh start
.venv/bin/python scripts/ctl.py snap artifacts/frames/a.png
.venv/bin/python scripts/ctl.py tap 895 490 0.45      # hold del botón de acción = lanzar
.venv/bin/python scripts/ctl.py quit

# 3) Prototipo de pesca (abre su propia captura; parar con: touch artifacts/STOP)
PYTHONPATH=src .venv/bin/python scripts/auto_fishing.py  --max-casts 3
PYTHONPATH=src .venv/bin/python scripts/auto_fishing2.py --max-attempts 3
```

Parada de seguridad: crear `artifacts/STOP` o `./scripts/session.sh stop`.

## Coordenadas de referencia (1024×640)

| Elemento | Normalizado | Píxeles |
|---|---|---|
| Botón de acción (lanzar/recobrar) | (0.874, 0.766) | (895, 490) |
| Botón de herramienta | (0.898, 0.554) | (920, 355) |
| Joystick (zona) | (0.215, 0.780) | (220, 500) |
| Punto de reposo del indicador | (0.500, 0.570) | (512, 365) |

## Licencias

MaaPetit es **AGPL-3.0-only**. Aquí se usan sus *modelos* y *plantillas* solo como
referencia local y se ha reimplementado el código de forma independiente
(`src/petit/*`). Si este proyecto se redistribuye junto con artefactos de MaaPetit,
debe revisarse la compatibilidad con AGPL-3.0. Ver `docs/03-port-maapetit.md`.