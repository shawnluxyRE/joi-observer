# Monitor 与内存状态设计

*   **Author:** shawnluxyRE
*   **Status:** Draft
*   **Date:** 2026-12-30

--------------------------------------------------------------------------------

## Overview

本模块（`src/joi_observer/collectors/base.py`、`src/joi_observer/monitor.py`、`src/joi_observer/data/models.py` 与 `src/joi_observer/data/state.py`）维护宿主机常驻采集服务内的独立周期采样调度、公共采集结果分型、唯一权威内存状态 `MonitorState` 以及采集结果与受控错误日志 `ErrorLog` 的提交协调契约。硬件、Docker 与多引擎模型（vLLM / Basalt）采集器均通过同一 `Monitor → MonitorState` 单写者管线更新内存快照，TUI 与 Web 客户端仅通过本机只读 IPC 消费不可变 `StateSnapshot`（参看[整体设计](./architecture.md)）。

- **现状基线（保留有效契约）**：已实现每来源独立固定相位调度（`start + n × sample_interval`）、慢源忙时跳槽不重叠、单任务超时与未知异常隔离清洗、GPU 动态发现原子注册、`CollectionResult` / `MetricCollectionResult` / `VllmCollectionResult` 三层结果分型与 `ObjectSpec` / `VllmSpec` 严格匹配、`[now - 60, now]` 与 `602` 点双重有界历史、以及 `250ms` 来源清理与 `1s` 组合根共享停机预算。
- **拟议变更（`dev1-basalt / REQ-001`）**：在不改动公共基类 `CollectionResult`（保持 `data/models.py` 零 vLLM 依赖）与 `ErrorLog` 内部实现的前提下，将 `MonitorState.accept` 与 `Monitor._iterate` 扩展为**三态提交协调契约**——支持 `VllmCollectionResult(..., unready=True)` 表达 Basalt 模型合法未就绪生命周期（`loading` / `asleep` / `unloaded`）：`MonitorState` 将该对象标为 `stale=True`、冻结故障前展示指标、置 `baseline_valid=False` 并追加历史缺口 `HistoryPoint(sampled_at, None)`；`Monitor` 正常触发发布更新通知，但**既不调用 `ErrorLog.record` 写入错误日志，也不调用 `ErrorLog.recovered` 重置该模型此前真实故障的 60 秒限频窗口**。

## The Problem

既有 `Monitor` 与 `MonitorState` 采用二元结果假设：`result.failure is None` 即代表“在线健康成功”（清除 `stale`、写入有效历史点并调用 `ErrorLog.recovered` 清空错误限频指纹），`result.failure is not None` 即代表“真实采集故障”（置 `stale=True`、写入历史缺口并调用 `ErrorLog.record` 落盘错误日志）。

接入支持按需唤醒与自动休眠的 Basalt 对话模型后，模型处于 `loading`、`asleep`、`unloaded` 未就绪态时存在三方约束冲突：

1. 模型当前不能处理推理请求，若按 `failure is None` 常规成功路径处理，看板会误显虚假的 `READY` 并用休眠期零增量继续绘制有效 `0 tok/s` 曲线。
2. 若将其包装为带 `Failure` 的错误结果提交，夜间长期休眠会每 60 秒向 `error.log` 持续刷写无效 `ERROR` 记录，淹没真实的鉴权或断连故障。
3. 若仅在 `Monitor` 拦截某种特殊 `Failure` 不写日志、或将其当作恢复去调用 `ErrorLog.recovered`，则在“真实故障（`t=0s` 写日志）→ 重启加载 `loading`（`t=10s`）→ 再次崩溃（`t=30s`）”循环中会提前清除 60 秒限频指纹，导致同一故障在 60 秒限频窗口内重复刷写日志。

通过在专用子类 `VllmCollectionResult` 上引入受严格校验的布尔关键字标记 `unready`（`data/models.py` 基类不变），由 `MonitorState` 统一驱动 `stale=True` 与历史缺口，并在 `Monitor._iterate` 对 `unready=True` 执行“静默提交（不 `record`、不 `recovered`）”，即可零侵入复用 `ErrorLog` 既有 60 秒单调时钟限频机制。

## Goals

