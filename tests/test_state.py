"""Тесты хранилищ state.json и profiles.json."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from animlib import state  # noqa: E402


class StateStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_state_")
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_enabled_toggle_and_persistence(self):
        store = state.StateStore(self.file)
        self.assertEqual(store.enabled(), [])
        self.assertTrue(store.set_enabled("a:one", True))
        self.assertTrue(store.set_enabled("b:two", True))
        self.assertTrue(store.is_enabled("a:one"))
        self.assertFalse(store.set_enabled("a:one", False))
        self.assertEqual(store.enabled(), ["b:two"])
        again = state.StateStore(self.file)
        self.assertEqual(again.enabled(), ["b:two"])
        data = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertEqual(data["enabled"], ["b:two"])

    def test_duplicate_enabled_cleaned_on_load(self):
        self.file.write_text(json.dumps({"version": 1, "enabled": ["a", "a", 5, "", "b"]}), encoding="utf-8")
        store = state.StateStore(self.file)
        self.assertEqual(store.enabled(), ["a", "b"])

    def test_override_set_and_clear(self):
        store = state.StateStore(self.file)
        store.set_override("a:one", when={"on_bored": True, "bored_rate": 9, "music": ["slow"]}, fade=7)
        override = store.overrides()["a:one"]
        self.assertTrue(override["when"]["on_bored"])
        self.assertEqual(override["when"]["bored_rate"], 1.0)
        self.assertEqual(override["when"]["music"], ["slow"])
        self.assertEqual(override["fade"], 2.0)
        store.set_override("a:one", fade=0.5)
        self.assertEqual(store.overrides()["a:one"]["fade"], 0.5)
        self.assertTrue(store.overrides()["a:one"]["when"]["on_bored"])  # when сохранился
        store.clear_override("a:one")
        self.assertEqual(store.overrides(), {})

    def test_corrupt_file_moves_aside_and_defaults(self):
        self.file.write_text("{битый json", encoding="utf-8")
        store = state.StateStore(self.file)
        self.assertEqual(store.enabled(), [])
        corrupt = list(self.dir.glob("state.json.corrupt-*"))
        self.assertEqual(len(corrupt), 1)
        # Дальше файл перезаписывается корректно.
        store.set_enabled("x", True)
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8"))["enabled"], ["x"])


class ProfileStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_prof_")
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "profiles.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults_and_update_clamped(self):
        store = state.ProfileStore(self.file)
        profile = store.get("model-a")
        self.assertEqual(profile["weight"], 0.6)
        self.assertEqual(profile["timeout"], 4.0)
        self.assertEqual(profile["verdicts"], {})
        self.assertEqual(profile["morph_map"], {})
        updated = store.update("model-a", weight=0.99, timeout=500, verdicts={"u": "fit"}, morph_map={"happy": "Joy", "bad": "x"})
        self.assertEqual(updated["weight"], 0.8)
        self.assertEqual(updated["timeout"], 30.0)
        self.assertEqual(updated["verdicts"], {"u": "fit"})
        self.assertEqual(updated["morph_map"], {"happy": "Joy"})
        self.assertTrue(store.has("model-a"))
        self.assertFalse(store.has("model-b"))
        again = state.ProfileStore(self.file).get("model-a")
        self.assertEqual(again["weight"], 0.8)

    def test_corrupt_profiles_recovered(self):
        self.file.write_text("[]", encoding="utf-8")
        store = state.ProfileStore(self.file)
        self.assertEqual(store.models(), {})
        self.assertEqual(store.get("m")["weight"], 0.6)


if __name__ == "__main__":
    unittest.main()
