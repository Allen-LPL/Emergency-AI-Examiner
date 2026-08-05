import unittest

from ai_engine.audio.role_binder import SpeakerRoleBinder
from ai_engine.audio.types import (
    SEGMENT_TYPE_MEDICAL_COMMAND,
    SpeechSegment,
)


def _seg(speaker, seg_type):
    return SpeechSegment(start=0.0, end=1.0, speaker=speaker, segment_type=seg_type)


class RoleBinderVoiceprintTests(unittest.TestCase):
    def test_manual_beats_voiceprint(self):
        binder = SpeakerRoleBinder()
        segs = [_seg("SPEAKER_00", SEGMENT_TYPE_MEDICAL_COMMAND)]
        roles = binder.bind(
            segs,
            manual_map={"SPEAKER_00": "nurse"},
            voiceprint_map={"SPEAKER_00": ("doctor", 0.9)},
        )
        self.assertEqual(roles["SPEAKER_00"], "nurse")
        self.assertEqual(binder.last_sources["SPEAKER_00"], "manual")

    def test_voiceprint_beats_content_inference(self):
        binder = SpeakerRoleBinder()
        # 内容会把 SPEAKER_00 判为 doctor, 但声纹说是 driver → 取声纹
        segs = [_seg("SPEAKER_00", SEGMENT_TYPE_MEDICAL_COMMAND)]
        roles = binder.bind(
            segs,
            voiceprint_map={"SPEAKER_00": ("driver", 0.8)},
        )
        self.assertEqual(roles["SPEAKER_00"], "driver")
        self.assertEqual(binder.last_sources["SPEAKER_00"], "voiceprint")
        self.assertAlmostEqual(binder.last_scores["SPEAKER_00"], 0.8, places=4)

    def test_contested_role_goes_to_higher_score(self):
        # 两个 speaker 都最佳匹配 doctor, 且低分 (0.6) 的在 dict 中排在高分 (0.9) 前面;
        # 应按分数降序处理, 让 0.9 的 speaker 赢得 doctor, 0.6 的落回内容推断/兜底
        binder = SpeakerRoleBinder()
        segs = [
            _seg("SPEAKER_00", SEGMENT_TYPE_MEDICAL_COMMAND),
            _seg("SPEAKER_01", None),
        ]
        roles = binder.bind(
            segs,
            voiceprint_map={
                "SPEAKER_00": ("doctor", 0.6),
                "SPEAKER_01": ("doctor", 0.9),
            },
        )
        self.assertEqual(roles["SPEAKER_01"], "doctor")
        self.assertEqual(binder.last_sources["SPEAKER_01"], "voiceprint")
        self.assertNotEqual(roles["SPEAKER_00"], "doctor")

    def test_falls_back_to_content_when_no_voiceprint(self):
        binder = SpeakerRoleBinder()
        segs = [_seg("SPEAKER_00", SEGMENT_TYPE_MEDICAL_COMMAND)]
        roles = binder.bind(segs)
        self.assertEqual(roles["SPEAKER_00"], "doctor")
        self.assertEqual(binder.last_sources["SPEAKER_00"], "auto")

    def test_manual_source_recorded_when_all_speakers_falsy(self):
        # segments 非空, 但每个 seg.speaker 都为空 → all_speakers 为空集,
        # 走 "没有有效 speaker" 分支; manual_map 仍应被采纳且记录 source=manual
        binder = SpeakerRoleBinder()
        segs = [_seg("", SEGMENT_TYPE_MEDICAL_COMMAND)]
        roles = binder.bind(segs, manual_map={"SPEAKER_00": "nurse"})
        self.assertEqual(roles["SPEAKER_00"], "nurse")
        self.assertEqual(binder.last_sources["SPEAKER_00"], "manual")


if __name__ == "__main__":
    unittest.main()
