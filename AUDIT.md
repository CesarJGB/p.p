# AUDIT — Petit Automation (snapshot 2026-12-08)

Este documento está pensado para que un auditor externo entienda el estado real
del proyecto en pocos minutos: qué funciona, qué está a medias, qué falla, qué
evidencia hay y qué decisiones conviene tomar antes de añadir fases.

> **Alcance del snapshot:** código, scripts, docs y evidencias seleccionadas de
> `~/petit-automation` a las ~16:00 (America/Monterrey). No incluye `.venv`, el
> clon de MaaPetit, modelos ONNX ni grabaciones completas. Las capturas tienen el
> UID enmascarado.

---

## 1. Resumen ejecutivo

| Área | Estado | Comentario |
|---|---|---|
| Captura scrcpy H.264 | ✅ estable | 1024×640, 12 fps, 900 kbps; sin deriva medible |
| Control táctil | ✅ | socket de control scrcpy; tap/hold/swipe/multitouch básico |
| `fish_det.onnx` | ✅ | conf 0.83–0.85 sobre frames Android |
| Detección de picadura | ✅/⚠️ | anzuelo dorado detectado (cc≈0.93) en ejecución registrada |
| Lanzamiento manual | ✅ | hold del botón de acción; el usuario apunta/lanza |
| Recobrado con tensión | ⚠️ | portado, con rojo detectado, pero **la línea se rompe** y el fin se confunde |
| Resultado de captura | ❌ | sin OCR/toast calibrado; no hay evidencia de captura real |
| Captura real de un pez | ❌ | objetivo P01 pendiente |
| Apuntado autónomo | ❌ | P02 |
| Patrulla costera | ❌ | P03 |
| Comida/inventario | ❌ | P04 |
| Scheduler/24-7 | ❌ | P05 |

**Conclusión:** el proyecto tiene una base sólida de captura y visión, pero el
minijuego de pesca requiere una capa de **timing device-side** y un
**clasificador de estado** que hoy no existen. La investigación externa
(`research/`) propone el camino.

---

## 2. Mapa del código

| Archivo | Qué contiene | Estado / notas |
|---|---|---|
| `src/petit/scrcpy.py` | Cliente scrcpy propio: `FrameGrabber` (ffmpeg → BGR, último frame), `ScrcpyClient` (handshake, sockets vídeo/control, touch DOWN/MOVE/UP, stats, reconexión básica) | ✅ Núcleo del proyecto. `packet()` devuelve `seq/pts/arrived_at` para telemetría |
| `src/petit/vision.py` | `FishDetector` (YOLOv8n 640×384), `ReticleClassifier` (96×96, 4 clases), `ReticleFinder` | ✅ Modelos ONNX; ROIs normalizadas |
| `src/petit/android_vision.py` | Detectores Android: panel de herramienta/HUD, caja del personaje, flotador, anzuelo dorado, línea roja, toast | ⚠️ `detect_red_line` es un port parcial; el HUD idle se basa en crema del panel y puede dar falso positivo en el minijuego |
| `src/petit/fishing.py` | `ReelController` portado de MaaPetit; constantes 1.10 s / 0.16 s / 0.045 s | ⚠️ Usa `idle_detector` externo; no incluye las guardas nuevas de MaaPetit |
| `src/petit/semiauto.py` | Sesión P01: handoff manual→auto, estados, `RunRecorder` (JSONL + frames de evento), `LatencyTracker`, bucle de reel con heartbeat | ⚠️ Es la implementación en curso; el falso idle y el timing host-side están aquí |
| `scripts/fish_semiauto.py` | CLI de la sesión semiautomática (`--mode manual|auto`, `--analyze`) | ⚠️ P01 |
| `scripts/auto_fishing.py`, `auto_fishing2.py` | Prototipos previos de lanzamiento/apuntado | ⚠️ Histórico; no usar como referencia principal |
| `scripts/live_session.py`, `ctl.py` | Servidor JSON persistente para snap/tap/swipe/burst/seq/aimrec | ✅ Herramienta de exploración |
| `scripts/probe_capture.py`, `bench_capture.py` | Medición de fps/latencia/deriva y barrido de configuraciones | ✅ Evidencia de docs/04 |
| `scripts/montage.py`, `analyze_burst.py` | Hojas de contacto y perfil temporal de bursts | ✅ Diagnóstico |
| `config/templates/reticle_ring.png` | Plantilla propia del retículo | ✅ |
| `docs/03-port-maapetit.md` | Tabla de port y diferencias PC/Android | ✅ |
| `docs/04-resultados.md` | Métricas reales de enlace, captura, modelos y pesca | ✅ |

