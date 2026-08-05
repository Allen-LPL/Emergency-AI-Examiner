import unittest

from ai_engine.config import AIEngineConfig


class VoiceprintConfigTests(unittest.TestCase):
    def test_voiceprint_defaults(self):
        c = AIEngineConfig()
        self.assertFalse(c.enable_voiceprint)
        self.assertEqual(c.voiceprint_model, "iic/speech_campplus_sv_zh-cn_16k-common")
        self.assertEqual(c.voiceprint_threshold, 0.5)
        self.assertEqual(c.voiceprint_merge_threshold, 0.85)
        self.assertEqual(c.voiceprint_min_seconds, 3.0)


if __name__ == "__main__":
    unittest.main()
