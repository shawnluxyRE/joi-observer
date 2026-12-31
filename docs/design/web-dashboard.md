# Neon Grid 浏览器看板设计

*   **Author:** shawnluxyRE
*   **Status:** Draft
*   **Date:** 2026-12-30

--------------------------------------------------------------------------------

## Overview

本模块（`src/joi_observer/web/static/index.html`、`src/joi_observer/web/static/dashboard.css`、`src/joi_observer/web/static/dashboard.js` 与 `src/joi_observer/web/static/logo.svg`）实现运行在用户浏览器中的单页只读 Neon Grid 监控看板。每个浏览器标签页拥有独立的 DOM 文档、流式 `/api/live` NDJSON 读取器、主题偏好、可见模型选择及 60 秒步进曲线时钟，仅消费宿主机采集服务经[本机快照协议](./ipc.md)与 [Web 数据通道](./web.md)转发的白名单脱敏快照，不接触任何采集配置、密钥、Docker socket 或 GPU 设备（参看[整体设计](./architecture.md)）。

- **现状基线（保留有效契约）**：已实现 `DashboardBoot` 同版资源 8 秒启动守护与退避刷新、`LiveFeed` 单次同源流读取与 `X-Joi-Sent-At` 5 秒新鲜度判定、断连保留末帧并叠加顶部重连状态条与指数退避重连（`instance_id` 变更自动清空旧历史）、桌面（`1280×900`）/中屏（`<= 850px`）/窄屏（`<= 600px`，如 `390×844`）响应式半屏栅格、四套主题切换、像素实测完整前缀裁剪（`fitRows`/`trimRows`）、精确 `BigInt` 整数与三位小数指标渲染、配置驱动 GPU 分组关联（`data-linked`），以及 `HistoryWindowClock` 单调步进的近 60 秒平滑 SVG 曲线与断口渲染。
- **拟议变更（`dev1-basalt / REQ-001`）**：
  1. **模型面板与底部服务入口通用命名**：下半屏模型面板 `<legend>` 由 `vLLM` 改为 `MODELS`；底部服务导航当前激活按钮（`aria-current="page"`）文本由 `vLLM` 改为 `Models`；模型选择侧栏容器 `<aside id="models">` 的 `aria-label` 由 `"Choose a vLLM model"` 改为 `"Choose a model"` 并设置 `tabindex="-1"`；左上角 `GPU FABRIC / <数量> DEVICES` 保持不变，模型卡片与详情不展示任何底层引擎标识。
  2. **移除模型左栏标题行与零可见容量无障碍焦点回退**：删除 `<aside id="models">` 内部的 `<h2 tabindex="-1">Models</h2>`（原渲染 `MODELS / <数量>`），将 `#models` 桌面栅格改为单行 `grid-template-rows: minmax(0, 1fr)` 让 `[data-list-body="model"]` 占满容器高度；当可见模型容量缩至 `0` 时，列表区留白（不误显 `No models configured`）、清空右侧 `#detail` 与全部 GPU `data-linked` 高亮，且**仅当原键盘焦点位于被隐藏的模型按钮上时**将焦点编程回退至 `#models` 侧栏容器（`#models` 不进入常规 `Tab` 键焦点序列，原焦点在面板外控件时不抢夺焦点）。
  3. **移除 `DOCKER` 面板数量后缀**：`renderDocker` 在常规、超量截断、零可见容量及空配置下均固定将 `<legend>` 设为 `DOCKER`（不再拼接 `/ <数量>` 后缀），且已配置容器但可见行数为 `0` 时内容区保持留白、不误显 `No containers configured`。
  4. **Basalt 对话模型展示兼容**：直接消费 `vllm/<id>` 快照中的 Basalt `chat` 数据，包括就绪态无正容量 `kv_cache_percent = null` 刷新显示普通字重 `—`（非 `N/A`）且 SVG 曲线连续不断开，以及未就绪/故障 `stale = true` 时冻结旧值、`TTFT`/`Avg queue` 60 秒自然过期为 `—` 与 SVG 曲线分段留缺口。

## The Problem

接入 Basalt 对话模型并统一清理面板计数文案后，现有 Web 静态前端存在三处名实不符与布局/焦点耦合问题：

