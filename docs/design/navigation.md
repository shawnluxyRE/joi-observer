# 模型导航与服务入口设计

*   **Author:** shawnluxyRE
*   **Status:** Draft
*   **Date:** 2026-12-30

--------------------------------------------------------------------------------

## Overview

本模块（`src/joi_observer/tui/navigation.py`、`src/joi_observer/tui/services.py`，配合 `src/joi_observer/tui/app.py` 与 `src/joi_observer/tui/layout.py` 接线）维护宿主机每个 TUI 客户端会话独立的模型选择状态、主题切换状态、下半屏服务面板标题、底部服务入口行及页脚键位文案。导航控制器纯内存运行，不执行 I/O，不接触采集器、监控配置或 `MonitorState` 写接口（参看[整体设计](./architecture.md)）。

- **现状基线（保留有效契约）**：已实现 `SessionViewActions` 对 `DisplayMetadata.models`（及测试兼容 `ModelConfig`）的有界不循环 `up`/`down` 模型切换、`t` 双主题（`hologram`/`moonlight`）切换、其余按键无动作保护、`ObserverApp` 每帧单次读取 `ViewSelection` 同步驱动模型详情与 GPU 关联高亮、以及通过单一静态描述 `ServicePresentation` 统一驱动下半屏边框标题、底部 `service_switch` 当前项与 `footer_text` 页脚。
- **拟议变更（`dev1-basalt / REQ-001`）**：将 `src/joi_observer/tui/services.py` 中当前服务静态呈现常量 `VLLM_SERVICE` 的 `title` 由 `"vLLM"` 更新为通用命名 `"Models"`（保留常量符号名与内部 `service_id = "vllm"`、`navigation_label = "Select model"` 不变），使 TUI 下半屏面板顶部边框标题与底部服务入口当前激活项同步更新为 `Models`（底部呈现 `Models  /  WebUI (disabled)`，页脚保持 `↑↓ Select model    t Theme    q Quit`），并同步更新 `README.md` 中的模型导航与服务入口说明。

## The Problem

宿主机现已同时部署 Basalt 对话模型与 vLLM 向量/重排模型，模型列表与详情统一承载多引擎推理服务。既有 `tui/services.py` 将 `VLLM_SERVICE.title` 硬编码为 `"vLLM"`，导致 `compose_frame` 在监控 Basalt 模型时仍将下半屏面板顶部边框标题绘制为 ` vLLM `、将底部 `service_switch` 行绘制为 `vLLM  /  WebUI (disabled)`，`README.md` 亦将底部入口描述为 `vLLM`，产生界面命名与实际多引擎监控对象不一致的问题。

由于 `compose_frame` 已通过单一数据源 `services.VLLM_SERVICE` 同时渲染 `Region("service")` 边框标题与 `Region("service_switch")` 当前服务标签，只需在 `tui/services.py` 将 `VLLM_SERVICE.title` 更新为 `"Models"` 并同步文档与测试断言，即可在不改动任何区域坐标、按键语义、会话隔离或内部 `ObjectKey("vllm", ...)` 协议标识的前提下完成通用化命名。

## Goals

*   **TUI 面板标题与底部服务入口通用命名（`AC-006`）**：TUI 下半屏 `Region("service")` 顶部边框标题显示 ` Models `（`secondary` 角色），底部 `Region("service_switch")` 行显示 `Models  /  WebUI (disabled)`（`Models` 为 `primary`，`"  /  WebUI (disabled)"` 为 `muted`），整个 TUI 画面不再出现 `vLLM` 字样。
*   **键位、页脚与会话导航零回归（`AC-006`）**：页脚精确保持 `↑↓ Select model    t Theme    q Quit`（`primary`）；`up`/`down`、`t`、`q` 及 `left`/`right`/`enter`/`p`/`tab` 无动作语义、空模型/单模型/溢出窗口选择、多客户端会话隔离与采样隔离全部保持不变；上半屏 `Docker` 面板既有无后缀标题保持 `Docker` 不变。
*   **内部标识兼容与文档同步（`AC-006`）**：保留 `VLLM_SERVICE` 导出名与 `service_id="vllm"` 内部稳定标识，不引入伪造的服务切换状态机；同步更新 `README.md`“模型导航与键位”章节表述。

