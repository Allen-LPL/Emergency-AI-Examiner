import unittest

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from backend.app.database import Base
from backend.app.models.voiceprint import Voiceprint
from backend.app.models.transcript import SpeakerRoleMap


class VoiceprintModelTests(unittest.TestCase):
    def setUp(self):
        # 内存 sqlite 建全表, 只验证 schema 结构
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)

    def test_voiceprints_table_columns(self):
        cols = {c["name"] for c in inspect(self.engine).get_columns("voiceprints")}
        self.assertTrue(
            {"id", "role", "embedding", "source_exam_id",
             "source_speaker", "num_samples", "created_at", "updated_at"} <= cols
        )

    def test_speaker_role_maps_has_voiceprint_columns(self):
        cols = {c["name"] for c in inspect(self.engine).get_columns("speaker_role_maps")}
        self.assertTrue({"score", "suggested_role", "locked"} <= cols)

    def test_can_insert_voiceprint_row(self):
        with Session(self.engine) as s:
            s.add(Voiceprint(role="doctor", embedding="[0.1,0.2]",
                             source_exam_id=1, source_speaker="SPEAKER_00",
                             num_samples=1))
            s.commit()
            self.assertEqual(s.query(Voiceprint).count(), 1)


if __name__ == "__main__":
    unittest.main()