---

## 3. Cómo funciona la P01 semiautomática

`src/petit/semiauto.py` define:

```
PREFLIGHT → IDLE → (usuario lanza) → CASTING → WAIT_BITE → REEL → RESULT → SAFE/IDLE
```

- **Modo manual**: espera a que el panel de herramienta desaparezca (el usuario
  está apuntando/lanzando), detecta el flotador y luego la picadura.
- **Modo auto**: hace el hold del botón de acción (para pruebas; no apunta).
- **WAIT_BITE**: `detect_bite` multiescala sobre frames nuevos; timeout 30 s.
- **REEL**: hold del botón; si detecta rojo, release; heartbeat cada 0.45 s;
  termina si el panel de herramienta vuelve (idle) 2 frames.
- **RESULT**: espera idle hasta 10 s, guarda frame y toast score.
- **Diagnóstico**: `artifacts/fishing/<run>/events.jsonl`, `summary.json`,
  `frames/` (preflight, cast, pre-bite, bite, rojo, resultado). No graba todo.

**Problema principal:** el `sleep` del host no garantiza la duración del
hold/release en el dispositivo. En un enlace de ~207 ms de RTT y frames de
124 ms (p90 335 ms), un release de 45–80 ms puede llegar tarde o durar de más.
Además, el panel de herramienta puede parpadear durante el minijuego y el bucle
lo interpreta como “fin”.

---

## 4. Fallos conocidos (y evidencia)

| Fallo | Evidencia | Estado |
|---|---|---|
| Rotura de línea durante el rojo | `docs/04-resultados.md`; ejecuciones registradas en `artifacts/fishing/` | Abierto; hipótesis: timing host-side + ROI de rojo incompleta |
| Falso fin de recobrado | `artifacts/fishing/live_auto_03/events.jsonl` (outcome `caught`, `idle=False` al final) | Abierto; el HUD idle no distingue vista lateral/gauge |
| Sin evidencia de captura | 0 capturas en docs/04; el run de ejemplo termina sin captura | Abierto |
| Picadura no siempre detectada | Depende de frames; el anzuelo aparece poco tiempo | ⚠️ |
| Apuntado impreciso | docs/04: el dedo se satura (~0.2 px/px) | P02 |
| Popups/diálogos | No hay handlers | P05 |

La evidencia visual incluida (`artifacts/fishing/live_auto_03/frames/021_bite.jpg`)
muestra el anzuelo dorado y el **anillo dorado del botón de acción**; es una
segunda señal de picadura que el código actual no explota.

---

## 5. Evidencia incluida

```
artifacts/fishing/live_auto_03/
  events.jsonl        # timeline de estados, detecciones, toques, rojo, resultado
  summary.json        # resumen de la ejecución
  frames/             # 24 frames de evento (UID enmascarado)
artifacts/frames/
  after_auto01.png    # línea echada y flotador
  rod_equipped_2.png  # HUD idle con caña equipada
  wheel_after2.png    # rueda de herramientas
  live_now.png        # estado idle
  templates_zoom.png  # plantillas de MaaPetit ampliadas (sin UID)
```

No se incluyen los bursts completos (142 MB), los vídeos de prueba ni los
artefactos de captura/benchmark de 41 MB. Están en el proyecto original si se
necesitan.