1. `index.html` 将下半屏 `<legend>` 与底部当前服务按钮写为 `vLLM`、将 `#models` 的 `aria-label` 写为 `"Choose a vLLM model"`，在展示 Basalt 对话模型时界面命名与实际引擎不符。
2. `index.html` 与 `dashboard.js` 在 `#models` 内通过 `<h2 tabindex="-1">` 渲染 `MODELS / <数量>`，且 `dashboard.css` 为 `#models` 声明了双行栅格 `grid-template-rows: auto minmax(0, 1fr)`，`renderModels` 在零可见容量时将焦点回退至该 `<h2>`。若仅删除 `<h2>` 而不把 `#models` 改为单行 `minmax(0, 1fr)` 并将可编程聚焦目标迁移到 `#models` 容器自身，则桌面端 `[data-list-body="model"]` 会落入 `auto` 行导致列表高度塌缩或溢出裁剪失效，且零容量时 `heading.focus()` 会抛出空引用异常或丢失无障碍焦点落点。
3. `dashboard.js` 的 `renderDocker` 在 `visible !== entries.length`（超量截断或零可见容量）时将标题改写为 `"DOCKER / " + entries.length`，与本次统一移除 `DOCKER / <数量>` 后缀的目标冲突。

## Goals

*   **通用命名与无障碍属性准确（`AC-006`）**：桌面与窄屏视口下，下半屏面板 `<legend>` 显示 `MODELS`、底部激活服务按钮显示 `Models`（`WebUI` 仍禁用）、`#models` 侧栏具备 `aria-label="Choose a model"` 与 `tabindex="-1"`，页面不出现 `vLLM` 字样或引擎类型标识，左上角 `GPU FABRIC / <数量> DEVICES` 保持不变。
*   **模型列表满高布局、超量裁剪与精确焦点回退（`AC-006`）**：移除 `#models h2` 后，桌面左栏与窄屏（`<= 600px`）顶栏模型按钮正常排布与超量裁剪；真实空配置（`models: []`）显示一次 `No models configured`；已配置模型但可见容量缩至 `0` 时列表留白、清空 `#detail` 与全部 GPU `data-linked="true"` 高亮，`#models` 不进入常规 `Tab` 键循环，原焦点在被隐藏模型按钮上时编程回退至 `#models`、原焦点在面板外控件时保持原焦点不变，高度恢复后自动恢复首项选中、详情与 GPU 高亮。
*   **`DOCKER` 固定无后缀标题与零容量留白（`AC-006`）**：桌面与窄屏视口下，`DOCKER` 面板在全部可见、超量截断、零可见容量及空配置 4 种状态下 `<legend>` 恒为 `DOCKER`；已配置容器但零可见容量时内容区留白，仅真实 `containers: []` 显示一次 `No containers configured`。
*   **Basalt 与 vLLM 指标、KV 刷新、`STALE` 与 60 秒曲线一致呈现（`AC-002`～`AC-005`）**：`/api/live` 与整页 DOM 零凭据/路径/引擎字段；Basalt 名称映射、差分吞吐、加权延迟、无正容量 `kv_cache_percent` 刷新 `—`、正容量百分比换算（最多 3 位小数、`title` 保留精确值）、`STALE` 冻结与曲线断口/恢复新段均与 TUI 口径完全一致。

## Non-Goals

*   不改变左上角 `GPU FABRIC / <数量> DEVICES` 标题格式。
*   不在模型卡片、详情区或 DOM `data-*` 属性中增加 `engine` 字段或引擎徽标。
*   不启用底部 `WebUI` 按钮，不增加历史回看、平移缩放或写操作接口。
*   不改动 `DashboardBoot`、`LiveFeed`、`HistoryWindowClock` 及 Web 后端 `/api/live` 的传输与重连协议（见 [Web 数据通道设计](./web.md)）。

## Open Questions

*   无未决问题（Web 标题、侧栏 `aria-label`、`tabindex="-1"` 焦点回退规则及 `DOCKER` 零容量留白边界均已在[需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)与[验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/dashboard-naming-and-docs.md)中确认）。

## Critical User Journeys (CUJs)

### CUJ 1: 桌面与窄屏视口查看混合引擎模型与超量裁剪

*   **Given**: 采集服务发布包含混合 Basalt `chat` 与 vLLM 模型的 IPC v1 快照（含 3 条常规样本，以及按视口可用容量刚好 `+1` 的越界样本：窄屏 3 列顶栏为 4 条，桌面左栏按移除 `h2` 铺满后的实测自然容量 `+1` 或受控前缀高度 `+1`），内网浏览器分别以桌面 `1280×900` 与窄屏 `390×844`（100% 缩放）打开看板。
*   **When**: 页面完成加载并接收实时快照，用户点击模型卡片或按 `↑`/`↓` 切换模型、按 `t` 切换主题。
*   **Then**: 下半屏标题显示 `MODELS`，底部当前服务按钮显示 `Models`，`#models` 无 `MODELS / <数量>` 行且 `aria-label="Choose a model"`；桌面左栏模型按钮从顶部铺满可用空间并裁除不完整尾项，窄屏顶栏单行最多显示 3 列按钮；列表与详情不显示引擎名；`GPU FABRIC / <数量> DEVICES` 正常显示（对应 `P-UI-004`～`P-UI-006`、`P-BSL-006`）。

