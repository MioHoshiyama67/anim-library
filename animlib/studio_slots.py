"""Настройки копии «Контроллер Animation»: `animpacks/anim-studio-plus/studio.json`.

Библиотека больше не пишет в оригинальный Anim Studio и не подменяет его поля
`mouse.*` / `life.*`. Вместо этого она ведёт в `studio.json` копии раздел
`lib` — список клипов библиотеки с их привязками:

    {
      "state": "as_lib_ual_dance_loop", "title": "Танец",
      "file": "clips/anim-library/ual_dance_loop.glb",
      "category": "dances", "enabled": true, "loop": true, "fade": 0.35,
      "music": {"slow": false, "mid": true, "fast": false},
      "speed": 1.0, "idle": {"on": false, "weight": 0.15},
      "lib_state": "lib_ual_dance_loop"
    }

По этому разделу «Контроллер Animation» собирает в `animpack.toml` варианты
`idle` и `dance_slow|mid|fast` и блок библиотеки (`# anim-library: begin`).
Любое изменение `studio.json` помечается полем `libRev` — копия замечает новый
`libRev` и пересобирает набор.

Остальные поля `studio.json` (свои анимации Anim Studio, `life`, `mouse`,
`walk`, `work`, `reroll`, `smoothDance`, `beatSync` и т. д.) не меняются.
Перед записью создаётся резервная копия `studio.json.bak`; запись атомарная.
"""

from __future__ import annotations

import copy
import json
import logging
import time
from pathlib import Path

from . import bindings as bnd
from .setfile import atomic_write_text, read_text_exact

STUDIO_DIR_NAME = bnd.STUDIO_PACK_ID
STUDIO_BACKUP_SUFFIX = ".bak"
LIB_CLIPS_SUBDIR = "clips/anim-library"


def studio_json_path(paths) -> Path:
    return Path(paths.animpacks_dir) / STUDIO_DIR_NAME / "studio.json"


def _load(path: Path, log: logging.Logger | None = None) -> tuple[dict | None, bool, str]:
    try:
        text, bom = read_text_exact(path)
    except Exception as exc:  # noqa: BLE001
        return None, False, f"не удалось прочитать {path.name}: {exc}"
    if not text.strip():
        return {}, bom, ""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, bom, f"{path.name} повреждён: {exc}"
    if not isinstance(data, dict):
        return None, bom, f"{path.name} — не объект JSON"
    return data, bom, ""


