# 多引擎模型负载采集、状态窗口与 TUI 呈现设计

*   **Author:** shawnluxyRE
*   **Status:** Draft
*   **Date:** 2026-12-30

--------------------------------------------------------------------------------

## Overview

本模块（`src/joi_observer/collectors/vllm.py`、`src/joi_observer/data/vllm.py`、`src/joi_observer/data/vllm_window.py` 与 `src/joi_observer/tui/vllm.py`）负责在宿主机常驻采集服务内对已配置模型服务执行只读 HTTP 指标采集与字节解析，将类型化原始观测提交至 `MonitorState` 内的 `VllmAccumulator` 计算瞬时队列、60 秒吞吐差分、60 秒加权延迟与 `KV CACHE / %`，并在 TUI 下半屏服务区绘制固定栅格模型列表、详情指标与 60 秒固定位置扫描折线（Web 看板复用同一状态快照与指标语义，像素呈现见 [Neon Grid 页面设计](./web-dashboard.md)）。

- **现状基线（保留有效契约）**：已实现 vLLM `0.31.0` 的 `/version` → `/v1/models` → `/metrics` 共享超时三步采集、版本与双接口身份精确核对、64 标签与 2 MiB 等资源词法边界、`Chat`/`Embedding`/`Reranker` 分类型观测与局部失败保值、每指标组独立基线与 60 秒精确有理数加权延迟窗口、以及 TUI 24 列左模型栏 + 右详情 + 60 秒 Braille 固定扫描图与 5 秒迟降尺度。所有模型统一使用 `ObjectKey("vllm", model.id)` 与 `error.log` 中的 `collector: "vllm"`。
- **拟议变更（`dev1-basalt / REQ-001`）**：
  1. 在每模型独占 HTTP 请求链路支持可选 `Authorization: Bearer <KEY>` 请求头（覆盖 `vllm` 与 `basalt`）与 `Accept: text/plain` 请求头（Basalt `/metrics`），保持禁止重定向与对象 `str`/`repr` 零凭据暴露，并兼容既有无密钥三参数 `HttpPort` 离线替身。
  2. 新增 `engine: basalt`（仅 `type: chat`）的两步无 `/version` 只读采集、双接口身份核对、`basalt_model_state` 六态状态机（就绪三态 `idle`/`reading`/`generating` 与未就绪三态 `loading`/`asleep`/`unloaded`）、未就绪短路静默 `STALE`（`VllmCollectionResult(..., unready=True)`）、就绪态 6 项核心指标整对象原子校验、以及 `basalt_kv_cache_used_tokens` / `basalt_kv_cache_capacity_tokens` 条件百分比换算与无正容量健康刷新 `—`。
  3. 移除 TUI 模型左栏第 `+1` 行的 `MODELS / <数量>` 文本：有模型配置时保持左栏第 `+1` 行留空（首条模型维持 `+2` 行起绘及 `(height - 2) // 4` 容量），空模型配置保持 `+1` 行 `No models configured`，列表与详情均不展示引擎类型标识。

## The Problem

宿主机 `chat` 模型已替换为启用 Bearer 密钥鉴权的 `jesdga95/basalt`（实采版本 `0.11.0`，模型 `deepseek-v4.1-flash`），同机 `embedding` 与 `reranker` 仍由 vLLM `0.31.0` 提供。基于归档实机采证（`docs/dev-workflow/dev1-basalt/archive/R1/basalt-evidence-20261230T025855Z/`），接入面临四项核心设计约束：

1. **协议与鉴权差异**：Basalt 启用鉴权后无密钥访问 `/v1/models` 与 `/metrics` 均返回 `401`，且不存在 `/version` 端点（返回 `404`），`/metrics` 默认可返回 JSON、须显式携带 `Accept: text/plain` 获取 Prometheus 文本格式。
2. **可选 KV 容量与防静默掩盖**：实采样本完整导出了 6 项核心对话指标与 `basalt_kv_cache_used_tokens`，但未导出 `basalt_kv_cache_capacity_tokens`。既有 `VllmAccumulator` 要求健康 `Chat` 观测必含 `kv_cache_fraction` 且缺值时保留旧百分比；若直接放宽全局规则会破坏 vLLM `0.31.0` 缺 `vllm:kv_cache_usage_perc` 标 `STALE` 的回归契约，且无法在 Basalt 健康无容量时将旧百分比刷新为 `—`。
3. **按需休眠/加载生命周期**：Basalt 在 `loading`、`asleep`、`unloaded` 未就绪态下不可立即服务推理，看板须标 `STALE`、冻结旧值并断开曲线；但长期休眠并非故障，不可每 60 秒刷写 `error.log`，也不能误调用 `recovered` 清空此前真实故障的 60 秒限频计时。
4. **TUI 左栏计数清理与对齐保持**：删除左栏 `MODELS / <数量>` 后若将模型条目上移至 `+1` 行，会破坏首条模型与右侧详情 `+2` 行标题的水平对齐并改变可见容量语义。

本设计在 `VllmCollector` 与 `VllmSpec` 中按 `ModelEngine` 分派采集路径与原子校验策略：vLLM 保持三步请求、7 项指标与局部失败语义；Basalt 采用两步请求、整份 `/metrics` 词法与精确标签预检、六态单激活判定、未就绪 `unready=True` 静默 `STALE`、就绪态整对象原子校验及健康无正容量显式置 `kv_cache_percent = None`，并在 `tui/vllm.py` 有模型配置时保留左栏 `+1` 行空白。

## Goals

*   **单模型 Bearer 鉴权与禁止重定向（`AC-002`、`AC-003`）**：配置密钥的 `vllm` 或 `basalt` 模型在每步请求携带精确 `Authorization: Bearer <KEY>`，未配密钥不发该头；`follow_redirects=False` 保证 `3xx` 响应绝不向重定向目标转发凭据并映射为 `source.unavailable`；采集器与 HTTP 端口 `str`/`repr` 零密钥泄漏。
*   **Basalt 两步采集、六态判定与 6 项核心指标窗口复用（`AC-003`）**：`engine: basalt` 每轮在共享 `collection_timeout` 内仅按序请求 `GET /v1/models` 与带 `Accept: text/plain` 的 `GET /metrics`；核验双接口模型身份与 `basalt_model_state` 单一就绪激活态（`idle`/`reading`/`generating`，兼容状态子集与值为 `0` 的未知 `state`），提取 6 项核心指标复用既有状态层差分与 60 秒加权延迟计算，忽略 `process_start_time_seconds`、`*_created`、自带瞬时吞吐 gauge 与硬件/GPU 字段。
*   **KV 容量条件换算与整对象原子失败（`AC-004`、`AC-005`）**：Basalt 就绪态下，正整数 `capacity` 且 `0 <= used <= capacity` 时按 `used / capacity * 100` 换算百分比；未上报 `capacity`（`used` 缺省或为合法非负整数）或 `capacity == 0 && used == 0` 时，本轮健康通过并将 `KV CACHE / %` 刷新为 `—`（清除旧百分比）且不断曲线；任何核心指标或 KV 违反标签、去重、非负整数或 `used <= capacity` 约束时整对象标 `STALE`、冻结全部故障前旧值并记 `collector: "vllm"` 的 `response.invalid`。
*   **未就绪静默 `STALE`、恢复首轮重建与 vLLM 共存无回归（`AC-001`、`AC-003`～`AC-005`）**：唯一激活态为 `loading`/`asleep`/`unloaded` 时产出 `unready=True`，看板标 `STALE`、冻旧值、清基线、留历史缺口、不写 `error.log` 且不重置既有 60 秒错误限频；恢复至就绪态首轮清 `STALE`、解限频、更新瞬时值与 `KV CACHE / %` 并仅重建差分基线；同机 vLLM `0.31.0` 模型三步校验与局部失败语义完全不变。
*   **TUI 左栏首行留空对齐与引擎隐藏（`AC-006`）**：移除 TUI 左栏 `MODELS / <数量>`，有模型配置时第 `+1` 行留空、首条模型保持 `+2` 行与右侧详情标题齐平、可见容量保持 `(height - 2) // 4`，空配置保持 `+1` 行 `No models configured`，左栏与详情均不展示引擎标识。

## Non-Goals

