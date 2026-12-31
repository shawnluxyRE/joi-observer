# Configuration 模块设计

*   **Author:** shawnluxyRE
*   **Status:** Draft
*   **Date:** 2026-12-30

--------------------------------------------------------------------------------

## Overview

`Configuration` 模块（`src/joi_observer/config.py` 与随包示例 `src/joi_observer/examples/config.yaml`）负责在宿主机常驻采集服务启动时一次性查找、读取并校验监控 YAML 配置，产出冻结的 `AppConfig` 供采集运行期与白名单展示元数据投影使用。TUI 与 Web 客户端不调用本模块加载监控目标或凭据（参看[整体设计](./architecture.md)）。

- **现状基线（保留有效契约）**：已实现 `--config PATH` → 当前目录 `config.yaml` → `/etc/joi-observer/config.yaml` 的三级查找且绝不自动回退随包示例；已实现全文档 YAML 安全预检、`sample_interval`（`1..60s`）与 `collection_timeout`（`0.1..60s`）分离校验、`mount_points` 前 3 项纳入与尾项应用层忽略、`containers` 全量校验保留、以及 `models` 的 `id`/`type`/`name`/`base_url`/`gpu_ids`/`served_model_name` 校验与 `ConfigError` 安全行列定位。
- **拟议变更（`dev1-basalt / REQ-001`）**：在单条模型配置中新增可选 `engine`（`"vllm"` / `"basalt"`，默认 `"vllm"`，`"basalt"` 仅限 `type: chat`）及互斥可选的 `api_key` / `api_key_file`；在 `load_config` 内通过非阻塞文件描述符、`fstat` 普通文件校验与 `8192` 字节有界读取一次性加载密钥并收敛为 `repr=False` 的内存字段，确保全链路零凭据与零密钥文件路径泄漏；同步更新 `examples/config.yaml` 注释与 `README.md` 配置说明。

## The Problem

宿主机对话模型已由无鉴权 vLLM `0.31.0` 替换为启用密钥鉴权的 `jesdga95/basalt`（`0.11.0`），同机向量与重排模型仍由 vLLM `0.31.0` 提供。既有 `ModelConfig` 仅支持单一 vLLM 引擎且无凭据载体：

1. 若缺少显式 `engine` 区分与启动期跨字段校验，采集层无法在跳过 Basalt `/version` 的同时维持 vLLM `0.31.0` 的强版本校验，且误将 `embedding`/`reranker` 配为 `basalt` 会在运行期留下无契约支撑的静默故障。
2. 若使用常规阻塞式 `Path.read_text()` 读取 `api_key_file`，误配无写端命名管道（FIFO）会永久挂起服务启动，误配 `/dev/zero` 等字符设备会耗尽进程内存；若在 `ConfigError`、对象 `str`/`repr` 或 IPC 元数据中保留密钥明文或 `api_key_file` 原始路径，则会向日志、终端或只读客户端暴露敏感凭据与宿主机密钥路径。

本设计在 `load_config` 阶段完成 `engine` 与互斥密钥字段的严格类型/跨字段校验，采用 `O_RDONLY | O_NONBLOCK` 打开后基于同一 `fd` 执行 `fstat` 普通文件校验与 `8192` 字节上限读取，剥离文件末尾连续 `\r`/`\n` 后校验 `1..4096` 位无空白可见 ASCII 字符，仅将解析后的密钥存入 `repr=False` 的 `ModelConfig.api_key`，不保存 `api_key_file` 路径，亦不向 IPC 投影任何新增字段。

## Goals

*   **向后兼容与示例即用（`AC-001`）**：省略 `engine`、`api_key`、`api_key_file` 的既有三模型配置无需修改即可按 `engine="vllm"` 加载；随包 `examples/config.yaml` 保留既有三条生效模型配置键值不变，仅在注释中补充新字段说明，复制后无需外部密钥文件即可直接通过 `load_config` 加载。
*   **引擎枚举与跨字段拦截（`AC-001`）**：支持显式 `engine: "vllm"`（三类模型）与 `engine: "basalt"`（仅 `type: chat`）；`engine` 为 `null`、非字符串、非精确小写未知值，或 `basalt` 搭配 `embedding`/`reranker` 时，以退出码 `2` 拒绝启动并精确定位到 `models[i].engine`，不写 `error.log`。
*   **单模型互斥密钥与非阻塞有界文件读取（`AC-002`）**：为任意 `vllm` 或 `basalt` 模型支持互斥的 `api_key` 或 POSIX 绝对路径 `api_key_file`（允许指向普通文件的有效符号链接及软链内部相对目标，不限制文件属主与 `0600`/`0640`/`0644` 等权限位）；对目录、FIFO、套接字、设备文件、超 `8192` 字节文件及非法字符集非阻塞立即以退出码 `2` 拒绝启动并精确定位字段。
*   **全链路凭据与路径脱敏（`AC-002`）**：`ConfigError` 消息、控制台输出、`error.log`、`AppConfig`/`ModelConfig` 的 `str()` 与 `repr()`、以及 `ipc.protocol.build_metadata` 产出的 `DisplayMetadata` 全程不出现密钥字符及 `api_key_file` 原始路径值；运行期修改或删除配置文件与密钥文件不影响已启动实例，重启服务后生效。

