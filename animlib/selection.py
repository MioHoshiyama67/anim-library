"""Экспорт и импорт подборки одним JSON: что включено и с какими привязками."""

from __future__ import annotations

import json
import time
from typing import Any

from . import __version__
from . import bindings as bnd

SELECTION_KIND = "anim-library-selection"
SELECTION_SCHEMA = 1


def export_selection(library, enabled_uids: list[str], overrides: dict[str, dict] | None = None) -> dict:
    overrides = overrides or {}
    items: list[dict] = []
    for uid in sorted(set(enabled_uids)):
        clip = library.by_uid.get(uid)
        if clip is None:
            continue
        override = overrides.get(uid) or {}
        if "when" in override:
            when, _ = bnd.normalize_when(override["when"])
        else:
            when = dict(clip.when)
        fade = bnd.clamp_fade(override.get("fade", clip.fade))
        slot = str(override.get("slot") or "").strip().lower()
        if slot not in bnd.CLIP_SLOTS:
            slot = ""
        raw_mode = override.get("mode")
        if isinstance(raw_mode, str) and raw_mode.strip():
            mode = bnd.normalize_mode(raw_mode)
        else:
            mode = bnd.mode_for_clip(when, slot)
        slot = slot or bnd.slot_for_mode(mode)
        items.append({
            "uid": clip.uid,
            "pack": clip.pack,
            "id": clip.id,
            "state": clip.state,
            "title": clip.title,
            "file": clip.file,
            "anim": clip.anim,
            "category": clip.category,
            "loop": bool(clip.loop),
            "fade": fade,
            "when": when,
            "slot": slot,
            "mode": mode,
            "dance": {"tempo": list(clip.dance_tempos), "reroll_secs": list(clip.dance_reroll)},
            "local_only": bool(clip.local_only),
        })
    return {
        "schema": SELECTION_SCHEMA,
        "kind": SELECTION_KIND,
        "plugin": "anim-library",
        "version": __version__,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "count": len(items),
        "items": items,
    }


def _find_clip(library, item: dict):
    uid = item.get("uid")
    if isinstance(uid, str) and uid in library.by_uid:
        return library.by_uid[uid]
    pack = item.get("pack")
    clip_id = item.get("id")
    if isinstance(pack, str) and isinstance(clip_id, str):
        clip = library.by_uid.get(f"{pack}:{clip_id}")
        if clip is not None:
            return clip
    state = item.get("state")
    if isinstance(state, str) and state in library.by_state:
        return library.by_state[state]
    return None


def parse_selection(payload: Any) -> tuple[dict | None, str]:
    """Разобрать JSON подборки (строку или словарь)."""
    data = payload
    if isinstance(data, str):
        text = data.strip()
        if not text:
            return None, "Пустой JSON подборки."
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            return None, f"JSON подборки не читается: {exc}"
    if not isinstance(data, dict):
        return None, "Подборка должна быть JSON-объектом."
    kind = data.get("kind")
    if kind is not None and kind != SELECTION_KIND:
        return None, f"Это не подборка anim-library (kind={kind!r})."
    items = data.get("items")
    if not isinstance(items, list):
        return None, "В подборке нет списка items."
    return data, ""


