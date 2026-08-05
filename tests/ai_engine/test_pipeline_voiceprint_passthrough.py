import unittest
from unittest.mock import MagicMock, patch

import ai_engine.pipeline as pipeline_module
from ai_engine.pipeline import ExaminationPipeline


class PipelineVoiceprintPassthroughTests(unittest.TestCase):
    def test_process_audio_forwards_library_and_manual_map(self):
        pipe = ExaminationPipeline.__new__(ExaminationPipeline)
        pipe.config = MagicMock()
        pipe.config.device = "cpu"
        pipe.config.hf_token = None
        pipe.config.max_speakers = 3
        pipe.config.sample_rate = 16000
        pipe.config.vad_model = "fsmn-vad"
        pipe.config.funasr_ws_url = "wss://funasr:10095"
        pipe.config.funasr_ws_timeout = 3000
        pipe.config.whisper_http_url = "http://whisper-api:9000/asr"
        pipe.config.whisper_http_timeout = 1800
        pipe.config.enable_external_asr = True
        pipe.config.enable_tencent_asr = False
        pipe.config.tencent_secret_id = ""
        pipe.config.tencent_secret_key = ""
        pipe.config.tencent_app_id = 0
        pipe.config.tencent_engine_type = "16k_zh"
        pipe.config.tencent_asr_timeout = 1800
        pipe.config.tencent_hotword_id = ""
        pipe.config.enable_voiceprint = True
        pipe.config.voiceprint_model = "iic/speech_campplus_sv_zh-cn_16k-common"
        pipe.config.voiceprint_threshold = 0.5
        pipe.config.voiceprint_min_seconds = 3.0
        pipe._report = lambda *a, **k: None

        captured = {}

        class DummyAP:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def process(self, audio_path, manual_speaker_role_map=None):
                captured["manual_at_process"] = manual_speaker_role_map
                return {"segments": [], "events": [], "speaker_role_map": {}, "stats": {}}

        with patch("pathlib.Path.exists", return_value=True), \
             patch.object(pipeline_module, "AudioPipeline", DummyAP, create=True):
            # AudioPipeline 在 _process_audio 内是局部 import; 用 sys.modules 注入
            import sys, types
            mod = types.ModuleType("ai_engine.audio.audio_pipeline")
            mod.AudioPipeline = DummyAP
            sys.modules["ai_engine.audio.audio_pipeline"] = mod
            pipe._process_audio(
                "a.wav",
                voiceprint_library=[{"role": "doctor", "embedding": [1.0]}],
                manual_speaker_role_map={"S0": "doctor"},
            )

        self.assertEqual(captured["voiceprint_library"], [{"role": "doctor", "embedding": [1.0]}])
        self.assertTrue(captured["enable_voiceprint"])
        self.assertEqual(captured["manual_at_process"], {"S0": "doctor"})


if __name__ == "__main__":
    unittest.main()
