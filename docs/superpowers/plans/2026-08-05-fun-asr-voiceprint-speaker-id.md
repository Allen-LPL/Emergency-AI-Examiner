# Fun-ASR 声纹识别（Voiceprint Speaker ID）Step 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在考核音频管线的 diarization 之后新增 CAM++ 声纹提取 + 声纹库最近邻匹配，自动为每个 speaker 建议角色（doctor/nurse/driver）并给出置信度，且对已人工确认（source=manual）的 speaker 自动回灌声纹库；全部后端，不改前端。

**Architecture:** ai_engine（worker 进程内，无 DB）负责用 CAM++ 提取每 speaker 的 192 维声纹向量、并用 backend 传入的库快照在内存里做最近邻匹配，把 `{speaker:(suggested_role,score)}` 交给 `SpeakerRoleBinder`（优先级 manual > voiceprint > auto > 兜底）；backend（有 DB）负责在任务开始时读出声纹库快照传入、在落库阶段写 score/source/suggested_role 并对 manual speaker 调用 `enroll` 回灌。声纹匹配是纯函数（在 ai_engine 复用），DB 读写只在 backend。

**Tech Stack:** Python 3.11 / FunASR 1.1.6 / ModelScope 1.18.0（CAM++ `iic/speech_campplus_sv_zh-cn_16k-common`）/ SQLAlchemy / pytest+unittest / Celery worker / PostgreSQL。

## Global Constraints

- 新增/修改的注释与日志一律中文，不得删除已有正确中文注释（memory `coding_style`）。
- worker 只能 CPU（远端 GPU 驱动损坏，memory `gpu_deploy_pitfall`）；CAM++ 必须 CPU 可跑，任何 CUDA 依赖需自动降级 CPU。
- ai_engine 层禁止直连数据库；DB 读写只在 backend 层（memory 分层约定，spec §5 组件 C/E）。
- 声纹任一环失败必须中文告警 + 优雅降级（返回空建议/跳过回灌），绝不阻断转写与评分（spec §7）。
- 模型走 ModelScope（`hub="ms"`），与现有 `ParaformerASR` 一致；不新增第三方依赖（`modelscope==1.18.0`、`funasr==1.1.6` 已在 `ai_engine/Dockerfile`）。
- 声纹向量维度：CAM++ 输出 **192 维** float32，存库前 L2 归一化。
- 阈值初值：匹配建议阈值 `0.5`、同人合并阈值 `0.85`、单 speaker 最短有效语音 `3.0s`（spec §7 风险 a/c，均可配）。
- 数据库 schema：新表由 `Base.metadata.create_all` 自动建（`backend/app/main.py:29`）；已存在表加列走 `backend/app/main.py` 的 `_BOOTSTRAP_COLUMN_MIGRATIONS` 幂等 `ALTER ... IF NOT EXISTS` + `scripts/migrate_*.sql`，**不用 alembic**（`backend/alembic/versions` 为空是现状）。
- 不改前端、不新增 docker 服务、不做对外 API、不做具名个人识别、不做流式（spec §9）。

---

### Task 1: 声纹库数据模型 + speaker_role_maps 加列 + 幂等迁移

**Files:**
- Create: `backend/app/models/voiceprint.py`
- Modify: `backend/app/models/transcript.py`（`SpeakerRoleMap` 加 3 列）
- Modify: `backend/app/models/__init__.py`（导出 `Voiceprint`）
- Modify: `backend/app/main.py:17-19`（`_BOOTSTRAP_COLUMN_MIGRATIONS` 加 3 条）
- Create: `scripts/migrate_add_voiceprint_columns.sql`
- Test: `tests/backend/models/test_voiceprint_model.py`

**Interfaces:**
- Produces: `Voiceprint` ORM 模型（`voiceprints` 表），字段 `id / role / embedding(Text, JSON) / source_exam_id / source_speaker / num_samples / created_at / updated_at`。
- Produces: `SpeakerRoleMap` 新增列 `score: Float|None`、`suggested_role: String(32)|None`、`locked: Boolean(default False)`。

- [ ] **Step 1: 写失败测试**

创建 `tests/backend/models/test_voiceprint_model.py`：

```python
import unittest

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from backend.app.database import Base
from backend.app.models.voiceprint import Voiceprint
from backend.app.models.transcript import SpeakerRoleMap


class VoiceprintModelTests(unittest.TestCase):
    def setUp(self):
        # 内存 sqlite 建全表, 只验证 schema 结构
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)

    def test_voiceprints_table_columns(self):
        cols = {c["name"] for c in inspect(self.engine).get_columns("voiceprints")}
        self.assertTrue(
            {"id", "role", "embedding", "source_exam_id",
             "source_speaker", "num_samples", "created_at", "updated_at"} <= cols
        )

    def test_speaker_role_maps_has_voiceprint_columns(self):
        cols = {c["name"] for c in inspect(self.engine).get_columns("speaker_role_maps")}
        self.assertTrue({"score", "suggested_role", "locked"} <= cols)

    def test_can_insert_voiceprint_row(self):
        with Session(self.engine) as s:
            s.add(Voiceprint(role="doctor", embedding="[0.1,0.2]",
                             source_exam_id=1, source_speaker="SPEAKER_00",
                             num_samples=1))
            s.commit()
            self.assertEqual(s.query(Voiceprint).count(), 1)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/backend/models/test_voiceprint_model.py -v`
Expected: FAIL（`ModuleNotFoundError: backend.app.models.voiceprint` 或列缺失）

- [ ] **Step 3: 建 `backend/app/models/voiceprint.py`**