*   不支持用 Basalt 采集 `embedding` 或 `reranker` 模型，不请求或校验 Basalt 版本号（如 `/version`、`/props` 或 JSON `/metrics`）。
*   不消费 Basalt `/v1/models` 中的 `basalt.gpu_ids` 或 `/metrics` 中的 `basalt_gpu_*`、`basalt_ram_*`、`basalt_decode_tokens_per_second`、`basalt_prefill_tokens_per_second`、`basalt_max_context_tokens`、`basalt_kv_cache_used_tokens_peak`。
*   在 Basalt 采集路径中不消费 `process_start_time_seconds` 或 `*_created` 作为基线连续性断开信号。
*   不在 IPC 快照、对象键、`error.log`、TUI 或 Web 界面暴露底层引擎名称，不更改 `ObjectKey("vllm", model.id)` 命名空间。

## Open Questions

*   无未决问题（Basalt 实采指标口径、六态生命周期、KV 条件换算及 TUI 左栏首行留空方案均已在[需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)与验证路径中确认）。

## Critical User Journeys (CUJs)

### CUJ 1: 带密钥 Basalt 对话模型与无密钥 vLLM 模型同机在线采集

*   **Given**: `config.yaml` 同时配置了带密钥的 `engine: basalt` 对话模型（`deepseek-v4.1-flash`，`gpu_ids: ["0", "1"]`）与无密钥的 `engine: vllm` 向量/重排模型，离线替身按实采样本与增量序列返回响应。
*   **When**: 常驻采集服务按 `sample_interval` 连续执行多轮采样，用户在 TUI 与 Web 选中 Basalt 模型。
*   **Then**: Basalt 模型仅请求 `/v1/models` 与带 `Accept: text/plain` 的 `/metrics`（均携带 `Authorization: Bearer <KEY>`），不请求 `/version`；`RUNNING`、`WAITING`、`Total`、`DECODE`、`PREFILL`、60 秒加权 `TTFT`、`Avg queue`、`READY`/`QUEUED`、配置 `gpu_ids` 关联高亮及 60 秒 `DECODE` 曲线准确更新；实采无 `capacity` 样本下 `KV CACHE / %` 显示 `—` 且曲线连续；同机 vLLM 模型按三步无认证头独立采集无回归（对应 `P-CFG-007`、`P-BSL-001`～`P-BSL-013`、`P-BSL-017`）。

### CUJ 2: Basalt 模型休眠/加载未就绪与就绪唤醒恢复

*   **Given**: Basalt 模型已完成健康采样（如 `DECODE=80`、`KV CACHE=30`），此前在 `t=0s` 曾记录过一次 `source.unavailable` 错误日志。
*   **When**: `t=10s` 模型进入 `asleep=1`（或 `loading=1` / `unloaded=1`），`t=30s` 再次短暂出现 `503`，`t=40s` 唤醒为 `idle=1` 且累计 token 大幅跳增，`t=41s` 继续正常生成。
*   **Then**: `t=10s` 看板标 `STALE`、冻结 `DECODE=80` 与 `KV CACHE=30`、历史留缺口、`error.log` 不写记录；`t=30s` 因未就绪未重置限频窗口，重复的 `source.unavailable` 仍被 60 秒限频抑制；`t=40s` 恢复首轮清除 `STALE`、解除错误限频、立即更新瞬时计数与最新 `KV CACHE / %`，`DECODE`/`PREFILL` 刷新为 `—`（不产生跨休眠尖峰）；`t=41s` 基于新基线恢复实时速率与曲线新段（对应 `P-ERR-001`～`P-ERR-005`、`P-ERR-010`～`P-ERR-015`）。

### CUJ 3: TUI 模型列表首行留空对齐与窗口滚动

*   **Given**: 服务配置了 4 条混合 Basalt 与 vLLM 模型，终端下半屏 `service` 区域高度 `height=16`（可见容量 `3`）。
*   **When**: 用户打开 TUI 并按 `↓` 从第 1 条移动至第 4 条模型。
*   **Then**: TUI 下半屏边框标题显示 `Models`，左栏第 `+1` 行始终留空（无 `MODELS / 4`），首条可见模型始终位于 `+2` 行并与右侧详情 `+2` 行的 `served_model_name` 水平对齐，条目内不出现引擎标识（对应 `P-UI-001`～`P-UI-003`）。

## Technical Plan (Architecture)

### 类与对象简介

| 图中名称 | 简介 |
| --- | --- |
| `VllmCollector`（对象别名 `Collector`） | 单模型异步采集器类，按 `ModelConfig.engine` 选择三步 vLLM 或两步 Basalt 只读请求路径、注入单模型认证头并生成 `VllmCollectionResult`。 |
| `HttpPort`（对象别名 `HTTP`） | 每模型独占的只读 HTTP 协议接口，执行带共享剩余超时、解压字节上限与可选请求头的禁止重定向 `GET` 请求。 |
| `AsyncHttpClient` | `HttpPort` 的 HTTPX 懒加载适配器实现，固定 `follow_redirects=False, trust_env=False, verify=True` 并在 250ms 预算内回收响应流。 |
| `VllmSpec` | 单模型静态状态声明类，继承 `ObjectSpec` 并携带 `model_type`、期望 `served_model_name` 与 `engine` 以指导状态层校验策略。 |
| `VllmCollectionResult` | 模型采集结果类，继承 `CollectionResult`，承载可选 `VllmObservation`、可选受控 `Failure` 以及 Basalt 未就绪标记 `unready`。 |
| `VllmObservation` | 已通过身份核对的不可变原始语义观测类，按模型类型持有非空同类引擎样本元组与可选进程启动时间戳。 |
| `ChatEngineSample` | 对话模型单引擎原始观测类，携带 `running`、`waiting`、`queue`、`prompt_tokens`、`generation_tokens`、`ttft` 与可选 `kv_cache_fraction`。 |
| `PoolingEngineSample` | 向量与重排模型共用的单引擎原始观测类，携带 `running`、`waiting`、`queue`、正常 `STOP` 完成计数 `completed_sequences` 与 `latency`。 |
| `VllmAccumulator`（对象别名 `Accumulator`） | 状态层每模型独占的窗口累加器类，按 `VllmSpec.engine` 执行局部或整对象原子校验、维护独立差分基线与 60 秒延迟窗口并投影展示 `Metric`。 |
| `MonitorState`（对象别名 `State`） | 宿主机唯一权威内存状态类，拥有全部 `VllmAccumulator` 并原子维护最新指标、`stale` 状态与 60 秒有界历史。 |
| `Monitor` | 采集调度器类，按独立周期调用 `VllmCollector.collect()`，向 `MonitorState` 提交结果并按三态规则协调 `ErrorLog`。 |

### 简化类图

```mermaid
classDiagram
    class VllmCollector {
        +config: ModelConfig
        +spec: VllmSpec
        +timeout: float
        +collect() VllmCollectionResult
        +close()
    }
    class HttpPort {
        <<interface>>
        +get(url, timeout, max_bytes, headers) HttpResponse
        +close()
    }
    class AsyncHttpClient {
        +get(url, timeout, max_bytes, headers) HttpResponse
        +close()
    }
    class VllmSpec {
        +key: ObjectKey
        +model_type: ModelType
        +served_model_name: str
        +engine: ModelEngine
    }
    class VllmCollectionResult {
        +key: ObjectKey
        +observation: VllmObservation [0..1]
        +failure: Failure [0..1]
        +unready: bool
    }
    class VllmObservation {
        +model_type: ModelType
        +model_name: str
        +engines: tuple
        +process_started_at: float [0..1]
    }
    class ChatEngineSample {
        +engine_id: str
        +running: int [0..1]
        +waiting: int [0..1]
        +kv_cache_fraction: float [0..1]
        +prompt_tokens: CounterSample [0..1]
        +generation_tokens: CounterSample [0..1]
        +ttft: LatencySample [0..1]
        +queue: LatencySample [0..1]
    }
    class PoolingEngineSample {
        +engine_id: str
        +running: int [0..1]
        +waiting: int [0..1]
        +completed_sequences: CounterSample [0..1]
        +latency: LatencySample [0..1]
        +queue: LatencySample [0..1]
    }
    class VllmAccumulator {
        +spec: VllmSpec
        +accept(result, sampled_at) tuple
        +metrics(now) tuple
    }
    class MonitorState {
        +accept(result, sampled_at)
        +snapshot() StateSnapshot
    }
    class Monitor {
        +poll()
        +run(stop)
        +stop()
    }

    AsyncHttpClient ..|> HttpPort
    VllmCollector *-- HttpPort
    VllmCollector --> VllmSpec
    VllmCollector ..> VllmCollectionResult
    VllmCollectionResult --> VllmObservation
    VllmObservation --> ChatEngineSample
    VllmObservation --> PoolingEngineSample
    Monitor --> VllmCollector
    Monitor --> MonitorState
    MonitorState *-- VllmAccumulator
    VllmAccumulator --> VllmSpec
    VllmAccumulator ..> VllmCollectionResult
```

