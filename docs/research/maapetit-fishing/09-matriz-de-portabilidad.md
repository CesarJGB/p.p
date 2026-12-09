# Matriz de portabilidad

1 directo técnico; 2 adaptador; 3 equivalente; 4 incompatible directo; 5 evidencia física adicional. Clasificaciones múltiples posibles. No son autorización jurídica.

| Componente | p.p E02 | Clase | Acción |
|---|---|---|---|
| FishDetectorAI | FishDetector en vision.py:59 | 1/2 | Revisar hash, gate agua, HUD, muelle y confianza dinámica |
| SegmenterAI | Asset inventariado, uso no confirmado en bucle E02 | 2 | Exponer máscaras strict/steer con geometría |
| ReticleClassifier | vision.py:126; ReticleFinder:172 | 2 | Conservar inferencia; reanclaje y calibración de móvil |
| plan_coastal_contour_2d | No localizado equivalente en árbol E02 | 1/2/5 | Planner puro con escala y avatar calibrados |
| Movimiento forward/WASD y relative_camera | scrcpy touch | 4/3/5 | Adapter joystick, yaw/pitch, liberación, medir respuesta |
| Detección pier y surf | Sin integración patrulla observada | 2 | Añadir máscara y detour tras navegación base |
| Atlas pier 3-DOF | No localizado | 2/5 | Verificar vista/atlas Android, no asumir mismos keyframes |
| ORB progreso / MAD tierra | No localizado | 2/5 | Medir con cámara móvil, excluir agua dinámica |
| Mapa M y beacon | No localizado | 3/5 | UI táctil y OCR español, recuperación posterior |
| Bite y HUD | AndroidFishingVision | 2 | Mantener HUD crema, no usar Tab literal |
| Red-line HSV/Hough | AndroidFishingVision.detect_red_line | 2 | Fondo y lock, escalar umbrales |
| Reel loop | SemiAutoFisher._reel | 2/5 | Conservar scheduling y guardas de frame; evaluar A/B |
| OCR catch y popups | score_catch_toast, sin evidencia OCR equivalente | 3 | Confirmar resultado y ambigüedad |
| Autoalimentación Z | No localizado | 3/5 | Precheck y gesto de alimento, máximo intentos |
| Runtime/cancel MaaFramework | ScrcpyClient + FramePacket + E02 | 4/3 | No sustituir arquitectura; guardas propias |

Referencias p.p: [src/petit/vision.py:20-211](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/src/petit/vision.py#L20-L211), [src/petit/android_vision.py:29-446](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/src/petit/android_vision.py#L29-L446), [src/petit/semiauto.py:245-990](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/src/petit/semiauto.py#L245-L990), [docs/03-port-maapetit.md:1-45](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/docs/03-port-maapetit.md#L1-L45). El documento previo dice mismos tiempos pero el bucle semiauto E02 tiene parámetros Android distintos; código tiene prioridad. El HUD de acción NCC está desaconsejado por comentarios recientes de AndroidFishingVision: herramienta crema 0.46–.54 idle vs0 cast, acción NCC .955 indistinguible. No adoptar vieja descripción del port sin contrastar.

## Tiempo y geometría
1280×720 de referencia vs 1024×640 capturado (tablet nativa 2800×1752). Usar transformaciones explícitas y ROI normalizadas, no asumir que x/y se escalan igual o que una silueta conserva tamaño. En remoto, delta de control y edad de observación no se deducen solo de FPS. Presupuesto para una acción: T=edad del cuadro+inferencia+decisión+cola+inyección+espera de render. Jitter y paquetes viejos afectan más a lift/rojo que a patrulla lenta. E01 y E02 son ventajas propias: identidad de sesión/geometría/PTS y escritura asíncrona. No migrar MaaFramework por defecto. No extrapolar benchmarks de Windows a VPS.
