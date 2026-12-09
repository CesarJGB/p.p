# Arquitectura y flujo de control

## Entradas
`tasks/Fishing.json` declara tareas de punto fijo, patrulla costera, puente de bazar y pruebas de navegación/muelle. Las opciones inyectan `custom_action_param`: cantidad, duración, calidad, autoalimentación, registro y perfil. [tasks/Fishing.json:897-995](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/tasks/Fishing.json#L897-L995); opciones costeras [tasks/Fishing.json:316-566](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/tasks/Fishing.json#L316-L566). Registro Python `@agent_action("maapetit.coastal_fishing")` [agent/action/coastal_fishing.py:643-647](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L643-L647). El decorador registra CustomAction y envuelve la sesión, cancelación, excepciones y telemetría: [agent/registration.py:57-141](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/registration.py#L57-L141). No confundir configuración de opciones con implementación del algoritmo.

| Capa | Archivo / responsabilidad |
|---|---|
| Orquestación costera | [agent/action/coastal_fishing.py:3195-4844](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L3195-L4844): inicialización, bucle de patrulla y captura |
| Punto fijo | [agent/action/fishing.py:185-909](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/fishing.py#L185-L909): pesca sin patrulla |
| Puente | agent/action/bazaar_bridge_fishing.py, agent/bazaar_fishing_vision.py, resource/data/bazaar_bridge_atlas.npz (inventario; no reconstrucción íntegra) |
| Percepción | [agent/coastal_ai.py:32-579](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_ai.py#L32-L579): 3 redes; [agent/coastal_vision.py:226-4122](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_vision.py#L226-L4122): costa, peces, servo |
| Pesca común | [agent/fishing_vision.py:518-1847](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L518-L1847): HUD, anzuelo, línea, recogida; OCR y popups en el mismo archivo |
| Muelles | [agent/coastal_pier_pose.py:186-459](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/coastal_pier_pose.py#L186-L459): atlas y estimación local |
| Navegación | agent/navigation/controller.py, smooth_turn.py, models.py, beacon_nav.py, [agent/navigation/map_return.py:741-924](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/navigation/map_return.py#L741-L924) |
| Soporte | agent/food_vision.py, fishing_stop.py, fishing_stats.py, coastal_samples.py, fish_rarity.py, game_view.py, game_keys.py, task_control.py, ort_ctypes.py |
| Configuración | interface.json, tasks/Presets.json, options/GameKeys.json, options/Runtime.json, resource/pipeline/common.json, game_keys.json, runtime_options.json, resource/i18n/{zh_cn,en_us}.json |

Recursos inventariados: resource/image/fishing/{bite_icon,cast_bobber_hit,cast_bobber_miss,rod_action_icon,tool_tab,wheel_rod_icon}.png. resource/model/fish/fish_det.onnx, resource/model/coastal/{coastal_seg,reticle_cls}.onnx. OCR separado. resource/data/coastal_pier_atlas.npz. No se copiaron recursos.

## Flujo principal (reconstrucción)
```mermaid
flowchart TD
 A[Opciones de tarea] --> B[CustomAction y Runtime]
 B --> C[Equipar caña y cámara cenital]
 C --> D[Determinar lado del mar / escaneo]
 D --> E[Capturar cuadro; guardas de HUD y energía]
 E --> F[Segmentar agua y muelle; detectar peces]
 F --> G{Pez candidato confirmado?}
 G -->|No| H[Plan de costa y control de movimiento]
 H --> I{Atasco o costa perdida?}
 I -->|Sí| J[Desvío, giro o recuperar costa]
 I -->|No| E
 J --> E
 G -->|Sí| K[Frenar y verificar otro ángulo]
 K --> L[Servo del retículo]
 L -->|Hit| M[Soltar y confirmar lanzamiento]
 L -->|Cancelar| E
 M --> N[Esperar picadura]
 N --> O[Recoger y controlar tensión]
 O --> P[Confirmar resultado y restaurar cámara]
 P --> E
 E --> Q[Parada segura si límite o fallo irrecuperable]
```
Referencias: arranque [agent/action/coastal_fishing.py:3195-3460](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L3195-L3460); guardas [agent/action/coastal_fishing.py:3477-3662](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L3477-L3662); captura [agent/action/coastal_fishing.py:3662-3982](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L3662-L3982); navegación [agent/action/coastal_fishing.py:3983-4784](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L3983-L4784); final [agent/action/coastal_fishing.py:4784-4844](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L4784-L4844). El código es un bucle imperativo con contadores y ramas, no una FSM declarativa. Diagrama abstrae transiciones; no es copia de pipeline.