### 关键交互时序图

```mermaid
sequenceDiagram
    participant Monitor as Monitor
    participant Collector as VllmCollector
    participant HTTP as HttpPort
    participant State as MonitorState
    participant Accumulator as VllmAccumulator

    Monitor->>Collector: collect()
    alt engine == vllm
        Collector->>HTTP: GET /version（可选 Authorization 头）
        HTTP-->>Collector: 200 版本字节（核对 0.31.0）
        Collector->>HTTP: GET /v1/models（可选 Authorization 头）
        HTTP-->>Collector: 200 目录字节（核对 data[].id）
        Collector->>HTTP: GET /metrics（可选 Authorization 头）
        HTTP-->>Collector: 200 指标字节
        Collector->>Collector: parse_scrape（7 项/pooling 校验，允许局部失败）
    else engine == basalt（仅 chat）
        Collector->>HTTP: GET /v1/models（可选 Authorization 头）
        HTTP-->>Collector: 200 目录字节（核对 data[].id，失败立即短路）
        Collector->>HTTP: GET /metrics（Accept: text/plain + 可选 Authorization 头）
        HTTP-->>Collector: 200 指标字节
        Collector->>Collector: parse_basalt_scrape（全文词法/标签预检 + 六态机 + 整对象校验）
    end
    Collector-->>Monitor: VllmCollectionResult(observation, failure, unready)
    Monitor->>State: accept(result, sampled_at)
    State->>Accumulator: accept(result, sampled_at)
    Accumulator-->>State: 派生 Metric 元组（冻结旧值或更新瞬时值/刷新无容量 KV 为 None）
    Note over Monitor,State: failure!=None 记错误日志；unready==True 标 STALE 但不记日志亦不调 recovered；健康就绪清 STALE 并调 recovered
```

<a id="3-配置身份与版本"></a>

### 1. 配置、身份、版本与 HTTP 鉴权边界

- **共享对象身份（保留现状）**：每条 `ModelConfig` 在服务内对应独立的 `ObjectKey("vllm", config.id)`、独立 `VllmCollector`、独占 `HttpPort` 及独立 `VllmAccumulator`。无论 `engine` 为 `"vllm"` 或 `"basalt"`，内部对象命名空间与 `error.log` 中的 `collector` 字段恒为 `"vllm"`；配置顺序决定展示顺序，同名或同 `base_url` 不同 `id` 不自动合并。期望服务身份统一为 `identity = config.served_model_name or config.name`。
- **`HttpPort` / `AsyncHttpClient` 请求头扩展与替身兼容（`REQ-001` 拟议变更）**：
  - `HttpPort.get` 与 `AsyncHttpClient.get` 签名扩展为 `async def get(self, url: str, *, timeout: float, max_bytes: int, headers: Mapping[str, str] | None = None) -> HttpResponse`。
  - `AsyncHttpClient` 在设置 `self._active`、懒创建 `self._client` 及发起请求**之前**，先校验 `url` 的 `path` 属于 `METRICS_PATHS = ("/version", "/v1/models", "/metrics")`，并在 `headers is not None` 时先校验 `isinstance(headers, Mapping)`，再校验每对键值均满足 `type(k) is str` 且 `type(v) is str`、键名非空且仅含 RFC 9110 ASCII `tchar` 字符（`A-Za-z0-9` 与 ``!#$%&'*+-.^_`|~``）、键值非空且无首尾空白且全部字符满足 `0x20 <= ord(c) <= 0x7E`（拒绝 `\r`、`\n`、`\t`、控制字符及 `>= 0x80` 非 ASCII 字符）；任一违反立即抛出不含请求头原文的固定安全异常 `ValueError("Invalid HTTP headers.")`。校验通过后，`headers` 非空时向 `self._client.stream("GET", url, headers=dict(headers), timeout=timeout)` 传递请求头，为空映射或 `None` 时保持原 `stream("GET", url, timeout=timeout)` 调用。
  - **凭据封闭与零回归兼容**：`build_vllm_collectors(config, *, http_factory=None)` 继续对每条模型零参数调用 `factory()` 一次（无模型时不调用）。`VllmCollector` 不在 `self` 或 `self.http` 属性上持久化请求头字典；每步请求在 `collect()` 局部变量中构造 `headers`：
    - 当 `self.config.api_key is not None` 时写入 `"Authorization": f"Bearer {self.config.api_key}"`；未配置密钥时不发送 `Authorization` 头。
    - 当 `self.config.engine is ModelEngine.BASALT` 且请求路径为 `"/metrics"` 时写入 `"Accept": "text/plain"`。
    - **关键兼容约定**：仅当局部 `headers` 非空时，`VllmCollector` 才以 `await self.http.get(url, timeout=remaining, max_bytes=MAX_RESPONSE_BYTES, headers=headers)` 调用端口；当 `headers` 为空（即无密钥 `engine: vllm`）时，保持 `await self.http.get(url, timeout=remaining, max_bytes=MAX_RESPONSE_BYTES)` 三参数调用，使仓库内全部既有无密钥 `HttpPort` 测试替身零改动通过。
  - **禁止重定向与传输错误分类（两引擎共用）**：`AsyncHttpClient` 固定 `follow_redirects=False, trust_env=False, verify=True`，单响应解压后流式上限 `MAX_RESPONSE_BYTES = 2 MiB`，清理预算 `250ms`。HTTP `401`/`403` 映射 `permission/access.denied`；`404` 映射 `not_found/object.not_found`；其余非 `200`（含绝不跟随的 `3xx` 及 `5xx`）与 `OSError` 映射 `unavailable/source.unavailable`；`TimeoutError`（含共享总预算耗尽）映射 `timeout/collection.timeout`；非整数或越界状态码、`HttpBodyTooLargeError`、HTTPX `DecodingError` 映射 `parse/response.invalid`。`CancelledError` 作为停机控制流清理后向上传播。
- **按引擎区分的采集步骤与版本策略**：
  - `ModelEngine.VLLM`（保留现状）：每轮严格顺序请求 `/version` → `/v1/models` → `/metrics`，共享 `self.timeout` 总预算；首步校验 JSON `version == "0.31.0"`（不符为 `response.invalid`），次步校验 `/v1/models` 的 `data[].id` 含 `identity`，任一步失败立即中止后续请求。
  - `ModelEngine.BASALT`（`REQ-001` 拟议变更）：仅允许 `config.type is ModelType.CHAT`（构造 `VllmCollector`、`make_vllm_spec` 时若 `not isinstance(config.engine, ModelEngine)` 或 `config.engine is ModelEngine.BASALT and config.type is not ModelType.CHAT` 抛 `ValueError`；调用专用于 Basalt 的 `parse_basalt_scrape` 时则要求 `config.engine is ModelEngine.BASALT and config.type is ModelType.CHAT`，否则在进入解析 `try` 块前直接抛 `ValueError`）。每轮在共享 `self.timeout` 总预算内仅顺序请求 `("/v1/models", "/metrics")`，**绝不请求 `/version`**。首步 `GET /v1/models` 返回 `200` 后立即执行 `_decode`（`<= 2 MiB` UTF-8）与 `_check_models`（无重复键 JSON 对象、`data` 为各项均含字符串 `id` 的列表，违者 `parse/response.invalid`；随后核对 `data[].id` 精确包含 `identity`，仅顶层附加键如 `models[]` 出现而 `data[]` 未出现仍判缺失，缺失映射 `not_found/object.not_found`）。首步发生任何传输、解析或身份缺失错误时立即短路返回，**绝不发起 `GET /metrics`**。

### 2. 公开数据载体与解析接口契约

