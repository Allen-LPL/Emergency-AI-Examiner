# pyright: reportMissingImports=false
"""声纹识别: CAM++ 声纹提取 + 最近邻匹配.

分层 (见设计文档 §5):
    - 本模块的纯函数 (l2_normalize / cosine_similarity / match_speakers) 无 DB 依赖,
      在 ai_engine (worker 进程内) 复用; 库快照由 backend 读出后传入.
    - VoiceprintExtractor 封装 ModelScope CAM++, 仅提取向量, 不碰 DB.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from loguru import logger

from ai_engine.audio.types import SpeechSegment

try:
    import soundfile as sf
except ImportError:  # pragma: no cover
    sf = None  # type: ignore

try:
    from modelscope.pipelines import pipeline as ms_pipeline
    from modelscope.utils.constant import Tasks
except ImportError:  # pragma: no cover
    ms_pipeline = None  # type: ignore
    Tasks = None  # type: ignore
    logger.warning("modelscope 未安装, VoiceprintExtractor 不可用")

DEFAULT_CAMPPLUS_MODEL = "iic/speech_campplus_sv_zh-cn_16k-common"


def l2_normalize(vec: np.ndarray) -> np.ndarray:
    """L2 归一化; 零向量原样返回避免除零."""
    arr = np.asarray(vec, dtype=np.float32).ravel()
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-12:
        return arr
    return arr / norm


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """两个向量的余弦相似度 (输入不必预归一化)."""
    a = np.asarray(a, dtype=np.float32).ravel()
    b = np.asarray(b, dtype=np.float32).ravel()
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def match_speakers(
    embeddings: dict[str, np.ndarray],
    library: list[dict[str, Any]],
    threshold: float,
) -> dict[str, tuple[str, float]]:
    """对每个 speaker 的声纹在库中做最近邻, 命中 (score>=threshold) 才返回.

    Args:
        embeddings: {speaker: 声纹向量}
        library: [{"role": str, "embedding": list[float]}], embedding 已归一化
        threshold: 建议阈值
    Returns:
        {speaker: (suggested_role, score)} 只含命中项
    """
    if not library:
        return {}

    lib_roles = [item["role"] for item in library]
    lib_vecs = [np.asarray(item["embedding"], dtype=np.float32) for item in library]

    result: dict[str, tuple[str, float]] = {}
    for speaker, emb in embeddings.items():
        best_role = None
        best_score = -1.0
        for role, vec in zip(lib_roles, lib_vecs):
            score = cosine_similarity(emb, vec)
            if score > best_score:
                best_score = score
                best_role = role
        if best_role is not None and best_score >= threshold:
            result[speaker] = (best_role, round(best_score, 4))
            logger.info(
                f"[Voiceprint] 匹配: {speaker} → {best_role} (score={best_score:.4f})"
            )
    return result


class VoiceprintExtractor:
    """ModelScope CAM++ 声纹提取封装 (CPU). 懒加载, 只在首次调用时 load."""

    def __init__(
        self,
        model_name: str = DEFAULT_CAMPPLUS_MODEL,
        device: str = "cpu",
        min_seconds: float = 3.0,
        sample_rate: int = 16000,
    ) -> None:
        self.model_name = model_name
        # CAM++ 在 CPU 上足够快; worker 无 GPU, 统一 cpu
        self.device = "cpu" if "cuda" in device else device
        self.min_seconds = min_seconds
        self.sample_rate = sample_rate
        self._model = None  # 懒加载句柄; None 表示未加载或加载失败
        self._load_attempted = False

    def _ensure_model(self):
        """首次调用时加载 CAM++; 失败记中文告警并保持 None."""
        if self._model is not None or self._load_attempted:
            return self._model
        self._load_attempted = True
        if ms_pipeline is None or Tasks is None:
            logger.warning("[Voiceprint] modelscope 不可用, 跳过声纹提取")
            return None
        try:
            logger.info(f"[Voiceprint] 加载 CAM++ 模型: {self.model_name} (device={self.device})")
            self._model = ms_pipeline(
                task=Tasks.speaker_verification,
                model=self.model_name,
                device=self.device,
            )
            logger.info("[Voiceprint] CAM++ 模型就绪")
        except Exception as exc:
            logger.warning(
                f"[Voiceprint] CAM++ 加载失败 ({type(exc).__name__}): {exc}; 声纹功能降级"
            )
            self._model = None
        return self._model

    def embed_clip(self, waveform: np.ndarray, sample_rate: int):
        """对单段 wav (float32 mono) 出一条归一化声纹向量; 失败返回 None."""
        model = self._ensure_model()
        if model is None:
            return None
        try:
            # CAM++ SV pipeline: output_emb=True 时返回 {"embs": np.ndarray(n,192)}
            res = model([waveform], output_emb=True)
            embs = res.get("embs") if isinstance(res, dict) else None
            if embs is None or len(embs) == 0:
                logger.warning("[Voiceprint] 模型未返回 embs, 跳过")
                return None
            return l2_normalize(np.asarray(embs[0], dtype=np.float32))
        except Exception as exc:
            logger.warning(f"[Voiceprint] 声纹推理失败 ({type(exc).__name__}): {exc}")
            return None

    def _read_speaker_waveform(self, audio_path: str, segments, speaker: str):
        """把某 speaker 的所有片段音频拼接为一段 float32 mono waveform.

        Returns: (waveform, sample_rate) 或 (None, 0)
        """
        if sf is None:
            logger.warning("[Voiceprint] soundfile 不可用, 无法读音频")
            return None, 0
        try:
            data, sr = sf.read(audio_path, dtype="float32", always_2d=True)
        except Exception as exc:
            logger.warning(f"[Voiceprint] 读音频失败: {exc}")
            return None, 0
        mono = data.mean(axis=1)  # (T,)
        chunks = []
        for seg in segments:
            if seg.speaker != speaker:
                continue
            i0 = max(0, int(seg.start * sr))
            i1 = min(len(mono), int(seg.end * sr))
            if i1 > i0:
                chunks.append(mono[i0:i1])
        if not chunks:
            return None, sr
        return np.concatenate(chunks), sr

    def extract_for_speakers(self, audio_path: str, segments) -> dict:
        """按 speaker 聚合片段 → 每 speaker 一条归一化声纹向量.

        有效语音 < min_seconds 的 speaker 跳过; 模型不可用返回 {}.
        """
        if self._ensure_model() is None:
            return {}
        speakers = {s.speaker for s in segments if s.speaker}
        out: dict = {}
        for speaker in sorted(speakers):
            waveform, sr = self._read_speaker_waveform(audio_path, segments, speaker)
            if waveform is None:
                continue
            dur = len(waveform) / float(sr or self.sample_rate)
            if dur < self.min_seconds:
                logger.info(
                    f"[Voiceprint] {speaker} 有效语音 {dur:.1f}s < {self.min_seconds}s, 跳过"
                )
                continue
            emb = self.embed_clip(waveform, sr)
            if emb is not None:
                out[speaker] = emb
        logger.info(f"[Voiceprint] 提取完成: {len(out)}/{len(speakers)} 个 speaker 出声纹")
        return out


__all__ = [
    "l2_normalize",
    "cosine_similarity",
    "match_speakers",
    "VoiceprintExtractor",
    "DEFAULT_CAMPPLUS_MODEL",
]