```python
"""声纹库持久化模型.

Voiceprint: 每一条已确认说话人声纹注册一行. 粒度是"个人语音实例", 每条打上
当时确认的角色标签; 匹配时对新 speaker 声纹做最近邻, 命中即返回该条的角色建议.
输出粒度是角色, 存储粒度是个人声纹 (见设计文档 §2).
"""

from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class Voiceprint(Base):
    """声纹注册记录, 一条声纹一行."""

    __tablename__ = "voiceprints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # 该条声纹被确认的角色: doctor / nurse / driver
    role: Mapped[str] = mapped_column(String(32), index=True)
    # CAM++ 192 维向量, L2 归一化后 json.dumps 存 (list[float])
    embedding: Mapped[str] = mapped_column(Text)
    # 溯源: 来源考试与 speaker 标签 (可空)
    source_exam_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_speaker: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 该条聚合过多少次样本 (回灌合并时自增)
    num_samples: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )
```

- [ ] **Step 4: 给 `SpeakerRoleMap` 加 3 列**

在 `backend/app/models/transcript.py` 的 `SpeakerRoleMap` 类中，`source` 列之后、`created_at` 之前插入（需在文件顶部 import 补 `Boolean`）：

```python
    # 声纹匹配 cos 分数 (非声纹来源为空)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 声纹建议角色 (供 Step 2 前端展示; 即便本期不渲染也先建列, 免二次迁移)
    suggested_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 人工锁定标记 (Step 2 用)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
```

`from sqlalchemy import (...)` 里加 `Boolean`（`Float` 已在 import 列表）。

- [ ] **Step 5: 导出模型**

在 `backend/app/models/__init__.py` 追加导出（若该文件用 `__all__` 或显式 import，比照现有 `Exam/ExamEvent` 方式加 `from backend.app.models.voiceprint import Voiceprint` 与 `__all__` 项）。同时在 `backend/app/main.py:13` 的 `from backend.app.models import (...)` 里加入 `Voiceprint`，确保 metadata 注册（`# noqa: F401`）。

- [ ] **Step 6: 幂等列迁移**

`backend/app/main.py` 的 `_BOOTSTRAP_COLUMN_MIGRATIONS` 追加：

```python
    "ALTER TABLE speaker_role_maps ADD COLUMN IF NOT EXISTS score DOUBLE PRECISION",
    "ALTER TABLE speaker_role_maps ADD COLUMN IF NOT EXISTS suggested_role VARCHAR(32)",
    "ALTER TABLE speaker_role_maps ADD COLUMN IF NOT EXISTS locked BOOLEAN DEFAULT FALSE",
```

创建 `scripts/migrate_add_voiceprint_columns.sql`（供存量 PostgreSQL 手工执行一次，比照 `scripts/migrate_add_report_pdf_url.sql`）：

```sql
-- 为 speaker_role_maps 追加声纹相关列; 现有部署执行一次即可.
-- 全新环境会通过 Base.metadata.create_all 自带这些列, 无需执行.
ALTER TABLE speaker_role_maps ADD COLUMN IF NOT EXISTS score DOUBLE PRECISION;
ALTER TABLE speaker_role_maps ADD COLUMN IF NOT EXISTS suggested_role VARCHAR(32);
ALTER TABLE speaker_role_maps ADD COLUMN IF NOT EXISTS locked BOOLEAN DEFAULT FALSE;
```

- [ ] **Step 7: 跑测试确认通过**

Run: `python -m pytest tests/backend/models/test_voiceprint_model.py -v`
Expected: PASS（3 项全过）

- [ ] **Step 8: Commit**

```bash
git add backend/app/models/voiceprint.py backend/app/models/transcript.py backend/app/models/__init__.py backend/app/main.py scripts/migrate_add_voiceprint_columns.sql tests/backend/models/test_voiceprint_model.py
git commit -m "feat(voiceprint): 声纹库模型 + speaker_role_maps 加 score/suggested_role/locked 列"
```

---

### Task 2: 声纹匹配纯函数（cosine + 最近邻）

**Files:**
- Create: `ai_engine/audio/voiceprint.py`（先只放纯函数）
- Test: `tests/ai_engine/audio/test_voiceprint_match.py`

**Interfaces:**
- Produces: `l2_normalize(vec: np.ndarray) -> np.ndarray`
- Produces: `cosine_similarity(a: np.ndarray, b: np.ndarray) -> float`
- Produces: `match_speakers(embeddings: dict[str, np.ndarray], library: list[dict], threshold: float) -> dict[str, tuple[str, float]]`
  - `library` 每项 `{"role": str, "embedding": list[float]}`（已归一化）；
  - 返回 `{speaker: (suggested_role, score)}`，仅含 score ≥ threshold 的 speaker。

- [ ] **Step 1: 写失败测试**

`tests/ai_engine/audio/test_voiceprint_match.py`：

```python
import unittest

import numpy as np

from ai_engine.audio.voiceprint import (
    cosine_similarity,
    l2_normalize,
    match_speakers,
)


class VoiceprintMatchTests(unittest.TestCase):
    def test_l2_normalize_unit_length(self):
        v = l2_normalize(np.array([3.0, 4.0]))
        self.assertAlmostEqual(float(np.linalg.norm(v)), 1.0, places=5)

    def test_cosine_identical_is_one(self):
        a = np.array([0.1, 0.2, 0.3])
        self.assertAlmostEqual(cosine_similarity(a, a), 1.0, places=5)

    def test_match_returns_best_role_above_threshold(self):
        doc = l2_normalize(np.array([1.0, 0.0, 0.0]))
        nur = l2_normalize(np.array([0.0, 1.0, 0.0]))
        library = [
            {"role": "doctor", "embedding": doc.tolist()},
            {"role": "nurse", "embedding": nur.tolist()},
        ]
        embeddings = {"SPEAKER_00": doc}  # 与 doctor 完全一致
        out = match_speakers(embeddings, library, threshold=0.5)
        self.assertEqual(out["SPEAKER_00"][0], "doctor")
        self.assertAlmostEqual(out["SPEAKER_00"][1], 1.0, places=4)

    def test_match_below_threshold_excluded(self):
        a = l2_normalize(np.array([1.0, 0.0]))
        b = l2_normalize(np.array([0.0, 1.0]))  # 正交, cos=0
        library = [{"role": "doctor", "embedding": a.tolist()}]
        out = match_speakers({"SPEAKER_00": b}, library, threshold=0.5)
        self.assertNotIn("SPEAKER_00", out)

    def test_empty_library_returns_empty(self):
        a = l2_normalize(np.array([1.0, 0.0]))
        self.assertEqual(match_speakers({"S0": a}, [], threshold=0.5), {})


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/ai_engine/audio/test_voiceprint_match.py -v`
Expected: FAIL（`ModuleNotFoundError` / 函数未定义）