| 位置 | 接口 / 类型 | 契约说明（区分保留现状与 `REQ-001` 变更） |
| --- | --- | --- |
| `data/vllm.py` | `CounterSample(value, created_at=None)` | **保留**：非负精确 `int` 累计量；可选 `created_at` 仅用于 vLLM 连续性比较，Basalt 恒填 `None`。 |
| `data/vllm.py` | `LatencySample(total_seconds, observations, created_at=None)` | **保留**：非负有限秒数 `float` 与非负 `int` 观测数原子组；`observations == 0` 时 `total_seconds == 0`；Basalt 的 `created_at` 恒填 `None`。 |
| `data/vllm.py` | `ChatEngineSample` / `PoolingEngineSample` | **保留结构**：分别继承 `EngineSample(engine_id, running, waiting, queue)`；`ChatEngineSample` 含 `kv_cache_fraction`、`prompt_tokens`、`generation_tokens`、`ttft`；Basalt 就绪态固定生成单元素 `(ChatEngineSample(engine_id="basalt", ...),)`，无正容量时 `kv_cache_fraction=None`。 |
| `data/vllm.py` | `VllmObservation(model_type, model_name, engines, process_started_at=None)` | **保留结构**：非空同类唯一 `engine_id` 元组；Basalt 的 `process_started_at` 恒为 `None`。 |
| `data/vllm.py` | `VllmCollectionResult(key, observation=None, *, failure=None, unready=False)` | **新增关键字字段 `unready: bool = False`**（`kw_only=True`）：默认 `False` 完全兼容既有调用；`unready=True` 仅用于 Basalt 合法未就绪三态，此时必须满足 `observation is None` 且 `failure is None`。 |
| `data/vllm.py` | `VllmSpec(ObjectSpec)` / `make_vllm_spec(config)` | **新增末尾默认字段 `engine: ModelEngine = ModelEngine.VLLM`**：`make_vllm_spec` 将 `config.engine` 写入 `VllmSpec`（若 `BASALT` 配非 `CHAT` 抛 `ValueError`），静态 `Metric` 模板 `VLLM_TEMPLATES` 不变。 |
| `collectors/vllm.py` | `parse_scrape(config, *, version, models, metrics)` | **保留**：vLLM `0.31.0` 三报文纯解析函数，维持既有局部失败与全对象失败语义。 |
| `collectors/vllm.py` | `parse_basalt_scrape(config, *, models, metrics)` | **新增**：Basalt `chat` 两报文纯解析函数，无网络与日志副作用，执行全文预检、六态判定、未就绪短路与就绪态整对象原子校验。 |
| `collectors/vllm.py` | `VllmCollector` / `build_vllm_collectors` | **扩展**：按 `config.engine` 分派请求路径与解析函数，按 `config.api_key` 与端点按需注入请求头。 |
| `data/vllm.py` | `VllmAccumulator` | **扩展**：按 `spec.engine` 区分 vLLM（7 项必填 + 局部失败保值）与 Basalt（未就绪 `unready` 合法、拒绝局部失败、就绪态 6 项必填 + `kv_cache_fraction=None` 健康刷新 `kv_cache_percent` 为 `None`）。 |
| `tui/vllm.py` | `vllm_cells(snapshot, config, region, view, *, now, history_scales=None)` | **调整左栏 `+1` 行**：非空 `config.models` 时不再绘制 `MODELS / n`，其余坐标、尺度与格式完全保留。 |

### 3. 字节解析、资源边界与 Basalt 状态机校验

#### 1. 共有资源与词法边界（两引擎统一强制）

所有响应与 Prometheus 文本行在按业务过滤或短路之前，均必须通过统一资源与词法检查（越界或语法损坏一律映射 `parse/response.invalid`）：

- 单响应字节上限 `MAX_RESPONSE_BYTES = 2 * 1024 * 1024`（`2 MiB`），合法 UTF-8；
- `/metrics` 单原始行上限 `MAX_LINE_BYTES = 64 * 1024`（`64 KiB`），非空非注释样本行总数上限 `MAX_SAMPLE_LINES = 50_000`；
- 单样本序列标签数上限 `MAX_LABELS_PER_SERIES = 64`（恰好 `64` 合法，`>= 65` 拒绝），正确解析引号与 `\"`、`\\`、`\n` 转义，同一序列内禁止重复标签名；
- 数值 token 长度上限 `MAX_NUMBER_CHARACTERS = 128`，十进制指数绝对值上限 `MAX_DECIMAL_EXPONENT = 400`，展开整数位数上限 `MAX_INTEGER_DIGITS = 400`。被跳过的非目标序列与其他模型序列统一通过 `_check_ignored_value` 检查上述词法与位数上限（允许合法负数、小数与 `NaN`/`+Inf`/`-Inf`/`Inf`）；目标非负整数指标统一通过精确 `Decimal` 解析函数 `_integer` 校验（接受等价于非负整数的 `.0` 与科学记数法如 `1.0`、`0e0`、`6.07e6`，拒绝负数、非整数小数、布尔与 `NaN`/`Inf`，不经过 `float` 中转）。

#### 2. vLLM `0.31.0` 解析规则（保留现状）

维持既有 `parse_scrape` 行为：`process_start_time_seconds`（无标签）与目标指标 `*_created` 可选校验；目标序列要求精确 `{model_name, engine}` 标签（`_bucket` 加 `le`，`vllm:request_success_{total,created}` 加 `finished_reason` 且仅 `"stop"` 计入 `completed_sequences`）；缺少全部目标 `model_name` 序列映射 `object.not_found`；单个业务指标缺失或数值越界构造带 `failure=Failure(PARSE, "response.invalid", ...)` 的局部失败 `VllmCollectionResult`，保留同一轮其余有效字段。

#### 3. Basalt `/metrics` 解析与整对象状态机规则（`REQ-001` 拟议变更）

`parse_basalt_scrape(config, *, models, metrics)` 先在解析 `try` 块**之外**校验 `isinstance(config.engine, ModelEngine)`、`config.engine is ModelEngine.BASALT` 且 `config.type is ModelType.CHAT`（任一不满足直接向调用方抛 `ValueError`，不封装为 `Failure`）；随后在 `try` 块内先直接传入原始字节调用 `_check_models(models, identity)`（由其内部链式复用 `_json_object` → `_decode` 完成 `<= 2 MiB` UTF-8、无重复键 JSON 对象与 `data[].id` 身份核对），再调用私有辅助函数 `_raw_basalt_observation(config: ModelConfig, metrics: bytes) -> VllmObservation | None`。受监控目标指标集合 `BASALT_TARGETS` 固定包含以下 **13 个指标名**：

- 状态机序列（1 项）：`basalt_model_state`
- 6 项核心对话指标序列（10 项）：`basalt_requests_running`、`basalt_requests_waiting`、`basalt_prompt_tokens_total`、`basalt_generation_tokens_total`、`basalt_time_to_first_token_seconds_sum`、`basalt_time_to_first_token_seconds_count`、`basalt_time_to_first_token_seconds_bucket`、`basalt_request_queue_time_seconds_sum`、`basalt_request_queue_time_seconds_count`、`basalt_request_queue_time_seconds_bucket`
- 可选 KV 缓存序列（2 项）：`basalt_kv_cache_used_tokens`、`basalt_kv_cache_capacity_tokens`

`_raw_basalt_observation` 严格按以下四阶段顺序解析 `metrics`（**第 1 阶段扫描完整份 `/metrics` 后才进入第 2～4 阶段**，确保未就绪报文若夹带任何词法越界、缺标签或重复序列仍按 `response.invalid` 报错）：

1. **全文扫描、标签过滤与去重预检**：
   - 先对原始字节 `metrics` 调用 `_decode(metrics)` 完成 `<= 2 MiB` 与 UTF-8 解码，再按 `"\n"` 切分遍历全部样本行，完成单行字节上限、样本数、`_sample(line)` 语法与 `<= 64` 标签检查。
   - `name not in BASALT_TARGETS`（含 `process_start_time_seconds`、任何 `*_created`、`basalt_decode_tokens_per_second`、`basalt_prefill_tokens_per_second`、`basalt_max_context_tokens`、`basalt_kv_cache_used_tokens_peak`、`basalt_request_slots`、`basalt_gpu_*`、`basalt_ram_*` 等）：执行 `_check_ignored_value(value)` 后直接跳过。
   - `name in BASALT_TARGETS`：
     - 若 `"model_name" not in labels`：立即抛 `_InvalidResponse`（`parse/response.invalid`）。
     - 若 `labels["model_name"] != identity`（含空串 `""` 或同实例其他模型）：执行 `_check_ignored_value(value)` 后跳过。
     - 当 `labels["model_name"] == identity` 时，置 `target_model_seen = True`，校验**精确标签集合**：
       - `name == "basalt_model_state"`：`set(labels) == {"model_name", "state"}` 且 `bool(labels["state"])` 且 `labels["state"].isprintable()`（即使该行值为 `0`，空 `state` 或含不可打印字符也立即抛 `_InvalidResponse`）；
       - `name.endswith("_bucket")`：`set(labels) == {"model_name", "le"}`；
       - 其余全部目标序列：`set(labels) == {"model_name"}`。
     - 校验 `(name, tuple(sorted(labels.items())))` 未重复出现（重复立即抛 `_InvalidResponse`），并对该行 `value` 执行 `_check_ignored_value(value)` 基础词法边界校验；随后记录 `states[labels["state"]] = value`（状态序列）或 `fields[name] = value`（非 `_bucket` 目标序列）。
