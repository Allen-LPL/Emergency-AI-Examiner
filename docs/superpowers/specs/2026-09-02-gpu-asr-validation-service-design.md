# GPU 多路 ASR 验证服务设计

日期：2026-09-02

生产基线：`gitlab/main@512385d8d0f2276948fc176faefe9e7eca41bd24`

目标分支：`feat/gpu-asr-validation-service`

## 1. 目标与结论边界

本设计把 FunASR 与 Whisper 验证服务迁移到
`ys-2060gpu:/data/funasr`，并建立不会阻塞或改写考试评分的异步验证链路。
RTX 2060 只有 6 GiB 显存，两模型必须按批次串行运行，禁止同时常驻。

本阶段的目标是：

1. 让生产任务把可复现的 observer-only ASR 作业写入文件队列；
2. 在 GPU 主机按“整批 FunASR → 释放 → 整批 Whisper”执行；
3. 保存原始输出、清洗输出、模型身份、参数、错误、耗时和指标；
4. 使用一个人工粗校训练视频建立开发集和第一轮实验；
5. 为后续人工参考稿和盲测集准备严格、不会数据泄漏的验收工具。

本阶段不宣称准确率已经达标，不让外部 ASR 参与自动评分，不训练或微调模型，
也不续用腾讯云 ASR。现有生产评分主路仍是应用内 Paraformer。

## 2. 已确认事实

### 2.1 当前部署

- `ys-company-01:/data/sdb/Emergency-AI-Examiner` 当前运行
  `main@512385d8d0f2276948fc176faefe9e7eca41bd24`。
- 该版本会在单个考试任务中并发调用旧 FunASR、Whisper 和已启用的腾讯云路径，
  不符合 6 GiB GPU 的串行约束。
- 已复审的 observer-only 和结构化错误修复位于
  `feat/asr-gpu-optimization@5f8343a8fc5f7d2277c08e1c66608235afd09bcf`，
  但不能把整个历史直接覆盖生产基线；实现时必须按功能和测试移植。
- `ys-2060gpu` 的 FunASR GPU 镜像摘要为
  `sha256:284fe76e28471919ab521c7988c229090137f66fac8b61a2664f7cf356c7cc82`；
  成功配置为 batch 1、BladeDISC false。
- Whisper GPU 镜像摘要为
  `sha256:ee68e7673315fbcf158c378e71e7fe9afe0827b276c6840c585ab91987228b02`，
  large-v3 snapshot 为 `edaa852ec7e145841d8ffdb056a99866b5f0a478`，
  `model.bin` SHA-256 为
  `69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1`。
- FunASR 实测整卡约 2.8–3.2 GiB，Whisper 实测约 3.7 GiB；二者相加超过
  6 GiB，且尚未计瞬时峰值。

### 2.2 开发参考集

用户提供的 `/Users/allen/Downloads/8月31日.srt`：

- SHA-256：`4e2626ea09fd787c58101e536a47ce6170e13a9c924946ac6327974279d96c19`；
- UTF-8，177 个 cue；
- 人工纠正过，但不保证完全准确；
- cue 170–177 在文件末尾发生时间回跳，必须按时间排序；
- 71 个 cue 主要包含数字或计数，适合数字识别分析；
- 疑似错字不得由程序擅自改写。

它与以下媒体约 99% 匹配：

- 视频：`ys-company-01:/data/sdb/Emergency-AI-Examiner/uploads/oss/bd4182fd-b518-4e49-bc6f-22e1f6c59962.mp4`；
- WAV：`ys-company-01:/data/sdb/Emergency-AI-Examiner/outputs/bd4182fd-b518-4e49-bc6f-22e1f6c59962_audio.wav`；
- WAV SHA-256：`6b990b32e5afb6bc846f636050cb91cfd2e0cc8fc134e818c787fa9cfc1ea5dc`；
- WAV 时长 472.805011 秒，SRT 最大 cue 结束时间 472.480 秒。

该样本只能作为开发集。最终验收必须使用之后提供、按完整 session 隔离的盲测参考稿。

## 3. 备选架构与选择

### 3.1 选定：文件队列 + 宿主机批次编排器

生产 worker 在考试主任务结束后，只把验证作业清单原子写入持久化目录。宿主机批次编排器
领取作业，通过现有 SSH/rsync 将 WAV 和 manifest 复制到 GPU 主机，先运行整批 FunASR，
释放其容器后再运行整批 Whisper，最后把结果拉回应用服务器归档。

