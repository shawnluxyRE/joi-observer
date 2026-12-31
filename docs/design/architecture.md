# Joi Observer 整体设计

- **关联需求**：`dev-1`（[需求说明 v1.5](../dev-workflow/dev-1/requirements.md)、[REQ-001 R5 验收](../dev-workflow/dev-1/REQ-001/handoff-r5.md)、[REQ-002 R2 交接](../dev-workflow/dev-1/REQ-002/handoff-r2.md)）；`dev1-basalt / REQ-001`（[需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)、[验证路径树](../dev-workflow/dev1-basalt/REQ-001/feature-map/README.md)）
- **修订**：`v1.8`（2026-12-31，纳入 `dev1-basalt / REQ-001` 多引擎模型采集 `vLLM / Basalt`、单模型密钥隔离、Basalt 未就绪生命周期三态提交协调及 TUI / Web 看板通用 `Models` 命名与面板计数后缀清理；延续 `v1.7` 宿主机采集、TUI、同机 Web 容器与内网浏览器边界）

## 组件图

图中实线表示同一进程内的组件调用或依赖，虚线表示跨进程协议依赖。每条连接消费不可变值，不跨进程共享 Python 对象。框表示部署/生命周期边界，不表示线程。

```mermaid
flowchart LR
    ServiceCLI["service 命令 / systemd"] --> Runtime
    TuiCLI["默认命令 / tui"] --> Session

    subgraph Service["宿主机采集服务进程"]
        Config["配置加载、校验与单模型密钥冻结"]
        Runtime["CollectorService / CollectorRuntime"]
        Sources["硬件 / Docker / 多引擎模型采集器（vLLM · Basalt）"]
        Monitor["Monitor 调度与三态提交"]
        State["MonitorState 权威状态"]
        Log["ErrorLog 受控采集日志"]
        Publisher["SnapshotPublisher / 白名单编码适配"]
        Runtime --> Config
        Runtime --> Sources
        Runtime --> Monitor
        Runtime --> Publisher
        Monitor --> Sources
        Monitor --> State
        Monitor --> Log
        Publisher --> State
    end

    subgraph TUI["每个宿主机 TUI 客户端进程"]
        Session["TuiClientSession"]
        Client["SnapshotClient / 解码与本地缓存"]
        View["ObserverApp / 纯视图（通用 Models 面板） / 会话选择"]
        Terminal["curses 终端"]
        Session --> Client
        Session --> View
        View --> Client
        View --> Terminal
    end

    subgraph Web["同机 Web 容器"]
        Http["单 worker ASGI / 只读路由"]
        Static["随包 Neon Grid 静态页面"]
        Bridge["SnapshotBridge / 页间共享完整帧"]
        WebClient["每次显式尝试一个 SnapshotClient"]
        Http --> Static
        Http --> Bridge
        Bridge --> WebClient
    end
    Browser["每个浏览器文档 / Neon Grid 视图（MODELS 面板）与会话"]
    Client -. "本机 Unix 字节流" .-> Publisher
    WebClient -. "同一只读 Unix 协议" .-> Publisher
    Browser -. "同源 GET 页面、静态资源及快照流" .-> Http
```

## 组件职责与模块索引