2. **目标模型身份存在性核对**：
   - 全文扫描结束后，若 `not target_model_seen`（即全部 `BASALT_TARGETS` 序列中均未出现 `model_name == identity`，即使非目标序列如 `basalt_request_slots` 出现了该 `model_name`），抛 `_MissingIdentity`，映射为 `not_found/object.not_found`。
3. **`basalt_model_state` 六态校验与未就绪短路**：
   - 已知六态常量：`BASALT_READY_STATES = frozenset({"idle", "reading", "generating"})`，`BASALT_UNREADY_STATES = frozenset({"loading", "asleep", "unloaded"})`。
   - 若 `states` 为空（目标模型出现了其他受监控序列但缺失 `basalt_model_state`），抛 `_InvalidResponse`（`parse/response.invalid`）。
   - 对 `states` 中每条 `(state_name, token)` 调用 `_integer(token)`（若 `_integer` 抛出 `ValueError` 或结果不属于 `{0, 1}`，如 `-1`、`0.5`、`2`、`NaN`、`Inf`，统一显式转换为 `raise _InvalidResponse() from None`）；统计值为 `1` 的状态列表 `active = [s for s, v in parsed if v == 1]`。标签合法且值为 `0` 的未知 `state_name` 允许存在并忽略；已知六态允许子集导出。
   - 若 `len(active) != 1`（全 `0` 无激活态，或多个 `1` 并发激活），抛 `_InvalidResponse`。
   - 若唯一激活态 `active[0] in BASALT_UNREADY_STATES`（`loading`、`asleep`、`unloaded`）：`_raw_basalt_observation` **立即短路返回 `None`**，由 `parse_basalt_scrape` 构造并返回 `VllmCollectionResult(ObjectKey("vllm", config.id), observation=None, failure=None, unready=True)`；不要求导出 6 项核心指标或 KV 指标，也不校验已导出核心/KV 指标的业务取值（如 `count == 0, sum != 0` 或 `used > capacity`）。
   - 若 `active[0] not in BASALT_READY_STATES`（值为 `1` 的激活态为未知状态名，如 `"draining"`）：抛 `_InvalidResponse`。
4. **就绪态（`idle` / `reading` / `generating`）整对象原子业务校验与 KV 条件换算**：
   - **6 项核心指标必填校验**：
     - `running = _integer(fields["basalt_requests_running"])`
     - `waiting = _integer(fields["basalt_requests_waiting"])`
     - `prompt_tokens = CounterSample(_integer(fields["basalt_prompt_tokens_total"]))`
     - `generation_tokens = CounterSample(_integer(fields["basalt_generation_tokens_total"]))`
     - `ttft`：`_real(fields["basalt_time_to_first_token_seconds_sum"])` 与 `_integer(fields["basalt_time_to_first_token_seconds_count"])`，`count == 0` 时要求 `sum == 0`（`_bucket` 不要求出现且不与 `_count` 核对数值），构造 `LatencySample(seconds, count)`；
     - `queue`：`_real(fields["basalt_request_queue_time_seconds_sum"])` 与 `_integer(fields["basalt_request_queue_time_seconds_count"])`，`count == 0` 时要求 `sum == 0`，构造 `LatencySample(seconds, count)`。
   - **KV 缓存条件校验与换算**（严禁用 `basalt_max_context_tokens`、`basalt_kv_cache_used_tokens_peak` 或 `basalt_gpu_memory_*` 替代容量）：
     - 若 `"basalt_kv_cache_used_tokens"` 出现，须通过 `used = _integer(...)`，否则 `used = None`（单独出现但为负数/小数/`NaN`/`Inf` 仍抛 `_InvalidResponse`）；
     - 若 `"basalt_kv_cache_capacity_tokens"` 出现，须通过 `capacity = _integer(...)`，否则 `capacity = None`；
     - 当 `capacity is not None` 时：必须同时满足 `used is not None` 且 `used <= capacity`（缺失 `used` 或 `used > capacity`，含 `capacity == 0` 时缺 `used` 或 `used >= 1`，一律抛 `_InvalidResponse`）；若 `capacity > 0` 则 `kv_cache_fraction = used / capacity`（精确 `int` 除法得到 `[0.0, 1.0]` 有限 `float`），若 `capacity == 0`（此时 `used == 0`）则 `kv_cache_fraction = None`；
     - 当 `capacity is None` 时（无论 `used is None`、`used == 0` 或 `used > 0` 如活跃实采值 `107819`）：合法通过，`kv_cache_fraction = None`。
   - 上述第 4 步内部任一字段缺失（`KeyError`）或 `_integer`/`_real`/范围校验抛出的 `ValueError` 均在局部显式转换为 `raise _InvalidResponse() from None`；外层 `parse_basalt_scrape` 严格维持先捕获 `except _MissingIdentity:`（映射 `ErrorKind.NOT_FOUND` / `"object.not_found"`）再捕获 `except _InvalidResponse:`（映射 `ErrorKind.PARSE` / `"response.invalid"`）的顺序（确保继承自 `ValueError` 的 `_MissingIdentity` 绝不被误判为 `response.invalid`），失败时一律返回整对象失败 `VllmCollectionResult(ObjectKey("vllm", config.id), observation=None, failure=...)`（`unready=False`），**绝不返回部分填充的 `observation`**。全部通过时 `_raw_basalt_observation` 返回单引擎 `ChatEngineSample(engine_id="basalt", ...)` 构成的 `VllmObservation(ModelType.CHAT, identity, (sample,), process_started_at=None)`，由 `parse_basalt_scrape` 封装为 `failure=None, unready=False` 的就绪结果。

<a id="vllm-windows"></a>

### 4. 基线、窗口与 `VllmAccumulator` 引擎感知更新

`VllmAccumulator` 保留全部既有窗口数学（`data/vllm_window.py` 的 `counter_rate` 与 `weighted_latency`、`history_seconds=60.0`、`max_intervals=602`、大整数速率溢出仅将对应速率置 `None` 而不抛异常终止 `Monitor`）：

- **输入原子校验（`_validate`）**：
  - 校验 `sampled_at` 有限非负且严格递增，`result.key == self.spec.key`。
  - 若 `isinstance(result, VllmCollectionResult)`，校验 `type(result.unready) is bool`。
  - 当 `unready is True` 时：仅当 `self.spec.engine is ModelEngine.BASALT`、`result.observation is None` 且 `result.failure is None` 时合法返回 `None`；若 `spec.engine is ModelEngine.VLLM`、或同时携带 `observation` / `failure`，均抛 `ValueError` 且不修改状态。
  - 当 `unready is False` 且 `observation is None` 时：沿用既有规则，要求 `result.failure is not None`（否则抛 `ValueError`）。
  - 当 `observation is not None` 时：
    - 若 `self.spec.engine is ModelEngine.BASALT`：若 `result.failure is not None`（局部失败）立即抛 `ValueError`；要求 `running`、`waiting`、`prompt_tokens`、`generation_tokens`、`ttft`、`queue` 6 项字段均非 `None` 且数值合法，`kv_cache_fraction` 允许为 `None` 或 `[0.0, 1.0]` 有限实数。
    - 若 `self.spec.engine is ModelEngine.VLLM`：完全保留既有规则（`result.failure is None` 时包括 `kv_cache_fraction` 在内的全部适用字段均须非 `None`；`result.failure is not None` 允许局部字段为 `None`）。