*   **保留公共结果隔离与既有调度契约**：`data/models.py::CollectionResult` 继续仅含 `key` 与 `failure` 两个字段且不导入 `data/vllm.py`；硬件、Docker、GPU 动态发现与 vLLM `0.31.0` 的全部调度、超时、局部/整对象失败与停机清理行为零回归。
*   **支持模型未就绪静默 `STALE` 状态转换（`AC-005`）**：当 `MonitorState.accept` 收到合法的 `VllmCollectionResult(key, observation=None, failure=None, unready=True)` 时，原子将该对象置为 `stale=True`、保留故障前展示值、使跨故障基线失效（`baseline_valid=False`）、追加 `HistoryPoint(sampled_at, None)` 缺口并递增 `revision`。
*   **保持错误日志免噪音与 60 秒限频连续性（`AC-005`）**：`Monitor._iterate` 对 `unready=True` 结果照常触发 `on_update` 唤醒快照发布，但既不调用 `ErrorLog.record`，也不调用 `ErrorLog.recovered`；仅当后续收到 `failure is None` 且 `unready is False` 的健康就绪结果时，才清除 `stale` 并调用 `ErrorLog.recovered` 解除限频。

## Non-Goals

*   不在 `data/models.py` 的 `CollectionResult`、`MetricCollectionResult`、`ObjectSnapshot` 或本机 IPC 协议中新增 `unready` 字段（对外快照仍统一通过 `ObjectSnapshot.stale: bool` 与 `HistoryPoint(sampled_at, None)` 表达不可用与曲线缺口）。
*   不修改 `ErrorLog` 的文件格式、错误码目录、60 秒单调时钟限频键或轮转逻辑（见[错误日志设计](./error-logging.md)）。
*   不允许普通 `ObjectSpec`（硬件、存储、Docker）或 `engine=vllm` 的 `VllmSpec` 提交 `unready=True` 结果。

## Open Questions

*   无未决问题（三态生命周期与限频保持规则已在[需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)及[验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/basalt-lifecycle-and-errors.md)中确认收敛）。

## Critical User Journeys (CUJs)

### CUJ 1: 真实故障 → 未就绪加载 → 60 秒内同故障重现时的限频保持

*   **Given**: Basalt 模型对象 `ObjectKey("vllm", "chat")` 已注册于 `Monitor` 与 `MonitorState`。
*   **When**: `t=0s` 采集返回 HTTP `503`（`failure=source.unavailable`）；`t=10s` 与 `t=20s` 服务重启进入 `loading=1`（返回 `VllmCollectionResult(key, unready=True)`）；`t=30s` 再次崩溃返回 `503`（`source.unavailable`）；`t=60s` 仍返回 `503`。
*   **Then**: `t=0s` 置 `stale=True` 并向 `error.log` 写入第 1 条记录；`t=10s`、`t=20s` 维持 `stale=True`、持续写入历史缺口并通知 IPC 发布，`error.log` 无新增；`t=30s` 因 `t=10s`/`20s` 未调用 `recovered`，60 秒限频依然生效，`error.log` 不写第 2 条；`t=60s` 限频期满正常写入第 2 条（对应 `P-ERR-001`、`P-ERR-005`）。

### CUJ 2: 从故障或未就绪恢复至就绪态健康采样的闭环

*   **Given**: Basalt 模型在 `t=0s` 发生 `source.unavailable` 写日志，随后处于故障或 `asleep` 未就绪 `STALE` 状态（冻结了故障前旧值）。
*   **When**: `t=20s` 模型返回就绪态健康观测（`failure=None, unready=False`），`t=30s`（距 `t=0s` 不足 60 秒）再次发生 `source.unavailable`。
*   **Then**: `t=20s` `MonitorState` 清除 `stale=False`、更新瞬时指标并仅重建差分基线（不写恢复日志），`Monitor` 调用 `ErrorLog.recovered("vllm", "chat")` 清除限频预占；`t=30s` 同错误码再次发生时立即向 `error.log` 写入新记录（对应 `P-ERR-012`、`P-ERR-013`）。

## Technical Plan (Architecture)

### 类与对象简介