## Non-Goals

*   不启用底部 `WebUI (disabled)` 入口，不新增 `left`/`right` 或 `Tab` 服务切换逻辑与焦点状态机。
*   不在 TUI 服务标题、服务入口或模型条目中展示底层引擎名称（`vllm` 或 `basalt`）。
*   不更改内部 `ServicePresentation.service_id`（保持 `"vllm"`）、`ObjectKey("vllm", model.id)` 或 `error.log` 中的 `collector: "vllm"`。

## Open Questions

*   无未决问题（TUI 通用命名文案、禁用入口保留及页脚键位契约均已在[需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)与[验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/dashboard-naming-and-docs.md)中确认）。

## Critical User Journeys (CUJs)

### CUJ 1: 混合引擎配置下查看 TUI 模型面板标题、底部服务入口与切换模型

*   **Given**: 宿主机采集服务运行混合 Basalt `chat` 与 vLLM `embedding`/`reranker` 三模型配置（或 `models: []` 空配置），终端用户在交互终端启动 `joi-observer`。
*   **When**: 用户在 Hologram 与 Moonlight 双主题间按 `t` 切换、按 `↑`/`↓` 选择不同模型，并尝试按 `←`/`→`/`Enter`/`p`/`Tab`。
*   **Then**: 下半屏面板顶部边框标题始终显示 `Models`，底部切换行始终显示 `Models  /  WebUI (disabled)`，页脚显示 `↑↓ Select model    t Theme    q Quit`，画面无 `vLLM` 字样且不暴露引擎标识；上半屏 `Docker` 标题仍为 `Docker`；无动作键不改变选择或触发采样（对应 `P-UI-001`、`P-UI-003`、`P-BSL-018`）。

## Technical Plan (Architecture)

### 类与对象简介

| 图中名称 | 简介 |
| --- | --- |
| `ViewActions` | 会话操作协议接口，向 `ObserverApp` 提供当前 `ViewSelection` 只读查询与归一化按键分派入口。 |
| `SessionViewActions`（对象别名 `Actions`） | 本地模型导航控制器实现类，仅在当前客户端进程内存中维护有序模型选择与主题标识。 |
| `ModelDisplay` | 服务端投影的脱敏模型展示元数据类，提供稳定 `id`、展示 `name`、已回退 `served_model_name` 与 `gpu_ids`。 |
| `ViewSelection` | 不可变会话选择值类，封装同一帧共享的 `model_id` 与 `theme`。 |
| `ServicePresentation` | 不可变服务静态呈现描述类，统一持有 `service_id`、面板及服务栏共用的 `title` 与页脚 `navigation_label`。 |
| `ObserverApp`（对象别名 `App`） | TUI 会话主循环类，负责读取终端按键、更新本地 `ViewActions` 并按 60 FPS 节拍驱动整帧渲染。 |
| `TerminalPort`（对象别名 `Terminal`） | 终端抽象协议接口，封装进入备用屏、异步读键、整帧绘制与终端恢复。 |
| `compose_frame`（函数角色别名 `Layout`） | 整页纯布局函数，读取 `services.VLLM_SERVICE` 绘制 `Models` 边框标题、底部服务入口行与页脚，并委托硬件与模型子视图。 |

### 简化类图

```mermaid
classDiagram
    class ViewActions {
        <<interface>>
        +selection() ViewSelection
        +on_key(key)
    }
    class SessionViewActions {
        +selection() ViewSelection
        +on_key(key)
    }
    class ModelDisplay {
        +id: str
        +name: str
        +served_model_name: str
        +gpu_ids: tuple
    }
    class ViewSelection {
        +model_id: str [0..1]
        +theme: str
    }
    class ServicePresentation {
        +service_id: str
        +title: str
        +navigation_label: str
    }
    class ObserverApp {
        +run()
    }

    SessionViewActions ..|> ViewActions
    SessionViewActions --> ModelDisplay
    SessionViewActions --> ViewSelection
    ObserverApp --> ViewActions
```