## Non-Goals

*   不支持将 `type: embedding` 或 `type: reranker` 模型配置为 `engine: basalt`。
*   不支持运行期热重载 `config.yaml` 或动态重读、轮询 `api_key_file`。
*   不在代码层检查或限制 `api_key_file` 的文件属主（UID/GID）或权限位（如不强制 `0600`），仅以采集服务运行账户实际可读为准。
*   不支持在 `api_key_file` 字面值中展开 `~`、`$ENV` 环境变量，也不接受相对路径或字面值包含 `..` 路径段。
*   不在配置加载阶段发起任何 HTTP/Docker/GPU 连通性探测，不向本机 IPC v1 协议新增 `engine`、`api_key` 或 `api_key_file` 字段。

## Open Questions

*   无未决问题（`REQ-001` 涉及本模块的字段规则、权限边界与脱敏要求均已在[需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)与[验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/config-and-auth.md)中确认收敛）。

## Critical User Journeys (CUJs)

### CUJ 1: 既有配置兼容加载与随包示例直接启用

*   **Given**: 宿主机管理员拥有省略 `engine`、`api_key`、`api_key_file` 的既有三模型 `config.yaml`，或通过 `joi-observer --example-config` 将随包 `examples/config.yaml` 原样复制到临时路径且未创建任何外部密钥文件。
*   **When**: 运行 `joi-observer service --config <PATH>` 启动常驻采集服务。
*   **Then**: `load_config` 成功返回冻结 `AppConfig`，三条模型的 `engine` 均为 `ModelEngine.VLLM`、`api_key` 均为 `None`；原配置文件不被修改，服务进入采样与快照发布状态（对应 `P-CFG-001`～`P-CFG-003`）。

### CUJ 2: Basalt 对话模型与外部软链密钥文件非阻塞加载

*   **Given**: 管理员在 `config.yaml` 中将 `chat` 模型设为 `engine: basalt` 并配置 `api_key_file: /etc/joi-observer/keys/active.key`（该路径是不含 `..` 段的绝对路径符号链接，软链内部相对指向权限 `0640`、对 `joi-observer` 服务账户可读、末尾带 `\r\n` 的普通密钥文件），同机 `embedding` 与 `reranker` 保持 `vllm` 且不配密钥。
*   **When**: 启动 `joi-observer service --config /etc/joi-observer/config.yaml`。
*   **Then**: `load_config` 非阻塞打开目标文件、确认 `S_ISREG`、有界读取并剥离末尾 `\r\n` 后将有效密钥写入 `repr=False` 的 `ModelConfig.api_key`；仅该 Basalt 模型采集请求携带 `Authorization: Bearer <KEY>`，其他模型不携带认证头；对象 `str`/`repr` 不含密钥字符与密钥文件路径，IPC 元数据不含密钥、路径或 `engine`（对应 `P-CFG-004`、`P-CFG-008`、`P-CFG-009`、`P-CFG-015`～`P-CFG-017`）。

### CUJ 3: 非法引擎组合、双密钥并存或特殊设备路径被立即安全拒绝

*   **Given**: `config.yaml` 中存在 `type: embedding` 搭配 `engine: basalt`，或同一模型同时填写 `api_key` 与 `api_key_file`，或 `api_key_file` 指向无写端命名管道 FIFO / `/dev/zero` / 超 `8192` 字节文件。
*   **When**: 启动 `joi-observer service --config <PATH>`。
*   **Then**: 服务不挂起、不耗尽内存、不初始化采集器、不写 `error.log`，立即以退出码 `2` 退出；`stderr` 英文错误精确定位到 `models[i].engine` 或 `models[i].api_key_file`，且错误文本不含密钥字符与 `api_key_file` 原始路径值（对应 `P-CFG-005`、`P-CFG-006`、`P-CFG-010`～`P-CFG-015`）。

## Technical Plan (Architecture)

### 类与对象简介

