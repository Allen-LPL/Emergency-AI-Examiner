import unittest
from unittest.mock import MagicMock

from backend.app.tasks.exam_task import build_pipeline_voiceprint_args


class ExamTaskVoiceprintWiringTests(unittest.TestCase):
    def test_build_args_reads_snapshot_and_manual_map(self):
        db = MagicMock()
        # patch 两个 loader 通过传入的可调用注入
        snapshot = [{"role": "doctor", "embedding": [1.0]}]
        manual = {"S0": "doctor"}
        args = build_pipeline_voiceprint_args(
            db, exam_id=9,
            _load_snapshot=lambda d: snapshot,
            _load_manual=lambda d, e: manual,
        )
        self.assertEqual(args["voiceprint_library"], snapshot)
        self.assertEqual(args["manual_speaker_role_map"], manual)


if __name__ == "__main__":
    unittest.main()
