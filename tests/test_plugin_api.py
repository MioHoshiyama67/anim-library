"""Сквозные тесты backend-методов плагина (main.py + animlib) без Astra."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _util  # noqa: E402
import main  # noqa: E402
from animlib import bindings as bnd  # noqa: E402
from animlib import setfile  # noqa: E402
from animlib.paths import Paths  # noqa: E402
from animlib.setmanager import SetManager  # noqa: E402

DANCE = "quaternius-ual:ual_dance_loop"
IDLE = "quaternius-ual:ual_idle_loop"


class PluginApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_api_")
        self.root = Path(self.tmp.name)
        self.paths = _util.make_paths(self.root)
        self.plugin = main.AnimLibrary(paths=self.paths)
        self.set_path = self.paths.animpacks_dir / "anim-studio-plus" / "animpack.toml"
        self.original_set = self.set_path.read_bytes()
        self.period_patch = mock.patch.object(bnd, "current_period", return_value="day")
        self.period_patch.start()

    def tearDown(self):
        self.period_patch.stop()
        self.plugin.core.shutdown()
        self.tmp.cleanup()

    def call(self, method, **params):
        result = _util.unwrap_ui(asyncio.run(self.plugin.handle_ui_call(method, json.dumps(params, ensure_ascii=False))))
        return json.loads(json.dumps(result, ensure_ascii=False))

    def set_toml(self):
        return tomllib.loads(self.set_path.read_text(encoding="utf-8"))

    # ── ленивый старт и библиотека ──
    def test_bootstrap_is_lazy(self):
        self.assertIsNone(self.plugin.core._library)
        boot = self.call("anim_library_bootstrap")
        self.assertTrue(boot["ok"])
        self.assertFalse(boot["library_loaded"])
        self.assertIsNone(self.plugin.core._library)  # bootstrap не читает 77 клипов
        self.assertEqual(boot["name"], "Библиотека Animation")
        self.assertEqual(len(boot["periods"]), 4)
        self.assertEqual([b["id"] for b in boot["music_bands"]], ["slow", "mid", "fast"])
        self.assertTrue(boot["target"]["attached"])
        self.assertFalse(self.paths.state_file.exists())

    def test_shutdown_never_touches_live_paths_under_tests(self):
        # Если пути совпали с живой папкой Astra, shutdown под unittest — no-op:
        # живой studio.json и набор персонажа не меняются.
        root = Path(self.tmp.name) / "live_like"
        plugin_dir = _util.make_plugin_dir(root, copy_packs=False)
        pack_root = _util.make_pack_root(root)
        paths = Paths(plugin_dir=plugin_dir, pack_root=pack_root)
        plugin = main.AnimLibrary(paths=paths)
        studio = paths.animpacks_dir / "anim-studio-plus" / "studio.json"
        data = json.loads(json.dumps(_util.STUDIO_JSON_SAMPLE))
        data["lib"] = [{"state": "as_lib_demo", "title": "Демо", "file": "clips/anim-library/demo.glb", "enabled": True,
                        "loop": False, "fade": 0.35, "speed": 1.0, "duration": 1.5, "music": {"slow": False, "mid": False, "fast": False},
                        "idle": {"on": True, "weight": 0.15}, "lib_state": "lib_demo"}]
        data["libRev"] = "1"
        studio.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        before = studio.read_bytes()
        with mock.patch("animlib.paths.default_pack_root", return_value=pack_root):
            plugin.core.shutdown()
        plugin.core._shutdown_done = True  # чтобы atexit не трогал уже удалённый tmp
        self.assertEqual(studio.read_bytes(), before)
        self.assertIn("lib", json.loads(studio.read_text(encoding="utf-8")))

    def test_get_library_returns_77_clips_11_categories(self):
        lib = self.call("anim_library_get")
        self.assertTrue(lib["ok"], lib)
        self.assertEqual(lib["total"], 77)
        self.assertEqual(len(lib["categories"]), 11)
        self.assertEqual(lib["enabled_count"], 0)
        self.assertEqual(len(lib["packs"]), 3)
        self.assertEqual(lib["warnings"], [])
        clip = [c for c in lib["clips"] if c["state"] == "as_lib_ual_dance_loop"][0]
        self.assertEqual(clip["when_effective"]["music"], ["slow", "mid", "fast"])
        self.assertIn("под музыку", clip["badges"][0])
        self.assertFalse(clip["enabled"])

    def test_ui_contributions_transparent_page(self):
        items = asyncio.run(self.plugin.get_ui_contributions())
        self.assertEqual(len(items), 1)
        page = items[0]
        self.assertEqual(page.id, "library")
        self.assertEqual(page.label, "Библиотека Animation")
        self.assertEqual(page.url, "index.html")
        self.assertEqual(page.slot, "page.custom")
        self.assertTrue(page.transparent)

    # ── галочка → состояние ──
    def test_toggle_dance_loop_adds_state_and_second_apply_survives(self):
        res = self.call("anim_library_toggle", uid=DANCE, enabled=True)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["enabled"])
        self.assertIn("as_lib_ual_dance_loop", self.set_toml()["states"])
        self.assertTrue(self.set_path.read_bytes().startswith(self.original_set))
        self.assertIn(DANCE, json.loads(self.paths.state_file.read_text(encoding="utf-8"))["enabled"])
        self.assertTrue((self.set_path.parent / "clips" / "anim-library" / "ual_dance_loop.glb").is_file())
        # Anim Studio «Применить» перезаписал набор — sync возвращает блок.
        rebuilt = _util.STUDIO_PACK_SAMPLE.replace("# time of day: day", "# time of day: day\n# apply 2")
        self.set_path.write_bytes(rebuilt.encode("utf-8"))
        sync = self.call("anim_library_sync")
        self.assertTrue(sync["ok"], sync)
        self.assertTrue(sync["reapplied"])
        self.assertIn("as_lib_ual_dance_loop", self.set_toml()["states"])
        self.assertTrue(self.set_path.read_bytes().startswith(rebuilt.encode("utf-8")))
        # Повторный sync ничего не пишет.
        sync2 = self.call("anim_library_sync")
        self.assertFalse(sync2["reapplied"])
        lib = self.call("anim_library_get")
        self.assertEqual(lib["enabled_count"], 1)
        self.assertEqual([c["state"] for c in lib["clips"] if c["enabled"]], ["as_lib_ual_dance_loop"])

    def test_toggle_off_removes_only_that_state(self):
        self.call("anim_library_toggle", uid=DANCE, enabled=True)
        self.call("anim_library_toggle", uid=IDLE, enabled=True)
        res = self.call("anim_library_toggle", uid=DANCE, enabled=False)
        self.assertTrue(res["ok"], res)
        states = self.set_toml()["states"]
        self.assertNotIn("as_lib_ual_dance_loop", states)
        self.assertIn("as_lib_ual_idle_loop", states)
        self.assertTrue(self.set_path.read_bytes().startswith(self.original_set))
        # последний клип снят — набор вернулся к исходным байтам
        self.call("anim_library_toggle", uid=IDLE, enabled=False)
        self.assertEqual(self.set_path.read_bytes(), self.original_set)

    def test_toggle_unknown_clip_and_write_error_rolls_back(self):
        self.assertFalse(self.call("anim_library_toggle", uid="нет:такого", enabled=True)["ok"])
        with mock.patch.object(SetManager, "_write_set", side_effect=setfile.SetFileError("нет доступа к файлу")):
            res = self.call("anim_library_toggle", uid=DANCE, enabled=True)
        self.assertFalse(res["ok"])
        self.assertIn("нет доступа к файлу", res["error"])
        self.assertFalse(res["enabled"])
        self.assertEqual(json.loads(self.paths.state_file.read_text(encoding="utf-8"))["enabled"], [])
        self.assertEqual(self.set_path.read_bytes(), self.original_set)

    def test_missing_target_reports_error_line(self):
        (self.paths.animpacks_dir / "anim-studio-plus" / "animpack.toml").unlink()
        res = self.call("anim_library_toggle", uid=DANCE, enabled=True)
        self.assertFalse(res["ok"])
        self.assertIn("Контроллер Animation", res["error"])
        self.assertFalse(res["enabled"])

    # ── привязки ──
    def test_bindings_update_and_reset(self):
        self.call("anim_library_toggle", uid=DANCE, enabled=True)
        # Вечерние привязки, а сейчас день — состояние есть, автозапуска нет.
        res = self.call("anim_library_bindings", uid=DANCE, when={"music": ["slow"], "time_of_day": ["evening"], "on_bored": True, "bored_rate": 0.2, "walk": True}, fade=0.5)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["clip"]["fade_effective"], 0.5)
        self.assertTrue(res["clip"]["has_override"])
        self.assertTrue(res["clip"]["when_effective"]["walk"])
        parsed = self.set_toml()
        clip = [c for c in parsed["clips"] if c["name"] == "as_lib_ual_dance_loop"][0]
        self.assertEqual(clip["fade"], 0.5)
        self.assertEqual(parsed["states"]["as_lib_ual_dance_loop"]["fade"], 0.5)
        self.assertNotIn("dance_slow", parsed["states"])  # вечером — не сейчас
        self.assertFalse(any(v["clip"] == "as_lib_ual_dance_loop" for v in parsed["states"]["idle"]["variants"]))
        self.assertIn("as_lib_ual_dance_loop", parsed["states"])
        # Дневные привязки: музыка slow и «от скуки» попадают в набор.
        res = self.call("anim_library_bindings", uid=DANCE, when={"music": ["slow"], "time_of_day": ["day"], "on_bored": True, "bored_rate": 0.2, "walk": True}, fade=0.5)
        self.assertTrue(res["ok"], res)
        parsed = self.set_toml()
        self.assertEqual(parsed["states"]["dance_slow"]["variants"][-1]["clip"], "as_lib_ual_dance_loop")
        self.assertNotIn("dance_mid", parsed["states"])  # mid/fast убраны из привязок
        self.assertNotIn("dance_fast", parsed["states"])
        idle_variants = [v for v in parsed["states"]["idle"]["variants"] if v["clip"] == "as_lib_ual_dance_loop"]
        self.assertEqual(idle_variants, [{"clip": "as_lib_ual_dance_loop", "weight": 0.2}])
        reset = self.call("anim_library_bindings", uid=DANCE, reset=True)
        self.assertTrue(reset["ok"], reset)
        self.assertFalse(reset["clip"]["has_override"])
        self.assertEqual(reset["clip"]["fade_effective"], 0.35)
        parsed = self.set_toml()
        self.assertIn("dance_fast", parsed["states"])
        self.assertFalse(any(v["clip"] == "as_lib_ual_dance_loop" for v in parsed["states"]["idle"]["variants"]))

    # ── проверка на модели ──
    def test_preview_clip_keeps_loop_block_until_stop(self):
        async def fake_restart(self=None, **kwargs):
            return {"ok": True, "loaded": True, "pack": "sameko-anims", "clips": 65, "problems": []}

        self.call("anim_library_toggle", uid=IDLE, enabled=True)
        with mock.patch.object(SetManager, "restart_avatar", new=fake_restart):
            res = self.call("anim_library_preview", uid=DANCE)
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["loaded"])
            self.assertTrue(res["played"])
            self.assertEqual(res["state"], "as_lib_ual_dance_loop")
            # временный greet остаётся в блоке на всё время показа (иначе library_changed сбрасывает показ)
            parsed = self.set_toml()
            self.assertIn("greet", parsed["states"])
            greet = parsed["states"]["greet"]
            self.assertEqual(greet["merge"], "replace")
            self.assertEqual(greet["clip"], "as_lib_ual_dance_loop")
            self.assertTrue(greet["loop"])
            self.assertNotIn({"on": "clip_finished", "to": "idle"}, greet.get("transitions") or [])
            self.assertIn("as_lib_ual_dance_loop", parsed["states"])
            self.assertIn("as_lib_ual_idle_loop", parsed["states"])
            clips_dir = self.set_path.parent / "clips" / "anim-library"
            self.assertTrue((clips_dir / "ual_dance_loop.glb").is_file())
            # опрос вкладки (sync) не сбрасывает показ и не удаляет клип
            self.call("anim_library_sync")
            self.assertTrue(self.set_toml()["states"]["greet"]["loop"])
            self.assertTrue((clips_dir / "ual_dance_loop.glb").is_file())
            # «Остановить показ» возвращает обычный блок без greet
            stop = self.call("anim_library_stop_preview")
            self.assertTrue(stop["ok"], stop)
            parsed2 = self.set_toml()
            self.assertNotIn("greet", parsed2["states"])
            self.assertNotIn("as_lib_ual_dance_loop", parsed2["states"])
            self.assertIn("as_lib_ual_idle_loop", parsed2["states"])
        self.plugin.core.shutdown()
        self.assertFalse(clips_dir.exists())

    def test_preview_restart_failure_reports_and_restores(self):
        async def fail_restart(self=None, **kwargs):
            return {"ok": False, "loaded": False, "error": "Аватар не перезапустился за 40 с", "log_tail": "хвост журнала", "problems": []}

        with mock.patch.object(SetManager, "restart_avatar", new=fail_restart):
            res = self.call("anim_library_preview", uid=IDLE)
        self.assertFalse(res["ok"])
        self.assertIn("не перезапустился", res["error"])
        self.assertEqual(res["log_tail"], "хвост журнала")
        self.assertEqual(setfile.remove_blocks(self.set_path.read_text(encoding="utf-8")).encode("utf-8"), self.original_set)

    def test_preview_clip_failure_recovers_avatar_to_plain_idle(self):
        calls = []

        async def restart(self=None, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return {
                    "ok": True, "loaded": True, "pack": "sameko-anims", "clips": 65,
                    "problems": ["2026-12-23T18:50:50Z INFO [avatar:stderr] [anim] clip 'as_lib_ual_dance_loop': file unreadable — not loaded"],
                }
            return {"ok": True, "loaded": True, "pack": "sameko-anims", "clips": 64, "problems": []}

        with mock.patch.object(SetManager, "restart_avatar", new=restart):
            res = self.call("anim_library_preview", uid=DANCE)
        self.assertFalse(res["ok"])
        self.assertFalse(res["played"])
        self.assertIn("не смог загрузить клип", res["error"])
        self.assertIn("обычную стойку", res["error"])
        self.assertEqual(len(calls), 2)                     # показ + возврат в обычное состояние
        self.assertTrue(res["recovery"]["recovered"])
        # В наборе снова обычный блок без greet; файл клипа на месте для ленивого чтения.
        parsed = self.set_toml()
        self.assertNotIn("greet", parsed["states"])
        self.assertNotIn("as_lib_ual_dance_loop", parsed["states"])
        self.assertTrue((self.set_path.parent / "clips" / "anim-library" / "ual_dance_loop.glb").is_file())

    def test_preview_failure_without_recovery_says_so(self):
        async def restart(self=None, **kwargs):
            return {
                "ok": True, "loaded": True, "pack": "sameko-anims", "clips": 65,
                "problems": [
                    "2026-12-23T18:50:50Z INFO [avatar:stderr] [anim] clip 'as_lib_ual_dance_loop': file unreadable — not loaded",
                    "2026-12-23T18:50:50Z INFO [avatar:stderr] [anim] state 'greet': no variant has a clip this pet can play — resting",
                ],
            }

        with mock.patch.object(SetManager, "restart_avatar", new=restart):
            res = self.call("anim_library_preview", uid=DANCE)
        self.assertFalse(res["ok"])
        self.assertFalse(res["recovery"]["recovered"])
        self.assertIn("перезапустите его вручную", res["error"])
        self.assertEqual(len(res["problems"]), 2)
        self.assertEqual(self.set_path.read_bytes().split(b"# anim-library: begin")[0], self.original_set)

    def test_preview_refused_for_character_not_attached_to_studio(self):
        # Персонаж без addons=["anim-studio-plus"]: общий набор Anim Studio им не носится, показ невозможен.
        chars = self.paths.characters_dir / "sameko"
        (chars / "character.toml").write_text(
            (chars / "character.toml").read_text(encoding="utf-8").replace('addons = ["anim-studio-plus"]', "addons = []"),
            encoding="utf-8",
        )
        async def never(self=None, **kwargs):
            raise AssertionError("перезапуск не должен вызываться")

        with mock.patch.object(SetManager, "restart_avatar", new=never):
            res = self.call("anim_library_preview", uid=DANCE)
        self.assertFalse(res["ok"])
        self.assertIn("не подключён к «Контроллеру Animation»", res["error"])
        self.assertEqual(self.set_path.read_bytes(), self.original_set)

    def test_rate_clip_saved_in_model_profile(self):
        res = self.call("anim_library_rate", uid=DANCE, verdict="unfit")
        self.assertTrue(res["ok"])
        self.assertEqual(res["verdict"], "unfit")
        lib = self.call("anim_library_get")
        clip = [c for c in lib["clips"] if c["uid"] == DANCE][0]
        self.assertEqual(clip["verdict"], "unfit")
        self.assertEqual(lib["clips"][1]["verdict"], "")
        self.assertEqual(self.call("anim_library_rate", uid=DANCE, verdict="clear")["verdict"], "")
        self.assertFalse(self.call("anim_library_rate", uid=DANCE, verdict="может")["ok"])
        self.assertFalse(self.call("anim_library_rate", uid="нет:такого", verdict="fit")["ok"])

    # ── эмоции ──
    def test_model_info_and_morph_bindings(self):
        info = self.call("anim_library_model")
        self.assertTrue(info["ok"], info)
        model = info["model"]
        self.assertTrue(model["is_vrm"])
        self.assertEqual(model["vrm_version"], "1.0")
        self.assertEqual(model["character_name"], "Sameko")
        emotions = {e["id"]: e for e in info["emotions"]}
        self.assertEqual(emotions["happy"]["morph"], "happy")
        self.assertIsNone(emotions["relaxed"]["morph"])  # в синтетической модели нет relaxed
        self.assertEqual(info["limits"]["weight_min"], 0.4)
        self.assertEqual(info["limits"]["weight_max"], 0.8)
        self.assertEqual(info["limits"]["max_layers"], 2)
        # своя привязка
        res = self.call("anim_library_morph_binding", emotion="relaxed", morph="Smile_Wide")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["map"]["relaxed"]["morph"], "Smile_Wide")
        self.assertEqual(res["map"]["relaxed"]["source"], "profile")
        # канал глаз — отказ
        bad = self.call("anim_library_morph_binding", emotion="happy", morph="blink")
        self.assertFalse(bad["ok"])
        self.assertIn("глаз", bad["error"])
        # несуществующий морф — отказ
        self.assertFalse(self.call("anim_library_morph_binding", emotion="happy", morph="Нет")["ok"])
        # поза и значок
        res = self.call("anim_library_morph_binding", emotion="sad", morph="__pose__")
        self.assertTrue(res["ok"])
        self.assertIsNone(res["map"]["sad"]["morph"])
        self.assertIn("поза и значок", res["map"]["sad"]["reason"])
        # сброс к авто
        res = self.call("anim_library_morph_binding", emotion="sad", morph="")
        self.assertTrue(res["ok"])
        self.assertEqual(res["map"]["sad"]["morph"], "sad")
        self.assertEqual(res["map"]["sad"]["source"], "preset")

    def test_emotion_face_plan_and_timeout_neutral(self):
        res = self.call("anim_library_emotion_test", emotion="happy", weight=0.95, timeout=2.0)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "face")
        self.assertEqual(res["morph"], "happy")
        self.assertEqual(res["weight"], 0.8)      # ограничено сверху
        self.assertEqual(res["target"], 0.8)
        self.assertEqual(res["delta"], 0.8)
        self.assertEqual(res["final"], 0.8)
        self.assertEqual(res["fade"], 0.25)
        self.assertEqual(res["timeout"], 2.0)
        self.assertEqual(res["scheduler"]["active_count"], 1)
        self.assertEqual(res["scheduler"]["max_layers"], 2)
        # калиброванный вес и таймаут сохранились в профиле
        info = self.call("anim_library_model")
        self.assertEqual(info["profile"]["weight"], 0.8)
        self.assertEqual(info["profile"]["timeout"], 2.0)
        # тик до таймаута — слой активен, после — нейтраль
        self.assertEqual(self.call("anim_library_emotion_tick")["active_count"], 1)
        with mock.patch("animlib.app.time.time", return_value=10**10):
            tick = self.call("anim_library_emotion_tick")
        self.assertTrue(tick["neutral"])
        self.assertEqual(tick["active_count"], 0)
        self.assertEqual(tick["morphs"], [])

    def test_emotion_fallback_for_missing_morph_and_non_vrm_model(self):
        res = self.call("anim_library_emotion_test", emotion="relaxed")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "pose_icon")
        self.assertEqual(res["message"], "на этой модели лицо не покажет, покажу позой и значком")
        self.assertIn("Спокойствие", res["reason"])
        self.assertEqual(res["fallback"]["icon_key"], "zzz")
        self.assertEqual(res["scheduler"]["active_count"], 0)
        # Меняем модель на «не VRM» (GLB без расширения VRM).
        chars = self.paths.characters_dir / "sameko"
        (chars / "character.toml").write_text(
            (chars / "character.toml").read_text(encoding="utf-8").replace('kind = "vrm"', 'kind = "glb"'), encoding="utf-8"
        )
        (chars / "model.vrm").write_bytes(_util.make_anim_glb([("Idle", 1.0)]))
        info = self.call("anim_library_model", refresh=True)
        self.assertTrue(info["ok"], info)
        self.assertFalse(info["model"]["is_vrm"])
        self.assertIn("не VRM", info["model"]["error"])
        self.assertTrue(all(e["morph"] is None for e in info["emotions"]))
        res = self.call("anim_library_emotion_test", emotion="happy")
        self.assertEqual(res["mode"], "pose_icon")
        self.assertEqual(res["message"], "на этой модели лицо не покажет, покажу позой и значком")
        self.assertEqual(res["fallback"]["icon_key"], "hearts")

    def test_emotion_reset_and_settings(self):
        self.call("anim_library_emotion_test", emotion="happy")
        self.assertEqual(self.call("anim_library_emotion_tick")["active_count"], 1)
        reset = self.call("anim_library_emotion_reset")
        self.assertTrue(reset["neutral"])
        self.assertEqual(reset["active_count"], 0)
        self.assertEqual(reset["morphs"], [])
        settings = self.call("anim_library_emotion_settings", weight=0.1, timeout=99)
        self.assertTrue(settings["ok"])
        self.assertEqual(settings["weight"], 0.4)
        self.assertEqual(settings["timeout"], 30.0)

    def test_model_change_resets_layers(self):
        self.call("anim_library_emotion_test", emotion="happy")
        self.assertEqual(self.call("anim_library_emotion_tick")["active_count"], 1)
        # Подменяем файл модели — модель считается другой, слои сбрасываются.
        chars = self.paths.characters_dir / "sameko"
        (chars / "model.vrm").write_bytes(_util.make_vrm0_glb())
        info = self.call("anim_library_model")
        self.assertTrue(info["ok"])
        self.assertEqual(info["model"]["vrm_version"], "0.x")
        self.assertEqual({e["id"]: e["morph"] for e in info["emotions"]}, {
            "happy": "Joy", "angry": "Angry", "sad": "Sorrow", "relaxed": "Fun", "surprised": "Surprised",
        })
        self.assertEqual(info["scheduler"]["active_count"], 0)
        res = self.call("anim_library_emotion_test", emotion="happy")
        self.assertEqual(res["morph"], "Joy")

    # ── подборка ──
    def test_export_import_selection(self):
        self.call("anim_library_toggle", uid=DANCE, enabled=True)
        self.call("anim_library_bindings", uid=DANCE, when={"music": ["slow"]}, fade=0.45)
        exported = self.call("anim_library_export")
        self.assertTrue(exported["ok"], exported)
        data = exported["selection"]
        self.assertEqual(data["count"], 1)
        parsed = json.loads(exported["json"])
        self.assertEqual(parsed["items"][0]["state"], "as_lib_ual_dance_loop")
        # Снимаем всё, потом импортируем подборку.
        self.call("anim_library_toggle", uid=DANCE, enabled=False)
        self.assertEqual(self.set_path.read_bytes(), self.original_set)
        res = self.call("anim_library_import_selection", payload=exported["json"])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["applied"], [DANCE])
        self.assertEqual(res["missing"], [])
        self.assertEqual(res["apply"]["ok"], True)
        lib = self.call("anim_library_get")
        clip = [c for c in lib["clips"] if c["uid"] == DANCE][0]
        self.assertTrue(clip["enabled"])
        self.assertEqual(clip["when_effective"]["music"], ["slow"])
        self.assertEqual(clip["when_effective"]["time_of_day"], "any")
        self.assertEqual(clip["when_effective"]["on_bored"], False)
        self.assertEqual(clip["fade_effective"], 0.45)
        self.assertIn("as_lib_ual_dance_loop", self.set_toml()["states"])

    # ── выключение ──
    def test_shutdown_restores_set_and_is_idempotent(self):
        self.call("anim_library_toggle", uid=DANCE, enabled=True)
        self.call("anim_library_toggle", uid=IDLE, enabled=True)
        self.assertNotEqual(self.set_path.read_bytes(), self.original_set)
        self.plugin.core.shutdown()
        self.assertEqual(self.set_path.read_bytes(), self.original_set)
        self.assertFalse((self.set_path.parent / "clips" / "anim-library").exists())
        # Повторное выключение безопасно, включённые галочки сохраняются для следующего запуска.
        self.plugin.core.shutdown()
        self.assertEqual(json.loads(self.paths.state_file.read_text(encoding="utf-8"))["enabled"], [DANCE, IDLE])
        self.assertEqual(self.set_path.read_bytes(), self.original_set)

    def test_restart_after_shutdown_reapplies_block(self):
        self.call("anim_library_toggle", uid=DANCE, enabled=True)
        self.plugin.core.shutdown()
        self.assertEqual(self.set_path.read_bytes(), self.original_set)
        plugin2 = main.AnimLibrary(paths=self.paths)
        try:
            sync = _util.unwrap_ui(asyncio.run(plugin2.handle_ui_call("anim_library_sync", "{}")))
            self.assertTrue(sync["ok"], sync)
            self.assertTrue(sync["reapplied"])
            self.assertIn("as_lib_ual_dance_loop", self.set_toml()["states"])
        finally:
            plugin2.core.shutdown()
        self.assertEqual(self.set_path.read_bytes(), self.original_set)

    # ── инструмент и импорт через API ──
    def test_tool_status(self):
        self.call("anim_library_toggle", uid=DANCE, enabled=True)
        stats = asyncio.run(self.plugin.anim_library_status())
        self.assertEqual(stats["clips"], 77)
        self.assertEqual(stats["enabled_states"], ["as_lib_ual_dance_loop"])
        self.assertEqual(stats["target"]["kind"], "anim-studio-plus")
        self.assertTrue(stats["target"]["present"])

    def test_import_api_flow(self):
        data = _util.make_anim_glb([("A", 1.0), ("B", 2.0)])
        import base64
        begin = self.call("anim_library_import_begin", file_name="my.glb", size=len(data))
        self.assertTrue(begin["ok"], begin)
        uid = begin["upload_id"]
        chunk = self.call("anim_library_import_chunk", upload_id=uid, index=0, data_base64=base64.b64encode(data).decode("ascii"))
        self.assertTrue(chunk["ok"], chunk)
        finished = self.call("anim_library_import_finish", upload_id=uid)
        self.assertTrue(finished["ok"], finished)
        self.assertEqual([c["name"] for c in finished["clips"]], ["A", "B"])
        committed = self.call("anim_library_import_commit", pack_name="Своё", items=[
            {"upload_id": uid, "index": 1, "title": "Клип B"},
        ])
        self.assertTrue(committed["ok"], committed)
        self.assertEqual(committed["count"], 1)
        self.assertEqual(committed["pack_id"], "moi_animatsii")
        self.assertEqual(committed["pack_name"], "Мои анимации")
        self.assertTrue(committed["local_only"])
        lib = self.call("anim_library_get", refresh=True)
        self.assertEqual(lib["total"], 78)
        new_clip = [c for c in lib["clips"] if c["pack"] == committed["pack_id"]][0]
        self.assertEqual(new_clip["title"], "Клип B")
        self.assertEqual(new_clip["category"], "my_animations")
        self.assertEqual(new_clip["category_title"], "Мои анимации")
        self.assertEqual(new_clip["pack_title"], "Мои анимации")
        self.assertTrue(new_clip["local_only"])
        self.assertEqual(new_clip["anim"], "B")
        self.assertFalse(new_clip["when_effective"]["on_bored"])
        # Включение локального клипа работает так же.
        res = self.call("anim_library_toggle", uid=new_clip["uid"], enabled=True)
        self.assertTrue(res["ok"], res)
        self.assertIn(new_clip["state"], self.set_toml()["states"])
        self.assertEqual(self.call("anim_library_sync")["ok"], True)


WAVE = "vuena-blocky:vu_wave"


class TriggerBindingTests(unittest.TestCase):
    """Момент воспроизведения: активные привязки к пунктам Anim Studio, lib-состояния, цикл и стоп показа."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_trig_")
        self.root = Path(self.tmp.name)
        self.paths = _util.make_paths(self.root)
        self.base_path = _util.add_base_pack(self.paths)
        self.studio_path = _util.add_studio_json(self.paths)
        self.studio_orig = json.loads(self.studio_path.read_text(encoding="utf-8"))
        self.base_orig = self.base_path.read_bytes()
        self.addon_path = self.paths.animpacks_dir / "anim-studio-plus" / "animpack.toml"
        self.addon_orig = self.addon_path.read_bytes()
        self.base_clips = self.base_path.parent / "clips" / "anim-library"
        self.addon_clips = self.addon_path.parent / "clips" / "anim-library"
        self.plugin = main.AnimLibrary(paths=self.paths)
        self.period_patch = mock.patch.object(bnd, "current_period", return_value="day")
        self.period_patch.start()

    def tearDown(self):
        self.period_patch.stop()
        self.plugin.core.shutdown()
        self.tmp.cleanup()

    def call(self, method, **params):
        result = _util.unwrap_ui(asyncio.run(self.plugin.handle_ui_call(method, json.dumps(params, ensure_ascii=False))))
        return json.loads(json.dumps(result, ensure_ascii=False))

    def studio(self):
        return json.loads(self.studio_path.read_text(encoding="utf-8"))

    def base_text(self):
        return self.base_path.read_text(encoding="utf-8")

    def addon_toml(self):
        return tomllib.loads(self.addon_path.read_text(encoding="utf-8"))

    def base_toml(self):
        return tomllib.loads(self.base_text())

    def clip_state(self, uid):
        lib = self.call("anim_library_get")
        return [c for c in lib["clips"] if c["uid"] == uid][0], lib

    def test_mouse_near_binding_writes_studio_json_base_pack_and_slots(self):
        res = self.call("anim_library_bindings", uid=WAVE, mode="mouse.near", when={}, fade=0.4)
        self.assertTrue(res["ok"], res)
        clip = res["clip"]
        self.assertTrue(clip["enabled"])                     # клип включился автоматически
        self.assertEqual(clip["slot"], "mouse.near")
        self.assertEqual(clip["mode"], "mouse.near")
        self.assertEqual(clip["lib_state"], "lib_vu_wave")
        self.assertEqual(clip["fade_effective"], 0.4)
        # studio.json Anim Studio: поле пункта «Курсор на ней» = lib_vu_wave, остальное не тронуто
        data = self.studio()
        self.assertEqual(data["mouse"]["near"], "lib_vu_wave")
        self.assertEqual(data["mouse"]["shake"], "peace")
        self.assertEqual(data["life"], self.studio_orig["life"])
        self.assertEqual(data["anims"], self.studio_orig["anims"])
        self.assertEqual(data["smoothDance"], True)
        # состояние lib_vu_wave в собственном наборе персонажа + файл клипа
        base = self.base_toml()
        self.assertIn("lib_vu_wave", base["states"])
        self.assertEqual(base["states"]["lib_vu_wave"]["clip"], "lib_vu_wave")
        self.assertEqual(base["states"]["lib_vu_wave"]["transitions"][0], {"on": "clip_finished", "to": "idle"})
        self.assertNotIn("as_lib_vu_wave", base["states"])
        row = [c for c in base["clips"] if c["name"] == "lib_vu_wave"][0]
        self.assertEqual(row["file"], "clips/anim-library/lib_vu_wave.glb")
        self.assertEqual(row["source"], "wave")
        self.assertTrue((self.base_clips / "lib_vu_wave.glb").is_file())
        self.assertTrue(self.base_text().startswith(self.base_orig.decode("utf-8")))
        # блок-дополнение тоже обновлён: as_lib_vu_wave в наборе Anim Studio
        self.assertIn("as_lib_vu_wave", self.addon_toml()["states"])
        self.assertTrue((self.addon_clips / "vu_wave.glb").is_file())
        # слот учтён в состоянии и в ответе библиотеки
        state = json.loads(self.paths.state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["slot_prev"], {"mouse.near": "kiss"})
        self.assertEqual(state["overrides"][WAVE]["slot"], "mouse.near")
        _, lib = self.clip_state(WAVE)
        self.assertEqual(lib["slots"]["mouse.near"]["state"], "lib_vu_wave")
        self.assertEqual(lib["slots"]["mouse.near"]["uid"], WAVE)
        self.assertEqual(lib["enabled_count"], 1)

    def test_slot_is_exclusive_and_unassign_restores_prev(self):
        self.call("anim_library_bindings", uid=WAVE, mode="mouse.near", when={}, fade=0.35)
        # тот же пункт Anim Studio занимает другой клип — прежний слот снимается
        res = self.call("anim_library_bindings", uid=DANCE, mode="mouse.near", when={}, fade=0.35)
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.studio()["mouse"]["near"], "lib_ual_dance_loop")
        wave, lib = self.clip_state(WAVE)
        self.assertEqual(wave["slot"], "")
        self.assertEqual(wave["mode"], "manual")
        self.assertTrue(wave["enabled"])                     # остаётся в наборе как обычное состояние
        self.assertEqual(lib["slots"]["mouse.near"]["uid"], DANCE)
        base = self.base_toml()
        self.assertIn("lib_ual_dance_loop", base["states"])
        self.assertNotIn("lib_vu_wave", base["states"])      # блок персонажа переписан под активный слот
        self.assertEqual(json.loads(self.paths.state_file.read_text(encoding="utf-8"))["slot_prev"], {"mouse.near": "kiss"})
        # снятие привязки: поле возвращается к прежнему значению, блок персонажа очищается
        off = self.call("anim_library_bindings", uid=DANCE, mode="manual", when={}, fade=0.35)
        self.assertTrue(off["ok"], off)
        self.assertEqual(off["clip"]["slot"], "")
        self.assertTrue(off["clip"]["enabled"])
        self.assertEqual(self.studio(), self.studio_orig)
        self.assertNotIn("lib_ual_dance_loop", self.base_toml()["states"])
        self.assertEqual(self.base_path.read_bytes(), self.base_orig)
        self.assertFalse(self.base_clips.exists())
        self.assertEqual(json.loads(self.paths.state_file.read_text(encoding="utf-8"))["slot_prev"], {})

    def test_life_drag_and_custom_modes(self):
        # время суток: «После полуночи»
        res = self.call("anim_library_bindings", uid=WAVE, mode="life.night", when={}, fade=0.35)
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.studio()["life"], {"on": True, "voice": False, "morning": "stretch", "back": "hello", "evening": "yawn", "night": "lib_vu_wave"})
        self.assertIn("lib_vu_wave", self.base_toml()["states"])
        # свой пункт «при перетаскивании»: состояние в наборе персонажа, studio.json не меняется
        res = self.call("anim_library_bindings", uid=DANCE, mode="drag", when={}, fade=0.35)
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.studio()["life"]["night"], "lib_vu_wave")
        self.assertEqual(self.studio()["mouse"], self.studio_orig["mouse"])
        base = self.base_toml()
        self.assertIn("lib_ual_dance_loop", base["states"])
        self.assertIn("lib_vu_wave", base["states"])
        _, lib = self.clip_state(DANCE)
        self.assertEqual(lib["slots"]["drag"]["state"], "lib_ual_dance_loop")
        self.assertEqual(lib["slots"]["life.night"]["state"], "lib_vu_wave")
        # свой пункт (команда/триггер) без Anim Studio
        res = self.call("anim_library_bindings", uid=DANCE, mode="custom", when={}, fade=0.35)
        self.assertTrue(res["ok"], res)
        _, lib = self.clip_state(DANCE)
        self.assertEqual(lib["slots"]["custom"]["state"], "lib_ual_dance_loop")
        # «от скуки» и «под музыку» остаются автозапуском в блоке-дополнении (без слота)
        res = self.call("anim_library_bindings", uid=DANCE, mode="bored", when={"on_bored": True, "bored_rate": 0.25}, fade=0.35)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["clip"]["slot"], "")
        self.assertEqual(res["clip"]["mode"], "bored")
        parsed = self.addon_toml()
        self.assertIn({"clip": "as_lib_ual_dance_loop", "weight": 0.25}, parsed["states"]["idle"]["variants"])
        self.assertNotIn("lib_ual_dance_loop", self.base_toml()["states"])
        # смена на «под музыку» убирает вариант idle
        res = self.call("anim_library_bindings", uid=DANCE, mode="music", when={"music": ["slow", "fast"]}, fade=0.35)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["clip"]["mode"], "music")
        parsed = self.addon_toml()
        self.assertFalse(any(v.get("clip") == "as_lib_ual_dance_loop" for v in parsed["states"]["idle"]["variants"]))
        self.assertEqual(parsed["states"]["dance_slow"]["variants"][-1], {"clip": "as_lib_ual_dance_loop"})
        self.assertEqual(parsed["states"]["dance_fast"]["variants"][-1], {"clip": "as_lib_ual_dance_loop"})
        self.assertNotIn("dance_mid", parsed["states"])

    def test_greet_mode_replaces_greet_and_preview_overrides(self):
        res = self.call("anim_library_bindings", uid=WAVE, mode="greet", when={}, fade=0.35)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["clip"]["slot"], "greet")
        self.assertTrue(res["clip"]["enabled"])
        greet = self.addon_toml()["states"]["greet"]
        self.assertEqual(greet["merge"], "replace")
        self.assertEqual(greet["clip"], "as_lib_vu_wave")
        self.assertFalse(greet["loop"])
        self.assertIn({"on": "clip_finished", "to": "idle"}, greet["transitions"])
        # привязка «при появлении» не требует собственного набора и не трогает studio.json / базовый набор
        self.assertEqual(self.studio(), self.studio_orig)
        self.assertEqual(self.base_path.read_bytes(), self.base_orig)

        during = []

        async def fake_restart(mgr=None, **kwargs):
            during.append(tomllib.loads(self.addon_path.read_text(encoding="utf-8")))
            return {"ok": True, "loaded": True, "pack": "sameko-anims", "clips": 65, "problems": []}

        with mock.patch.object(SetManager, "restart_avatar", new=fake_restart):
            prev = self.call("anim_library_preview", uid=DANCE, loop=False)
            self.assertTrue(prev["ok"], prev)
            # в момент перезапуска движок видит временный greet с показываемым клипом
            self.assertEqual(during[0]["states"]["greet"]["clip"], "as_lib_ual_dance_loop")
            self.assertFalse(during[0]["states"]["greet"]["loop"])
            self.assertIn({"on": "clip_finished", "to": "idle"}, during[0]["states"]["greet"]["transitions"])
            # пока показ идёт, на диске остаётся временный greet показа
            parsed = self.addon_toml()
            self.assertEqual(parsed["states"]["greet"]["clip"], "as_lib_ual_dance_loop")
            # после остановки показа на диске снова постоянная привязка «при появлении»
            stop = self.call("anim_library_stop_preview")
            self.assertTrue(stop["ok"], stop)
            parsed = self.addon_toml()
            self.assertEqual(parsed["states"]["greet"]["clip"], "as_lib_vu_wave")
            self.assertFalse(parsed["states"]["greet"]["loop"])

    def test_builtin_pack_refuses_cue_modes_but_allows_greet(self):
        chars = self.paths.characters_dir / "sameko"
        chars.joinpath("character.toml").write_text(
            chars.joinpath("character.toml").read_text(encoding="utf-8").replace('animpack = "sameko-anims"', 'animpack = "builtin:nayu-anims"'),
            encoding="utf-8",
        )
        res = self.call("anim_library_bindings", uid=WAVE, mode="mouse.near", when={}, fade=0.35)
        self.assertFalse(res["ok"])
        self.assertIn("встроенный набор", res["error"])
        self.assertEqual(self.studio(), self.studio_orig)
        clip, _ = self.clip_state(WAVE)
        self.assertEqual(clip["slot"], "")
        self.assertFalse(clip["enabled"])
        self.assertEqual(self.base_path.read_bytes(), self.base_orig)
        # «при появлении» работает и со встроенным набором (блок-дополнение Anim Studio)
        res = self.call("anim_library_bindings", uid=WAVE, mode="greet", when={}, fade=0.35)
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.addon_toml()["states"]["greet"]["clip"], "as_lib_vu_wave")

    def test_disable_restores_everything_and_restart_reapplies(self):
        self.call("anim_library_bindings", uid=WAVE, mode="mouse.near", when={}, fade=0.35)
        self.call("anim_library_bindings", uid=DANCE, mode="life.night", when={"time_of_day": ["evening"], "music": ["slow"]}, fade=0.5)
        self.assertEqual(self.studio()["mouse"]["near"], "lib_vu_wave")
        self.assertEqual(self.studio()["life"]["night"], "lib_ual_dance_loop")
        self.plugin.core.shutdown()
        # всё возвращено к исходному
        self.assertEqual(self.studio(), self.studio_orig)
        self.assertEqual(self.base_path.read_bytes(), self.base_orig)
        self.assertEqual(self.addon_path.read_bytes(), self.addon_orig)
        self.assertFalse(self.base_clips.exists())
        self.assertFalse(self.addon_clips.exists())
        state = json.loads(self.paths.state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["slot_prev"], {})
        self.assertEqual(sorted(state["enabled"]), sorted([WAVE, DANCE]))
        self.assertEqual(state["overrides"][WAVE]["slot"], "mouse.near")  # намерение сохраняется для следующего запуска
        # запуск заново: первая же синхронизация возвращает привязки
        plugin2 = main.AnimLibrary(paths=self.paths)
        try:
            sync = _util.unwrap_ui(asyncio.run(plugin2.handle_ui_call("anim_library_sync", "{}")))
            self.assertTrue(sync["ok"], sync)
            self.assertTrue(sync["reapplied"])
            self.assertEqual(self.studio()["mouse"]["near"], "lib_vu_wave")
            self.assertEqual(self.studio()["life"]["night"], "lib_ual_dance_loop")
            self.assertIn("lib_vu_wave", self.base_toml()["states"])
            self.assertIn("as_lib_ual_dance_loop", self.addon_toml()["states"])
            prev = json.loads(self.paths.state_file.read_text(encoding="utf-8"))["slot_prev"]
            self.assertEqual(prev, {"mouse.near": "kiss", "life.night": "yawn"})
        finally:
            plugin2.core.shutdown()
        self.assertEqual(self.studio(), self.studio_orig)
        self.assertEqual(self.base_path.read_bytes(), self.base_orig)

    def test_sync_restores_studio_field_and_base_block_after_anim_studio_rewrite(self):
        self.call("anim_library_bindings", uid=WAVE, mode="mouse.near", when={}, fade=0.35)
        # 1) Anim Studio перезаписал studio.json своим значением
        data = self.studio()
        data["mouse"]["near"] = "kiss"
        self.studio_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # 2) «Применить» в Anim Studio дописало свой FX-блок в конец набора персонажа (после нашего блока)
        fx = "# ── Anim Studio: faces and icons (written by the plugin, rewritten on every Apply) ──\n[[props]]\nname = \"agent_gemini\"\nfile = \"clips/anim-studio-plus-fx/agent_gemini.png\"\n# ── end of Anim Studio ──\n"
        self.base_path.write_bytes(self.base_path.read_bytes() + fx.encode("utf-8"))
        sync = self.call("anim_library_sync")
        self.assertTrue(sync["ok"], sync)
        self.assertTrue(sync["reapplied"])
        self.assertEqual(self.studio()["mouse"]["near"], "lib_vu_wave")
        text = self.base_text()
        self.assertIn("agent_gemini", text)                                  # чужой FX-блок на месте
        self.assertIn("[states.lib_vu_wave]", text)
        self.assertEqual(text.count("# anim-library: begin"), 1)
        self.assertTrue(text.rstrip().endswith("# anim-library: end"))
        # структура TOML валидна, база без нашего блока = исходный набор + FX-блок Anim Studio
        self.assertIn("lib_vu_wave", tomllib.loads(text)["states"])
        self.assertEqual(setfile.remove_blocks(text), self.base_orig.decode("utf-8") + fx)

    def test_export_import_selection_keeps_slot(self):
        self.call("anim_library_bindings", uid=WAVE, mode="mouse.near", when={"time_of_day": ["day"]}, fade=0.45)
        exported = self.call("anim_library_export")
        self.assertTrue(exported["ok"], exported)
        item = exported["selection"]["items"][0]
        self.assertEqual(item["slot"], "mouse.near")
        self.assertEqual(item["mode"], "mouse.near")
        self.assertEqual(item["fade"], 0.45)
        # снимаем привязку и выключаем клип
        self.call("anim_library_bindings", uid=WAVE, mode="manual", when={}, fade=0.35)
        self.call("anim_library_toggle", uid=WAVE, enabled=False)
        self.assertEqual(self.studio(), self.studio_orig)
        self.assertEqual(self.base_path.read_bytes(), self.base_orig)
        self.assertEqual(self.addon_path.read_bytes(), self.addon_orig)
        # импорт подборки возвращает привязку и активный пункт Anim Studio
        res = self.call("anim_library_import_selection", payload=exported["json"])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["applied"], [WAVE])
        self.assertEqual(self.studio()["mouse"]["near"], "lib_vu_wave")
        self.assertIn("lib_vu_wave", self.base_toml()["states"])
        self.assertIn("as_lib_vu_wave", self.addon_toml()["states"])
        clip, lib = self.clip_state(WAVE)
        self.assertTrue(clip["enabled"])
        self.assertEqual(clip["slot"], "mouse.near")
        self.assertEqual(clip["fade_effective"], 0.45)
        self.assertEqual(lib["slots"]["mouse.near"]["uid"], WAVE)

    def test_bindings_write_failure_rolls_back_state(self):
        with mock.patch.object(SetManager, "_write_set", side_effect=setfile.SetFileError("диск переполнен")):
            res = self.call("anim_library_bindings", uid=WAVE, mode="mouse.near", when={}, fade=0.35)
        self.assertFalse(res["ok"])
        self.assertIn("диск переполнен", res["error"])
        # откат: клип не включён, слот не записан, studio.json и наборы не изменены
        self.assertEqual(self.studio(), self.studio_orig)
        self.assertEqual(self.base_path.read_bytes(), self.base_orig)
        self.assertEqual(self.addon_path.read_bytes(), self.addon_orig)
        state = json.loads(self.paths.state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["enabled"], [])
        self.assertEqual(state["overrides"], {})
        self.assertEqual(state["slot_prev"], {})

    def test_preview_loop_stop_and_reload_model(self):
        seen = []

        async def fake_restart(mgr=None, **kwargs):
            seen.append(tomllib.loads(self.addon_path.read_text(encoding="utf-8")))
            return {"ok": True, "loaded": True, "pack": "sameko-anims", "clips": 65, "problems": []}

        with mock.patch.object(SetManager, "restart_avatar", new=fake_restart):
            # показ по кругу (по умолчанию)
            res = self.call("anim_library_preview", uid=IDLE)
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["loop"])
            self.assertEqual(res["preview_active"], {"uid": IDLE, "state": "as_lib_ual_idle_loop", "loop": True})
            self.assertTrue(seen[0]["states"]["greet"]["loop"])
            self.assertEqual(seen[0]["states"]["greet"]["clip"], "as_lib_ual_idle_loop")
            self.assertNotIn({"on": "clip_finished", "to": "idle"}, seen[0]["states"]["greet"].get("transitions") or [])
            self.assertTrue(seen[0]["states"]["as_lib_ual_idle_loop"]["loop"])
            self.assertTrue(self.addon_toml()["states"]["greet"]["loop"])  # на диске — блок показа
            self.assertEqual(self.addon_toml()["states"]["greet"]["clip"], "as_lib_ual_idle_loop")
            self.assertEqual(self.call("anim_library_get")["preview_active"]["uid"], IDLE)
            # «Обновить модель» во время показа: клип показывается снова (блок показа сохраняется)
            reload = self.call("anim_library_reload_model")
            self.assertTrue(reload["ok"], reload)
            self.assertEqual(reload["preview_active"], {"uid": IDLE, "state": "as_lib_ual_idle_loop", "loop": True})
            self.assertTrue(seen[1]["states"]["greet"]["loop"])
            self.assertEqual(seen[1]["states"]["greet"]["clip"], "as_lib_ual_idle_loop")
            self.assertTrue(self.addon_toml()["states"]["greet"]["loop"])
            # «Остановить показ»: перезапуск с обычным блоком, показ снят
            stop = self.call("anim_library_stop_preview")
            self.assertTrue(stop["ok"], stop)
            self.assertTrue(stop["stopped"])
            self.assertNotIn("greet", seen[2]["states"])
            self.assertIsNone(self.call("anim_library_get")["preview_active"])
            # показ без цикла: один раз, затем idle
            res2 = self.call("anim_library_preview", uid=DANCE, loop=False)
            self.assertTrue(res2["ok"], res2)
            self.assertFalse(res2["loop"])
            self.assertFalse(seen[3]["states"]["greet"]["loop"])
            self.assertEqual(seen[3]["states"]["greet"]["clip"], "as_lib_ual_dance_loop")
            self.assertIn({"on": "clip_finished", "to": "idle"}, seen[3]["states"]["greet"]["transitions"])
            self.assertEqual(self.addon_toml()["states"]["greet"]["clip"], "as_lib_ual_dance_loop")
            self.assertFalse(self.addon_toml()["states"]["greet"]["loop"])
            # «Обновить модель» без активного показа — обычный перезапуск
            stop2 = self.call("anim_library_stop_preview")
            self.assertTrue(stop2["ok"])
            reload2 = self.call("anim_library_reload_model")
            self.assertTrue(reload2["ok"], reload2)
            self.assertIsNone(reload2["preview_active"])
            self.assertNotIn("greet", seen[-1]["states"])


