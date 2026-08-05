import unittest
from unittest.mock import MagicMock

import numpy as np

from ai_engine.audio.audio_pipeline import AudioPipeline
from ai_engine.audio.types import SpeechSegment


class AudioPipelineVoiceprintTests(unittest.TestCase):
    def _bare_pipeline(self):
        # 绕过 __init__ 的重型模型加载, 只测 _run_voiceprint 逻辑
        p = AudioPipeline.__new__(AudioPipeline)
        p.enable_voiceprint = True
        p.voiceprint_threshold = 0.5
        p.voiceprint_library = [
            {"role": "doctor", "embedding": [1.0, 0.0, 0.0]},
        ]
        return p

    def test_run_voiceprint_matches(self):
        p = self._bare_pipeline()
        p.voiceprint = MagicMock()
        p.voiceprint.extract_for_speakers.return_value = {
            "SPEAKER_00": np.array([1.0, 0.0, 0.0], dtype=np.float32),
        }
        segs = [SpeechSegment(start=0, end=5, speaker="SPEAKER_00")]
        out = p._run_voiceprint("x.wav", segs)
        self.assertEqual(out["SPEAKER_00"][0], "doctor")

    def test_run_voiceprint_disabled_returns_empty(self):
        p = self._bare_pipeline()
        p.enable_voiceprint = False
        p.voiceprint = None
        out = p._run_voiceprint("x.wav", [])
        self.assertEqual(out, {})

    def test_run_voiceprint_extractor_none_returns_empty(self):
        p = self._bare_pipeline()
        p.voiceprint = None
        out = p._run_voiceprint("x.wav", [])
        self.assertEqual(out, {})


if __name__ == "__main__":
    unittest.main()
