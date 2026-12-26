"""Тесты блока между маркерами, резервной копии (.bak) и атомарной записи."""

from __future__ import annotations

import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from animlib import setfile  # noqa: E402

BODY_A = '[[clips]]\nname = "as_lib_a"\nfile = "clips/anim-library/a.glb"\n\n[states.as_lib_a]\nclip = "as_lib_a"'
BODY_B = '[[clips]]\nname = "as_lib_b"\nfile = "clips/anim-library/b.glb"\n\n[states.as_lib_b]\nclip = "as_lib_b"'


class MarkerBlockTests(unittest.TestCase):
    def test_insert_and_remove_restores_variants_byte_for_byte(self):
        variants = [
            "abc\n",                       # обычный файл с переводом строки в конце
            "abc",                         # без перевода строки в конце
            "abc\n\n",                     # с пустой строкой в конце
            "a\r\nb\r\n",                  # CRLF
            "a\r\nb",                      # CRLF без перевода в конце
            "\n",                          # только перевод строки
            "x = 1\n# коммент\n[states.idle]\nmerge = \"extend\"\n",
            "первая строка\nвторая\n",
        ]
        for base in variants:
            with self.subTest(base=base):
                inserted = setfile.insert_block(base, BODY_A)
                self.assertTrue(setfile.has_block(inserted))
                self.assertTrue(inserted.startswith(base))  # чужие байты не тронуты
                self.assertIn(setfile.BEGIN_MARK, inserted)
                self.assertIn(setfile.END_MARK, inserted)
                self.assertEqual(setfile.remove_blocks(inserted), base)

    def test_empty_base(self):
        inserted = setfile.insert_block("", BODY_A)
        self.assertTrue(inserted.startswith(setfile.BEGIN_MARK + "\n"))
        self.assertEqual(setfile.remove_blocks(inserted), "")

    def test_insert_replaces_old_block_only(self):
        base = "head = 1\n[animpack]\nkind = \"vrm\"\n"
        first = setfile.insert_block(base, BODY_A)
        second = setfile.insert_block(first, BODY_B)
        self.assertEqual(second.count(setfile.BEGIN_MARK), 1)
        self.assertEqual(second.count(setfile.END_MARK), 1)
        self.assertIn("as_lib_b", second)
        self.assertNotIn("as_lib_a", second)
        self.assertTrue(second.startswith(base))
        self.assertEqual(setfile.remove_blocks(second), base)

    def test_remove_without_block_is_noop(self):
        text = "plain text\n[states.idle]\n"
        self.assertEqual(setfile.remove_blocks(text), text)
        self.assertIsNone(setfile.block_body(text))

    def test_block_body_roundtrip(self):
        inserted = setfile.insert_block("base\n", BODY_A)
        self.assertEqual(setfile.block_body(inserted), BODY_A)

    def test_unclosed_block_is_removed_to_end(self):
        broken = "base\n\n# anim-library: begin\n[states.as_lib_x]\nclip = 'x'\n"
        self.assertEqual(setfile.remove_blocks(broken), "base\n")

    def test_inserted_block_is_valid_toml(self):
        base = "[animpack]\nkind = \"vrm\"\n[states.idle]\nmerge = \"extend\"\n[[states.idle.variants]]\nclip = \"x\"\n"
        inserted = setfile.insert_block(base, BODY_A)
        data = tomllib.loads(inserted)
        self.assertIn("as_lib_a", data["states"])
        self.assertEqual(len(data["states"]["idle"]["variants"]), 1)

    def test_markers_inside_other_text_are_not_confused(self):
        base = '# о плагине: # anim-library: begin — это не маркер\nx = 1\n'
        inserted = setfile.insert_block(base, BODY_A)
        self.assertEqual(inserted.count(setfile.BEGIN_MARK + "\n"), 1)
        self.assertEqual(setfile.remove_blocks(inserted), base)


class AtomicWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_setfile_")
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "animpack.toml"
        self.path.write_bytes(b"original = 1\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_creates_backup_and_no_temp_files(self):
        changed = setfile.atomic_write_text(self.path, "changed = 2\n", backup=True)
        self.assertTrue(changed)
        self.assertEqual(self.path.read_bytes(), b"changed = 2\n")
        bak = setfile.backup_path(self.path)
        self.assertEqual(bak.name, "animpack.toml.bak")
        self.assertEqual(bak.read_bytes(), b"original = 1\n")
        leftovers = [p.name for p in self.dir.iterdir() if p.name not in ("animpack.toml", "animpack.toml.bak")]
        self.assertEqual(leftovers, [])

    def test_same_content_is_not_rewritten_and_no_backup(self):
        before = self.path.stat().st_mtime_ns
        changed = setfile.atomic_write_text(self.path, "original = 1\n", backup=True)
        self.assertFalse(changed)
        self.assertFalse(setfile.backup_path(self.path).exists())
        self.assertEqual(self.path.stat().st_mtime_ns, before)

    def test_backup_holds_previous_version_before_each_write(self):
        setfile.atomic_write_text(self.path, "v2\n", backup=True)
        setfile.atomic_write_text(self.path, "v3\n", backup=True)
        self.assertEqual(self.path.read_bytes(), b"v3\n")
        self.assertEqual(setfile.backup_path(self.path).read_bytes(), b"v2\n")

    def test_bom_and_crlf_survive(self):
        path = self.dir / "bom.toml"
        raw = b"\xef\xbb\xbfa = 1\r\nb = 2\r\n"
        path.write_bytes(raw)
        text, bom = setfile.read_text_exact(path)
        self.assertTrue(bom)
        self.assertEqual(text, "a = 1\r\nb = 2\r\n")
        inserted = setfile.insert_block(text, BODY_A)
        self.assertTrue(setfile.atomic_write_text(path, inserted, bom=bom, backup=True))
        written = path.read_bytes()
        self.assertTrue(written.startswith(b"\xef\xbb\xbf"))
        text2, bom2 = setfile.read_text_exact(path)
        self.assertTrue(bom2)
        self.assertEqual(setfile.remove_blocks(text2), text)
        self.assertEqual(setfile.backup_path(path).read_bytes(), raw)

    def test_invalid_utf8_raises_setfile_error(self):
        bad = self.dir / "bad.toml"
        bad.write_bytes(b"\xff\xfe\x00bad")
        with self.assertRaises(setfile.SetFileError):
            setfile.read_text_exact(bad)

    def test_temp_file_cleaned_on_replace_failure(self):
        # Запись в путь-папку невозможна: os.replace поверх каталога падает, временный файл убирается.
        target = self.dir / "folder"
        target.mkdir()
        with self.assertRaises(Exception):
            setfile.atomic_write_text(target, "x", backup=False)
        leftovers = [p.name for p in self.dir.iterdir() if p.name not in ("folder", "animpack.toml")]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
