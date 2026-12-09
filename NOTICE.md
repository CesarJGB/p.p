# NOTICE — licencias y terceros

Este snapshot **no declara una licencia de proyecto**. Sin un archivo `LICENSE`,
el código queda, por defecto, con todos los derechos reservados. Antes de
redistribuirlo o aceptar contribuciones, el titular debería elegir una licencia.

## Componentes de terceros

| Componente | Uso | Licencia | ¿Se incluye? |
|---|---|---|---|
| [MaaPetit](https://github.com/architect9331/MaaPetit) | Referencia de algoritmos, modelos y plantillas | **AGPL-3.0-only** | No (clon excluido) |
| [MaaFramework](https://github.com/MaaXYZ/MaaFramework) | Investigación / posible integración | **LGPL-3.0** | No |
| [AzurLaneAutoScript](https://github.com/LmeSzinc/AzurLaneAutoScript) | Investigación comparativa | **GPL-3.0** | No |
| [MaaTouch](https://github.com/MaaAssistantArknights/MaaTouch) | Referencia para timing device-side; **evaluado, no incorporado** en E04/P11 | **Apache-2.0** | No |
| [ByteTrack](https://github.com/FoundationVision/ByteTrack) | Referencia de tracking; **evaluado, no incorporado** en P11 | **MIT** | No |
| [OC-SORT](https://github.com/noahcao/OC_SORT) | Referencia de tracking; **evaluado, no incorporado** en P11 | **MIT** | No |
| [SORT](https://github.com/abewley/sort) | Referencia de tracking; **evaluado, no incorporado** en P11 | **GPL-3.0** | No |
| [ncnn](https://github.com/Tencent/ncnn) | Alternativa de inferencia móvil; no incorporada | BSD-3 (revisar componentes) | No |
| [LiteRT](https://github.com/google-ai-edge/LiteRT) | Alternativa de inferencia móvil; no incorporada | **Apache-2.0** | No |
| [scrcpy](https://github.com/Genymobile/scrcpy) | Servidor de captura/control | **Apache-2.0** | No (se instala aparte) |
| E04 Android (`android/e04_*`) | App neutra y helper local, código original | Propio (sin LICENSE de proyecto) | Sí (APK/jar en `artifacts/e04/build/`) |
| OpenCV | Visión | Apache-2.0 | vía pip |
| ONNX Runtime | Inferencia | MIT | vía pip |
| NumPy / SciPy | Cálculo | BSD-3-Clause | vía pip |
| PyAV | Decodificación H.264 E01 | BSD-3-Clause | vía pip (`av==19.0.2`) |
| FFmpeg | Códec embebido en el wheel de PyAV | LGPL/GPL según build | no se redistribuye el wheel |

Los modelos ONNX (`fish_det.onnx`, `coastal_seg.onnx`, `reticle_cls.onnx`) y las
plantillas de MaaPetit **no se redistribuyen** en este repositorio. El código
P14.1 (`src/petit/aiming/`, `src/petit/trajectory.py`), el contrato de
trayectoria y la extensión DOWN/MOVE/UP de `android/e04_touch/` son originales
de este proyecto; no se copió código de MaaPetit, MaaTouch, MaaFramework ni ALAS. Consulte
`research/README.md`, los avisos de MaaPetit y
[`docs/p11-investigacion-externa.md`](docs/p11-investigacion-externa.md) para las
condiciones de cada arte. El código de `src/petit/perception/`,
`src/petit/clock_sync.py`, los helpers de verificación y la documentación P11 son
originales de este proyecto; no se copió código de los proyectos evaluados.

## Privacidad

Las capturas de `artifacts/` tienen el UID del juego enmascarado. No se incluyen
credenciales, direcciones Tailscale, seriales ADB ni logs de sesión. En la
evidencia E04 el campo `serial` se sustituyó por `masked`.