### CUJ 2: 可见模型容量缩至 0 时的详情清空与条件焦点回退

*   **Given**: 浏览器已加载非空模型配置并关联 GPU 高亮。场景 A 中用户将键盘焦点置于某可见模型按钮上；场景 B 中用户将键盘焦点置于页眉 `#theme` 按钮或底部 `Models` 服务按钮上。
*   **When**: 模型列表轨道 `[data-list-body="model"]` 可用高度缩至不足 1 行（触发 `ResizeObserver` 使可见容量变为 `0`），随后再恢复自然高度。
*   **Then**: 常规高度下按 `Tab` 键不会停留在 `#models` 容器上；容量缩至 `0` 时，两场景下模型列表均留白（不显示 `No models configured`）、右侧 `#detail` 清空且所有 GPU 行 `data-linked="false"`；场景 A 焦点自动落到 `#models`（`aria-label="Choose a model"`），场景 B 焦点保持在原面板外按钮不被抢夺；高度恢复后自动选中首个可见模型并恢复详情与 GPU 关联高亮（对应 `P-UI-007`～`P-UI-009`）。

### CUJ 3: `DOCKER` 面板在四类容量与配置状态下的固定标题呈现

*   **Given**: 浏览器在桌面 `1280×900` 与窄屏 `390×844` 下依次接收常规容器列表、超量容器列表、已配置容器但 `[data-list-body="docker"]` 高度缩至不足 1 行、以及 `containers: []` 空配置。
*   **When**: `Dashboard.renderDocker` 根据快照与容器轨道尺寸完成绘制。
*   **Then**: 四种状态下 `#docker legend` 始终固定显示 `DOCKER`（无 `/ <数量>` 后缀）；零可见容量且已配置容器时轨道留白，仅 `containers: []` 时显示一次 `No containers configured`（对应 `P-UI-010`、`P-UI-011`）。

## Technical Plan (Architecture)

<a id="对象与时序"></a>

### 类与对象简介

| 图中名称 | 简介 |
| --- | --- |
| `Document`（对象别名 `Doc`） | 浏览器单标签页 DOM 文档对象，持有静态 HTML 骨架（含 `#docker`、`#vllm`、`#models`、`#detail`）并派发键盘、尺寸与可见性事件。 |
| `DashboardBoot`（对象别名 `Boot`） | 内联于 `index.html` 的启动守护类，监督同版 CSS 与 JS 在 8 秒内就绪并在失败时执行指数退避整页刷新。 |
| `Dashboard`（对象别名 `View`） | 页面视图控制器类，持有最新完整快照、主题与可见模型选择，负责像素容量测量、DOM 原子更新、焦点回退与断连退避重连。 |
| `HistoryWindowClock` | 近 60 秒曲线步进时钟类，基于宿主发布单调秒与本地接收时刻投影不回退的每秒窗口右缘。 |
| `LiveFeed`（对象别名 `Feed`） | 同源 `/api/live` 流读取器类，校验 `X-Joi-Sent-At` 新鲜度并逐行解码交付协议 v1 `SnapshotEnvelope`。 |
| `WebApplication`（对象别名 `Web`） | 同机 Web 容器只读 ASGI 服务角色，提供同版静态资源与共享宿主订阅的 `/api/live` NDJSON 数据流。 |

### 简化类图

```mermaid
classDiagram
    class Document
    class DashboardBoot {
        +start()
    }
    class Dashboard {
        +start()
        +install(frame, at, utc)
        +render(focusSelected)
        +renderGpus()
        +renderDocker(containers)
        +renderModels(models, focused, focusSelected)
        +renderDetail(model)
        +end()
    }
    class HistoryWindowClock {
        +publish(publishedAt, receivedAtMs)
        +rightEdge(nowMs) float
    }
    class LiveFeed {
        +start(accept, fail, waiting)
        +setVisible(visible) bool
        +close()
    }
    class WebApplication

    DashboardBoot --> Document
    DashboardBoot ..> Dashboard
    Dashboard --> Document
    Dashboard *-- LiveFeed
    Dashboard *-- HistoryWindowClock
    LiveFeed ..> WebApplication
```

