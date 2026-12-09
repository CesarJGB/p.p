# Control de tensión y captura

## Qué evidencia hay sobre A/B
No se identificó una bifurcación explícita por las dos variantes de icono móvil descritas por el usuario. El código de PC verifica estado de HUD, mordida y rojo. Las clases del detector de peces representan borde dorado, no resistencia. Comentarios de run_reel_loop describen estados blanco/amarillo/naranja seguros y rojo peligroso, y reglas temporales del juego; no constituyen confirmación independiente de esos tiempos en Android. Observación A/B plausible, usar como hipótesis a validar con cuadros etiquetados, no como requisito de clasificación.

## Picadura
[agent/fishing_vision.py:518-541](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L518-L541): ROI 80,40,1120,620; escalas .72,.80,.88,.96,1,1.08,1.18,1.30; CC>=.78 y SQ>=.70; variantes assist más estrictas .90/.92. Funciones [agent/fishing_vision.py:758-901](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L758-L901) y [agent/fishing_vision.py:931-991](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L931-L991). La espera costera confirma anzuelo o diálogo, maneja retorno inesperado a HUD ([agent/action/coastal_fishing.py:947-1053](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L947-L1053)).

## Segmento rojo (no solo píxeles rojos)
[agent/fishing_vision.py:1032-1225](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L1032-L1225). ROI (80,100,1120,480). HSV OpenCV H,S,V:
| H | S min | V min |
|---|---:|---:|
|166–179|110|140|
|0–2|130|150|
|3–8|185|180|
|170–179|75|165|
|0–2|95|180|
Unión, mínimo60 px, dilatación 3×3, Hough rho1 theta π/180 threshold22 minLineLength55 maxLineGap16. Longitud euclídea >=75, hasta 4 candidatos no ignorados. Sea u=(dx,dy)/L y n=(-uy,ux); redness r=R-max(G,B). 40 muestras a lo largo, busca máximo en ±2 px y mide grosor hasta10 px a cada lado; flancos ±7,9,12. Al menos26 hits, grosor mediano<=6.5, ocupación roja flancos<=.18, mediana de min(r_c-mediana(flanco+),r_c-mediana(flanco-))>=45. Continuidad: >=25 puntos dentro de distancia perpendicular6 y proyección [0,L]; 9 bins, mínimo4 puntos/bin y 6 activos si L<130, sino5 puntos y4 activos. Filtra arena al atardecer, ropa, faroles, bordes; no garantiza inmunidad a artefactos H264.

## Fondo estático e identidad de línea
[agent/fishing_vision.py:588-683](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L588-L683). Compatibilidad angular modulo π: |((θb-θa+π/2) mod π)-π/2|<18° y distancia perpendicular del centro de b a recta a <=24. Fondo usa <=28 y proyección solapada con margen36. Durante lift 0.35..min(.95,lift-.10) cada .20s, hasta6 segmentos distintos en bg_ignore_segments; `ignore_segments` descarta compatibles antes de analizar. No es lista global: reset por ronda. RoundLineLock confirma dos observaciones geométricamente compatibles (None no borra automáticamente), combina bounding boxes con padding X110/Y75 recortado a bounds, ROI mínima140×60. Priorizar región, si no ve rojo buscar ROI completa, reset si encuentra fuera. Reset al despejar rojo. No equivale a seguir una línea blanca toda la captura.

## Máquina de estados reconstruida
[agent/fishing_vision.py:1479-1839](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L1479-L1839); constantes [agent/fishing_vision.py:549-560](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L549-L560).
```mermaid
stateDiagram-v2
 [*] --> Hookset
 Hookset --> SafeHold: lift 1.10s
 SafeHold --> RedPulse: rojo confirmado
 RedPulse --> RedPulse: hold 160ms / release 45ms
 RedPulse --> SafeHold: 1 cuadro sin rojo
 SafeHold --> Heartbeat: HDR sin rojo
 Heartbeat --> SafeHold: release 45ms / rearmar
 Hookset --> End: diálogo o HUD
 SafeHold --> End: diálogo o HUD
 RedPulse --> End: diálogo o HUD
 Heartbeat --> End: diálogo o HUD
 End --> [*]
```
Orden: parada/foco, capturar; diálogo nuevo libera enseguida, HUD idle confirmado 2 cuadros desde .80s, popup amigo desde .60s cada1s, lift incondicional 1.10s con muestreo fondo, luego rojo. Al entrar rojo si hold>=.08s, liberar y recapturar antes de volver a pulsar; hold160ms y release45ms repetidos mientras rojo, debounce de evento .35s. Sin rojo SDR hold continuo; HDR heartbeat 480ms/45ms. Sueños de ~.05-.055s son espera, no FPS garantizado. Si cuadro None en MaaPetit espera .05s y continúa, no hay la misma compuerta temporal de E01. Timeout 45s predeterminado, finally libera LMB. Micro-release verifica diálogo/HUD y evita iniciar nuevo lanzamiento. El comentario menciona snap tras .80s y reset con un frame sin input, que debe comprobarse en tablet. Duty cycle ideal 160/(160+45)=78%; HDR 480/525=91%, sin latencias añadidas.

## Resultado
`run_reel_loop` devuelve caught/new_catch/stopped/focus_lost/timeout, frames de toast, red_events. Idle no demuestra captura: [agent/action/coastal_fishing.py:1092-1159](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/action/coastal_fishing.py#L1092-L1159) y [agent/fishing_vision.py:1840-1847](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L1840-L1847) consultan señal de rotura si no toast. OCR y rareza [agent/fishing_vision.py:106-484](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/agent/fishing_vision.py#L106-L484). Keywords chinos de rotura: hilo roto/pez escapó/desenganchado; adaptar a español. Conservar outcomes ambiguos.

## Comparación Android E02
[src/petit/semiauto.py:59-71](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/src/petit/semiauto.py#L59-L71) usa 140/70ms, heartbeat 450/80ms general, lift1.10, timeout45, bite30; [src/petit/semiauto.py:638-808](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/src/petit/semiauto.py#L638-L808) programador temporal, protección stale >.60s, stream perdido3s y evita rearmar con idle. [src/petit/android_vision.py:315-420](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/src/petit/android_vision.py#L315-L420) replica HSV/Hough/cresta pero firma no incluye ignore_segments, no se observa RoundLineLock en bucle inspeccionado. Recomendación: trasladar fondo/lock, medir en 1024×640 con geometría real y evaluar separadamente A/B. Mantener guardas E01, no cambiar heartbeat general sin evidencia. Tensión real = tiempo entre eventos consumidos por juego; tiempo local de send no prueba recepción. Medir cola, jitter, edad y secuencia; validar liberación efectiva con cuadros posteriores o timestamp confirmado disponible.
