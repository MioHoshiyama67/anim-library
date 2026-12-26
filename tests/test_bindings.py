"""Тесты перевода when и сборки блока набора (bindings.py)."""

from __future__ import annotations

import sys
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from animlib import bindings as bnd  # noqa: E402

BASE = (
    "[animpack]\n"
    'kind = "vrm"\n'
    "\n"
    "[states.idle]\n"
    'merge = "extend"\n'
    "[[states.idle.variants]]\n"
    'clip = "as_demo"\n'
    "weight = 0.150\n"
    "\n"
    "[states.drag]\n"
    'merge = "extend"\n'
    "\n"
    "[states.dance_slow]\n"
    'merge = "extend"\n'
    'pick = "random"\n'
    "reroll_secs = [20, 35]\n"
    "[[states.dance_slow.variants]]\n"
    'clip = "as_demo"\n'
)


def clip(state, *, loop=False, fade=0.35, when=None, anim="Anim"):
    return {
        "state": state,
        "title": "Клип " + state,
        "pack_title": "Пакет",
        "file": f"clips/anim-library/{state}.glb",
        "source": anim,
        "loop": loop,
        "fade": fade,
        "when": when or bnd.default_when(),
    }


class PeriodTests(unittest.TestCase):
    def test_period_for_hour_boundaries(self):
        self.assertEqual(bnd.period_for_hour(0), "night")
        self.assertEqual(bnd.period_for_hour(4), "night")
        self.assertEqual(bnd.period_for_hour(5), "morning")
        self.assertEqual(bnd.period_for_hour(11), "morning")
        self.assertEqual(bnd.period_for_hour(12), "day")
        self.assertEqual(bnd.period_for_hour(17), "day")
        self.assertEqual(bnd.period_for_hour(18), "evening")
        self.assertEqual(bnd.period_for_hour(23), "evening")

    def test_period_matches(self):
        self.assertTrue(bnd.period_matches({"time_of_day": "any"}, "morning"))
        self.assertTrue(bnd.period_matches({"time_of_day": ["morning", "day"]}, "day"))
        self.assertFalse(bnd.period_matches({"time_of_day": ["morning", "day"]}, "night"))


