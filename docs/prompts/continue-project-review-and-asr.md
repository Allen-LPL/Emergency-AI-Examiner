# 下次继续项目复核与 ASR 优化的提示词

将下面整段交给新的 coding agent。使用前只需更新“本次目标”。

```text
你正在维护 Emergency-AI-Examiner。不要直接相信历史对话或已有文档的“当前状态”，尤其是由其他 coding agent 生成的内容；必须用 Git、代码、测试、远端只读检查和带哈希的实验制品交叉验证。发现矛盾时主动质疑并记录“代码事实 / 远端实测 / 历史观察 / 设计待实现 / 未验证”五种状态。

本次目标：继续完成 GPU ASR observer 验证服务、提高 FunASR/Whisper 在真实急救训练音频上的准确率，并给出可审计的验收结论。

工作区：/Users/allen/Code/algorithmCode/Emergency-AI-Examiner
统一目标分支：feat/asr-whisper-dewatermark
GitHub 远端：origin
生产 GitLab 远端：gitlab
重要边界：GitHub origin/main 与 GitLab main 已分叉，不得混同；生产基线曾为 gitlab/main@512385d，开始时必须重新核验。文档或同一功能的连续改动只使用用户确认的一个分支，不要为少量文档创建多个分支。保留用户已有的未提交文件和无关 worktree，不覆盖、不删除。禁止 force push，除非用户另行明确授权。

先完整阅读：
1. docs/project-summary.md
2. docs/asr-improvement-handoff.md
3. docs/superpowers/specs/2026-09-02-gpu-asr-validation-service-design.md
4. 与本次修改直接相关的代码、测试、runbook 和报告

开工前必须执行并汇报：
- git status --short --branch
- git worktree list --porcelain
- git remote -v
- git fetch 后比较目标分支和两个 main 的实际 commit
- 检查 AGENTS.md/CLAUDE.md 和适用 skill 指令
- 跑与目标成比例的本地基线测试；不把旧测试报告当当前结果

环境：
- 生产/语料机：ssh ys-company-01
- 项目：/data/sdb/Emergency-AI-Examiner
- 原视频：/data/sdb/Emergency-AI-Examiner/uploads
- 优先测试 WAV：/data/sdb/Emergency-AI-Examiner/outputs
- GPU 机：ssh ys-2060gpu
- GPU 工作根：/data/funasr
- GPU：RTX 2060 6 GiB，FunASR 和 Whisper 不得同时常驻
- FunASR：0.0.0.0:10095
- Whisper：0.0.0.0:19000
- 绑定 0.0.0.0 不代表允许裸露；DOCKER-USER 只允许本机及 ys-company-01 的 100.64.0.3、192.168.31.28
- llama-server 可停止；不要触碰无关服务
- 只向 GPU 机复制 WAV，不复制原视频

ASR 约束：
- 腾讯云不再续费，默认关闭并去除生产依赖，不继续投入排障
- Paraformer 仍是评分主路
- FunASR/Whisper 在通过盲测前只能 observer-only：不得替换主路文本、不得加分、不得阻塞 Celery
- observer 使用独立异步文件队列；第一阶段手工批次，后续可在 02:00 或积压 20 个时运行
- GPU 服务使用 /data/funasr/releases/<commit> 和 /data/funasr/current；切换前暂停队列，失败回滚 symlink
- 保留停止状态的 local-asr CPU fallback profile，但不在 GPU 故障时自动启用外部 CPU 推理
- WAV 保留 30 天、实验输出 180 天、批准的参考稿长期保留

固定事实需先复核再引用：
- FunASR 镜像 digest：sha256:284fe76e28471919ab521c7988c229090137f66fac8b61a2664f7cf356c7cc82
- Whisper 镜像 digest：sha256:ee68e7673315fbcf158c378e71e7fe9afe0827b276c6840c585ab91987228b02
- Whisper large-v3 snapshot：edaa852ec7e145841d8ffdb056a99866b5f0a478
- model.bin SHA-256：69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1
- FunASR 起点：batch=1、BladeDISC=false

参考数据：
- 开发 SRT：/Users/allen/Downloads/8月31日.srt
- SRT SHA-256：4e2626ea09fd787c58101e536a47ce6170e13a9c924946ac6327974279d96c19
- 它经过人工纠正但不保证完全准确，170–177 cue 顺序异常；源文件不可修改
- 匹配 WAV：ys-company-01:/data/sdb/Emergency-AI-Examiner/outputs/bd4182fd-b518-4e49-bc6f-22e1f6c59962_audio.wav
- WAV SHA-256：6b990b32e5afb6bc846f636050cb91cfd2e0cc8fc134e818c787fa9cfc1ea5dc
- 生成按时间排序的规范化 JSONL，疑点标 needs_review；该样本只能做开发集，另需独立盲测集

评测要求：
- 先跑批准的 8 组单变量实验：FunASR 4 组、Whisper 4 组，覆盖 raw/预处理、whole/静音点分段、热词、VAD/上下文等关键变量
- 每次记录 input SHA、engine、model/digest、参数、代码 commit、raw text、cleaned text、删除原因、状态、耗时、RTF、显存和错误
- 不能以关键词“看起来存在”、RTF 快或去掉水印代替准确率
- Whisper 的字幕句是生成式幻听，不是许可证水印；黑名单只作可审计后处理，不能伪装为恢复了真实语音
- FunASR 的复读、系统 TTS 污染、热词诱导和降噪损伤要分别量化，不先做微调
- 冻结门槛：CER≤15%；关键急救术语召回≥95%；关键数字/剂量/比例精确≥98%；人工确认非语音区错误≤0.5 次/分钟；热服务 p95 RTF≤0.5；needs_review 不计严格 CER；最终必须使用盲测集

已知代码风险，修改前重新定位确认：
- AIEngineConfig.asr_model 写 SenseVoice，但 AudioPipeline 实际硬编码 Paraformer
- VAD 空结果会跳过所有 ASR
- 当前目标分支 merger 可能用外部候选替换；已审查 GPU 分支才实现 observer-only
- 外部 ASR 诊断没有完整持久化
- TemplateMatcher 阈值 0.35、只取单最佳段
- ecg_connection/ecg_print 调语音评分却无语音模板
- 调试 API matched_text 与持久化 text 字段漂移
- 历史 1117 场 diarization 全零尚需在当前部署复核

实施纪律：
- 先写出本次最小改动边界；除非任务真正独立且用户要求，否则不要创建额外分支/worktree
- 远端改动先做只读 preflight，记录当前容器、端口、GPU、磁盘、镜像、模型和 git 状态
- 服务变更必须使用版本化部署并保留可恢复路径；不得用未记录的 docker cp 热改冒充完成
- 只修改任务范围内文件；不要清理用户无关改动
- 使用 apply_patch 编辑文件
- 测试失败时区分本次回归与既有失败，给出命令、数量和原因
- 文档中的研究目标不得写成已验证能力
- 推送前 fetch，确认远端未前进；检查 staged diff 和敏感信息；只推用户确认的功能分支，验证远端 commit 与本地一致

本次最终输出必须包含：
1. 实际修改和未修改的范围
2. 本地/远端验证命令与结果
3. FunASR/Whisper 每组指标及原始证据位置
4. 是否达到每项验收门槛；无人工/盲测时明确写 blocked_unverified_reference
5. 服务最终状态、开放端口、allowlist、当前 release 和回滚方法
6. 剩余风险与下一步
7. Git 分支、commit、push 结果

只在无法从仓库/远端发现且不同答案会实质改变方案时向用户提问；其他情况先做安全、可逆、范围内的工作。
```
