"""Небольшие хранилища плагина в `<папка плагина>/data/`:

- `state.json` — что включено в набор и изменённые привязки (`overrides`);
- `profiles.json` — профили по моделям: оценки «подходит / не подходит»,
  привязка морфов, калиброванный вес мимики, таймаут, веса покоя.

Запись атомарная; повреждённый JSON не роняет плагин: файл откладывается в
сторону как `*.corrupt-<время>`, работа продолжается с пустым состоянием.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from . import bindings as bnd
from .setfile import atomic_write_text

DEFAULT_WEIGHT = 0.6
DEFAULT_TIMEOUT = 4.0
TIMEOUT_MIN = 1.0
TIMEOUT_MAX = 30.0
_KEEP = object()


def _read_json(path: Path, default: dict, log: logging.Logger) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return json.loads(json.dumps(default))
    except OSError as exc:
        log.warning("anim-library: не удалось прочитать %s: %s", path, exc)
        return json.loads(json.dumps(default))
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("не объект")
        return data
    except (json.JSONDecodeError, ValueError) as exc:
        log.warning("anim-library: %s повреждён (%s) — откладываю в сторону", path.name, exc)
        try:
            path.replace(path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
        except OSError:
            pass
        return json.loads(json.dumps(default))


def _write_json(path: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text, backup=False)


class StateStore:
    """Выбранные клипы и переопределённые привязки."""

    def __init__(self, path: Path, log: logging.Logger | None = None):
        self.path = Path(path)
        self.log = log or logging.getLogger("animlib.state")
        self._lock = threading.RLock()
        self._data: dict | None = None

    def _load(self) -> dict:
        if self._data is None:
            data = _read_json(self.path, {"version": 1, "enabled": [], "overrides": {}, "slot_prev": {}}, self.log)
            enabled = data.get("enabled")
            if not isinstance(enabled, list):
                enabled = []
            cleaned: list[str] = []
            for uid in enabled:
                if isinstance(uid, str) and uid and uid not in cleaned:
                    cleaned.append(uid)
            overrides: dict[str, dict] = {}
            raw_overrides = data.get("overrides")
            if isinstance(raw_overrides, dict):
                for uid, value in raw_overrides.items():
                    if not isinstance(uid, str) or not isinstance(value, dict):
                        continue
                    entry: dict[str, Any] = {}
                    if "when" in value:
                        when, _warnings = bnd.normalize_when(value.get("when"))
                        entry["when"] = when
                    if "fade" in value:
                        entry["fade"] = bnd.clamp_fade(value.get("fade"))
                    if "slot" in value:
                        slot = str(value.get("slot") or "").strip().lower()
                        entry["slot"] = slot if slot in bnd.CLIP_SLOTS else ""
                    if "mode" in value:
                        entry["mode"] = bnd.normalize_mode(value.get("mode"))
                    if entry:
                        overrides[uid] = entry
            slot_prev: dict[str, str] = {}
            raw_prev = data.get("slot_prev")
            if isinstance(raw_prev, dict):
                for slot_id, prev_value in raw_prev.items():
                    if slot_id in bnd.STUDIO_SLOT_FIELDS and isinstance(prev_value, str) and prev_value:
                        slot_prev[slot_id] = prev_value
            data = {"version": 1, "enabled": cleaned, "overrides": overrides, "slot_prev": slot_prev}
            self._data = data
        return self._data

    def _save(self) -> None:
        with self._lock:
            _write_json(self.path, self._load())

    def enabled(self) -> list[str]:
        with self._lock:
            return list(self._load()["enabled"])

    def is_enabled(self, uid: str) -> bool:
        with self._lock:
            return uid in self._load()["enabled"]

    def set_enabled(self, uid: str, enabled: bool) -> bool:
        """Вернуть новое значение; при изменении сохраняет файл."""
        with self._lock:
            data = self._load()
            currently = uid in data["enabled"]
            if bool(enabled) == currently:
                return currently
            if enabled:
                data["enabled"].append(uid)
            else:
                data["enabled"] = [u for u in data["enabled"] if u != uid]
            self._save()
            return bool(enabled)

    def overrides(self) -> dict[str, dict]:
        with self._lock:
            return json.loads(json.dumps(self._load()["overrides"]))

    def set_override(
        self,
        uid: str,
        when: dict | None = None,
        fade: float | None = None,
        slot: Any = _KEEP,
        mode: Any = _KEEP,
    ) -> None:
        """Обновить переопределение клипа (when, fade, слот и режим воспроизведения)."""
        with self._lock:
            data = self._load()
            entry = dict(data["overrides"].get(uid) or {})
            if when is not None:
                normalized, _ = bnd.normalize_when(when)
                entry["when"] = normalized
            if fade is not None:
                entry["fade"] = bnd.clamp_fade(fade)
            if slot is not _KEEP:
                name = str(slot or "").strip().lower()
                entry["slot"] = name if name in bnd.CLIP_SLOTS else ""
            if mode is not _KEEP:
                entry["mode"] = bnd.normalize_mode(mode)
            if entry:
                data["overrides"][uid] = entry
            else:
                data["overrides"].pop(uid, None)
            self._save()

    def clear_override(self, uid: str) -> None:
        with self._lock:
            data = self._load()
            changed = False
            if uid in data["overrides"]:
                del data["overrides"][uid]
                changed = True
            if data.get("slot_prev"):
                # Сброс привязки возвращает и запомненные прежние значения полей studio.json.
                data["slot_prev"] = {}
                changed = True
            if changed:
                self._save()

    def slot_prev(self) -> dict[str, str]:
        """Прежние значения полей studio.json, занятых библиотекой."""
        with self._lock:
            return dict(self._load().get("slot_prev") or {})

    def set_slot_prev(self, slot_prev: dict[str, str] | None) -> None:
        with self._lock:
            data = self._load()
            fresh: dict[str, str] = {}
            for slot_id, prev_value in (slot_prev or {}).items():
                if slot_id in bnd.STUDIO_SLOT_FIELDS and isinstance(prev_value, str) and prev_value:
                    fresh[slot_id] = prev_value
            if fresh != (data.get("slot_prev") or {}):
                data["slot_prev"] = fresh
                self._save()

    def replace_state(
        self,
        enabled: list[str],
        overrides: dict[str, dict],
        slot_prev: dict[str, str] | None = None,
    ) -> None:
        """Полностью заменить состояние (откат после неудачной записи)."""
        with self._lock:
            self._data = None
            fresh_enabled = [u for u in dict.fromkeys(enabled) if isinstance(u, str) and u]
            fresh_overrides: dict[str, dict] = {}
            for uid, value in (overrides or {}).items():
                if isinstance(uid, str) and isinstance(value, dict):
                    entry = {k: json.loads(json.dumps(value[k])) for k in ("when", "fade", "slot", "mode") if k in value}
                    if entry:
                        fresh_overrides[uid] = entry
            fresh_prev: dict[str, str] = {}
            for slot_id, prev_value in (slot_prev or {}).items():
                if slot_id in bnd.STUDIO_SLOT_FIELDS and isinstance(prev_value, str) and prev_value:
                    fresh_prev[slot_id] = prev_value
            self._data = {"version": 1, "enabled": fresh_enabled, "overrides": fresh_overrides, "slot_prev": fresh_prev}
            self._save()


def default_profile() -> dict:
    return {
        "verdicts": {},
        "morph_map": {},
        "weight": DEFAULT_WEIGHT,
        "timeout": DEFAULT_TIMEOUT,
        "rest": {},
    }


def _clean_profile(raw: Any) -> dict:
    profile = default_profile()
    if not isinstance(raw, dict):
        return profile
    verdicts = raw.get("verdicts")
    if isinstance(verdicts, dict):
        for uid, verdict in verdicts.items():
            if isinstance(uid, str) and verdict in ("fit", "unfit"):
                profile["verdicts"][uid] = verdict
    morph_map = raw.get("morph_map")
    if isinstance(morph_map, dict):
        for emotion, morph in morph_map.items():
            if emotion in ("happy", "angry", "sad", "relaxed", "surprised") and isinstance(morph, str):
                profile["morph_map"][emotion] = morph
    try:
        weight = float(raw.get("weight", DEFAULT_WEIGHT))
        if weight == weight:
            profile["weight"] = min(0.8, max(0.4, weight))
    except (TypeError, ValueError):
        pass
    try:
        timeout = float(raw.get("timeout", DEFAULT_TIMEOUT))
        if timeout == timeout:
            profile["timeout"] = min(TIMEOUT_MAX, max(TIMEOUT_MIN, timeout))
    except (TypeError, ValueError):
        pass
    rest = raw.get("rest")
    if isinstance(rest, dict):
        for morph, value in rest.items():
            if isinstance(morph, str) and isinstance(value, (int, float)) and not isinstance(value, bool):
                profile["rest"][morph] = min(1.0, max(0.0, float(value)))
    return profile


class ProfileStore:
    """Профили по моделям (ключ — подпись файла модели)."""

    def __init__(self, path: Path, log: logging.Logger | None = None):
        self.path = Path(path)
        self.log = log or logging.getLogger("animlib.profiles")
        self._lock = threading.RLock()
        self._data: dict | None = None

    def _load(self) -> dict:
        if self._data is None:
            data = _read_json(self.path, {"version": 1, "models": {}}, self.log)
            models_raw = data.get("models")
            models: dict[str, dict] = {}
            if isinstance(models_raw, dict):
                for key, value in models_raw.items():
                    if isinstance(key, str) and isinstance(value, dict):
                        models[key] = _clean_profile(value)
            self._data = {"version": 1, "models": models}
        return self._data

    def _save(self) -> None:
        with self._lock:
            _write_json(self.path, self._load())

    def has(self, key: str) -> bool:
        with self._lock:
            return key in self._load()["models"]

    def get(self, key: str, *, create: bool = True) -> dict:
        with self._lock:
            models = self._load()["models"]
            if key not in models:
                if not create:
                    return default_profile()
                models[key] = default_profile()
                self._save()
            return json.loads(json.dumps(models[key]))

    def update(self, key: str, **fields: Any) -> dict:
        with self._lock:
            models = self._load()["models"]
            profile = models.setdefault(key, default_profile())
            profile.update(fields)
            profile = _clean_profile(profile)
            models[key] = profile
            self._save()
            return json.loads(json.dumps(profile))

    def models(self) -> dict[str, dict]:
        with self._lock:
            return json.loads(json.dumps(self._load()["models"]))
