"""Тесты каталогов: поставка 77 клипов, проверка записей, новые категории, GLB."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _util  # noqa: E402
from animlib import catalogs  # noqa: E402
from animlib.paths import Paths  # noqa: E402


class ShippedLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.paths = Paths(plugin_dir=_util.PLUGIN_DIR, pack_root=Path(tempfile.gettempdir()) / "anlib-no-pack-root")
        # Только поставляемые пакеты: свои пакеты пользователя из packs/local/ не считаем.
        cls.lib = catalogs.load_library(cls.paths, shipped_only=True)

    def test_three_packs_77_clips_11_categories(self):
        lib = self.lib
        self.assertEqual(lib.errors, [])
        self.assertEqual(lib.warnings, [])
        self.assertEqual(len(lib.clips), 77)
        self.assertEqual([p["id"] for p in lib.packs], ["kaykit-adventurers", "quaternius-ual", "vuena-blocky"])
        self.assertEqual({p["id"]: p["clips"] for p in lib.packs}, {"kaykit-adventurers": 22, "quaternius-ual": 45, "vuena-blocky": 10})
        self.assertEqual([c["id"] for c in lib.categories], [
            "dances", "idle", "sitting", "walking", "workout", "work", "combat", "sleep", "greeting", "emotions", "spawn",
        ])
        self.assertEqual(sum(c["count"] for c in lib.categories), 77)
        counts = {c["id"]: c["count"] for c in lib.categories}
        self.assertEqual(counts["sleep"], 0)  # папка sleep пуста намеренно
        self.assertEqual(counts["greeting"], 1)  # vuena wave
        titles = {c["id"]: c["title"] for c in lib.categories}
        self.assertEqual(titles["dances"], "Танцы")
        self.assertEqual(titles["emotions"], "Эмоции")

    def test_clips_are_valid_and_available(self):
        for clip in self.lib.clips:
            self.assertTrue(clip.state.startswith("as_lib_"), clip.state)
            self.assertTrue(Path(clip.abs_path).is_file(), clip.abs_path)
            self.assertFalse(clip.local_only)
            self.assertEqual(clip.license, "CC0-1.0")
            self.assertIsNotNone(clip.anim, clip.uid)  # имя анимации внутри GLB найдено
            self.assertTrue(clip.title)
            self.assertIn(clip.category, {c["id"] for c in self.lib.categories})
        self.assertEqual(len({c.state for c in self.lib.clips}), 77)

    def test_dance_loop_clip(self):
        clip = self.lib.by_uid["quaternius-ual:ual_dance_loop"]
        self.assertEqual(clip.state, "as_lib_ual_dance_loop")
        self.assertEqual(clip.title, "Танец")
        self.assertEqual(clip.anim, "Dance_Loop")
        self.assertEqual(clip.file, "dances/Dance_Loop.glb")
        self.assertTrue(clip.loop)
        self.assertEqual(clip.when["music"], ["slow", "mid", "fast"])
        self.assertEqual(clip.when["time_of_day"], "any")
        self.assertAlmostEqual(clip.fade, 0.35)

    def test_all_glb_structurally_consistent(self):
        """Все 77 GLB: буфер = BIN-чанк, все bufferView/accessor внутри буфера, чанки выровнены."""
        import struct
        pads = {5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4}
        widths = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
        packs = _util.PLUGIN_DIR / "packs"
        files = sorted(p for p in packs.rglob("*.glb") if "local" not in p.relative_to(packs).parts)
        self.assertEqual(len(files), 77)
        for p in files:
            raw = p.read_bytes()
            magic, version, total = struct.unpack_from("<4sII", raw, 0)
            self.assertEqual((magic, version, total), (b"glTF", 2, len(raw)), p.name)
            jlen, jtype = struct.unpack_from("<I4s", raw, 12)
            self.assertEqual(jtype, b"JSON", p.name)
            self.assertEqual(jlen % 4, 0, p.name)
            gltf = json.loads(raw[20:20 + jlen].decode("utf-8"))
            off = 20 + jlen
            blen, btype = struct.unpack_from("<I4s", raw, off)
            self.assertEqual(btype, b"BIN\x00", p.name)
            self.assertEqual(blen % 4, 0, p.name)
            self.assertEqual(off + 8 + blen, len(raw), p.name)
            # Раньше в 32 файлах KayKit/Vuena buffers[0].byteLength был меньше BIN-чанка,
            # и последний bufferView (inverseBindMatrices) выходил за границу буфера.
            self.assertEqual(gltf["buffers"][0]["byteLength"], blen, p.name)
            for bv in gltf["bufferViews"]:
                self.assertLessEqual(bv.get("byteOffset", 0) + bv["byteLength"], blen, p.name)
                self.assertEqual(bv.get("byteOffset", 0) % 4, 0, p.name)
            for acc in gltf["accessors"]:
                if "bufferView" in acc:
                    bv = gltf["bufferViews"][acc["bufferView"]]
                    need = acc.get("byteOffset", 0) + acc["count"] * pads[acc["componentType"]] * widths[acc["type"]]
                    self.assertLessEqual(need, bv["byteLength"], p.name)
            self.assertEqual(len(gltf.get("animations", [])), 1, p.name)
            self.assertEqual(set(gltf["animations"][0]), {"name", "channels", "samplers"}, p.name)

    def test_copies_of_packs_are_identical(self):
        import hashlib
        orig = Path(r"F:\Astra\anim-library\packs")
        if not orig.is_dir():
            self.skipTest("рядом нет исходной папки packs")
        def digest(root):
            return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*"))
                    if p.is_file() and "local" not in p.relative_to(root).parts}
        self.assertEqual(digest(orig), digest(_util.PLUGIN_DIR / "packs"))

    def test_spawn_and_greeting_categories(self):
        spawn = [c for c in self.lib.clips if c.category == "spawn"]
        self.assertEqual({c.title_en for c in spawn}, {"Spawn_Air", "Spawn_Ground"})
        greeting = [c for c in self.lib.clips if c.category == "greeting"]
        self.assertEqual(greeting[0].state, "as_lib_vu_wave")
        self.assertTrue(greeting[0].when["greeting"])


class BrokenCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_cat_")
        self.root = Path(self.tmp.name)
        self.packs = self.root / "packs"
        self.pack = self.packs / "demo"
        (self.pack / "idle").mkdir(parents=True)
        (self.pack / "idle" / "good.glb").write_bytes(_util.make_anim_glb([("Good_Anim", 1.5)]))
        (self.pack / "idle" / "bad.txt").write_text("not a clip", encoding="utf-8")
        self.paths = Paths(plugin_dir=self.root, pack_root=self.root / "packroot")

    def tearDown(self):
        self.tmp.cleanup()

    def write_catalog(self, clips, categories=None, schema=1, name="demo", raw=None):
        data = {
            "schema": schema,
            "pack": "demo",
            "name": "Демо-пакет",
            "author": "Тест",
            "license": "CC0-1.0",
            "source": "",
            "categories": categories if categories is not None else {"idle": {"title": "Стойки"}},
            "clips": clips,
        }
        text = raw if raw is not None else json.dumps(data, ensure_ascii=False)
        (self.pack / "catalog.json").write_text(text, encoding="utf-8")

    def good_clip(self, **over):
        clip = {
            "id": "good", "state": "as_lib_good", "title": "Хороший", "title_en": "Good_Anim",
            "file": "idle/good.glb", "category": "idle", "duration": 1.5, "loop": True,
            "when": {"on_bored": True, "bored_rate": 0.35, "time_of_day": "any"},
            "fade": 0.35, "license": "CC0-1.0", "author": "Тест", "source": "", "local_only": False,
        }
        if "id" in over and "state" not in over:
            clip["state"] = "as_lib_" + over["id"]  # состояние по умолчанию следует за id
        clip.update(over)
        return clip

    def test_good_clip_and_broken_entries_skipped(self):
        clips = [
            self.good_clip(),
            "строка вместо объекта",
            self.good_clip(id="BAD ID"),
            self.good_clip(id="missing_file", file="idle/nope.glb"),
            self.good_clip(id="traversal", file="../../secret.glb"),
            self.good_clip(id="wrong_ext", file="idle/bad.txt"),
            self.good_clip(id="dup_state", state="as_lib_good"),
            self.good_clip(id="no_file_field", file=""),
            self.good_clip(id="second", state="as_lib_second", file="idle/good.glb", when={"on_bored": True, "bored_rate": 99, "music": ["slow", "nope"], "unknown_key": 1}),
        ]
        self.write_catalog(clips)
        lib = catalogs.load_library(self.paths)
        ids = [c.id for c in lib.clips]
        self.assertEqual(ids, ["good", "second"])
        joined = "\n".join(lib.warnings)
        for needle in ("пропущен клип", "некорректный id", "файл не найден", "недопустимый путь", "неподдерживаемое расширение", "уже занято"):
            self.assertIn(needle, joined)
        second = lib.by_uid["demo:second"]
        self.assertEqual(second.when["bored_rate"], 1.0)  # ограничено
        self.assertEqual(second.when["music"], ["slow"])
        self.assertTrue(any("unknown_key" in w for w in lib.warnings))
        self.assertEqual(second.anim, "Good_Anim")
        self.assertEqual(second.state, "as_lib_second")

    def test_invalid_json_and_wrong_schema_are_skipped(self):
        self.write_catalog([], raw="{не json")
        lib = catalogs.load_library(self.paths)
        self.assertEqual(lib.clips, [])
        self.assertTrue(any("catalog.json не читается" in w for w in lib.warnings))
        self.write_catalog([self.good_clip()], schema=2)
        lib = catalogs.load_library(self.paths)
        self.assertEqual(lib.clips, [])
        self.assertTrue(any("схема каталога" in w for w in lib.warnings))

    def test_state_autofix_when_missing(self):
        clip = self.good_clip()
        del clip["state"]
        self.write_catalog([clip])
        lib = catalogs.load_library(self.paths)
        self.assertEqual(lib.clips[0].state, "as_lib_good")

    def test_glb_without_animations_is_skipped(self):
        (self.pack / "idle" / "empty.glb").write_bytes(_util.make_glb({"asset": {"version": "2.0"}}))
        self.write_catalog([self.good_clip(), self.good_clip(id="empty", state="as_lib_empty", file="idle/empty.glb")])
        lib = catalogs.load_library(self.paths)
        self.assertEqual([c.id for c in lib.clips], ["good"])
        self.assertTrue(any("нет анимаций" in w for w in lib.warnings))

    def test_new_category_without_catalog_entry(self):
        (self.pack / "boxing").mkdir()
        (self.pack / "boxing" / "fight.glb").write_bytes(_util.make_anim_glb([("Fight", 0.8)]))
        (self.pack / "boxing" / "title.txt").write_text("Бокс\nвторая строка\n", encoding="utf-8")
        (self.pack / "dance2").mkdir()
        (self.pack / "dance2" / "move.glb").write_bytes(_util.make_anim_glb([("Move", 1.0)]))
        self.write_catalog([
            self.good_clip(),
            self.good_clip(id="fight", state="as_lib_fight", file="boxing/fight.glb", category="boxing"),
            self.good_clip(id="move", state="as_lib_move", file="dance2/move.glb", category="dance2"),
        ])
        lib = catalogs.load_library(self.paths)
        cats = {c["id"]: c["title"] for c in lib.categories}
        self.assertEqual(cats["boxing"], "Бокс")        # из папки (title.txt)
        self.assertEqual(cats["dance2"], "dance2")      # имени папки достаточно
        self.assertEqual(cats["idle"], "Стойки")        # из catalog.json
        # известные категории идут раньше новых
        ids = [c["id"] for c in lib.categories]
        self.assertLess(ids.index("idle"), ids.index("boxing"))
        self.assertEqual(lib.by_uid["demo:fight"].category_title, "Бокс")

    def test_category_json_in_folder_and_cross_pack_title(self):
        (self.pack / "yoga").mkdir()
        (self.pack / "yoga" / "pose.glb").write_bytes(_util.make_anim_glb([("Pose", 2.0)]))
        (self.pack / "yoga" / "category.json").write_text('{"title": "Йога"}', encoding="utf-8")
        self.write_catalog([self.good_clip(id="pose", state="as_lib_pose", file="yoga/pose.glb", category="yoga", when=None)])
        lib = catalogs.load_library(self.paths)
        self.assertEqual({c["id"]: c["title"] for c in lib.categories}["yoga"], "Йога")
        self.assertEqual(lib.clips[0].when, __import__("animlib.bindings", fromlist=["default_when"]).default_when())

    def test_local_pack_forces_local_only(self):
        local = self.packs / "local" / "my-pack"
        (local / "idle").mkdir(parents=True)
        (local / "idle" / "mine.glb").write_bytes(_util.make_anim_glb([("Mine", 1.0)]))
        catalog = {
            "schema": 1, "pack": "my-pack", "name": "Мои анимации", "author": "Пользователь",
            "license": "local_only", "source": "", "categories": {"idle": {"title": "Стойки"}},
            "clips": [self.good_clip(id="local_mine", state="as_lib_local_mine", file="idle/mine.glb", category="idle", local_only=False, anim="Mine")],
        }
        (local / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        lib = catalogs.load_library(self.paths)
        clip = lib.by_uid["my-pack:local_mine"]
        self.assertTrue(clip.local_only)
        self.assertEqual(clip.state, "as_lib_local_mine")
        self.assertEqual(clip.pack, "my-pack")

    def test_missing_packs_dir_reports_error_not_crash(self):
        paths = Paths(plugin_dir=self.root / "empty", pack_root=self.root / "packroot")
        lib = catalogs.load_library(paths)
        self.assertEqual(lib.clips, [])
        self.assertTrue(lib.errors)
        self.assertTrue(any("Папка пакетов не найдена" in w for w in lib.warnings))


class GlbInspectTests(unittest.TestCase):
    def test_multi_animation_durations(self):
        tmp = tempfile.TemporaryDirectory(prefix="anlib_glb_")
        try:
            path = Path(tmp.name) / "multi.glb"
            path.write_bytes(_util.make_anim_glb([("Idle", 1.25), ("Wave", 0.5)]))
            info = catalogs.inspect_glb_animations(path)
            self.assertTrue(info["ok"], info)
            self.assertEqual(info["animations"], [
                {"index": 0, "name": "Idle", "duration": 1.25},
                {"index": 1, "name": "Wave", "duration": 0.5},
            ])
        finally:
            tmp.cleanup()

    def test_not_glb(self):
        tmp = tempfile.TemporaryDirectory(prefix="anlib_glb_")
        try:
            path = Path(tmp.name) / "broken.glb"
            path.write_bytes(b"not a glb at all")
            info = catalogs.inspect_glb_animations(path)
            self.assertFalse(info["ok"])
            self.assertIn("glTF", info["error"])
            path.write_bytes(b"")
            info = catalogs.inspect_glb_animations(path)
            self.assertFalse(info["ok"])
        finally:
            tmp.cleanup()

    def test_unnamed_animations_get_names(self):
        gltf = {"asset": {"version": "2.0"}, "animations": [{"channels": [], "samplers": []}]}
        self.assertEqual(catalogs.gltf_animations(gltf), [{"index": 0, "name": "animation_0", "duration": None}])

    def test_slugify(self):
        self.assertEqual(catalogs.slugify("Мои анимации"), "moi_animatsii")
        self.assertEqual(catalogs.slugify("Dance Loop!"), "dance_loop")
        self.assertEqual(catalogs.slugify("!!!", fallback="clip"), "clip")
        self.assertLessEqual(len(catalogs.slugify("a" * 100, max_len=20)), 20)


if __name__ == "__main__":
    unittest.main()