优点：

- 不给生产 Celery 增加模型等待时间；
- 不需要把 SSH 私钥放入容器；
- 不新增无认证管理 API 或管理端口；
- 文件和状态天然可检查、可恢复、可重放；
- 手动运行和后续定时运行使用同一入口。

代价是结果不是实时返回；这与已确认的离线 observer-only 目标一致。

### 3.2 未选：每条考试在线切换模型

每条考试都切换容器会把最长约 660 秒冷启动计入请求，并增加切换失败面，不能满足热服务
RTF 目标，也不能稳定承载生产任务。

### 3.3 未选：GPU 管理 API

新增常驻控制 API 需要认证、授权、状态机、上传协议和新的攻击面。第一阶段没有必要。

## 4. 组件与边界

### 4.1 Observer 作业生产器

生产器运行在现有应用 worker 中，但不执行外部 ASR。它在主评分和持久化完成后创建一个
版本化 JSON manifest，并通过“写临时文件 → `fsync` → 同目录原子 rename”进入
`pending/`。

作业最少包含：

- schema version；
- job UUID、exam ID、创建时间和 30 天到期时间；
- WAV 绝对宿主路径、相对归档名、大小、时长、采样率、声道、位深和 SHA-256；
- `observer_only=true`；
- 请求的实验矩阵版本；
- 生产代码 commit；
- 不包含腾讯凭证、用户密钥或评分修改指令。

无法找到 WAV、无法计算摘要或无法写队列时，只记录结构化警告，不改变考试任务成功状态。

### 4.2 文件队列状态机

应用服务器目录：

```text
outputs/asr_validation_queue/
├── pending/
├── inflight/
├── complete/
├── error/
└── results/
```

批次编排器通过同一文件系统内的原子 rename 领取作业。每个 job 只能处于一个状态目录；
结果以 job UUID 为目录保存。中断后，带 lease 时间戳的 inflight 作业可由显式恢复命令重新入队，
不得静默重复提交。

第一阶段由运维手动触发。稳定后使用宿主机 timer，在每天 02:00 或 pending 达 20 条时运行。
同一时间只允许一个批次编排器，通过宿主机 `flock` 保证。

### 4.3 GPU 发布布局

`ys-2060gpu` 使用：

```text
/data/funasr/
├── releases/<git-commit>/
├── current -> releases/<git-commit>
└── shared/
    ├── models/funasr/
    ├── models/whisper/
    ├── reference_sets/
    ├── jobs/{pending,inflight,complete,error}/
    ├── reports/
    └── locks/
```

发布包必须包含 Git commit、文件清单、每个文件 SHA-256、Compose 展开配置摘要和构建时间。
模型与报告是共享数据，不进入 release，也不因回滚删除。

发布步骤先创建新 release、校验清单和 Compose，再原子切换 `current`，最后部署服务。
失败时将 `current` 恢复到上一 release；验证队列暂停并保留作业，不自动切回旧 CPU 外部服务。
现有 `/data/funasr` 顶层文件在新布局验证前保留，不做破坏性删除。

### 4.4 GPU 服务生命周期

两个服务共享一把 `/data/funasr/shared/locks/gpu-asr.lock`。任何部署、切换或 benchmark 都必须
持锁。合法状态为：

```text
none → funasr → none → whisper → none
```

禁止 `funasr + whisper`。每次状态迁移必须验证容器 identity、镜像摘要、健康状态、实际 GPU
进程、显存、退出后的显存释放，以及未触碰无关容器。

FunASR 固定 batch 1、BladeDISC false。Whisper 固定 large-v3 snapshot、
`int8_float16`、中文。模型身份或参数变化必须产生新的实验矩阵版本。

### 4.5 网络和来源限制

按用户决定，两服务发布：

- FunASR：`0.0.0.0:10095 → container:10095`；
- Whisper：`0.0.0.0:19000 → container:9000`。

端口发布和过滤规则必须在同一个受控发布步骤中完成；禁止出现先开放、后加规则的窗口。
幂等防火墙脚本在 `DOCKER-USER` 中创建专用链，只允许：

- `ys-company-01` Tailscale 地址 `100.64.0.3`；
- `ys-company-01` LAN 地址 `192.168.31.28`；
- GPU 本机产生的合法本地访问；
- established/related 返回流量。