- [ ] **Step 3: 实现纯函数**

创建 `ai_engine/audio/voiceprint.py`：

```python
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
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/ai_engine/audio/test_voiceprint_match.py -v`
Expected: PASS（5 项）

- [ ] **Step 5: Commit**

```bash
git add ai_engine/audio/voiceprint.py tests/ai_engine/audio/test_voiceprint_match.py
git commit -m "feat(voiceprint): 声纹匹配纯函数 (cosine + 最近邻)"
```

---

### Task 3: `VoiceprintExtractor`（CAM++ 提取，模型可 mock）

**Files:**
- Modify: `ai_engine/audio/voiceprint.py`（追加类）
- Test: `tests/ai_engine/audio/test_voiceprint_extractor.py`

**Interfaces:**
- Consumes: `l2_normalize`（Task 2）、`ai_engine.audio.types.SpeechSegment`
- Produces: `VoiceprintExtractor(model_name="iic/speech_campplus_sv_zh-cn_16k-common", device="cpu", min_seconds=3.0, sample_rate=16000)`
- Produces: `VoiceprintExtractor.extract_for_speakers(audio_path: str, segments: list[SpeechSegment]) -> dict[str, np.ndarray]`
  - 按 speaker 聚合其片段音频，产出每 speaker 一条**已归一化** 192d 向量；有效语音 < `min_seconds` 的 speaker 跳过；模型不可用/异常 → 中文告警 + 返回 `{}`。
- Produces: `VoiceprintExtractor.embed_clip(waveform: np.ndarray, sample_rate: int) -> np.ndarray | None`（对单段 wav 出向量，供回灌复用）

- [ ] **Step 1: 写失败测试**

`tests/ai_engine/audio/test_voiceprint_extractor.py`：

```python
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
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/ai_engine/audio/test_voiceprint_extractor.py -v`
Expected: FAIL（`VoiceprintExtractor` 未定义）

- [ ] **Step 3: 实现 `VoiceprintExtractor`**

在 `ai_engine/audio/voiceprint.py` 顶部 import 区补：

```python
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
```

文件末尾追加类：

```python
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
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/ai_engine/audio/test_voiceprint_extractor.py -v`
Expected: PASS（3 项）

- [ ] **Step 5: Commit**

```bash
git add ai_engine/audio/voiceprint.py tests/ai_engine/audio/test_voiceprint_extractor.py
git commit -m "feat(voiceprint): VoiceprintExtractor CAM++ 声纹提取 (CPU, 懒加载, 降级安全)"
```

---

### Task 4: ai_engine 声纹配置项

**Files:**
- Modify: `ai_engine/config.py`（`enable_external_asr` 字段之后插入一组声纹字段）
- Test: `tests/ai_engine/test_config_voiceprint.py`

**Interfaces:**
- Produces: `AIEngineConfig` 新增 `enable_voiceprint: bool=True`、`voiceprint_model: str`、`voiceprint_threshold: float=0.5`、`voiceprint_merge_threshold: float=0.85`、`voiceprint_min_seconds: float=3.0`。

- [ ] **Step 1: 写失败测试**

`tests/ai_engine/test_config_voiceprint.py`：

```python
import unittest

from ai_engine.config import AIEngineConfig


class VoiceprintConfigTests(unittest.TestCase):
    def test_voiceprint_defaults(self):
        c = AIEngineConfig()
        self.assertTrue(c.enable_voiceprint)
        self.assertEqual(c.voiceprint_model, "iic/speech_campplus_sv_zh-cn_16k-common")
        self.assertEqual(c.voiceprint_threshold, 0.5)
        self.assertEqual(c.voiceprint_merge_threshold, 0.85)
        self.assertEqual(c.voiceprint_min_seconds, 3.0)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/ai_engine/test_config_voiceprint.py -v`
Expected: FAIL（`AttributeError: enable_voiceprint`）

- [ ] **Step 3: 加配置字段**

在 `ai_engine/config.py` 的 `enable_external_asr` 字段之后插入：

```python
    # 声纹识别 (CAM++): diarization 后按 speaker 提声纹并匹配声纹库自动建议角色
    enable_voiceprint: bool = Field(
        default=True, description="启用声纹识别自动建议角色 (失败自动降级)"
    )
    voiceprint_model: str = Field(
        default="iic/speech_campplus_sv_zh-cn_16k-common",
        description="ModelScope CAM++ 说话人确认模型 (CPU 可跑)",
    )
    voiceprint_threshold: float = Field(
        default=0.5, description="声纹匹配建议阈值 (cos >= 该值才建议角色)"
    )
    voiceprint_merge_threshold: float = Field(
        default=0.85, description="回灌合并阈值 (与同角色已有声纹 cos >= 该值判为同人, 做加权平均)"
    )
    voiceprint_min_seconds: float = Field(
        default=3.0, description="单 speaker 最短有效语音, 不足则不提声纹"
    )
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/ai_engine/test_config_voiceprint.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add ai_engine/config.py tests/ai_engine/test_config_voiceprint.py
git commit -m "feat(voiceprint): ai_engine 声纹配置项 (开关/模型/阈值)"
```

---

### Task 5: `SpeakerRoleBinder` 插入声纹优先级档

**Files:**
- Modify: `ai_engine/audio/role_binder.py`（`bind()` 签名与优先级）
- Test: `tests/ai_engine/audio/test_role_binder_voiceprint.py`

