# Emergency-AI-Examiner 项目综述与后续路线

> 盘点日期：2026-09-02
>
> 文档目的：用一个入口说明项目业务、代码、部署、验证证据、待办和本轮 Q&A 决策。
>
> 可信度规则：代码与可复现实测优先；设计稿是待实现方案；历史日志只能说明当时发生过什么。

## 1. 项目定位

Emergency-AI-Examiner 是院前急救（CPR/AED/三人协同）视频考核系统。用户上传含音频的考试视频，后台异步分析动作、话术、时序和传感器事件，输出 100 分制评分、时间轴、标注视频和报告。

```text
上传视频 -> FastAPI 建档 -> Celery 异步任务
         -> 视频检测/跟踪/姿态/动作
         -> 音频 VAD/说话人/ASR/话术匹配
         -> 多模态统一时间轴 -> 38 条评分规则
         -> 数据库存档 -> 前端详情/报告
```

当前评分规则共 38 条，总分 100；其中 16 条语音相关规则影响最高 24 分。语音识别错误会直接扩大为评分错误，因此“识别得快”不能替代规则级准确性验证。

## 2. 系统组成

| 层 | 当前实现 | 主要风险 |
|---|---|---|
| 前端 | React 18、TypeScript、Ant Design/Tailwind | 展示依赖后台事件字段稳定性 |
| API/任务 | FastAPI、SQLAlchemy、PostgreSQL、Redis、Celery | 长任务、部署版本与远端热改可能漂移 |
| 视频 | YOLOv8、ByteTrack、姿态和规则动作识别 | 研究报告中的高级视觉能力不等于已落地能力 |
| 音频 | FSMN-VAD、pyannote、Paraformer、可选 FunASR/Whisper/腾讯 | VAD 单点门控、说话人异常、外部 ASR 幻听 |
| 融合/评分 | EventMerger、TemplateMatcher、ScoringEngine | 模板阈值低、单最佳段、部分规则配置不可达 |
| 部署 | Docker Compose、CPU/GPU overlay | 两台服务器职责不同，GitHub/GitLab 主分支不同 |

核心入口：`backend/app/tasks/exam_task.py`、`ai_engine/pipeline.py`、`ai_engine/audio/audio_pipeline.py`、`ai_engine/scoring/`。

## 3. 仓库与环境边界

### 3.1 Git

- 当前统一交付分支：`feat/asr-whisper-dewatermark`。
- GitHub `origin`：代码协作远端；本轮只推送上述功能分支，不推 `main`。
- GitLab `gitlab/main@512385d`：`ys-company-01` 的生产基线。
- GitHub `origin/main@dcdb446` 与 GitLab `main` 已分叉，禁止把二者当作同一个 main。
- `feat/asr-gpu-optimization@5f8343a` 是保留的已审查开发分支，包含 GPU 代码、runbook 和实验证据，尚未合并。
- 文档整理不需要多个分支。本轮临时 `feat/gpu-asr-validation-service` 只用于取回设计稿，设计稿进入当前分支后应删除临时 worktree/本地分支。

### 3.2 服务器

| 主机 | 路径/资源 | 职责 |
|---|---|---|
| `ys-company-01` | `/data/sdb/Emergency-AI-Examiner` | 当前业务服务、原视频和 WAV 来源 |
| `ys-company-01` | `uploads/`、`outputs/` | 真实视频、已提取 16 kHz WAV；测试优先取 WAV |
| `ys-2060gpu` | `/data/funasr`，RTX 2060 6 GiB | 独立 Docker 部署 FunASR/Whisper，离线验证 |

GPU 机端口约定：FunASR `0.0.0.0:10095`、Whisper `0.0.0.0:19000`；必须做来源 allowlist。两模型因显存限制按批次串行切换，不并发常驻。

## 4. 截至 2026-09-02 的验证结论

### 已验证