class NormalizeWhenTests(unittest.TestCase):
    def test_defaults(self):
        when, warnings = bnd.normalize_when(None)
        self.assertEqual(warnings, [])
        self.assertEqual(when, bnd.default_when())

    def test_full_mapping(self):
        raw = {
            "on_bored": True, "bored_rate": 0.35, "music": ["fast", "slow", "fast", "bogus"],
            "time_of_day": ["day", "morning"], "walk": True, "work": 1, "greeting": "да", "spawn": False,
        }
        when, warnings = bnd.normalize_when(raw)
        self.assertEqual(when["on_bored"], True)
        self.assertEqual(when["bored_rate"], 0.35)
        self.assertEqual(when["music"], ["slow", "fast"])
        self.assertEqual(when["time_of_day"], ["morning", "day"])
        self.assertEqual((when["walk"], when["work"], when["greeting"], when["spawn"]), (True, True, True, False))
        self.assertTrue(any("bogus" in w for w in warnings))

    def test_bored_rate_clamped_and_default(self):
        when, _ = bnd.normalize_when({"on_bored": True, "bored_rate": 5})
        self.assertEqual(when["bored_rate"], 1.0)
        when, _ = bnd.normalize_when({"on_bored": True, "bored_rate": -1})
        self.assertEqual(when["bored_rate"], 0.05)
        when, _ = bnd.normalize_when({"on_bored": True})
        self.assertEqual(when["bored_rate"], 0.15)

    def test_time_of_day_all_or_empty_means_any(self):
        for raw in ("any", None, [], ["morning", "day", "evening", "night"], "bogus"):
            when, _ = bnd.normalize_when({"time_of_day": raw})
            self.assertEqual(when["time_of_day"], "any", raw)

    def test_bad_types_do_not_raise(self):
        when, warnings = bnd.normalize_when("не объект")
        self.assertEqual(when, bnd.default_when())
        self.assertTrue(warnings)
        when, warnings = bnd.normalize_when({"music": 5, "on_bored": "true"})
        self.assertEqual(when["music"], [])
        self.assertTrue(when["on_bored"])

    def test_studio_fields_mapping(self):
        when, _ = bnd.normalize_when({"on_bored": True, "bored_rate": 0.2, "music": ["slow"], "walk": True, "spawn": True})
        fields = bnd.studio_fields(when)
        self.assertEqual(fields["when_bored"], True)
        self.assertEqual(fields["bored_rate"], 0.2)
        self.assertEqual(fields["music"], ["slow"])
        self.assertEqual(fields["time_of_day"], "any")
        self.assertTrue(fields["walk"] and fields["spawn"])
        self.assertFalse(fields["work"] or fields["greeting"])

    def test_default_when_for_category_and_binding(self):
        self.assertEqual(bnd.default_when_for_category("dances")["music"], ["slow", "mid", "fast"])
        self.assertTrue(bnd.default_when_for_category("walking")["walk"])
        self.assertTrue(bnd.default_when_for_category("work")["work"])
        self.assertTrue(bnd.default_when_for_category("greeting")["greeting"])
        self.assertTrue(bnd.default_when_for_category("spawn")["spawn"])
        self.assertTrue(bnd.default_when_for_category("idle")["on_bored"])
        self.assertFalse(bnd.default_when_for_category("combat")["on_bored"])
        self.assertTrue(bnd.when_for_binding("bored", "combat")["on_bored"])
        self.assertEqual(bnd.when_for_binding("none", "idle"), bnd.default_when())

    def test_fade_clamped(self):
        self.assertEqual(bnd.clamp_fade(None), 0.35)
        self.assertEqual(bnd.clamp_fade(-3), 0.0)
        self.assertEqual(bnd.clamp_fade(99), 2.0)
        self.assertEqual(bnd.clamp_fade("0.5"), 0.5)


