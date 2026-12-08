# Investigación tecnológica — Petit Automation

**Directorio independiente.** Este árbol no forma parte de `~/petit-automation` ni
modifica su código, su tablet ni sus procesos. Es el resultado de una fase de
investigación comparativa (sin pruebas físicas) solicitada el 2026-12-08.

## Snapshot exacto analizado

| Proyecto | Commit | Versión / tag | Licencia | Tamaño |
|---|---|---|---|---|
| [MaaFramework](https://github.com/MaaXYZ/MaaFramework) | `cb46cdb72ea81695e5c6961e19cca24456d043fd` | `v6.0.0-4-gcb46cdb` (tags hasta `v6.0.0`, incl. betas) | **LGPL-3.0** | 11 MB |
| [AzurLaneAutoScript (ALAS)](https://github.com/LmeSzinc/AzurLaneAutoScript) | `4c00b7dbd68a9be8c88679e5f6c2e370b4bb27b5` | `v2026.10.09-239-g4c00b7db` | **GPL-3.0** | 202 MB |
| [MaaPetit](https://github.com/architect9331/MaaPetit) | `46f9914938693a2c1cf837feaf9c1f2c43732d08` | `v0.2.2-4-g46f9914` | **AGPL-3.0-only** | referencia local |
| [MaaTouch](https://github.com/MaaAssistantArknights/MaaTouch) | `a1e003ccef0fd039b9ae7263179e3de74ce654e4` | — | **Apache-2.0** | 528 KB |
| `petit-automation` (nuestro proyecto) | solo lectura | Fase 2 / P01 | — | — |

En este repositorio público **no se incluyen los clones** de `repos/` (por tamaño
y licencia); solo los documentos en `docs/` y las notas de incidencias en
`notes/`. Los commits exactos analizados están en la tabla superior.

## Reglas de esta investigación

- **No** se controló la tablet, ni ADB, ni scrcpy, ni Tailscale **durante esta
  fase de investigación**.
- **No** se modificó `~/petit-automation`.
- **No** se ejecutaron pruebas nuevas de juego. Todo hallazgo es de código,
  documentación, historial o incidencias; las hipótesis se marcan como tales. Las
  capturas P01 citadas son artefactos existentes, no pruebas de esta fase.
- Los repositorios se clonaron en un directorio independiente para no interferir
  con el agente que trabaja en la pesca.

## Hallazgos principales

1. **No sustituir la captura scrcpy.** El `AdbController` de MaaFramework lanza
   un proceso `adb` por captura; en Tailscale (207 ms RTT) es inviable para
   12 fps. Nuestro stream H.264 persistente es la pieza correcta.
2. **El mayor problema de la pesca es el timing, no la visión.** Los holds de
   45–160 ms enviados con `sleep` del host no son fiables; MaaTouch
   (Apache-2.0) permite `w ms` en el dispositivo y es la mejora de mayor
   impacto.
3. **MaaPetit ya resolvió la línea roja** con `RoundLineLock`,
   `ignore_segments`, cresta bilateral y ROI ampliada; nuestro port actual no
   tiene esas guardas.
4. **El falso “idle” durante el minijuego** explica que se corte el recobrado:
   hace falta un clasificador de vista lateral/gauge y priorizar
   toast/diálogo sobre el HUD de herramienta.
5. **MaaFramework es un buen orquestador, no un buen capturador para nosotros.**
   Su `CustomController` en Python permitiría un híbrido; su pipeline/OCR/NN
   son valiosos para P03, no para el bucle de P01.
6. **ALAS aporta los patrones de robustez 24/7** (benchmark de captura, page
   graph, stuck detection, error bundle, scheduler), pero es GPL-3.0 y 1280×720.
7. **MaaPetit es la mejor fuente de algoritmos/modelos**, pero es AGPL-3.0 y
   Win32; se reutilizan ideas/modelos, no código.
8. **La fase P01.5 debe centrarse en una captura real repetible**, no en ampliar
   funcionalidades.

## Documentos

1. [`docs/01-maaframework.md`](docs/01-maaframework.md) — arquitectura, captura,
   control táctil, MaaTouch, OCR/ONNX, pipeline, agente Python, errores y
   compatibilidad Linux/Android/ADB remoto.
2. [`docs/02-azurlane-autoscript.md`](docs/02-azurlane-autoscript.md) — dispositivo,
   métodos de captura/control, OCR, grafo de UI, scheduler, recuperación,
   diagnóstico y límites.
3. [`docs/03-maapetit-componentes.md`](docs/03-maapetit-componentes.md) — inventario
   de componentes reutilizables de MaaPetit (pesca, costa, comida, navegación,
   diagnóstico) y su encaje en Android.
4. [`docs/04-comparacion-arquitectura.md`](docs/04-comparacion-arquitectura.md) —
   comparación con nuestra arquitectura actual, brechas y decisión
   construir/reutilizar.
5. [`docs/05-mejoras-pesca.md`](docs/05-mejoras-pesca.md) — mejoras concretas para
   el minijuego: tensión, picadura, lanzamiento, resultado y tiempos.
6. [`docs/06-evolucion-motor.md`](docs/06-evolucion-motor.md) — propuesta de motor
   general de automatización visual, no una colección de macros.
7. [`docs/07-plan-integracion.md`](docs/07-plan-integracion.md) — plan por fases,
   ordenado por impacto, dependencia y dificultad.

## Cómo leer los hallazgos

- **`[VERIFICADO]`** — leído directamente en código, documentación, historial o
  incidencia del snapshot indicado.
- **`[HIPÓTESIS]`** — inferencia razonable que requiere una prueba física o un
  prototipo antes de adoptarse.
- **`[A VALIDAR]`** — el componente existe, pero su compatibilidad con *Petit
  Planet* en Android no está demostrada.

## Advertencia de licencias

MaaFramework es **LGPL-3.0** (se puede enlazar como biblioteca; los cambios a la
biblioteca deben compartirse). ALAS es **GPL-3.0** y MaaPetit es **AGPL-3.0-only**:
**no se debe copiar código de ellos a `petit-automation` sin aceptar su licencia**.
MaaTouch es **Apache-2.0** y es la pieza con mejor relación reutilización/licencia
para el control táctil. Los modelos y plantillas de MaaPetit pueden tener licencias
de terceros; consulte `THIRD_PARTY_NOTICES.md` del propio proyecto y valide cada
arte antes de redistribuirlo.