- GPU 镜像、模型和 3 份真实 WAV 已形成可追溯 SHA-256 证据。
- FunASR GPU RTF 约 0.024–0.027；Whisper GPU 原始 RTF 平均约 0.0677、最大约 0.1175，性能均明显满足候选门槛。
- RTX 2060 上 FunASR 整卡约 2.8–3.2 GiB，Whisper 约 3.7 GiB，不能稳定共存。
- Whisper 已知字幕水印句可被清洗，但清洗可能把整份结果变为空；这只是异常抑制，不是准确率提升。
- FunASR 在样本中仍有约 0.17–0.25 的明显复读信号；单次 143.232 秒 smoke 虽仅用约 3.32 秒，仍大量重复“正确”。
- 已审查 GPU 分支聚焦测试 70 passed、2 optional skips；全套 92 passed、2 skipped、8 subtests、4 个已知非本轮失败。
- 当前分支全套测试重跑为 27 passed、8 subtests、4 failed，不能宣称测试全绿。
- 现有 5 页《多模态视觉感知的技术报告》PDF 已逐页渲染检查，无明显裁切、重叠或缺字。

### 未验证或不能外推

- 3 份 GPU 样本没有可靠逐字稿，无法计算正式 CER，不能断言 FunASR/Whisper“更准”。
- `8月31日.srt` 是经人工纠正但不保证完全准确的开发稿，且尾部 cue 顺序异常；不能单独充当最终验收集。
- 历史 1117 场全部 diarization 为零是重要异常线索，但没有在当前部署重新完成根因验证。
- 视觉技术报告中的“2000+ 脱敏样本”、`MAE < 5 mm`、频率误差 `<3/min` 等属于研究陈述或目标，不应写成当前系统已验证能力。
- GPU 优化代码尚未合入当前交付分支或生产，不能因远端跑过实验就视为产品已实现。

## 5. 关键问题判断

### ASR 效果为什么差

不是单一模型问题，而是输入、分段、模型、后处理和评分放大共同造成：模拟人 TTS 与人声混叠；VAD 可能漏段；强/重复降噪可能损伤语音；大热词与 prompt 可能诱导幻听；FunASR 出现复读；Whisper 在低信息段产生字幕式幻听；硬纠错可能把错误伪装成正确；模板匹配再把 ASR 偏差转成评分。

优化有可能，但必须用同源音频逐变量 A/B 和人工参考稿证明。优先级应是评测闭环与 observer 诊断，其次才是模型微调。

### Whisper 为什么有“水印”

它是生成式 ASR 幻听，不是开源许可证水印。模型在静音、噪声或域外音频上复现了训练集中常见的字幕/频道文本。黑名单只能减小已知假阳性；正常高性能使用需要 GPU、固定模型/参数、VAD/无语音门槛、上下文策略、异常指标和人工 CER 联合约束。

### 腾讯云为什么没有实现功能

历史生产日志显示开关/凭证存在但返回 0 字且没有抛出异常；现有证据不足以唯一归因到凭证、接口状态、格式、任务轮询或结果解析。由于业务明确不续费，不再投入排障，正确动作是默认关闭、移除依赖和残留凭证，而不是继续把它算作第三路冗余。

### “验收标准”是什么

它是上线前预先冻结的数据、指标和阈值，用于阻止凭主观挑样本宣布成功。本项目暂定：CER ≤15%、关键术语召回 ≥95%、关键数字/剂量/比例精确 ≥98%、确认非语音区错误 ≤0.5 次/分钟、热服务 p95 RTF ≤0.5，并要求独立盲测集。

## 6. 技术审查发现

- `AIEngineConfig.asr_model` 默认 SenseVoice，但实际 AudioPipeline 硬编码 Paraformer，配置未生效。
- VAD 返回空会跳过所有 ASR，缺少安全回退与完整失败诊断。
- 当前分支的 merger 仍可能用外部候选替换；已审查 GPU 分支才实现 observer-only。
- 外部 ASR 原始结果、清洗结果、参数、耗时和异常尚未完整持久化到业务结果。
- TemplateMatcher 阈值 0.35 且每条规则只取全局最佳段，需要用规则级真值校准。
- `ecg_connection` 与 `ecg_print` 合计 4 分调用语音评分路径却无对应语音模板，属于不可达配置。
- 调试 API 使用 `matched_text`，已持久化事件字段为 `text`，存在字段漂移。
- pyannote 历史全失败会把角色退化成 doctor，可能污染多人协同评分。
- README、`audio-pipeline.md` 和部署文档包含过时模型/端口/性能描述，后续应以代码与本综述校正。

## 7. 后续路线

### P0：形成可信 ASR 闭环

