# Fun-ASR-Nano 升级与对外 ASR 服务设计

- 日期: 2026-08-04
- 状态: 待评审
- 相关: 参考文章 `mp.weixin.qq.com/s/O9VGkD9oWN-z2N0Dz8jkDA`（阿里 Fun-ASR 大模型，微信环境校验墙无法自动抓取，设计基于官方仓库 `FunAudioLLM/Fun-ASR` / `QwenAudio/Fun-ASR` 与技术报告 v4 的公开资料）

## 1. 背景与目标

当前项目的语音识别（ASR）能力由三路冗余组成，均只服务于内部的考核视频评分流程：

- 本地 `ParaformerASR`（FunASR Paraformer-large，按 VAD 分段转写，作为基线）；
- `funasr` 容器（FunASR runtime SDK CPU 0.4.6，Paraformer-large，WebSocket `wss://funasr:10095`，整段转写）；
- `whisper-api` 容器（faster-whisper large-v3 int8，HTTP `/asr`，整段转写）；
- 可选第三路腾讯云录音文件识别（凭证齐全才启用）。

多路结果由 `ai_engine/audio/asr_merger.py` 的 `ASRMerger` 合并，最终写回 `SpeechSegment.raw_text`。

**目标（分两阶段）：**

- **Phase 1 — 模型能力升级**：引入阿里 2025 年发布的 **Fun-ASR-Nano（0.8B，LLM 架构）**，作为考核管线新增的**优先一路**，识别更准（其 Context 模块把高噪场景幻听率从 78.5% 降到 10.7%），失败时自动回退到现有三路。
- **Phase 2 — 对外访问**：把该模型能力封装成一个**独立、可对外（内网/受信系统）调用的转写服务**（REST API + 最简上传页），与考核流程解耦。

**关键约束：**

- 远端主机（ys-company-01）**GPU 驱动损坏，worker 只能 CPU**（见项目记忆 `gpu_deploy_pitfall`）。因此必须走 Fun-ASR 的 **CPU 可行路径**，而非 vLLM GPU 路径。
- 对外访问范围为**内网/受信系统**，鉴权/限流可轻量化，但**不得裸露公网端口**（见 `redis_exposure_incident` 事故）。
- 新增/修改的注释与日志一律中文（见 `coding_style`）。

## 2. 技术选型结论

Fun-ASR 是一个模型族，最新版（技术报告 v4，2025-12）新增 **`Fun-ASR-Nano-2512`（0.8B）** 并提供 **llama.cpp / GGUF 运行时**：

- `llama-funasr-cli` 自包含二进制（whisper.cpp 风格），**CPU 可运行，无 Python 运行时依赖**；
- 组成：`funasr-encoder-f16.gguf`（编码器）+ `qwen3-0.6b-q8_0.gguf`（LLM 解码器）+ `fsmn-vad.gguf`（内置 VAD），量化后总计约 **484 MB**；
- 模型来源：HuggingFace `FunAudioLLM/Fun-ASR-Nano-GGUF` 与 `FunAudioLLM/fsmn-vad-GGUF`，或 `runtime/llama.cpp/download-funasr-model.sh nano ./gguf`。

**重要形态差异**：该运行时是**命令行批处理器**（输入整段音频 → 输出转写），**不自带 host/port 网络服务**。因此我们必须自行用一层薄 HTTP 服务包裹 CLI —— 而**这层包裹恰好就是 Phase 2 的对外 API**。Phase 1 与 Phase 2 因此收敛为**同一个服务**。

被否决的备选：
- 阿里云百炼（Bailian）托管 Fun-ASR API —— 精度最高、零本地算力，但有调用成本、数据出境、依赖代理（曾出事故），仅作为未来可选冗余路，本设计不落地。
- 本地 vLLM GPU 运行时 —— 精度/吞吐最好，但需先修复 GPU 驱动，列为未来选项。

## 3. 架构总览：一个服务，两个消费者

