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