| 图中名称 | 简介 |
| --- | --- |
| `AppConfig` | 不可变启动配置类，汇总采样参数、挂载点、容器、模型配置元组和日志设置，供单次服务生命周期独占使用。 |
| `ModelConfig` | 单模型不可变配置类，保存稳定身份、模型类型、展示与服务身份、采集 origin、GPU 关联、推理引擎类型及默认不参与 `repr` 的内存密钥。 |
| `ModelType` | 模型业务类型枚举，固定取值为 `chat`、`embedding`、`reranker`。 |
| `ModelEngine` | 模型推理引擎枚举（`REQ-001` 新增），固定取值为 `vllm` 与 `basalt`。 |
| `ContainerConfig` | 单容器不可变配置类，将状态与展示使用的稳定 `id` 与实际 Docker 查询目标 `name` 分离保存。 |
| `LogConfig` | 错误日志不可变配置类，保存 `error.log` 所在目录、单文件字节上限和轮转备份数量。 |
| `ConfigError` | 安全配置异常类，携带配置文件绝对路径、零基字段路径与可取得的 1 起始 YAML 行列号，不回显敏感配置值。 |
| `CLI`（`service` 命令入口） | 时序图中的命令入口角色，负责解析命令行参数、驱动 `CollectorService` 并将 `ConfigError` 映射为退出码 `2`。 |
| `Config`（`config` 模块） | 时序图中的配置模块角色，执行路径选择、全节点树 YAML 安全检查、字段校验与非阻塞有界密钥文件读取。 |
| `ConfigFile`（本地 YAML 配置文件） | 时序图中的配置文件角色，提供所选路径的 UTF-8 监控配置原文。 |
| `KeyFile`（单模型本地密钥文件） | 时序图中的密钥文件角色，在 `api_key_file` 配置存在时由配置模块以非阻塞描述符一次性有界读取。 |
| `CollectorService`（对象别名 `Service`） | 宿主机常驻服务类，在取得实例锁后调用一次 `load_config` 并在本实例运行期内冻结配置与展示元数据。 |

### 简化类图

```mermaid
classDiagram
    class AppConfig {
        +sample_interval: float
        +collection_timeout: float
        +mount_points: tuple
        +containers: tuple
        +models: tuple
        +logging: LogConfig
    }
    class ModelConfig {
        +id: str
        +type: ModelType
        +name: str
        +base_url: str
        +gpu_ids: tuple
        +served_model_name: str [0..1]
        +engine: ModelEngine
        +api_key: str [0..1]
    }
    class ModelType {
        <<enumeration>>
        CHAT
        EMBEDDING
        RERANKER
    }
    class ModelEngine {
        <<enumeration>>
        VLLM
        BASALT
    }
    class ContainerConfig {
        +id: str
        +name: str
    }
    class LogConfig {
        +directory: Path
        +max_bytes: int
        +backup_count: int
    }
    class ConfigError {
        +path: Path
        +field: str
        +line: int [0..1]
        +column: int [0..1]
    }
    AppConfig --> ModelConfig
    AppConfig --> ContainerConfig
    AppConfig --> LogConfig
    ModelConfig --> ModelType
    ModelConfig --> ModelEngine
```

### 关键交互时序图

```mermaid
sequenceDiagram
    participant CLI as service 命令入口
    participant Service as CollectorService
    participant Config as config 模块
    participant ConfigFile as 本地 YAML 配置文件
    participant KeyFile as 单模型本地密钥文件
    CLI->>Config: resolve_config_path(显式路径或默认候选)
    Config-->>CLI: 唯一选定绝对路径
    CLI->>Service: run(stop)
    Note over Service: 取得独占实例锁后仅加载一次配置
    Service->>Config: load_config(path)
    Config->>ConfigFile: 读取 UTF-8 YAML 并校验完整节点树
    ConfigFile-->>Config: 原始配置映射
    loop 每条 models[i]
        Config->>Config: 校验 id/type/name/base_url/engine 及密钥互斥
        opt 配置了 api_key_file
            Config->>KeyFile: O_RDONLY|O_NONBLOCK 打开 + fstat S_ISREG + <=8192B 读取
            KeyFile-->>Config: 原始字节（剥离末尾 \r/\n 后校验 1..4096 可见 ASCII）
        end
    end
    alt YAML、字段或密钥文件非法
        Config-->>Service: ConfigError(path, field, 脱敏英文原因)
        Service-->>CLI: 释放实例锁并重抛 ConfigError（不装配采集运行期，不写 error.log）
        Note over CLI: 输出 stderr 并返回退出码 2
    else 全部校验通过
        Config-->>Service: 冻结 AppConfig（api_key 设为 repr=False，不存 api_key_file）
        Note over Service: 运行期冻结配置与内存密钥，修改后须重启生效
    end
```

### 配置选择与失败处理（保留现状并强化脱敏）

- **现状（保留）**：仅 `joi-observer service` 按 `--config PATH` → 当前工作目录 `config.yaml` → `/etc/joi-observer/config.yaml` 顺序选择第一个存在的候选；显式相对路径以服务启动目录为基准，`~` 按服务运行账户展开；候选不可读、断裂软链、目录或内容非法时直接抛 `ConfigError`，绝不回退低优先级候选或随包示例 `examples/config.yaml`。默认无参入口或 `tui` 子命令传入 `--config` 返回退出码 `2` 并提示 `Use joi-observer service --config PATH.`，客户端不查找、不读取任何配置文件（见[应用外壳设计](./application-shell.md)）。
- **现状与拟议脱敏边界**：`ConfigError` 统一包含 `config.yaml` 自身的绝对路径 `path`、零基字段路径 `field`（如 `models[0].engine`、`models[0].api_key`、`models[0].api_key_file`）、可取得的 1 起始 `(line, column)` 及固定安全英文原因。**拟议新增约束**：任何分支构造 `ConfigError` 时，严禁拼接或回显 `api_key` 字符、`api_key_file` 原始路径字符串（含目录名与文件名）或底层 `OSError` 自带的 `filename`/`strerror` 原文；配置失败在采集运行期与 `ErrorLog` 初始化前返回退出码 `2`，不创建或写入 `error.log`。

