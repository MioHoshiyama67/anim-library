"""Тесты записи в набор персонажа: блок, .bak, атомарность, переприменение, откат."""

from __future__ import annotations

import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _util  # noqa: E402
import asyncio  # noqa: E402
import threading  # noqa: E402

from animlib import bindings as bnd  # noqa: E402
from animlib import catalogs, setfile  # noqa: E402
from animlib.setmanager import SetManager, clip_problem, parse_manifest_loaded  # noqa: E402


def specs_from(lib, uids, overrides=None):
    overrides = overrides or {}
    specs = []
    for uid in uids:
        c = lib.by_uid[uid]
        override = overrides.get(uid) or {}
        specs.append({
            "uid": c.uid, "state": c.state, "title": c.title, "pack_title": c.pack_title,
            "ext": Path(c.file).suffix, "source_path": c.abs_path, "anim": c.anim,
            "loop": c.loop, "fade": override.get("fade", c.fade),
            "when": override.get("when", c.when),
        })
    return specs


DANCE = "quaternius-ual:ual_dance_loop"
IDLE = "quaternius-ual:ual_idle_loop"
WAVE = "vuena-blocky:vu_wave"


class SetManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_set_")
        self.root = Path(self.tmp.name)
        self.paths = _util.make_paths(self.root)
        self.lib = catalogs.load_library(self.paths)
        self.sm = SetManager(self.paths)
        self.set_path = self.paths.animpacks_dir / "anim-studio-plus" / "animpack.toml"
        self.base = self.set_path.read_bytes()
        self.clips_dir = self.set_path.parent / "clips" / "anim-library"

    def tearDown(self):
        self.tmp.cleanup()

    def read(self):
        return self.set_path.read_bytes()

    def load_toml(self, data: bytes | None = None):
        return tomllib.loads((data if data is not None else self.read()).decode("utf-8"))

    # ── основное ──
    def test_target_resolution(self):
        target = self.sm.resolve_target()
        self.assertEqual(target["kind"], "anim-studio-plus")
        self.assertTrue(target["attached"])
        self.assertEqual(target["character_id"], "sameko")
        self.assertEqual(target["path"], str(self.set_path))

    def test_apply_creates_block_preserves_base_and_backup(self):
        result = self.sm.apply(specs_from(self.lib, [DANCE, IDLE]))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])
        data = self.read()
        self.assertTrue(data.startswith(self.base))              # чужие байты не изменены
        self.assertEqual(setfile.remove_blocks(data.decode("utf-8")).encode("utf-8"), self.base)
        parsed = self.load_toml()
        self.assertIn("as_lib_ual_dance_loop", parsed["states"])
        self.assertIn("as_lib_ual_idle_loop", parsed["states"])
        self.assertEqual(parsed["states"]["as_lib_ual_dance_loop"]["fade"], 0.35)
        self.assertTrue(parsed["states"]["as_lib_ual_dance_loop"]["loop"])
        # Блок библиотеки содержит только клипы и состояния as_lib_*;
        # варианты idle/dance_* и reroll_secs собирает «Anim Studio Плюс» из studio.json.
        self.assertEqual(parsed["states"]["idle"]["variants"], [{"clip": "as_demo_dance", "weight": 0.15}])
        self.assertNotIn("dance_slow", parsed["states"])
        self.assertNotIn("dance_mid", parsed["states"])
        names = [c["name"] for c in parsed["clips"]]
        dance_row = [c for c in parsed["clips"] if c["name"] == "as_lib_ual_dance_loop"][0]
        self.assertEqual(dance_row["source"], "Dance_Loop")
        self.assertTrue(dance_row["loop"])
        self.assertEqual(names[-2:], ["as_lib_ual_dance_loop", "as_lib_ual_idle_loop"])
        # .bak — содержимое до записи
        self.assertEqual(setfile.backup_path(self.set_path).read_bytes(), self.base)
        # клипы скопированы в clips/anim-library/ набора
        self.assertEqual(sorted(p.name for p in self.clips_dir.iterdir()), ["ual_dance_loop.glb", "ual_idle_loop.glb"])
        # временных файлов не осталось
        leftovers = [p.name for p in self.set_path.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_apply_is_idempotent(self):
        specs = specs_from(self.lib, [DANCE])
        self.assertTrue(self.sm.apply(specs)["changed"])
        mtime = self.set_path.stat().st_mtime_ns
        bak = setfile.backup_path(self.set_path).read_bytes()
        second = self.sm.apply(specs)
        self.assertTrue(second["ok"])
        self.assertFalse(second["changed"])
        self.assertEqual(self.set_path.stat().st_mtime_ns, mtime)
        self.assertEqual(setfile.backup_path(self.set_path).read_bytes(), bak)

    def test_uncheck_removes_only_own_state(self):
        self.sm.apply(specs_from(self.lib, [DANCE, IDLE]))
        with_both = self.load_toml()
        result = self.sm.apply(specs_from(self.lib, [IDLE]))
        self.assertTrue(result["ok"])
        data = self.read()
        self.assertTrue(data.startswith(self.base))
        self.assertEqual(setfile.remove_blocks(data.decode("utf-8")).encode("utf-8"), self.base)
        parsed = self.load_toml()
        self.assertIn("as_lib_ual_idle_loop", parsed["states"])
        self.assertNotIn("as_lib_ual_dance_loop", parsed["states"])
        # Музыкальных вариантов от удалённого клипа не осталось, чужие варианты idle на месте.
        self.assertNotIn("dance_slow", parsed["states"])
        self.assertEqual(parsed["states"]["idle"]["variants"][0], {"clip": "as_demo_dance", "weight": 0.15})
        # Файлы клипов из clips/anim-library/ не удаляются при снятии галочки: движок читает
        # клип лениво, когда состояние начинает играть; папку убирает только restore().
        names = sorted(p.name for p in self.clips_dir.iterdir())
        self.assertEqual(names, ["ual_dance_loop.glb", "ual_idle_loop.glb"])
        self.assertIn("as_lib_ual_dance_loop", with_both["states"])

    def test_uncheck_last_restores_original_bytes(self):
        self.sm.apply(specs_from(self.lib, [IDLE]))
        result = self.sm.apply([])
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertEqual(self.read(), self.base)
        # Файл клипа ещё лежит в наборе (движок мог читать его лениво) — его убирает restore().
        self.assertTrue((self.clips_dir / "ual_idle_loop.glb").is_file())
        restored = self.sm.restore()
        self.assertTrue(restored["ok"])
        self.assertFalse(self.clips_dir.exists())
        self.assertEqual(self.read(), self.base)

    def test_anim_studio_apply_then_sync_reapplies(self):
        self.sm.apply(specs_from(self.lib, [DANCE]))
        # «Применить» в Anim Studio переписывает набор целиком из studio.json.
        new_base = _util.STUDIO_PACK_SAMPLE.replace("[states.idle]\n", "[[clips]]\nname = \"as_new\"\nfile = \"clips/new.vrma\"\n\n[states.idle]\n")
        self.set_path.write_bytes(new_base.encode("utf-8"))
        self.assertFalse(setfile.has_block(new_base))
        result = self.sm.sync(specs_from(self.lib, [DANCE]))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["reapplied"])
        data = self.read()
        self.assertTrue(data.startswith(new_base.encode("utf-8")))
        parsed = self.load_toml()
        self.assertIn("as_lib_ual_dance_loop", parsed["states"])
        self.assertIn("as_new", [c["name"] for c in parsed["clips"]])
        again = self.sm.sync(specs_from(self.lib, [DANCE]))
        self.assertFalse(again["reapplied"])

    def test_target_switch_moves_block(self):
        # Второй персонаж с отдельным дополнением anim-studio-plus-miku.
        miku_addon = self.paths.animpacks_dir / "anim-studio-plus-miku"
        miku_addon.mkdir(parents=True)
        miku_base = _util.STUDIO_PACK_SAMPLE.replace("Anim Studio", "Anim Studio (miku)")
        (miku_addon / "animpack.toml").write_text(miku_base, encoding="utf-8")
        miku_char = self.paths.characters_dir / "miku"
        miku_char.mkdir(parents=True, exist_ok=True)
        (miku_char / "character.toml").write_text(
            '[character]\nkind = "vrm"\nname = "Miku"\nmodel = "model.vrm"\nanimpack = "sameko-anims"\naddons = ["anim-studio-plus-miku"]\n',
            encoding="utf-8",
        )
        specs = specs_from(self.lib, [WAVE])
        self.sm.apply(specs)
        self.assertTrue(setfile.has_block(self.read().decode("utf-8")))
        # Меняем активного персонажа в companion.toml.
        companion = self.paths.companion_toml
        companion.write_text(companion.read_text(encoding="utf-8").replace('character = "sameko"', 'character = "miku"'), encoding="utf-8")
        result = self.sm.sync(specs)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["moved_from"], str(self.set_path))
        self.assertEqual(result["target"]["path"], str(miku_addon / "animpack.toml"))
        # В старом наборе блока нет (файл вернулся к исходному), в новом — есть.
        self.assertEqual(self.read(), self.base)
        miku_text = (miku_addon / "animpack.toml").read_text(encoding="utf-8")
        self.assertTrue(miku_text.startswith(miku_base))
        self.assertIn("as_lib_vu_wave", tomllib.loads(miku_text)["states"])
        self.assertEqual(sorted(p.name for p in (miku_addon / "clips" / "anim-library").iterdir()), ["vu_wave.glb"])
        self.assertFalse(self.clips_dir.exists())

    # ── показ на модели ──
    def test_preview_writes_greet_and_normal_apply_removes_it(self):
        specs = specs_from(self.lib, [IDLE])
        pre = self.sm.apply(specs, preview_state="as_lib_ual_idle_loop")
        self.assertTrue(pre["ok"], pre)
        parsed = self.load_toml()
        self.assertEqual(parsed["states"]["greet"]["merge"], "replace")
        self.assertEqual(parsed["states"]["greet"]["clip"], "as_lib_ual_idle_loop")
        my_clip = [c for c in parsed["clips"] if c["name"] == "as_lib_ual_idle_loop"][0]
        self.assertFalse(my_clip["loop"])  # на время показа — один раз
        post = self.sm.apply(specs)
        self.assertTrue(post["changed"])
        parsed2 = self.load_toml()
        self.assertNotIn("greet", parsed2["states"])
        self.assertIn("as_lib_ual_idle_loop", parsed2["states"])

    def test_preview_refused_when_base_has_own_greet(self):
        text = self.base.decode("utf-8") + '\n[states.greet]\nmerge = "replace"\nclip = "as_demo_dance"\nloop = false\n'
        self.set_path.write_bytes(text.encode("utf-8"))
        result = self.sm.apply(specs_from(self.lib, [IDLE]), preview_state="as_lib_ual_idle_loop")
        self.assertFalse(result["ok"])
        self.assertIn("приветствия", result["error"])
        self.assertEqual(self.read(), text.encode("utf-8"))

    def test_preview_can_include_clip_that_is_not_enabled(self):
        self.sm.apply([])
        pre = self.sm.apply(specs_from(self.lib, [DANCE]), preview_state="as_lib_ual_dance_loop")
        self.assertTrue(pre["ok"], pre)
        parsed = self.load_toml()
        self.assertEqual(parsed["states"]["greet"]["clip"], "as_lib_ual_dance_loop")
        self.assertFalse(parsed["states"]["greet"]["loop"])
        # После обычного применения клип снова не включён, но его файл остаётся на диске:
        # движок читает клип показа лениво, уже после возврата блока в обычное состояние.
        self.sm.apply([])
        parsed2 = self.load_toml()
        self.assertNotIn("greet", parsed2["states"])
        self.assertNotIn("as_lib_ual_dance_loop", parsed2["states"])
        self.assertEqual(self.read(), self.base)
        self.assertTrue((self.clips_dir / "ual_dance_loop.glb").is_file())
        self.sm.restore()
        self.assertFalse(self.clips_dir.exists())

    # ── откат и ошибки ──
    def test_restore_returns_original_and_removes_clips(self):
        self.sm.apply(specs_from(self.lib, [DANCE, IDLE]))
        result = self.sm.restore()
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])
        self.assertEqual(self.read(), self.base)
        self.assertFalse(self.clips_dir.exists())
        again = self.sm.restore()
        self.assertTrue(again["ok"])
        self.assertFalse(again["changed"])

    def test_no_studio_pack_reports_error(self):
        # Персонаж без Anim Studio и без собственного набора.
        root = self.root / "nopack"
        paths = _util.Paths(plugin_dir=self.paths.plugin_dir, pack_root=_util.make_pack_root(root, addons=[]))
        (paths.animpacks_dir / "anim-studio-plus" / "animpack.toml").unlink()
        sm = SetManager(paths)
        self.assertEqual(sm.resolve_target()["kind"], "none")
        self.assertIn("animpacks/anim-studio-plus/animpack.toml", sm.resolve_target()["reason"])
        result = sm.apply(specs_from(self.lib, [DANCE]))
        self.assertFalse(result["ok"])
        self.assertIn("Контроллер Animation", result["error"])

    def test_no_fallback_to_character_base_pack(self):
        # Своя копия «Anim Studio Плюс» не найдена — в собственный набор персонажа библиотека не пишет.
        root = self.root / "baseonly"
        root.mkdir()
        paths = _util.Paths(plugin_dir=self.paths.plugin_dir, pack_root=_util.make_pack_root(root, animpack="own-pack", addons=[]))
        (paths.animpacks_dir / "anim-studio-plus" / "animpack.toml").unlink()
        own = paths.animpacks_dir / "own-pack"
        own.mkdir()
        own_text = _util.STUDIO_PACK_SAMPLE
        (own / "animpack.toml").write_text(own_text, encoding="utf-8")
        sm = SetManager(paths)
        target = sm.resolve_target()
        self.assertEqual(target["kind"], "none")
        self.assertIn("Контроллер Animation", target["reason"])
        result = sm.apply(specs_from(self.lib, [IDLE]))
        self.assertFalse(result["ok"])
        self.assertEqual((own / "animpack.toml").read_text(encoding="utf-8"), own_text)

    def test_unattached_character_writes_default_studio_pack_with_warning(self):
        root = self.root / "unattached"
        root.mkdir()
        paths = _util.Paths(plugin_dir=self.paths.plugin_dir, pack_root=_util.make_pack_root(root, addons=[]))
        sm = SetManager(paths)
        target = sm.resolve_target()
        self.assertEqual(target["kind"], "anim-studio-plus")
        self.assertFalse(target["attached"])
        self.assertIn("не подключён к «Контроллеру Animation»", target["reason"])
        self.assertTrue(sm.apply(specs_from(self.lib, [IDLE]))["ok"])

    def test_crlf_and_bom_roundtrip(self):
        raw = b"\xef\xbb\xbf" + _util.STUDIO_PACK_SAMPLE.replace("\n", "\r\n").encode("utf-8")
        self.set_path.write_bytes(raw)
        self.assertTrue(self.sm.apply(specs_from(self.lib, [IDLE]))["ok"])
        written = self.read()
        self.assertTrue(written.startswith(raw))           # BOM и CRLF базы на месте
        self.assertTrue(written[len(raw):].startswith(b"\n# anim-library: begin"))
        self.sm.restore()
        self.assertEqual(self.read(), raw)

    def test_write_error_is_returned_not_raised(self):
        with mock.patch.object(SetManager, "_write_set", side_effect=setfile.SetFileError("диск переполнен")):
            result = self.sm.apply(specs_from(self.lib, [IDLE]))
        self.assertFalse(result["ok"])
        self.assertIn("диск переполнен", result["error"])
        self.assertEqual(self.read(), self.base)  # файл набора не пострадал
        self.assertEqual(self.sm.status()["last_error"], "диск переполнен")

    def test_missing_clip_file_reported(self):
        specs = specs_from(self.lib, [IDLE])
        Path(specs[0]["source_path"]).unlink(missing_ok=True)
        result = self.sm.apply(specs)
        self.assertFalse(result["ok"])
        self.assertIn("Не удалось скопировать клипы", result["error"])

    def test_legacy_time_of_day_does_not_change_block(self):
        # Старые поля when (время суток, прогулки и т. п.) читаются, но в блок не попадают:
        # автозапуск собирает «Anim Studio Плюс» из studio.json.
        when = {"on_bored": True, "bored_rate": 0.3, "music": [], "time_of_day": ["morning"], "walk": True, "work": False, "greeting": False, "spawn": False}
        specs = specs_from(self.lib, [IDLE], {IDLE: {"when": when}})
        with mock.patch.object(bnd, "current_period", return_value="night"):
            self.sm.apply(specs)
            parsed = self.load_toml()
            self.assertIn("as_lib_ual_idle_loop", parsed["states"])
            self.assertNotIn({"clip": "as_lib_ual_idle_loop", "weight": 0.300}, parsed["states"]["idle"]["variants"])
        with mock.patch.object(bnd, "current_period", return_value="morning"):
            result = self.sm.sync(specs)
            self.assertFalse(result["reapplied"])

    def test_status_reports_block_and_states(self):
        self.assertFalse(self.sm.status()["present"])
        self.sm.apply(specs_from(self.lib, [DANCE]))
        status = self.sm.status()
        self.assertTrue(status["present"])
        self.assertEqual(status["block_states"], ["as_lib_ual_dance_loop"])
        self.assertTrue(status["attached"])

    def test_state_is_written_to_end_of_archive_and_others_untouched(self):
        # Набор с хвостовым комментарием без перевода строки в конце.
        base = _util.STUDIO_PACK_SAMPLE + "# хвост без перевода строки"
        self.set_path.write_text(base, encoding="utf-8")
        base_bytes = self.set_path.read_bytes()
        self.sm.apply(specs_from(self.lib, [WAVE]))
        self.assertTrue(self.read().startswith(base_bytes))
        self.sm.restore()
        self.assertEqual(self.read(), base_bytes)


