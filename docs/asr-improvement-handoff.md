# ASR 改进交接

> 状态日期：2026-09-02
>
> 适用对象：继续排查、开发和验收语音链路的工程师或 AI coding agent
>
> 原则：区分“代码事实、远端实测、历史观察、尚未验证”，不能把历史日志或模型输出当作准确率结论。

## 1. 先读结论

- 腾讯云 ASR 不再续费，后续方案只保留本地 Paraformer 主路、FunASR GPU 和 Whisper GPU；当前分支代码尚未完成腾讯默认关闭。
- 外部 FunASR/Whisper 在取得合格盲测证据前只做 observer，不得改写评分主路、阻塞生产 Celery 或自动加分。
- `ys-2060gpu` 的 RTX 2060 只有 6 GiB，FunASR 与 Whisper 不能稳定常驻同一张卡，必须按批次顺序切换。
- GPU 已证明两路“足够快”，但没有证明“足够准”。3 份真实 WAV 没有逐字人工参考稿，正式准确率仍为 `blocked_unverified_reference`。
- FunASR 的主要问题不是 GPU 速度，而是系统提示音、复读和错词；Whisper 的“水印”是模型在低信息/非语音段产生的训练语料式幻听，不是软件授权水印。
- 当前应先建设可复现实验、持久化原始诊断并用人工稿算 CER/术语/数字指标，再决定是否让任何外部 ASR 参与纠错。

## 2. 事实快照与代码边界

| 对象 | 快照 | 能说明什么 |
|---|---|---|
| 当前文档分支 | `feat/asr-whisper-dewatermark@7f672ec`（写本文前） | Whisper 水印句过滤、FunASR WS 默认开关改动及 GPU 验证设计；不是生产基线 |
| 已审查 GPU 分支 | `feat/asr-gpu-optimization@5f8343a` | observer-only、GPU 部署/基准工具、诊断增强；尚未合入当前分支或生产 |
| GitLab 生产基线 | `main@512385d` | `ys-company-01` 生产代码基线；与 GitHub `origin/main` 不同 |
| GitHub `origin/main` | `dcdb446` | 不是本轮生产部署依据，禁止混同 |
| 原始历史观察 | 2026-08-20，生产 1117 场日志/结果 | 可用于定位旧故障，不代表 2026-09-02 服务现状 |

当前分支中的 `AIEngineConfig` 仍有以下不一致，必须在合并 GPU 优化时一并收敛：

- `asr_model` 默认值仍写 `iic/SenseVoiceSmall`，但 `AudioPipeline` 实际直接实例化 `ParaformerASR`，该配置没有传入主 ASR。
- `AIEngineConfig.enable_funasr_ws=False`，但直接构造 `AudioPipeline` 时形参默认仍为 `True`。
- `AIEngineConfig.enable_tencent_asr=True`，与“不再续费”的业务决策冲突。
- 当前 `ASRMerger` 仍可能在 `all_miss` 分支选择外部候选；只有已审查 GPU 分支明确落实 observer-only。
- `AudioPipeline` 返回 `external_asr`，但现有后端持久化路径没有完整保存可审计的外部原文、参数和运行状态。

## 3. 当前语音链路

```text
视频/音频 -> 16 kHz 单声道预处理 -> FSMN-VAD 分段
          -> pyannote diarization（失败时回退 UNKNOWN_SPEAKER）
          -> 本地 Paraformer 分段转写（评分主轴）
          -> 外部 FunASR / Whisper / 腾讯云结果 -> ASRMerger
          -> 文本清洗、领域纠错、系统音分类
          -> 角色绑定、话术模板匹配 -> 多模态融合和评分
```

关键代码：

- 编排：`ai_engine/audio/audio_pipeline.py`
- 主 ASR：`ai_engine/audio/paraformer_asr.py`
- FunASR：`ai_engine/audio/funasr_ws_client.py`
- Whisper：`ai_engine/audio/whisper_http_client.py`、`whisper_watermark.py`
- 合并：`ai_engine/audio/asr_merger.py`
- 领域资源：`ai_engine/audio/hotwords.py`、`ai_engine/hotwords/`、`domain_corrector.py`
- 评分入口：`ai_engine/audio/template_matcher.py`、`ai_engine/scoring/`