def _valid_bands(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {b: bool(raw.get(b, False)) for b in bnd.MUSIC_BANDS}


def _clean_entry(raw: dict) -> dict:
    when, _ = bnd.normalize_when({
        "on_bored": bool((raw.get("idle") or {}).get("on")) if isinstance(raw.get("idle"), dict) else False,
        "bored_rate": (raw.get("idle") or {}).get("weight") if isinstance(raw.get("idle"), dict) else None,
        "music": [b for b in bnd.MUSIC_BANDS if (raw.get("music") or {}).get(b)] if isinstance(raw.get("music"), dict) else [],
        "reroll_secs": raw.get("reroll_secs"),
    })
    weight = when.get("bored_rate") if when.get("on_bored") else 0.15
    speed = bnd.clamp_speed(raw.get("speed", 1.0))
    state = str(raw.get("state") or "")
    file = str(raw.get("file") or "").replace("\\", "/").lstrip("/")
    if file and not file.startswith("clips/"):
        file = LIB_CLIPS_SUBDIR + "/" + file
    return {
        "state": state,
        "title": str(raw.get("title") or state),
        "pack": str(raw.get("pack") or ""),
        "pack_title": str(raw.get("pack_title") or ""),
        "category": str(raw.get("category") or "other"),
        "file": file,
        "source": str(raw.get("source") or ""),
        "loop": bool(raw.get("loop", False)),
        "fade": bnd.clamp_fade(raw.get("fade", bnd.FADE_DEFAULT)),
        "enabled": raw.get("enabled") is not False,
        "duration": float(raw.get("duration") or 0.0),
        "speed": round(speed, 3),
        "music": _valid_bands(raw.get("music")),
        "idle": {"on": bool(when.get("on_bored")), "weight": float(weight if weight is not None else 0.15)},
        "lib_state": bnd.lib_state_name(state) if state else "",
    }


def _clean_lib(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        state = str(item.get("state") or "").strip()
        if not state.startswith("as_lib_") or state in seen:
            continue
        entry = _clean_entry(item)
        if not entry["file"]:
            continue
        seen.add(state)
        out.append(entry)
    return out


def read_view(paths, log: logging.Logger | None = None) -> dict:
    """Текущее состояние копии: включены ли танцы, выбранные танцы и их темпы."""
    path = studio_json_path(paths)
    view: dict = {
        "ok": True, "exists": path.is_file(), "path": str(path), "error": None,
        "dance_on": True, "reroll": list(bnd.DANCE_REROLL), "reroll_mode": "interval",
        "beat_sync": True, "smooth_dance": True, "lib": {}, "dances": [],
    }
    if not path.is_file():
        return view
    data, _bom, err = _load(path, log)
    if data is None:
        view.update({"ok": False, "error": err})
        return view
    view["dance_on"] = data.get("danceOn") is not False
    view["reroll"] = bnd.clamp_reroll(data.get("reroll"))
    view["reroll_mode"] = "track" if data.get("rerollMode") == "track" else "interval"
    view["beat_sync"] = data.get("beatSync") is not False
    view["smooth_dance"] = data.get("smoothDance") is not False
    lib = _clean_lib(data.get("lib"))
    view["lib"] = {e["state"]: e for e in lib}
    dances = []
    for e in lib:
        if e["category"] != bnd.DANCES_CATEGORY:
            continue
        bands = [b for b in bnd.MUSIC_BANDS if e["music"].get(b)]
        dances.append({
            "state": e["state"], "title": e["title"], "enabled": e["enabled"],
            "music": bands, "speed": e["speed"], "pack_title": e["pack_title"],
            "loop": e["loop"], "fade": e["fade"],
        })
    view["dances"] = dances
    return view


def _spec_to_entry(
    spec: dict,
    existing: dict | None,
    override_when: dict | None,
    *,
    explicit_fade: float | None = None,
    force_enabled: bool = False,
) -> dict:
    """Собрать запись `lib` из спецификации клипа, сохранив правки, сделанные в контроллере.

    Правило слияния: перед записью studio.json перечитывается заново, и меняются
    только поля, которые изменило именно это действие библиотеки:
    ``override_when`` — явно сохранённые в библиотеке «от скуки»/темпы,
    ``explicit_fade`` — явно сохранённая плавность, ``force_enabled`` — галочка
    включения. Остальные разделяемые поля (``speed``, ``fade``, ``idle``,
    ``music``, ``enabled``) остаются такими, какими их записал контроллер.
    """
    base = existing or {}
    when_default, _ = bnd.normalize_when(spec.get("when"))
    when_effective, _ = bnd.normalize_when(spec.get("when_effective") or spec.get("when"))
    when_override = override_when if isinstance(override_when, dict) else None
    if existing is None and when_override is None:
        when_override = when_effective
    when_binding = when_override if when_override is not None else when_default
    speed = bnd.clamp_speed(base.get("speed", spec.get("speed", 1.0)) if existing is not None else spec.get("speed", 1.0))
    if explicit_fade is not None:
        fade = bnd.clamp_fade(explicit_fade)
    elif existing is not None:
        fade = bnd.clamp_fade(base.get("fade", bnd.FADE_DEFAULT))
    else:
        fade = bnd.clamp_fade(spec.get("fade", bnd.FADE_DEFAULT))
    if force_enabled:
        enabled = True
    elif existing is not None:
        enabled = base.get("enabled") is not False
    else:
        enabled = bool(spec.get("enabled", False))
    # Зацикливание, выставленное в контроллере (галочка «Зациклить» или подгонка
    # длительности), переживает синк: каталог задаёт его только для новой записи.
    if existing is not None:
        loop = bool(base.get("loop", spec.get("loop", False)))
    else:
        loop = bool(spec.get("loop", False))
    if existing is None or override_when is not None:
        # Новая запись или явное сохранение привязки в библиотеке — берём из when.
        music = _valid_bands({b: b in (when_binding.get("music") or []) for b in bnd.MUSIC_BANDS})
        idle_on = bool(when_binding.get("on_bored"))
        weight = when_binding.get("bored_rate") if idle_on else 0.15
        try:
            weight = float(weight) if weight is not None else 0.15
        except (TypeError, ValueError):
            weight = 0.15
        idle = {"on": idle_on, "weight": weight}
    else:
        # Запись уже есть — «от скуки» и темпы могли поменять в контроллере: сохраняем их.
        music = _valid_bands(base.get("music"))
        idle_raw = base.get("idle") if isinstance(base.get("idle"), dict) else {}
        idle = {"on": bool(idle_raw.get("on")), "weight": float(idle_raw.get("weight", 0.15) or 0.15)}
    entry = _clean_entry({
        "state": spec["state"],
        "title": spec.get("title") or spec["state"],
        "pack": spec.get("pack") or "",
        "pack_title": spec.get("pack_title") or "",
        "category": spec.get("category") or "other",
        "file": spec.get("file") or "",
        "source": spec.get("source") or "",
        "loop": loop,
        "fade": fade,
        "enabled": enabled,
        "duration": spec.get("duration") or 0.0,
        "speed": speed,
        "music": music,
        "idle": idle,
        "lib_state": bnd.lib_state_name(spec["state"]),
    })
    return entry


def _write(path: Path, data: dict, bom: bool, log: logging.Logger | None) -> tuple[bool, str]:
    try:
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        changed = atomic_write_text(path, text, bom=bom, backup=True)
        return changed, ""
    except Exception as exc:  # noqa: BLE001
        if log:
            log.warning("anim-library: не удалось записать studio.json копии: %s", exc)
        return False, f"Не удалось записать настройки «Контроллера Animation» (studio.json): {exc}"


def sync_library(
    paths,
    specs: list[dict],
    *,
    explicit: dict[str, dict] | None = None,
    reroll: list[int] | None = None,
    explicit_fade: dict[str, float] | None = None,
    force_enabled: set[str] | list[str] | None = None,
    log: logging.Logger | None = None,
) -> dict:
    """Свести раздел `lib` в studio.json копии со списком клипов библиотеки.

    ``specs`` — все клипы библиотеки (включённые и выключенные):
    ``state, title, pack, pack_title, category, file, source, loop, fade,
    enabled, duration, when`` (when — из каталога).
    ``explicit`` — ``{state: when}`` для клипов, чью привязку только что
    сохранили в библиотеке (её темп/скука переносятся в копию).
    ``explicit_fade`` — ``{state: fade}`` для клипов, чью плавность только что
    сохранили в библиотеке.
    ``force_enabled`` — состояния, у которых галочкой в библиотеке снят
    признак «выключено контроллером».
    ``reroll`` — новый общий интервал смены танцев [мин, макс], если менялся.

    Файл перечитывается заново перед записью; поля, изменённые в контроллере
    (``speed``, ``fade``, ``idle``, ``music``, ``enabled``), не перетираются.
    """
    log = log or logging.getLogger("animlib.studio")
    path = studio_json_path(paths)
    explicit = explicit or {}
    explicit_fade = explicit_fade or {}
    force_set = set(force_enabled or ())
    data: dict
    bom = False
    if path.is_file():
        loaded, bom, err = _load(path, log)
        if loaded is None:
            return {"ok": False, "changed": False, "error": err, "view": read_view(paths, log)}
        data = loaded
    else:
        data = {"version": 1, "anims": [], "reroll": list(bnd.DANCE_REROLL), "rerollMode": "interval",
                "smoothDance": True, "beatSync": True, "danceOn": True}
    before = copy.deepcopy(data)

    old_lib = _clean_lib(data.get("lib"))
    old_map = {e["state"]: e for e in old_lib}
    entries: list[dict] = []
    seen: set[str] = set()
    for spec in sorted(specs, key=lambda s: str(s.get("state") or "")):
        state = str(spec.get("state") or "")
        if not state.startswith("as_lib_") or state in seen:
            continue
        if not spec.get("enabled"):
            continue
        mode = str(spec.get("mode") or "")
        if str(spec.get("slot") or "") == "greet" or mode == "greet":
            # «При появлении» живёт только в блоке-дополнении (вместо greet) и в список копии не попадает.
            continue
        # В раздел `lib` копии попадают клипы, привязанные к пунктам Anim Studio
        # (им нужен собственный набор персонажа), а также автозапуск «под музыку»,
        # «от скуки» и «при появлении» — по ним копия строит танцы и варианты idle.
        # Клипы, включённые просто галочкой (режим manual) и без привязки, в список не идут.
        if not bnd.MODE_NEEDS_BASE.get(mode, False) and mode not in ("music", "bored"):
            continue
        seen.add(state)
        existing = old_map.get(state)
        override = explicit.get(state) if state in explicit else None
        fade_override = explicit_fade.get(state) if state in explicit_fade else None
        entries.append(_spec_to_entry(
            spec, existing, override,
            explicit_fade=fade_override,
            force_enabled=state in force_set,
        ))

    if entries:
        data["lib"] = entries
        # libRev меняется только при реальном изменении списка или привязок,
        # чтобы повторный sync не считался переприменением.
        if entries != old_lib or not data.get("libRev"):
            data["libRev"] = str(time.time_ns())
    else:
        # Нет включённых клипов — раздел не держим (studio.json остаётся как был).
        data.pop("lib", None)
        data.pop("libRev", None)

    if reroll is not None:
        data["reroll"] = bnd.clamp_reroll(reroll)

    if data == before:
        return {"ok": True, "changed": False, "error": None, "view": read_view(paths, log)}

    path.parent.mkdir(parents=True, exist_ok=True)
    changed, err = _write(path, data, bom, log)
    if err:
        return {"ok": False, "changed": False, "error": err, "view": read_view(paths, log)}
    return {"ok": True, "changed": changed, "error": None, "view": read_view(paths, log)}


def sync_studio_slots(
    paths,
    slots: dict[str, str],
    slot_prev: dict[str, str] | None = None,
    *,
    log: logging.Logger | None = None,
) -> dict:
    """Записать активные привязки в поля `mouse.*` / `life.*` файла studio.json копии.

    ``slots`` — ``{id слота: lib_state}``, например ``{"mouse.near": "lib_vu_wave"}``.
    ``slot_prev`` — прежние значения полей, занятых библиотекой (их запоминаем
    при первом назначении, чтобы вернуть при снятии привязки). Поле, которое
    пользователь сам поменял в Anim Studio, при снятии не перезаписывается.
    Возвращает ``{ok, changed, error, slot_prev}``.
    """
    log = log or logging.getLogger("animlib.studio")
    path = studio_json_path(paths)
    prev_in = slot_prev if isinstance(slot_prev, dict) else {}
    active = {
        s: str(slots[s]) for s in bnd.STUDIO_SLOT_FIELDS
        if isinstance(slots, dict) and slots.get(s)
    }
    active_prev = {
        s: str(prev_in[s]) for s in bnd.STUDIO_SLOT_FIELDS
        if prev_in.get(s) is not None
    }
    result_prev: dict[str, str] = {s: v for s, v in active_prev.items() if s in active}

    if not path.is_file():
        if not active and not active_prev:
            return {"ok": True, "changed": False, "error": None, "slot_prev": {}}
        return {
            "ok": False, "changed": False, "slot_prev": result_prev,
            "error": f"Не найден файл настроек «Контроллера Animation» (studio.json): {path}",
        }

    data, bom, err = _load(path, log)
    if data is None:
        return {"ok": False, "changed": False, "error": err, "slot_prev": result_prev}
    before = copy.deepcopy(data)
    original_prev = dict(active_prev)

    for slot_id, (section, field) in bnd.STUDIO_SLOT_FIELDS.items():
        sec = data.get(section)
        if not isinstance(sec, dict):
            sec = {}
            data[section] = sec
        current = sec.get(field)
        if slot_id in active:
            if slot_id not in result_prev:
                # Первое назначение: запоминаем прежнее значение поля (если оно было).
                if current not in (None, ""):
                    result_prev[slot_id] = str(current)
            sec[field] = active[slot_id]
        elif slot_id in original_prev:
            # Привязку сняли: возвращаем прежнее значение, только если в поле
            # всё ещё наша анимация (пользователь мог сам поменять его в Anim Studio).
            if isinstance(current, str) and current.startswith("lib_"):
                sec[field] = original_prev[slot_id]

    if data == before:
        return {"ok": True, "changed": False, "error": None, "slot_prev": result_prev}
    changed, werr = _write(path, data, bom, log)
    if werr:
        return {"ok": False, "changed": False, "error": werr, "slot_prev": active_prev}
    return {"ok": True, "changed": changed, "error": None, "slot_prev": result_prev}


def remove_library(paths, log: logging.Logger | None = None) -> dict:
    """Убрать записи библиотеки из studio.json (выключение плагина)."""
    log = log or logging.getLogger("animlib.studio")
    path = studio_json_path(paths)
    if not path.is_file():
        return {"ok": True, "changed": False, "error": None}
    data, bom, err = _load(path, log)
    if data is None:
        return {"ok": False, "changed": False, "error": err}
    before = copy.deepcopy(data)
    data.pop("lib", None)
    data.pop("libRev", None)
    if data == before:
        return {"ok": True, "changed": False, "error": None}
    changed, werr = _write(path, data, bom, log)
    if werr:
        return {"ok": False, "changed": False, "error": werr}
    return {"ok": True, "changed": changed, "error": None}