### 关键交互时序图

```mermaid
sequenceDiagram
    participant Doc as Document
    participant Boot as DashboardBoot
    participant View as Dashboard
    participant Feed as LiveFeed
    participant Web as WebApplication

    Doc->>Boot: 解析 HTML 骨架（legend="MODELS"，#models aria-label="Choose a model" tabindex="-1"）
    Boot->>View: DOM、dashboard.js 与屏幕 CSS 就绪后启动一次
    View->>Feed: start(accept, fail, waiting)
    Feed->>Web: GET /api/live
    loop 实时快照或心跳帧
        Web-->>Feed: NDJSON 行（protocol_version=1 脱敏快照）
        Feed-->>View: install(frame, receivedAtMs, utcMs)
        View->>Doc: 由 renderDocker 与 renderModels 原子更新固定 DOCKER 标题及无 h2 模型列表
        View->>Doc: 由 renderGpus 与 renderDetail 同步 GPU 高亮、详情指标及 60s SVG 曲线
    end
    opt ResizeObserver 触发可见模型缩至 0
        Doc->>View: render(false)
        View->>Doc: 清空可见按钮、#detail 与 GPU data-linked
        alt 原 activeElement 为 [data-model-id] 按钮
            View->>Doc: #models.focus({preventScroll: true})
        else 原焦点位于面板外控件
            Note over View,Doc: 保持外部控件原焦点不变
        end
    end
```

### 1. 页面生命周期、新鲜度与退避重连（保留现状）

保留 `DashboardBoot`、`LiveFeed` 与 `Dashboard` 的既有流式连接契约不变：

- 首屏初始显示 `Loading dashboard…`，同版 DOM、脚本及 `media="all"` 样式表在 8 秒内就绪后切换为 `Connecting to collector…` 并启动 `Dashboard`；资源失败或超时显示 `#asset-error` 并按 `2s..30s`（`±20%` 抖动）指数退避自动刷新。
- `LiveFeed` 读取 `/api/live`，要求 HTTP `200`、`Content-Type: application/x-ndjson` 及合法非负 `X-Joi-Sent-At` 宿主单调秒；按 `F = max(published_at, F + 0.999 × Δ)` 检验每帧年龄，年龄 `> 5s` 时丢弃旧帧并在已渲染画面顶部居中叠加 `Waiting for a fresh snapshot…`；前台 `12s`（后台切回 `2s` 追赶期）无严格前进的新鲜帧或流断开时，保留末帧静态画面、暂停 1 秒图表推进、叠加顶部重连警告条（含倒计时与 `Retry` 按钮）并按 `2s → 4s → 8s → 16s → 30s` 自动重连。重连收到新 `instance_id`（如管理员轮换密钥重启采集服务，`P-CFG-018`）时自动清空 `this.histories` 并重建 `HistoryWindowClock`。

### 2. 响应式布局、通用命名与 DOM 结构（`REQ-001` 更新下半屏与侧栏栅格）

画布维持 `1280×900` 桌面（`height: max(100svh, 73em)`，`padding: 16px`）、`<= 850px` 中屏（左模型栏 `166px`、`padding: 12px`）与 `<= 600px` 窄屏（如 `390×844`，`height: max(100svh, 126em)`，`padding: 10px`，硬件单列、模型按钮位于顶部单行三等列）的三档响应式结构，保留 Twilight（默认）、Hologram、Nebula、Amethyst 四套主题配色。

`src/joi_observer/web/static/index.html` 与 `dashboard.css` 的下半屏 DOM 及样式契约调整如下：

| 位置 | 既有实现 | `REQ-001` 目标契约 |
| --- | --- | --- |
| 下半屏 `<fieldset id="vllm">` 标题 | `<legend>vLLM</legend>` | 保留元素 `id="vllm"`（维持内部选择器稳定），将标题改为 `<legend>MODELS</legend>` |
| 模型选择侧栏 `<aside id="models">` | `aria-label="Choose a vLLM model"`，内含 `<h2 tabindex="-1">Models</h2>` 与 `<div data-list-body="model"></div>` | 改为 `<aside id="models" aria-label="Choose a model" tabindex="-1"><div data-list-body="model"></div></aside>`，**彻底移除内部 `<h2>` 元素** |
| `#models` CSS 布局 | `display: grid; grid-template-rows: auto minmax(0, 1fr);` 及 `#models h2` 样式 | 删除 `#models h2` 规则；桌面端 `#models` 改为单行 `display: grid; grid-template-rows: minmax(0, 1fr);`（使唯一子项 `[data-list-body="model"]` 占满 `#models` 全部高度 `H`），并补充 `#models:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }`；`<= 600px` 窄屏保持 `border: none; padding: 0` 与三等列 `[data-list-body="model"]` |
| 底部 `<nav aria-label="Services">` | `<button type="button" aria-current="page">vLLM</button>` + 禁用 `WebUI` | 激活按钮改为 `<button type="button" aria-current="page">Models</button>`；`WebUI` 保持 `disabled title="Planned"`；末行 `<footer>` 保持 `↑↓ Select model` 与 `t Theme` |
| 左上角 `#gpu legend` | `GPU FABRIC / <count> DEVICES` | **保持不变** |