### 关键交互时序图

```mermaid
sequenceDiagram
    participant Terminal as TerminalPort
    participant App as ObserverApp
    participant Actions as SessionViewActions
    participant Layout as compose_frame

    App->>Terminal: read_key(timeout)
    Terminal-->>App: up / down / t（或其他按键）
    App->>Actions: on_key(key)
    Actions->>Actions: 按配置顺序更新不可变 ViewSelection（无动作键忽略）
    App->>Actions: selection()
    Actions-->>App: ViewSelection(model_id, theme)
    App->>Layout: compose_frame(snapshot, metadata, size, host, now, view=selection)
    Note over Layout: 读取 VLLM_SERVICE(title="Models") 绘制面板标题、Models / WebUI (disabled) 与页脚
    Layout-->>App: Frame
    App->>Terminal: render(frame)
```

### 1. 选择、键盘与默认接线契约（保留现状）

`SessionViewActions` 与 `ObserverApp` 的全部既有会话导航契约保持不变：

- **初始化与兼容输入**：非空模型元组初始选中第 `0` 项 `models[0].id`，空元组初始 `model_id=None`；初始主题取 `theme.DEFAULT_THEME`（`"hologram"`）。生产路径由 `ObserverApp.__init__` 在 `actions is None` 时传入 `metadata.models` 构造（显式注入的 `actions` 即使布尔求值为 `False` 亦原样保留并调用）。
- **归一化按键表**：
  - `"up"` / `"down"`：按配置顺序前移或后移一项，在首项/末项处停留不循环，保持当前 `theme`；空列表或单模型时安全无副作用。
  - `"t"`：在 `"hologram"` 与 `"moonlight"` 之间切换，保持当前 `model_id`；在空列表、小窗口（`too_small=True`）及对象 `STALE` 时均有效。
  - `"left"`、`"right"`、`"enter"`、`"p"`、`"tab"` 及其他未声明键：控制器无动作，不切换服务、不暂停、不重排模型或触发任何采集请求。
  - `"q"` 与 `"interrupt"`：由 `ObserverApp` 处理本客户端会话退出与终端恢复，不停止宿主机采集服务；直接传入 `SessionViewActions.on_key` 时无动作。