| 图中名称 | 简介 |
| --- | --- |
| `Monitor` | 单一写入调度类，按独立周期调用来源采集器、向 `MonitorState` 原子提交结果，并按三态规则协调 `ErrorLog` 与发布更新通知。 |
| `Collector`（时序图为单对象采集器） | 单对象异步采集协议接口，每次 `collect()` 返回一份不可变 `CollectionResult` 子类或公共失败结果。 |
| `MonitorState`（对象别名 `State`） | 宿主机权威内存状态类，按 `ObjectKey` 维护最新指标、`stale` 状态、60 秒有界历史及模型专用 `VllmAccumulator`。 |
| `ErrorLog`（对象别名 `Log`） | 受控采集错误日志类，对真实失败按 `(collector, object_id, kind, code)` 执行 60 秒单调时钟限频并异步轮转落盘。 |
| `CollectionResult` | 公共不可变结果基类，仅携带 `key` 与可选关键字 `failure`，供超时或未知异常生成无载荷整对象失败。 |
| `MetricCollectionResult` | 平面指标采集结果子类，供硬件、存储与 Docker 等普通 `ObjectSpec` 提交指标元组。 |
| `VllmCollectionResult` | 模型语义采集结果子类，供 `VllmSpec` 提交 `VllmObservation`、受控 `Failure` 或 Basalt 未就绪标记 `unready`。 |
| `StateSnapshot` | 整体不可变状态快照类，按对象注册顺序保存一次只读投影的 `ObjectSnapshot` 元组与状态 `revision`。 |
| `ObjectSnapshot` | 单对象不可变展示视图类，保存当前投影 `metrics`、`stale` 布尔值、`sampled_at` 与 60 秒内 `HistoryPoint` 元组。 |
| `CollectorRuntime`（对象别名 `Runtime`） | 采集运行期组合根类，接收 `Monitor` 的常量时间更新通知并向 IPC 发布侧提供只读 `StateSnapshot`。 |

### 简化类图

```mermaid
classDiagram
    direction TB
    class Monitor {
        +register_discovery(discovery)
        +poll()
        +run(stop)
        +stop()
    }
    class Collector {
        <<interface>>
        +spec: ObjectSpec
        +collect() CollectionResult
        +close()
    }
    class MonitorState {
        +register(spec)
        +accept(result, sampled_at)
        +snapshot() StateSnapshot
    }
    class ErrorLog {
        +record(collector, object_id, failure, monotonic_time, occurred_at) bool
        +recovered(collector, object_id)
    }
    class CollectionResult {
        +key: ObjectKey
        +failure: Failure [0..1]
    }
    class MetricCollectionResult {
        +metrics: tuple
    }
    class VllmCollectionResult {
        +observation: VllmObservation [0..1]
        +unready: bool
    }
    class StateSnapshot {
        +objects: tuple
        +revision: int
    }
    class ObjectSnapshot {
        +key: ObjectKey
        +metrics: tuple
        +stale: bool
        +sampled_at: float [0..1]
        +history: tuple
    }

    Monitor --> "0..*" Collector
    Monitor --> "1" MonitorState
    Monitor --> "1" ErrorLog
    Collector ..> CollectionResult
    CollectionResult <|-- MetricCollectionResult
    CollectionResult <|-- VllmCollectionResult
    MonitorState ..> StateSnapshot
    StateSnapshot --> "0..*" ObjectSnapshot
```

### 关键交互时序图

```mermaid
sequenceDiagram
    participant Monitor as Monitor
    participant Collector as 单对象 Collector
    participant State as MonitorState
    participant Log as ErrorLog
    participant Runtime as CollectorRuntime

    Monitor->>Collector: collect()
    Collector-->>Monitor: CollectionResult（含 Metric / Vllm 子类）
    Monitor->>State: accept(result, 完成单调时刻)
    alt result.failure != None（真实采集失败）
        Note over State: stale=True，保旧值，写 HistoryPoint(t, None)
        Monitor->>Log: record(collector, object_id, failure, 单调时刻, 本地墙钟)
    else VllmCollectionResult 且 result.unready == True（Basalt 未就绪态）
        Note over State: stale=True，保旧值，清基线，写 HistoryPoint(t, None)
        Note over Monitor,Log: 静默保持：既不调 record，也不调 recovered（保留既有 60s 限频窗口）
    else 健康成功采样（failure == None 且非 unready）
        Note over State: stale=False，更新指标，写有效 HistoryPoint
        Monitor->>Log: recovered(collector, object_id)
    end
    Monitor-)Runtime: on_update 置位通知
    Runtime->>State: snapshot()
    State-->>Runtime: 不可变 StateSnapshot
```

<a id="collection-results"></a>

### 1. 公共结果分型与 `ObjectSpec` 匹配契约

公共结果维持三类冻结 dataclass，`failure` 统一为 `kw_only=True`：