### 3. 容量裁剪、`DOCKER` 无后缀标题与零容量焦点回退（`REQ-001` 拟议变更）

GPU、Docker、模型三个列表轨道 `[data-list-body="gpu|docker|model"]` 继续无内边距、无边框，在布局后以 `getBoundingClientRect().bottom` 实测完整容纳的最大有序前缀，将越界尾项从 DOM 中移除（隐藏项不进入鼠标点击、`Tab` 或 `↑↓` 导航顺序）。

#### 1. `DOCKER` 面板标题与空态/零容量区分（`renderDocker`）

- `this.byId("docker").querySelector("legend").textContent` **始终固定为 `"DOCKER"`**，移除原 `visible === entries.length ? "DOCKER" : "DOCKER / " + entries.length` 的数量后缀分支。
- 内容区区分两种零可见行场景：
  - **真实空配置（`containers.length === 0`）**：在 `[data-list-body="docker"]` 内渲染单条 `<span class="dim">No containers configured</span>`。
  - **已配置容器但可见容量为 `0`（`containers.length > 0` 且 `visible === 0`）**：`fitRows` 裁除全部放不下的 `.docker-row`，因 `entries.length > 0`，**不追加** `No containers configured`，内容区保持留白。

#### 2. 模型侧栏容量、空态与条件焦点回退（`renderModels`）

- 桌面视口下候选集合为全部 `metadata.models`（按钮高 `h`、行距 `g = 5px` 时容量 `floor((H + g) / (h + g))`）；窄屏（`matchMedia("(max-width: 600px)").matches`）候选集合先取 `models.slice(0, 3)`，再经 `trimRows(track, entries)` 校验该单行在当前轨道高度内是否完整可见（高度不足单行时 `count === 0`）。
- 选中项维护：`this.visibleModels = candidates.slice(0, count).map(m => m.id)`；若当前 `this.selected` 仍在 `this.visibleModels` 内则保留，否则回退为 `this.visibleModels[0] ?? null`。
- 空态与零容量区分：
  - **真实空配置（`models.length === 0`）**：在 `[data-list-body="model"]` 内追加单条 `<span class="dim">No models configured</span>`，`this.selected = null`。
  - **已配置模型但可见容量缩至 `0`（`models.length > 0` 且 `count === 0`）**：`[data-list-body="model"]` 保持**留白**（不显示 `No models configured`），`this.selected = null`；随后 `renderGpus()` 因 `this.gpus.byModel.get(null)` 为空将全部 GPU 行设为 `data-linked="false"`，`renderDetail(undefined)` 清空右侧 `#detail`（不残留旧指标或 SVG 曲线）。当容器高度恢复使 `count > 0` 时，`this.selected` 自动设为 `this.visibleModels[0]`，同步恢复右侧详情与 GPU 关联高亮。
- **精确无障碍焦点回退规则**：
  - `render(focusSelected = false)` 在重排 DOM 前记录 `const focused = this.page.activeElement?.dataset.modelId;`（仅当原焦点位于某个带 `data-model-id` 的模型按钮上时，`focused` 为字符串 ID；若原焦点位于 `#theme`、底部 `Models` 按钮或 `body` 等面板外元素上，`focused` 为 `undefined`）。
  - `<aside id="models" aria-label="Choose a model" tabindex="-1">` 携带 `tabindex="-1"`：浏览器常规 `Tab` / `Shift+Tab` 顺序遍历**绝不停留**在该容器上，仅允许脚本编程调用 `.focus()`。
  - 在 `renderModels` 末尾：仅当 `focused !== undefined || focusSelected` 为真时执行焦点迁移——目标 ID 取 `const target = !focusSelected && this.visibleModels.includes(focused) ? focused : this.selected;`，在当前可见按钮 `entries.slice(0, count)` 中查找 `node.dataset.modelId === target` 的按钮；找到则聚焦该按钮，找不到（即 `count === 0` 可见模型缩至 `0`）则调用 `this.byId("models").focus({preventScroll: true})` 将焦点平稳回退至侧栏容器；当 `focused === undefined && !focusSelected` 时不调用任何 `.focus()`，绝不抢夺面板外控件焦点。