**Interfaces:**
- Consumes: `SpeechSegment`
- Produces: `SpeakerRoleBinder.bind(segments, manual_map=None, voiceprint_map=None) -> dict[str, str]`
  - `voiceprint_map: dict[str, tuple[str, float]] | None`；优先级 **manual > voiceprint > 内容推断 > 兜底**；
  - 新增 `SpeakerRoleBinder.last_sources: dict[str, str]`（每 speaker 的来源：`manual`/`voiceprint`/`auto`）与 `last_scores: dict[str, float]`（仅 voiceprint 有值），供落库写 `source`/`score`。

- [ ] **Step 1: 写失败测试**

`tests/ai_engine/audio/test_role_binder_voiceprint.py`：

```python
import unittest

from ai_engine.audio.role_binder import SpeakerRoleBinder
from ai_engine.audio.types import (
    SEGMENT_TYPE_MEDICAL_COMMAND,
    SpeechSegment,
)


def _seg(speaker, seg_type):
    return SpeechSegment(start=0.0, end=1.0, speaker=speaker, segment_type=seg_type)


class RoleBinderVoiceprintTests(unittest.TestCase):
    def test_manual_beats_voiceprint(self):
        binder = SpeakerRoleBinder()
        segs = [_seg("SPEAKER_00", SEGMENT_TYPE_MEDICAL_COMMAND)]
        roles = binder.bind(
            segs,
            manual_map={"SPEAKER_00": "nurse"},
            voiceprint_map={"SPEAKER_00": ("doctor", 0.9)},
        )
        self.assertEqual(roles["SPEAKER_00"], "nurse")
        self.assertEqual(binder.last_sources["SPEAKER_00"], "manual")

    def test_voiceprint_beats_content_inference(self):
        binder = SpeakerRoleBinder()
        # 内容会把 SPEAKER_00 判为 doctor, 但声纹说是 driver → 取声纹
        segs = [_seg("SPEAKER_00", SEGMENT_TYPE_MEDICAL_COMMAND)]
        roles = binder.bind(
            segs,
            voiceprint_map={"SPEAKER_00": ("driver", 0.8)},
        )
        self.assertEqual(roles["SPEAKER_00"], "driver")
        self.assertEqual(binder.last_sources["SPEAKER_00"], "voiceprint")
        self.assertAlmostEqual(binder.last_scores["SPEAKER_00"], 0.8, places=4)

    def test_falls_back_to_content_when_no_voiceprint(self):
        binder = SpeakerRoleBinder()
        segs = [_seg("SPEAKER_00", SEGMENT_TYPE_MEDICAL_COMMAND)]
        roles = binder.bind(segs)
        self.assertEqual(roles["SPEAKER_00"], "doctor")
        self.assertEqual(binder.last_sources["SPEAKER_00"], "auto")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/ai_engine/audio/test_role_binder_voiceprint.py -v`
Expected: FAIL（`bind()` 不接受 `voiceprint_map` / 无 `last_sources`）

- [ ] **Step 3: 改 `bind()`**

在 `role_binder.py`：`bind` 签名加 `voiceprint_map`，在 manual 预占之后、内容推断之前插入声纹预占，并全程记录来源/分数。具体改动：

`bind` 方法签名与前置初始化改为：

```python
    def bind(
        self,
        segments: list[SpeechSegment],
        manual_map: Optional[dict[str, str]] = None,
        voiceprint_map: Optional[dict[str, tuple[str, float]]] = None,
    ) -> dict[str, str]:
        # 每个 speaker 的最终来源与声纹分数, 供上层落库 source/score
        self.last_sources: dict[str, str] = {}
        self.last_scores: dict[str, float] = {}
        if not segments:
            base = dict(manual_map or {})
            for sp in base:
                self.last_sources[sp] = "manual"
            return base
```

在"2) 用 manual_map 预占角色"块内，`roles[sp] = role` 之后加 `self.last_sources[sp] = "manual"`。

紧接 manual 预占之后、"3) 内容驱动推断"之前，插入声纹预占块：

```python
        # 2.5) 声纹建议预占 (优先级仅次于人工): 已被 manual 占的不覆盖;
        #      同一角色若已被占则跳过, 保证一个角色只给一个 speaker
        if voiceprint_map:
            for sp, (role, score) in voiceprint_map.items():
                if sp not in all_speakers or not role:
                    continue
                if sp in roles:  # manual 已占
                    continue
                if role in roles.values():  # 该角色已被占
                    continue
                roles[sp] = role
                self.last_sources[sp] = "voiceprint"
                self.last_scores[sp] = score
                logger.info(f"[RoleBinder] 采用声纹建议: {sp} → {role} (score={score:.4f})")
```

在内容推断与兜底给 `roles[...]` 赋值的每一处之后，补 `self.last_sources.setdefault(picked_or_speaker, "auto")`（doctor/driver/nurse 三处用各自的 `picked`；兜底循环用 `speaker`）。最终 `return roles` 前不需额外处理。

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/ai_engine/audio/test_role_binder_voiceprint.py tests/ai_engine/audio/test_role_inferrer.py -v`
Expected: PASS（新测 3 项；若存在旧 `test_role_inferrer` 也应仍通过——`bind` 向后兼容，新参数默认 None）

- [ ] **Step 5: Commit**

```bash
git add ai_engine/audio/role_binder.py tests/ai_engine/audio/test_role_binder_voiceprint.py
git commit -m "feat(voiceprint): RoleBinder 插入声纹优先级档 (manual>voiceprint>auto) + 记录 source/score"
```

---

### Task 6: backend `VoiceprintService`（库快照 / 回灌 / 读 manual 映射）

**Files:**
- Create: `backend/app/services/voiceprint_service.py`
- Test: `tests/backend/services/test_voiceprint_service.py`

**Interfaces:**
- Consumes: `Voiceprint`（Task 1）、`SpeakerRoleMap`、`ai_engine.audio.voiceprint.cosine_similarity`
- Produces: `load_library_snapshot(db) -> list[dict]`（每项 `{"role","embedding"(list[float])}`）
- Produces: `enroll_voiceprint(db, embedding: list[float], role: str, exam_id: int|None, speaker: str|None, merge_threshold: float=0.85) -> None`（同角色最近的一条若 cos≥阈值则加权平均更新+num_samples+1，否则新增）
- Produces: `load_manual_role_map(db, exam_id: int) -> dict[str, str]`（该考试 `source="manual"` 的 speaker→role）

- [ ] **Step 1: 写失败测试**

`tests/backend/services/test_voiceprint_service.py`：

```python
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.database import Base
from backend.app.models.transcript import SpeakerRoleMap
from backend.app.models.voiceprint import Voiceprint
from backend.app.services.voiceprint_service import (
    enroll_voiceprint,
    load_library_snapshot,
    load_manual_role_map,
)


class VoiceprintServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.s = Session(self.engine)

    def tearDown(self):
        self.s.close()

    def test_enroll_new_then_snapshot(self):
        enroll_voiceprint(self.s, [1.0, 0.0], "doctor", 1, "SPEAKER_00")
        self.s.commit()
        snap = load_library_snapshot(self.s)
        self.assertEqual(len(snap), 1)
        self.assertEqual(snap[0]["role"], "doctor")

    def test_enroll_merges_same_person(self):
        enroll_voiceprint(self.s, [1.0, 0.0], "doctor", 1, "S0")
        self.s.commit()
        # 几乎相同向量 (cos≈1 > 0.85) → 合并, 不新增
        enroll_voiceprint(self.s, [0.99, 0.01], "doctor", 2, "S0")
        self.s.commit()
        rows = self.s.query(Voiceprint).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].num_samples, 2)

    def test_enroll_new_when_dissimilar(self):
        enroll_voiceprint(self.s, [1.0, 0.0], "doctor", 1, "S0")
        enroll_voiceprint(self.s, [0.0, 1.0], "doctor", 2, "S1")  # 正交, 不同人
        self.s.commit()
        self.assertEqual(self.s.query(Voiceprint).count(), 2)

    def test_load_manual_role_map(self):
        self.s.add(SpeakerRoleMap(exam_id=7, speaker="S0", role="doctor", source="manual"))
        self.s.add(SpeakerRoleMap(exam_id=7, speaker="S1", role="nurse", source="auto"))
        self.s.commit()
        m = load_manual_role_map(self.s, 7)
        self.assertEqual(m, {"S0": "doctor"})


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/backend/services/test_voiceprint_service.py -v`
Expected: FAIL（模块/函数未定义）

- [ ] **Step 3: 实现 service**

创建 `backend/app/services/voiceprint_service.py`：

```python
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
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/backend/services/test_voiceprint_service.py -v`
Expected: PASS（4 项）

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/voiceprint_service.py tests/backend/services/test_voiceprint_service.py
git commit -m "feat(voiceprint): backend 声纹库服务 (快照/回灌合并/读manual映射)"
```

---

### Task 7: `AudioPipeline` 集成声纹提取 + 匹配 + 结果输出

**Files:**
- Modify: `ai_engine/audio/audio_pipeline.py`
- Test: `tests/ai_engine/audio/test_audio_pipeline_voiceprint.py`

**Interfaces:**
- Consumes: `VoiceprintExtractor`、`match_speakers`（Task 2/3）、`SpeakerRoleBinder.bind(..., voiceprint_map=...)`（Task 5）
- Produces: `AudioPipeline.__init__` 新增 `enable_voiceprint=True`、`voiceprint_model`、`voiceprint_threshold=0.5`、`voiceprint_min_seconds=3.0`、`voiceprint_library: list[dict] | None = None` 参数与 `self.voiceprint`（`VoiceprintExtractor` 或 None）。
- Produces: `AudioPipeline._run_voiceprint(audio_path, speech_segments) -> dict[str, tuple[str,float]]`（内部方法，返回 voiceprint_map；失败返回 `{}`）。
- Produces: `process()` 结果 `result` 新增键 `speaker_voiceprints: dict[str, list[float]]`（每 speaker 归一化向量，list）、`speaker_sources: dict[str,str]`、`speaker_scores: dict[str,float]`。

- [ ] **Step 1: 写失败测试**

`tests/ai_engine/audio/test_audio_pipeline_voiceprint.py`（只测新方法 `_run_voiceprint`，避开重型模型初始化：用 `__new__` 造壳对象注入 mock）：

```python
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
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/ai_engine/audio/test_audio_pipeline_voiceprint.py -v`
Expected: FAIL（`_run_voiceprint` 未定义）

- [ ] **Step 3: 集成到 `AudioPipeline`**

顶部 import 补：

```python
from ai_engine.audio.voiceprint import VoiceprintExtractor, match_speakers
```

`__init__` 参数列表末尾（`tencent_hotword_id` 之后）加：

```python
        enable_voiceprint: bool = True,
        voiceprint_model: str = "iic/speech_campplus_sv_zh-cn_16k-common",
        voiceprint_threshold: float = 0.5,
        voiceprint_min_seconds: float = 3.0,
        voiceprint_library: Optional[list[dict]] = None,
```

`__init__` 体内（`self.asr_merger = ASRMerger()` 之前）加：

```python
        # 声纹: 提取器 (ai_engine 内, CPU) + 库快照 (backend 传入) + 阈值
        self.enable_voiceprint = enable_voiceprint
        self.voiceprint_threshold = voiceprint_threshold
        self.voiceprint_library = voiceprint_library or []
        self.voiceprint = None
        if enable_voiceprint:
            self.voiceprint = VoiceprintExtractor(
                model_name=voiceprint_model,
                device="cpu",
                min_seconds=voiceprint_min_seconds,
                sample_rate=sample_rate,
            )
```

新增方法（放在 `_build_speech_segments` 之前）：