class BaseBlockAndBindingTests(unittest.TestCase):
    """Блок состояний lib_* в собственном наборе персонажа, зацикленный показ, привязка «при появлении»."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_base_")
        self.root = Path(self.tmp.name)
        self.paths = _util.make_paths(self.root)
        self.lib = catalogs.load_library(self.paths)
        self.sm = SetManager(self.paths)
        self.addon_path = self.paths.animpacks_dir / "anim-studio-plus" / "animpack.toml"
        self.addon_base = self.addon_path.read_bytes()
        self.base_path = _util.add_base_pack(self.paths)
        self.base_bytes = self.base_path.read_bytes()
        self.base_clips_dir = self.base_path.parent / "clips" / "anim-library"

    def tearDown(self):
        self.tmp.cleanup()

    def loose_specs(self, uid, *, slot="", **extra):
        c = self.lib.by_uid[uid]
        spec = {
            "uid": c.uid, "state": c.state, "title": c.title, "pack_title": c.pack_title,
            "ext": Path(c.file).suffix, "source_path": c.abs_path, "anim": c.anim,
            "loop": c.loop, "fade": c.fade, "when": c.when, "slot": slot,
        }
        spec.update(extra)
        return spec

    def test_apply_base_writes_character_block_and_copies_clips(self):
        spec = self.loose_specs(IDLE, slot="mouse.near")
        res = self.sm.apply_base([{**spec, "state": bnd.lib_state_name(spec["state"]), "loop": False}])
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["changed"])
        text = self.base_path.read_bytes()
        self.assertTrue(text.startswith(self.base_bytes))                         # чужие байты не тронуты
        self.assertEqual(setfile.remove_blocks(text.decode("utf-8")).encode("utf-8"), self.base_bytes)
        data = tomllib.loads(text.decode("utf-8"))
        st = data["states"]["lib_ual_idle_loop"]
        self.assertEqual(st["clip"], "lib_ual_idle_loop")
        self.assertFalse(st["loop"])
        self.assertEqual(st["transitions"][0], {"on": "clip_finished", "to": "idle"})
        self.assertEqual(st["transitions"][1], {"on": "dragged", "to": "drag"})
        self.assertNotIn("as_lib_ual_idle_loop", data["states"])
        row = [c for c in data["clips"] if c["name"] == "lib_ual_idle_loop"][0]
        self.assertEqual(row["file"], "clips/anim-library/lib_ual_idle_loop.glb")
        self.assertEqual(row["source"], "Idle_Loop")
        self.assertFalse(row["loop"])
        self.assertTrue((self.base_clips_dir / "lib_ual_idle_loop.glb").is_file())
        self.assertEqual(setfile.backup_path(self.base_path).read_bytes(), self.base_bytes)
        # идемпотентно
        again = self.sm.apply_base([{**spec, "state": "lib_ual_idle_loop", "loop": False}])
        self.assertFalse(again["changed"])
        # снятие — исходные байты и папка клипов убрана
        cleared = self.sm.apply_base([])
        self.assertTrue(cleared["ok"])
        self.assertEqual(self.base_path.read_bytes(), self.base_bytes)
        self.assertFalse(self.base_clips_dir.exists())
        # дополнение Anim Studio этот блок не трогает
        self.assertEqual(self.addon_path.read_bytes(), self.addon_base)

    def test_apply_base_rejects_builtin_pack_and_name_clash(self):
        # имя уже занято чужим состоянием в наборе персонажа
        clash_sample = _util.BASE_PACK_SAMPLE + '\n[states.lib_ual_idle_loop]\nclip = "idle_breathe"\n'
        self.base_path.write_text(clash_sample, encoding="utf-8")
        spec = {**self.loose_specs(IDLE), "state": "lib_ual_idle_loop", "loop": False}
        res = self.sm.apply_base([spec])
        self.assertFalse(res["ok"])
        self.assertIn("lib_ual_idle_loop", res["error"])
        self.assertEqual(self.base_path.read_text(encoding="utf-8"), clash_sample)
        # встроенный набор персонажа: файла нет
        _util.make_pack_root(self.root / "builtin", animpack="builtin:nayu-anims", addons=[])
        paths2 = _util.Paths(plugin_dir=self.paths.plugin_dir, pack_root=self.root / "builtin" / "companion" / "pack")
        sm2 = SetManager(paths2)
        target = sm2.resolve_base_target()
        self.assertFalse(target["ok"])
        self.assertIn("встроенный набор", target["reason"])
        self.assertFalse(sm2.apply_base([spec])["ok"])
        self.assertIn("встроенный набор", sm2.apply_base([spec])["error"])
        self.assertTrue(sm2.apply_base([])["ok"])  # чистить нечего — не ошибка

    def test_base_block_moves_when_character_switches(self):
        # второй персонаж miku со своим набором miku-anims
        root2 = self.root / "pack2"
        _util.make_pack_root(root2, character="miku", animpack="miku-anims", addons=["anim-studio-plus"])
        chars = self.paths.characters_dir / "miku"
        chars.mkdir(parents=True, exist_ok=True)
        (chars / "character.toml").write_text(
            '[character]\nkind = "vrm"\nname = "Miku"\nmodel = "model.vrm"\nanimpack = "miku-anims"\naddons = ["anim-studio-plus"]\n',
            encoding="utf-8",
        )
        miku_pack = self.paths.animpacks_dir / "miku-anims"
        miku_pack.mkdir(parents=True)
        (miku_pack / "animpack.toml").write_bytes(_util.BASE_PACK_SAMPLE.replace("sameko", "miku").encode("utf-8"))
        miku_base = (miku_pack / "animpack.toml").read_bytes()

        base_clips = [{**self.loose_specs(WAVE), "state": "lib_vu_wave", "loop": False}]
        self.sm.apply_base(base_clips)
        self.assertTrue(setfile.has_block(self.base_path.read_text(encoding="utf-8")))
        # переключаем активного персонажа
        comp = self.paths.companion_toml
        comp.write_text(comp.read_text(encoding="utf-8").replace('character = "sameko"', 'character = "miku"'), encoding="utf-8")
        result = self.sm.sync([], base_clips=base_clips)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["base"]["changed"])
        self.assertEqual(self.base_path.read_bytes(), self.base_bytes)            # старый набор чист
        self.assertFalse(self.base_clips_dir.exists())
        miku_text = (miku_pack / "animpack.toml").read_text(encoding="utf-8")
        self.assertTrue(miku_text.startswith(miku_base.decode("utf-8")))
        self.assertIn("[states.lib_vu_wave]", miku_text)
        self.assertFalse(result.get("moved_from"))  # дополнение Anim Studio то же самое
        # и обратно
        comp.write_text(comp.read_text(encoding="utf-8").replace('character = "miku"', 'character = "sameko"'), encoding="utf-8")
        back = self.sm.sync([], base_clips=base_clips)
        self.assertTrue(back["ok"], back)
        self.assertEqual((miku_pack / "animpack.toml").read_bytes(), miku_base)
        self.assertIn("[states.lib_vu_wave]", self.base_path.read_text(encoding="utf-8"))

    def test_preview_loop_block_written_and_normal_block_restored(self):
        specs = [self.loose_specs(IDLE)]
        pre = self.sm.apply(specs, preview_state="as_lib_ual_idle_loop", preview_loop=True)
        self.assertTrue(pre["ok"], pre)
        data = tomllib.loads(self.addon_path.read_text(encoding="utf-8"))
        greet = data["states"]["greet"]
        self.assertTrue(greet["loop"])
        self.assertEqual(greet["clip"], "as_lib_ual_idle_loop")
        self.assertNotIn({"on": "clip_finished", "to": "idle"}, greet.get("transitions") or [])
        self.assertIn({"on": "dragged", "to": "drag"}, greet.get("transitions") or [])
        self.assertTrue(data["states"]["as_lib_ual_idle_loop"]["loop"])
        # обычный блок: greet убран, клип снова с loop из каталога
        post = self.sm.apply(specs)
        self.assertTrue(post["ok"])
        self.assertNotIn("greet", tomllib.loads(self.addon_path.read_text(encoding="utf-8"))["states"])
        # файл клипа остался для ленивого чтения движком
        self.assertTrue((self.addon_path.parent / "clips" / "anim-library" / "ual_idle_loop.glb").is_file())

    def test_preview_oneshot_and_loop_do_not_leave_greet(self):
        spec = self.loose_specs(WAVE)
        pre = self.sm.apply([spec], preview_state="as_lib_vu_wave", preview_loop=False)
        self.assertTrue(pre["ok"], pre)
        data = tomllib.loads(self.addon_path.read_text(encoding="utf-8"))
        self.assertFalse(data["states"]["greet"]["loop"])
        self.assertEqual(data["states"]["greet"]["transitions"][0], {"on": "clip_finished", "to": "idle"})
        self.assertFalse(data["states"]["as_lib_vu_wave"]["loop"])
        # обычный блок: временная замена greet убрана, клип снова с loop из каталога
        post = self.sm.apply([spec])
        self.assertTrue(post["ok"], post)
        parsed = tomllib.loads(self.addon_path.read_text(encoding="utf-8"))
        self.assertNotIn("greet", parsed["states"])
        self.assertIn("as_lib_vu_wave", parsed["states"])
        # показ по кругу
        show = self.sm.apply([spec], preview_state="as_lib_vu_wave", preview_loop=True)
        self.assertTrue(show["ok"], show)
        shown = tomllib.loads(self.addon_path.read_text(encoding="utf-8"))
        self.assertEqual(shown["states"]["greet"]["clip"], "as_lib_vu_wave")
        self.assertTrue(shown["states"]["greet"]["loop"])
        self.assertNotIn({"on": "clip_finished", "to": "idle"}, shown["states"]["greet"].get("transitions") or [])
        self.assertTrue(shown["states"]["as_lib_vu_wave"]["loop"])


class LogParsingTests(unittest.TestCase):
    def test_parse_manifest_loaded_and_problems(self):
        text = "\n".join([
            "2026-12-24T10:00:00Z INFO process: [avatar:stderr] [bridge] 0 allowed, 1 refused — noise",
            "2026-12-24T10:00:01Z INFO process: [avatar:stderr] [manifest] loaded C:\\pack\\companion.toml (schema 5): 13 character(s), 4 animation set(s), active 'sameko' (Vrm) playing 'sameko-anims' (64 clips)",
            "2026-12-24T10:00:01Z WARN process: [avatar:stderr] [anim] anim-library: unknown field in clips/anim-library/ual_dance_loop.glb",
            "2026-12-24T10:00:01Z INFO process: [avatar:stderr] [manifest] model swap ok: C:\\pack\\characters\\sameko\\model.vrm",
        ])
        parsed = parse_manifest_loaded(text)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["pack"], "sameko-anims")
        self.assertEqual(parsed["clips"], 64)
        self.assertEqual(len(parsed["problems"]), 1)
        self.assertIn("anim-library", parsed["problems"][0])
        self.assertIsNone(parse_manifest_loaded("ничего нет"))

    def test_parse_manifest_catches_unreadable_clip_and_empty_greet(self):
        # Реальный случай из журнала Astra: файл клипа не прочитан, состояние greet осталось без клипа.
        text = "\n".join([
            "2026-12-23T18:50:50Z INFO process: 189: [avatar:stderr] [manifest] loaded C:\\pack\\companion.toml (schema 5): 13 character(s), 4 animation set(s), active 'sameko' (Vrm) playing 'sameko-anims' (65 clips)",
            "2026-12-23T18:50:50Z INFO process: 189: [avatar:stderr] [manifest] model swap ok: C:\\pack\\characters\\sameko\\model.vrm",
            "2026-12-23T18:50:50Z INFO process: 189: [avatar:stderr] [anim] clip 'as_lib_kay_hit_b': file unreadable — keeping current playback",
            "2026-12-23T18:50:50Z INFO process: 189: [avatar:stderr] [anim] state 'greet': no variant has a clip this pet can play — resting (arms down, breathing). Check that every variant's `file` resolves",
            "2026-12-23T18:50:50Z INFO process: 189: [avatar:stderr] [anim] clip 'as_lib_kay_hit_b': file unreadable — not loaded",
            "2026-12-23T18:50:50Z INFO process: 189: [avatar:stderr] [anim] FBX clip 'idle_breathe' ← 'Unreal Take': 6.67s, 52 tracks bound",
        ])
        parsed = parse_manifest_loaded(text)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["clips"], 65)
        joined = "\n".join(parsed["problems"])
        self.assertIn("file unreadable", joined)
        self.assertIn("no variant has a clip", joined)
        # Обычная загрузка FBX-клипа замечанием не считается.
        self.assertNotIn("idle_breathe", joined)
        # clip_problem указывает на проблему именно нашего состояния.
        self.assertIn("as_lib_kay_hit_b", clip_problem(parsed["problems"], "as_lib_kay_hit_b"))
        self.assertTrue(clip_problem(parsed["problems"], "as_lib_other"))  # no variant has a clip про greet
        self.assertEqual(clip_problem(["обычная строка", "idle_breathe loaded"], "as_lib_x"), "")


class RestartAvatarTests(unittest.TestCase):
    """Перезапуск аватара ждёт загрузку модели и ловит ошибку ленивого чтения клипа."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_restart_")
        self.root = Path(self.tmp.name)
        self.paths = _util.make_paths(self.root)
        self.sm = SetManager(self.paths)
        self.sm.preview_grace = 0.3
        self.sm.preview_model_wait = 5.0
        self.log = self.paths.logs_dir / "daemon.log.2026-12-24"
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.log.write_text("старое\n", encoding="utf-8")

        async def fake_kill():
            return True, ""

        self.sm._kill_avatar = fake_kill  # type: ignore[method-assign]
        # make_paths кладёт набор в <tmp>/companion/pack, поэтому журнал — в <tmp>/logs.

    def tearDown(self):
        self.tmp.cleanup()

    def append_later(self, script):
        def run():
            for delay, line in script:
                import time as _t
                _t.sleep(delay)
                with open(self.log, "a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    LOADED = "2026-12-24T10:00:01Z INFO [avatar:stderr] [manifest] loaded C:\\pack\\companion.toml (schema 5): 1 character(s), 4 animation set(s), active 'sameko' (Vrm) playing 'sameko-anims' (65 clips)"
    SWAP = "2026-12-24T10:00:02Z INFO [avatar:stderr] [manifest] model swap ok: C:\\pack\\characters\\sameko\\model.vrm"

    def test_returns_early_with_problems(self):
        thread = self.append_later([
            (0.3, self.LOADED),
            (0.3, self.SWAP),
            (0.05, "2026-12-24T10:00:02Z INFO [avatar:stderr] [anim] clip 'as_lib_ual_dance_loop': file unreadable — not loaded"),
        ])
        import time as _t
        started = _t.monotonic()
        result = asyncio.run(self.sm.restart_avatar(wait_seconds=6.0))
        elapsed = _t.monotonic() - started
        thread.join(timeout=2)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["loaded"])
        self.assertEqual(result["pack"], "sameko-anims")
        self.assertEqual(result["clips"], 65)
        self.assertTrue(clip_problem(result["problems"], "as_lib_ual_dance_loop"))
        self.assertLess(elapsed, 3.0)  # не ждём полный таймаут

    def test_waits_for_model_and_returns_clean_when_no_problem(self):
        thread = self.append_later([
            (0.3, self.LOADED),
            (0.4, self.SWAP),
        ])
        import time as _t
        started = _t.monotonic()
        result = asyncio.run(self.sm.restart_avatar(wait_seconds=6.0))
        elapsed = _t.monotonic() - started
        thread.join(timeout=2)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["problems"], [])
        self.assertGreaterEqual(elapsed, 0.9)  # дождался и загрузки модели, и запаса после неё
        self.assertLess(elapsed, 3.0)

    def test_without_model_line_does_not_wait_full_timeout(self):
        thread = self.append_later([(0.3, self.LOADED)])
        self.sm.preview_model_wait = 1.2
        import time as _t
        started = _t.monotonic()
        result = asyncio.run(self.sm.restart_avatar(wait_seconds=8.0))
        elapsed = _t.monotonic() - started
        thread.join(timeout=2)
        self.assertTrue(result["ok"], result)
        self.assertLess(elapsed, 3.0)

    def test_timeout_when_manifest_never_loads(self):
        result = asyncio.run(self.sm.restart_avatar(wait_seconds=1.0))
        self.assertFalse(result["ok"])
        self.assertIn("не перезапустился", result["error"])

    def test_log_since_reads_only_new_tail(self):
        tmp = tempfile.TemporaryDirectory(prefix="anlib_log_")
        try:
            root = Path(tmp.name)
            logs = root / "logs"
            logs.mkdir()
            log = logs / "daemon.log.2026-12-24"
            log.write_text("старое\n", encoding="utf-8")
            root_pack = root / "companion" / "pack"
            root_pack.mkdir(parents=True)
            paths = _util.Paths(plugin_dir=_util.PLUGIN_DIR, pack_root=root_pack)
            sm = SetManager(paths)
            mark = sm.log_mark()
            self.assertIsNotNone(mark)
            self.assertNotIn("новое", sm.log_since(mark))
            with open(log, "a", encoding="utf-8") as handle:
                handle.write("новое: [manifest] loaded x playing 'p' (5 clips)\n")
            tail = sm.log_since(mark)
            self.assertIn("новое", tail)
            self.assertNotIn("старое", tail)
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
