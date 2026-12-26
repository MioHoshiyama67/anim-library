"""Ядро плагина «Библиотека Animation»: связывает каталоги, набор, копию «Контроллера Animation» и эмоции.

Слои записи:
- блок-дополнение `animpacks/anim-studio-plus/animpack.toml` — клипы и состояния
  `as_lib_*` (и временная замена `greet` для показа на модели);
- блок собственного набора персонажа `animpacks/<animpack>/animpack.toml` — состояния
  `lib_<id>` для окон «Контроллера Animation» («Мышь и сон», «Время суток») и команд;
- раздел `lib` в `animpacks/anim-studio-plus/studio.json` — привязки библиотеки
  (темп музыки, «сама от скуки», скорость); по нему копия собирает варианты
  `idle` и `dance_slow|mid|fast` и `reroll_secs`.

Все публичные методы возвращают словарь с `ok` и не бросают исключений наружу:
любая ошибка попадает в журнал и в поле `error`, процесс плагина не падает.
"""

from __future__ import annotations

import functools
import json
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import DISPLAY_NAME, PLUGIN_ID, VERSION
from . import bindings as bnd
from . import catalogs, emotion_fx, emotions, importer, selection, state, studio_slots, vrm
from .paths import Paths
from .setfile import read_text_exact, remove_blocks
from .setmanager import SetManager, clip_problem