```
                    ┌───────────────────────────────────────┐
                    │  fun-asr-nano  (新容器, CPU-only)        │
                    │  FastAPI  ──►  llama-funasr-cli (子进程) │
                    │  模型: encoder-f16 + qwen3-0.6b-q8       │
                    │        + fsmn-vad   (GGUF, ~484MB)      │
                    └──────────────┬────────────────────────┘
                       POST /asr   │   (HTTP, 内网 examiner 网络 / nginx)
              ┌────────────────────┴────────────────────────┐
        考核管线 (celery worker)                    对外/受信系统
        FunASRNanoClient = 优先路                   REST + 最简上传页
        失败回退 Paraformer/WS/Whisper/腾讯          经 nginx + API-Key
```

收敛理由：CLI 无自带服务、必须包裹；包裹层即对外 API；单容器只加载一份模型，安全面与监控点各一处。**（已与用户确认采用收敛方案。）**

## 4. 组件设计

### 组件 A：`fun-asr-nano` 服务容器（Phase 1 核心 + Phase 2 载体）

- 新增 docker-compose 服务，CPU-only，沿用现有 `funasr`/`whisper-api` 服务约定：
  - `TZ=Asia/Shanghai`、`/etc/localtime`、`/etc/timezone` 只读挂载；
  - 加入 `examiner` 网络；`restart: unless-stopped`；
  - NO_PROXY 包含内部服务名与 modelscope 域名，HTTP(S)_PROXY 兜底走 v2ray（同现有 funasr）；
  - 模型宿主机绑定挂载：`/data/sdb/funasr-nano-resources/models`（首启下载，后续复用）。
- 首启通过 `download-funasr-model.sh nano`（或等价步骤）拉取 GGUF；优先 modelscope 直连，HuggingFace 走代理兜底。
- **FastAPI 接口：**
  - `POST /asr` —— multipart 上传音频，可选表单参数 `hotwords`（字符串）、`itn`（bool）。落临时文件 → 调 `llama-funasr-cli` 子进程 → 解析 stdout。返回：
    ```json
    {"text": "...", "segments": [{"start": 0.0, "end": 3.2, "text": "..."}],
     "duration": 12.3, "model": "fun-asr-nano-2512"}
    ```
    若 CLI 不输出句级时间戳，则 `segments` 为空，仅返回整段 `text`（消费侧按整段文本处理，见风险 5.c）。
  - `GET /healthz` —— 探活：模型文件存在 + 二进制可执行（可跑一次极短内置样本或 dry-run）。
- **并发控制**：进程内信号量（默认 1~2），因 CPU-bound 且与 `whisper-api` 抢 CPU，避免线程颠簸拖垮整机。
- **超时**：单请求内部超时可配，长音频（5+ 分钟）允许较大值。
- 服务代码位置：新增 `services/fun_asr_nano/`（`app.py`、`Dockerfile`、`entrypoint.sh`、`static/index.html`），与现有 `ai_engine`/`backend` 平级，保持独立可构建。

### 组件 B：考核管线集成（Phase 1 接线）

- 新增 `ai_engine/audio/funasr_nano_client.py` → `FunASRNanoClient.transcribe(audio_path, hotwords="") -> {"text", "segments"}`：
  - 通过 `requests`/`httpx` 调 `POST /asr`（同现有 `WhisperHTTPClient` 的 HTTP 客户端风格）；
  - 复刻 `FunASRWebSocketClient` 的失败分桶与中文日志纪律（连接被拒/超时/协议异常/其他分别打印现场信息，成功把完整转写落 INFO 日志）；
  - 返回契约与 `FunASRWebSocketClient` 一致，便于 merger 复用。
- `ai_engine/audio/audio_pipeline.py`：
  - 构造函数新增 `funasr_nano_url` / `funasr_nano_timeout` / `enable_funasr_nano` 参数与 `self.funasr_nano` 客户端；
  - 阶段 5 的并行 ASR 线程池增加一路 Nano `executor.submit(...)`（`external_workers` 相应 +1）；
  - 结果收集新增 `funasr_nano_result`，`future.result(timeout=...)` 带异常类型日志。
- `ai_engine/audio/asr_merger.py`：`merge()` 新增 `funasr_nano_result` 入参，并将 **Nano 设为每段文本的最高优先来源**；当 Nano 文本为空/无效时，按 Paraformer → FunASR-WS → Whisper → 腾讯 逐级回退。合并优先级以显式常量/顺序表达，避免隐式。
- `ai_engine/pipeline.py`：把新 config 透传给 `AudioPipeline`（同现有 funasr/whisper/tencent 透传模式）。
- `ai_engine/config.py` 新增字段：
  - `funasr_nano_url`（默认 `http://fun-asr-nano:8000/asr`，docker 服务名）；
  - `funasr_nano_timeout`（默认与 CPU 实测匹配，暂定 1800）；
  - `enable_funasr_nano`（**默认 True** —— 已与用户确认默认开，作为优先路，失败自动回退）。