```python
    def _run_voiceprint(
        self, audio_path: str, speech_segments: list[SpeechSegment]
    ) -> dict[str, tuple[str, float]]:
        """提取每 speaker 声纹并与库快照匹配, 返回 {speaker:(role,score)}.

        任何失败都返回 {} 并降级, 不影响后续角色绑定与评分.
        """
        if not self.enable_voiceprint or self.voiceprint is None:
            return {}
        try:
            self._last_speaker_embeddings = self.voiceprint.extract_for_speakers(
                audio_path, speech_segments
            )
            vp_map = match_speakers(
                self._last_speaker_embeddings,
                self.voiceprint_library,
                self.voiceprint_threshold,
            )
            logger.info(f"[AudioPipeline] 声纹建议: {vp_map}")
            return vp_map
        except Exception as exc:
            logger.warning(
                f"[AudioPipeline] 声纹环节失败 ({type(exc).__name__}), 降级: {exc}"
            )
            self._last_speaker_embeddings = {}
            return {}
```

在 `process()` 内，阶段 7 角色绑定处改：先跑声纹，再把 `voiceprint_map` 传给 `bind`：

```python
        # ------ 阶段 6.5: 声纹提取 + 匹配 (在角色绑定前) ------
        self._last_speaker_embeddings = {}
        voiceprint_map = self._run_voiceprint(preprocessed, cleaned_segments)

        # ------ 阶段 7: 角色绑定 ------
        manual_map = manual_speaker_role_map or self.manual_speaker_role_map
        speaker_role_map = self.role_binder.bind(
            cleaned_segments, manual_map=manual_map, voiceprint_map=voiceprint_map
        )
```

在 `result = {...}` 字典里追加三个键（用 binder 记录的来源/分数 + 声纹向量）：

```python
            "speaker_voiceprints": {
                sp: [float(x) for x in vec]
                for sp, vec in getattr(self, "_last_speaker_embeddings", {}).items()
            },
            "speaker_sources": dict(getattr(self.role_binder, "last_sources", {})),
            "speaker_scores": dict(getattr(self.role_binder, "last_scores", {})),
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/ai_engine/audio/test_audio_pipeline_voiceprint.py -v`
Expected: PASS（3 项）

- [ ] **Step 5: Commit**

```bash
git add ai_engine/audio/audio_pipeline.py tests/ai_engine/audio/test_audio_pipeline_voiceprint.py
git commit -m "feat(voiceprint): AudioPipeline 集成声纹提取+匹配, 输出 sources/scores/embeddings"
```

---

### Task 8: `ExaminationPipeline` 透传声纹库快照 + manual 映射 + 配置

**Files:**
- Modify: `ai_engine/pipeline.py`（`process` 签名 + `_process_audio` 构造 `AudioPipeline` 与调用）
- Test: `tests/ai_engine/test_pipeline_voiceprint_passthrough.py`

**Interfaces:**
- Produces: `ExaminationPipeline.process(video_path, sensor_data=None, voiceprint_library=None, manual_speaker_role_map=None)`；两新参数透传到 `_process_audio`。
- Consumes: `AIEngineConfig` 的 `enable_voiceprint`/`voiceprint_model`/`voiceprint_threshold`/`voiceprint_min_seconds`（Task 4）。

- [ ] **Step 1: 写失败测试**

`tests/ai_engine/test_pipeline_voiceprint_passthrough.py`：

```python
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
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/ai_engine/test_pipeline_voiceprint_passthrough.py -v`
Expected: FAIL（`_process_audio` 不接受 `voiceprint_library`）

- [ ] **Step 3: 改 `ExaminationPipeline`**

`process` 签名（`ai_engine/pipeline.py:18`）改为：

```python
    def process(
        self,
        video_path: str,
        sensor_data: dict | None = None,
        voiceprint_library: list | None = None,
        manual_speaker_role_map: dict | None = None,
    ) -> dict:
```

在 `process` 体内调用 `_process_audio` 处，把两参数传下去（找到 `self._process_audio(audio_path)` 调用，改为带参）：

```python
        audio_events, voice_matches, transcription, audio_result = self._process_audio(
            audio_path,
            voiceprint_library=voiceprint_library,
            manual_speaker_role_map=manual_speaker_role_map,
        )
```

`_process_audio` 签名（`ai_engine/pipeline.py:275`）改为：

```python
    def _process_audio(
        self,
        audio_path: str,
        voiceprint_library: list | None = None,
        manual_speaker_role_map: dict | None = None,
    ) -> tuple[list[dict], list[dict], list[dict], dict]:
```

`AudioPipeline(...)` 构造参数追加（`tencent_hotword_id=...` 之后）：

```python
                enable_voiceprint=self.config.enable_voiceprint,
                voiceprint_model=self.config.voiceprint_model,
                voiceprint_threshold=self.config.voiceprint_threshold,
                voiceprint_min_seconds=self.config.voiceprint_min_seconds,
                voiceprint_library=voiceprint_library,
```

`pipeline.process(audio_path)` 调用改为：

```python
            audio_result = pipeline.process(
                audio_path, manual_speaker_role_map=manual_speaker_role_map
            )
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/ai_engine/test_pipeline_voiceprint_passthrough.py tests/ai_engine/test_pipeline.py -v`
Expected: PASS（新测 + 原 `test_pipeline` 回归）

- [ ] **Step 5: Commit**

```bash
git add ai_engine/pipeline.py tests/ai_engine/test_pipeline_voiceprint_passthrough.py
git commit -m "feat(voiceprint): ExaminationPipeline 透传声纹库快照/manual映射/声纹配置"
```

---

### Task 9: 落库写 source/score/suggested_role + 自动回灌

**Files:**
- Modify: `backend/app/services/transcript_service.py`（`save_audio_timeline_sync`）
- Test: `tests/backend/services/test_transcript_voiceprint_persist.py`