<a id="configuration-fields"></a>

### 字段契约（保留现状并扩展 `engine` 与单模型密钥）

#### 1. 顶层字段总览与既有单模型基线

YAML 顶层须为 mapping（`{}` 有效；空文档、`null`、标量、列表非法）。`_inspect_yaml` 先在完整节点树上拒绝语法错误、非字符串映射键（被忽略挂载尾项除外）、重复键、不支持标签、循环别名与非法标准类型标量，再执行应用层字段校验，所有实际纳入层级拒绝未知键与隐式类型转换。

| 字段 | 默认值 | 有效范围与语义 |
| --- | --- | --- |
| `sample_interval` | `1.0` | 有限实数 `1.0..60.0` 秒（含端点，拒绝 `bool`）；仅约束生产配置加载，不改变 `Monitor` 离线短周期测试能力 |
| `collection_timeout` | `3.0` | 有限实数 `0.1..60.0` 秒（含端点，拒绝 `bool`）；独立于采样间隔，同对象不重叠采样 |
| `mount_points` | `["/", "/data"]` | 先取原始列表前 3 项校验有序互异 POSIX 绝对路径（禁止 `..`、控制字符、首尾空白），第 4 项起合法 YAML 值在应用层忽略且不作失败补位；`[]` 关闭挂载监控 |
| `containers` | `[]` | 完整保留并逐项校验全部条目（不受显示容量限制），每项必填唯一 `id` 与 `name`（1～128 可打印字符、无首尾空白与控制字符） |
| `models` | `[]` | 有序模型列表；既有必填 `id`、`type`、`name`、`base_url` 与可选 `gpu_ids`、`served_model_name` 保持不变，`REQ-001` 新增可选 `engine`、`api_key`、`api_key_file`（详见下节） |
| `logging.directory` | `/var/lib/joi-observer` | 平台绝对路径或 `~` / `~/...`（按服务账户 `Path.home()` 展开，不展开环境变量或 `~other`）；加载时不创建目录 |
| `logging.max_bytes` | `10000000` | 整数 `>= 1024`（拒绝 `bool`） |
| `logging.backup_count` | `3` | 整数 `>= 1`（拒绝 `bool`） |

既有单模型字段保持不变：`id` 匹配 `[A-Za-z0-9][A-Za-z0-9_.-]{0,63}` 且在 `models` 内唯一；`type` 精确为 `"chat"`、`"embedding"`、`"reranker"`；`name` 及显式给出的 `served_model_name` 为 `1..128` 个可打印字符且无首尾空白或控制字符（`served_model_name` 省略时为 `None`，服务投影与采集身份回退使用 `name`）；`base_url` 为无 userinfo、无 query/fragment、无 `/v1` 等子路径的 HTTP/HTTPS origin（移除单个尾部 `/`），填写直接 vLLM 或 Basalt（`REQ-001` 新增支持）服务地址；`gpu_ids` 为无空白、无重复的 `1..128` 可打印字符串元组，缺省 `()`。

#### 2. `models[i]` 新增字段与校验优先级（`REQ-001` 拟议变更）

在 `load_config` 的 `models[i]` 映射校验中，允许键集合扩展为 `{"id", "type", "name", "base_url", "gpu_ids", "served_model_name", "engine", "api_key", "api_key_file"}`，必填键仍为 `{"id", "type", "name", "base_url"}`。新增常量与枚举定义如下：

- `MAX_API_KEY_FILE_BYTES = 8192`
- `MAX_API_KEY_LENGTH = 4096`
- `ModelEngine(str, Enum)`：`VLLM = "vllm"`，`BASALT = "basalt"`。

单条模型内新增字段严格按以下顺序校验，确保错误字段定位满足 `AC-001`、`AC-002`：

1. **`type` 与 `engine` 单字段及跨字段校验**：
   - 先按既有规则校验 `models[i].type` 得到 `model_type: ModelType`。
   - 若 `"engine"` 键未出现在 `item` 中，取默认 `ModelEngine.VLLM`。
   - 若 `"engine"` 键已出现，要求 `type(item["engine"]) is str` 且值精确属于 `{"vllm", "basalt"}`（拒绝 `null`、整数、布尔、列表、大写 `"Basalt"`/`"VLLM"`、含首尾空白 `" basalt"` 或未知引擎 `"sglang"`；不做 `.strip()` 或 `.lower()` 归一化），否则在 `models[i].engine` 抛 `ConfigError`（原因示例：`"Use vllm or basalt."`）。
   - **跨字段约束**：当 `engine is ModelEngine.BASALT` 且 `model_type is not ModelType.CHAT` 时，在 `models[i].engine` 抛 `ConfigError`（原因：`"Basalt engine is only supported for chat models."`）。
