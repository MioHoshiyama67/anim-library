"""Тесты импорта своих файлов и экспорта/импорта подборки."""

from __future__ import annotations

import base64
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _util  # noqa: E402
from animlib import bindings as bnd  # noqa: E402
from animlib import catalogs, importer, selection  # noqa: E402
from animlib.paths import Paths  # noqa: E402
from animlib.state import StateStore  # noqa: E402


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_up_")
        self.root = Path(self.tmp.name)
        self.plugin_dir = _util.make_plugin_dir(self.root, copy_packs=False)
        self.paths = Paths(plugin_dir=self.plugin_dir, pack_root=self.root / "packroot")
        self.uploads = importer.UploadManager(self.paths)

    def tearDown(self):
        self.tmp.cleanup()

    def upload(self, name, data, *, patch_chunk=None):
        begin = self.uploads.begin(name, len(data))
        self.assertTrue(begin["ok"], begin)
        upload_id = begin["upload_id"]
        size = patch_chunk or begin["chunk_size"]
        for index in range(0, len(data), size):
            part = data[index:index + size]
            res = self.uploads.chunk(upload_id, index // size, base64.b64encode(part).decode("ascii"))
            self.assertTrue(res["ok"], res)
        return self.uploads.finish(upload_id)

    def test_multi_animation_glb_upload_and_list(self):
        data = _util.make_anim_glb([("Idle", 1.2), ("Wave", 0.5), ("Dance", 2.0)])
        result = self.upload("My Pack.glb", data)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "glb")
        self.assertEqual([c["name"] for c in result["clips"]], ["Idle", "Wave", "Dance"])
        self.assertEqual([c["index"] for c in result["clips"]], [0, 1, 2])
        self.assertEqual(result["clips"][2]["duration"], 2.0)

    def test_chunked_upload_with_small_chunks(self):
        data = _util.make_anim_glb([("Idle", 1.0)]) + b"\x00" * 300
        with mock.patch.object(importer, "CHUNK_SIZE", 64):
            result = self.upload("chunky.glb", data)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["size"], len(data))
        stored = Path(result["path"]).read_bytes()
        self.assertEqual(stored, data)

    def test_vrma_without_animation_list_is_single_clip(self):
        data = _util.make_glb(_util.gltf_with_animations([]))
        result = self.upload("move.vrma", data)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "vrma")
        self.assertEqual(len(result["clips"]), 1)
        self.assertEqual(result["clips"][0]["name"], "move")

    def test_fbx_single_clip(self):
        payload = b"Kaydara FBX Binary  \x00" + b"\x00" * 16 + b"AnimationStack" + b"\x00" * 8 + b"AnimationCurve" + b"\x00" * 32
        result = self.upload("Mixamo Walk.fbx", payload)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "fbx")
        self.assertEqual(result["clips"][0]["name"], "Mixamo Walk")
        self.assertEqual(result["clips"][0]["index"], None)
        # FBX без анимационных дорожек (статическая модель) отклоняется с понятной причиной
        static = self.upload("static.fbx", b"Kaydara FBX Binary  \x00" + b"\x00" * 64)
        self.assertFalse(static["ok"])
        self.assertIn("нет анимации", static["error"])

    def test_rejections(self):
        self.assertFalse(self.uploads.begin("virus.exe", 10)["ok"])
        self.assertFalse(self.uploads.begin("huge.glb", importer.MAX_UPLOAD_BYTES + 1)["ok"])
        self.assertFalse(self.uploads.begin("empty.glb", 0)["ok"])
        begin = self.uploads.begin("broken.glb", 100)
        upload_id = begin["upload_id"]
        self.assertTrue(self.uploads.chunk(upload_id, 0, base64.b64encode(b"x" * 20).decode())["ok"])  # кусок короче — можно
        self.assertIn("не полностью", self.uploads.finish(upload_id)["error"])  # но файл целиком не пришёл
        self.assertFalse(self.uploads.chunk("0" * 32, 0, "AAAA")["ok"])
        self.assertFalse(self.uploads.chunk("../evil", 0, "AAAA")["ok"])
        self.assertTrue(self.uploads.cancel(upload_id)["ok"])

    def test_glb_without_animations_rejected(self):
        data = _util.make_glb({"asset": {"version": "2.0"}})
        result = self.upload("empty.glb", data)
        self.assertFalse(result["ok"])
        self.assertIn("ни одной анимации", result["error"])
        self.assertEqual(len(result["upload_id"]), 32)  # идентификатор возвращается и при ошибке

    def test_not_glb_rejected(self):
        result = self.upload("fake.glb", b"just text, not glb")
        self.assertFalse(result["ok"])
        self.assertIn("GLB", result["error"])

    def test_cleanup_removes_old_uploads(self):
        begin = self.uploads.begin("old.glb", 10)
        folder = self.paths.uploads_dir / begin["upload_id"]
        self.assertTrue(folder.exists())
        removed = self.uploads.cleanup(older_than=0, now=10**12)
        self.assertEqual(removed, 1)
        self.assertFalse(folder.exists())


class CommitImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_commit_")
        self.root = Path(self.tmp.name)
        self.paths = _util.make_paths(self.root)
        self.lib = catalogs.load_library(self.paths)
        self.uploads = importer.UploadManager(self.paths)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, name, animations):
        data = _util.make_anim_glb(animations)
        begin = self.uploads.begin(name, len(data))
        self.uploads.chunk(begin["upload_id"], 0, base64.b64encode(data).decode("ascii"))
        result = self.uploads.finish(begin["upload_id"])
        self.assertTrue(result["ok"], result)
        return result

    def test_commit_creates_local_pack_and_library_sees_it(self):
        upload = self.put("hero.glb", [("Idle", 1.0), ("Dance", 2.0), ("Swing", 1.5)])
        uid = upload["upload_id"]
        items = [
            {"upload_id": uid, "index": 0, "title": "Моя стойка"},
            {"upload_id": uid, "index": 1, "title": "Мой танец"},
            # индекс 2 не выбран
        ]
        result = importer.commit_import(self.paths, self.lib, self.uploads, "что угодно", items)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["pack_id"], "moi_animatsii")
        self.assertEqual(result["pack_name"], "Мои анимации")
        pack_dir = self.paths.local_packs_dir / "moi_animatsii"
        self.assertTrue((pack_dir / "catalog.json").is_file())
        self.assertTrue(str(pack_dir).startswith(str(self.paths.local_packs_dir)))
        catalog = json.loads((pack_dir / "catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(catalog["schema"], 1)
        self.assertEqual(catalog["name"], "Мои анимации")
        self.assertEqual(len(catalog["clips"]), 2)
        self.assertEqual(catalog["categories"]["my_animations"], {"title": "Мои анимации"})
        for clip in catalog["clips"]:
            self.assertTrue(clip["local_only"])
            self.assertEqual(clip["license"], "local_only")
            self.assertEqual(clip["category"], "my_animations")
            self.assertTrue((pack_dir / clip["file"]).is_file())
            self.assertTrue(clip["state"].startswith("as_lib_local_"))
        dance = [c for c in catalog["clips"] if c["title"] == "Мой танец"][0]
        self.assertEqual(dance["anim"], "Dance")
        self.assertEqual(dance["when"]["music"], [])
        self.assertFalse(dance["when"]["on_bored"])
        self.assertFalse(dance["loop"])
        idle = [c for c in catalog["clips"] if c["title"] == "Моя стойка"][0]
        self.assertFalse(idle["when"]["on_bored"])
        self.assertFalse(idle["loop"])
        self.assertEqual(idle["duration"], 1.0)
        # загрузка убрана после импорта
        self.assertFalse((self.paths.uploads_dir / uid).exists())

        lib2 = catalogs.load_library(self.paths)
        self.assertEqual(len(lib2.clips), 79)
        fresh = lib2.by_uid[f"{result['pack_id']}:{dance['id']}"]
        self.assertTrue(fresh.local_only)
        self.assertEqual(fresh.category_title, "Мои анимации")
        self.assertEqual(fresh.pack_title, "Мои анимации")
        self.assertEqual(fresh.anim, "Dance")
        self.assertIn("my_animations", [c["id"] for c in lib2.categories])
        self.assertEqual(lib2.warnings, [])

    def test_second_import_same_pack_name_appends(self):
        up1 = self.put("a.glb", [("Idle", 1.0)])
        r1 = importer.commit_import(self.paths, self.lib, self.uploads, "Pack", [{"upload_id": up1["upload_id"], "index": 0, "title": "A"}])
        self.assertTrue(r1["ok"])
        up2 = self.put("a.glb", [("Idle", 1.0)])
        r2 = importer.commit_import(self.paths, self.lib, self.uploads, "Pack", [{"upload_id": up2["upload_id"], "index": 0, "title": "B"}])
        self.assertTrue(r2["ok"])
        self.assertEqual(r1["pack_id"], "moi_animatsii")
        self.assertEqual(r2["pack_id"], "moi_animatsii")
        catalog = json.loads((self.paths.local_packs_dir / "moi_animatsii" / "catalog.json").read_text(encoding="utf-8"))
        self.assertEqual([c["title"] for c in catalog["clips"]], ["A", "B"])
        self.assertNotEqual(catalog["clips"][0]["id"], catalog["clips"][1]["id"])

    def test_commit_without_selection_or_bad_upload(self):
        self.assertFalse(importer.commit_import(self.paths, self.lib, self.uploads, "X", [])["ok"])
        result = importer.commit_import(self.paths, self.lib, self.uploads, "X", [{"upload_id": "0" * 32, "index": 0}])
        self.assertFalse(result["ok"])
        self.assertIn("Ни один клип не импортирован", result["error"])
        self.assertFalse((self.paths.local_packs_dir / "moi_animatsii").exists())

    def test_commit_does_not_touch_enabled_state_or_set(self):
        state_file = self.paths.state_file
        up = self.put("x.glb", [("Idle", 1.0)])
        importer.commit_import(self.paths, self.lib, self.uploads, "Pack", [{"upload_id": up["upload_id"], "index": 0, "title": "X"}])
        self.assertFalse(state_file.exists())


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_sel_")
        self.root = Path(self.tmp.name)
        self.paths = _util.make_paths(self.root)
        self.lib = catalogs.load_library(self.paths)
        self.store = StateStore(self.paths.state_file)

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_contains_enabled_with_bindings(self):
        when, _ = bnd.normalize_when({"music": ["slow"], "time_of_day": ["evening"]})
        self.store.set_enabled("quaternius-ual:ual_dance_loop", True)
        self.store.set_override("quaternius-ual:ual_dance_loop", when=when, fade=0.5)
        data = selection.export_selection(self.lib, self.store.enabled(), self.store.overrides())
        self.assertEqual(data["kind"], "anim-library-selection")
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["count"], 1)
        item = data["items"][0]
        self.assertEqual(item["state"], "as_lib_ual_dance_loop")
        self.assertEqual(item["when"]["music"], ["slow"])
        self.assertEqual(item["when"]["time_of_day"], ["evening"])
        self.assertEqual(item["fade"], 0.5)

    def test_import_replaces_selection_and_restores_overrides(self):
        when, _ = bnd.normalize_when({"on_bored": True, "bored_rate": 0.25, "time_of_day": ["day"]})
        payload = {
            "schema": 1, "kind": "anim-library-selection",
            "items": [
                {"uid": "vuena-blocky:vu_idle", "fade": 0.6, "when": when},
                {"state": "as_lib_kay_walking_a"},
                {"state": "as_lib_нет_такого", "title": "Пропавший"},
            ],
        }
        self.store.set_enabled("quaternius-ual:ual_dance_loop", True)  # было включено до импорта
        result = selection.import_selection(payload, self.lib, self.store, replace=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(sorted(self.store.enabled()), ["kaykit-adventurers:kay_walking_a", "vuena-blocky:vu_idle"])
        self.assertEqual(result["missing"], ["as_lib_нет_такого"])
        self.assertEqual(result["removed"], ["quaternius-ual:ual_dance_loop"])
        self.assertEqual(self.store.overrides()["vuena-blocky:vu_idle"]["fade"], 0.6)
        self.assertEqual(self.store.overrides()["vuena-blocky:vu_idle"]["when"]["bored_rate"], 0.25)
        # у второго клипа привязки совпали с каталогом — override не нужен
        self.assertNotIn("kaykit-adventurers:kay_walking_a", self.store.overrides())

    def test_import_add_mode_keeps_existing(self):
        self.store.set_enabled("quaternius-ual:ual_dance_loop", True)
        result = selection.import_selection('{"items":[{"uid":"vuena-blocky:vu_idle"}]}', self.lib, self.store, replace=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(self.store.enabled()), 2)

    def test_bad_payloads(self):
        self.assertFalse(selection.import_selection("не json", self.lib, self.store)["ok"])
        self.assertFalse(selection.import_selection("{}", self.lib, self.store)["ok"])
        self.assertFalse(selection.import_selection({"kind": "другое", "items": []}, self.lib, self.store)["ok"])
        self.assertFalse(selection.import_selection({"items": [1, 2]}, self.lib, self.store)["ok"])


if __name__ == "__main__":
    unittest.main()