def _guarded(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self.log.exception("anim-library: ошибка в %s", method.__name__)
            return {"ok": False, "error": f"Внутренняя ошибка библиотеки: {exc}"}

    return wrapper


class AnimLibraryCore:
    def __init__(self, paths: Paths | None = None, log: logging.Logger | None = None):
        self.paths = paths or Paths.discover()
        self.log = log or logging.getLogger("animlib")
        self.state = state.StateStore(self.paths.state_file, self.log)
        self.profiles = state.ProfileStore(self.paths.profiles_file, self.log)
        self.setmgr = SetManager(self.paths, self.log)
        self.uploads = importer.UploadManager(self.paths, self.log)
        self.scheduler = emotions.EmotionScheduler()
        self._lock = threading.RLock()
        self._library: catalogs.Library | None = None
        self._model: dict | None = None
        self._preview_busy = False
        self._active_preview: dict | None = None  # {"uid", "state", "loop"} — идёт показ на модели
        self._shutdown_done = False
        # После перезагрузки плагина не оставляем на аватаре прошлый показ эмоции.
        try:
            emotion_fx.deactivate(self.paths, None, log=self.log)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("anim-library: не удалось снять старый блок эмоции при старте: %s", exc)

    # ── библиотека ──
    def library(self, refresh: bool = False) -> catalogs.Library:
        with self._lock:
            if self._library is None or refresh:
                self._library = catalogs.load_library(self.paths, self.log)
            return self._library

    def _model_dict(self) -> dict:
        """Модель активного персонажа с кэшем по отпечатку файла."""
        target = self.setmgr.resolve_target()
        char_id = str(target.get("character_id") or "none")
        char_name = str(target.get("character_name") or "")
        model_file = str(target.get("model") or "")
        model_path = target.get("model_path")
        fingerprint = (char_id, model_file, str(model_path))
        try:
            if model_path and Path(model_path).is_file():
                stat = Path(model_path).stat()
                fingerprint += (stat.st_size, stat.st_mtime_ns)
            else:
                fingerprint += (0, 0)
        except OSError:
            fingerprint += (0, 0)
        cached = self._model
        if cached is not None and cached["fingerprint"] == fingerprint:
            return cached
        info = vrm.inspect_model(model_path)
        key = vrm.model_signature(char_id, model_file or "model", model_path if model_path and Path(model_path).is_file() else None)
        profile = self.profiles.get(key)
        # Смена модели: живой эффект эмоции снимаем (нейтраль), слои мимики сбрасываются.
        try:
            if cached is not None and cached.get("key") != key:
                emotion_fx.deactivate(self.paths, None, log=self.log)
            else:
                emotion_fx.check_expiry(self.paths, self._emotion_base_path(), log=self.log)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("anim-library: не удалось обновить живой показ эмоции: %s", exc)
        # Смена модели: полный сброс слоёв мимики и пересчёт карты (карта считается заново в get_model_info/test_emotion).
        self.scheduler.on_model_changed(
            key,
            rest=profile.get("rest"),
            eye_morphs=[m.name for m in info.eye_morphs],
        )
        self.scheduler.set_weight(profile.get("weight", state.DEFAULT_WEIGHT))
        self.scheduler.set_timeout(profile.get("timeout", state.DEFAULT_TIMEOUT))
        self._model = {
            "fingerprint": fingerprint,
            "key": key,
            "character_id": char_id,
            "character_name": char_name,
            "character_kind": target.get("character_kind"),
            "model_file": model_file,
            "model_path": str(model_path) if model_path else None,
            "info": info,
            "profile": profile,
        }
        self.log.info(
            "anim-library: модель %s (%s), VRM=%s, морфов=%d",
            key, info.vrm_version if info.is_vrm else "не VRM", info.is_vrm, len(info.morphs),
        )
        return self._model

    def _studio_view(self) -> dict:
        return studio_slots.read_view(self.paths, self.log)

    def _effective_when(
        self,
        clip: catalogs.Clip,
        override: dict | None,
        lib_entry: dict | None = None,
        reroll: Any = None,
    ) -> dict:
        """Итоговые привязки клипа: каталог → правка библиотеки → правка в копии."""
        override = override or {}
        if isinstance(override.get("when"), dict):
            when, _ = bnd.normalize_when(override["when"])
        else:
            when, _ = bnd.normalize_when(clip.when)
        if clip.category == bnd.DANCES_CATEGORY:
            if not isinstance(override.get("when"), dict):
                when["music"] = list(clip.dance_tempos or bnd.MUSIC_BANDS)
                when["reroll_secs"] = list(clip.dance_reroll)
        else:
            when["music"] = []
        if lib_entry:
            # Разделяемые поля («от скуки», темпы) читаем из studio.json — туда их
            # пишут и библиотека, и контроллер; state.json их не дублирует.
            when["music"] = [b for b in bnd.MUSIC_BANDS if (lib_entry.get("music") or {}).get(b)]
            idle = lib_entry.get("idle") or {}
            when["on_bored"] = bool(idle.get("on"))
            try:
                weight = float(idle.get("weight", bnd.BORED_RATE_DEFAULT))
            except (TypeError, ValueError):
                weight = bnd.BORED_RATE_DEFAULT
            when["bored_rate"] = min(bnd.BORED_RATE_MAX, max(bnd.BORED_RATE_MIN, weight)) if when["on_bored"] else None
        if clip.category == bnd.DANCES_CATEGORY:
            when["reroll_secs"] = bnd.clamp_reroll(reroll if reroll is not None else when.get("reroll_secs"))
        else:
            when["reroll_secs"] = list(bnd.DANCE_REROLL)
            when["music"] = []
        return when

    def _default_when(self, clip: catalogs.Clip) -> dict:
        """Привязки по умолчанию для клипа: каталог + темпы/перекат для танцев."""
        when, _ = bnd.normalize_when(clip.when)
        if clip.category == bnd.DANCES_CATEGORY:
            when["music"] = [b for b in bnd.MUSIC_BANDS if b in (clip.dance_tempos or bnd.MUSIC_BANDS)]
            when["reroll_secs"] = bnd.clamp_reroll(clip.dance_reroll)
        else:
            when["music"] = []
            when["reroll_secs"] = list(bnd.DANCE_REROLL)
        return when

    def _clip_slot_mode(self, override: dict | None, when: dict | None = None) -> tuple[str, str]:
        """Слот и момент воспроизведения клипа по его переопределению."""
        override = override or {}
        slot = str(override.get("slot") or "").strip().lower()
        if slot not in bnd.CLIP_SLOTS:
            slot = ""
        raw_mode = override.get("mode")
        mode = bnd.normalize_mode(raw_mode) if isinstance(raw_mode, str) and raw_mode.strip() else ""
        mode_slot = bnd.slot_for_mode(mode) if mode else ""
        if mode_slot:
            slot = slot or mode_slot
        if not mode:
            mode = bnd.mode_for_clip(when or {}, slot)
        return slot, mode

    @staticmethod
    def _entry_enabled(uid: str, entry: Any, enabled: set[str] | None) -> bool:
        """Включён ли клип с учётом галочки из studio.json (поле `enabled` записи `lib`)."""
        if isinstance(entry, dict) and "enabled" in entry:
            return entry.get("enabled") is not False
        return True if enabled is None else uid in enabled

    def _effective_fade(self, clip: catalogs.Clip, override: dict | None, entry: Any) -> float:
        """Плавность: из studio.json, если запись там есть (иначе — правка библиотеки/каталог)."""
        override = override or {}
        if isinstance(entry, dict) and entry.get("fade") is not None:
            return bnd.clamp_fade(entry.get("fade"))
        return bnd.clamp_fade(override.get("fade", clip.fade))

    @staticmethod
    def _entry_speed(entry: Any) -> float:
        if isinstance(entry, dict):
            return bnd.clamp_speed(entry.get("speed", 1.0))
        return 1.0

    def _enabled_specs(
        self,
        library: catalogs.Library | None = None,
        extra_uids: tuple[str, ...] | list[str] = (),
        explicit: dict[str, dict] | None = None,
        force_enabled: set[str] | list[str] | None = None,
        explicit_fade: dict[str, float] | None = None,
    ) -> list[dict]:
        lib = library or self.library()
        view = self._studio_view()
        overrides = self.state.overrides()
        enabled = set(self.state.enabled())
        force_set = set(force_enabled or ())
        explicit_fade = explicit_fade or {}
        explicit_map: dict[str, dict] = {}
        for extra in extra_uids:
            if extra not in lib.by_uid:
                continue
            extra_ov = overrides.get(extra) or {}
            if isinstance(extra_ov.get("when"), dict):
                explicit_map[lib.by_uid[extra].state] = extra_ov["when"]
        for state, when in (explicit or {}).items():
            if state not in explicit_map and isinstance(when, dict):
                explicit_map[state] = when
        specs: list[dict] = []
        seen_states: set[str] = set()
        uids = list(self.state.enabled()) + [u for u in extra_uids if u not in enabled]
        for uid in uids:
            clip = lib.by_uid.get(uid)
            if clip is None or clip.state in seen_states:
                continue
            override = overrides.get(uid) or {}
            entry = (view.get("lib") or {}).get(clip.state)
            # Клип, выключенный в контроллере (db.lib[].enabled=false), в блок не идёт,
            # пока его не включат снова (или не показывают на модели / не форсируют).
            if uid not in extra_uids and clip.state not in force_set and not self._entry_enabled(uid, entry, enabled):
                continue
            when = self._effective_when(clip, override, entry, view.get("reroll"))
            if clip.state in explicit_map:
                when = dict(explicit_map[clip.state])
            slot, mode = self._clip_slot_mode(override, when)
            fade = bnd.clamp_fade(explicit_fade[clip.state]) if clip.state in explicit_fade else self._effective_fade(clip, override, entry)
            speed = self._entry_speed(entry)
            if not Path(clip.abs_path).is_file():
                self.log.warning("anim-library: файл клипа %s пропал: %s", clip.state, clip.abs_path)
                continue
            seen_states.add(clip.state)
            specs.append({
                "uid": clip.uid,
                "state": clip.state,
                "title": clip.title,
                "pack": clip.pack,
                "pack_title": clip.pack_title,
                "ext": Path(clip.file).suffix or ".glb",
                "source_path": clip.abs_path,
                "anim": clip.anim,
                "loop": clip.loop,
                "fade": fade,
                "speed": speed,
                "when": when,
                "when_catalog": bnd.normalize_when(clip.when)[0],
                "category": clip.category,
                "duration": clip.duration or 0.0,
                "slot": slot,
                "mode": mode,
                "when_explicit": clip.state in explicit_map,
            })
        return specs

    def _all_specs(self, lib: catalogs.Library, enabled_uids: set[str] | None = None, overrides: dict | None = None) -> list[dict]:
        """Спецификации всех клипов библиотеки для раздела `lib` в studio.json копии."""
        enabled_uids = set(self.state.enabled()) if enabled_uids is None else set(enabled_uids)
        overrides = self.state.overrides() if overrides is None else overrides
        view = self._studio_view()
        reroll = view.get("reroll")
        specs: list[dict] = []
        for clip in lib.clips:
            override = overrides.get(clip.uid) or {}
            ext = Path(clip.file).suffix or ".glb"
            file_name = bnd.clip_file_name(clip.state, ext)
            entry = (view.get("lib") or {}).get(clip.state)
            when_catalog, _ = bnd.normalize_when(clip.when)
            if clip.category == bnd.DANCES_CATEGORY:
                if not isinstance(override.get("when"), dict):
                    when_catalog["music"] = list(clip.dance_tempos or bnd.MUSIC_BANDS)
                    when_catalog["reroll_secs"] = list(clip.dance_reroll)
            else:
                when_catalog["music"] = []
            speed = self._entry_speed(entry)
            when_eff = self._effective_when(clip, override, entry, reroll)
            slot, mode = self._clip_slot_mode(override, when_eff)
            specs.append({
                "uid": clip.uid,
                "state": clip.state,
                "title": clip.title,
                "pack": clip.pack,
                "pack_title": clip.pack_title,
                "category": clip.category,
                "file": "clips/anim-library/" + file_name,
                "source": clip.anim or "",
                "loop": bool(clip.loop),
                # enabled здесь — состав включённых в библиотеке (state.json);
                # фактическую галочку с учётом studio.json решает _spec_to_entry.
                "enabled": clip.uid in enabled_uids,
                "duration": clip.duration or 0.0,
                "fade": self._effective_fade(clip, override, entry),
                "speed": speed,
                "when": when_catalog,
                "when_effective": when_eff,
                "override_when": override.get("when") if isinstance(override.get("when"), dict) else None,
                "slot": slot,
                "mode": mode,
            })
        return specs

    @staticmethod
    def _base_specs(specs: list[dict]) -> list[dict]:
        """Клипы, которым нужны состояния lib_* в собственном наборе персонажа."""
        return [
            {**s, "state": bnd.lib_state_name(str(s["state"])), "loop": False}
            for s in specs
            if s.get("state") and bnd.MODE_NEEDS_BASE.get(str(s.get("mode") or ""), False)
        ]

    def _sync_slots(self, specs: list[dict]) -> dict:
        """Записать активные слоты (mouse.*/life.*) в studio.json копии и запомнить прежние значения."""
        slots: dict[str, str] = {}
        for s in specs:
            slot = str(s.get("slot") or "")
            if slot in bnd.STUDIO_SLOT_FIELDS and s.get("state"):
                slots[slot] = bnd.lib_state_name(str(s["state"]))
        res = studio_slots.sync_studio_slots(self.paths, slots, self.state.slot_prev(), log=self.log)
        if res.get("ok") and "slot_prev" in res:
            self.state.set_slot_prev(res.get("slot_prev") or {})
        return res

    def _apply_all(
        self,
        specs: list[dict],
        *,
        preview_state: str | None = None,
        preview_loop: bool = False,
        explicit: dict[str, dict] | None = None,
        reroll: list[int] | None = None,
        explicit_fade: dict[str, float] | None = None,
        force_enabled: set[str] | list[str] | None = None,
    ) -> dict:
        """Записать блок-дополнение, блок lib_* в наборе персонажа и раздел `lib` в studio.json копии."""
        res_addon = self.setmgr.apply(specs, preview_state=preview_state, preview_loop=bool(preview_loop))
        if not res_addon.get("ok"):
            return {"ok": False, "error": res_addon.get("error"), "target": self.setmgr.status(), "changed": False}
        base_specs = self._base_specs(specs)
        if base_specs:
            if not self.setmgr.resolve_base_target().get("ok"):
                return {
                    "ok": False, "error": self.setmgr.resolve_base_target().get("reason"),
                    "target": self.setmgr.status(), "changed": bool(res_addon.get("changed")),
                }
            res_base = self.setmgr.apply_base(base_specs)
        else:
            res_base = self.setmgr.apply_base([])
        if not res_base.get("ok"):
            return {"ok": False, "error": res_base.get("error"), "target": self.setmgr.status(), "changed": bool(res_addon.get("changed"))}
        explicit_map: dict[str, dict] = {}
        for s in specs:
            if s.get("when_explicit") and isinstance(s.get("when"), dict):
                explicit_map[str(s.get("state") or "")] = s["when"]
        lib = self.library()
        all_specs = self._all_specs(lib)
        # В studio.json переносим только то, что изменило именно это действие
        # (explicit / explicit_fade / force_enabled) или что помечено when_explicit
        # в спецификациях. Остальные поля, изменённые в контроллере, сохраняются.
        if explicit_map:
            explicit = {**(explicit or {}), **explicit_map}
        studio = studio_slots.sync_library(
            self.paths, all_specs, explicit=explicit, reroll=reroll,
            explicit_fade=explicit_fade, force_enabled=force_enabled, log=self.log,
        )
        if not studio.get("ok"):
            return {"ok": False, "error": studio.get("error"), "target": self.setmgr.status(), "changed": bool(res_addon.get("changed") or res_base.get("changed"))}
        slot_res = self._sync_slots(specs)
        if not slot_res.get("ok"):
            return {"ok": False, "error": slot_res.get("error"), "target": self.setmgr.status(), "changed": bool(res_addon.get("changed") or res_base.get("changed") or studio.get("changed"))}
        # Переприменяем активный блок эмоции после записи/синка набора персонажа.
        try:
            live = self._emotion_live_sync()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("anim-library: не удалось переприменить блок эмоции: %s", exc)
            live = {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "error": None,
            "changed": bool(res_addon.get("changed") or res_base.get("changed") or studio.get("changed") or slot_res.get("changed")),
            "states": res_addon.get("states") or [],
            "base_states": res_base.get("states") or [],
            "target": self.setmgr.status(),
            "studio": studio.get("view"),
            "emotion_live": live,
        }

    def _clip_view(self, clip: catalogs.Clip, enabled: set[str], overrides: dict, verdicts: dict, view: dict | None = None) -> dict:
        view = view or self._studio_view()
        override = overrides.get(clip.uid) or {}
        entry = (view.get("lib") or {}).get(clip.state)
        when = self._effective_when(clip, override, entry, view.get("reroll"))
        fade = self._effective_fade(clip, override, entry)
        speed = self._entry_speed(entry)
        data = clip.to_dict()
        slot, mode = self._clip_slot_mode(override, when)
        duration = float(clip.duration or 0.0)
        # Галочка «включено» показывает то же, что записано в studio.json
        # (поле `enabled` записи `lib`); без записи — состав state.json.
        is_enabled = self._entry_enabled(clip.uid, entry, enabled)
        data.update({
            "enabled": is_enabled,
            "when_effective": when,
            "fade_effective": fade,
            "speed": speed,
            "duration_effective": round(duration / speed, 2) if duration > 0 and speed > 0 else duration,
            "auto_text": bnd.auto_text(when),
            "has_override": bool(override),
            "verdict": verdicts.get(clip.uid, ""),
            "studio_active": isinstance(entry, dict),
            "studio_enabled": (entry.get("enabled") is not False) if isinstance(entry, dict) else None,
            "slot": slot,
            "mode": mode,
            "lib_state": bnd.lib_state_name(clip.state),
            "badges": bnd.badges_for(when, mode),
        })
        if clip.category == bnd.DANCES_CATEGORY:
            data["dance"] = {
                "tempo": [b for b in bnd.MUSIC_BANDS if b in (when.get("music") or [])],
                "reroll_secs": bnd.clamp_reroll(when.get("reroll_secs")),
            }
        else:
            data["dance"] = {"tempo": [], "reroll_secs": list(bnd.DANCE_REROLL)}
        return data

    # ── напарник: «Контроллер Animation» (anim-studio-plus) ──
    def _companion_status(self) -> dict:
        """Проверка программной зависимости: установлен ли и готов ли «Контроллер Animation».

        Манифестной зависимости в Astra 0.2.8 нет (секция `[dependencies]` в plugin.toml
        не читается), поэтому библиотека сама проверяет напарника и объясняет, чего не хватает.
        """
        config_dir = Path(self.paths.pack_root).parent.parent
        plugin_dir = config_dir / "plugins" / bnd.STUDIO_PACK_ID
        installed = (plugin_dir / "plugin.toml").is_file() or (plugin_dir / "MANIFEST.json").is_file()
        addon_pack = (Path(self.paths.animpacks_dir) / bnd.STUDIO_PACK_ID / "animpack.toml").is_file() \
            or (Path(self.paths.animpacks_dir) / bnd.STUDIO_PACK_ID).is_dir()
        ok = bool(installed and addon_pack)
        hint = ""
        if not installed:
            hint = ("Не установлен «Контроллер Animation» (anim-studio-plus). Установите и включите его "
                    "в Мастерской Astra — библиотека записывает клипы в его набор.")
        elif not addon_pack:
            hint = ("«Контроллер Animation» установлен, но его набор ещё не создан. Откройте вкладку "
                    "«Контроллер Animation» и нажмите «Применить» один раз.")
        return {
            "id": bnd.STUDIO_PACK_ID,
            "title": bnd.STUDIO_PACK_TITLE,
            "installed": bool(installed),
            "addon_pack": bool(addon_pack),
            "ok": ok,
            "plugin_dir": str(plugin_dir),
            "hint": hint,
        }

    def _effective_enabled_count(self, lib: catalogs.Library | None = None, view: dict | None = None) -> int:
        """Сколько клипов реально включено (с учётом галочки enabled в studio.json).

        Без загруженной библиотеки (например, при старте вкладки) считаем по составу
        state.json минус записи studio.json с ``enabled = false`` — библиотека при этом
        не разбирается (загрузка остаётся ленивой).
        """
        view = view or self._studio_view()
        entries = view.get("lib") or {}
        enabled = set(self.state.enabled())
        if lib is None:
            disabled = sum(1 for e in entries.values() if isinstance(e, dict) and e.get("enabled") is False)
            return max(0, len(enabled) - disabled)
        count = 0
        for clip in lib.clips:
            if clip.uid not in enabled:
                continue
            if self._entry_enabled(clip.uid, entries.get(clip.state), enabled):
                count += 1
        return count

    # ── начальное состояние и библиотека ──
    @_guarded
    def get_bootstrap(self) -> dict:
        period = bnd.current_period()
        target = self.setmgr.status()
        studio = self._studio_view()
        enabled_count = self._effective_enabled_count(view=studio)
        return {
            "ok": True,
            "plugin_id": PLUGIN_ID,
            "name": DISPLAY_NAME,
            "version": VERSION,
            "author": "Mio",
            "companion": self._companion_status(),
            "period": period,
            "period_title": bnd.PERIOD_TITLES.get(period, period),
            "periods": [{"id": p, "title": bnd.PERIOD_TITLES[p]} for p in bnd.PERIODS],
            "music_bands": [{"id": b, "title": bnd.MUSIC_TITLES[b]} for b in bnd.MUSIC_BANDS],
            "studio_pack": {"id": bnd.STUDIO_PACK_ID, "title": bnd.STUDIO_PACK_TITLE},
            "enabled_count": enabled_count,
            "target": target,
            "packs_dir": str(self.paths.packs_dir),
            "data_dir": str(self.paths.data_dir),
            "library_loaded": self._library is not None,
            "preview_active": self._active_preview,
            "studio": studio,
            "playback": self.get_playback(),
        }

    @_guarded
    def get_library(self, refresh: bool = False) -> dict:
        lib = self.library(refresh=bool(refresh))
        model = self._model_dict()
        profile = self.profiles.get(model["key"])
        verdicts = profile.get("verdicts") or {}
        overrides = self.state.overrides()
        enabled = set(self.state.enabled())
        studio = self._studio_view()
        clips = [self._clip_view(c, enabled, overrides, verdicts, studio) for c in lib.clips]
        slots: dict[str, dict] = {}
        for c in clips:
            if not c["enabled"]:
                continue
            # «своя команда» — тоже пункт-слот, хотя поля в studio.json у него нет
            key = c["slot"] or ("custom" if c["mode"] == "custom" else "")
            if key and key not in slots:
                slots[key] = {"state": c["lib_state"], "uid": c["uid"], "mode": c["mode"]}
        known_uids = set(lib.by_uid)
        missing_enabled = [uid for uid in self.state.enabled() if uid not in known_uids]
        warnings = list(lib.warnings)
        if missing_enabled:
            warnings.append("Включённые клипы не найдены в библиотеке (пакет удалён или каталог повреждён): " + ", ".join(missing_enabled[:10]))
        return {
            "ok": True,
            "clips": clips,
            "slots": slots,
            "categories": lib.categories,
            "packs": lib.packs,
            "total": len(clips),
            "enabled_count": sum(1 for c in clips if c["enabled"]),
            "missing_enabled": missing_enabled,
            "period": bnd.current_period(),
            "companion": self._companion_status(),
            "target": self.setmgr.status(),
            "studio": studio,
            "dances_view": {
                "dance_on": bool(studio.get("dance_on")),
                "reroll": studio.get("reroll"),
                "reroll_mode": studio.get("reroll_mode"),
                "dances": studio.get("dances") or [],
                "error": studio.get("error"),
            },
            "preview_active": self._active_preview,
            "warnings": warnings[-40:],
            "errors": list(lib.errors),
            "model_key": model["key"],
        }

    @_guarded
    def sync_state(self) -> dict:
        """Вызывается вкладкой при открытии и по таймеру: переприменить блоки и привязки при необходимости."""
        if self._preview_busy:
            return {
                "ok": True, "skipped": True, "preview_in_progress": True, "reapplied": False,
                "period": bnd.current_period(), "target": self.setmgr.status(),
                "preview_active": self._active_preview, "playback": self.get_playback(),
            }
        lib = self.library()
        self._model_dict()  # смена модели → сброс слоёв мимики
        period = bnd.current_period()
        preview = dict(self._active_preview) if self._active_preview else None
        extra = [preview["uid"]] if preview and preview.get("uid") in lib.by_uid else []
        specs = self._enabled_specs(lib, extra_uids=extra)
        base_specs = self._base_specs(specs)
        result = self.setmgr.sync(
            specs, base_clips=base_specs,
            preview_state=(preview.get("state") if preview else None),
            preview_loop=bool(preview.get("loop")) if preview else False,
        )
        studio = studio_slots.sync_library(self.paths, self._all_specs(lib), log=self.log)
        slot_res = self._sync_slots(specs)
        # Живой показ эмоции: снять истёкший блок и переприменить активный после синка.
        try:
            live_tick = self._emotion_live_tick()
            live = self._emotion_live_sync()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("anim-library: ошибка живого показа эмоции при синке: %s", exc)
            live_tick, live = {"ok": False}, {"ok": False, "error": str(exc)}
        tick = self.scheduler.tick()
        error = result.get("error") or studio.get("error") or slot_res.get("error")
        ok = bool(result.get("ok")) and bool(studio.get("ok")) and bool(slot_res.get("ok"))
        changed = bool(result.get("changed") or studio.get("changed") or slot_res.get("changed"))
        return {
            "ok": ok,
            "error": error,
            "reapplied": bool(result.get("reapplied") or studio.get("changed") or slot_res.get("changed")),
            "changed": changed,
            "moved_from": result.get("moved_from"),
            "period": period,
            "target": self.setmgr.status(),
            "states": result.get("states") or [],
            "base_changed": bool((result.get("base") or {}).get("changed") or studio.get("changed") or slot_res.get("changed")),
            "studio": studio.get("view"),
            "preview_active": self._active_preview,
            "playback": self.get_playback(),
            "scheduler": {
                "neutral": tick.get("neutral", True),
                "active_count": len(self.scheduler.layers),
                "event": tick.get("event"),
            },
            "emotion_live": live,
            "emotion_live_expired": bool(live_tick.get("expired")),
        }

    # ── галочка → состояние ──
    @_guarded
    def set_clip_enabled(self, uid: str, enabled: bool) -> dict:
        if self._preview_busy:
            return {"ok": False, "error": "Идёт показ клипа на модели — дождитесь окончания.", "uid": uid}
        self._active_preview = None  # изменение галочки завершает показ на модели
        lib = self.library()
        clip = lib.by_uid.get(uid)
        if clip is None:
            return {"ok": False, "error": "Клип не найден в библиотеке (обновите список).", "uid": uid}
        if enabled and not Path(clip.abs_path).is_file():
            return {"ok": False, "error": f"Файл клипа не найден: {clip.file}", "uid": uid}
        view_now = self._studio_view()
        entry_now = (view_now.get("lib") or {}).get(clip.state)
        studio_on = entry_now.get("enabled") is not False if isinstance(entry_now, dict) else None
        previous = self.state.is_enabled(uid)
        if bool(enabled) == previous and (studio_on is None or bool(enabled) == studio_on):
            return {
                "ok": True, "uid": uid, "enabled": previous,
                "target": self.setmgr.status(), "enabled_count": self._effective_enabled_count(lib, view_now),
            }
        force_states: set[str] = set()
        if enabled:
            # Галочка в studio.json могла быть снята в контроллере — включаем принудительно.
            if previous and studio_on is False:
                force_states.add(clip.state)
            self.state.set_enabled(uid, True)
        else:
            self.state.set_enabled(uid, False)
        result = self._apply_all(self._enabled_specs(lib, force_enabled=force_states), force_enabled=force_states)
        if not result.get("ok"):
            # Откат галочки, чтобы интерфейс не показывал включённое состояние, которого нет в наборе.
            self.state.set_enabled(uid, previous)
            return {
                "ok": False, "uid": uid, "enabled": previous,
                "error": result.get("error") or "Не удалось записать набор персонажа.",
                "target": self.setmgr.status(),
                "enabled_count": self._effective_enabled_count(lib),
            }
        studio_after = result.get("studio")
        count = self._effective_enabled_count(lib, studio_after if isinstance(studio_after, dict) else None)
        return {
            "ok": True, "uid": uid, "enabled": bool(enabled), "changed": bool(result.get("changed")),
            "state": clip.state,
            "target": self.setmgr.status(),
            "studio": result.get("studio"),
            "enabled_count": count,
        }

    @_guarded
    def update_bindings(
        self,
        uid: str,
        when: dict | None = None,
        fade: Any = None,
        reset: bool = False,
        mode: str | None = None,
    ) -> dict:
        """Сохранить простые привязки клипа: плавность fade, темп танца/частоту или «сама от скуки»."""
        if self._preview_busy:
            return {"ok": False, "error": "Идёт показ клипа на модели — дождитесь окончания.", "uid": uid}
        self._active_preview = None  # изменение привязки завершает показ на модели
        lib = self.library()
        clip = lib.by_uid.get(uid)
        if clip is None:
            return {"ok": False, "error": "Клип не найден в библиотеке (обновите список).", "uid": uid}

        prev_enabled = self.state.enabled()
        prev_overrides = self.state.overrides()
        prev_slot_prev = self.state.slot_prev()
        current = dict(prev_overrides.get(uid) or {})
        view_now = self._studio_view()
        entry_now = (view_now.get("lib") or {}).get(clip.state)
        cur_when = self._effective_when(clip, current, entry_now, view_now.get("reroll"))
        cur_fade = bnd.clamp_fade(current.get("fade", clip.fade))
        cur_slot, cur_mode = self._clip_slot_mode(current, cur_when)
        is_dance = clip.category == bnd.DANCES_CATEGORY

        new_slot, new_mode = "", "manual"
        if reset:
            new_when = self._default_when(clip)
            new_fade = clip.fade
        else:
            if isinstance(when, dict):
                new_when, _warnings = bnd.normalize_when(when)
                # старые поля when (прогулки, время суток и т. п.) не показываем, но и не стираем
                for legacy in ("time_of_day", "walk", "work", "greeting", "spawn"):
                    if legacy not in when:
                        new_when[legacy] = cur_when.get(legacy, new_when[legacy])
            else:
                new_when = bnd.normalize_when(cur_when)[0]
            new_when["on_bored"] = bool(new_when.get("on_bored"))
            if new_when["on_bored"]:
                new_when["bored_rate"] = bnd.clamp_fade(new_when.get("bored_rate") or bnd.BORED_RATE_DEFAULT)
                new_when["bored_rate"] = min(bnd.BORED_RATE_MAX, max(bnd.BORED_RATE_MIN, new_when["bored_rate"] or bnd.BORED_RATE_DEFAULT))
            else:
                new_when["bored_rate"] = None
            if is_dance:
                new_when["music"] = [b for b in bnd.MUSIC_BANDS if b in (new_when.get("music") or [])]
                new_when["reroll_secs"] = bnd.clamp_reroll(new_when.get("reroll_secs"))
            else:
                new_when["music"] = []
                new_when["reroll_secs"] = list(bnd.DANCE_REROLL)
            new_fade = bnd.clamp_fade(fade if fade is not None else cur_fade)
            if mode is not None and str(mode).strip():
                raw = str(mode).strip().lower()
                new_mode = raw if raw in bnd.STUDIO_SLOT_MODES else "manual"
            else:
                # режим не передан: слот сохраняем, если он был и задан явный when (иначе — по when)
                new_mode = cur_mode if (cur_slot and when is None) else bnd.mode_for_clip(new_when, cur_slot if when is None else "")
            new_slot = bnd.slot_for_mode(new_mode)

        new_when, _ = bnd.normalize_when(new_when)
        if bnd.MODE_NEEDS_BASE.get(new_mode, False):
            if not self.setmgr.resolve_base_target().get("ok"):
                return {
                    "ok": False,
                    "error": (
                        f"Нельзя привязать клип к пункту «{bnd.MODE_TITLES.get(new_mode, new_mode)}»: "
                        "у персонажа встроенный набор анимаций (нужен собственный набор персонажа в «Контроллере Animation»)."
                    ),
                    "uid": uid,
                    "target": self.setmgr.status(),
                }

        # Слоты пунктов Anim Studio и «при появлении» занимает один клип: прежний владелец освобождается.
        exclusive = new_slot in bnd.CLIP_SLOTS
        freed: list[str] = []
        if exclusive:
            for other_uid, other_ov in prev_overrides.items():
                if other_uid == uid or not isinstance(other_ov, dict):
                    continue
                o_slot, _o_mode = self._clip_slot_mode(other_ov)
                if o_slot == new_slot:
                    self.state.set_override(other_uid, slot="", mode="manual")
                    freed.append(other_uid)
        cat_when = self._default_when(clip)
        if new_when == cat_when and abs(new_fade - clip.fade) < 1e-9 and not new_slot and new_mode == "manual":
            self.state.clear_override(uid)
        else:
            self.state.set_override(uid, when=new_when, fade=new_fade, slot=new_slot, mode=new_mode)
        # clear_override сбрасывает slot_prev целиком — возвращаем прежние значения действующих слотов.
        self.state.set_slot_prev(prev_slot_prev)
        auto_enable = bool(new_slot) or new_mode in ("bored", "music")
        if auto_enable and not self.state.is_enabled(uid):
            if not Path(clip.abs_path).is_file():
                self.state.replace_state(prev_enabled, prev_overrides, prev_slot_prev)
                return {"ok": False, "error": f"Файл клипа не найден: {clip.file}", "uid": uid, "target": self.setmgr.status()}
            self.state.set_enabled(uid, True)

        reroll_arg = list(new_when["reroll_secs"]) if is_dance else None
        # В studio.json переносим только реально изменённые этим действием поля.
        changed_when = (when is not None) or bool(reset)
        changed_fade = (fade is not None) or bool(reset)
        explicit = {} if (new_slot == "greet" or not changed_when) else {clip.state: new_when}
        explicit_fade = {} if (new_slot == "greet" or not changed_fade) else {clip.state: new_fade}
        force_states = {clip.state} if (auto_enable and new_slot != "greet") else set()
        result = self._apply_all(
            self._enabled_specs(lib, explicit=explicit, force_enabled=force_states, explicit_fade=explicit_fade),
            explicit=explicit, reroll=reroll_arg, explicit_fade=explicit_fade, force_enabled=force_states,
        )
        if not result.get("ok"):
            # Полный откат состояния, если запись не удалась.
            self.state.replace_state(prev_enabled, prev_overrides, prev_slot_prev)
            try:
                self._apply_all(self._enabled_specs(lib))
            except Exception:  # noqa: BLE001
                pass
            return {
                "ok": False,
                "error": result.get("error") or "Не удалось записать набор или настройки «Контроллера Animation».",
                "uid": uid,
                "target": self.setmgr.status(),
            }
        model = self._model_dict()
        profile = self.profiles.get(model["key"])
        overrides = self.state.overrides()
        enabled = set(self.state.enabled())
        studio = result.get("studio") or self._studio_view()
        view = self._clip_view(clip, enabled, overrides, profile.get("verdicts") or {}, studio)
        return {
            "ok": True,
            "error": None,
            "uid": uid,
            "clip": view,
            "studio": studio,
            "enabled": bool(view.get("enabled")),
            "target": self.setmgr.status(),
        }

    # ── что играет сейчас ──
    def _describe_state(self, state: str, lib: catalogs.Library, enabled: set[str]) -> dict:
        state = state or ""
        titles = {
            "idle": "стойка ожидания (idle)",
            "greet": "приветствие (greet)",
            "drag": "перетаскивание (drag)",
            "action": "работа за компьютером (action)",
            "sit": "сидит (sit)",
            "walk": "прогулка (walk)",
            "peek": "выглядывает (peek)",
        }
        bands = {"slow": "медленная", "mid": "средняя", "fast": "быстрая"}
        if state.startswith("dance_"):
            band = state.split("_", 1)[1]
            return {"kind": "dance", "title": f"танец под музыку ({bands.get(band, band)})", "state": state, "enabled": None, "clip": None}
        if state.startswith("as_lib_"):
            clip = lib.by_state.get(state)
            if clip is None:
                return {"kind": "library", "title": state, "state": state, "enabled": False, "clip": None}
            return {"kind": "library", "title": f"клип библиотеки «{clip.title}»", "state": state, "enabled": clip.uid in enabled, "clip": clip.title}
        if state.startswith("lib_"):
            clip = next((c for c in lib.clips if bnd.lib_state_name(c.state) == state), None)
            if clip is not None:
                return {"kind": "library_command", "title": f"клип библиотеки «{clip.title}»", "state": state, "enabled": clip.uid in enabled, "clip": clip.title}
            return {"kind": "command", "title": state, "state": state, "enabled": None, "clip": None}
        if state in titles:
            return {"kind": "auto", "title": titles[state], "state": state, "enabled": None, "clip": None}
        if not state:
            return {"kind": "none", "title": "нет данных журнала", "state": "", "enabled": None, "clip": None}
        return {"kind": "other", "title": state, "state": state, "enabled": None, "clip": None}

    @_guarded
    def get_playback(self) -> dict:
        """Постоянная строка статуса: что играет, включено ли, показ, часть суток, перезапуск движка."""
        log = self.setmgr.playback_status()
        state = str(log.get("state") or "")
        lib = self.library() if (state.startswith("as_lib_") or state.startswith("lib_")) else None
        enabled = set(self.state.enabled()) if lib is not None else set()
        desc = self._describe_state(state, lib, enabled)
        period = bnd.current_period()
        studio = self._studio_view()
        preview = dict(self._active_preview) if self._active_preview else None
        target = self.setmgr.status()
        return {
            "ok": True,
            "state": desc["state"],
            "state_title": desc["title"],
            "state_kind": desc["kind"],
            "playing_clip": desc["clip"],
            "playing_enabled": desc["enabled"],
            "event": log.get("event") or "",
            "at": log.get("at"),
            "at_iso": log.get("at_iso") or "",
            "music_band": log.get("music_band") or "",
            "loaded_at": log.get("loaded_at"),
            "loaded_iso": log.get("loaded_iso") or "",
            "pack": log.get("pack") or "",
            "clips": log.get("clips") or 0,
            "log_ok": bool(log.get("ok")),
            "log_error": log.get("error") or "",
            "period": period,
            "period_title": bnd.PERIOD_TITLES.get(period, period),
            "preview_active": preview,
            "preview_busy": bool(self._preview_busy),
            "dance_on": bool(studio.get("dance_on")),
            "dance_reroll": studio.get("reroll"),
            "dances_selected": [
                {"state": d["state"], "title": d["title"], "music": d["music"], "speed": d["speed"], "enabled": d["enabled"]}
                for d in (studio.get("dances") or []) if d.get("music")
            ],
            "target": target,
            "studio_ok": bool(studio.get("ok")),
            "studio_error": studio.get("error"),
        }

    def _base_name_clash(self, clip: catalogs.Clip, base_path: Any) -> str:
        if not base_path:
            return ""
        want = bnd.lib_state_name(clip.state)
        try:
            text, _bom = read_text_exact(Path(str(base_path)))
            existing = bnd.state_names(remove_blocks(text))
        except Exception:  # noqa: BLE001
            return ""
        if want in existing:
            return f"В наборе персонажа уже есть чужое состояние {want} — выберите другой клип."
        return ""

    # ── проверка на модели ──
    async def preview_clip(self, uid: str, loop: bool = True) -> dict:
        """Показать клип на модели: перезапуск аватара с клипом вместо приветствия.

        ``loop=True`` — клип играет по кругу, пока пользователь не нажмёт «Остановить показ»
        (или «Обновить модель»); ``loop=False`` — один раз, затем обычная стойка ожидания.
        """
        try:
            lib = self.library()
            clip = lib.by_uid.get(uid)
            if clip is None:
                return {"ok": False, "error": "Клип не найден в библиотеке."}
            if not Path(clip.abs_path).is_file():
                return {"ok": False, "error": f"Файл клипа не найден: {clip.file}"}
            target = self.setmgr.resolve_target()
            if target["kind"] == "none":
                return {"ok": False, "error": target["reason"]}
            if not target.get("attached"):
                who = target.get("character_name") or target.get("character_id") or "Активный персонаж"
                return {
                    "ok": False,
                    "error": (
                        f"Персонаж «{who}» не подключён к «Контроллеру Animation». "
                        "Показ на модели возможен только для персонажа, подключённого к «Контроллеру Animation»: "
                        "отметьте его на вкладке «Контроллер Animation» и нажмите «Применить»."
                    ),
                    "target": self.setmgr.status(),
                }
            if self._preview_busy:
                return {"ok": False, "error": "Показ уже идёт — дождитесь окончания."}
            self._preview_busy = True
            loop = bool(loop)
            specs = self._enabled_specs(lib, extra_uids=[uid])
            pre = self.setmgr.apply(specs, preview_state=clip.state, preview_loop=loop)
            if not pre.get("ok"):
                self._apply_all(self._enabled_specs(lib))
                return {"ok": False, "error": pre.get("error") or "Не удалось подготовить показ клипа.", "target": self.setmgr.status()}
            # Временный блок показа (greet) НЕ возвращаем сразу: движок перечитывает
            # набор при каждом library_changed, и преждевременный возврат обычного блока
            # сбрасывал показ (в том числе зацикленный). Блок живёт до «Остановить показ».
            restart = await self.setmgr.restart_avatar()
            if not restart.get("ok"):
                self._active_preview = None
                try:
                    self._apply_all(self._enabled_specs(lib))
                except Exception:  # noqa: BLE001
                    pass
                return {
                    "ok": False,
                    "error": restart.get("error") or "Аватар не перезапустился.",
                    "log_tail": restart.get("log_tail", ""),
                    "problems": restart.get("problems") or [],
                    "target": self.setmgr.status(),
                }
            problems = list(restart.get("problems") or [])
            note = ""
            failure = clip_problem(problems, clip.state)
            if failure:
                # Движок не смог прочитать клип: состояние greet осталось без клипа, и аватар
                # может висеть в неестественной позе. Возвращаем обычный блок и перезапускаем
                # аватар ещё раз — уже без показа.
                self._active_preview = None
                try:
                    self._apply_all(self._enabled_specs(lib))
                except Exception:  # noqa: BLE001
                    pass
                recovery: dict = {}
                try:
                    recovery = await self.setmgr.restart_avatar()
                except Exception as exc:  # noqa: BLE001
                    recovery = {"ok": False, "error": str(exc)}
                recovered = bool(recovery.get("ok")) and not clip_problem(recovery.get("problems") or [], clip.state)
                self.log.warning("anim-library: показ клипа %s не удался: %s (восстановление: %s)", clip.state, failure, recovered)
                message = (
                    f"Движок аватара не смог загрузить клип «{clip.title}» ({failure}). "
                    + ("Аватар перезапущен в обычную стойку." if recovered else "Не удалось автоматически вернуть аватар в обычную стойку — перезапустите его вручную (Анимации → Применить в «Контроллере Animation» или перезапуск Astra).")
                )
                return {
                    "ok": False,
                    "loaded": True,
                    "played": False,
                    "uid": uid,
                    "state": clip.state,
                    "pack": restart.get("pack"),
                    "clips_loaded": restart.get("clips"),
                    "problems": problems,
                    "error": message,
                    "recovery": {
                        "ok": bool(recovery.get("ok")),
                        "recovered": recovered,
                        "problems": recovery.get("problems") or [],
                        "error": recovery.get("error") or "",
                    },
                    "note": note,
                    "target": self.setmgr.status(),
                }
            self._active_preview = {"uid": uid, "state": clip.state, "loop": loop}
            message = (
                "Аватар перезапущен — клип играет на модели по кругу. Смотрите, сколько нужно; "
                "когда закончите — нажмите «Остановить показ» (аватар вернётся в обычную стойку ожидания)."
                if loop else
                "Аватар перезапущен — клип играет на модели один раз. Когда клип закончится, аватар "
                "вернётся в обычную стойку ожидания. Оцените: подходит или нет."
            )
            return {
                "ok": True,
                "loaded": True,
                "played": True,
                "loop": loop,
                "uid": uid,
                "state": clip.state,
                "pack": restart.get("pack"),
                "clips_loaded": restart.get("clips"),
                "problems": problems,
                "note": note,
                "message": message,
                "preview_active": self._active_preview,
                "target": self.setmgr.status(),
            }
        except Exception as exc:  # noqa: BLE001
            self.log.exception("anim-library: ошибка показа клипа")
            try:
                self._apply_all(self._enabled_specs())
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False, "error": f"Не удалось показать клип на модели: {exc}"}
        finally:
            self._preview_busy = False

    async def stop_preview(self) -> dict:
        """Прекратить показ клипа на модели: обычный набор и перезапуск аватара в стойку ожидания."""
        try:
            if self._preview_busy:
                return {"ok": False, "error": "Показ ещё запускается — дождитесь окончания."}
            was_active = self._active_preview is not None
            self._preview_busy = True
            self._active_preview = None
            lib = self.library()
            try:
                post = self._apply_all(self._enabled_specs(lib))
                if not post.get("ok"):
                    return {"ok": False, "stopped": False, "error": post.get("error") or "Не удалось вернуть обычный набор.", "target": self.setmgr.status()}
                restart = await self.setmgr.restart_avatar()
            finally:
                self._preview_busy = False
            if not restart.get("ok"):
                return {
                    "ok": False, "stopped": False,
                    "error": restart.get("error") or "Аватар не перезапустился.",
                    "log_tail": restart.get("log_tail", ""),
                    "problems": restart.get("problems") or [],
                    "target": self.setmgr.status(),
                }
            problems = list(restart.get("problems") or [])
            message = (
                "Показ остановлен — аватар вернулся в обычную стойку ожидания."
                if was_active else "Аватар перезапущен в обычную стойку ожидания."
            )
            if problems:
                message += " Замечания загрузки: " + "; ".join(problems[:2])
            return {
                "ok": True, "stopped": was_active, "loaded": True, "loop": False,
                "message": message, "problems": problems, "preview_active": None,
                "target": self.setmgr.status(),
            }
        except Exception as exc:  # noqa: BLE001
            self.log.exception("anim-library: ошибка остановки показа")
            return {"ok": False, "stopped": False, "error": f"Не удалось остановить показ: {exc}"}

    async def reload_model(self) -> dict:
        """Сбросить зависший аватар и загрузить модель заново (показ клипа, если он идёт, продолжится)."""
        try:
            if self._preview_busy:
                return {"ok": False, "error": "Показ уже идёт — дождитесь окончания."}
            self._preview_busy = True
            lib = self.library()
            preview = dict(self._active_preview) if self._active_preview else None
            try:
                if preview and preview.get("uid") in lib.by_uid:
                    specs = self._enabled_specs(lib, extra_uids=[preview["uid"]])
                    pre = self.setmgr.apply(specs, preview_state=preview.get("state") or lib.by_uid[preview["uid"]].state, preview_loop=bool(preview.get("loop")))
                    if not pre.get("ok"):
                        self._active_preview = None
                        self._apply_all(self._enabled_specs(lib))
                        return {"ok": False, "error": pre.get("error") or "Не удалось подготовить показ клипа.", "target": self.setmgr.status()}
                else:
                    preview = None
                    self._active_preview = None
                restart = await self.setmgr.restart_avatar()
            finally:
                self._preview_busy = False
            problems = list(restart.get("problems") or [])
            if not restart.get("ok"):
                if preview:
                    self._active_preview = None
                    try:
                        self._apply_all(self._enabled_specs(lib))
                    except Exception:  # noqa: BLE001
                        pass
                return {
                    "ok": False, "loaded": False,
                    "error": restart.get("error") or "Аватар не перезапустился.",
                    "log_tail": restart.get("log_tail", ""),
                    "problems": problems,
                    "preview_active": self._active_preview,
                    "target": self.setmgr.status(),
                }
            failure = clip_problem(problems, preview.get("state") if preview else None)
            if failure:
                self._active_preview = None
                try:
                    self._apply_all(self._enabled_specs(lib))
                except Exception:  # noqa: BLE001
                    pass
                rec = await self.setmgr.restart_avatar()
                recovered = bool(rec.get("ok")) and not clip_problem(rec.get("problems") or [], preview.get("state") if preview else None)
                message = (
                    f"Движок не смог загрузить клип показа ({failure}). "
                    + ("Аватар перезапущен в обычную стойку." if recovered else "Перезапустите аватар вручную (Анимации → Применить в «Контроллере Animation» или перезапуск Astra).")
                )
                return {
                    "ok": False, "loaded": True, "preview_active": None,
                    "error": message, "problems": problems,
                    "recovery": {"ok": bool(rec.get("ok")), "recovered": recovered, "error": rec.get("error") or ""},
                    "target": self.setmgr.status(),
                }
            message = "Модель сброшена и загружена заново."
            if preview:
                message += " Показ клипа продолжается по кругу." if preview.get("loop") else " Показ клипа повторён."
            return {
                "ok": True, "loaded": True, "preview_active": self._active_preview,
                "problems": problems, "message": message,
                "target": self.setmgr.status(),
            }
        except Exception as exc:  # noqa: BLE001
            self.log.exception("anim-library: ошибка обновления модели")
            try:
                self._apply_all(self._enabled_specs())
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False, "error": f"Не удалось обновить модель: {exc}"}

    @_guarded
    def rate_clip(self, uid: str, verdict: str) -> dict:
        lib = self.library()
        clip = lib.by_uid.get(uid)
        if clip is None:
            return {"ok": False, "error": "Клип не найден в библиотеке."}
        verdict = (verdict or "").strip().lower()
        if verdict not in ("fit", "unfit", "clear"):
            return {"ok": False, "error": "Оценка должна быть «fit», «unfit» или «clear»."}
        model = self._model_dict()
        profile = self.profiles.get(model["key"])
        verdicts = dict(profile.get("verdicts") or {})
        if verdict == "clear":
            verdicts.pop(uid, None)
            saved = ""
        else:
            verdicts[uid] = verdict
            saved = verdict
        self.profiles.update(model["key"], verdicts=verdicts)
        return {"ok": True, "uid": uid, "verdict": saved, "model_key": model["key"], "verdicts": verdicts}

    # ── модель и эмоции ──
    @_guarded
    def get_model_info(self, refresh: bool = False) -> dict:
        if refresh and self._model is not None:
            self._model = None
        model = self._model_dict()
        info: vrm.ModelInfo = model["info"]
        profile = self.profiles.get(model["key"])
        morph_map = emotions.build_morph_map(info, profile.get("morph_map"))
        map_list = []
        for emotion in vrm.EMOTIONS:
            entry = morph_map[emotion]
            fallback = emotions.FALLBACK_POSE[emotion]
            icon_key = emotions.FALLBACK_ICON[emotion]
            map_list.append({
                "id": emotion,
                "title": vrm.EMOTION_TITLES[emotion],
                "morph": entry.get("morph"),
                "source": entry.get("source"),
                "preset": entry.get("preset"),
                "reason": entry.get("reason") or "",
                "fallback_pose": fallback[0],
                "fallback_pose_title": fallback[1],
                "fallback_icon": icon_key,
                "fallback_icon_title": emotions.ICON_TITLES[icon_key],
                "fallback_message": emotions.FALLBACK_MESSAGE,
            })
        sched = self.scheduler.current_plan()
        return {
            "ok": True,
            "model": {
                "key": model["key"],
                "character_id": model["character_id"],
                "character_name": model["character_name"],
                "character_kind": model["character_kind"],
                "model_file": model["model_file"],
                **info.summary(),
            },
            "profile": profile,
            "map": morph_map,
            "emotions": map_list,
            "limits": {
                "weight_min": emotions.WEIGHT_MIN,
                "weight_max": emotions.WEIGHT_MAX,
                "weight_default": emotions.WEIGHT_DEFAULT,
                "fade_min": emotions.FADE_MIN,
                "fade_max": emotions.FADE_MAX,
                "fade_default": emotions.FADE_DEFAULT,
                "timeout_min": emotions.TIMEOUT_MIN,
                "timeout_max": emotions.TIMEOUT_MAX,
                "timeout_default": emotions.TIMEOUT_DEFAULT,
                "max_layers": emotions.MAX_FACE_LAYERS,
            },
            "scheduler": {
                "neutral": sched["neutral"],
                "active_count": sched["active_count"],
                "max_layers": sched["max_layers"],
                "layers": sched["layers"],
                "morphs": sched["morphs"],
            },
        }

    @_guarded
    def set_morph_binding(self, emotion: str, morph: str | None = None) -> dict:
        if emotion not in vrm.EMOTIONS:
            return {"ok": False, "error": "Неизвестная эмоция."}
        model = self._model_dict()
        info: vrm.ModelInfo = model["info"]
        profile = self.profiles.get(model["key"])
        morph_map = dict(profile.get("morph_map") or {})
        wanted = (morph or "").strip() if morph is not None else ""
        message = ""
        if wanted == "":
            morph_map.pop(emotion, None)
            message = "Привязка сброшена: используется пресет модели, если он есть."
        elif wanted == "__pose__":
            morph_map[emotion] = "__pose__"
            message = "Выбрано: показывать позой и значком."
        else:
            found = info.by_name(wanted)
            if found is None:
                return {"ok": False, "error": f"Морф «{wanted}» не найден в модели."}
            if found.is_eye or vrm._looks_like_eye(found.name):
                return {"ok": False, "error": f"Морф «{found.name}» относится к каналам глаз (моргание, взгляд) — их трогать нельзя."}
            if not found.usable:
                return {"ok": False, "error": f"Морф «{found.name}» не подходит для эмоции (губы или нейтральное лицо)."}
            morph_map[emotion] = found.name
            message = f"«{vrm.EMOTION_TITLES[emotion]}» → морф «{found.name}»."
        self.profiles.update(model["key"], morph_map=morph_map)
        result = self.get_model_info()
        result["message"] = message
        return result

    @_guarded
    def set_emotion_settings(self, weight: Any = None, timeout: Any = None) -> dict:
        model = self._model_dict()
        profile = self.profiles.get(model["key"])
        fields: dict[str, Any] = {}
        if weight is not None:
            fields["weight"] = emotions.clamp_weight(weight)
        if timeout is not None:
            fields["timeout"] = emotions.clamp_timeout(timeout)
        if fields:
            profile = self.profiles.update(model["key"], **fields)
        self.scheduler.set_weight(profile.get("weight", emotions.WEIGHT_DEFAULT))
        self.scheduler.set_timeout(profile.get("timeout", emotions.TIMEOUT_DEFAULT))
        # Если эмоция сейчас горит на аватаре — обновляем вес/таймаут живого блока.
        try:
            saved = emotion_fx.current(self.paths, log=self.log)
            if saved and not saved.get("expired"):
                plan = {
                    "mode": saved.get("mode") or "face",
                    "morph": "preset" if saved.get("mode") == "face" else None,
                    "final": self.scheduler.weight,
                    "fade": saved.get("fade", emotion_fx.FADE_DEFAULT),
                    "timeout": self.scheduler.timeout,
                    "fallback": saved.get("fallback"),
                }
                emotion_fx.activate(
                    self.paths, saved.get("path"), str(saved.get("emotion")), plan,
                    timeout=self.scheduler.timeout, log=self.log,
                )
        except Exception as exc:  # noqa: BLE001
            self.log.warning("anim-library: не удалось обновить живой блок эмоции: %s", exc)
        return {"ok": True, "profile": profile, "weight": self.scheduler.weight, "timeout": self.scheduler.timeout}

    def _ensure_model_synced(self) -> dict:
        model = self._model_dict()
        return model

    # ── живой показ эмоции на аватаре (блок эффекта в наборе персонажа) ──
    def _emotion_base_path(self) -> Path | None:
        try:
            target = self.setmgr.resolve_base_target()
        except Exception:  # noqa: BLE001
            return None
        if target.get("ok") and target.get("path"):
            return Path(str(target["path"]))
        return None

    def _emotion_live_apply(self, emotion: str, plan: dict) -> dict:
        path = self._emotion_base_path()
        if path is None:
            saved = emotion_fx.current(self.paths, log=self.log)
            if saved and saved.get("path") and Path(str(saved["path"])).is_file():
                path = Path(str(saved["path"]))
        return emotion_fx.activate(
            self.paths, path, emotion, plan,
            timeout=plan.get("timeout"), log=self.log,
        )

    def _emotion_live_clear(self) -> dict:
        return emotion_fx.deactivate(self.paths, self._emotion_base_path(), log=self.log)

    def _emotion_live_sync(self) -> dict:
        return emotion_fx.reapply(self.paths, self._emotion_base_path(), log=self.log)

    def _emotion_live_tick(self) -> dict:
        """Текущее состояние живого показа (без удаления блока: возврат в нейтраль — с перезапуском)."""
        saved = emotion_fx.current(self.paths, log=self.log)
        if not saved:
            return {"ok": True, "active": False, "expired": False, "remaining": 0.0}
        return {
            "ok": True, "active": True, "expired": bool(saved.get("expired")),
            "emotion": saved.get("emotion"), "effect": saved.get("effect"),
            "remaining": saved.get("remaining"), "expires_at": saved.get("expires_at"),
        }

    def emotion_live_extend(self, timeout: Any) -> dict:
        """Продлить таймаут показа (после перезапуска движка, чтобы эмоция побыла на лице)."""
        return emotion_fx.extend(self.paths, timeout, log=self.log)

    def emotion_live_expire(self) -> dict:
        """Снять истёкший блок эмоции из файла набора (без перезапуска движка)."""
        return emotion_fx.check_expiry(self.paths, self._emotion_base_path(), log=self.log)

    @_guarded
    def test_emotion(self, emotion: str, weight: Any = None, timeout: Any = None) -> dict:
        if emotion not in vrm.EMOTIONS:
            return {"ok": False, "error": "Неизвестная эмоция."}
        model = self._ensure_model_synced()
        info: vrm.ModelInfo = model["info"]
        profile = self.profiles.get(model["key"])
        fields: dict[str, Any] = {}
        if weight is not None:
            fields["weight"] = emotions.clamp_weight(weight)
        if timeout is not None:
            fields["timeout"] = emotions.clamp_timeout(timeout)
        if fields:
            profile = self.profiles.update(model["key"], **fields)
            self.scheduler.set_weight(profile["weight"])
            self.scheduler.set_timeout(profile["timeout"])
        now = time.time()
        self.scheduler.tick(now)
        plan = emotions.plan_emotion(emotion, info, profile, now=now)
        if plan["mode"] == "face":
            self.scheduler.trigger_from_plan(emotion, plan, now=now)
        sched = self.scheduler.current_plan(now)
        plan["scheduler"] = {
            "neutral": sched["neutral"],
            "active_count": sched["active_count"],
            "max_layers": sched["max_layers"],
            "layers": sched["layers"],
            "morphs": sched["morphs"],
        }
        plan["neutral_at"] = now + plan["timeout"]
        plan["remaining"] = plan["timeout"]
        plan["map_list"] = [
            {"id": e, "title": vrm.EMOTION_TITLES[e], **{k: plan["map"][e].get(k) for k in ("morph", "source", "preset", "reason")}}
            for e in vrm.EMOTIONS
        ]
        # Живой показ на аватаре: блок эффекта в наборе персонажа (лицо + значок;
        # для модели без лица — только значок, поза и значок в плане выше).
        try:
            plan["live"] = self._emotion_live_apply(emotion, plan)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("anim-library: не удалось записать живой блок эмоции: %s", exc)
            plan["live"] = {"ok": False, "applied": False, "changed": False, "error": str(exc)}
        return plan

    @_guarded
    def tick_emotion(self) -> dict:
        now = time.time()
        tick = self.scheduler.tick(now)
        sched = self.scheduler.current_plan(now)
        remaining = min((l["remaining"] for l in sched["layers"]), default=0.0)
        # Живой блок на аватаре: показываем остаток таймаута; снятие и возврат в
        # нейтраль (с перезапуском движка) делает фоновый таймер из main.py / reset_emotion.
        try:
            live = self._emotion_live_tick()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("anim-library: ошибка проверки таймаута эмоции: %s", exc)
            live = {"ok": False, "expired": False, "error": str(exc)}
        if live.get("expired"):
            remaining = 0.0
        elif live.get("active") and isinstance(live.get("remaining"), (int, float)):
            remaining = min(remaining, float(live["remaining"])) if remaining > 0 else float(live["remaining"])
        return {
            "ok": True,
            "neutral": sched["neutral"],
            "event": tick.get("event"),
            "expired": tick.get("expired", 0),
            "active_count": sched["active_count"],
            "max_layers": sched["max_layers"],
            "layers": sched["layers"],
            "morphs": sched["morphs"],
            "remaining": remaining,
            "live": live,
        }

    @_guarded
    def reset_emotion(self) -> dict:
        now = time.time()
        result = self.scheduler.return_to_neutral(now)
        try:
            live = self._emotion_live_clear()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("anim-library: не удалось снять живой блок эмоции: %s", exc)
            live = {"ok": False, "changed": False, "removed": False, "error": str(exc)}
        sched = self.scheduler.current_plan(now)
        return {
            "ok": True,
            "neutral": True,
            "event": result.get("event", "neutral"),
            "was_active": bool(result.get("was_active")),
            "active_count": 0,
            "max_layers": sched["max_layers"],
            "layers": [],
            "morphs": [],  # после сброса активных весов нет: мимика вернулась к покою
            "fade_out": result.get("morphs") or [],
            "remaining": 0.0,
            "live": live,
        }

    # ── импорт своих файлов ──
    @_guarded
    def import_begin(self, file_name: str, size: Any) -> dict:
        return self.uploads.begin(file_name, size)

    @_guarded
    def import_chunk(self, upload_id: str, index: Any, data_base64: str) -> dict:
        return self.uploads.chunk(upload_id, index, data_base64)

    @_guarded
    def import_finish(self, upload_id: str) -> dict:
        return self.uploads.finish(upload_id)

    @_guarded
    def import_cancel(self, upload_id: str) -> dict:
        return self.uploads.cancel(upload_id)

    @_guarded
    def import_commit(self, pack_name: str, items: list[dict]) -> dict:
        lib = self.library()
        result = importer.commit_import(self.paths, lib, self.uploads, pack_name, items, self.log)
        if result.get("ok"):
            self._library = None  # перечитать библиотеку при следующем запросе
        return result

    # ── подборка ──
    @_guarded
    def export_selection(self) -> dict:
        lib = self.library()
        data = selection.export_selection(lib, self.state.enabled(), self.state.overrides())
        return {"ok": True, "selection": data, "json": json.dumps(data, ensure_ascii=False, indent=2)}

    @_guarded
    def import_selection(self, payload: Any, replace: bool = True) -> dict:
        if self._preview_busy:
            return {"ok": False, "error": "Идёт показ клипа на модели — дождитесь окончания."}
        self._active_preview = None  # импорт подборки завершает показ на модели
        lib = self.library()
        prev_enabled = self.state.enabled()
        prev_overrides = self.state.overrides()
        prev_slot_prev = self.state.slot_prev()
        result = selection.import_selection(payload, lib, self.state, replace=bool(replace))
        if not result.get("ok"):
            return result
        overrides_now = self.state.overrides()
        explicit = {
            lib.by_uid[uid].state: (overrides_now.get(uid) or {}).get("when")
            for uid in self.state.enabled()
            if uid in lib.by_uid and isinstance((overrides_now.get(uid) or {}).get("when"), dict)
        }
        apply_result = self._apply_all(self._enabled_specs(lib), explicit=explicit)
        result["apply"] = {
            "ok": bool(apply_result.get("ok")),
            "changed": bool(apply_result.get("changed")),
            "error": apply_result.get("error"),
        }
        result["target"] = self.setmgr.status()
        result["studio"] = apply_result.get("studio")
        if not apply_result.get("ok"):
            # Подборку применить не удалось — возвращаем прежний выбор.
            self.state.replace_state(prev_enabled, prev_overrides, prev_slot_prev)
            try:
                self._apply_all(self._enabled_specs(lib))
            except Exception:  # noqa: BLE001
                pass
            result["ok"] = False
            result["error"] = apply_result.get("error") or "Не удалось записать набор или настройки «Контроллера Animation»."
        return result

    # ── завершение работы и справка ──
    def _live_paths_under_tests(self) -> bool:
        """Тесты никогда не трогают живой набор: под unittest shutdown живых путей — no-op."""
        if "unittest" not in sys.modules:
            return False
        try:
            from .paths import default_pack_root
            return Path(self.paths.pack_root).resolve() == Path(default_pack_root()).resolve()
        except Exception:  # noqa: BLE001
            return False

    def shutdown(self) -> None:
        """Выключение плагина: убрать свои блоки и вернуть поля studio.json (идемпотентно)."""
        if self._shutdown_done:
            return
        if self._live_paths_under_tests():
            self.log.warning("anim-library: shutdown под тестами на живых путях пропущен (живой набор не трогаем)")
            return
        self._shutdown_done = True
        self._active_preview = None
        try:
            result = self.setmgr.restore()
            prev_slots = self.state.slot_prev()
            if prev_slots:
                # Вернуть поля studio.json, занятые библиотекой (если пользователь их не менял).
                studio_slots.sync_studio_slots(self.paths, {}, prev_slots, log=self.log)
            studio = studio_slots.remove_library(self.paths, self.log)
            self.state.set_slot_prev({})
            try:
                emotion_fx.deactivate(self.paths, None, log=self.log)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("anim-library: не удалось убрать блок эмоции при выключении: %s", exc)
            if result.get("ok") and studio.get("ok"):
                self.log.info(
                    "anim-library: плагин выключен, блоки библиотеки убраны, записи библиотеки из studio.json копии убраны (изменено: %s/%s)",
                    bool(result.get("changed")), bool(studio.get("changed")),
                )
            else:
                self.log.warning(
                    "anim-library: при выключении не всё удалось вернуть: %s",
                    "; ".join(x for x in (result.get("error"), studio.get("error")) if x) or "неизвестно",
                )
        except Exception as exc:  # noqa: BLE001
            self.log.exception("anim-library: ошибка при выключении: %s", exc)

    @_guarded
    def stats(self) -> dict:
        lib = self.library()
        enabled = self.state.enabled()
        studio = self._studio_view()
        states = [
            lib.by_uid[uid].state for uid in enabled
            if uid in lib.by_uid and self._entry_enabled(uid, (studio.get("lib") or {}).get(lib.by_uid[uid].state), set(enabled))
        ]
        target = self.setmgr.status()
        return {
            "clips": len(lib.clips),
            "packs": [p["id"] for p in lib.packs],
            "categories": [c["id"] for c in lib.categories],
            "enabled_states": states,
            "dance_on": bool(studio.get("dance_on")),
            "dances": [
                {"state": d["state"], "title": d["title"], "music": d["music"], "speed": d["speed"]}
                for d in (studio.get("dances") or []) if d.get("music")
            ],
            "preview_active": self._active_preview,
            "companion": self._companion_status(),
            "target": {
                "kind": target.get("kind"),
                "path": target.get("path"),
                "attached": target.get("attached"),
                "present": target.get("present"),
                "base": target.get("base"),
            },
        }