- **字段投影与 `KV CACHE / %` 刷新/冻结语义（`accept`）**：
  - 当 `observation is None`（涵盖公共无载荷 `CollectionResult` 失败、vLLM 全对象失败、Basalt 整对象采集失败及 Basalt `unready=True` 未就绪态）：执行 `baselines.clear()`，保留 `self._values` 中所有既有瞬时计数、最后吞吐率与故障前 `kv_cache_percent` 完全不变（首次从未成功采样则保持初始 `None`），保留 `self._windows` 中既有合法延迟区间随时间在 `[sampled_at - 60, sampled_at]` 与后续 `metrics(now)` 中自然过期变为 `None`。
  - 当 `observation is not None` 时：
    - 更新 `running`、`waiting` 与同轮完整有效的 `total = running + waiting`。
    - 对 `ModelType.CHAT` 的 `kv_cache_percent`：
      - 若全部引擎 `kv_cache_fraction is not None`：`values["kv_cache_percent"] = math.fsum(fractions) / len(fractions) * 100`；
      - 否则若 `self.spec.engine is ModelEngine.BASALT`（此时必为 `failure is None` 的健康就绪无正容量样本）：**显式写入 `values["kv_cache_percent"] = None`**，将此前可能存在的旧百分比立即刷新为 `—`；
      - 否则（`ModelEngine.VLLM` 局部失败 `kv_cache_fraction is None`）：保留 `self._values["kv_cache_percent"]` 旧值不变。
    - 独立基线与在线回退（两引擎一致）：累计 token 计数单组回退仅令该组当轮速率（`decode_rate` 或 `prefill_rate`）为 `None` 并以当前计数重建该组基线，不影响另一计数组或延迟窗口；直方图 `_count` 回退、`_sum` 回退或 `_count` 不变而 `_sum` 变化时，仅跳过本轮延迟区间并以当前 `(sum, count)` 重建该直方图基线，60 秒窗口内尚未过期的旧合法区间继续保留参与加权均值；两者均不标 `STALE`、不写 `error.log`。Basalt 观测因 `process_started_at=None` 且 `created_at=None`，完全不受 `/metrics` 中 `process_start_time_seconds` 或 `*_created` 变化影响。

<a id="8-失败保值与历史缺口"></a>

### 5. 失败、未就绪、保值与恢复首轮契约

- **三类运行期结果与状态/日志联动**（`Monitor` 与 `MonitorState` 接合细节见[状态设计](./monitor-state.md)）：
  1. **就绪健康（`failure=None, unready=False`）**：`ObjectSnapshot.stale = False`，写入有效 `HistoryPoint(sampled_at, merged)`，`Monitor` 调用 `ErrorLog.recovered("vllm", config.id)` 解除该模型全部错误指纹的 60 秒限频。若从此前 `STALE`（故障或未就绪）恢复，因 `baselines` 已在 `STALE` 期间清空，恢复首轮立即更新 `running`、`waiting`、`total`、`READY`/`QUEUED` 状态与最新 `kv_cache_percent`（百分比或 `—`），而 `decode_rate` 与 `prefill_rate` 当轮仅建立新基线并输出 `None`（`—`），直方图仅建立新基线不生成跨故障延迟区间，历史图在恢复首轮无主吞吐点（留空），恢复第 2 轮起基于新基线产出真实速率、新增延迟区间与缺口后首个历史点。
  2. **Basalt 未就绪生命周期（`failure=None, unready=True`）**：`ObjectSnapshot.stale = True`，冻结故障前全部瞬时计数、最后吞吐率与 `kv_cache_percent`，清空全部差分基线，写入缺口 `HistoryPoint(sampled_at, None)`，60 秒延迟窗口随旧区间过期自然变为 `None`；`Monitor` **不调用** `ErrorLog.record`（零错误日志），也**不调用** `ErrorLog.recovered`（完整保留此前真实故障的 60 秒单调时钟限频窗口）。
  3. **真实采集故障（`failure!=None, unready=False`）**：`ObjectSnapshot.stale = True`，写入缺口 `HistoryPoint(sampled_at, None)`（vLLM 局部失败仅保留缺失字段旧值并更新其余有效字段；Basalt 全量故障均按整对象失败冻结全部旧值并清空全部基线），`Monitor` 调用 `ErrorLog.record("vllm", config.id, failure, ...)` 按 `(collector, object_id, kind, code)` 执行 60 秒单调时钟限频落盘。

<a id="10-展示与固定布局"></a>
<a id="vllm-view"></a>

### 6. TUI 展示与固定布局契约