对 10095/19000 的其他转发流量明确拒绝。脚本不得清空或覆盖现有防火墙规则，必须提供
`check`、`apply` 和 `remove` 子命令；`remove` 只删除本项目专用链和 jump。发布前后都要从
允许来源和一个非允许来源验证。Docker 发布可能绕过普通 UFW，不能只配置 UFW。

FunASR 当前使用过期自签名证书且客户端关闭证书验证，因此只能把来源白名单当作第一阶段
边界；不得把它描述为端到端身份认证。后续若服务跨不受信网络，必须增加正式证书和认证网关。

### 4.6 应用侧外部 ASR 行为

实现时从已复审分支按功能移植：

- 腾讯云默认关闭，且不再进入验证矩阵；
- FunASR/Whisper 成功、真实空结果和结构化错误必须可区分；
- 空中间 WebSocket 包不能提前结束 FunASR；
- raw/client-cleaned/final-cleaned 文本、segments、elapsed、error 和质量指标可保存；
- merger 只能操作 Paraformer 字典副本并生成匹配诊断；
- 外部候选不得改写 `SpeechSegment.raw_text`、模板匹配输入或评分结果。

生产任务不再同步调用远端 FunASR/Whisper，只生成验证作业。现有本机 CPU FunASR 和 Whisper
移动到 `local-asr` Compose profile，远端链路验证通过后停止常驻，但镜像和模型保留供人工回退。

### 4.7 结果归档

每个引擎/配置/样本产生不可覆写 JSONL，至少保存：

- sample/job identity 与 WAV SHA-256；
- engine、模型 revision、镜像 digest、完整解码参数；
- raw response、raw text、各清洗阶段、segments 和 timestamps；
- status（`ok`、`empty`、`error`）、结构化错误和耗时；
- GPU 显存采样语义、RTF 和可疑重复指标；
- 对应参考集版本、规范化规则版本和指标工具版本。

同一路径已存在时必须拒绝覆盖。运行完成后生成目录清单和 SHA256SUMS。

## 5. 参考集与指标

### 5.1 原始与派生参考

原始 SRT 以给定字节只读保存到：

```text
/data/funasr/shared/reference_sets/2026-08-31/source/8月31日.srt
```

派生 `normalized_reference.jsonl`：

- 按 `(start_ms, end_ms, original_index)` 排序；
- 保留 original index、原始文本和规范化文本；
- 只规范空格、标点和冻结的数字表示；
- 不自动修复疑似语义错字；
- review status 为 `provisional`、`accepted` 或 `needs_review`；
- 每次人工变更生成新 reference revision 和 SHA-256，不原地覆盖。

当前文件整体是 `draft_reference`。可以报告全量 provisional CER，但不得用它触发上线门槛。
严格 CER 只计算 `accepted` cue；`needs_review` 不进入分母，并单独报告数量、时长和覆盖率。

### 5.2 指标

报告至少包含：

- micro/macro CER，以及 substitution/deletion/insertion；
- 急救关键术语 precision、recall、F1 和误插入次数/小时；
- 数字短语 exact match、digit edit rate、错误数字插入次数/小时；
- subtitle 覆盖区与未覆盖区的输出分布；在未人工标注静音前，未覆盖区输出不得命名为
  “幻觉率”；
- RTF、端到端 p50/p95、错误率和显存采样最大值；
- 按短口令、长句、计数、多人重叠和噪声分层（只有具备对应人工标签时才报告）。

冻结的自动评分候选门槛为：

- 整体 CER ≤ 15%；
- 急救关键术语召回率 ≥ 95%；
- 关键数字、剂量和比例 exact match ≥ 98%；
- 人工确认无语音区错误输出 ≤ 0.5 次/分钟；
- 热服务 p95 RTF ≤ 0.5。

任一门槛未满足，或盲测集尚未建立，外部 ASR 都保持 observer-only。

## 6. 第一轮实验

同一开发 WAV、同一 reference revision、同一指标代码按以下顺序执行。每个配置只改变明确列出的
变量，前一个配置的其余参数保持固定。

### 6.1 FunASR 四组

| ID | 配置 |
| --- | --- |
| F0 | Paraformer-large，整段，ITN off，无热词 |
| F1 | F0 + VAD/安静点分段，最长 30 秒，保留边界元数据 |
| F2 | F1 + compact 热词，统一权重 20 |
| F3 | F1 + compact 热词，统一权重 50 |

### 6.2 Whisper 四组

