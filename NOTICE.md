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
| [MaaTouch](https://github.com/MaaAssistantArknights/MaaTouch) | Referencia para timing device-side; **evaluado, no incorporado** en E04 | **Apache-2.0** | No |
| [scrcpy](https://github.com/Genymobile/scrcpy) | Servidor de captura/control | **Apache-2.0** | No (se instala aparte) |
| E04 Android (`android/e04_*`) | App neutra y helper local, código original | Propio (sin LICENSE de proyecto) | Sí (APK/jar en `artifacts/e04/build/`) |
| OpenCV | Visión | Apache-2.0 | vía pip |
| ONNX Runtime | Inferencia | MIT | vía pip |
| NumPy / SciPy | Cálculo | BSD-3-Clause | vía pip |
| PyAV | Decodificación H.264 E01 | BSD-3-Clause | vía pip (`av==19.0.2`) |
| FFmpeg | Códec embebido en el wheel de PyAV | LGPL/GPL según build | no se redistribuye el wheel |

Los modelos ONNX (`fish_det.onnx`, `coastal_seg.onnx`, `reticle_cls.onnx`) y las
plantillas de MaaPetit **no se redistribuyen** en este repositorio. Consulte
`research/README.md` y los avisos de MaaPetit para las condiciones de cada arte.

## Privacidad

Las capturas de `artifacts/` tienen el UID del juego enmascarado. No se incluyen
credenciales, direcciones Tailscale, seriales ADB ni logs de sesión. En la
evidencia E04 el campo `serial` se sustituyó por `masked`.
