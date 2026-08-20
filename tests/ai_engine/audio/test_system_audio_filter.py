import unittest

from ai_engine.audio.system_audio_filter import SystemAudioFilter


def _mk() -> SystemAudioFilter:
    # 直接构造 (不依赖 yaml 文件), 覆盖真实系统音文案与幻听变体
    return SystemAudioFilter(
        exact_phrases=[
            "吹气量偏少", "吹气正确", "力度准确", "请开始按压", "正确", "偏快",
        ],
        variants={"正确": ["天青", "天晴", "正清", "天气正气"]},
        settings={
            "min_human_chars": 4,
            "removed_ratio_threshold": 0.8,
            "repeat_min": 3,
            "repeat_maxlen": 4,
        },
    )


class SystemAudioFilterTests(unittest.TestCase):
    def test_pure_system_segment_detected(self):
        # 独占整段的系统音刷屏 -> 判为纯系统音段
        f = _mk()
        text = "正确 正确 正确 正确 正确 正确"
        human, removed = f.strip(text)
        self.assertTrue(f.is_system_segment(text, human))
        self.assertGreater(removed, 0)

    def test_mixed_segment_keeps_human_voice(self):
        # 人声段里混入系统音 -> 剔除系统音, 保留人声, 不判系统段
        f = _mk()
        text = "暴露胸口评估患者生命体征正确正确正确患者无颈动脉搏动"
        human, removed = f.strip(text)
        self.assertFalse(f.is_system_segment(text, human))
        self.assertIn("暴露胸口", human)
        self.assertIn("无颈动脉搏动", human)
        self.assertNotIn("正确", human)

    def test_listed_variant_removed(self):
        # 已登记的幻听变体 (天青=正确) 被剔除
        f = _mk()
        text = "天青 天青 天青 天青"
        human, removed = f.strip(text)
        self.assertTrue(f.is_system_segment(text, human))

    def test_unlisted_repeat_collapsed(self):
        # 未登记的近音重复串, 靠重复塌缩启发式兜住
        f = _mk()
        text = "正气正气正气正气正气"
        human, removed = f.strip(text)
        self.assertTrue(f.is_system_segment(text, human))

    def test_normal_speech_untouched(self):
        # 正常人声口令: 不含系统音、无重复串 -> 原样保留, removed=0
        f = _mk()
        text = "患者无颈动脉搏动无自主呼吸立即进行心肺复苏"
        human, removed = f.strip(text)
        self.assertFalse(f.is_system_segment(text, human))
        self.assertEqual(removed, 0)
        self.assertEqual(human, text)

    def test_disabled_when_no_rules_degrades(self):
        # 加载失败/空规则 -> 不过滤 (removed=0), 保证降级安全
        f = SystemAudioFilter(exact_phrases=[], variants={}, settings={})
        human, removed = f.strip("正确正确正确")
        self.assertEqual(removed, 0)
        self.assertFalse(f.is_system_segment("正确正确正确", human))

    def test_from_yaml_missing_file_degrades(self):
        f = SystemAudioFilter.from_yaml("/nonexistent/phrases.yaml")
        human, removed = f.strip("正确正确正确正确")
        self.assertEqual(removed, 0)

    def test_from_yaml_real_config_loads_and_filters(self):
        # 加载仓库内真实话术集, 验证生产配置有效 (缺 pyyaml 时跳过)
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("pyyaml 未安装, 跳过真实 yaml 加载测试")
        f = SystemAudioFilter.from_yaml()  # 默认路径 ai_engine/system_audio/phrases.yaml
        self.assertTrue(f.enabled)
        text = "吹气正确、正确、正确、正确、正确、正确、正确、正确"
        human, removed = f.strip(text)
        self.assertTrue(f.is_system_segment(text, human))
        self.assertGreater(removed, 0)


if __name__ == "__main__":
    unittest.main()
