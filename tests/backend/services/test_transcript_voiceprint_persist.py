import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.database import Base
from backend.app.models.transcript import SpeakerRoleMap
from backend.app.models.voiceprint import Voiceprint
from backend.app.services.transcript_service import save_audio_timeline_sync


class TranscriptVoiceprintPersistTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.s = Session(self.engine)

    def tearDown(self):
        self.s.close()

    def test_persists_source_and_score(self):
        audio_result = {
            "segments": [],
            "speaker_role_map": {"S0": "doctor", "S1": "nurse"},
            "speaker_sources": {"S0": "voiceprint", "S1": "auto"},
            "speaker_scores": {"S0": 0.82},
            "speaker_voiceprints": {},
        }
        save_audio_timeline_sync(self.s, 5, audio_result)
        self.s.commit()
        s0 = self.s.query(SpeakerRoleMap).filter_by(exam_id=5, speaker="S0").one()
        self.assertEqual(s0.source, "voiceprint")
        self.assertAlmostEqual(s0.score, 0.82, places=4)
        self.assertEqual(s0.suggested_role, "doctor")

    def test_auto_enroll_on_manual_source(self):
        audio_result = {
            "segments": [],
            "speaker_role_map": {"S0": "driver"},
            "speaker_sources": {"S0": "manual"},
            "speaker_scores": {},
            "speaker_voiceprints": {"S0": [1.0, 0.0, 0.0]},
        }
        save_audio_timeline_sync(self.s, 6, audio_result)
        self.s.commit()
        # 人工确认的 speaker 应被回灌进声纹库
        self.assertEqual(self.s.query(Voiceprint).filter_by(role="driver").count(), 1)

    def test_no_enroll_when_not_manual(self):
        audio_result = {
            "segments": [],
            "speaker_role_map": {"S0": "doctor"},
            "speaker_sources": {"S0": "voiceprint"},
            "speaker_scores": {"S0": 0.9},
            "speaker_voiceprints": {"S0": [1.0, 0.0]},
        }
        save_audio_timeline_sync(self.s, 7, audio_result)
        self.s.commit()
        self.assertEqual(self.s.query(Voiceprint).count(), 0)


if __name__ == "__main__":
    unittest.main()
