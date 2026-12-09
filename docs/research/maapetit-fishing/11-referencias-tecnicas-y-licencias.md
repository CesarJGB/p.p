# Referencias técnicas y límites de evidencia

- [MaaPetit commit](https://github.com/architect9331/MaaPetit/tree/46f9914938693a2c1cf837feaf9c1f2c43732d08), [historial](https://github.com/architect9331/MaaPetit/commits/main/), [issues](https://github.com/architect9331/MaaPetit/issues), [releases](https://github.com/architect9331/MaaPetit/releases).
- [Manual chino](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/docs/zh-cn/manual/features/fishing.md), [manual inglés](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/docs/en-us/manual/features/fishing.md), [changelog](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/CHANGELOG.md).
- [p.p E02](https://github.com/CesarJGB/p.p/tree/f26ea480305f45e566251536bee36ce2a190269b); [p.p main](https://github.com/CesarJGB/p.p/tree/3c828a462f4f050deb0082b248195833c41b18e9); inventario [config/e00_asset_inventory.json:1-28](https://github.com/CesarJGB/p.p/blob/f26ea480305f45e566251536bee36ce2a190269b/config/e00_asset_inventory.json#L1-L28).

| Archivo modelo | Bytes | Git blob SHA upstream |
|---|---:|---|
| fish_det.onnx | 12706973 | 56eda8f4f200a699b79441fb992634bac644f3a2 |
| coastal_seg.onnx | 7650710 | a159ce67e15da5e74bd32ce8d5556d519165c396 |
| reticle_cls.onnx | 224536 | 3974f6825688b337a859c53b4b51cb1bafaa8cc0 |
| coastal_pier_atlas.npz | 762212 | 98aeca73b767aaa8aa0e24b8b5e17a30cc4b2989 |

Git blob SHA no es SHA256 de contenido. Para verificación futura comparar SHA256 de ambos archivos en entorno autorizado. Sin inspeccionar bytes no se certifican opset, nodos, metadatos ni clases de entrenamiento, solo contrato del wrapper. Inventario p.p coincide en tamaños y documenta hashes privados. build/resource-models.lock.json solo fija OCR, no los tres modelos de pesca.

Por instrucción del usuario no se realizó auditoría legal. Se registran rutas de referencia, no conclusión de permiso: [LICENSE](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/LICENSE), [THIRD_PARTY_NOTICES.md](https://github.com/architect9331/MaaPetit/blob/46f9914938693a2c1cf837feaf9c1f2c43732d08/THIRD_PARTY_NOTICES.md), licenses/ y requirements.lock. Uso privado no demuestra licencia de modelos o recursos; no se copió código literal, modelos ni assets a la rama de documentación.

Método: lectura de árboles y rangos de archivos fijados, títulos de historial y reportes. No se ejecutó juego, ADB, scrcpy, tablet, tests ni instalaciones. No acceso al VPS. Investigación parcial: no todas las rutas del bazar, todas las ramas de visión, tests, PR diffs o comentarios, ni E03. Las referencias permanentes preceden decisiones en los documentos. No se inventan mediciones físicas.