def import_selection(
    payload: Any,
    library,
    store,
    *,
    replace: bool = True,
) -> dict:
    """Применить подборку: включить найденные клипы с их привязками.

    ``replace=True`` — набор включённых становится ровно тем, что в подборке;
    ``replace=False`` — клипы подборки добавляются к уже включённым.
    """
    data, error = parse_selection(payload)
    if data is None:
        return {"ok": False, "error": error}
    warnings: list[str] = []
    applied: list[str] = []
    missing: list[str] = []
    resolved: list[tuple[Any, dict]] = []
    seen: set[str] = set()
    items = data.get("items") or []
    object_items = 0
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            warnings.append(f"строка {index + 1}: не объект — пропущена")
            continue
        object_items += 1
        clip = _find_clip(library, item)
        if clip is None:
            label = item.get("state") or item.get("uid") or item.get("title") or f"строка {index + 1}"
            missing.append(str(label))
            continue
        if clip.uid in seen:
            continue
        seen.add(clip.uid)
        resolved.append((clip, item))

    if items and not object_items:
        return {"ok": False, "error": "В подборке нет ни одной корректной записи."}
    if items and not resolved:
        # Ничего не нашли — текущий выбор не трогаем.
        return {
            "ok": False,
            "error": "Ни один клип из подборки не найден в библиотеке.",
            "applied": [], "missing": missing, "warnings": warnings,
        }

    before = set(store.enabled())
    target_uids = {clip.uid for clip, _ in resolved}
    if replace:
        for uid in sorted(before - target_uids):
            store.set_enabled(uid, False)
            store.clear_override(uid)
    taken_slots: set[str] = set()
    for clip, item in resolved:
        store.set_enabled(clip.uid, True)
        when_default, _ = bnd.normalize_when(clip.when)
        if clip.category == bnd.DANCES_CATEGORY:
            when_default["music"] = [b for b in bnd.MUSIC_BANDS if b in (clip.dance_tempos or bnd.MUSIC_BANDS)]
            when_default["reroll_secs"] = bnd.clamp_reroll(clip.dance_reroll)
        else:
            when_default["music"] = []
            when_default["reroll_secs"] = list(bnd.DANCE_REROLL)
        when_raw = item.get("when")
        fade_raw = item.get("fade")
        override: dict[str, Any] = {}
        if isinstance(when_raw, dict):
            when, when_warnings = bnd.normalize_when(when_raw)
            for message in when_warnings:
                warnings.append(f"{clip.state}: {message}")
            override["when"] = when
        raw_slot = str(item.get("slot") or "").strip().lower()
        if raw_slot not in bnd.CLIP_SLOTS:
            raw_slot = ""
        raw_mode = item.get("mode")
        if isinstance(raw_mode, str) and raw_mode.strip():
            mode = bnd.normalize_mode(raw_mode)
        elif raw_slot:
            mode = bnd.mode_for_clip(override.get("when") or {}, raw_slot)
        else:
            # старые подборки без момента воспроизведения: берём режим из when
            mode = bnd.mode_for_clip(override.get("when") if isinstance(override.get("when"), dict) else when_default, "")
        slot = raw_slot or bnd.slot_for_mode(mode)
        if slot and slot in taken_slots:
            # слот уже занят другим клипом подборки — этот остаётся обычным состоянием
            slot, mode = "", "manual"
        elif slot:
            taken_slots.add(slot)
        if fade_raw is not None:
            fade = bnd.clamp_fade(fade_raw)
        else:
            fade = clip.fade
        when_final = bnd.normalize_when(override.get("when") if isinstance(override.get("when"), dict) else when_default)[0]
        if when_final == when_default and abs(fade - clip.fade) <= 1e-9 and not slot and mode == "manual":
            store.clear_override(clip.uid)
        else:
            store.set_override(
                clip.uid,
                when=when_final if (isinstance(when_raw, dict) or when_final != when_default) else None,
                fade=fade,
                slot=slot,
                mode=mode,
            )
        applied.append(clip.uid)

    # Слоты пунктов Anim Studio занимает один клип: освобождаем прежних владельцев.
    overrides_now = store.overrides()
    for clip, _item in resolved:
        mine = overrides_now.get(clip.uid) or {}
        my_slot = str(mine.get("slot") or "")
        if not my_slot:
            continue
        for uid, other in overrides_now.items():
            if uid == clip.uid or not isinstance(other, dict) or uid not in target_uids:
                continue
            if str(other.get("slot") or "") == my_slot:
                store.set_override(uid, slot="", mode="manual")

    removed = sorted(before - set(store.enabled()))
    return {
        "ok": True,
        "error": None,
        "applied": applied,
        "missing": missing,
        "removed": removed,
        "warnings": warnings,
        "enabled_count": len(store.enabled()),
    }
