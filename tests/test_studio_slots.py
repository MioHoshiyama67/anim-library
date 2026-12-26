"""Тесты активных привязок к пунктам Anim Studio (поля studio.json)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _util  # noqa: E402
from animlib import studio_slots  # noqa: E402
from animlib.paths import Paths  # noqa: E402


class StudioSlotsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_slots_")
        self.root = Path(self.tmp.name)
        self.paths = Paths(plugin_dir=_util.make_plugin_dir(self.root, copy_packs=False), pack_root=self.root / "companion" / "pack")
        self.studio = self.paths.animpacks_dir / "anim-studio-plus" / "studio.json"
        self.studio.parent.mkdir(parents=True, exist_ok=True)
        self.original = json.loads(json.dumps(_util.STUDIO_JSON_SAMPLE))
        self.studio.write_text(json.dumps(self.original, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def read(self):
        return json.loads(self.studio.read_text(encoding="utf-8"))

    def test_assign_records_prev_and_keeps_other_fields(self):
        res = studio_slots.sync_studio_slots(self.paths, {"mouse.near": "lib_kay_hit_b", "life.night": "lib_vu_wave"}, {})
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["changed"])
        self.assertEqual(res["slot_prev"], {"mouse.near": "kiss", "life.night": "yawn"})
        data = self.read()
        self.assertEqual(data["mouse"]["near"], "lib_kay_hit_b")
        self.assertEqual(data["mouse"]["shake"], "peace")          # другие поля не тронуты
        self.assertEqual(data["life"]["night"], "lib_vu_wave")
        self.assertEqual(data["life"]["morning"], "stretch")
        self.assertEqual(data["anims"], self.original["anims"])     # анимации Anim Studio не тронуты
        self.assertEqual(data["smoothDance"], True)
        # .bak — копия до записи
        self.assertEqual(json.loads((self.studio.parent / "studio.json.bak").read_text(encoding="utf-8")), self.original)
        # повторная синхронизация ничего не меняет
        again = studio_slots.sync_studio_slots(self.paths, {"mouse.near": "lib_kay_hit_b", "life.night": "lib_vu_wave"}, res["slot_prev"])
        self.assertFalse(again["changed"])
        self.assertEqual(again["slot_prev"], {"mouse.near": "kiss", "life.night": "yawn"})

    def test_release_restores_previous_values(self):
        res = studio_slots.sync_studio_slots(self.paths, {"mouse.near": "lib_a", "mouse.shake": "lib_b", "life.back": "lib_c"}, {})
        prev = res["slot_prev"]
        self.assertEqual(prev, {"mouse.near": "kiss", "mouse.shake": "peace", "life.back": "hello"})
        # освобождаем mouse.near и life.back, mouse.shake остаётся
        res2 = studio_slots.sync_studio_slots(self.paths, {"mouse.shake": "lib_b"}, prev)
        self.assertTrue(res2["ok"])
        self.assertTrue(res2["changed"])
        data = self.read()
        self.assertEqual(data["mouse"]["near"], "kiss")
        self.assertEqual(data["mouse"]["shake"], "lib_b")
        self.assertEqual(data["life"]["back"], "hello")
        self.assertEqual(res2["slot_prev"], {"mouse.shake": "peace"})
        # освобождаем всё — возвращается исходник
        res3 = studio_slots.sync_studio_slots(self.paths, {}, res2["slot_prev"])
        self.assertTrue(res3["ok"])
        self.assertEqual(self.read(), self.original)
        self.assertEqual(res3["slot_prev"], {})

    def test_user_change_in_anim_studio_is_not_overwritten_on_release(self):
        res = studio_slots.sync_studio_slots(self.paths, {"mouse.near": "lib_a"}, {})
        data = self.read()
        data["mouse"]["near"] = "excited"      # пользователь сам поменял в Anim Studio
        self.studio.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        res2 = studio_slots.sync_studio_slots(self.paths, {}, res["slot_prev"])
        self.assertTrue(res2["ok"])
        self.assertEqual(self.read()["mouse"]["near"], "excited")
        self.assertEqual(res2["slot_prev"], {})

    def test_reassign_restores_latest_prev_value(self):
        # Слот был занят, Anim Studio перезаписал поле своим значением "kiss",
        # потом снова назначили нашу анимацию: прежнее значение не теряется.
        res = studio_slots.sync_studio_slots(self.paths, {"life.evening": "lib_a"}, {})
        res = studio_slots.sync_studio_slots(self.paths, {"life.evening": "lib_b"}, res["slot_prev"])
        self.assertEqual(self.read()["life"]["evening"], "lib_b")
        self.assertEqual(res["slot_prev"], {"life.evening": "yawn"})
        res = studio_slots.sync_studio_slots(self.paths, {}, res["slot_prev"])
        self.assertEqual(self.read()["life"]["evening"], "yawn")

    def test_missing_studio_json(self):
        self.studio.unlink()
        # нет файла и нет активных слотов — не ошибка
        res = studio_slots.sync_studio_slots(self.paths, {}, {})
        self.assertTrue(res["ok"])
        self.assertFalse(res["changed"])
        # назначить слот без файла нельзя — понятная ошибка
        res = studio_slots.sync_studio_slots(self.paths, {"mouse.near": "lib_a"}, {})
        self.assertFalse(res["ok"])
        self.assertIn("studio.json", res["error"])

    def test_corrupt_studio_json_is_not_touched(self):
        self.studio.write_text("{битый", encoding="utf-8")
        res = studio_slots.sync_studio_slots(self.paths, {"mouse.near": "lib_a"}, {})
        self.assertFalse(res["ok"])
        self.assertEqual(self.studio.read_text(encoding="utf-8"), "{битый")

    def test_unknown_slots_ignored(self):
        res = studio_slots.sync_studio_slots(self.paths, {"что.то": "lib_a", "greet": "lib_b"}, {"мусор": "x"})
        self.assertTrue(res["ok"])
        self.assertFalse(res["changed"])
        self.assertEqual(res["slot_prev"], {})
        self.assertEqual(self.read(), self.original)


def _lib_spec(state: str = "as_lib_demo", **over) -> dict:
    spec = {
        "state": state,
        "title": "Демо",
        "pack": "demo",
        "pack_title": "Демо-пакет",
        "category": "idle",
        "file": "clips/anim-library/demo.glb",
        "source": "demo",
        "loop": True,
        "enabled": True,
        "duration": 1.5,
        "fade": 0.35,
        "speed": 1.0,
        "when": {"on_bored": False, "bored_rate": None, "music": []},
        "when_effective": {"on_bored": False, "bored_rate": None, "music": []},
        "mode": "bored",
        "slot": "",
    }
    spec.update(over)
    return spec


class StudioLibrarySyncTests(unittest.TestCase):
    """Правило слияния: sync_library не перетирает правки, сделанные в контроллере."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_sync_")
        self.root = Path(self.tmp.name)
        self.paths = Paths(plugin_dir=_util.make_plugin_dir(self.root, copy_packs=False), pack_root=self.root / "companion" / "pack")
        self.studio = self.paths.animpacks_dir / "anim-studio-plus" / "studio.json"
        self.studio.parent.mkdir(parents=True, exist_ok=True)
        self.studio.write_text(json.dumps(_util.STUDIO_JSON_SAMPLE, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def read(self):
        return json.loads(self.studio.read_text(encoding="utf-8"))

    def entry(self, state: str = "as_lib_demo") -> dict:
        return next(e for e in self.read()["lib"] if e["state"] == state)

    def test_first_sync_creates_entry(self):
        res = studio_slots.sync_library(self.paths, [_lib_spec()])
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["changed"])
        e = self.entry()
        self.assertEqual(e["speed"], 1.0)
        self.assertEqual(e["fade"], 0.35)
        self.assertFalse(e["idle"]["on"])
        self.assertEqual(e["enabled"], True)

    def test_controller_edits_survive_sync(self):
        studio_slots.sync_library(self.paths, [_lib_spec()])
        # Контроллер поменял скорость, плавность, «от скуки», темпы и выключил клип.
        data = self.read()
        data["lib"][0].update({
            "speed": 0.5, "fade": 0.8,
            "idle": {"on": True, "weight": 0.6},
            "music": {"slow": True, "mid": False, "fast": False},
            "enabled": False,
        })
        self.studio.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # Библиотека синкает свой каталог (там старые значения) — правки контроллера остаются.
        res = studio_slots.sync_library(self.paths, [_lib_spec()])
        self.assertTrue(res["ok"], res)
        e = self.entry()
        self.assertEqual(e["speed"], 0.5)
        self.assertEqual(e["fade"], 0.8)
        self.assertEqual(e["idle"], {"on": True, "weight": 0.6})
        self.assertEqual(e["music"], {"slow": True, "mid": False, "fast": False})
        self.assertFalse(e["enabled"])
        # Повторный синк ничего не меняет и не поднимает libRev.
        rev = self.read().get("libRev")
        again = studio_slots.sync_library(self.paths, [_lib_spec()])
        self.assertFalse(again["changed"])
        self.assertEqual(self.read().get("libRev"), rev)

    def test_explicit_library_action_updates_only_its_fields(self):
        studio_slots.sync_library(self.paths, [_lib_spec()])
        data = self.read()
        data["lib"][0].update({"speed": 0.4, "enabled": False, "idle": {"on": True, "weight": 0.7}, "music": {"slow": True, "mid": False, "fast": False}})
        self.studio.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        when = {"on_bored": False, "bored_rate": None, "music": []}
        res = studio_slots.sync_library(
            self.paths, [_lib_spec()],
            explicit={"as_lib_demo": when}, explicit_fade={"as_lib_demo": 0.2}, force_enabled={"as_lib_demo"},
        )
        self.assertTrue(res["ok"], res)
        e = self.entry()
        self.assertEqual(e["speed"], 0.4)                       # скорость не тронута
        self.assertEqual(e["fade"], 0.2)                        # плавность — из явного действия
        self.assertEqual(e["idle"], {"on": False, "weight": 0.15})
        self.assertEqual(e["music"], {"slow": False, "mid": False, "fast": False})
        self.assertTrue(e["enabled"])                           # галочку включили

    def test_controller_loop_and_bored_fits_survive_sync(self):
        # Каталог библиотеки считает клип одноразовым (loop=False).
        studio_slots.sync_library(self.paths, [_lib_spec(loop=False)])
        self.assertFalse(self.entry()["loop"])
        data = self.read()
        # Контроллер зациклил клип («Подогнать под скуку» → цикл) и записал подгонку.
        data["lib"][0]["loop"] = True
        data["fits"] = {"lib:as_lib_demo": {"target": 8, "mode": "hold", "rebuiltFile": "clips/bored/demo_hold.glb", "rebuiltDuration": 8.0}}
        self.studio.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        res = studio_slots.sync_library(self.paths, [_lib_spec(loop=False)])
        self.assertTrue(res["ok"], res)
        self.assertTrue(self.entry()["loop"])                   # зацикливание из контроллера не перетёрто
        self.assertEqual(self.read()["fits"], data["fits"])     # подгонка длительности на месте
        # У новой записи (без existing) зацикливание всё ещё берётся из каталога.
        studio_slots.sync_library(self.paths, [_lib_spec(loop=False), _lib_spec("as_lib_new", loop=False)])
        self.assertFalse(self.entry("as_lib_new")["loop"])
        self.assertTrue(self.entry("as_lib_demo")["loop"])

    def test_disabled_library_clip_is_removed_from_lib(self):
        studio_slots.sync_library(self.paths, [_lib_spec()])
        res = studio_slots.sync_library(self.paths, [_lib_spec(enabled=False)])
        self.assertTrue(res["ok"], res)
        self.assertNotIn("lib", self.read())

    def test_speed_range_025_20_kept_and_clamped(self):
        studio_slots.sync_library(self.paths, [_lib_spec("as_lib_slow", speed=0.25), _lib_spec("as_lib_fast", speed=2.0)])
        self.assertEqual(self.entry("as_lib_slow")["speed"], 0.25)
        self.assertEqual(self.entry("as_lib_fast")["speed"], 2.0)
        # Вне диапазона — ограничивается 0.25 / 2.0, а не отбрасывается.
        data = self.read()
        for e in data["lib"]:
            e["speed"] = 0.1 if e["state"] == "as_lib_slow" else 9
        self.studio.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        view = studio_slots.read_view(self.paths)
        self.assertEqual(view["lib"]["as_lib_slow"]["speed"], 0.25)
        self.assertEqual(view["lib"]["as_lib_fast"]["speed"], 2.0)
        res = studio_slots.sync_library(self.paths, [_lib_spec("as_lib_slow", speed=0.25), _lib_spec("as_lib_fast", speed=2.0)])
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.entry("as_lib_slow")["speed"], 0.25)
        self.assertEqual(self.entry("as_lib_fast")["speed"], 2.0)


if __name__ == "__main__":
    unittest.main()