| 类型与位置 | 构造签名 | 匹配 `Spec` 与合法载荷规则 |
| --- | --- | --- |
| `data/models.py::CollectionResult` | `CollectionResult(key, *, failure=None)` | **保留现状**：仅含 `key` 与 `failure`；`Monitor` 可对任意 `ObjectSpec` 或 `VllmSpec` 提交 `failure != None` 的无载荷整对象失败；`failure=None` 的基类结果在 `MonitorState.accept` 原子抛 `ValueError`。 |
| `data/models.py::MetricCollectionResult` | `MetricCollectionResult(key, metrics=(), *, failure=None)` | **保留现状**：仅匹配普通 `ObjectSpec`（硬件、存储、Docker 及使用普通 `ObjectSpec` 的通用状态测试）；成功时 `metrics` 必须完整覆盖模板字段，局部失败仅更新已提供有效字段并保留缺失字段旧值。向 `VllmSpec` 提交该类型原子抛 `ValueError`。 |
| `data/vllm.py::VllmCollectionResult` | `VllmCollectionResult(key, observation=None, *, failure=None, unready=False)` | **扩展 `unready`（`kw_only=True`）**：仅匹配 `VllmSpec`（向普通 `ObjectSpec` 提交原子抛 `ValueError`）。由 `VllmAccumulator` 先执行引擎感知原子校验：`unready=True` 仅在 `VllmSpec.engine == ModelEngine.BASALT`、`observation is None` 且 `failure is None` 时合法；`unready=False` 时保持“成功必有完整 `observation`、整对象失败允许 `observation=None, failure!=None`、仅 `engine=vllm` 允许局部失败”的规则。 |

### 2. 采样节奏、超时、发现与关闭（保留现状）

`Monitor` 的全部调度与生命周期契约保持不变：

- 启动后首次 `poll()` 立即以当前单调时钟为各来源 `origin` 派发采集，后续按固定网格 `origin + n × sample_interval` 推进；来源仍在途时跳过已到期槽位，不排队、不补采、不重叠；完成时间戳在任务结束或超时瞬间取 `clock()` 与 `wall_clock()`，不受延迟收割影响。
- 单任务受 `asyncio.timeout(self._timeout)` 约束，超时归一为 `CollectionResult(key, failure=Failure(TIMEOUT, "collection.timeout", ...))`；未知异常、返回非预期结果类型或 `result.key != key` 归一为 `CollectionResult(key, failure=Failure(UNEXPECTED, "collector.unexpected", ...))`，彻底剥离原始异常文本。
- `register_discovery` 在首次调度前注册 GPU `Discovery`，新发现的 GPU `ObjectSpec` 动态调用 `MonitorState.register` 并立即派发首次采样，旧槽位不因盘点为空或失败而删除（见[硬件设计](./hardware.md)）。
- 取消传播不计为失败；`Monitor.stop()` 与 `CollectorRuntime.close()` 共享 `1` 秒 `ShutdownBudget`（单来源取消/关闭预算 `250ms`），停机后绝不提交迟到结果。

### 3. `MonitorState` 与 `Monitor` 三态提交协调（`REQ-001` 拟议变更）

<a id="vllm-state"></a>

#### 1. `MonitorState.accept` 状态与历史更新规则

在 `src/joi_observer/data/state.py` 的 `MonitorState.accept(result, *, sampled_at)` 中：

1. 完成既有 `result` 类型、`key`、严格递增 `sampled_at`、`failure` 类型校验后，分派至 `entry.accumulator.accept(result, sampled_at=sampled_at)`（当 `entry.accumulator is not None`，即 `VllmSpec`）或普通 `MetricCollectionResult` / 无载荷失败基类分支，取得经过完整校验的 `metrics` 元组并核对声明字段集合。
2. 定义本次提交是否为陈旧/不可用点：
   - `is_unready = isinstance(result, VllmCollectionResult) and result.unready`
   - `is_stale = result.failure is not None or is_unready`
   （注：当 `entry.accumulator is not None` 时，`entry.accumulator.accept` 已先一步校验了 `type(result.unready) is bool` 及 `unready=True` 的合法前置条件；普通 `ObjectSpec` 分支拒绝任何 `VllmCollectionResult`。）
3. 判定上一轮提交是否为健康可比较样本：
   - `previous = entry.latest_result`
   - `previous_healthy = (previous is not None and previous.failure is None and not (isinstance(previous, VllmCollectionResult) and previous.unready))`
   - 仅当 `previous_healthy` 为 `True` 时更新 `entry.previous_success = previous` 与 `entry.previous_success_at = entry.sampled_at`；
   - `entry.baseline_valid = (not is_stale) and previous_healthy`。