- `result["external_asr"]` 增加 `funasr_nano_text` 字段，便于人工复盘。

### 组件 C：对外访问（Phase 2）

- **复用** `POST /asr` 作为对外 API，不另造接口。
- 新增**最简上传页** `static/index.html`（由同一 FastAPI 静态路由托管）：选择音频 → 提交 → 展示转写文本与分段，供人工试用。
- **内网/受信暴露**：经现有 `nginx` 增加 location（如 `/asr-service/`）反代到 `fun-asr-nano`：
  - **静态 API-Key** 请求头校验（如 `X-ASR-Key`，从 `.env` 读取），匹配"受信系统"级别；
  - `client_max_body_size` 放宽到音频大小；基础 `limit_req` 限流；
  - **不**在 compose 直接 `ports:` 裸露到宿主机公网端口，一律经 nginx 收口（避免 redis 事故重演）。

## 5. 错误处理、测试、上线与风险

**错误处理（回退优先）：** `enable_funasr_nano` 默认开；若 `fun-asr-nano` 宕机/超时，考核评分自动降级到现有三路，不阻断主流程。`/healthz` 供 compose/nginx 探活。

**测试：**
- `FunASRNanoClient` 单测：mock HTTP，覆盖成功/连接被拒/超时/协议异常四类失败分桶；
- `ASRMerger` 优先级单测：验证 Nano 有效时取 Nano、Nano 空时逐级回退；
- 服务冒烟测试：`/healthz` 200，`/asr` 传一段短 WAV 返回非空文本。

**上线：**
1. 先构建 `fun-asr-nano` 容器、下载模型、`/healthz` 通过；
2. 用真实考核音频实测 CPU 端到端耗时与识别质量，校准 `funasr_nano_timeout`；
3. 确认 merger 优先级效果后随现有部署上线（`enable_funasr_nano=True`）；
4. 部署遵循 `DEPLOY_GPU=0`（见 `gpu_deploy_pitfall`），重建 api 后重启 frontend（见 `nginx_stale_upstream_pitfall`）。

**风险（实现阶段需验证）：**
- **a. CPU 推理耗时**：0.8B LLM 在 CPU 上解码 5 分钟音频可能偏慢，且与现有 CPU `whisper-api` 抢占资源。需实测并据此定超时与并发信号量；必要时对超长音频降级或排队。
- **b. 首启模型下载**：依赖 modelscope 直连 / HuggingFace 走 v2ray 代理，代理曾出故障（`v2ray_proxy_pitfall`）；需在 entrypoint 做下载失败的显式报错与重试，不静默。
- **c. 句级时间戳**：`llama-funasr-cli` 是否输出句级时间戳待实测。若不输出，Nano 走"整段文本"贡献（同 Whisper/腾讯），由 merger 现有整段处理路径消化，不影响优先级逻辑。
- **d. docker 构建盘压力**：远端 docker 盘易被 build cache 撑满（`docker_disk_buildcache_pitfall`），新增镜像构建前后关注 `docker builder prune`。

## 6. 影响面清单

- 新增：`services/fun_asr_nano/`（app/Dockerfile/entrypoint/static）、`ai_engine/audio/funasr_nano_client.py`、相关单测。
- 修改：`docker-compose.yml`（新服务）、`ai_engine/config.py`、`ai_engine/pipeline.py`、`ai_engine/audio/audio_pipeline.py`、`ai_engine/audio/asr_merger.py`、`nginx/` 配置、`.env`/`.env.example`（API-Key、开关）。
- 不动：现有三路 ASR 逻辑（仅新增一路与合并优先级），前端考核页面（本设计不改考核前端）。

## 7. 明确不做（YAGNI）

- 不做百炼 API 路与 vLLM GPU 路（列为未来选项）。
- 不做公网开放、账号体系、用量计费。
- 不改考核前端页面展示（对外仅一个最简上传页）。
- 不做流式（streaming）识别，先做整段批处理。
