import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.database import Base
from backend.app.models.transcript import SpeakerRoleMap
from backend.app.models.voiceprint import Voiceprint
from backend.app.services.voiceprint_service import (
    enroll_voiceprint,
    load_library_snapshot,
    load_manual_role_map,
)


class VoiceprintServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.s = Session(self.engine)

    def tearDown(self):
        self.s.close()

    def test_enroll_new_then_snapshot(self):
        enroll_voiceprint(self.s, [1.0, 0.0], "doctor", 1, "SPEAKER_00")
        self.s.commit()
        snap = load_library_snapshot(self.s)
        self.assertEqual(len(snap), 1)
        self.assertEqual(snap[0]["role"], "doctor")

    def test_enroll_merges_same_person(self):
        enroll_voiceprint(self.s, [1.0, 0.0], "doctor", 1, "S0")
        self.s.commit()
        # 几乎相同向量 (cos≈1 > 0.85) → 合并, 不新增
        enroll_voiceprint(self.s, [0.99, 0.01], "doctor", 2, "S0")
        self.s.commit()
        rows = self.s.query(Voiceprint).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].num_samples, 2)

    def test_enroll_new_when_dissimilar(self):
        enroll_voiceprint(self.s, [1.0, 0.0], "doctor", 1, "S0")
        enroll_voiceprint(self.s, [0.0, 1.0], "doctor", 2, "S1")  # 正交, 不同人
        self.s.commit()
        self.assertEqual(self.s.query(Voiceprint).count(), 2)

    def test_load_library_snapshot_skips_malformed_embedding_row(self):
        # 脏数据: embedding 不是合法 JSON, 应被跳过而不是抛异常
        self.s.add(Voiceprint(role="doctor", embedding="not-json", num_samples=1))
        self.s.commit()
        snap = load_library_snapshot(self.s)
        self.assertEqual(snap, [])

    def test_load_manual_role_map(self):
        self.s.add(SpeakerRoleMap(exam_id=7, speaker="S0", role="doctor", source="manual"))
        self.s.add(SpeakerRoleMap(exam_id=7, speaker="S1", role="nurse", source="auto"))
        self.s.commit()
        m = load_manual_role_map(self.s, 7)
        self.assertEqual(m, {"S0": "doctor"})


if __name__ == "__main__":
    unittest.main()