4. 原子更新条目与有界历史：
   - `entry.latest_result = result`
   - `entry.sampled_at = sampled_at`
   - `entry.metrics = merged`
   - `entry.stale = is_stale`
   - `entry.history.append(HistoryPoint(sampled_at, None if entry.stale else merged))`
   - 按 `[sampled_at - history_seconds, sampled_at]` 与 `max_history_points`（`602`）裁剪 `entry.history`，递增 `self._revision += 1`。
5. `MonitorState.snapshot()` 保持不变：只读读取 `clock()`，对 `VllmSpec` 调用 `entry.accumulator.metrics(now=now)` 投影当前 60 秒有效延迟窗口（`STALE` 期间旧延迟区间满 60 秒后自动投影为 `None`，不改变 `revision`），并过滤超出 `[now - history_seconds, now]` 的历史点，返回深不可变 `StateSnapshot`。

#### 2. `Monitor._iterate` 错误日志三态协调规则

在 `src/joi_observer/monitor.py` 的 `Monitor._iterate` 收割非取消完成任务并成功执行 `self._state.accept(result, sampled_at=slot.completed_at)` 后，按以下三分支协调 `self._error_log`：

```text
if result.failure is not None:
    self._error_log.record(
        key.collector, key.object_id, result.failure,
        monotonic_time=slot.completed_at,
        occurred_at=slot.completed_wall_at,
    )
elif isinstance(result, VllmCollectionResult) and result.unready:
    pass  # 未就绪生命周期：不记录错误日志，也不清除该对象既有限频预占
else:
    self._error_log.recovered(key.collector, key.object_id)
```

随后无论处于上述哪一分支，均照常调用 `if self._on_update is not None: self._on_update()`，确保模型进入未就绪 `STALE`、处于 `STALE` 或从 `STALE` 恢复时，IPC 发布器均在下一事件循环轮次立即向 TUI 与 Web 推送最新完整快照。

## Alternatives Considered

### Alternative A: 为 Basalt 未就绪态构造特殊 `Failure` 并在 `ErrorLog.record` 中静默丢弃

*   **Pros**: `MonitorState` 无需感知 `unready`，可直接沿用 `failure is not None` 置 `stale=True`。
*   **Cons**: 将正常按需休眠/加载生命周期伪造为 `Failure` 污染了错误分类目录（`ErrorKind` 明确声明不包含正常停止或非故障状态），且需在 `ErrorLog` 中添加针对特定采集器生命周期的特例过滤，破坏 `ErrorLog` 的通用职责边界。
*   **Reason for Rejection**: 作者拒绝：保持 `Failure` 仅表达真实采集故障，在模型专属结果 `VllmCollectionResult` 上以显式布尔关键字 `unready` 表达未就绪态。

### Alternative B: 在公共基类 `data/models.py::CollectionResult` 上增加 `unready` 或 `stale` 字段

*   **Pros**: `Monitor` 与 `MonitorState` 可直接读取基类属性而无需导入或判断 `VllmCollectionResult`。
*   **Cons**: 扩大了硬件、存储、Docker 等所有来源的公共基类表面积（既有契约测试 `tests/test_state.py` 明确校验公共基类仅承载 `key` 与 `failure` 且允许任意对象提交无载荷失败），容易让普通来源误提交“无 `failure` 也无指标的 `stale` 结果”。
*   **Reason for Rejection**: 作者拒绝：仅在唯一具备模型加载/休眠状态机的 `VllmCollectionResult` 上定义 `unready: bool = False`，保持 `data/models.py` 极简稳定且既有公共基类测试零改动通过。

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Determinism & Monotonicity（单调时间确定性）**：状态历史裁剪、延迟窗口过期与错误日志 60 秒限频继续统一使用注入的单调时钟 `clock()`，不受系统墙钟校时影响。
*   **Memory & Shutdown Bounds（内存与停机有界）**：`unready=True` 提交遵循同一 `602` 点与 `60` 秒有界历史队列裁剪，长期休眠不会累积无界历史缺口；停机总预算维持 `1` 秒不变。
*   **Protocol Compatibility（IPC 快照零变更）**：`ObjectSnapshot` 与 `StateSnapshot` 字段保持不变，未就绪态对外统一呈现为 `stale=True` 与 `HistoryPoint(sampled_at, None)`，IPC v1 编解码器与客户端缓存无需新增状态字段。

### Additional Resources