class BuildBlockTests(unittest.TestCase):
    def build(self, clips, *, base=BASE, period="day", preview_state=None):
        return bnd.build_block(clips, base_text=base, period=period, preview_state=preview_state)

    def test_dance_music_variants_and_fade(self):
        when, _ = bnd.normalize_when({"music": ["slow", "mid", "fast"]})
        body = self.build([clip("as_lib_ual_dance_loop", loop=True, fade=0.4, when=when, anim="Dance_Loop")])
        text = BASE + "\n" + body + "\n"
        data = tomllib.loads(text)
        # Существующие строки base не изменились:
        self.assertTrue(text.startswith(BASE))
        self.assertEqual(data["states"]["idle"]["variants"][0], {"clip": "as_demo", "weight": 0.15})
        # Наш клип и состояние:
        self.assertEqual(data["states"]["as_lib_ual_dance_loop"]["clip"], "as_lib_ual_dance_loop")
        self.assertTrue(data["states"]["as_lib_ual_dance_loop"]["loop"])
        self.assertEqual(data["states"]["as_lib_ual_dance_loop"]["fade"], 0.4)
        self.assertEqual(data["states"]["as_lib_ual_dance_loop"]["transitions"], [{"on": "dragged", "to": "drag"}])
        # Музыка: dance_slow уже был — вариант добавился, таблица не переопределена.
        self.assertEqual(data["states"]["dance_slow"]["variants"][-1], {"clip": "as_lib_ual_dance_loop"})
        # dance_mid/dance_fast в base не было — блок создал их сам.
        self.assertEqual(data["states"]["dance_mid"]["pick"], "random")
        self.assertEqual(data["states"]["dance_fast"]["merge"], "extend")
        self.assertEqual(data["states"]["dance_fast"]["variants"], [{"clip": "as_lib_ual_dance_loop"}])
        # Клип с source и путём внутри набора:
        my_clip = [c for c in data["clips"] if c["name"] == "as_lib_ual_dance_loop"][0]
        self.assertEqual(my_clip["file"], "clips/anim-library/as_lib_ual_dance_loop.glb")
        self.assertEqual(my_clip["source"], "Dance_Loop")
        self.assertEqual(my_clip["fade"], 0.4)
        self.assertIn("fade", body)

    def test_idle_variant_weight_from_bored_rate(self):
        when, _ = bnd.normalize_when({"on_bored": True, "bored_rate": 0.35})
        body = self.build([clip("as_lib_idle", loop=True, when=when)])
        data = tomllib.loads(BASE + "\n" + body + "\n")
        self.assertEqual(data["states"]["idle"]["variants"][-1], {"clip": "as_lib_idle", "weight": 0.35})

    def test_time_of_day_gates_auto_variants_but_not_state(self):
        when, _ = bnd.normalize_when({"on_bored": True, "bored_rate": 0.3, "time_of_day": ["morning"], "music": ["slow"]})
        night = self.build([clip("as_lib_x", when=when)], period="night")
        morning = self.build([clip("as_lib_x", when=when)], period="morning")
        self.assertNotIn("[[states.idle.variants]]", night)
        self.assertNotIn("dance_slow.variants", night)
        self.assertIn("[states.as_lib_x]", night)  # само состояние есть всегда
        self.assertIn("weight = 0.300", morning)
        self.assertIn("[[states.dance_slow.variants]]", morning)

    def test_no_idle_table_in_base_creates_one(self):
        base = '[animpack]\nkind = "vrm"\n[states.drag]\nmerge = "extend"\n'
        when, _ = bnd.normalize_when({"on_bored": True, "bored_rate": 0.2})
        body = self.build([clip("as_lib_x", when=when)], base=base)
        data = tomllib.loads(base + "\n" + body + "\n")
        self.assertEqual(data["states"]["idle"]["merge"], "extend")
        self.assertEqual(data["states"]["idle"]["variants"], [{"clip": "as_lib_x", "weight": 0.2}])
        # Состояния idle в base не было — переход clip_finished→idle не пишем.
        self.assertEqual(data["states"]["as_lib_x"]["transitions"], [{"on": "dragged", "to": "drag"}])

    def test_no_drag_in_base_omits_drag_transition(self):
        base = '[animpack]\nkind = "vrm"\n[states.idle]\nmerge = "extend"\n'
        body = self.build([clip("as_lib_x")], base=base)
        data = tomllib.loads(base + "\n" + body + "\n")
        self.assertEqual(data["states"]["as_lib_x"]["transitions"], [{"on": "clip_finished", "to": "idle"}])

    def test_preview_adds_greet_replace_and_forces_single_play(self):
        body = self.build(
            [clip("as_lib_loop", loop=True, fade=0.5, anim="LoopAnim")],
            base=BASE, preview_state="as_lib_loop",
        )
        data = tomllib.loads(BASE + "\n" + body + "\n")
        greet = data["states"]["greet"]
        self.assertEqual(greet["merge"], "replace")
        self.assertEqual(greet["clip"], "as_lib_loop")
        self.assertFalse(greet["loop"])
        self.assertEqual(greet["fade"], 0.5)
        self.assertEqual(greet["transitions"][0], {"on": "clip_finished", "to": "idle"})
        my_clip = [c for c in data["clips"] if c["name"] == "as_lib_loop"][0]
        self.assertFalse(my_clip["loop"])  # на время показа клип играет один раз

    def test_preview_not_emitted_if_base_defines_greet(self):
        base = BASE + '\n[states.greet]\nclip = "as_demo"\n'
        body = self.build([clip("as_lib_x")], base=base, preview_state="as_lib_x")
        self.assertNotIn("[states.greet]", body)
        self.assertTrue(bnd.greet_defined(base))

    def test_toml_special_characters_in_title_are_escaped(self):
        c = clip("as_lib_x")
        c["title"] = 'Кавычки " и \\ обратный слэш\nи перевод строки'
        c["pack_title"] = "Пакет\n[злой]"
        body = self.build([c])
        # В комментариях нет переводов строк, в TOML-строках нет сырых кавычек:
        for line in body.splitlines():
            if line.startswith("#"):
                self.assertNotIn("\n", line)
        data = tomllib.loads(BASE + "\n" + body + "\n")
        self.assertIn("as_lib_x", data["states"])

    def test_empty_clips_produces_only_header(self):
        body = self.build([])
        self.assertIn("# Блок плагина", body)
        self.assertNotIn("[[clips]]", body)
        self.assertNotIn("[states.", body)

    def test_describe_when_and_badges(self):
        when, _ = bnd.normalize_when({"on_bored": True, "bored_rate": 0.35, "music": ["slow"], "time_of_day": ["day"], "walk": True, "work": True, "greeting": True, "spawn": True})
        desc = bnd.describe_when(when)
        for part in ("от скуки (35%)", "под музыку: медленная", "прогулки", "работа", "приветствие", "появление", "время: день"):
            self.assertIn(part, desc)
        badges = bnd.when_badges(when)
        self.assertIn("от скуки · 35%", badges)
        self.assertIn("время: день", badges)

    def test_clip_file_name(self):
        self.assertEqual(bnd.clip_file_name("as_lib_ual_dance_loop", ".glb"), "ual_dance_loop.glb")
        self.assertEqual(bnd.clip_file_name("as_lib_x", "FBX"), "x.fbx")
        self.assertEqual(bnd.clip_file_name("as_lib_плохой", ".glb"), "clip.glb")

    # ── момент воспроизведения и блоки для пунктов Anim Studio ──
    def test_modes_helpers(self):
        self.assertEqual(bnd.lib_state_name("as_lib_ual_dance_loop"), "lib_ual_dance_loop")
        self.assertEqual(bnd.lib_state_name("as_lib_kay_hit_b"), "lib_kay_hit_b")
        self.assertEqual(bnd.normalize_mode("mouse.near"), "mouse.near")
        self.assertEqual(bnd.normalize_mode("что-то своё"), "manual")
        self.assertEqual(bnd.slot_for_mode("bored"), "")
        self.assertEqual(bnd.slot_for_mode("greet"), "greet")
        self.assertEqual(bnd.slot_for_mode("drag"), "drag")
        when, _ = bnd.normalize_when({"on_bored": True, "bored_rate": 0.3})
        self.assertEqual(bnd.mode_for_clip(when, ""), "bored")
        when_m, _ = bnd.normalize_when({"music": ["slow"]})
        self.assertEqual(bnd.mode_for_clip(when_m, ""), "music")
        self.assertEqual(bnd.mode_for_clip(when_m, "mouse.near"), "mouse.near")  # слот важнее when
        self.assertEqual(bnd.mode_for_clip(bnd.default_when(), ""), "manual")
        docs = bnd.studio_slots_doc()
        ids = [d["id"] for d in docs]
        for mode in ("manual", "bored", "music", "greet", "mouse.near", "mouse.shake", "life.morning", "life.back", "life.evening", "life.night", "drag", "custom"):
            self.assertIn(mode, ids)
        needs = {d["id"]: d["needs_base"] for d in docs}
        self.assertFalse(needs["greet"])
        self.assertFalse(needs["bored"])
        self.assertTrue(needs["mouse.near"])
        self.assertTrue(needs["drag"])
        self.assertEqual(bnd.badges_for(when_m, "mouse.near"), ["курсор на ней"])
        self.assertIn("от скуки", bnd.badges_for(when, "")[0])

    def test_preview_loop_block(self):
        body = self.build([clip("as_lib_loop", loop=False, fade=0.5, anim="LoopAnim")], base=BASE, preview_state="as_lib_loop")
        # старый вызов без preview_loop — один раз, затем idle (совместимость)
        data = tomllib.loads(BASE + "\n" + body + "\n")
        self.assertFalse(data["states"]["greet"]["loop"])
        self.assertEqual(data["states"]["greet"]["transitions"][0], {"on": "clip_finished", "to": "idle"})
        # зацикленный показ: клип и greet loop=true, перехода clip_finished нет
        from animlib import bindings as b2
        loop_body = b2.build_block(
            [{"state": "as_lib_loop", "title": "Цикл", "file": "clips/anim-library/loop.glb", "source": "LoopAnim", "loop": False, "fade": 0.5, "when": b2.default_when(), "pack_title": "P"}],
            base_text=BASE, period="day", preview_state="as_lib_loop", preview_loop=True,
        )
        data_loop = tomllib.loads(BASE + "\n" + loop_body + "\n")
        greet = data_loop["states"]["greet"]
        self.assertTrue(greet["loop"])
        self.assertEqual(greet["clip"], "as_lib_loop")
        self.assertEqual(greet["transitions"], [{"on": "dragged", "to": "drag"}])
        my_clip = [c for c in data_loop["clips"] if c["name"] == "as_lib_loop"][0]
        self.assertTrue(my_clip["loop"])
        self.assertTrue(data_loop["states"]["as_lib_loop"]["loop"])
        self.assertEqual(data_loop["states"]["as_lib_loop"]["transitions"], [{"on": "dragged", "to": "drag"}])

    def test_greet_binding_in_normal_block_and_preview_override(self):
        c = clip("as_lib_wave", loop=False, fade=0.4, when=None)
        c["slot"] = "greet"
        body = self.build([c])
        data = tomllib.loads(BASE + "\n" + body + "\n")
        greet = data["states"]["greet"]
        self.assertEqual(greet["merge"], "replace")
        self.assertEqual(greet["clip"], "as_lib_wave")
        self.assertFalse(greet["loop"])
        self.assertEqual(greet["fade"], 0.4)
        self.assertEqual(greet["transitions"][0], {"on": "clip_finished", "to": "idle"})
        # показ другого клипа заменяет greet на время показа, таблица не дублируется
        other = clip("as_lib_dance", loop=True)
        preview_body = bnd.build_block([c, other], base_text=BASE, period="day", preview_state="as_lib_dance", preview_loop=True)
        data_prev = tomllib.loads(BASE + "\n" + preview_body + "\n")
        self.assertEqual(data_prev["states"]["greet"]["clip"], "as_lib_dance")
        self.assertTrue(data_prev["states"]["greet"]["loop"])

    def test_build_character_block(self):
        base_pack = "\n".join([
            '[animpack]', 'kind = "vrm"', '[[clips]]', 'name = "idle_breathe"', 'file = "builtin:nayu-anims/idle_breathe.fbx"', "",
            "[states.idle]", 'pick = "random"', "", "[states.drag]", 'clip = "drag"', "loop = true", "",
        ])
        body = bnd.build_character_block([
            {"state": "lib_ual_dance_loop", "title": "Танец", "file": "clips/anim-library/lib_ual_dance_loop.glb", "source": "Dance_Loop", "fade": 0.35},
            {"state": "lib_vu_wave", "title": "Машет", "file": "clips/anim-library/lib_vu_wave.glb", "source": "wave", "fade": 0.5},
        ], base_text=base_pack)
        text = base_pack + "\n" + body + "\n"
        data = tomllib.loads(text)
        self.assertNotIn("as_lib_ual_dance_loop", data["states"])
        st = data["states"]["lib_ual_dance_loop"]
        self.assertEqual(st["clip"], "lib_ual_dance_loop")
        self.assertFalse(st["loop"])
        self.assertEqual(st["fade"], 0.35)
        self.assertEqual(st["transitions"], [{"on": "clip_finished", "to": "idle"}, {"on": "dragged", "to": "drag"}])
        clip_row = [c for c in data["clips"] if c["name"] == "lib_vu_wave"][0]
        self.assertEqual(clip_row["file"], "clips/anim-library/lib_vu_wave.glb")
        self.assertEqual(clip_row["source"], "wave")
        self.assertFalse(clip_row["loop"])
        # в блоке персонажа нет вариантов idle/dance и нет greet
        self.assertNotIn("variants", body)
        self.assertNotIn("[states.greet]", body)