本节维护 TUI 下半屏 `Region("service", row, column, width, height)` 内部呈现契约（外框标题 `Models` 与底部 `Models  /  WebUI (disabled)` 由 `compose_frame` 读取 `tui/services.py` 绘制，见[导航设计](./navigation.md#服务入口与键位呈现)；颜色角色见[主题设计](./theme.md)）。

`vllm_cells(snapshot, config, region, view, *, now, history_scales=None) -> tuple[TextCell, ...]` 保持纯函数签名、无 I/O、同时兼容 `DisplayMetadata`（生产输入）与 `AppConfig`（既有单元回归输入），只读取 `ObjectKey("vllm", model.id)`，不在左栏或右侧详情输出任何引擎类型标识（不显示 `vllm` 或 `basalt`）。

<a id="vllm-layout"></a>

#### 1. 固定槽位（更新左栏 `+1` 行）

左模型栏内容区固定为 `[column+2, column+26)`（24 列），栏间竖分隔位于 `column+27`，右详情区为 `[L, R)`（`L = column + 30`，`R = column + width - 2`）。

| 区域 / 相对行 | 内容契约 |
| --- | --- |
| 空配置（`not config.models`） | 仅在相对 `+1` 行、`column+2` 起以 `muted` 绘制一次 `No models configured`（宽 `width-4`），不绘任何指标或历史图（**保留现状**） |
| 左 `+1`（有模型配置） | **留空**（`REQ-001` 变更：移除原 `MODELS / n` 文本，不绘任何字符，保持左栏顶部留白） |
| 左第 `i` 个可见项 `+2 + 4i` | `column+2` 绘选中 `›`（`primary`）；`name` 从 `column+4` 起至多 15 列（末端不超过 `column+19`，选中 `primary`、未选中 `text`）；6 列状态槽 `[column+20, column+26)` 右对齐（**保留现状**，首项 `i=0` 仍位于 `+2` 行与右详情 `+2` 行标题齐平） |
| 左名称下一行 `+3 + 4i` | 大写模型类型与可选显式端口（`muted`），如 `CHAT / :8000`；`explicit_port=None` 时仅显示大写类型，不含引擎名（**保留现状**） |
| 左名称后两行 `+4 + 4i` | 左槽 `[column+2, column+14)` 左对齐 `{running} running`，空 1 列，右槽 `[column+15, column+26)` 右对齐 `{waiting} waiting`；超宽可缩为 `run`/`wait` 乃至 `…`（**保留现状**） |
| 左名称后三行 `+5 + 4i` | 条目间分隔空行；左栏可见容量保持 `capacity = (height - 2) // 4`，无状态连续窗口首项为 `max(0, selected - capacity + 1)`（**保留现状**） |
| 右 `+1`、`+5`、`+11` | 内部留白空行（**保留现状**） |
| 右 `+2`、`+3` | `+2` 左绘已回退 `served_model_name`（`primary`）、右绘 `[R-6, R)` 状态槽；`+3` 绘 `:{effective_port}`（`secondary`）（**保留现状**） |
| 右 `+4`、`+8` | `[L, R)` 横向 `─` 分隔线（`muted`）（**保留现状**） |
| 右 `+6`、`+7` | `RUNNING` / `WAITING` 双统计组（中间分隔列 `S = L + (R - L) // 2`）；`+7` 左 `Total {total} seq`，右 `Chat` 为 `Avg queue {seconds}s`（未知时 `Avg queue —`，无 `s` 后缀）、pooling 为 `Unit: seq`（**保留现状**） |
| 右 `+9`、`+10` | 四等分指标标签（`muted`）与对应纯数值（真实数值 `bold=True`，`—`/`N/A`/`…` 普通字重）（**保留现状**） |
| 右 `+12 ... height-2` | `+12` 历史标题与右侧 `Scale ≤ {upper} {unit}`；`+13` 加粗 `▼` 扫描游标；`+14..height-3` Braille 折线（`height=16` 时与 `+13` 共行）；`height-2` 为 `0s / 15s / 30s / 45s / 59s` 刻度（**保留现状**） |

<a id="vllm-values"></a>

#### 2. 指标格式、状态优先级与 GPU 关联（保留现状并衔接 Basalt）

- 四指标列维持不变：`Chat`（含 `vllm` 与 `basalt`）依次为 `DECODE / tok/s`、`PREFILL / tok/s`、`TTFT / s`、`KV CACHE / %`；`Embedding`/`Reranker` 依次为 `RATE / seq/s`、`Avg queue / s`、`Avg latency / s`、`KV CACHE / %`（固定 `N/A`）。Basalt 就绪但无正容量时 `kv_cache_percent` 为 `None`，展示普通字重 `—`（绝非 `N/A`）。
- 状态优先级：`stale=True` 优先显示 `STALE`（`text`）；否则 `sampled_at is None` 或 `running`/`waiting` 任一未知显示 `—`（`text`）；否则 `waiting > 0` 显示 `QUEUED`（`amber`，且此时新鲜正等待数字用 `amber`），`waiting == 0` 显示 `READY`（`text`）。`STALE` 期间保留的旧数值（含旧正等待数与旧 `KV CACHE / %`）保持 `bold=True` 与 `text` 角色（不用 `amber`）。
- 普通小数最多保留 3 位（`ROUND_HALF_UP` 去尾零），超槽宽先以最多 3 位有效数字科学记数压缩并保留完整指数。GPU 关联高亮严格读取生效配置/元数据的 `model.gpu_ids`（见[硬件设计](./hardware.md)），不采用 Basalt `/v1/models` 响应内的 `basalt.gpu_ids`。

<a id="vllm-history"></a>

#### 3. 60 秒固定位置扫描折线与显示尺度（保留现状）

TUI 历史图继续使用 `tui/history.py` 的 `scan_history` / `_scan_slots` 与会话级 `HistoryScaleTracker`：60 个固定秒槽对应 `[floor(now) - 59, now]` 的 `floor(sampled_at) % 60`，有效 `0` 在基线画点，正值至少高于基线 1 点；相邻有效槽在无真实缺口、未跨游标新旧圈交界且前后样本真实时间差 `<= 2s` 时以 Braille 点阵连线，在 Basalt 未就绪 `STALE`、采集故障 `STALE` 及恢复首轮（速率为 `None`）处自然留白断开；纵轴 `{1, 2, 5} × 10^n` 档位升档立即生效、降档连续满 `5` 秒单调时间生效。Basalt 就绪态无 `capacity` 刷新 `KV CACHE / %` 为 `—` 时，`stale=False` 且 `decode_rate` 正常产出，历史扫描折线连续不断开。

## Alternatives Considered

### Alternative A: 每轮额外请求 Basalt `/props` 或 JSON `/metrics` 强锁引擎版本号 `0.11.0`

*   **Pros**: 与 vLLM `0.31.0` 的强版本锁形式对称。
*   **Cons**: Basalt 无 `/version` 端点，每轮多发一次鉴权 HTTP 请求增加开销，且常规小版本升级会导致监控立即全面中断标 `STALE`。
*   **Reason for Rejection**: 作者拒绝：改为通过 `/v1/models` 与纯文本 `/metrics` 双接口身份匹配、精确标签集合校验、`basalt_model_state` 单一激活六态白名单及 6 项核心指标整对象原子校验防止口径漂移。

### Alternative B: 对 Basalt 缺失的指标（含核心指标或无容量 KV）一律静默显示 `N/A`

*   **Pros**: 引擎缺少任意指标时不会触发 `STALE` 或错误日志。
*   **Cons**: 实采已证明 Basalt 完整导出 6 项核心对话指标；静默转 `N/A` 既会在未来引擎指标改名或损坏时掩盖真实采集故障，又混淆了展示契约中 `N/A`（模型类型不适用，`applicable=False`）与 `—`（适用字段当前无有效值，`value=None`）的语义。
*   **Reason for Rejection**: 作者拒绝：就绪态下 6 项核心指标必填且整对象原子校验；仅对可选 `basalt_kv_cache_capacity_tokens` 执行条件换算，无正容量且健康时将适用字段 `kv_cache_percent` 刷新为 `None`（显示 `—`）。

### Alternative C: 本期对 Basalt 的 `KV CACHE / %` 固定写死 `—`，不解析 `basalt_kv_cache_capacity_tokens`

*   **Pros**: 解析逻辑无需编写 `used / capacity` 条件校验与除法分支。
*   **Cons**: 当宿主机 Basalt 实例导出 `basalt_kv_cache_capacity_tokens` 时仍无法展示 KV 缓存占用率，且无法拦截非法 KV 指标导出。
*   **Reason for Rejection**: 作者拒绝：实现完整的 `basalt_kv_cache_used_tokens` / `basalt_kv_cache_capacity_tokens` 精确标签、非负整数与 `0 <= used <= capacity` 条件换算，并用受控离线样本完整覆盖正容量、零容量、无容量与非法异常分支。

### Alternative D: TUI 移除左栏 `MODELS / <数量>` 后将模型条目整体上移至相对 `+1` 行

*   **Pros**: 左栏顶部少留 1 行空白。
*   **Cons**: 首条模型（`+1` 行）与右侧详情模型标题（`+2` 行）错位，且与上半屏 `Storage`、`Docker` 面板首行留白版式不一致，还会诱发 `(height - 2) // 4` 容量边界偏移。
*   **Reason for Rejection**: 作者拒绝：有模型配置时保留左栏 `+1` 行空白，首条模型继续从 `+2` 行起绘，维持水平齐平与既有容量公式不变。

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy（凭据不落盘、不外发、不进 `repr`）**：`Authorization: Bearer <KEY>` 仅在单模型独占且 `follow_redirects=False` 的请求内即时构造发送；`VllmCollector` 与 `AsyncHttpClient` 不在实例属性上保留明文请求头字典，异常归一化丢弃底层 HTTPX 请求/响应对象，确保 `str`/`repr`、控制台与 `error.log` 零凭据与零响应正文泄漏。
*   **Performance & Resource Bounds（流式有界与共享预算）**：Basalt 两步请求严格共享单次 `collection_timeout` 剩余预算，每步解压字节流上限 `2 MiB`、单次读取块 `<= 64 KiB`、取消/关闭清理 `<= 250ms`；大整数计数通过 `400` 位上限预检与 `Decimal` / Python `int` 精确运算，杜绝指数炸弹导致 CPU 或内存阻塞事件循环。
*   **Backward Compatibility（既有 vLLM 与 IPC v1 零回归）**：`ObjectKey("vllm", config.id)`、静态 `VLLM_TEMPLATES`、IPC v1 白名单指标名与整数 `{"integer": "..."}` 线格式、以及无密钥 `vllm` 模型的三参数 `HttpPort.get` 调用约定全部保持原样。

### Additional Resources

*   [整体设计](./architecture.md)
*   [配置模块设计](./configuration.md)
*   [Monitor 与内存状态设计](./monitor-state.md)
*   [采集错误日志设计](./error-logging.md)
*   [模型导航与服务入口设计](./navigation.md)
*   [Neon Grid 浏览器看板设计](./web-dashboard.md)
*   [dev1-basalt 需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)
*   [配置与鉴权验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/config-and-auth.md)
*   [Basalt 指标与 KV 验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/basalt-metrics-and-kv.md)
*   [Basalt 生命周期与错误验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/basalt-lifecycle-and-errors.md)
*   [看板通用命名与文档验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/dashboard-naming-and-docs.md)
*   [存量代码基线摘录](../dev-workflow/dev1-basalt/REQ-001/archive/R3/codebase-baseline.md)

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `src/joi_observer/data/vllm.py` ([Modify])

*   **Type / Scope**: Python 模型语义观测载体、静态声明与状态窗口累加器
*   **Proposed Changes**:
    *   导入 `ModelEngine` 与 `field`。
    *   `VllmCollectionResult`：在 `observation: VllmObservation | None = None` 后新增 `unready: bool = field(default=False, kw_only=True)`。
    *   `VllmSpec`：在 `served_model_name: str = ""` 后新增 `engine: ModelEngine = ModelEngine.VLLM`；`make_vllm_spec(config: ModelConfig)` 校验 `isinstance(config.engine, ModelEngine)` 且拒绝 `config.engine is ModelEngine.BASALT and config.type is not ModelType.CHAT`（抛 `ValueError`），将 `config.engine` 传入 `VllmSpec`。
    *   `VllmAccumulator.__init__`：校验 `isinstance(spec.engine, ModelEngine)` 及 `BASALT` 仅允许 `ModelType.CHAT`。
    *   `VllmAccumulator._validate`：校验 `VllmCollectionResult.unready` 为严格 `bool`；`unready=True` 仅允许 `spec.engine is ModelEngine.BASALT`、`observation is None` 且 `failure is None`；对 `spec.engine is ModelEngine.BASALT` 且 `observation is not None`，拒绝 `failure is not None`（局部失败），要求 6 项核心字段均非 `None` 且合法，允许 `kv_cache_fraction` 为 `None` 或 `[0.0, 1.0]` 有限实数；`spec.engine is ModelEngine.VLLM` 保留全部既有校验不变。
    *   `VllmAccumulator.accept`：当 `self.spec.model_type is ModelType.CHAT` 且 `observation is not None` 时，若 `all(fraction is not None for fraction in fractions)` 计算 `values["kv_cache_percent"] = math.fsum(fractions) / len(fractions) * 100`，否则若 `self.spec.engine is ModelEngine.BASALT` 显式置 `values["kv_cache_percent"] = None`（`VLLM` 局部失败仍保留旧值）。

#### 2. `src/joi_observer/collectors/vllm.py` ([Modify])

*   **Type / Scope**: Python 异步 HTTP 适配器、多引擎采集器与纯字节解析器
*   **Proposed Changes**:
    *   新增常量 `BASALT_METRICS_PATHS = ("/v1/models", "/metrics")`、`BASALT_READY_STATES = frozenset({"idle", "reading", "generating"})`、`BASALT_UNREADY_STATES = frozenset({"loading", "asleep", "unloaded"})` 及 13 项 `BASALT_TARGETS`。
    *   `HttpPort.get` 与 `AsyncHttpClient.get`：新增可选关键字参数 `headers: Mapping[str, str] | None = None`；`AsyncHttpClient.get` 在设置 `self._active` 与懒创建 `self._client` 之前，当 `headers is not None` 时校验 `isinstance(headers, Mapping)` 且每对键值均为非空 `str`、键名仅含 RFC 9110 ASCII `tchar`（`A-Za-z0-9` 与 ``!#$%&'*+-.^_`|~``）、键值无首尾空白且全部字符位于 `0x20 <= ord(c) <= 0x7E`（违反时抛固定文案 `ValueError("Invalid HTTP headers.")`），仅在 `headers` 非空时向 `self._client.stream("GET", url, headers=dict(headers), timeout=timeout)` 传入 `headers`。
    *   新增公开纯解析函数 `parse_basalt_scrape(config: ModelConfig, *, models: bytes, metrics: bytes) -> VllmCollectionResult` 与私有辅助函数 `_raw_basalt_observation(config: ModelConfig, metrics: bytes) -> VllmObservation | None`：入口在 `try` 块外先校验 `config.engine is ModelEngine.BASALT and config.type is ModelType.CHAT`（否则抛 `ValueError`）；`try` 内依次直接传入 `bytes` 执行 `_check_models(models, identity)` 与 `_raw_basalt_observation(config, metrics)` 四阶段解析（首步调用 `_decode(metrics)` 解码；未就绪三态返回 `None` 封装为 `unready=True`，第 3、4 阶段内部将 `(KeyError, ValueError)` 显式转为 `raise _InvalidResponse() from None`，外层严格按 `except _MissingIdentity:` → `except _InvalidResponse:` 顺序映射 `NOT_FOUND` 与 `PARSE`）。
    *   `VllmCollector.__init__`：校验 `isinstance(config.engine, ModelEngine)` 且拒绝 `BASALT` 搭配非 `CHAT`。
    *   `VllmCollector.collect`：按 `config.engine` 选择 `METRICS_PATHS`（vLLM）或 `BASALT_METRICS_PATHS`（Basalt）；按 `config.api_key` 与 Basalt `/metrics` 构造单步局部 `headers`（非空时传 `headers=headers`，为空时保持三参数 `self.http.get` 调用）；首步 `/v1/models`（及 vLLM 首步 `/version`）返回 `200` 后立即校验并失败短路，全部获取后分别调用 `parse_scrape` 或 `parse_basalt_scrape`。

#### 3. `src/joi_observer/tui/vllm.py` ([Modify])

*   **Type / Scope**: TUI 模型服务面板纯渲染函数
*   **Proposed Changes**:
    *   在 `vllm_cells` 非空模型分支中移除 `put(1, region.column + 2, f"MODELS / {len(config.models)}", 24, "muted")`，保持相对第 `+1` 行留空、模型条目仍从 `offset = 2 + 4 * (index - first)` 绘制、空配置分支 `put(1, region.column + 2, "No models configured", ...)` 保持不变，并同步更新模块 docstring。

#### 4. `tests/test_vllm_collector.py`、`tests/test_vllm_httpx.py`、`tests/test_vllm_state.py`、`tests/test_vllm_integration.py`、`tests/test_vllm_view.py` ([Modify])

*   **Type / Scope**: 离线采集、HTTPX 鉴权/重定向、状态窗口与 TUI 视图回归及新增测试
*   **Proposed Changes**:
    *   在 `test_vllm_view.py`（及关联视图测试）中将已确认变更的左栏 `+1` 行 `MODELS / n` 断言迁移为第 `+1` 行留空、首模型位于 `+2` 行对齐与空态保持断言。
    *   直接读取归档实机样本目录 `docs/dev-workflow/dev1-basalt/archive/R1/basalt-evidence-20261230T025855Z/` 结合用例内受控构造样本（不另建重复夹具目录），新增或扩展 Basalt 两步采集、单模型 `Authorization: Bearer <KEY>` 注入与 `3xx` 禁止重定向零外泄、归档实采 `deepseek-v4.1-flash` 样本解析、六态前向兼容、未就绪短路、KV 条件换算与非法整对象失败、在线计数/直方图回退与忽略 `process_start_time_seconds`/`*_created`、以及同机 vLLM `0.31.0` 共存离线测试。

### Verification Plan

在本地 Ubuntu 或本机 WSL Ubuntu 离线环境下验证以下 R2 验证路径与关键契约点：

*   **单模型请求头隔离与重定向保护**：覆盖 `P-CFG-007`、`P-CFG-015`、`P-BSL-001`——验证 `vllm`（三步）与 `basalt`（两步且 `/metrics` 带 `Accept: text/plain`，零 `/version` 请求）精确携带或省略 `Authorization: Bearer <KEY>`，`301`/`302`/`307` 不跟随且零凭据转发，运行期采集对象 `str`/`repr` 零凭据出现。
*   **Basalt 就绪态核心指标、回退与多客户端采样隔离**：覆盖 `P-BSL-002`～`P-BSL-009`、`P-BSL-017`、`P-BSL-018`——基于归档实机样本与多轮增量样本核对双接口身份匹配、三类就绪态及值为 `0` 未知状态/子集前向兼容、多模型与非目标序列过滤、差分吞吐（忽略自带瞬时 gauge `9999`）、60 秒加权延迟、配置 `gpu_ids` 高亮、单组计数/直方图回退、忽略 `process_start_time_seconds`/`*_created`、同机 vLLM `0.31.0` 独立局部失败无回归及多客户端切模型/换主题不增加采样次数。
*   **KV 缓存条件换算与整对象失败冻结**：覆盖 `P-BSL-010`～`P-BSL-016`——核对无 `capacity`（含 `used == 0`、`used > 0`、缺 `used`）与 `capacity == 0 && used == 0` 将旧百分比刷新为 `—` 且不断曲线，正整数 `capacity` 精确换算 `0`/`25`/`33.333`/`100`，以及 7 类 KV 非法形态触发整对象 `STALE`、冻结全部旧值并记录 `collector: "vllm"` 的 `response.invalid`。
*   **未就绪生命周期、全量错误分类与恢复闭环**：覆盖 `P-ERR-001`～`P-ERR-015`（与[状态设计](./monitor-state.md)联合验证）——核对 `loading`/`asleep`/`unloaded` 短路静默 `STALE` 且保留 60 秒限频、前置词法/标签越界仍报 `response.invalid`、首步 `/v1/models` 短路分类、`/metrics` 12 类边界错误分类、`STALE` 冻结与 60 秒延迟自然过期、以及恢复首轮清 `STALE`/解限频/重建基线无跨故障尖峰。
*   **TUI 左栏首行留空与对齐**：覆盖 `P-UI-001`～`P-UI-003`——核对有模型配置时左栏 `+1` 行留空、`+2` 行与右详情齐平、`(height - 2) // 4` 溢出滚动、无引擎标识及空配置 `+1` 行 `No models configured`。

--------------------------------------------------------------------------------

*Drafted with EGM*