**Interfaces:**
- Consumes: `enroll_voiceprint`、`Voiceprint`、`SpeakerRoleMap`、audio_result 新键 `speaker_sources`/`speaker_scores`/`speaker_voiceprints`（Task 6/7）
- Produces: `save_audio_timeline_sync` 写 `speaker_role_maps` 时带 `source`（来自 `speaker_sources`，缺省 `auto`）、`score`、`suggested_role`（来自 voiceprint 命中）；对 `source=="manual"` 的 speaker 用 `speaker_voiceprints` 里的向量调 `enroll_voiceprint` 自动回灌。

- [ ] **Step 1: 写失败测试**

`tests/backend/services/test_transcript_voiceprint_persist.py`：

```python
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.database import Base
from backend.app.models.transcript import SpeakerRoleMap
from backend.app.models.voiceprint import Voiceprint
from backend.app.services.transcript_service import save_audio_timeline_sync


class TranscriptVoiceprintPersistTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.s = Session(self.engine)

    def tearDown(self):
        self.s.close()

    def test_persists_source_and_score(self):
        audio_result = {
            "segments": [],
            "speaker_role_map": {"S0": "doctor", "S1": "nurse"},
            "speaker_sources": {"S0": "voiceprint", "S1": "auto"},
            "speaker_scores": {"S0": 0.82},
            "speaker_voiceprints": {},
        }
        save_audio_timeline_sync(self.s, 5, audio_result)
        self.s.commit()
        s0 = self.s.query(SpeakerRoleMap).filter_by(exam_id=5, speaker="S0").one()
        self.assertEqual(s0.source, "voiceprint")
        self.assertAlmostEqual(s0.score, 0.82, places=4)
        self.assertEqual(s0.suggested_role, "doctor")

    def test_auto_enroll_on_manual_source(self):
        audio_result = {
            "segments": [],
            "speaker_role_map": {"S0": "driver"},
            "speaker_sources": {"S0": "manual"},
            "speaker_scores": {},
            "speaker_voiceprints": {"S0": [1.0, 0.0, 0.0]},
        }
        save_audio_timeline_sync(self.s, 6, audio_result)
        self.s.commit()
        # 人工确认的 speaker 应被回灌进声纹库
        self.assertEqual(self.s.query(Voiceprint).filter_by(role="driver").count(), 1)

    def test_no_enroll_when_not_manual(self):
        audio_result = {
            "segments": [],
            "speaker_role_map": {"S0": "doctor"},
            "speaker_sources": {"S0": "voiceprint"},
            "speaker_scores": {"S0": 0.9},
            "speaker_voiceprints": {"S0": [1.0, 0.0]},
        }
        save_audio_timeline_sync(self.s, 7, audio_result)
        self.s.commit()
        self.assertEqual(self.s.query(Voiceprint).count(), 0)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/backend/services/test_transcript_voiceprint_persist.py -v`
Expected: FAIL（source 仍恒为 "auto"、无回灌）

- [ ] **Step 3: 改 `save_audio_timeline_sync`**

顶部 import 补：

```python
from backend.app.services.voiceprint_service import enroll_voiceprint
```

把"写 speaker_role_maps"循环替换为（用 sources/scores，并对 manual 回灌）：

```python
    # 写 speaker_role_maps (带来源/声纹分数/建议角色)
    speaker_sources = audio_result.get("speaker_sources", {})
    speaker_scores = audio_result.get("speaker_scores", {})
    speaker_voiceprints = audio_result.get("speaker_voiceprints", {})
    for speaker, role in speaker_role_map.items():
        if not speaker or not role:
            continue
        source = speaker_sources.get(speaker, "auto")
        score = speaker_scores.get(speaker)
        db_session.add(
            SpeakerRoleMap(
                exam_id=exam_id,
                speaker=speaker,
                role=role,
                source=source,
                score=score,
                # 声纹命中时把建议角色一并落库 (供 Step 2 前端展示)
                suggested_role=role if source == "voiceprint" else None,
            )
        )
        # 自动回灌: 人工已确认 (source=manual) 且有声纹向量, 注册进声纹库
        if source == "manual":
            emb = speaker_voiceprints.get(speaker)
            if emb:
                try:
                    enroll_voiceprint(db_session, emb, role, exam_id, speaker)
                except Exception as exc:
                    logger.warning(f"[Transcript] 声纹回灌失败 (已忽略): {exc}")
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/backend/services/test_transcript_voiceprint_persist.py -v`
Expected: PASS（3 项）

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/transcript_service.py tests/backend/services/test_transcript_voiceprint_persist.py
git commit -m "feat(voiceprint): 落库写 source/score/suggested_role + manual speaker 自动回灌"
```

---

### Task 10: `exam_task` 读库快照 + manual 映射并传入管线

**Files:**
- Modify: `backend/app/tasks/exam_task.py`（构造 `ExaminationPipeline` 与调用 `process` 处）
- Test: `tests/backend/tasks/test_exam_task_voiceprint_wiring.py`

**Interfaces:**
- Consumes: `load_library_snapshot`、`load_manual_role_map`（Task 6）、`ExaminationPipeline.process(..., voiceprint_library=, manual_speaker_role_map=)`（Task 8）
- Produces: 任务在跑管线前读出声纹库快照与该 exam 的 manual 映射并传入 `process`。

- [ ] **Step 1: 写失败测试**

`tests/backend/tasks/test_exam_task_voiceprint_wiring.py`（提取一个纯函数化的组装点便于测；见 Step 3 说明）：

```python
import unittest
from unittest.mock import MagicMock

from backend.app.tasks.exam_task import build_pipeline_voiceprint_args