- **跨帧与多客户端稳定性**：模型未采样、`STALE`、恢复或因终端高度缩小滚出可见窗口时，`SessionViewActions` 不自动篡改已选 `model_id`，可见连续窗口由纯函数 `vllm_cells` 按 `max(0, selected - capacity + 1)` 无状态计算（见[多引擎模型呈现设计](./vllm.md#vllm-layout)）。各 TUI 进程各自持有内存控制器，互不干扰且不向服务端上行发送任何字节。

<a id="服务入口与键位呈现"></a>

### 2. 服务入口与键位呈现（`REQ-001` 更新 `title` 为 `"Models"`）

服务窗口、服务切换行与页脚的区域划分继续遵循[应用外壳设计](./application-shell.md#可验证的字符容量)：`Region("service")` 位于 `row = upper_rows`、`height = lower_rows - 2`；`Region("service_switch")` 位于 `row = H - 2`、`height = 1`；`Region("footer")` 位于 `row = H - 1`、`height = 1`。

`src/joi_observer/tui/services.py` 维持冻结数据类 `ServicePresentation(service_id: str, title: str, navigation_label: str)` 与纯函数 `footer_text(service: ServicePresentation) -> str`，将当前启用服务的静态常量更新为：

```python
VLLM_SERVICE = ServicePresentation("vllm", "Models", "Select model")
```

- **单一描述三处绑定（`compose_frame` 既有接线保持不变）**：
  1. **下半屏面板顶部边框标题**：`compose_frame` 读取 `current_service = services.VLLM_SERVICE`，调用 `border(by_region["service"], current_service.title, "secondary")`，在 `service.row`、`service.column + 2` 处以 `secondary` 角色绘制 `" Models "`（与上半屏 `" Host Resources "`、`" Storage "`、`" Docker "` 角色及内缩完全一致，无数量后缀）。
  2. **底部服务入口行（`service_switch`）**：在 `switch.row` 第 `2` 列以 `primary` 角色绘制 `current_service.title`（`"Models"`，占列 `[2, 8)`），紧随第 `2 + display_width(current_service.title)`（即第 `8` 列）以 `muted` 角色绘制 `"  /  WebUI (disabled)"`，整行可见文本精确为 `Models  /  WebUI (disabled)`。
  3. **底部键位页脚（`footer`）**：调用 `services.footer_text(current_service)` 组合 `"↑↓ {service.navigation_label}    t Theme    q Quit"`，在 `footer.row` 第 `0` 列以 `primary` 角色绘制 `↑↓ Select model    t Theme    q Quit`（四空格分隔固定不变）。
- **空模型与测试注入保持**：当 `config.models` 为空时，下半屏标题与底部服务入口仍使用 `VLLM_SERVICE` 显示 `Models` 与 `Models  /  WebUI (disabled)`；`tests/test_service_footer.py` 通过 `monkeypatch.setattr("joi_observer.tui.services.VLLM_SERVICE", ...)` 替换自定义 `title` 与 `navigation_label` 验证动态绑定的机制完全保留。
- **`README.md` 同步**：将 `README.md` 末尾“模型导航与键位”章节中原 `底部显示 vLLM 和 WebUI (disabled)` 更新为通用 `Models` 面板标题与底部 `Models` / `WebUI (disabled)` 服务入口表述，保持键位说明与无动作键说明不变。

## Alternatives Considered

### Alternative A: 将常量 `VLLM_SERVICE` 重命名为 `MODELS_SERVICE` 并删除原符号，同时将 `service_id` 改为 `"models"`

*   **Pros**: 代码内部标识符与界面展示词 `"Models"` 字面一致。
*   **Cons**: `VLLM_SERVICE` 属于既有导航/页脚契约测试（`tests/test_service_footer.py`）直接导入并 `monkeypatch` 的公开符号，删除原名会造成非必要的测试接口破坏；同时内部快照与日志命名空间按《共同约束》统一保留 `"vllm"`。
*   **Reason for Rejection**: 作者拒绝：保留 `VLLM_SERVICE` 符号与内部 `service_id = "vllm"`，仅将用户可见展示字段 `title` 更新为 `"Models"`，最小化改动面并保持测试桩与内部命名空间一致。

### Alternative B: 仅修改下半屏边框标题为 `Models`，保留底部服务入口为 `vLLM  /  WebUI (disabled)`

*   **Pros**: 仅改动面板边框文案。
*   **Cons**: 底部当前激活服务项在监控 Basalt 对话模型时仍显示 `vLLM`，不仅名实不符，还会打破 `compose_frame` 以同一 `ServicePresentation.title` 驱动当前服务面板标题与服务切换项的单一真值契约。
*   **Reason for Rejection**: 作者拒绝：遵循 `REQ-001` 与 `AC-006`，通过 `VLLM_SERVICE.title = "Models"` 一次性同步面板标题与底部服务入口。

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Zero I/O & Sampling Isolation（零 I/O 与采样隔离）**：`tui/services.py` 与 `tui/navigation.py` 维持纯内存静态常量与纯函数/纯会话状态，标题更名不引入任何配置读取或采样交互。
*   **Layout Invariance（区域几何不变）**：`"Models"`（显示宽度 `6`）较 `"vLLM"`（显示宽度 `4`）增加 2 列，远小于最低 120 列终端宽度下 `service` 边框标题可用宽度（`116` 列）与 `service_switch` 行可用宽度（`118` 列），不改变任何 `Region` 行高或最低终端尺寸 `required_size`。

### Additional Resources

*   [整体设计](./architecture.md)
*   [应用外壳设计](./application-shell.md)
*   [主题与终端配色设计](./theme.md)
*   [多引擎模型采集与呈现设计](./vllm.md)
*   [Neon Grid 浏览器看板设计](./web-dashboard.md)
*   [dev1-basalt 需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)
*   [Basalt 指标与 KV 验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/basalt-metrics-and-kv.md)
*   [看板通用命名与文档验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/dashboard-naming-and-docs.md)
*   [存量代码基线摘录](../dev-workflow/dev1-basalt/REQ-001/archive/R3/codebase-baseline.md)

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `src/joi_observer/tui/services.py` ([Modify])

*   **Type / Scope**: TUI 服务静态呈现元数据模块
*   **Proposed Changes**:
    *   将第 `20` 行 `VLLM_SERVICE = ServicePresentation("vllm", "vLLM", "Select model")` 更新为 `VLLM_SERVICE = ServicePresentation("vllm", "Models", "Select model")`，同步更新 `footer_text` 注释说明。

#### 2. `src/joi_observer/tui/layout.py`、`src/joi_observer/tui/app.py`、`src/joi_observer/tui/navigation.py` ([Modify])

*   **Type / Scope**: TUI 布局与会话导航函数/方法文档字符串同步
*   **Proposed Changes**:
    *   `compose_frame` 执行体无需改动（已动态引用 `services.VLLM_SERVICE.title` 绘制边框标题与 `service_switch` 行）；同步将 `layout.compose_frame`、`app.ViewActions.on_key` 与 `navigation.SessionViewActions.on_key` 函数/方法 docstring 中关于当前激活服务显示文字 `"vLLM"` 的描述更新为 `"Models"`。

#### 3. `README.md` ([Modify])

*   **Type / Scope**: 用户文档（“模型导航与键位”章节，与[配置模块设计](./configuration.md)协同修改同一文件）
*   **Proposed Changes**:
    *   将“模型导航与键位”章节中 ``底部显示 `vLLM` 和 `WebUI (disabled)`，暂不切换服务；`←→`、`Enter`、`p`、`Tab` 无操作。`` 更新为 ``下半屏模型面板标题与底部当前服务入口显示 `Models`（旁列 `WebUI (disabled)`），暂不切换服务；`←→`、`Enter`、`p`、`Tab` 无操作。``

#### 4. `tests/test_service_footer.py`、`tests/test_html_shell_layout.py`、`tests/test_theme_view.py`、`tests/test_navigation_app.py`、`tests/test_navigation_pty.py` ([Modify])

*   **Type / Scope**: TUI 服务标题、底部切换栏与真实 PTY 交互测试
*   **Proposed Changes**:
    *   按已确认的 `REQ-001` 命名变更，将上述测试中期待默认服务标题 `"vLLM"` / `" vLLM "` 及切换栏 `"vLLM"` 的断言更新为 `"Models"` / `" Models "`（同时补充断言画面不出现 `"vLLM"` 字样），保留全部键位、颜色角色、自定义 `ServicePresentation` 注入、采样隔离与 PTY 终端恢复断言不变。

### Verification Plan

在本地 Ubuntu 或本机 WSL Ubuntu 离线环境下验证以下 R2 验证路径与关键契约点：

*   **TUI 通用命名、双主题、无动作键保持与采样隔离**：覆盖 `P-UI-001`、`P-UI-003`、`P-BSL-018`（与[多引擎模型采集与呈现设计](./vllm.md)联合验证）——在真实离线快照与本地 PTY 下核对 Hologram / Moonlight 双主题中下半屏面板顶部标题为 `Models`、底部切换行为 `Models  /  WebUI (disabled)`、页脚为 `↑↓ Select model    t Theme    q Quit`、画面零 `vLLM` 字样、上半屏 `Docker` 标题无数量后缀、空配置仍呈现上述标题与 `No models configured`、`←`/`→`/`Enter`/`p`/`Tab` 无动作，且多客户端会话切换模型与主题不触发任何额外模型采样请求。
*   **文档同步核对**：覆盖 `P-UI-012`——核对 `README.md` 已同步模型导航与通用 `Models` 面板/服务入口命名，未误宣称启用 `WebUI` 切换。

--------------------------------------------------------------------------------

*Drafted with EGM*