*   [整体设计](./architecture.md)
*   [多引擎模型采集与呈现设计](./vllm.md)
*   [采集错误日志设计](./error-logging.md)
*   [本机快照协议](./ipc.md)
*   [dev1-basalt 需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)
*   [Basalt 生命周期与错误验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/basalt-lifecycle-and-errors.md)
*   [存量代码基线摘录](../dev-workflow/dev1-basalt/REQ-001/archive/R3/codebase-baseline.md)

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `src/joi_observer/data/state.py` ([Modify])

*   **Type / Scope**: Python 权威内存状态模块
*   **Proposed Changes**:
    *   从 `joi_observer.data.vllm` 补充导入 `VllmCollectionResult`（该模块原本已导入 `VllmAccumulator` 与 `VllmSpec`）。
    *   在 `MonitorState.accept` 中将 `is_stale` 判定更新为 `result.failure is not None or (isinstance(result, VllmCollectionResult) and result.unready)`，并将 `previous` 是否为健康样本的判定同步排除 `unready=True`，据此更新 `entry.previous_success`、`entry.baseline_valid`、`entry.stale` 与 `HistoryPoint(sampled_at, None if entry.stale else merged)`；更新 `accept` 文档字符串说明三态契约。

#### 2. `src/joi_observer/monitor.py` ([Modify])

*   **Type / Scope**: Python 采样调度与错误日志协调模块
*   **Proposed Changes**:
    *   从 `joi_observer.data.vllm` 导入 `VllmCollectionResult`。
    *   在 `Monitor._iterate` 任务完成提交段，将原二元 `if result.failure is None / else` 扩展为三分支：`if result.failure is not None:` 调用 `self._error_log.record(...)`；`elif isinstance(result, VllmCollectionResult) and result.unready:` 既不调用 `record` 也不调用 `recovered`；`else:` 健康成功调用 `self._error_log.recovered(key.collector, key.object_id)`。`self._on_update()` 在三分支下均保持调用，并同步更新 `Monitor.poll` 文档字符串中的三态协调说明。

#### 3. `tests/test_monitor.py`、`tests/test_vllm_state.py`、`tests/test_vllm_state_edges.py` ([Modify])

*   **Type / Scope**: 调度器、状态与错误限频联动离线测试
*   **Proposed Changes**:
    *   保留全部既有公共结果、超时、异常脱敏、多引擎局部失败与窗口过期测试不变。
    *   新增 `unready=True` 提交下的状态 `stale=True`、旧值冻结、基线清空、历史缺口、60 秒延迟自然过期、非法 `unready` 组合原子拒绝（如 `engine=vllm` 或普通 `ObjectSpec` 或携带 `observation`/`failure`）、以及 `Monitor` 与真实 `ErrorLog` 联动的“故障 → 未就绪 → `< 60s` 同故障仍被抑制 / `>= 60s` 再写 / 不同错误码立写 / 就绪恢复首轮解除限频”闭环测试。

### Verification Plan

在本地 Ubuntu 或本机 WSL Ubuntu 离线环境下验证以下 R2 验证路径与关键契约点：

*   **未就绪静默 `STALE` 与历史缺口**：覆盖 `P-ERR-001`、`P-ERR-003`、`P-ERR-004`——验证 `loading`/`asleep`/`unloaded` 三态持续采样超 60 秒时，`ObjectSnapshot.stale == True`、历史持续记录缺口、`on_update` 正常触发发布且 `error.log` 全程零记录。
*   **未就绪不重置既有 60 秒错误限频**：覆盖 `P-ERR-005`——以可控单调时钟按 `0s`（`503`）→ `10s`/`20s`（`unready=True`）→ `30s`（`503` 被抑制；对照支线 `401` 立即记录）→ `60s`（`503` 满窗记录）核对真实 `ErrorLog` 落盘行数与内容。
*   **`STALE` 期间全字段冻结、延迟过期与恢复首轮基线重建**：覆盖 `P-ERR-010`～`P-ERR-015`——核对首次即未就绪/故障时保持全 `—`、有基线后进入 `STALE` 冻结全部瞬时值/最后吞吐率/`KV CACHE / %` 且 60 秒后 `TTFT`/`Avg queue` 自然变为 `—`，恢复首轮清除 `STALE`、解除 `ErrorLog` 限频、当轮 `DECODE`/`PREFILL` 为 `—` 无跨故障尖峰，恢复第 2、3 轮正常产出新速率与历史新段。

--------------------------------------------------------------------------------

*Drafted with EGM*
