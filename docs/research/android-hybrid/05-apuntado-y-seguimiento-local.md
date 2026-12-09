# Apuntado y seguimiento local

## Qué hay que resolver primero

En E03 el lanzamiento automático mantiene la caña pulsada por un tiempo y la libera. Aunque se detecte un pez en otro módulo, `_auto_cast` no vincula su posición al retículo. Históricamente el ajuste obtuvo ~0.2 px de retículo por px de dedo en horizontal, saturación y caídas a 200–310 px del pez. El dato es de una exploración y no se generaliza a ambos ejes. El problema principal de precisión es **cerrar el lazo en la vista de apuntado y alcanzar una zona útil**, con independencia del lugar donde ejecute. [Rutina E03](https://github.com/CesarJGB/p.p/blob/6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf/src/petit/semiauto.py#L788-L810) · [Mediciones iniciales](https://github.com/CesarJGB/p.p/blob/3c828a462f4f050deb0082b248195833c41b18e9/docs/04-resultados.md)

MaaPetit localiza el indicador y clasifica su crop. Reancla el objetivo cuando el hold cambia de encuadre, mantiene pista del pez, usa error retículo–objetivo con anticipación y ganancia adaptada, limita movimientos, detecta saturación, microajusta y cancela si no acredita caída. El código de PC usa movimientos relativos de ratón. En Android el botón de la caña se convierte en joystick al mantenerlo. El desplazamiento y su efecto pueden obedecer a una zona muerta, límite radial y una dinámica de velocidad o posición. Conservar la estructura y calibrar planta, ganancias y plazos de nuevo. [Servo de MaaPetit](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L3232-L4122) · [Auditoría anterior](https://github.com/CesarJGB/p.p/blob/7d5930c4398a6c0d80e55cdd9be22997785846b0/docs/research/maapetit-fishing/05-aproximacion-apuntado-lanzamiento.md)

## Contrato del controlador

Las entradas incluyen identidad de intento/pez y observación, `geometry_id`, posición/velocidad e incertidumbre de pista, centro y clase de retículo con confianza, máscara de zona alcanzable, ocupación HUD y acción anterior con timestamp. El controlador puede mantener posición, MOVE de joystick con límite, orientación previa, terminar lanzamiento autorizado o pedir cancelación. El módulo acepta fuente de frames y actuador por interfaz. Durante una misión hay una sola instancia con autoridad.

```mermaid
stateDiagram-v2
  [*] --> Adquirir
  Adquirir --> Anclar
  Anclar --> Corregir
  Corregir --> Verificar: zona útil acreditada
  Corregir --> Cancelar: pérdida, plazo o saturación
  Verificar --> Lanzar: caída habilitada
  Verificar --> Cancelar: contradicción
  Lanzar --> Comprobar
  Cancelar --> Comprobar: resolver estado de línea
  Comprobar --> [*]
```

1. **Adquirir y orientar.** Confirmar estado de caña, elegir un pez elegible en agua y verificar alcance previsto. Si queda fuera del rango útil, orientar cámara/reposicionar antes de DOWN. Bloquear ID durante el gesto y detener ante dos tracks indistinguibles.
2. **Reanclar.** Tras DOWN esperar confirmación de la vista de apuntado con nuevo cuadro. Ajustar transformación por zoom/cambio de cámara usando anclas visuales, volver a detectar cerca de la predicción y exigir evidencia fresca para atribuirlo al mismo pez. Separar movimiento de cámara y movimiento de pez.
3. **Calibrar gesto.** Sobre escenas de laboratorio, barrer pequeños desplazamientos positivos y negativos en X/Y, diagonales y distancias radiales, con duración fija. Medir inicio, zona muerta, límite, histéresis y desplazamiento del retículo por tiempo. Ajustar matriz 2×2 por perfil si existe acoplamiento. Distinguir mando absoluto de velocidad por residuo temporal. Registrar pantallas/reorientación. Volver a neutro y resolver contacto entre pruebas.
4. **Corregir con filtro temporal.** `error = objetivo_predicho - retículo`. Usar velocidad relativa y tiempo estimado de acción y caída, acotados por edad e incertidumbre. Comenzar con pasos/velocidad proporcionales, banda muerta medida, saturación y anti-windup si se añade integral. Actualizar en cuadro fresco, registrar comando y primera respuesta. Cuando no hay respuesta suficiente bajo varios MOVE útiles, retroceder a neutro y cancelar/reorientar. Más MOVE sin nueva observación no es mayor frecuencia útil.
5. **Autorizar caída.** Exigir pista vigente, clase/centro del retículo coherentes, error bajo el radio útil medido y estabilidad durante una ventana corta. `solid` es una evidencia visual. Comprobar reglas en Android. Confirmar caída observada del flotador con su distancia a la posición interpolada del pez en el instante correcto. Clasificar «lanzó fuera», «sin flotador verificable», «señal útil» y «cancelado».
6. **Cancelar con semántica acreditada.** Un UP en la zona válida puede lanzar. Probar mecanismo visible de cancelación, y ruta de retículo inválido solo si se verifica que funciona en Android. Pérdida de visibilidad permite liberar por seguridad aunque el resultado sea incierto. Si aparece línea activa, retraer únicamente con estado E03 autorizado. Ningún nuevo hold hasta reconciliar estado.

## VPS frente a Android

| Propiedad | VPS con A/B | Android con D selectivo |
| --- | --- | --- |
| Cadencia | Limitada por escena, perfil de vídeo y gaps. B estabiliza el pulso y no adelanta la observación. Para calibrar, usar pasos discretos y esperar confirmación. | Puede aplicar MOVE sobre una observación reciente con última muestra disponible, manteniendo el control de cadencia y la captura local. Ensayar 12/20/30 Hz efectivos y medir saturación. |
| Anticipación | Con alta variabilidad requiere estimar edad, reducir ganancia o cancelar más. Puede funcionar con enlace rápido y peces lentos. | Reduce retardo y horizonte de predicción. El error sigue dependiendo del zoom, cámara, máscara y calidad del tracker. |
| Calibración y costes | Más fácil inspeccionar evidencias y reproducir el código existente. Un remoto sirve como referencia de paridad. | Facilita estimar dinámica y latencia con un mismo dominio de reloj. Añade CPU/GPU, reinicios, permisos y un contrato de identidad coherente. |

Diseñar P11/P12/P14 como módulo independiente **desde el comienzo**. Mantener detección ONNX remota de sondeo mientras un tracker local barato sostenga el objetivo revalidado. Si la red pierde frames para reanclar antes de orientar o hay pérdidas frecuentes, probar el detector local solo en la ventana de reacquisición. H03 empareja el mismo controlador y backend entre VPS y Android, mide radial p50/p90/p95, tiempo de convergencia, pérdida de ID, cancelaciones correctas, falsos lanzamientos y caída útil sobre **todos los intentos elegibles**. Adoptar módulo local con evidencia de precisión o de margen y coste aceptable. [Compuertas H03](10-plan-validacion-experimental.md)