class ControllerMergeTests(unittest.TestCase):
    """Связка с «Контроллером Animation»: studio.json — источник правды, слияние без потерь (T3–T5)."""

    DANCE = "quaternius-ual:ual_dance_loop"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_merge_")
        self.root = Path(self.tmp.name)
        self.paths = _util.make_paths(self.root)
        self.plugin = main.AnimLibrary(paths=self.paths)
        self.set_path = self.paths.animpacks_dir / "anim-studio-plus" / "animpack.toml"
        self.studio = self.paths.animpacks_dir / "anim-studio-plus" / "studio.json"
        self.period_patch = mock.patch.object(bnd, "current_period", return_value="day")
        self.period_patch.start()

    def tearDown(self):
        self.period_patch.stop()
        self.plugin.core.shutdown()
        self.tmp.cleanup()

    def call(self, method, **params):
        result = _util.unwrap_ui(asyncio.run(self.plugin.handle_ui_call(method, json.dumps(params, ensure_ascii=False))))
        return json.loads(json.dumps(result, ensure_ascii=False))

    def set_toml(self):
        return tomllib.loads(self.set_path.read_text(encoding="utf-8"))

    def studio_data(self) -> dict:
        return json.loads(self.studio.read_text(encoding="utf-8"))

    def write_studio(self, data: dict) -> None:
        self.studio.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def lib_entry(self, state: str = "as_lib_ual_dance_loop") -> dict:
        return next(e for e in self.studio_data()["lib"] if e["state"] == state)

    def edit_entry(self, state: str, **fields) -> None:
        data = self.studio_data()
        for e in data["lib"]:
            if e["state"] == state:
                e.update(fields)
        self.write_studio(data)

    def clip_view(self, state: str = "as_lib_ual_dance_loop") -> dict:
        lib = self.call("anim_library_get")
        return next(c for c in lib["clips"] if c["state"] == state)

    def test_controller_edits_survive_library_sync(self):
        res = self.call("anim_library_toggle", uid=self.DANCE, enabled=True)
        self.assertTrue(res["ok"], res)
        self.assertTrue(self.studio.is_file())
        # Контроллер поменял скорость, плавность, «от скуки» и темпы в studio.json.
        self.edit_entry(
            "as_lib_ual_dance_loop",
            speed=0.5, fade=0.8,
            idle={"on": True, "weight": 0.6},
            music={"slow": True, "mid": False, "fast": False},
        )
        sync = self.call("anim_library_sync")
        self.assertTrue(sync["ok"], sync)
        e = self.lib_entry()
        self.assertEqual(e["speed"], 0.5)
        self.assertEqual(e["fade"], 0.8)
        self.assertEqual(e["idle"], {"on": True, "weight": 0.6})
        self.assertEqual(e["music"], {"slow": True, "mid": False, "fast": False})
        # Библиотека видит правки контроллера.
        view = self.clip_view()
        self.assertEqual(view["speed"], 0.5)
        self.assertEqual(view["fade_effective"], 0.8)
        self.assertTrue(view["when_effective"]["on_bored"])
        self.assertAlmostEqual(view["when_effective"]["bored_rate"], 0.6)
        self.assertEqual(view["when_effective"]["music"], ["slow"])
        self.assertAlmostEqual(view["duration_effective"], view["duration"] / 0.5, places=2)
        # И блок-дополнение собрано с новыми значениями.
        parsed = self.set_toml()
        clip = [c for c in parsed["clips"] if c["name"] == "as_lib_ual_dance_loop"][0]
        self.assertEqual(clip["speed"], 0.5)
        self.assertEqual(clip["fade"], 0.8)
        self.assertEqual(parsed["states"]["as_lib_ual_dance_loop"]["fade"], 0.8)
        idle = [v for v in parsed["states"]["idle"]["variants"] if v["clip"] == "as_lib_ual_dance_loop"]
        self.assertEqual(idle, [{"clip": "as_lib_ual_dance_loop", "weight": 0.6}])
        self.assertIn("dance_slow", parsed["states"])
        self.assertNotIn("dance_mid", parsed["states"])
        self.assertNotIn("dance_fast", parsed["states"])
        # Повторный sync ничего не откатывает.
        self.call("anim_library_sync")
        self.assertEqual(self.lib_entry()["speed"], 0.5)
        self.assertEqual(self.lib_entry()["fade"], 0.8)

    def test_controller_disable_is_visible_and_library_can_reenable(self):
        self.call("anim_library_toggle", uid=self.DANCE, enabled=True)
        self.edit_entry("as_lib_ual_dance_loop", enabled=False)
        self.assertFalse(self.clip_view()["enabled"])
        self.assertIs(self.clip_view()["studio_enabled"], False)
        sync = self.call("anim_library_sync")
        self.assertTrue(sync["ok"], sync)
        self.assertNotIn("as_lib_ual_dance_loop", self.set_toml()["states"])
        # Запись остаётся с enabled=false — библиотека её не перетирает.
        self.assertFalse(self.lib_entry()["enabled"])
        self.assertFalse(self.clip_view()["enabled"])
        # Галочка в библиотеке включает клип обратно.
        res = self.call("anim_library_toggle", uid=self.DANCE, enabled=True)
        self.assertTrue(res["ok"], res)
        self.assertTrue(self.lib_entry()["enabled"])
        self.assertIn("as_lib_ual_dance_loop", self.set_toml()["states"])
        self.assertTrue(self.clip_view()["enabled"])

    def test_idle_checkbox_from_library_writes_studio_and_controller_edit_is_seen(self):
        self.call("anim_library_toggle", uid=self.DANCE, enabled=True)
        # Галочка «сама от скуки» в библиотеке → idle.on в studio.json.
        res = self.call("anim_library_bindings", uid=self.DANCE, when={"on_bored": True, "bored_rate": 0.4, "music": ["slow", "mid", "fast"]})
        self.assertTrue(res["ok"], res)
        e = self.lib_entry()
        self.assertEqual(e["idle"], {"on": True, "weight": 0.4})
        variants = [v for v in self.set_toml()["states"]["idle"]["variants"] if v["clip"] == "as_lib_ual_dance_loop"]
        self.assertEqual(variants, [{"clip": "as_lib_ual_dance_loop", "weight": 0.4}])
        # Контроллер снял «от скуки» в studio.json → библиотека это видит, даже если было её сохранение.
        self.edit_entry("as_lib_ual_dance_loop", idle={"on": False, "weight": 0.15})
        self.call("anim_library_sync")
        view = self.clip_view()
        self.assertFalse(view["when_effective"]["on_bored"])
        self.assertNotIn("as_lib_ual_dance_loop", [v["clip"] for v in self.set_toml()["states"]["idle"]["variants"]])
        self.assertEqual(self.lib_entry()["idle"], {"on": False, "weight": 0.15})

    def test_library_uncheck_idle_removes_only_idle(self):
        self.call("anim_library_toggle", uid=self.DANCE, enabled=True)
        self.call("anim_library_bindings", uid=self.DANCE, when={"on_bored": True, "bored_rate": 0.4, "music": ["slow", "mid", "fast"]})
        res = self.call("anim_library_bindings", uid=self.DANCE, when={"on_bored": False, "bored_rate": 0.4, "music": ["slow", "mid", "fast"]})
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.lib_entry()["idle"], {"on": False, "weight": 0.15})
        self.assertIn("as_lib_ual_dance_loop", self.set_toml()["states"])

    def test_speed_range_025_20_reaches_block(self):
        self.call("anim_library_toggle", uid=self.DANCE, enabled=True)
        self.edit_entry("as_lib_ual_dance_loop", speed=2.0)
        self.call("anim_library_sync")
        parsed = self.set_toml()
        clip = [c for c in parsed["clips"] if c["name"] == "as_lib_ual_dance_loop"][0]
        self.assertEqual(clip["speed"], 2.0)
        self.assertEqual(self.clip_view()["speed"], 2.0)
        self.edit_entry("as_lib_ual_dance_loop", speed=0.25)
        self.call("anim_library_sync")
        clip = [c for c in self.set_toml()["clips"] if c["name"] == "as_lib_ual_dance_loop"][0]
        self.assertEqual(clip["speed"], 0.25)

    def test_companion_check_in_bootstrap(self):
        boot = self.call("anim_library_bootstrap")
        self.assertTrue(boot["ok"])
        comp = boot["companion"]
        self.assertEqual(comp["id"], "anim-studio-plus")
        self.assertEqual(comp["title"], "Контроллер Animation")
        self.assertTrue(comp["addon_pack"])
        self.assertFalse(comp["installed"])       # во временной папке плагина контроллера нет
        self.assertFalse(comp["ok"])
        self.assertIn("Контроллер Animation", comp["hint"])
        self.assertIsNone(self.plugin.core._library)  # bootstrap по-прежнему ленивый
        # Появляется установленный контроллер (config/plugins/anim-studio-plus/plugin.toml).
        config_dir = self.paths.pack_root.parent.parent
        ctrl = config_dir / "plugins" / "anim-studio-plus"
        ctrl.mkdir(parents=True, exist_ok=True)
        (ctrl / "plugin.toml").write_text('[plugin]\nid = "anim-studio-plus"\n', encoding="utf-8")
        comp2 = self.call("anim_library_bootstrap")["companion"]
        self.assertTrue(comp2["installed"])
        self.assertTrue(comp2["ok"])
        self.assertEqual(comp2["hint"], "")
        self.assertEqual(asyncio.run(self.plugin.anim_library_status())["companion"]["ok"], True)


if __name__ == "__main__":
    unittest.main()
