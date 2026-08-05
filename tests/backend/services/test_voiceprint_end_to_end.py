import unittest

import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ai_engine.audio.voiceprint import l2_normalize, match_speakers
from backend.app.database import Base
from backend.app.services.transcript_service import save_audio_timeline_sync
from backend.app.services.voiceprint_service import load_library_snapshot


class VoiceprintEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.s = Session(self.engine)

    def tearDown(self):
        self.s.close()

    def test_cold_start_then_enroll_then_hit(self):
        voice = l2_normalize(np.array([0.2, 0.5, 0.83], dtype=np.float32)).tolist()

        # 冷启动: 库空 → 无建议
        self.assertEqual(match_speakers({"S0": np.array(voice)}, load_library_snapshot(self.s), 0.5), {})

        # 第 1 场: 人工确认 S0=doctor → 自动回灌
        save_audio_timeline_sync(self.s, 1, {
            "segments": [],
            "speaker_role_map": {"S0": "doctor"},
            "speaker_sources": {"S0": "manual"},
            "speaker_scores": {},
            "speaker_voiceprints": {"S0": voice},
        })
        self.s.commit()

        # 第 2 场: 同人声纹 → 快照匹配应命中 doctor
        snapshot = load_library_snapshot(self.s)
        out = match_speakers({"S0": np.array(voice)}, snapshot, 0.5)
        self.assertIn("S0", out)
        self.assertEqual(out["S0"][0], "doctor")
        self.assertGreaterEqual(out["S0"][1], 0.99)


if __name__ == "__main__":
    unittest.main()