1. 正常评审并合并 `feat/asr-gpu-optimization` 的 observer-only、超时、部署与诊断能力。
2. 腾讯 ASR 默认关闭；FunASR/Whisper 只接异步离线 observer 队列，生产 Celery 不等待。
3. 在 `/data/funasr/releases/<commit>` 部署版本，`current` 原子切换；GPU 队列暂停后再切模型。
4. 规范化并复核 `8月31日.srt`，另建至少一个盲测集。
5. 完成 8 组固定 A/B：FunASR 4 组、Whisper 4 组，比较 raw/降噪、whole/静音点分段、热词/VAD/上下文设置。
6. 报告 CER、术语、数字、幻听、空输出、RTF 和显存，按冻结阈值做 Go/No-Go。

### P1：修复链路一致性

- 统一配置默认值和实际模型注入；消除 SenseVoice/Paraformer 文档漂移。
- 增加外部结果持久化、任务状态、输入 SHA 和参数指纹。
- 验证 VAD/diarization 失败原因，设计有审计信息的回退。
- 修复评分模板不可达规则、字段漂移，并建立规则级回归集。
- 修复当前 4 个已知测试失败后再将主分支测试全绿作为合并门槛。

### P2：有数据后再优化模型

- 精简热词与硬纠错，基于 A/B 保留有效项。
- 用开发集调参数、盲测集验收，避免数据泄漏。
- 数据规模足够时才评估 SeACo、领域微调或更换模型。
- 将视觉研究方案拆成可测里程碑，不把技术设想混入当前能力清单。

## 8. Q&A 决策记录（Q1–Q28）

本节合并重复确认，保留最终决定。

| 决策组 | 最终决定 |
|---|---|
| Q1–Q4 范围 | 仅 FunASR+Whisper；RTX 2060 顺序 A/B；外部 observer-only；逐字人工稿后补 |
| Q5–Q11 执行 | 按批次切模型；先升级已审查 worker 再切 URL；保留停止状态的本地 CPU ASR fallback profile；人工稿前只做诊断/参数/VAD/预处理 A/B；评分保守；热服务 RTF ≤0.5 |
| Q12–Q15 安全与参考 | 10095/19000 虽绑定 `0.0.0.0` 但必须 allowlist；SRT 为不完全可靠人工稿；复制到 GPU 参考目录并哈希；冻结 CER/术语/数字/幻听/RTF 门槛 |
| Q16–Q21 数据与部署 | 原 SRT 不改，生成排序 JSONL，疑点标 `needs_review`；该视频只作开发集；独立异步验证队列；先跑 8 组实验；只放行生产机 IP；使用 releases/current 和共享缓存/报告 |
| Q22–Q27 生产策略 | 生产基线为 GitLab `512385d`；业务任务不等待 observer；先手工批次，后续积压 20 个或 02:00 触发；WAV 30 天、输出 180 天、批准参考长期保留；不传视频；疑点不计严格 CER；回滚 current 并暂停队列，不自动转 CPU 外部路 |
| Q28 授权 | 已授权按设计实施与远端操作；当前阶段先完成文档、版本控制和安全推送，服务代码仍需按正式合并流程实施 |

## 9. 文档导航与优先级

1. 本文：当前项目总入口和事实边界。
2. `docs/asr-improvement-handoff.md`：ASR 专项实测、问题与验收。
3. `docs/superpowers/specs/2026-09-02-gpu-asr-validation-service-design.md`：已批准、尚待完整实施的 GPU 验证服务设计。
4. `docs/architecture.md`、`docs/audio-pipeline.md`、`docs/deploy.md`、`docs/scoring_rules.md`：模块说明；冲突时以当前代码和本文日期较新的校正为准。
5. `docs/《多模态视觉感知的技术报告》.md/.pdf`：视觉研究材料；其中指标需另行核验。
6. `docs/prompts/continue-project-review-and-asr.md`：下次继续工作的提示词。

## 10. 下一次开始前

先核对 `git status`、当前分支、全部 worktree、GitHub/GitLab 远端头和目标服务器真实状态。不要假设上次会话中的容器仍在运行，也不要因为只有文档差异而创建多条分支。下一步推荐先将 GPU 优化分支以可审查方式带回当前目标分支，再实现参考稿规范化和离线 observer 队列。
