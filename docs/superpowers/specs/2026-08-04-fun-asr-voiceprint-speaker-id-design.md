# Fun-ASR 声纹识别（Voiceprint Speaker ID）增强设计

- 日期: 2026-08-04
- 状态: 待评审
- 参考: 微信文章《有了声纹识别，Fun-ASR 终于会"认人"了》（用户已提供正文）
- 说明: 本文取代同日先前的《Fun-ASR-Nano 升级与对外 ASR 服务设计》——那份基于对文章的错误猜测（ASR 模型升级），实际目标是**声纹识别**。

## 1. 背景与目标（已校正）

参考文章的增强点是**声纹识别（voiceprint speaker identification）**：在"转写 + 说话人分离（speaker 0 / speaker 1）"之后，用声纹自动判断每个 speaker 是谁，给出 `suggested_name + score + locked`，并用一个**成长型本地声纹库**减少人工标注；库可通过"回灌"（从已确认的历史录音里挑出该说话人的片段注册声纹）不断长大、越用越准。

映射到本项目的现有管线，几乎 1:1 对应：

| 文章概念 | 本项目现状 |
|---|---|
| 转写 + speaker 0/1 分离 | `SpeakerDiarizer`（pyannote 3.1）→ `SPEAKER_00/01/02` |
| 手动指定 speaker→身份（100% 人工） | `manual_speaker_role_map` → `SpeakerRoleBinder`，`source=manual` |
| 声纹自动建议 `suggested_name` + `score` + `locked` | **缺失** —— 待补 |
| 成长型声纹库 + "回灌"注册 | **缺失** —— DB 已预留 `source=voiceprint`（`backend/app/models/transcript.py:62`）但未实现 |

**目标：** 在考核音频管线里新增**声纹识别一步**——对每个已分离的 speaker 提取声纹、与本地声纹库比对、自动**建议角色（doctor/nurse/driver）并给出置信度**，取代"100% 人工指定 speaker→角色"。声纹库可自动/人工"回灌"成长。

**已确认的范围决策（本次澄清）：**
- **识别粒度**：声纹库内部按"单条声纹注册（个人语音实例）"存储、每条打上角色标签；匹配走最近邻，命中即返回该条的**角色**建议 + cos 相似度分数（用户选"直接建议角色"）。
- **对外访问**：本期**不做**对外 API / 服务化（用户选"暂不做对外"）。
- **声纹引擎**：**FunASR/ModelScope CAM++**（`iic/speech_campplus_sv_zh-cn_16k-common`），中文优化、CPU 可跑，契合文章"Fun-ASR 自带声纹"（用户选定）。
- **回灌回路分两步**：
  - **Step 1（本期）**：后端声纹提取 + 匹配 + **自动回灌** 端到端跑通，**不改前端**。
  - **Step 2（紧接的第二步）**：前端在现有考核页展示建议角色/score/locked + 人工确认锁定并触发回灌。

**关键约束：**
- 远端主机 GPU 驱动损坏，worker 只能 CPU（`gpu_deploy_pitfall`）。CAM++ 模型小、CPU 可跑，每场仅需为 ~3 个 speaker 各提一条声纹，相对 ASR 开销可忽略。
- 声纹在 **worker 进程内**运行（与 `ParaformerASR`/`SpeakerDiarizer` 同处），**无需新增容器**。模型走 modelscope（NO_PROXY 已含 modelscope 域名，与现有 FunASR 加载路径一致）。
- 新增/修改注释与日志一律中文（`coding_style`）。

## 2. 声纹为什么按"角色"用却要存"个人"声纹

声纹本质识别**个人**，不识别抽象角色；不同医生的声音彼此并不相似。因此"直接建议角色"的正确实现是：库里存**每一条具体的说话人声纹注册**（每条=一段具体人声），每条打上当时确认的角色标签；对新 speaker 的声纹做**最近邻匹配**，若最相似的那条 cos 分数 ≥ 阈值，就返回**那条的角色**作为建议。当同一个人复现（如反复上阵的"家属/驾驶员"标准化演员、复考的医生）时，分数高、角色建议准；这正是文章"score 越标越高、越用越准"的机制。输出粒度是角色，存储粒度是个人声纹注册。

## 3. 架构：声纹在管线中的位置

```
  preprocessed 16k mono wav
      ↓ VAD → speech segments
      ↓ SpeakerDiarizer (pyannote)      →  SPEAKER_00/01/02
      ↓ 【新增】VoiceprintExtractor      每个 speaker 聚合其片段 → CAM++ 声纹向量(192d)
      ↓ 【新增】VoiceprintLibrary.match  最近邻比对 → {speaker: (suggested_role, score)}
      ↓ SpeakerRoleBinder.bind          绑定优先级插入声纹一档(见 §5)
      ↓ ...(ASR / 清洗 / 模板匹配 不变)
      ↓ 【新增】VoiceprintLibrary.enroll 自动回灌: 对 source=manual 的 speaker 注册声纹
```