2. **`api_key` 与 `api_key_file` 互斥前置检查**：
   - **先于**两字段各自的类型、路径、文件系统及内容校验，只要 `"api_key" in item and "api_key_file" in item`（即使其中任一字段在 YAML 中写为 `null`、数字或非法字符串），立即在 `models[i].api_key_file` 抛 `ConfigError`（原因：`"Specify either api_key or api_key_file, not both."`）。
3. **内联 `api_key` 校验（当 `"api_key" in item` 时）**：
   - 要求 `type(item["api_key"]) is str`（拒绝 `null`、数字、布尔等非字符串类型）。
   - **不剥离**任何首尾换行或空白；直接校验 `1 <= len(raw_key) <= MAX_API_KEY_LENGTH`（`4096`）且每个字符满足 `0x21 <= ord(ch) <= 0x7E`（无空白可见 ASCII，拒绝空串、超 `4096` 字符、空格 `0x20`、制表符 `\t`、`\r`、`\n`、控制字符 `0x00..0x1F`/`0x7F` 及非 ASCII 字符 `>= 0x80`）。
   - 任一违反在 `models[i].api_key` 抛 `ConfigError`（原因：`"Use 1 to 4096 visible ASCII characters without whitespace."`），不回显 `raw_key`。
4. **`api_key_file` 字面值与非阻塞有界文件读取（当 `"api_key_file" in item` 时）**：
   - **字面值校验**：要求 `type(raw_path) is str`、非空、`raw_path.startswith("/")`（仅接受 POSIX 绝对路径，拒绝相对路径与 `~` / `~/...`）、`raw_path.strip() == raw_path`（无首尾空白）、`raw_path.isprintable()`（无控制字符）且 `".." not in raw_path.split("/")`（字面路径不含 `..` 段）。违反时立即在 `models[i].api_key_file` 抛 `ConfigError`（原因：`"Use a POSIX absolute file path without parent traversal or surrounding whitespace."`），不回显 `raw_path`。
   - **非阻塞打开与同描述符 `fstat` 校验**：
     - 使用 `flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)` 调用 `fd = os.open(raw_path, flags)`（不传 `O_NOFOLLOW`，从而允许指向普通文件的有效符号链接及软链内部相对目标，如 `/tmp/.../keys/active.key -> ../vault/basalt.key`；断裂软链触发 `ENOENT`、循环软链触发 `ELOOP`、无读权限触发 `EACCES`/`EPERM`、无写端 FIFO 因 `O_NONBLOCK` 立即返回而不阻塞）。
     - 在 `try ... finally: os.close(fd)` 保护下，立即对已打开的 `fd` 调用 `info = os.fstat(fd)`（消除 `stat` 与 `open` 之间的路径替换竞态）：
       - 若 `not stat.S_ISREG(info.st_mode)`，立即拒绝（覆盖目录、命名管道 FIFO、Unix 套接字、`/dev/zero` 与 `/dev/null` 等字符/块设备，以及指向上述非普通文件的符号链接，零字节读取）。
       - **不检查** `info.st_uid`、`info.st_gid` 或 `info.st_mode & 0o777` 权限位（`0600`、`0640`、`0644` 及跨属主授权读取文件均合法）。
       - 若 `info.st_size > MAX_API_KEY_FILE_BYTES`（`8192`），立即拒绝。
   - **有界字节读取与内容校验**：
     - 循环调用 `os.read(fd, (MAX_API_KEY_FILE_BYTES + 1) - len(buffer))` 直至返回 `b""`（EOF）或累计超过 `8192` 字节；即使文件在读取期间并发增长，最多分配 `8193` 字节即中止并在 `models[i].api_key_file` 抛 `ConfigError`。
     - 上述 `os.open`、`os.fstat`、`os.read` 发生任何 `OSError`（含 `BlockingIOError`）时，统一捕获并在**退出 `except OSError:` 块后**（或显式使用 `raise ConfigError(...) from None`）在 `models[i].api_key_file` 抛固定安全原因 `ConfigError`（如 `"Cannot read a regular API key file within 8192 bytes."`），切断 `ConfigError.__context__` 隐式异常链以彻底丢弃携带 `filename` 的底层 `OSError` 对象与路径。
     - 仅剥离原始字节末尾连续的 `\r`（`0x0D`）与 `\n`（`0x0A`）：`token_bytes = bytes(buffer).rstrip(b"\r\n")`（不剥离末尾空格、制表符或文件内部换行）。
     - 校验 `1 <= len(token_bytes) <= MAX_API_KEY_LENGTH`（`4096`）且全部字节满足 `0x21 <= b <= 0x7E`（例如 `4096` 字节有效密钥加 `4096` 字节末尾 `\r`/`\n` 合计 `8192` 字节合法；`8193` 字节原始文件、空文件、仅含 `\r\n`、含两行密钥 `key1\nkey2\n`、残留尾随空格或含非 ASCII 字节均非法）。违反时在 `models[i].api_key_file` 抛固定安全原因 `ConfigError`（`"API key file must contain 1 to 4096 visible ASCII characters without whitespace."`）；通过后以 `token_bytes.decode("ascii")` 得到最终密钥字符串。