---

## 6. Mediciones clave (docs/04)

| Métrica | Valor |
|---|---|
| RTT Tailscale | 176–222 ms (mediana ≈207 ms) |
| Captura | 1024×640 @12 fps, 900 kbps |
| fps decodificados | 7,2–12,0 |
| Intervalo mediano | 124 ms (p90 335 ms) |
| Deriva | −0,02…0,1 s |
| `fish_det.onnx` | 34 ms (p90 42 ms) |
| `coastal_seg.onnx` | 15–18 ms |
| Arranque scrcpy | 4,5–7,3 s |
| Toque→cambio visual | ≈700 ms (cota superior, incluye animación) |

---

## 7. Investigación externa incluida

`research/` contiene los 7 documentos de la fase de investigación (MaaFramework,
ALAS, MaaPetit, comparación, mejoras de pesca, motor y plan por fases) y las
notas de issues. **No** incluye los clones de los repositorios (por tamaño y
licencia). Los documentos citan los commits exactos y distinguen
`[VERIFICADO]` / `[HIPÓTESIS]` / `[A VALIDAR]`.

Recomendación principal de esa investigación:

1. No sustituir la captura scrcpy.
2. Añadir timing device-side (MaaTouch `w ms`, Apache-2.0).
3. Portar `RoundLineLock`, `ignore_segments`, cresta bilateral y ROI ampliada.
4. Detectar la vista lateral/gauge y priorizar toast/diálogo sobre el HUD idle.
5. No adoptar MaaFramework completo todavía; probar un híbrido con
   `CustomController` en P03.

---

## 8. Preguntas para el auditor

1. ¿La arquitectura de `semiauto.py` es la base correcta o conviene separar ya
   `Device`/`Perception`/`State`/`Control`?
2. ¿El falso idle se corrige con un clasificador de vista lateral o con una
   máquina de estados más estricta?
3. ¿Merece la pena MaaTouch `w` o un daemon propio compatible con minitouch?
4. ¿Qué evidencia mínima hace falta para declarar una captura (toast, OCR,
   diálogo, contador)?
5. ¿Qué fase priorizar después de P01.5: P02 (apuntado) o P05 (recuperación)?
6. ¿Se puede/ quiere publicar el proyecto con una licencia? Hoy no tiene.

---

## 9. Reproducir (con precaución)

Requiere tablet, ADB, `ffmpeg`, `scrcpy-server` 5.0.1 y los modelos de MaaPetit
(no incluidos). No ejecutar mientras otra persona use la tablet.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
adb devices -l

# exploración
PYTHONPATH=src .venv/bin/python scripts/probe_capture.py --seconds 12
PYTHONPATH=src .venv/bin/python scripts/live_session.py --port 7801 &

# P01 semiautomática (manual: el usuario lanza en la tablet)
PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --mode manual

# analizar un run
PYTHONPATH=src .venv/bin/python scripts/fish_semiauto.py --analyze artifacts/fishing/live_auto_03
```

Parada de seguridad: `touch artifacts/STOP` o `Ctrl-C`; el código libera el
toque en `finally`.

---

## 10. Qué no se incluye y por qué

| Excluido | Motivo |
|---|---|
| `.venv/` (514 MB) | Entorno local; se recrea con `requirements.txt` |
| `research/MaaPetit/` (192 MB) | Clon AGPL-3.0-only; no se redistribuye |
| Modelos ONNX (≈52 MB) | Tamaño y licencias de terceros; descargar de MaaPetit/MaaCommonAssets |
| `artifacts/burst/` (142 MB) | Grabaciones masivas; solo se conserva evidencia seleccionada |
| `prueba-*.mp4`, `pantalla.png` | Evidencia inicial pesada; no aporta a la auditoría |
| `logs/` | Puede contener rutas/seriales; no es necesario |

Si el auditor necesita los modelos o un burst completo, se pueden compartir por
separado, no en un repo público.