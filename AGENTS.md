# Контекст проекта: Bake Viewer (перепечка текстур)

Git-репозиторий, ветка `main`.

Веб-тул для перепечки текстур (bake) с high-poly на low-poly через headless Blender:

- **`server.py`** — Python stdlib HTTP-сервер, порт **8765** (переопределяется env `BAKE_PORT`); запуск: `python server.py`; отдаёт `web/`, принимает `/bake` и `/decimate`, шлёт статистику в `info` / заголовке `X-Decimate-Info`.
- **`bake_web.py`** — Blender headless: импорт low/high, cage, Cycles-bake альбедо, экспорт `model.glb`; RESULT содержит `low_stats`/`high_stats` (polys/tris/verts).
- **`decimate.py`** — Blender headless: декимишн (COLLAPSE/UNSUBDIV/DISSOLVE/TARGET), RESULT содержит `verts/tris/polys_before/after`.
- **`export_fbx.py`** — экспорт FBX через Blender (риг-комната).
- **`web/index.html` + `web/app.js`** — фронт на Three.js (локальный `web/three.module.js` + `web/jsm/...`); версия кэша `?v=...` в теге script — **бампать при каждом изменении app.js**.

Особенности: много кириллицы в `app.js`/`index.html` — файлы в UTF-8, правки писать в UTF-8. Список комнат и фич — смотреть UI/код, в этот файл не вносится.