| 组件 | 所有权与关键边界 | 模块设计 |
| --- | --- | --- |
| 命令入口及应用外壳 | 分派服务与客户端；帮助不构造运行期；恢复终端后输出诊断 | [应用外壳](application-shell.md) |
| 启动配置 | 仅服务启动时加载一次（含单模型 `engine` 与互斥 `api_key` / 非阻塞有界 `api_key_file`），变更或轮换密钥须重启；客户端不读取监控配置或凭据 | [配置](configuration.md) |
| 服务与运行期 | 独占实例锁、全部采集资源、权威状态和发布生命周期；不依赖 TUI 存活 | [常驻采集服务](collector-service.md) |
| 硬件、Docker、多引擎模型来源 | 只由服务调用；模型统一使用 `vllm/<id>` 内部命名空间，单模型独立隔离可选 Bearer 请求头且禁止重定向，按 `vllm` / `basalt` 引擎分派采集与状态机规则 | [硬件](hardware.md)、[Docker](docker.md)、[多引擎模型（vLLM / Basalt）](vllm.md) |
| Monitor / State | 唯一业务统计与写入者；内存中维护最新值及约 60 秒历史；协调就绪健康、未就绪静默 `STALE` 与真实采集故障三态提交；更新通知不做传输 | [状态](monitor-state.md) |
| ErrorLog | 独立处理来源失败分类、60 秒单调时钟限频与轮转；未就绪生命周期不写日志亦不重置限频；正常指标不持久化 | [错误日志](error-logging.md) |
| IPC 与编解码 | 白名单快照及配套元数据（不含密钥、密钥文件路径或 `engine` 字段）；完整帧分批读写、验证后原子安装；无业务写接口 | [本机协议](ipc.md) |
| TUI 会话 | 连接一次、缓存无 I/O 读取；通用 `Models` 面板标题与底部服务入口（左栏不展示 `MODELS / <数量>`）；独立主题、选择和尺度；`q` 只结束本会话 | [TUI 客户端](tui-client.md)、[导航](navigation.md)、[主题](theme.md) |
| Web 应用与快照桥 | 一条宿主订阅服务同时打开的页面，每次 HTTP 数据流只属于一次宿主连接尝试 | [Web 数据通道](web.md) |
| 浏览器 | 每个文档保存自己的显示状态、主题及模型选择，收齐全帧后绘制 Neon Grid（通用 `MODELS` / `Models` 命名、无模型或 `DOCKER` 数量后缀、零可见容量条件焦点回退） | [页面设计](web-dashboard.md) |
| Web 容器 | 独立管理 Web 进程、静态资源及内网端口，以读者组身份访问专用 IPC 目录 | [同机部署](web-deployment.md) |

## 设计说明

服务统一持有有效配置、采集器、Monitor、MonitorState 和 ErrorLog。客户端数量、模型选择、主题和窗口尺寸都不进入采样调度输入。采样间隔由配置限制为 1～60 秒，默认 1 秒；超时字段独立。Monitor/State 的数学及离线短周期测试保留，不因进程拆分而复制到客户端。

服务先取得实例锁并校验配置，完成监听绑定后再启动调度。State 更新经常量时间通知唤醒发布，同轮更新合并，空闲时一秒完整心跳；首次订阅只消费仍有效的最近已发布快照，过期缓存等待下一次正常发布。完整快照带服务实例身份和同一生效配置的展示元数据，客户端完整验证后替换本地不可变缓存。详细时序归属服务、IPC 和 TUI 模块文档，本页不重复帧字段及模块算法。

正常指标和历史只在内存中。历史继续约 60 秒；保留原来的零、未知、`N/A`、局部 `STALE`、失败缺口及身份规则。模型采集在单一服务进程内支持同机共存的 `vllm`（`0.31.0`，三类模型，局部失败保值）与 `basalt`（仅 `chat`，无 `/version` 两步请求，就绪态整对象原子校验与可选 KV 容量条件换算、健康无正容量刷新为 `—`）；单模型可选密钥在启动阶段经非阻塞有界读取后仅以 `repr=False` 冻结于宿主服务内存，并在该模型禁止重定向的独占请求内按需携带 `Authorization: Bearer <KEY>`。Basalt 处于 `loading`、`asleep`、`unloaded` 未就绪态时，经 `Monitor → MonitorState` 标为 `STALE`、冻结旧值、清空基线并记录历史缺口，同时既不写入 `error.log` 也不重置该模型此前真实故障的 60 秒单调时钟限频。IPC 维持 `protocol_version = 1`，不发送配置原文、URL、密钥、密钥文件路径、`engine` 类型、Docker 真实查询目标、日志路径或原始异常；显示名称和 GPU 关联由服务投影，TUI 与 Web 统一以通用 `Models` / `MODELS` 命名呈现模型面板与当前服务入口（不展示底层引擎标识，亦不展示模型左栏总数或 Web `DOCKER` 数量后缀，仅保留 Web `GPU FABRIC / <数量> DEVICES`），不重建监控配置。