#### 3. `ModelConfig` 冻结载体与 `str`/`repr` 脱敏

`ModelConfig` 保持前 6 个字段的位置与默认值不变，在其后追加 `engine` 与 `api_key`：

```python
@dataclass(frozen=True)
class ModelConfig:
    id: str
    type: ModelType
    name: str
    base_url: str
    gpu_ids: tuple[str, ...] = ()
    served_model_name: str | None = None
    engine: ModelEngine = ModelEngine.VLLM
    api_key: str | None = field(default=None, repr=False)
```

- **凭据与路径生命周期封闭**：`api_key_file` 仅在 `load_config` 栈帧内作为局部变量读取一次，不存入 `ModelConfig` 或 `AppConfig` 的任何属性；`ModelConfig.api_key` 设置 `repr=False`（且不自定义泄漏该字段的 `__str__`），因此 `repr(model_config)`、`str(model_config)`、`repr(app_config)`、`str(app_config)` 均不输出任何密钥字符或密钥文件路径。
- **运行期冻结**：服务运行期间修改或删除磁盘上的 `config.yaml` 或 `api_key_file` 不影响内存中已构造的 `ModelConfig.api_key`；轮换密钥或修改配置须重启 `joi-observer service`，若重启时新配置或新密钥文件非法，新进程以退出码 `2` 拒绝启动。

### 向客户端提供的配置投影与示例/文档同步

- **IPC v1 白名单投影边界（保持兼容）**：`ipc.protocol.build_metadata(config, hostname=..., system=...)` 仅从 `ModelConfig` 读取 `id`、`type`、`name`、`served_model_name or name`、`gpu_ids` 及由 `base_url` 拆解的 `explicit_port`/`effective_port` 生成 `ModelDisplay`（见[本机快照协议](./ipc.md)）。`ModelConfig.engine` 与 `ModelConfig.api_key` 不进入 `DisplayMetadata`、不进入 IPC JSON 帧，协议保持 `protocol_version = 1` 不变。
- **随包示例 `examples/config.yaml` 同步**：保留既有 `chat`、`embedding`、`reranker` 三条生效配置键值原样不变（不启用 `api_key` 或 `api_key_file`，确保复制后可直接加载）；在 `models` 注释块补充 `engine`（默认 `vllm`，`chat` 可选 `basalt`）与互斥可选 `api_key` / 绝对路径 `api_key_file`（服务账户可读即可）的示例说明。
- **`README.md` 配置章节同步**：同步更新顶部服务采集概述、“安装与启动”导语中的模型服务地址说明以及第 3 节配置规则表中的 `models` 行，补充 `engine`、`api_key`、`api_key_file` 字段规则，说明 `base_url` 填写直接 vLLM 或 Basalt 服务 origin，且 `api_key_file` 不限制文件属主与权限位、仅需采集服务运行账户（如 `joi-observer`）具备读取权限（面板命名与底部入口同步见[导航设计](./navigation.md)）。

## Alternatives Considered

### Alternative A: 允许 `embedding` / `reranker` 配置 `engine: basalt` 并在运行期标记 `STALE`

*   **Pros**: 配置层无需跨字段检查 `type` 与 `engine` 的组合。
*   **Cons**: 当前 Basalt 部署不提供向量或重排指标契约，放行静态误配会在运行期持续产生无意义的采集失败并掩盖管理员 YAML 编写错误。
*   **Reason for Rejection**: 作者拒绝：静态可判定的不支持组合应在启动阶段以退出码 `2` 立即拦截并精确定位到 `models[i].engine`（见[需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)）。

### Alternative B: 在代码中强制校验 `api_key_file` 必须为服务账户属主且权限位为 `0600`

*   **Pros**: 可在应用层阻止管理员将密钥文件设为组可读或其他用户可读。
*   **Cons**: 实际宿主机运维中，密钥文件可能由模型部署服务或凭据管理工具以 root 属主、`0640` 读者组共享或挂载只读文件（如 `0644`）方式提供给 `joi-observer` 读取，硬编码 `0600`/属主检查会阻断合法生产部署。
*   **Reason for Rejection**: 作者拒绝：代码层不检查文件属主与权限位，仅要求采集服务运行账户具备实际读取权限；内联 `api_key` 继续沿用 `config.yaml` 既有的 `0600` 部署说明。

### Alternative C: 仅支持 `api_key_file` 或仅允许 `engine: basalt` 配置鉴权

*   **Pros**: 少维护一个配置字段或减少 vLLM 引擎携带请求头的分支。
*   **Cons**: 已按 `0600` 保护 `config.yaml` 的简单部署被迫额外维护独立密钥文件；而当同机 vLLM 实例启用 `--api-key` 时又需二次修改配置 schema。
*   **Reason for Rejection**: 作者拒绝：同时提供互斥的 `api_key` 与 `api_key_file` 并统一支持 `vllm` 与 `basalt` 模型，由 `VllmCollector` 复用同一单模型请求头注入机制。

