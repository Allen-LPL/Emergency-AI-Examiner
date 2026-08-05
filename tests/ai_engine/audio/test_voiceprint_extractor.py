import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from ai_engine.audio.types import SpeechSegment
from ai_engine.audio.voiceprint import VoiceprintExtractor


def _seg(start, end, speaker):
    return SpeechSegment(start=start, end=end, speaker=speaker)


class VoiceprintExtractorTests(unittest.TestCase):
    def test_skips_speaker_below_min_seconds(self):
        ext = VoiceprintExtractor(min_seconds=3.0)
        # mock 模型: 任何调用都返回固定 192d 向量
        ext._model = MagicMock(return_value={"embs": [np.ones(192, dtype=np.float32)]})
        # 只造 1s 语音, 应被跳过
        with patch.object(ext, "_read_speaker_waveform", return_value=(np.zeros(16000), 16000)):
            out = ext.extract_for_speakers("x.wav", [_seg(0.0, 1.0, "SPEAKER_00")])
        self.assertEqual(out, {})

    def test_returns_normalized_vector_for_valid_speaker(self):
        ext = VoiceprintExtractor(min_seconds=3.0)
        ext._model = MagicMock(return_value={"embs": [np.array([3.0, 4.0], dtype=np.float32)]})
        with patch.object(ext, "_read_speaker_waveform", return_value=(np.zeros(16000 * 4), 16000)):
            out = ext.extract_for_speakers("x.wav", [_seg(0.0, 4.0, "SPEAKER_00")])
        self.assertIn("SPEAKER_00", out)
        self.assertAlmostEqual(float(np.linalg.norm(out["SPEAKER_00"])), 1.0, places=5)

    def test_model_unavailable_returns_empty(self):
        ext = VoiceprintExtractor(min_seconds=3.0)
        ext._model = None  # 加载失败态
        with patch.object(ext, "_ensure_model", return_value=None):
            out = ext.extract_for_speakers("x.wav", [_seg(0.0, 9.0, "SPEAKER_00")])
        self.assertEqual(out, {})


if __name__ == "__main__":
    unittest.main()
