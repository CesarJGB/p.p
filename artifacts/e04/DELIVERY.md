# E04 — Entrega y verificación del remoto

| Campo | Valor |
| --- | --- |
| Repositorio | `git@github.com:CesarJGB/p.p.git` |
| Rama de entrega | `e04/actuador-recobrado` |
| SHA inicial obligatorio (E03) | `6e4fe21a1a1e4eebd441a750b6c5994c883dc4cf` |
| Commit E03 incorporado (test-only) | `381e74c` (cherry-pick de `7e87054`) |
| Commit de implementación/evidencia | `ce28c3e4ba314397e31826c8c3201777f64bb1d9` |
| SHA final | el commit que contiene este archivo (parte superior de la rama); se informa en la respuesta de entrega |
| `main` remoto | `3c828a462f4f050deb0082b248195833c41b18e9` (sin cambios) |

## Verificación ejecutada

```text
$ git push -u origin e04/actuador-recobrado
 * [new branch] e04/actuador-recobrado -> e04/actuador-recobrado

$ git rev-parse HEAD
ce28c3e4ba314397e31826c8c3201777f64bb1d9

$ git ls-remote origin refs/heads/e04/actuador-recobrado refs/heads/main
ce28c3e4ba314397e31826c8c3201777f64bb1d9  refs/heads/e04/actuador-recobrado
3c828a462f4f050deb0082b248195833c41b18e9  refs/heads/main
```

El remoto de la rama coincide con el commit de implementación. El commit de
metadatos que añade este archivo se publica a continuación; el SHA final de la
rama es el de ese commit y se verifica con `git ls-remote`.

## Veredicto

**PASS de E04** en política única, actuador medible y V03 física. Backend B
(local Android) seleccionado; backend A (scrcpy remoto) deshabilitado para
autonomía. No se acredita captura de juego; E05–E08 quedan fuera de alcance.