### Alternative D: 在 `ModelConfig` 中保留 `api_key_file` 路径并在运行期按轮或按错误重读文件

*   **Pros**: 轮换磁盘密钥文件时无需重启采集服务。
*   **Cons**: 违背项目“配置在服务启动时一次性加载、运行期冻结”的架构约束，增加运行期本地文件 I/O 阻塞与部分轮换不一致风险，且在内存对象中驻留 `api_key_file` 路径增加路径泄漏面。
*   **Reason for Rejection**: 作者拒绝：保持启动一次性有界加载与内存冻结，不保存 `api_key_file` 路径，密钥轮换通过重启采集服务生效。

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Security & Privacy（凭据隔离与零回显）**：`api_key` 明文与 `api_key_file` 原始路径不得出现在任何 `ConfigError` 文本、`stdout`/`stderr`、`error.log`、`AppConfig`/`ModelConfig` 的 `str()`/`repr()` 及 IPC 载荷中；`os.open` 与 `os.fstat` 基于同一文件描述符执行，防止路径检查与读取之间的软链替换（TOCTOU）。
*   **Performance & Bounded Resources（非阻塞与内存有界）**：`api_key_file` 打开必须携带 `O_NONBLOCK` 且先校验 `S_ISREG`，对无写端 FIFO、套接字、目录或 `/dev/zero` 必须在毫秒级立即拒绝，单文件读取内存分配上限严格不超过 `8193` 字节。
*   **Backward Compatibility & Rollout（向后兼容与回滚）**：`ModelConfig` 新增字段均位于既有字段末尾并带默认值，既有 YAML 配置与 Python 侧 `ModelConfig(...)` 位置构造调用零破坏；回滚配置或轮换密钥仅需编辑宿主机配置并执行 `systemctl restart joi-observer`。

### Additional Resources

*   [整体设计](./architecture.md)
*   [本机快照协议](./ipc.md)
*   [多引擎模型采集与呈现设计](./vllm.md)
*   [应用外壳设计](./application-shell.md)
*   [dev1-basalt 需求说明](../dev-workflow/dev1-basalt/concepts_brief.md)
*   [配置与鉴权验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/config-and-auth.md)
*   [看板通用命名与文档验证路径](../dev-workflow/dev1-basalt/REQ-001/feature-map/dashboard-naming-and-docs.md)
*   [存量代码基线摘录](../dev-workflow/dev1-basalt/REQ-001/archive/R3/codebase-baseline.md)

--------------------------------------------------------------------------------

## Detailed Implementation Plan

### Target Files to Create/Modify

#### 1. `src/joi_observer/config.py` ([Modify])

*   **Type / Scope**: Python 配置解析与校验核心模块
*   **Proposed Changes**:
    *   新增常量 `MAX_API_KEY_FILE_BYTES = 8192`、`MAX_API_KEY_LENGTH = 4096` 与枚举 `class ModelEngine(str, Enum): VLLM = "vllm"; BASALT = "basalt"`（导出至模块公开符号）。
    *   在 `ModelConfig` 末尾（`served_model_name: str | None = None` 之后）追加 `engine: ModelEngine = ModelEngine.VLLM` 与 `api_key: str | None = field(default=None, repr=False)`；不添加 `api_key_file` 属性。
    *   在 `_Validator` 中新增辅助校验方法：
        *   `model_engine(item, model_type, key)`：处理省略默认 `ModelEngine.VLLM`、显式精确小写 `"vllm"`/`"basalt"` 类型与取值检查，以及 `ModelEngine.BASALT` 搭配非 `ModelType.CHAT` 时定位到 `f"{key}.engine"` 报错。
        *   `model_api_key(item, key)`：先检查 `"api_key" in item and "api_key_file" in item` 并定位到 `f"{key}.api_key_file"` 报错；再分别校验内联 `api_key`（严格 `str`、不剥离换行、`1..4096` 位 `0x21..0x7E` 可见 ASCII，定位 `f"{key}.api_key"`）或 `api_key_file`（POSIX 绝对路径字面值无 `..`/首尾空白/不可打印字符，`os.open(..., O_RDONLY | O_NONBLOCK | O_CLOEXEC)` + `os.fstat(fd)` 校验 `stat.S_ISREG` 与 `st_size <= 8192` + 循环 `os.read` 至多 `8193` 字节 + `.rstrip(b"\r\n")` + `1..4096` 位 `0x21..0x7E` 可见 ASCII，定位 `f"{key}.api_key_file"`）；所有失败消息均使用固定安全英文模板、绝不拼入密钥内容或 `api_key_file` 路径值，且捕获 `OSError` 时必须在退出 `except` 块后再调用 `self.fail(...)`（或 `raise ConfigError(...) from None`），确保 `ConfigError.__context__` 不保留底层 `OSError`。
    *   在 `load_config` 的 `models` 循环中将允许键集合更新为 `{"id", "type", "name", "base_url", "gpu_ids", "served_model_name", "engine", "api_key", "api_key_file"}` 并接入上述校验。