<a id="指标映射"></a>

### 4. 指标映射与 Basalt 展示契约（保留现状并核对多引擎一致性）

由上游 IPC（`ipc/protocol.py`）与 Web 数据通道强制保证 `protocol_version === 1` 白名单投影（使 `/api/live` 下发的 `metadata.models[]` 仅含 `id`、`type`、`name`、`served_model_name`、`gpu_ids`、`explicit_port`、`effective_port` 共 7 项字段，不含 `engine`、`api_key` 或 `api_key_file`），前端 `readPublication` 继续校验信封版本与上述消费字段的存在性及类型结构。所有模型统一从 `snapshot.objects` 查找 `vllm/<model.id>`：

- **名称与路由**：列表卡片 `.model-name`（及 `title`）展示 `model.name`，次行展示大写 `model.type`（`CHAT`/`EMBEDDING`/`RERANKER`）与可选 ` / :<explicit_port>`，末行展示 `{running} running` 与 `{waiting} waiting`；右侧详情 `<h2>`（及 `title`）展示服务端已回退的 `model.served_model_name`，路由展示 `:<effective_port>`。列表与详情均不展示引擎类型标识。
- **状态与数值格式**：`source.stale === true` 显示告警色 `STALE`；否则未采样或缺 `running`/`waiting` 显示 `—`；否则 `waiting > 0` 显示告警色 `QUEUED`（且右侧 `WAITING` 数字加 `.warn`），`waiting == 0` 显示 `READY`。四个 `[data-metric-slot]` 对 `chat`（含 `vllm` 与 `basalt`）依次绑定 `decode_rate`（`tok/s`）、`prefill_rate`（`tok/s`）、`ttft_seconds`（`s`）、`kv_cache_percent`（`%`），小数按 `halfExpand` 最多保留 3 位去尾零（`title` 属性保留精确十进制/浮点字符串），`value === null` 时添加 `.missing` 类（普通字重 `400`）显示 `—`，`applicable === false`（仅 `embedding`/`reranker` 的不适用槽位）显示 `N/A`。
- **Basalt 特定状态在前端的表现**：
  - Basalt 就绪态健康无正容量时，服务端下发 `stale: false` 且 `kv_cache_percent.value: null, applicable: true`，前端 `[data-metric="kv_cache_percent"]` 立即由旧百分比刷新为普通字重 `—`（非 `N/A`），模型状态保持 `READY`/`QUEUED`；
  - Basalt 就绪态正容量时，例如 `1 / 3 * 100` 下发有限浮点数，前端文本显示 `33.333`、`title` 保留精确浮点字符串；
  - Basalt 进入未就绪或采集故障 `STALE` 时，卡片与详情显示 `STALE`，`running`、`waiting`、`total`、`decode_rate`、`prefill_rate`、`kv_cache_percent` 保持冻结旧值，`ttft_seconds` 与 `.queue-caption`（`Avg queue <val> s`）在旧区间满 60 秒过期后自然变为 `—` 与 `Avg queue —`（不残留 `s` 后缀）。

<a id="近-60-秒曲线"></a>

### 5. 近 60 秒平滑曲线（保留现状）

`HistoryWindowClock` 与 `drawHistory` 保持既有算法：以单调不减步进右缘 `R` 绘制闭区间 `[R - 60, R]`，Chat 模型绘制 `decode_rate`（`tok/s`），Embedding/Reranker 绘制 `rate`（`seq/s`）。连续有效观测点通过 `historyWithBoundary` 保留左边界最多 2 个锚点后由 `historyCurve` 生成平滑三次贝塞尔路径（`<path data-curve>` 与单主色垂直渐隐 `<path data-area>`），孤立有效单点绘制 `<circle data-point r="3">`，有效零值绘于零基线。当 Basalt 模型处于未就绪 `STALE`、采集故障 `STALE` 或刚恢复首轮（当轮 `decode_rate` 为 `null`）时，自动结束前一段留下断口，恢复第 2 轮绘出缺口后首个孤点 `<circle data-point>`，第 3 轮起连成新曲线段；而健康无 KV 容量刷新 `KV CACHE / %` 为 `—` 时 `decode_rate` 持续有效，曲线保持单一连续段不断开。

