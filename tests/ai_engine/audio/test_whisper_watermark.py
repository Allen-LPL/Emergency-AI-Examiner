import unittest

from ai_engine.audio.whisper_watermark import strip_watermarks

# 测试用水印黑名单 (不依赖 yaml 文件)
P = [
    "中文字幕由Amara.org社群提供", "请不吝点赞", "订阅", "转发", "打赏",
    "明镜与点点栏目", "点点栏目", "感谢观看", "感谢您的观看", "谢谢观看",
]


class WhisperWatermarkTests(unittest.TestCase):
    def test_amara_watermark_removed(self):
        self.assertEqual(strip_watermarks("中文字幕由 Amara.org 社群提供", P), "")

    def test_mingjing_watermark_removed(self):
        text = "感谢观看,请不吝点赞 订阅 转发 打赏支持明镜与点点栏目"
        self.assertEqual(strip_watermarks(text, P), "")

    def test_mixed_keeps_real_speech(self):
        text = "患者无颈动脉搏动。感谢观看请不吝点赞订阅转发打赏支持明镜与点点栏目"
        out = strip_watermarks(text, P)
        self.assertIn("患者无颈动脉搏动", out)
        self.assertNotIn("点赞", out)
        self.assertNotIn("明镜", out)

    def test_normal_speech_untouched(self):
        text = "患者无颈动脉搏动无自主呼吸立即进行心肺复苏"
        self.assertEqual(strip_watermarks(text, P), text)

    def test_empty_phrases_degrades(self):
        self.assertEqual(strip_watermarks("感谢观看请不吝点赞", []), "感谢观看请不吝点赞")

    def test_none_text(self):
        self.assertEqual(strip_watermarks("", P), "")


if __name__ == "__main__":
    unittest.main()
