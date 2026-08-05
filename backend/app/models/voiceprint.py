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
