# pyright: reportMissingImports=false
"""Whisper 字幕水印幻听清除.

Whisper(large-v3) 在非语音/背景音段会吐训练集里的 YouTube/字幕组水印
("中文字幕由 Amara.org 社群提供"、"感谢观看请不吝点赞订阅转发打赏支持明镜与点点栏目"),
这类幻听既非 prompt-leak 也非重复复读, _strip_prompt_leakage 抓不到。

本模块提供可维护黑名单驱动的句级清除: 含水印短语的整句删除, 保留其余人声。
黑名单文件 ai_engine/system_audio/whisper_hallucinations.yaml, 随发现补充。
纯模块 (不依赖 httpx), 便于单测。
"""

from __future__ import annotations

import re
from pathlib import Path

from loguru import logger

DEFAULT_WATERMARK_YAML = str(
    Path(__file__).resolve().parents[1] / "system_audio" / "whisper_hallucinations.yaml"
)

# 句末标点/换行切句 (保留分隔符, 便于原样拼回未删的句子)
_SENTENCE_SPLIT_RE = re.compile(r"([。!?！？\n]+)")
_WS_RE = re.compile(r"\s+")

_phrases_cache: list[str] | None = None


def load_watermark_phrases(path: str | None = None) -> list[str]:
    """加载水印黑名单; 缺失/失败 → 中文告警 + 返回空 (不过滤, 降级安全)。带进程内缓存。"""
    global _phrases_cache
    if path is None and _phrases_cache is not None:
        return _phrases_cache
    p = path or DEFAULT_WATERMARK_YAML
    phrases: list[str] = []
    if not Path(p).is_file():
        logger.warning(f"[WhisperWatermark] 水印黑名单不存在, 去水印降级为关闭: {p}")
    else:
        try:
            import yaml  # type: ignore

            with open(p, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            phrases = [str(x) for x in (data.get("phrases") or []) if str(x).strip()]
            logger.info(f"[WhisperWatermark] 载入水印黑名单 {len(phrases)} 条")
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                f"[WhisperWatermark] 水印黑名单加载失败 ({type(exc).__name__}), 去水印降级: {exc}"
            )
    if path is None:
        _phrases_cache = phrases
    return phrases


def strip_watermarks(text: str | None, phrases: list[str]) -> str:
    """句级清除水印: 去空格后含任一黑名单短语的整句删除, 其余原样保留。

    空文本或空黑名单 → 原样返回 (降级安全)。
    """
    if not text or not phrases:
        return text or ""
    norm_phrases = [_WS_RE.sub("", p) for p in phrases if p and p.strip()]
    if not norm_phrases:
        return text
    parts = _SENTENCE_SPLIT_RE.split(text)
    kept: list[str] = []
    for part in parts:
        core = _WS_RE.sub("", part)
        if core and any(ph in core for ph in norm_phrases):
            # 该句含水印, 整句删 (其后的纯标点分隔符会在收尾压缩)
            continue
        kept.append(part)
    result = "".join(kept)
    # 收尾: 压缩因删句残留的连续句末标点
    result = re.sub(r"[。!?！？]{2,}", "。", result)
    return result.strip("。!?！？\n ")


__all__ = ["load_watermark_phrases", "strip_watermarks", "DEFAULT_WATERMARK_YAML"]