运行中的发布/客户端故障不能停止 Monitor；局部来源失败不等于服务连接失败。客户端首次连接失败或运行中失联后停止尝试，TUI 恢复终端并退出，Web 等待用户刷新。发布器内部致命故障不自动重建，服务维持采集并报告固定诊断，由管理员显式重启恢复访问。启动失败与运行中故障的资源回收分别见服务模块。

每个传输方向的工作缓冲和待发数量有界，完整快照大小随实际对象和最近 60 秒历史变化。Web 复用已有 IPC 契约，以日常配置验证整帧传输、超时与回收。

Web 进程在宿主采集服务不可用时也能提供页面。每次启动装载同版 HTML、CSS 和 JS。页面资源就绪后，对同源 `/api/live` 发起一次流式 GET。Web 桥取得 IPC 客户端已验证的信封与对应正文，将单行 JSON 加换行后供各页共享。新的发布序号可以更新画面，发布时间前进才延长等待期限。响应头已发、正文尚未写时，可以在原期限内改用同一连接的新鲜首行。慢页先写完整条在途记录，再取最新帧。最后一页离开或 IPC 失效时，桥释放这次连接的资源。

浏览器用成功数据响应的时间参考识别积压并显示估计 UTC，各来源的 STALE 由宿主给出。已显示数据的健康标签页从后台恢复时，若脚本暂停超过原期限，先收起旧仪表，在有限时间内由原读取器接收新鲜发布。已确认失联或离开时已关闭的数据流只能由新文档重新打开。历史图以最近可信帧校准本地时钟，以已显示的右缘作下限，按秒步进，必要时停步等宿主追平。连续有效样本平滑过渡，失败处保留缺口。详见[数据通道](web.md)和[页面设计](web-dashboard.md)。

Web 停机时撤销订阅、等自己的任务结束，并等待 IPC 客户端的有界关闭返回。底层传输的收尾由客户端负责。

Web 从选定发行版的公开文件和锁定依赖构建。固定部署目录保存现场参数及已验证版本的部署配置。候选镜像启动并通过成品核对后才成为现行版，发布失败时可按上一版配置和镜像恢复。Compose 的有效配置决定发布端口、读者组及专用 IPC 目录的只读挂载。Web 进程没有监控配置、Docker socket 或 GPU 设备，内网访问边界由部署者设置。

## 接口与验证依据

宿主边界由 `tests/test_service_contract.py`、`test_ipc_protocol.py`、`test_ipc_client.py`、`test_client_session.py` 和 `test_client_cli_contract.py` 覆盖。`test_snapshot_pipeline.py` 复用原始离线样本贯通真实采集、State、协议、客户端和 TUI。Web 侧以同一协议验证 ASGI 路由、并发订阅、页面和容器声明。两阶段的运行记录分别见 [REQ-001 验收](../dev-workflow/dev-1/REQ-001/handoff-r5.md)和 [REQ-002 设计交接](../dev-workflow/dev-1/REQ-002/handoff-r2.md)。

既有配置安全、采集解析、数值、单位、状态、日志、布局、主题、导航、历史和终端断言继续保留；只迁移接口装配及已确认变化的预期，见 [测试迁移记录](../dev-workflow/dev-1/REQ-001/test-migration.md)。`dev1-basalt / REQ-001` 的多引擎配置鉴权、Basalt 指标/KV 换算、未就绪三态生命周期与看板通用命名契约及验证路径见 [REQ-001 验证路径树](../dev-workflow/dev1-basalt/REQ-001/feature-map/README.md)、[模块评审索引](../dev-workflow/dev1-basalt/REQ-001/sitemap.md) 与 [模块评审汇总](../dev-workflow/dev1-basalt/REQ-001/archive/R3/review/summary.md)。所有测试禁止本地或远程外部服务器连接，在本地 Ubuntu 或 WSL Ubuntu 离线环境下以原始来源和传输端口替身隔离环境，不替换被测业务结果。当前骨架失败不表示测试成功，也不妨碍 R2 记录明确的未实现基线。