声纹提取只依赖 diarization 的 speaker 分段 + 预处理后的 wav，与 ASR 解耦，失败不影响转写与评分（返回空建议即可）。

## 4. 数据模型

**新增表 `voiceprints`（声纹库，一条注册一行）：**
- `id` PK
- `role`：doctor/nurse/driver（该条声纹被确认的角色）
- `embedding`：CAM++ 192 维向量，存 JSON/bytes（float32）
- `source_exam_id`：来源考试（可空，便于溯源）
- `source_speaker`：来源 speaker 标签（如 SPEAKER_00）
- `num_samples`：该条聚合了多少段/多少次强化（回灌合并时自增）
- `created_at` / `updated_at`

**扩展 `speaker_role_maps`（`backend/app/models/transcript.py`）：**
- 复用现有 `source`（auto/manual/**voiceprint**）；
- 新增 `score: Float`（声纹匹配 cos 分数，非声纹来源为空）；
- 新增 `suggested_role: String`（声纹建议角色，供 Step 2 前端展示，即便本期不渲染也一次性建好列，避免二次迁移）；
- 新增 `locked: Boolean default False`（人工锁定标记，Step 2 用）。

用 **alembic** 迁移（项目已用 `backend/alembic`）：一条 revision 建 `voiceprints` 表 + 给 `speaker_role_maps` 加三列。

## 5. 组件设计（Step 1）

### 组件 A：`VoiceprintExtractor`（`ai_engine/audio/voiceprint.py`）
- 封装 ModelScope CAM++ pipeline（`task='speaker-verification'`, `model='iic/speech_campplus_sv_zh-cn_16k-common'`），懒加载、CPU。
- `extract_for_speakers(wav_path, speech_segments) -> dict[str, np.ndarray]`：按 speaker 聚合其片段音频（拼接或逐段取向量后平均），产出每 speaker 一条 192d 归一化向量。
- 门槛：单 speaker 有效语音过短（如 < 3s）跳过（声纹不可靠），返回时不含该 speaker。
- 加载失败/模型缺失 → 记中文告警、返回空 dict，不抛异常（管线继续，退化为无声纹）。

### 组件 B：`VoiceprintLibrary`（`backend/app/services/voiceprint_service.py`）
- `match(embedding) -> (suggested_role, score) | None`：对库中所有注册做 cos 相似度，取最高；≥ 阈值（默认可配，暂定 0.5，与文章分档一致）才返回。
- `enroll(embedding, role, exam_id, speaker)`：新增或合并注册。合并策略：若与同角色已有某条相似度极高（如 ≥ 0.85，判定同一人），做加权平均更新并 `num_samples+1`，否则新增一条。防止库无限膨胀又能"越标越准"。
- 读写走现有 SQLAlchemy 会话；向量 JSON 序列化。

### 组件 C：管线集成（`ai_engine/audio/audio_pipeline.py` + `pipeline.py` + `config.py`）
- `AudioPipeline` 新增 `enable_voiceprint`（默认关（False），待 Step 2 确认 UI 上线后经 AI_ENABLE_VOICEPRINT 打开）、`voiceprint_threshold`、`voiceprint_min_seconds` 等参数与 `self.voiceprint`。
- 在 diarization 之后、role 绑定之前：提取每 speaker 声纹 → 调库 `match` → 得 `{speaker: (suggested_role, score)}`。
- 结果注入 `result`：每 speaker 输出 `suggested_role` + `score` + `source`，供持久化与 Step 2 前端。
- `config.py` 新增对应字段；`pipeline.py` 透传（同现有 funasr/whisper 透传模式）。
- **分层（已定，避免 ai_engine 直连 DB）：**
  - **backend**：任务开始时一次性把声纹库快照（所有注册的 `role + embedding`）读出，随其它参数传入 `AudioPipeline`；落库阶段负责 `enroll`（回灌，组件 E）。
  - **ai_engine（worker 进程内，无 DB）**：加载 CAM++ 提取每 speaker 向量 → 用传入的库快照在**内存里做最近邻 `match`** → 得 `{speaker:(suggested_role,score)}` → 交给 `SpeakerRoleBinder`（组件 D）。
  - 即：**match 在 ai_engine 内存里做（用 backend 传入的快照），enroll 在 backend 落库阶段做**。`VoiceprintLibrary`（组件 B）的 `match` 逻辑以纯函数形式在 ai_engine 复用，DB 读写只在 backend。

### 组件 D：`SpeakerRoleBinder` 优先级插入声纹档（`ai_engine/audio/role_binder.py`）
绑定优先级（高→低）改为：
1. `manual_map`（人工标注，`source=manual`）
2. **声纹建议（`source=voiceprint`，score ≥ 阈值）** ← 新增
3. 内容驱动推断（`source=auto`）
4. 兜底按发言量分配
`bind()` 增加 `voiceprint_map: dict[speaker,(role,score)]` 入参；优先级、score、source 显式表达并落 `speaker_role_maps`。

### 组件 E：自动回灌（`backend`，落库阶段）
- 在 `transcript_service` 写 `speaker_role_maps` 时，对 `source=manual`（人工已确认）的 speaker，用其声纹向量调 `VoiceprintLibrary.enroll(role)`，实现**自动回灌**（无需前端）。
- 幂等：同 exam+speaker 重复处理不产生重复注册（靠 enroll 的相似度合并 + 可选来源去重）。

## 6. Step 2（本期不实现，仅预留）
前端在现有考核详情页把"说话人角色映射"从只读升级为：展示 `suggested_role`/`score`/`locked`，高分自动预填，人工可改并"锁定"；锁定后调后端触发对该 speaker 的回灌。后端 §4 已预留 `locked`/`suggested_role`/`score` 列与 enroll 能力，Step 2 只加接口 + 前端交互。

## 7. 错误处理、测试、上线、风险

**错误处理（退化优先）：** 声纹任一环失败（模型加载、向量提取、库读写）→ 中文告警 + 返回空建议，管线退回现有"manual→内容推断→兜底"，不阻断转写与评分。`enable_voiceprint` 可一键关。

**测试：**
- `VoiceprintExtractor` 单测：mock CAM++，短音频跳过、多 speaker 聚合、加载失败降级。
- `VoiceprintLibrary` 单测：match 阈值边界、enroll 新增 vs 合并、空库返回 None。
- `SpeakerRoleBinder` 单测：声纹档优先级（manual > voiceprint > auto > 兜底）、score 落库。
- 集成冒烟：一段含 2 人的短音频，先无库 → 全 auto；人工确认一人 → 回灌 → 再跑同人音频 → 该 speaker 命中声纹建议。

**上线：**
1. alembic 迁移建表加列；
2. worker 首次加载 CAM++（modelscope 拉模型，走直连/代理兜底）；
3. 用真实考核音频验证声纹提取耗时与建议质量，校准阈值；
4. 部署遵循 `DEPLOY_GPU=0`（`gpu_deploy_pitfall`），重建 api 后重启 frontend（`nginx_stale_upstream_pitfall`）。

**风险：**
- **a. 同角色多人的库污染**：库按个人存、最近邻匹配、合并阈值高，避免把"不同医生"混成一条；阈值需实测校准（0.5 建议档 / 0.85 合并档为初值）。
- **b. 冷启动无库**：库空时全部退回现有逻辑，随人工确认/回灌逐步生效——符合"成长型"预期，不是缺陷。
- **c. 短音频/串音**：diarization 串扰会污染声纹；用 `min_seconds` 门槛 + 只取高纯度片段缓解。
- **d. 分层**：ai_engine 不应直连 DB；采用"ai_engine 出向量 / backend 做 match+enroll"分层（组件 C/E）。
- **e. 模型下载**：CAM++ 走 modelscope，代理曾出故障（`v2ray_proxy_pitfall`），首启失败需显式报错不静默。

## 8. 影响面清单
- 新增：`ai_engine/audio/voiceprint.py`、`backend/app/services/voiceprint_service.py`、`backend/app/models`（`voiceprints` 表）、一条 alembic revision、相关单测。
- 修改：`ai_engine/config.py`、`ai_engine/pipeline.py`、`ai_engine/audio/audio_pipeline.py`、`ai_engine/audio/role_binder.py`、`backend/app/models/transcript.py`（加列）、`backend/app/services/transcript_service.py`（落 score/source + 自动回灌）。
- 不动：ASR 三路逻辑、前端（Step 1 不改前端）、docker 服务拓扑（无新容器）。

## 9. 明确不做（YAGNI）
- 不做 ASR 模型升级（Fun-ASR-Nano/百炼/vLLM 全部搁置——那是先前误判的方向）。
- 不做对外 API / 服务化。
- 不做具名个人识别（只到角色粒度）。
- Step 1 不做任何前端改动。
- 不做流式/实时声纹。