class ExamTaskVoiceprintWiringTests(unittest.TestCase):
    def test_build_args_reads_snapshot_and_manual_map(self):
        db = MagicMock()
        # patch 两个 loader 通过传入的可调用注入
        snapshot = [{"role": "doctor", "embedding": [1.0]}]
        manual = {"S0": "doctor"}
        args = build_pipeline_voiceprint_args(
            db, exam_id=9,
            _load_snapshot=lambda d: snapshot,
            _load_manual=lambda d, e: manual,
        )
        self.assertEqual(args["voiceprint_library"], snapshot)
        self.assertEqual(args["manual_speaker_role_map"], manual)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/backend/tasks/test_exam_task_voiceprint_wiring.py -v`
Expected: FAIL（`build_pipeline_voiceprint_args` 未定义）

- [ ] **Step 3: 加组装函数并接线**

在 `backend/app/tasks/exam_task.py` 顶部 import 补：

```python
from backend.app.services.voiceprint_service import (
    load_library_snapshot,
    load_manual_role_map,
)
```

加一个可测的小组装函数（放模块级）：

```python
def build_pipeline_voiceprint_args(
    db,
    exam_id: int,
    _load_snapshot=load_library_snapshot,
    _load_manual=load_manual_role_map,
) -> dict:
    """读声纹库快照 + 该考试 manual 映射, 组装成 process() 的声纹参数.

    任一读取失败降级为空 (不阻断主流程).
    """
    try:
        snapshot = _load_snapshot(db)
    except Exception as exc:
        logger.warning(f"[考试 {exam_id}] 读声纹库快照失败 (降级空): {exc}")
        snapshot = []
    try:
        manual = _load_manual(db, exam_id)
    except Exception as exc:
        logger.warning(f"[考试 {exam_id}] 读 manual 映射失败 (降级空): {exc}")
        manual = {}
    return {"voiceprint_library": snapshot, "manual_speaker_role_map": manual}
```

在 `pipeline.process(video_path, sensor_data=sensor_dict)`（`exam_task.py:108`）之前组装、并把参数带上：

```python
        vp_args = build_pipeline_voiceprint_args(db, exam_id)
        result = pipeline.process(
            video_path,
            sensor_data=sensor_dict,
            voiceprint_library=vp_args["voiceprint_library"],
            manual_speaker_role_map=vp_args["manual_speaker_role_map"],
        )
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/backend/tasks/test_exam_task_voiceprint_wiring.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/tasks/exam_task.py tests/backend/tasks/test_exam_task_voiceprint_wiring.py
git commit -m "feat(voiceprint): exam_task 读声纹库快照+manual映射传入管线"
```

---

### Task 11: 端到端集成冒烟（冷启动 → 回灌 → 命中）

**Files:**
- Test: `tests/backend/services/test_voiceprint_end_to_end.py`

**Interfaces:**
- Consumes: `save_audio_timeline_sync`、`load_library_snapshot`、`match_speakers`（Task 2/6/9）

- [ ] **Step 1: 写集成测试**

`tests/backend/services/test_voiceprint_end_to_end.py`（不加载真模型，直接用向量走"回灌→快照→匹配"闭环，验证同人复现能命中）：

```python
import unittest

import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ai_engine.audio.voiceprint import l2_normalize, match_speakers
from backend.app.database import Base
from backend.app.services.transcript_service import save_audio_timeline_sync
from backend.app.services.voiceprint_service import load_library_snapshot


class VoiceprintEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.s = Session(self.engine)

    def tearDown(self):
        self.s.close()

    def test_cold_start_then_enroll_then_hit(self):
        voice = l2_normalize(np.array([0.2, 0.5, 0.83], dtype=np.float32)).tolist()

        # 冷启动: 库空 → 无建议
        self.assertEqual(match_speakers({"S0": np.array(voice)}, load_library_snapshot(self.s), 0.5), {})

        # 第 1 场: 人工确认 S0=doctor → 自动回灌
        save_audio_timeline_sync(self.s, 1, {
            "segments": [],
            "speaker_role_map": {"S0": "doctor"},
            "speaker_sources": {"S0": "manual"},
            "speaker_scores": {},
            "speaker_voiceprints": {"S0": voice},
        })
        self.s.commit()

        # 第 2 场: 同人声纹 → 快照匹配应命中 doctor
        snapshot = load_library_snapshot(self.s)
        out = match_speakers({"S0": np.array(voice)}, snapshot, 0.5)
        self.assertIn("S0", out)
        self.assertEqual(out["S0"][0], "doctor")
        self.assertGreaterEqual(out["S0"][1], 0.99)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 跑测试确认通过**

Run: `python -m pytest tests/backend/services/test_voiceprint_end_to_end.py -v`
Expected: PASS（闭环打通）

- [ ] **Step 3: 跑全量声纹相关测试回归**

Run: `python -m pytest tests/ai_engine/audio/test_voiceprint_match.py tests/ai_engine/audio/test_voiceprint_extractor.py tests/ai_engine/audio/test_role_binder_voiceprint.py tests/ai_engine/audio/test_audio_pipeline_voiceprint.py tests/backend/ -v`
Expected: 全 PASS

- [ ] **Step 4: Commit**

```bash
git add tests/backend/services/test_voiceprint_end_to_end.py
git commit -m "test(voiceprint): 端到端冒烟 冷启动→回灌→命中 闭环"
```

---

## 部署注意（实现完成后，不属于自动化测试）

- worker 首次运行会从 ModelScope 拉 CAM++（`iic/speech_campplus_sv_zh-cn_16k-common`），走直连优先 / v2ray 代理兜底（NO_PROXY 已含 modelscope）；`ai_engine/Dockerfile` 可选加一行预下载（比照现有 Paraformer 预下载 RUN），避免首场考试冷启动慢。
- 部署遵循 `DEPLOY_GPU=0`（memory `gpu_deploy_pitfall`）；重建 api 后重启 frontend（memory `nginx_stale_upstream_pitfall`）。
- 存量 PostgreSQL 执行一次 `scripts/migrate_add_voiceprint_columns.sql`（或依赖 api 启动的 `_BOOTSTRAP_COLUMN_MIGRATIONS` 幂等 ALTER）。

## Step 2（本期不实现，仅备忘）
前端在考核详情页把"说话人角色映射"从只读升级为可编辑：展示 `suggested_role`/`score`/`locked`，高分预填，人工改并锁定后调后端接口置 `source=manual`+`locked=true`——下次该考试重跑或专门的确认接口触发回灌（本期后端 `enroll_voiceprint` 已就绪）。