VAD 是当前单点门控：检测不到有效人声会直接跳过所有 ASR。这一行为必须纳入召回率测试，不能只测 ASR 模型本身。

## 4. GPU 服务与实测

### 4.1 主机与目录

- 生产/语料机：`ssh ys-company-01`
  - 项目：`/data/sdb/Emergency-AI-Examiner`
  - 原视频：`/data/sdb/Emergency-AI-Examiner/uploads`
  - 已提取 WAV：`/data/sdb/Emergency-AI-Examiner/outputs`
- GPU 机：`ssh ys-2060gpu`
  - ASR 根目录：`/data/funasr`
  - GPU：RTX 2060，6144 MiB
  - 约束：只复制 WAV，不把原视频同步到 GPU 机
- 设计文档：`docs/superpowers/specs/2026-09-02-gpu-asr-validation-service-design.md`

计划对外地址为 `0.0.0.0:10095`（FunASR）和 `0.0.0.0:19000`（Whisper），但必须通过 `DOCKER-USER` 仅允许本机、`ys-company-01` 的 `100.64.0.3` 与 `192.168.31.28` 访问，不能裸露给其他来源。

### 4.2 固定制品

- FunASR GPU 镜像：`sha256:284fe76e28471919ab521c7988c229090137f66fac8b61a2664f7cf356c7cc82`
- Whisper GPU 镜像：`sha256:ee68e7673315fbcf158c378e71e7fe9afe0827b276c6840c585ab91987228b02`
- Whisper large-v3 snapshot：`edaa852ec7e145841d8ffdb056a99866b5f0a478`
- Whisper `model.bin` SHA-256：`69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1`
- FunASR 推荐运行起点：batch size 1，BladeDISC 关闭。

### 4.3 性能与质量信号

3 份真实 WAV 总时长 588.928 秒：

| 引擎 | 速度 | 已观察质量问题 | 能否判定准确率 |
|---|---|---|---|
| FunASR GPU | RTF 约 0.024–0.027 | 可见复读率约 0.17–0.25，系统提示音和错词明显 | 不能 |
| Whisper large-v3 GPU | 原始平均/最大 RTF 约 0.0677/0.1175；清洗后约 0.1076/0.1715 | 3 份中 1 份去水印后为空，其余仍有复读/错词 | 不能 |

一次最终 FunASR smoke：143.232 秒 WAV 用时约 3.32 秒，RTF 约 0.0232，输出 356 字/18 段；仍有明显“正确”复读，重复率约 0.243。

结论：GPU 性能满足“热服务 p95 RTF ≤ 0.5”的候选门槛，但质量没有人工参考稿，不能声称优于 Paraformer，也不能进入评分主路。

## 5. Whisper 为什么会出现“水印”

Whisper 是开源模型/代码，与输出是否会幻听无关。“中文字幕由……提供”“点赞订阅”等并非 OpenAI 加入的授权水印，而是模型在静音、背景声、机械音或低信噪比输入上生成了训练语料中常见的字幕模板。

现有黑名单只能删除已知句式，不能恢复真实语音，也不能证明剩余文本正确。正确的高性能用法应组合：固定 large-v3/中文/GPU 参数；比较 raw 与预处理 WAV；A/B VAD、无语音阈值、上下文续写和压缩率阈值；保留 raw/cleaned/删除原因；用人工稿分别计算 CER、急救术语、数字和无依据插入。

## 6. FunASR 优化判断

FunASR 当前最值得做的是输入与评测工程，不是直接微调：

1. 对同一 WAV 做 raw/现有预处理/较弱降噪 A/B，检查双重或强降噪是否损伤辅音和数字；
2. 比较 whole/compact、whole/no-hotword、30 秒静音点分段/compact，逐项只改变一个变量；
3. 把模拟人 TTS 与环境提示音作为独立标注层，避免用大量硬替换污染正常人声；
4. 缩小热词到急救术语、药物、剂量和口令，避免大热词集诱发无依据词；
5. 对“正确/天气/政策/机器人/谢谢”等连续复读建立通用检测指标，但不要用简单删除代替模型质量；
6. 有至少一个开发集和一个盲测集后，再评估 SeACo、领域自适应或微调。

当前操作性起点是 whole/compact：它在现有 3 份样本中最快且部分术语更可见，但这只是下一轮人工评测的起始配置，不是准确率优胜结论。