| ID | 配置 |
| --- | --- |
| W0 | 当前 large-v3、int8_float16、zh、VAD、短提示配置 |
| W1 | W0，但无 initial prompt，显式固定 beam/temperature 等解码参数 |
| W2 | W1，但将 VAD 最短静音从当前默认缩短为 800 ms，边界 padding 400 ms |
| W3 | W2，但 `condition_on_previous_text=false` |

Whisper Web API 若不能完整暴露参数，实验 runner 必须直接调用固定版本 faster-whisper，不能把
服务默认值当成已固定参数。

分别从 F0–F3、W0–W3 选一个开发集 Pareto 候选，再各自比较原始 PCM 与现有强降噪 WAV。
该比较是额外确认实验，不把所有变量做笛卡尔积。

选择候选时先满足错误完整性和 RTF，再比较 provisional CER、术语和数字指标；开发集最优只决定
下一轮候选，不能直接晋升生产评分。

SeACo-Paraformer、Whisper medium/turbo、语音分离、说话人归属改造和模型微调属于第二阶段，
不在本实施范围。

## 7. 数据保留与隐私

- 复制到 GPU 的普通待验证 WAV 在创建后 30 天删除；删除任务必须核对 manifest 路径和 hash，
  只处理 shared jobs 下的受管文件。
- ASR 原始输出、参数、模型版本、指标和哈希保留 180 天。
- 已批准开发集、参考稿和哈希长期保留，只能人工删除。
- GPU 主机不复制原始视频，只复制 WAV。
- 清理必须先 dry-run，记录被清理 job ID 和文件；不得使用未解析变量或宽泛递归路径。

## 8. 失败处理与可观测性

- 作业生产失败：记录警告，主考试任务仍成功；不得生成伪空 ASR 结果。
- WAV hash/格式不符：作业进入 error，不调用模型。
- 服务预检或推理失败：为该样本写 `status=error`，不得变成 `empty` 或部分 `ok`。
- 某个 FunASR 配置失败：其余样本仍记录明确错误；释放 GPU 后可继续 Whisper，报告标记矩阵不完整。
- 服务切换或显存释放失败：停止批次，不启动下一模型。
- 结果回传失败：GPU 结果保持不可覆写，作业保留 inflight/error 供显式恢复。
- 生命周期、样本、结果和清理日志不得包含凭证。

## 9. 验证与上线顺序

1. 在新分支移植 observer-only 客户端和测试，验证生产评分文本不变。
2. 实现 reference parser、指标和文件队列，全部以本地 fixture 做 TDD。
3. 实现 GPU release、生命周期、端口和白名单脚本；先在静态/模拟测试验证幂等和失败行为。
4. 创建新 GPU release，先应用来源限制，再发布端口；验证允许与拒绝来源。
5. 复制批准的 WAV/SRT，核验上述固定 SHA-256；生成 draft reference。
6. 手动运行第一批 8 组和两个预处理确认实验，归档完整结果。
7. 只读比较评分输入/输出，确认 observer 作业对生产评分零影响。
8. 重建并灰度应用 worker；本地 CPU ASR 移入 profile，确认远端验证链后停止常驻。
9. 在人工盲测稿到位前，状态保持 `blocked_unverified_reference`。

## 10. 测试要求

- 所有生产行为修改严格测试先行，保留 RED→GREEN 证据。
- 单元测试覆盖队列原子性、schema、错误不影响主任务、参考排序/规范化、CER/术语/数字指标。
- 合约测试覆盖 observer-only、结构化客户端错误、无 partial success、固定镜像和参数。
- Shell 测试覆盖 release manifest、current 回滚、flock、服务互斥、白名单幂等和只删除专用规则。
- Compose 展开测试必须证明绑定 `0.0.0.0:10095`、`0.0.0.0:19000`，且两个模型不并发。
- 远端 smoke 必须使用真实批准 WAV，并验证结果、RTF、GPU 进程、显存和无关容器不变。
- 全仓既有失败必须与生产基线比较；不得把本分支新增回归归类为“基线问题”。

## 11. 明确不做

- 不启用或续费腾讯云 ASR；
- 不让 FunASR/Whisper 结果替换 Paraformer 或影响评分；
- 不同时运行两个 GPU ASR 容器；
- 不把粗校开发集当作盲测集；
- 不根据单条样本直接微调或晋升模型；
- 不把原始 SRT、WAV 或凭证提交 Git；
- 不删除旧模型、旧 release 或旧 CPU 回退资源；
- 不开放新的管理 API 或管理端口。