#### 2. `src/joi_observer/examples/config.yaml` ([Modify])

*   **Type / Scope**: 随包配置示例资源
*   **Proposed Changes**:
    *   保留既有 `chat`、`embedding`、`reranker` 三条生效模型配置项的所有键值完全不变，不增加未注释的 `api_key_file` 依赖。
    *   在 `models:` 注释区补充 `engine`（默认 `vllm`，`type: chat` 可设为 `basalt`）以及互斥可选的 `api_key` / POSIX 绝对路径 `api_key_file`（采集服务运行账户可读即可，无需外部密钥时省略）说明。

#### 3. `README.md` ([Modify])

*   **Type / Scope**: 部署与配置使用文档（配置章节；导航与面板命名章节与[导航设计](./navigation.md)协同更新）
*   **Proposed Changes**:
    *   更新顶部服务采集概述、“安装与启动”导语（将“模型配置填写直接 vLLM 地址”更新为“模型配置填写直接 vLLM 或 Basalt 服务地址”）及“3. 创建服务配置”表格中的 `models` 行：说明 `base_url` 填写直接 vLLM 或 Basalt 服务 origin（不带 `/v1`、`/metrics` 或网关路径），支持可选 `engine`（默认 `vllm`，`chat` 支持 `basalt`）与互斥可选的 `api_key` / POSIX 绝对路径 `api_key_file`，并明确代码层不限制 `api_key_file` 文件属主与权限位，采集服务运行账户（如 `joi-observer`）具备实际读取权限即可。

#### 4. `tests/test_config.py`、`tests/test_config_boundaries.py`、`tests/test_vllm_config.py` ([Modify])

*   **Type / Scope**: 配置加载、安全边界与模型字段离线单元/集成测试
*   **Proposed Changes**:
    *   保留全部既有 YAML 语法安全、挂载点前 3 项与忽略尾项、容器全量保留、时间分离边界及字段定位回归断言。
    *   补充 `engine` 缺省/显式合法组合、非法类型/大小写/未知值与 `embedding`/`reranker` 配 `basalt` 拒绝用例；补充 `api_key` 与 `api_key_file` 互斥优先级、末尾连续 `\r`/`\n` 剥离、`8192`/`8193` 字节边界、`4096`/`4097` 字符边界、`0600`/`0640`/`0644` 权限与有效软链（含相对软链目标）、FIFO/`/dev/zero`/目录/断裂与循环软链/无读权限非阻塞立即拒绝，以及哨兵密钥与哨兵路径在 `ConfigError`、`str()`、`repr()` 中零泄漏断言。

### Verification Plan

在本地 Ubuntu 或本机 WSL Ubuntu 离线环境下验证以下 R2 验证路径与关键契约点（全程禁止连接任何外部服务器，测试执行细节由 R4 落实）：

*   **向后兼容、查找顺序与示例可用性**：覆盖 `P-CFG-001`、`P-CFG-002`、`P-CFG-003`——核对无新增字段三模型配置默认按 `ModelEngine.VLLM` 无认证头加载、缺配置不自动回退示例、复制 `examples/config.yaml` 无需外部密钥文件即可成功加载且三条模型元数据与示例原值一致。
*   **`engine` 合法装配与启动拒绝**：覆盖 `P-CFG-004`、`P-CFG-005`、`P-CFG-006`——核对 `vllm`/`basalt` 合法组合正常加载，非法 `engine` 类型/取值及 `embedding`/`reranker` 配 `basalt` 均以退出码 `2` 拒绝启动、精确定位 `models[i].engine` 且不写 `error.log`。
*   **单模型密钥加载、非阻塞文件系统边界与互斥拒绝**：覆盖 `P-CFG-007`～`P-CFG-014`——核对 `1..4096` 可见 ASCII 内联 `api_key`、`<= 8192` 字节普通文件与有效软链（含相对目标及 `0600`/`0640`/`0644` 权限位）末尾连续 `\r`/`\n` 剥离准确；核对双字段并存优先定位 `models[i].api_key_file`，内联换行/空白/超长定位 `models[i].api_key`，非绝对路径/`..`/FIFO（无写端）/`/dev/zero`/目录/无读权限（非 root 运行）/`8193` 字节/两行内容非阻塞立即以退出码 `2` 拒绝并定位 `models[i].api_key_file`。
*   **全链路脱敏、客户端隔离与重启轮换**：覆盖 `P-CFG-015`～`P-CFG-018` 及文档核对 `P-UI-012`——使用哨兵密钥与哨兵文件路径核对 `ConfigError`、`stdout`/`stderr`、`error.log`、`AppConfig`/`ModelConfig` 的 `str`/`repr`、IPC v1 帧与 TUI/Web 均零泄漏，运行期改删文件不影响当前采集，重启后新配置/新密钥生效。

--------------------------------------------------------------------------------

*Drafted with EGM*