## Alternatives Considered

### Alternative A: 在 `#models` 内保留视觉隐藏（`.sr-only`）的 `<h2 tabindex="-1">` 作为零容量焦点回退目标

*   **Pros**: `renderModels` 中的 `heading.focus()` 选择器无需改为 `#models`。
*   **Cons**: 在 DOM 中残留无可见语义的冗余标题节点，容易被 `innerText` 检查或屏幕阅读器重复朗读，且仍需小心处理 CSS Grid 行轨道占用。
*   **Reason for Rejection**: 作者拒绝：直接移除 `<h2>`，将 `aria-label="Choose a model"` 与 `tabindex="-1"` 置于语义明确的 `<aside id="models">` 侧栏容器上，使 DOM 结构干净且直接匹配 `AC-006` 要求。

### Alternative B: 给 `<aside id="models">` 设置 `tabindex="0"` 使其可直接聚焦

*   **Pros**: 无需区分编程聚焦与常规键盘聚焦。
*   **Cons**: 会把外层侧栏容器插入常规 `Tab` 键焦点序列，用户在页眉主题按钮与首个模型按钮之间按 `Tab` 时会多出一次无交互动作的容器停顿，损害常规键盘导航体验。
*   **Reason for Rejection**: 作者拒绝：采用 `tabindex="-1"`，仅在可见模型缩至 `0` 且原焦点位于被隐藏模型按钮上时编程聚焦该容器，不插入常规 `Tab` 序列。

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Accessibility（键盘无障碍与不抢焦点）**：所有动态文本继续通过 DOM 文本节点写入（杜绝 XSS）；`#models` 具备 `aria-label="Choose a model"` 与 `tabindex="-1"`，焦点回退严格限制在原焦点属于被隐藏 `[data-model-id]` 按钮的场景，绝不干扰页面其他控件操作。
*   **Security & Privacy（前端零敏感信息）**：静态资源与 `/api/live` JSON 流不包含任何 `api_key`、`api_key_file` 或 `engine` 字段。
*   **Layout Stability（跨视口像素容量稳定）**：在 `1280×900` 桌面与 `390×844` 窄屏（100% 缩放）下，移除 `#models h2` 后模型列表不溢出面板、不遮挡右侧或下方 `#detail`，零容量与真实空配置严格区分。

### Additional Resources

*   [整体设计](./architecture.md)
*   [Web 数据通道设计](./web.md)
*   [Web 容器部署设计](./web-deployment.md)
*   [本机快照协议](./ipc.md)
*   [多引擎模型采集与呈现设计](./vllm.md)
*   [模型导航与服务入口设计](./navigation.md)
*   [dev1-basalt 需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)
*   [看板通用命名与文档验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/dashboard-naming-and-docs.md)
*   [存量代码基线摘录](../dev-workflow/dev1-basalt/REQ-001/archive/R3/codebase-baseline.md)

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `src/joi_observer/web/static/index.html` ([Modify])

*   **Type / Scope**: Web 看板静态 HTML 骨架
*   **Proposed Changes**:
    *   将 `<fieldset id="vllm">` 内的 `<legend>vLLM</legend>` 改为 `<legend>MODELS</legend>`。
    *   将 `<aside id="models" aria-label="Choose a vLLM model"><h2 tabindex="-1">Models</h2><div data-list-body="model"></div></aside>` 改为 `<aside id="models" aria-label="Choose a model" tabindex="-1"><div data-list-body="model"></div></aside>`。
    *   将 `<nav aria-label="Services">` 中当前激活按钮 `<button type="button" aria-current="page">vLLM</button>` 改为 `<button type="button" aria-current="page">Models</button>`。

#### 2. `src/joi_observer/web/static/dashboard.css` ([Modify])

*   **Type / Scope**: Web 看板响应式样式表
*   **Proposed Changes**:
    *   将桌面端 `#models` 的 `grid-template-rows: auto minmax(0, 1fr);` 更新为 `grid-template-rows: minmax(0, 1fr);`，移除已废弃的 `#models h2` 规则，并补充 `#models:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }`。
    *   保留 `@media (max-width: 850px)` 与 `@media (max-width: 600px)` 下 `.model-layout`、`#models`、`[data-list-body="model"]` 与 `.model-button` 的三列顶栏排布规则不变。

#### 3. `src/joi_observer/web/static/dashboard.js` ([Modify])