class SpeedRangeTests(unittest.TestCase):
    """Скорость 0.25–2.0: не отбрасывается и попадает в блок (T4)."""

    BASE = "\n".join([
        '[animpack]', 'kind = "vrm"', '[[clips]]', 'name = "idle_breathe"', 'file = "builtin:nayu-anims/idle_breathe.fbx"', "",
        "[states.idle]", 'pick = "random"', "", "[states.drag]", 'clip = "drag"', "loop = true", "",
    ])

    def test_clamp_speed_range(self):
        self.assertEqual(bnd.clamp_speed(0.25), 0.25)
        self.assertEqual(bnd.clamp_speed(2.0), 2.0)
        self.assertEqual(bnd.clamp_speed(1.5), 1.5)
        self.assertEqual(bnd.clamp_speed(0.1), 0.25)
        self.assertEqual(bnd.clamp_speed(5), 2.0)
        self.assertEqual(bnd.clamp_speed("плохо"), 1.0)
        self.assertEqual(bnd.clamp_speed(None), 1.0)

    def test_lib_block_writes_speed_from_studio(self):
        lines = bnd.lib_block_lines(
            [{"state": "as_lib_slow", "title": "Медленный", "file": "clips/anim-library/slow.glb", "loop": False, "fade": 0.35},
             {"state": "as_lib_fast", "title": "Быстрый", "file": "clips/anim-library/fast.glb", "loop": True, "fade": 0.35},
             {"state": "as_lib_norm", "title": "Обычный", "file": "clips/anim-library/norm.glb", "loop": True, "fade": 0.35}],
            speed_of=lambda s: {"as_lib_slow": 0.25, "as_lib_fast": 2.0}.get(s, 1.0),
            base_states={"idle", "drag"},
        )
        body = "\n".join(lines)
        data = tomllib.loads(self.BASE + "\n" + body + "\n")
        rows = {c["name"]: c for c in data["clips"]}
        self.assertEqual(rows["as_lib_slow"]["speed"], 0.25)
        self.assertEqual(rows["as_lib_fast"]["speed"], 2.0)
        self.assertNotIn("speed", rows["as_lib_norm"])
        # состояние остаётся без своего speed, чтобы скорость не перемножалась
        self.assertNotIn("speed", data["states"]["as_lib_slow"])

    def test_build_block_speed_clamped_through_speed_of(self):
        clip = {"state": "as_lib_slow", "title": "Медленный", "file": "clips/anim-library/slow.glb", "loop": False, "fade": 0.35}
        body = bnd.build_block([clip], base_text=self.BASE, period="day", speed_of=lambda s: 9.0)
        data = tomllib.loads(self.BASE + "\n" + body + "\n")
        row = [c for c in data["clips"] if c["name"] == "as_lib_slow"][0]
        self.assertEqual(row["speed"], 2.0)

    def test_character_block_writes_speed_for_command_state(self):
        body = bnd.build_character_block([
            {"state": "lib_slow", "title": "Медленный", "file": "clips/anim-library/lib_slow.glb", "fade": 0.35, "speed": 0.5},
        ], base_text=self.BASE)
        data = tomllib.loads(self.BASE + "\n" + body + "\n")
        row = [c for c in data["clips"] if c["name"] == "lib_slow"][0]
        self.assertEqual(row["speed"], 0.5)


if __name__ == "__main__":
    unittest.main()
