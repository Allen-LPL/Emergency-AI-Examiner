import unittest

from ai_engine.audio.role_binder import SpeakerRoleBinder
from ai_engine.audio.template_matcher import TemplateMatcher
from ai_engine.audio.types import (
    SEGMENT_TYPE_MEDICAL_COMMAND,
    SEGMENT_TYPE_SYSTEM,
    SpeechSegment,
)


class SystemSegmentExclusionTests(unittest.TestCase):
    def test_role_binder_ignores_system_segments(self):
        # 只发系统音的 speaker 不应参与角色统计, 更不应据此获得角色
        binder = SpeakerRoleBinder()
        segs = [
            SpeechSegment(start=0, end=1, speaker="SPEAKER_00",
                          segment_type=SEGMENT_TYPE_SYSTEM, text="正确"),
            SpeechSegment(start=1, end=2, speaker="SPEAKER_01",
                          segment_type=SEGMENT_TYPE_MEDICAL_COMMAND, text="开始胸外按压"),
        ]
        roles = binder.bind(segs)
        self.assertNotIn("SPEAKER_00", roles)
        self.assertEqual(roles.get("SPEAKER_01"), "doctor")

    def test_template_matcher_skips_system_segment_even_if_text_matches(self):
        # 系统音段文本即使命中话术关键词, 也不应产生命中
        matcher = TemplateMatcher(min_similarity=0.35)
        segs = [
            SpeechSegment(start=0, end=1, speaker="S", role="doctor",
                          segment_type=SEGMENT_TYPE_SYSTEM, text="开始按压"),
        ]
        self.assertEqual(matcher.match(segs), [])

    def test_template_matcher_still_matches_non_system(self):
        matcher = TemplateMatcher(min_similarity=0.35)
        segs = [
            SpeechSegment(start=0, end=1, speaker="S", role="doctor",
                          segment_type=SEGMENT_TYPE_MEDICAL_COMMAND, text="开始胸外按压"),
        ]
        events = matcher.match(segs)
        self.assertTrue(any(e.rule_code == "compression_start_fast" for e in events))


if __name__ == "__main__":
    unittest.main()
