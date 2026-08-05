"""声纹库读写服务 (仅此层碰 DB; ai_engine 只做纯计算).

- load_library_snapshot: 任务开始时读全库快照, 传入 ai_engine 做内存匹配
- enroll_voiceprint: 回灌; 同角色最近一条 cos>=merge_threshold 判为同人做加权平均, 否则新增
- load_manual_role_map: 读某考试已人工确认 (source=manual) 的 speaker→role
"""

from __future__ import annotations

import json

import numpy as np
from loguru import logger

from ai_engine.audio.voiceprint import cosine_similarity, l2_normalize
from backend.app.models.transcript import SpeakerRoleMap
from backend.app.models.voiceprint import Voiceprint


def load_library_snapshot(db) -> list[dict]:
    """读全库声纹快照: [{"role","embedding"(list[float])}]."""
    rows = db.query(Voiceprint).all()
    snapshot: list[dict] = []
    for r in rows:
        try:
            emb = json.loads(r.embedding)
        except Exception:
            logger.warning(f"[Voiceprint] 声纹库行 embedding 解析失败, 跳过: id={r.id}")
            continue
        snapshot.append({"role": r.role, "embedding": emb})
    logger.info(f"[Voiceprint] 载入声纹库快照: {len(snapshot)} 条")
    return snapshot


def enroll_voiceprint(
    db,
    embedding: list[float],
    role: str,
    exam_id: int | None,
    speaker: str | None,
    merge_threshold: float = 0.85,
) -> None:
    """回灌一条声纹; 同角色最近一条足够相似则加权平均合并, 否则新增."""
    if not embedding or not role:
        return
    vec = l2_normalize(np.asarray(embedding, dtype=np.float32))

    same_role = db.query(Voiceprint).filter(Voiceprint.role == role).all()
    best = None
    best_score = -1.0
    for row in same_role:
        try:
            existing = np.asarray(json.loads(row.embedding), dtype=np.float32)
        except Exception:
            logger.warning(f"[Voiceprint] 声纹库行 embedding 解析失败, 跳过最近邻比对: id={row.id}")
            continue
        score = cosine_similarity(vec, existing)
        if score > best_score:
            best_score = score
            best = row

    if best is not None and best_score >= merge_threshold:
        # 判为同一人: 按样本数加权平均后重新归一化, num_samples+1
        old = np.asarray(json.loads(best.embedding), dtype=np.float32)
        n = max(1, int(best.num_samples))
        merged = l2_normalize((old * n + vec) / (n + 1))
        best.embedding = json.dumps([float(x) for x in merged])
        best.num_samples = n + 1
        logger.info(
            f"[Voiceprint] 回灌合并同人: role={role}, score={best_score:.4f}, "
            f"num_samples={best.num_samples}"
        )
    else:
        db.add(
            Voiceprint(
                role=role,
                embedding=json.dumps([float(x) for x in vec]),
                source_exam_id=exam_id,
                source_speaker=speaker,
                num_samples=1,
            )
        )
        logger.info(f"[Voiceprint] 回灌新增声纹: role={role}, exam_id={exam_id}, speaker={speaker}")


def load_manual_role_map(db, exam_id: int) -> dict[str, str]:
    """读某考试 source='manual' 的 speaker→role (人工已确认)."""
    rows = (
        db.query(SpeakerRoleMap)
        .filter(SpeakerRoleMap.exam_id == exam_id, SpeakerRoleMap.source == "manual")
        .all()
    )
    return {r.speaker: r.role for r in rows if r.speaker and r.role}