*   **Type / Scope**: Web 看板前端视图与交互脚本
*   **Proposed Changes**:
    *   在 `Dashboard.renderDocker(containers)` 中：将 `legend.textContent = visible === entries.length ? "DOCKER" : "DOCKER / " + entries.length;` 改为固定 `legend.textContent = "DOCKER";`，保留 `if (!entries.length) track.append(element("span", "dim", "No containers configured"));` 不变。
    *   在 `Dashboard.renderModels(models, focused, focusSelected)` 中：移除 `heading`（`#models h2`）查询与 `"MODELS / " + models.length` 文本写入；获取 `const rail = this.byId("models");`；在 `if (focused !== undefined || focusSelected)` 分支中按 `entries.slice(0, count)` 查找 `target` 对应可见按钮，无匹配可见按钮（`count === 0`）时调用 `rail.focus({preventScroll: true})`。

#### 4. `tests/test_web_dashboard.py`、`tests/browser/dashboard_state_checks.js`、`tests/browser/observe_dashboard.js`、`tests/browser/dashboard_browser.py` ([Modify])

*   **Type / Scope**: Web 静态骨架与真实离线 Chromium 浏览器测试
*   **Proposed Changes**:
    *   在 `test_web_dashboard.py` 中补充核对 `index.html` 的 `MODELS` 面板标题、`Models` 服务按钮、`aria-label="Choose a model"`、`tabindex="-1"` 及不含 `vLLM` 面板文案与 `#models h2`。
    *   在 `dashboard_state_checks.js`（及关联浏览器检查脚本）中将原零容量断言（原检查 `#docker` 包含配置总数后缀、原检查 `activeElement === page.get("#models h2")`）迁移为 `REQ-001` 新契约：核对 `#docker legend` 在常规、超量截断、零容量与空配置下恒为 `"DOCKER"` 且已配置容器零容量时内容区留白不显空态文案；核对 `#models` 常规 `Tab` 键不可聚焦、可见模型缩至 `0` 时清空 `#detail` 与全部 GPU `data-linked`、原焦点在被隐藏按钮上时回退至 `#models`（`aria-label="Choose a model"`）、原焦点在外部按钮（如 `#theme`）时不抢夺焦点；补充验证桌面 `1280×900` 与窄屏 `390×844` 下 Basalt 指标与 KV 刷新/曲线行为。

### Verification Plan

在本地 Ubuntu 或本机 WSL Ubuntu 离线环境下（结合真实离线 Chromium 100% 缩放 `1280×900` 与 `390×844`）验证以下 R2 验证路径与关键契约点：

*   **Web 通用命名、无引擎标识与 `GPU FABRIC` 保持**：覆盖 `P-UI-004`、`P-UI-005`、`P-CFG-017`——在桌面与窄屏视口核对 `<legend>` 为 `MODELS`、底部激活服务按钮为 `Models`、`#models` 的 `aria-label="Choose a model"` 且无 `MODELS / <数量>` 行、卡片与详情无引擎标识、`GPU FABRIC / <数量> DEVICES` 保持不变，且 `/api/live` 与整页 DOM 零密钥/路径泄漏。
*   **桌面/窄屏布局、空态与零可见容量焦点回退**：覆盖 `P-UI-006`～`P-UI-009`——核对桌面左栏铺满裁剪、窄屏顶栏三列裁剪、空配置 `No models configured`、`#models` 不入常规 `Tab` 序、零可见容量清空 `#detail` 与 GPU `data-linked`、被隐藏按钮焦点回退 `#models`、面板外控件焦点不被抢夺及高度恢复自动重选。
*   **`DOCKER` 面板固定无后缀标题与零容量留白**：覆盖 `P-UI-010`、`P-UI-011`——在桌面与窄屏视口核对常规、超量截断、零可见容量（已配容器留白不显空态）与空配置（显示 `No containers configured`）4 种状态下标题恒为 `DOCKER`。
*   **Web 端 Basalt 指标、KV 刷新、`STALE` 与平滑曲线一致性**：覆盖 `P-BSL-006`、`P-BSL-011`、`P-BSL-013`、`P-BSL-016`、`P-ERR-004`、`P-ERR-011`、`P-ERR-015`——核对与 TUI 完全一致的指标值、健康无容量 `KV CACHE / %` 刷新 `—` 且曲线不断开、正容量百分比换算与 `title` 精确值、`STALE` 冻结与 60 秒延迟过期及恢复新曲线段。

--------------------------------------------------------------------------------

*Drafted with EGM*