## 7. 参考稿与验收

用户提供的开发字幕：`/Users/allen/Downloads/8月31日.srt`。

- SHA-256：`4e2626ea09fd787c58101e536a47ce6170e13a9c924946ac6327974279d96c19`
- UTF-8，177 个 cue，其中 71 个涉及数字/计数。
- 已人工纠正，但不保证完全准确；170–177 cue 的顺序异常。
- 只能作为 development draft，源文件保持不可变，规范化副本需按时间排序，并将疑点标为 `needs_review`。
- 匹配 WAV：`ys-company-01:/data/sdb/Emergency-AI-Examiner/outputs/bd4182fd-b518-4e49-bc6f-22e1f6c59962_audio.wav`
- WAV SHA-256：`6b990b32e5afb6bc846f636050cb91cfd2e0cc8fc134e818c787fa9cfc1ea5dc`
- WAV 472.805 秒，SRT 最大时间 472.480 秒，时长约 99% 匹配。

暂定验收门槛：CER ≤15%；关键急救术语召回率 ≥95%；关键数字、剂量、比例精确率 ≥98%；人工确认的非语音区错误 ≤0.5 次/分钟；热服务 p95 RTF ≤0.5（冷启动单列）；`needs_review` 不进入严格 CER；必须另有未参与调参的盲测集。

“验收标准”表示提前约定什么数据、指标和阈值足以支持上线决策，不表示当前已达标。当前状态仍为 `blocked_unverified_reference`。

## 8. 优先待办

P0：

- 将已审查 GPU 分支以正常评审/合并流程带回目标分支，解决 observer-only、超时与诊断持久化；不要只在远端热改。
- 腾讯默认关闭并移除生产凭证依赖。
- 按设计文档部署版本化 release/current，落实端口 allowlist 和单 GPU 顺序切换。
- 规范化 `8月31日.srt`，完成逐段人工复核；再补至少一份盲测参考稿。
- 运行固定 8 组实验并生成可追溯报告，禁止用可见关键词代替 CER。

P1：

- 修复 VAD 空结果导致整条 ASR 跳过的可观测性，并评估安全回退策略。
- 统一 `AIEngineConfig`、`AudioPipeline` 构造参数与实际模型选择。
- 修复/重写 ASRMerger：外部路保持 observer，诊断必须带 engine/model/params/input SHA/status/latency/raw/cleaned。
- 检查 pyannote：历史 1117 场 `diarization_segments=0` 只可作为旧异常线索，需在当前部署重新验证根因。

P2：

- 用真实参考稿校准模板阈值和规则级假阳性/假阴性。
- 处理 `ecg_connection`、`ecg_print` 调用语音评分但没有语音模板的不可达配置。
- 修复调试 API 请求 `matched_text`、持久化字段实际为 `text` 的字段漂移。
- 在数据量足够后再评估模型微调，不在单个开发视频上训练并验收。

## 9. 复现与证据

GPU 分支内已保存主要证据入口：`docs/asr-gpu-runbook.md`、`reports/asr-gpu-smoke-summary.md`、`reports/asr-gpu/2026-08-28/`、`reports/asr-gpu/2026-08-29/`、`scripts/benchmark_external_asr.py`。

这些文件目前属于 `feat/asr-gpu-optimization@5f8343a`，合并前不能假定当前分支已有运行能力。该分支聚焦测试为 70 passed、2 optional skips；全套为 92 passed、2 skipped、8 subtests，另有 4 个与本轮 GPU 改动无关的已知失败。当前文档分支在 2026-09-02 重跑全套为 27 passed、8 subtests、4 failed：diarizer FakeTensor 缺 `shape`、2 个旧 `match_transcript` 接口测试、video annotator 假 logger 缺 `error`。

## 10. 禁止误用

- 不把“开源模型”理解为不会幻听。
- 不把 RTF、关键词可见性或去水印后的文本当准确率。
- 不让同一份开发 SRT 同时承担调参和最终验收。
- 不让 RTX 2060 上的两套大模型同时常驻。
- 不对外开放 10095/19000 而不做来源限制。
- 不把 GitHub `origin/main`、GitLab 生产 `main` 和功能分支互相替代。
- 不因文档整理创建多条功能分支；同一交付只使用用户确认的一条分支。
