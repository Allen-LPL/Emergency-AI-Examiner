# pyright: reportMissingImports=false
"""系统提示音过滤器.

考核系统会播放固定的 TTS 机械提示音 (如"正确""吹气量偏少""请开始按压"),
它们被 ASR 转写后严重污染人声转写、话术匹配与评分 (真实数据里占比 20%+)。

本模块基于一份可维护的话术集 (ai_engine/system_audio/phrases.yaml) 做三招剔除:
    1. 精确/子串匹配: 命中已登记的系统音文案或其 ASR 幻听变体, 删除;
    2. 重复塌缩启发式: 连续重复的短词 (≤N 字, 重复≥M 次) 判为系统音噪声删除
       —— 真实人声口令不会把一个词连报几十遍, "正确"却会, 借此兜住未登记的幻听变体;
    3. 删除后重组保留的人声文本。

设计要点:
    - 段级 + 段内剔除: 纯系统音段由 is_system_segment 判定 (交上层标 segment_type=system
      并从下游排除); 人声段则只剔除其中的系统音、保留人声。
    - 降级安全: 话术集加载失败/为空 -> enabled=False, strip 原样返回, 绝不阻断管线。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from loguru import logger

# 话术集默认路径 (相对仓库根); 由 from_yaml 加载
DEFAULT_PHRASES_YAML = str(
    Path(__file__).resolve().parents[1] / "system_audio" / "phrases.yaml"
)

# 计算"有效字符数"时忽略的空白与标点
_PUNCT_WS = re.compile(r"[\s，。、！？!?,.;；:：·…—\-]+")


def _core(s: str) -> str:
    """去掉空白与标点后的核心字符 (用于长度/占比计算)。"""
    return _PUNCT_WS.sub("", s or "")


class SystemAudioFilter:
    def __init__(
        self,
        exact_phrases: list[str] | None = None,
        variants: dict[str, list[str]] | None = None,
        settings: dict[str, Any] | None = None,
    ) -> None:
        exact_phrases = exact_phrases or []
        variants = variants or {}
        settings = settings or {}

        # 待删除短语 = 精确文案 + 所有幻听变体, 去重去空, 按长度降序 (长的先删)
        remove: set[str] = set()
        for p in exact_phrases:
            if p and p.strip():
                remove.add(p.strip())
        for canon, vlist in variants.items():
            for v in vlist or []:
                if v and v.strip():
                    remove.add(v.strip())
        self._remove_phrases = sorted(remove, key=len, reverse=True)

        # 有任何规则才启用; 否则视为降级 (不过滤)
        self.enabled = bool(self._remove_phrases)

        self.min_human_chars = int(settings.get("min_human_chars", 4))
        self.removed_ratio_threshold = float(
            settings.get("removed_ratio_threshold", 0.8)
        )
        self.repeat_min = int(settings.get("repeat_min", 3))
        self.repeat_maxlen = int(settings.get("repeat_maxlen", 4))
        # 连续重复短串正则: (单元){repeat_min 次以上}
        self._repeat_re: re.Pattern[str] | None = None
        if self.repeat_min >= 2 and self.repeat_maxlen >= 1:
            self._repeat_re = re.compile(
                r"(.{1,%d}?)\1{%d,}" % (self.repeat_maxlen, self.repeat_min - 1)
            )

        logger.info(
            f"[SystemAudioFilter] enabled={self.enabled}, "
            f"短语={len(self._remove_phrases)}条, "
            f"repeat(min={self.repeat_min},maxlen={self.repeat_maxlen})"
        )

    @classmethod
    def from_yaml(cls, path: str | None = None) -> "SystemAudioFilter":
        """从 yaml 话术集加载; 任何失败 -> 中文告警 + 返回降级 (空规则) 实例。"""
        path = path or DEFAULT_PHRASES_YAML
        if not Path(path).is_file():
            logger.warning(
                f"[SystemAudioFilter] 话术集不存在, 系统音过滤降级为关闭: {path}"
            )
            return cls()
        try:
            import yaml  # type: ignore

            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            return cls(
                exact_phrases=list(data.get("exact_phrases") or []),
                variants=dict(data.get("variants") or {}),
                settings=dict(data.get("settings") or {}),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                f"[SystemAudioFilter] 话术集加载失败 ({type(exc).__name__}), "
                f"系统音过滤降级为关闭: {exc}"
            )
            return cls()

    def strip(self, text: str | None) -> tuple[str, int]:
        """剔除文本中的系统音, 返回 (人声文本, 被剔除的核心字符数)。

        未启用或空文本时原样返回, removed=0。
        """
        if not self.enabled or not text:
            return (text or ""), 0

        core_before = len(_core(text))
        work = text

        # 1) 重复塌缩: 删掉连续重复的短词 (系统音刷屏 / 未登记幻听变体)
        if self._repeat_re is not None:
            work = self._repeat_re.sub("", work)

        # 2) 精确/子串删除: 长短语优先
        for phrase in self._remove_phrases:
            if phrase in work:
                work = work.replace(phrase, "")

        # 3) 收尾: 压缩因删除产生的多余标点/空白
        human = _PUNCT_WS.sub(" ", work).strip()
        # 若清理后只剩标点/空白, 归一为空
        if not _core(human):
            human = ""

        removed = core_before - len(_core(human))
        if removed < 0:
            removed = 0
        return human, removed

    def is_system_segment(self, original: str | None, human: str | None) -> bool:
        """判定一段是否为纯系统音段 (应标 segment_type=system 并排除下游)。

        条件 (任一): 剔除后人声核心字符 < min_human_chars, 或被剔除占比 > 阈值。
        """
        if not self.enabled:
            return False
        core_o = len(_core(original or ""))
        if core_o == 0:
            return False
        core_h = len(_core(human or ""))
        ratio = (core_o - core_h) / core_o
        return core_h < self.min_human_chars or ratio > self.removed_ratio_threshold


__all__ = ["SystemAudioFilter", "DEFAULT_PHRASES_YAML"]
