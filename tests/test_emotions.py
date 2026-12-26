"""Тесты эмоций и безопасной мимики (раздел 6 ТЗ)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _util  # noqa: E402
from animlib import emotions, vrm  # noqa: E402


class VrmParseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="anlib_vrm_")
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return path

    def test_vrm1_presets_and_eye_channels(self):
        info = vrm.inspect_model(self.write("a.vrm", _util.make_vrm1_glb()))
        self.assertTrue(info.is_vrm)
        self.assertEqual(info.vrm_version, "1.0")
        self.assertEqual(info.error, "")
        names = {m.name for m in info.usable_morphs}
        self.assertTrue({"happy", "angry", "sad", "surprised", "Smile_Wide"} <= names)
        self.assertNotIn("blink", names)
        self.assertNotIn("blinkLeft", names)
        self.assertNotIn("lookUp", names)
        self.assertNotIn("aa", names)
        eyes = {m.name for m in info.eye_morphs}
        self.assertEqual(eyes, {"blink", "blinkLeft", "lookUp"})

    def test_vrm1_map_uses_presets_and_reports_missing(self):
        info = vrm.inspect_model(self.write("a.vrm", _util.make_vrm1_glb()))
        morph_map = emotions.build_morph_map(info)
        self.assertEqual(morph_map["happy"]["morph"], "happy")
        self.assertEqual(morph_map["happy"]["source"], "preset")
        self.assertEqual(morph_map["angry"]["morph"], "angry")
        self.assertEqual(morph_map["sad"]["morph"], "sad")
        self.assertEqual(morph_map["surprised"]["morph"], "surprised")
        self.assertIsNone(morph_map["relaxed"]["morph"])  # relaxed нет в синтетической модели
        self.assertIn("Спокойствие", morph_map["relaxed"]["reason"])

    def test_vrm0_map_joy_sorrow_fun(self):
        info = vrm.inspect_model(self.write("b.vrm", _util.make_vrm0_glb()))
        self.assertTrue(info.is_vrm)
        self.assertEqual(info.vrm_version, "0.x")
        morph_map = emotions.build_morph_map(info)
        self.assertEqual(morph_map["happy"]["morph"], "Joy")
        self.assertEqual(morph_map["happy"]["source"], "preset")
        self.assertEqual(morph_map["angry"]["morph"], "Angry")
        self.assertEqual(morph_map["sad"]["morph"], "Sorrow")
        self.assertEqual(morph_map["relaxed"]["morph"], "Fun")
        self.assertEqual(morph_map["surprised"]["morph"], "Surprised")  # своя группа с именем пресета
        usable = {m.name for m in info.usable_morphs}
        self.assertIn("Brows up", usable)
        self.assertNotIn("Blink", usable)
        self.assertNotIn("LookUp", usable)
        self.assertNotIn("A", usable)
        self.assertNotIn("Neutral", usable)

    def test_non_vrm_glb_and_fbx(self):
        info = vrm.inspect_model(self.write("model.glb", _util.make_anim_glb([("Idle", 1.0)])))
        self.assertTrue(info.exists)
        self.assertFalse(info.is_vrm)
        self.assertIn("не VRM", info.error)
        morph_map = emotions.build_morph_map(info)
        self.assertTrue(all(entry["morph"] is None for entry in morph_map.values()))
        self.assertIn("не VRM", morph_map["happy"]["reason"])
        info = vrm.inspect_model(self.write("model.fbx", b"Kaydara FBX Binary  \x00"))
        self.assertFalse(info.is_vrm)
        self.assertIn("fbx", info.error)

    def test_missing_or_broken_model(self):
        info = vrm.inspect_model(self.dir / "nope.vrm")
        self.assertFalse(info.exists)
        self.assertFalse(info.is_vrm)
        self.assertTrue(info.error)
        info = vrm.inspect_model(self.write("broken.vrm", b"not a glb"))
        self.assertTrue(info.exists)
        self.assertFalse(info.is_vrm)
        self.assertIn("VRM", info.error)
        info = vrm.inspect_model(None)
        self.assertFalse(info.exists)

    def test_model_signature_changes_with_content(self):
        a = self.write("one.vrm", _util.make_vrm1_glb())
        sig1 = vrm.model_signature("sameko", "model.vrm", a)
        sig2 = vrm.model_signature("sameko", "model.vrm", a)
        self.assertEqual(sig1, sig2)
        b = self.write("two.vrm", _util.make_vrm0_glb())
        self.assertNotEqual(sig1, vrm.model_signature("sameko", "model.vrm", b))

    def test_real_models_if_present(self):
        base = Path(r"C:\Users\1\AppData\Roaming\astra\astra\config\companion\pack\characters")
        sameko = base / "sameko" / "model.vrm"
        if sameko.is_file():
            info = vrm.inspect_model(sameko)
            self.assertTrue(info.is_vrm)
            self.assertEqual(info.vrm_version, "1.0")
            morph_map = emotions.build_morph_map(info)
            self.assertEqual({e: morph_map[e]["morph"] for e in vrm.EMOTIONS}, {
                "happy": "happy", "angry": "angry", "sad": "sad", "relaxed": "relaxed", "surprised": "surprised",
            })
            eye = {m.name for m in info.eye_morphs}
            self.assertTrue({"blink", "blinkLeft", "blinkRight", "lookUp", "lookDown", "lookLeft", "lookRight"} <= eye)
            self.assertNotIn("happy", eye)
        calmelo = base / "calmelo" / "model.vrm"
        if calmelo.is_file():
            info = vrm.inspect_model(calmelo)
            self.assertTrue(info.is_vrm)
            self.assertEqual(info.vrm_version, "0.x")
            morph_map = emotions.build_morph_map(info)
            self.assertEqual(morph_map["happy"]["morph"], "Joy")
            self.assertEqual(morph_map["sad"]["morph"], "Sorrow")
            self.assertEqual(morph_map["relaxed"]["morph"], "Fun")
            self.assertEqual(morph_map["surprised"]["morph"], "Surprised")
        miku = base / "miku" / "model.vrm"
        if miku.is_file():
            info = vrm.inspect_model(miku)
            self.assertTrue(info.is_vrm)
            morph_map = emotions.build_morph_map(info)
            self.assertEqual(morph_map["surprised"]["morph"], "Surprised")
            eye = {m.name for m in info.eye_morphs}
            self.assertTrue({"Blink", "Blink_L", "Blink_R", "LookUp"} <= eye)


class PlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="anlib_plan_")
        path = Path(cls.tmp.name) / "model.vrm"
        path.write_bytes(_util.make_vrm1_glb())
        cls.vrm1 = vrm.inspect_model(path)
        path0 = Path(cls.tmp.name) / "model0.vrm"
        path0.write_bytes(_util.make_vrm0_glb())
        cls.vrm0 = vrm.inspect_model(path0)
        cls.non_vrm = vrm.inspect_model(Path(cls.tmp.name) / "model.glb")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_face_plan_uses_weight_and_delta_from_rest(self):
        plan = emotions.plan_emotion("happy", self.vrm1, {"weight": 0.6, "timeout": 4.0, "rest": {"happy": 0.2}})
        self.assertEqual(plan["mode"], "face")
        self.assertIsNone(plan["message"])
        self.assertEqual(plan["morph"], "happy")
        self.assertEqual(plan["rest"], 0.2)
        self.assertEqual(plan["target"], 0.6)
        self.assertEqual(plan["delta"], 0.4)
        self.assertEqual(plan["final"], 0.6)
        self.assertEqual(plan["fade"], 0.25)
        self.assertTrue(0.2 <= plan["fade"] <= 0.3)
        self.assertEqual(plan["layer"]["priority"], 10)
        self.assertEqual(plan["eye_touched"], [])
        self.assertEqual(plan["max_layers"], 2)
        self.assertEqual(plan["layer"]["rest"], 0.2)
        self.assertEqual(plan["layer"]["delta"], 0.4)

    def test_negative_delta_when_rest_higher_than_target(self):
        plan = emotions.plan_emotion("happy", self.vrm1, {"weight": 0.5, "rest": {"happy": 0.9}})
        self.assertEqual(plan["delta"], -0.4)
        self.assertEqual(plan["final"], 0.5)

    def test_weight_clamped_0_4_to_0_8(self):
        for given, expected in ((0.1, 0.4), (0.4, 0.4), (0.6, 0.6), (0.8, 0.8), (1.5, 0.8), ("плохо", 0.6), (None, 0.6)):
            self.assertEqual(emotions.clamp_weight(given), expected, given)
        plan = emotions.plan_emotion("happy", self.vrm1, {"weight": 0.99})
        self.assertEqual(plan["target"], 0.8)
        self.assertEqual(emotions.plan_emotion("happy", self.vrm1, {"weight": 0.05})["target"], 0.4)

    def test_fade_clamped_0_2_to_0_3(self):
        self.assertEqual(emotions.clamp_fade(0.01), 0.2)
        self.assertEqual(emotions.clamp_fade(1.0), 0.3)
        self.assertEqual(emotions.clamp_fade(0.25), 0.25)
        self.assertEqual(emotions.clamp_fade("плохо"), 0.25)

    def test_timeout_clamped(self):
        self.assertEqual(emotions.clamp_timeout(0), 1.0)
        self.assertEqual(emotions.clamp_timeout(100), 30.0)
        self.assertEqual(emotions.clamp_timeout("x"), 4.0)

    def test_fallback_pose_and_icon_with_exact_message(self):
        for emotion in vrm.EMOTIONS:
            for model in (self.non_vrm, self.vrm1 if emotion == "relaxed" else None):
                if model is None:
                    continue
                plan = emotions.plan_emotion(emotion, model, {})
                self.assertEqual(plan["mode"], "pose_icon")
                self.assertEqual(plan["message"], "на этой модели лицо не покажет, покажу позой и значком")
                self.assertIsNone(plan["morph"])
                self.assertTrue(plan["reason"])
                fb = plan["fallback"]
                self.assertEqual(fb["pose_key"], emotions.FALLBACK_POSE[emotion][0])
                self.assertEqual(fb["icon_key"], emotions.FALLBACK_ICON[emotion])
                self.assertTrue(fb["icon_title"])
                self.assertTrue(fb["pose_title"])

    def test_custom_morph_binding_profile(self):
        morph_map = emotions.build_morph_map(self.vrm1, {"happy": "Smile_Wide"})
        self.assertEqual(morph_map["happy"]["morph"], "Smile_Wide")
        self.assertEqual(morph_map["happy"]["source"], "profile")
        plan = emotions.plan_emotion("happy", self.vrm1, {"morph_map": {"happy": "Smile_Wide"}, "weight": 0.7})
        self.assertEqual(plan["mode"], "face")
        self.assertEqual(plan["morph"], "Smile_Wide")
        self.assertEqual(plan["target"], 0.7)

    def test_eye_morph_in_profile_is_refused(self):
        morph_map = emotions.build_morph_map(self.vrm1, {"happy": "blink"})
        self.assertIsNone(morph_map["happy"]["morph"])
        self.assertIn("канал глаз", morph_map["happy"]["reason"])
        plan = emotions.plan_emotion("happy", self.vrm1, {"morph_map": {"happy": "blink"}})
        self.assertEqual(plan["mode"], "pose_icon")
        self.assertEqual(plan["eye_touched"], [])

    def test_pose_sentinel_and_unknown_morph(self):
        morph_map = emotions.build_morph_map(self.vrm1, {"happy": "__pose__", "sad": "НетТакого"})
        self.assertIsNone(morph_map["happy"]["morph"])
        self.assertIn("поза и значок", morph_map["happy"]["reason"])
        self.assertIsNone(morph_map["sad"]["morph"])
        self.assertIn("не найден", morph_map["sad"]["reason"])

    def test_unknown_emotion_raises(self):
        with self.assertRaises(ValueError):
            emotions.plan_emotion("злость", self.vrm1, {})

    def test_map_has_all_five_emotions(self):
        plan = emotions.plan_emotion("happy", self.vrm0, {})
        self.assertEqual(set(plan["map"].keys()), set(vrm.EMOTIONS))
        happy = emotions.plan_emotion("happy", self.vrm0, {})
        self.assertEqual(happy["morph"], "Joy")
        sad = emotions.plan_emotion("sad", self.vrm0, {})
        self.assertEqual(sad["morph"], "Sorrow")


class SchedulerTests(unittest.TestCase):
    def make(self):
        sched = emotions.EmotionScheduler(weight=0.6, timeout=4.0)
        sched.on_model_changed("model-a", rest={}, eye_morphs=["blink", "lookUp"])
        return sched

    def test_layer_weights_and_fade_clamped(self):
        sched = self.make()
        layer = sched.trigger("happy", {"happy": 0.99}, now=100.0, fade=2.0)
        self.assertEqual(layer.morphs, {"happy": 0.8})
        self.assertEqual(layer.fade, 0.3)
        layer = sched.trigger("happy", {"happy": 0.0}, now=100.0, fade=0.0)
        self.assertEqual(layer.morphs, {"happy": 0.4})
        self.assertEqual(layer.fade, 0.2)

    def test_eye_channels_never_triggered(self):
        sched = self.make()
        self.assertIsNone(sched.trigger("happy", {"blink": 0.7}, now=100.0))
        self.assertIsNone(sched.trigger("happy", {"Blink": 0.7, "LOOKUP": 0.5}, now=100.0))
        layer = sched.trigger("happy", {"happy": 0.6, "lookUp": 0.9, "blink": 0.9}, now=100.0)
        self.assertEqual(layer.morphs, {"happy": 0.6})

    def test_max_two_layers_lowest_priority_evicted(self):
        sched = self.make()
        sched.trigger("sad", {"sad": 0.5}, now=1.0, priority=5)
        sched.trigger("happy", {"happy": 0.6}, now=2.0, priority=10)
        self.assertEqual(sched.current_plan(2.0)["active_count"], 2)
        sched.trigger("angry", {"angry": 0.7}, now=3.0, priority=8)
        plan = sched.current_plan(3.0)
        self.assertEqual(plan["active_count"], 2)
        self.assertEqual({l["emotion"] for l in plan["layers"]}, {"happy", "angry"})
        self.assertEqual(plan["max_layers"], 2)
        # Третий с меньшим приоритетом не вытесняет старших.
        sched.trigger("surprised", {"surprised": 0.5}, now=4.0, priority=1)
        plan = sched.current_plan(4.0)
        self.assertEqual(plan["active_count"], 2)
        self.assertEqual({l["emotion"] for l in plan["layers"]}, {"happy", "angry"})

    def test_higher_priority_layer_wins_same_morph(self):
        sched = self.make()
        sched.trigger("happy", {"morph_x": 0.4}, now=1.0, priority=5, name="low")
        sched.trigger("surprised", {"morph_x": 0.8}, now=2.0, priority=10, name="high")
        plan = sched.current_plan(2.0)
        self.assertEqual(len(plan["morphs"]), 1)
        entry = plan["morphs"][0]
        self.assertEqual(entry["morph"], "morph_x")
        self.assertEqual(entry["target"], 0.8)
        self.assertEqual(entry["layer"], "high")
        self.assertEqual(entry["fade"], 0.25)

    def test_same_name_replaces_layer(self):
        sched = self.make()
        sched.trigger("happy", {"happy": 0.5}, now=1.0)
        sched.trigger("happy", {"happy": 0.7}, now=2.0)
        self.assertEqual(sched.current_plan(2.0)["active_count"], 1)
        self.assertEqual(sched.current_plan(2.0)["morphs"][0]["target"], 0.7)

    def test_timeout_returns_to_neutral(self):
        sched = self.make()
        sched.trigger("happy", {"happy": 0.6}, now=10.0, timeout=4.0)
        tick = sched.tick(now=13.9)
        self.assertFalse(tick["neutral"])
        self.assertEqual(tick["expired"], 0)
        tick = sched.tick(now=14.0)
        self.assertTrue(tick["neutral"])
        self.assertEqual(tick["expired"], 1)
        self.assertEqual(tick["event"], "neutral_after_timeout")
        self.assertEqual(sched.layers, [])
        self.assertIsNone(sched.active_emotion)
        plan = sched.current_plan(14.0)
        self.assertEqual(plan["morphs"], [])
        self.assertTrue(plan["neutral"])

    def test_return_to_neutral(self):
        sched = self.make()
        sched.on_model_changed("model-a", rest={"happy": 0.1}, eye_morphs=["blink"])
        sched.trigger("happy", {"happy": 0.7}, now=1.0)
        result = sched.return_to_neutral(now=2.0)
        self.assertTrue(result["neutral"])
        self.assertTrue(result["was_active"])
        self.assertEqual(sched.layers, [])
        self.assertEqual(sched.current_plan(2.0)["morphs"], [])

    def test_delta_from_rest_in_plan(self):
        sched = self.make()
        sched.on_model_changed("model-a", rest={"happy": 0.25}, eye_morphs=[])
        sched.trigger("happy", {"happy": 0.65}, now=1.0)
        entry = sched.current_plan(1.0)["morphs"][0]
        self.assertEqual(entry["rest"], 0.25)
        self.assertEqual(entry["target"], 0.65)
        self.assertEqual(entry["delta"], 0.4)
        self.assertEqual(entry["final"], 0.65)

    def test_model_change_resets_layers_rest_and_eyes(self):
        sched = self.make()
        sched.on_model_changed("model-a", rest={"happy": 0.2}, eye_morphs=["blink"])
        sched.trigger("happy", {"happy": 0.6}, now=1.0)
        self.assertEqual(len(sched.layers), 1)
        changed = sched.on_model_changed("model-b", rest={"sad": 0.1}, eye_morphs=["Joy"])
        self.assertTrue(changed)
        self.assertEqual(sched.layers, [])
        self.assertIsNone(sched.active_emotion)
        self.assertEqual(sched.rest, {"sad": 0.1})
        self.assertEqual(sched.model_key, "model-b")
        # Новые каналы глаз (в другой модели это имя морфа) тоже не трогаются.
        sched.on_model_changed("model-b", rest={"sad": 0.1}, eye_morphs=["Joy"])
        self.assertIsNone(sched.trigger("happy", {"Joy": 0.7}, now=2.0))

    def test_trigger_from_plan(self):
        tmp = tempfile.TemporaryDirectory(prefix="anlib_sched_")
        try:
            path = Path(tmp.name) / "m.vrm"
            path.write_bytes(_util.make_vrm1_glb())
            info = vrm.inspect_model(path)
            sched = self.make()
            sched.on_model_changed("k", rest={}, eye_morphs=[m.name for m in info.eye_morphs])
            plan = emotions.plan_emotion("happy", info, {"weight": 0.55}, now=5.0)
            layer = sched.trigger_from_plan("happy", plan, now=5.0)
            self.assertIsNotNone(layer)
            entry = sched.current_plan(5.0)["morphs"][0]
            self.assertEqual(entry["morph"], "happy")
            self.assertEqual(entry["target"], 0.55)
            self.assertEqual(entry["expires_in"], 4.0)
            # План-заглушка (поза и значок) слой не создаёт.
            fallback = emotions.plan_emotion("relaxed", info, {}, now=6.0)
            self.assertEqual(fallback["mode"], "pose_icon")
            self.assertIsNone(sched.trigger_from_plan("relaxed", fallback, now=6.0))
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
