# 第二天课程笔记：研究任务编排与双 Agent 运行骨架 && 基础设施

> 来源教案：`03_研究任务编排与双Agent运行骨架&&基础设施.md`
>
> 学习目标

1. 理解从前端提交任务，Web 层到 engines 引擎层完整调用流转；巩固**薄路由、重引擎**的边界思想。
2. 掌握 Orchestrator 编排器定位：受控多‑Agent 总调度中心，**只做调度生命周期管理，不做任何业务研判**。
3. 读懂 InsightAgent、MediaAgent 双 Agent 运行骨架，分清输入、数据源、输出差异，理解二者任务级并发执行逻辑。
4. 掌握引擎层四大公共基础设施：内存事件总线、任务上下文 TaskContext、产物磁盘隔离目录、contracts 数据契约。
5. 理解`SECTION_READY`单维度完成事件，以及该事件如何驱动 Host 裁判 Agent 做维度配对研判。
6. 分清三类边界：Agent 业务逻辑、编排调度逻辑、底层基础设施。
7. 梳理完整链路：任务创建 → 双 Agent 并发执行 → 维度章节产出落盘 → 发布`SECTION_READY`事件。

## 1. 编排双 Agent 完整业务流程概览

### 完整调用链路

1. 前端提交舆情主题请求，请求到达 FastAPI Web 路由；路由仅做 HTTP 报文接收、Pydantic 参数校验，直接交给`ResearchService`。
2. `ResearchService`属于 Web 层 Service：完成入参校验、参数转换，**不执行 Agent、LLM 分析业务**，调用引擎层 Orchestrator 总调度入口。
3. Orchestrator 生成全局唯一`task_id`；初始化`TaskContext`任务上下文；创建`var/{task_id}`整套产物目录；**在任务业务执行前提前完成事件监听注册，规避内存事件总线无回放的 BUG**。
4. 使用`asyncio.gather()`实现**任务级并发，并行拉起 InsightAgent 私域 Agent 与 MediaAgent 公域 Agent**；两个 Agent 互相独立运行。
5. InsightAgent：读取 MySQL 社交 UGC 数据 + Milvus 向量库；按照 contracts 预定义**五维业务契约，维度串行处理**；每完成一个维度，章节写入磁盘产物目录，向事件总线发布`SECTION_READY(task_id, section_key, source="insight")`事件。
6. MediaAgent：调用外部网页搜索 API 获取新闻 PGC 资讯；同样遍历五维框架串行处理每个维度；每完成一个维度，章节落盘，发布`SECTION_READY(task_id, section_key, source="media")`事件。
7. 内存事件总线接收`SECTION_READY`事件，交给`SectionPairStore`维度配对器；配对规则：**同一个 task_id、同一个 section_key，必须同时收到 insight 与 media 来源两份 SECTION_READY 事件，才触发 HostAgent 该维度交叉研判**；缺少任意一方就持续等待，不会触发研判。
8. HostAgent、ReportEngine 依次执行；全部中间产物持久化保存在`var/{task_id}`目录；事件总线的轻量事件经由 SSE 转发给前端展示实时任务进度。

### 核心边界区分

- Web 层：只负责 HTTP 协议、参数校验、Service 转发；**不做检索、LLM、Agent 调度业务**。
- Orchestrator 编排器：只负责任务创建、上下文初始化、拉起 Agent 后台任务、事件监听注册；**不写任何舆情研判、证据召回、章节生成业务代码**。
- InsightAgent/MediaAgent：业务执行层，分别完成私域 / 公域证据召回、维度章节生成、产物落盘、发布`SECTION_READY`事件。
- HostAgent：消费 SECTION_READY 事件，做同维度公私域交叉研判。
- ReportEngine:  负责通过事件产物,获取基础信息,生成综合报告!
- 基础设施：事件总线、日志组件、产物 IO、contracts 契约，所有组件公用，不属于任意单个 Agent。

## 2. 引擎层公共基础设施

> 基础设施为 Orchestrator、InsightAgent、MediaAgent、HostAgent 共同复用，不属于任意业务 Agent。
>
> 本章基础设施顺序：统一日志组件 → contracts 统一数据契约 → 异步重试装饰器 → 内存事件总线。

### 知识点 1：统一日志组件 `engines/common/logger.py`

#### 业务背景

多任务、多 Agent 并发运行场景，如果每个 Agent 随意打印日志，不同 task_id、不同 role 日志完全混杂，无法快速过滤单一次任务完整运行记录。

#### 组件能力

1. 日志上下文注入：每条日志携带`task_id`、`agent_name(role)`；支持按角色、任务过滤日志。
2. 日志分级：debug /info/warning /error，区分调试、业务进度、告警、异常。
3. 双输出通道：控制台输出用于本地开发调试；磁盘文件日志持久化，线上排错。
4. 异常日志专用：`logger.exception()`，仅在 except 块内部调用，自动捕获完整异常堆栈。
5. 封装上下文管理器`route_logs_by_role(role)`，Agent 业务代码只调用`logger.info/warning/error`，**业务层完全不需要手动创建、销毁日志 handler**。

#### 源码核心片段

```python
from contextlib import contextmanager
from pathlib import Path
from loguru import logger
from engines.contracts.agent_rules import ROLE_KEY
from engines.contracts.settings import get_settings

@contextmanager
def route_logs_by_role(role: ROLE_KEY):
    log_handler_id = None
    settings = get_settings()
    LOG_DIR = Path(settings.LOG_DIR)
    with logger.contextualize(role=role):
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            handler_id = logger.add(
                str(LOG_DIR / f"{role}.log"),
                format=(
                    "{time:YYYY-MM-DD HH:mm:ss} | {level} | "
                    "[{extra[role]}] {name} - {message}"
                ),
                level="INFO",
                encoding="utf-8",
                rotation="1 MB",
                filter=lambda record: record["extra"].get("role") == role,
            )
            yield
        finally:
            if log_handler_id is not None:
                logger.remove(log_handler_id)
```

#### 使用方式（Orchestrator 编排器内部调用）

```
with route_logs_by_role(role):
    await agent_handler(...)
```

#### 上下文管理器核心原理

1. 进入with route_logs_by_role(role)块：
   - `logger.contextualize(role=role)`注入 extra 上下文，日志记录带上 role 标记；
   - `logger.add()`新增文件 sink handler，输出对应 role 日志文件；拿到 handler_id。
   - 执行到`yield`，函数暂停，把执行权交给 with 内部 Agent 业务代码。
2. with 内部执行业务：Agent 内部直接调用`logger.info()`等日志方法；日志会带上 role 标记，写入对应角色日志文件。
3. 退出 with 块，两种场景：
   - 场景 A：Agent 业务代码正常执行完毕；
   - 场景 B：Agent 执行中途抛出任意 Exception 异常；
   - 无论正常结束还是抛异常，都会进入 finally，执行`logger.remove(handler_id)`移除新增 handler，释放日志资源。

#### @contextmanager 装饰器时序

1. `@contextmanager`来自 Python 标准库`contextlib`，不需要第三方依赖；把普通生成器函数转为上下文管理器。
2. yield 是执行断点：**yield 前面代码是进入 with 块的初始化申请资源逻辑；yield 后面代码是离开 with 块的清理释放资源逻辑**。
3. with 内部业务代码运行在 yield 暂停的间隙；业务抛异常会回到 try，依然执行 finally 清理逻辑。

#### Loguru Sink 知识点

1. Sink 含义：日志输出通道；`logger.add()`新增一路输出通道，多路 sink 并行，不会覆盖原有 sink。
2. Sink 三大类型
   - 控制台流 sink：sys.stderr，本地调试、容器日志采集；
   - 文件 sink：日志持久化；支持 rotation 文件切割；filter 实现按 role 过滤日志；
   - 回调函数 sink：接收完整 record 对象，可以把日志转发事件总线、SSE 推送前端进度。
3. 关键参数
   - sink：输出目标，文件路径 /sys 流 /python 回调函数；
   - level：日志级别，处理大于等于该级别的日志；
   - filter：过滤 lambda 函数，record 是日志完整元数字典，返回 True 接收日志，False 丢弃日志；
   - format：字符串格式化模板；**只对文件、控制台 sink 生效；回调函数 sink 不使用 format，直接读取 record 字典**。

### 知识点 2：contracts 统一数据契约层

#### 模块定位

文件目录：`engines/contracts/`

> 契约层**只做 Pydantic 模型、枚举、常量定义，不写任何业务实现代码**；全项目所有模块共用同一套数据模型定义。

#### 契约包含内容

1. 角色枚举`ROLE_KEY`：insight / media / host / report；
2. 五维业务契约常量：5 个 section_key 枚举定义；
3. 证据对象契约：`EvidenceDocument`、`EvidenceRecord`、`RetrievalMeta`；
4. 任务上下文`TaskContext`Pydantic 模型；
5. 事件枚举`EventType`：`SECTION_READY`、`ROLE_PROGRESS`、`ROLE_ERROR`、`HOST_DISCUSSION_MESSAGE`；
6. settings 配置模型；
7. Agent 规则、提示词模板常量。

#### 契约层设计价值

1. 全项目统一数据结构；Insight、Media 输出章节严格遵守同一套五维 section_key，保证 Host 可以做同维度配对比对；
2. 模块之间传参全部使用 Pydantic 强类型对象；IDE 静态类型检查，提前发现字段错误；
3. 新增数据源 Agent，只要遵守已有 contracts 契约定义，HostAgent 几乎不需要修改代码即可接入；
4. 业务改动只修改契约层定义，不需要在各个 Agent 里面到处改字段。

### 知识点 3：异步重试装饰器

#### 业务背景

外部调用不稳定：Milvus 查询、Tavily/Anspire 公域搜索 API、LLM 接口，会出现网络抖动、429 限流、临时服务不可用。直接报错会直接中断整个 Agent 任务，需要自动重试。

#### 组件能力

1. 基于 tenacity 封装`@with_retry`异步装饰器；
2. 区分**可重试异常**：网络异常、连接超时、429 限流；遇到自动重试；
3. 区分**不可重试异常**：参数非法、鉴权失败、SQL 语法错误；直接抛出，禁止无限重试；
4. 设置最大重试次数、重试间隔；**防止无限重试打爆第三方 API 配额**。

#### 使用位置

- MediaAgent 公域搜索调用；
- InsightAgent Milvus 向量库查询；
- LLMClient 大模型接口调用。

### 知识点 4：内存 Pub/Sub 事件总线 `engines/common/events.py`

#### 组件定位

进程内内存发布‑订阅组件；**仅单 uvicorn 进程内生效，不支持分布式多实例**；实现 Agent 之间解耦，Agent 之间禁止直接函数调用。

#### 核心数据结构

```
_subscribers: defaultdict[EventType, list[Callable[[EventType, dict[str, Any]], None]]]
# key：EventType事件枚举
# value：该事件类型全部订阅回调函数列表
```

#### 三大核心 API

1. `subscribe(event_type, callback)`：注册订阅回调；**必须事件发布之前完成注册**；
2. `unsubscribe(event_type, callback)`：取消订阅，防止内存泄漏；
3. `publish(event_type, payload)`：发布事件；**同步串行遍历全部 callback 执行回调函数**。

#### 本项目事件清单

| 事件枚举                  | 发布方                    | 订阅方                          | payload 核心字段                             |
| :------------------------ | :------------------------ | :------------------------------ | :------------------------------------------- |
| `SECTION_READY`           | InsightAgent / MediaAgent | SectionReadyListener(HostAgent) | task_id, role, section_key, report_file_path |
| `ROLE_PROGRESS`           | InsightAgent / MediaAgent | SSE 事件转发                    | task_id, role, progress_msg                  |
| `ROLE_ERROR`              | InsightAgent / MediaAgent | SSE 事件转发                    | task_id, role, error_msg                     |
| `HOST_DISCUSSION_MESSAGE` | HostAgent                 | SSE 事件转发                    | task_id, source, section_key, content        |

## 3. Orchestrator 编排器详解

文件路径：`engines/orchestration/agent_orchestrator.py`

### 知识点 5：Orchestrator 编排器定位

1. Orchestrator 是受控多‑Agent 总调度中心；**不做证据召回、不做 LLM 研判、不写章节生成业务**；
2. 职责清单:
   - 生成全局唯一 task_id；
   - 初始化`TaskContext`任务上下文对象；
   - 创建`var/{task_id}`完整产物目录；
   - **提前注册事件总线监听（规避事件丢失 BUG）**；
   - 遍历注册 Agent 角色，构造协程对象；
   - 调用`research_task_manager.submit_task()`把 Agent 协程提交 asyncio 后台任务；
   - 使用`asyncio.gather()`实现 InsightAgent、MediaAgent**任务级并发执行**；
   - Agent 执行切面：`with route_logs_by_role(role)`注入日志上下文；try‑except 捕获单个 Agent 全部异常，只打印日志、发布`ROLE_ERROR`事件，**禁止 raise 向上抛出异常，避免摧毁整个 asyncio 事件循环**。

### 知识点 6：research_task_manager 任务管理器

文件路径：`engines/common/research_tasks.py`

> 区分两个概念：**业务任务记录 ResearchTask vs asyncio 底层 Task 协程任务**

1. `ResearchTask`：业务任务记录 Pydantic 模型；保存 task_id、query、任务状态、创建时间；内存维护任务业务元信息。
2. `asyncio.Task`：asyncio 底层对象；把 coroutine 协程对象丢进事件循环，后台真正调度执行代码。

#### 核心方法`submit_task(coroutine)`

```python
def submit_task(self, coroutine):
    task = asyncio.create_task(coroutine)
    self._running_tasks.add(task)
    return task
```

#### 高频踩坑：coroutine 协程对象 vs asyncio.Task

1. `async def func():`调用函数得到**coroutine 协程对象**，此时代码完全没有执行，只是一份待执行计划。
2. `asyncio.create_task(coro)`：把协程对象交给事件循环，生成`asyncio.Task`，开始后台执行。
3. 任务状态生命周期

```
CREATED` → `RUNNING` → `FINISHED` / `FAILED
```

#### 任务管理器局限

1. 当前任务元数据存储在内存；uvicorn 服务重启，全部任务记录丢失，**没有断点恢复能力**；
2. 后台 Task 抛出的异常**不会进入 FastAPI 全局异常处理器**；必须在 Agent 执行切面就地 try‑except 捕获；
3. 后续优化：把 ResearchTask 业务元信息持久化 MySQL，实现服务重启任务状态恢复。

#### 协程相关方法

| 方法                                                   | 作用                                                         |
| ------------------------------------------------------ | ------------------------------------------------------------ |
| `asyncio.create_task(coro)`                            | 创建 Task，提交到事件循环后台执行（项目任务管理器核心）      |
| `await asyncio.sleep(n)`                               | 协程版休眠，主动让出事件循环，**不阻塞线程**                 |
| `await asyncio.gather(*coros, return_exceptions=True)` | 并发批量等待多个协程 / Task，收集全部结果；`return_exceptions=True` 捕获异常不中断整体等待 |
| `asyncio.run(main_coro)`                               | **程序入口**：新建事件循环，执行主协程，协程结束自动关闭循环；**整个程序只能调用一次** |
| `task.cancel()`                                        | 给 Task 发送取消标记，不是立刻杀死；任务执行到下一个`await`时抛出`CancelledError` |
| `task.add_done_callback(callback)`                     | Task 结束后自动执行回调（咱们任务管理器用来自动清理集合，防止内存泄漏） |
| `asyncio.get_running_loop()`                           | 获取**当前正在运行**的事件循环；跨线程提交任务时会用到       |

### 知识点 7：Langraph Context 任务上下文

`TaskContext` Pydantic 模型，单次舆情任务全局上下文，贯穿整个任务全部组件。

#### 字段

- task_id：全局唯一任务 UUID；
- query：用户原始舆情查询主题；
- output_root：该任务产物根目录`var/{task_id}`；
- llm_client：LLM 客户端实例；根据 role 读取对应模型配置；
- progress_callback：进度回调，用于发布`ROLE_PROGRESS`事件；

#### 作用

1. 统一保存一次任务全局公共信息；各个 Agent、节点不需要到处传零散参数；
2. 统一产物根目录，所有 Agent 读取 output_root 拼接子目录；禁止业务硬编码`var/`字符串；
3. 传递 LLMClient 实例，保证同一个任务内 LLM 配置统一；

## 4. InsightAgent 私域 Agent 骨架

文件路径：`engines/insight_agent/`

### 知识点 8：InsightAgent 业务定位

> 私域 UGC 舆情研究员；数据源 MySQL 微博 / 抖音帖子评论四张 UGC 业务表 + Milvus 向量库；
>
> 输出：按照五维契约生成私域维度章节、evidences.json 证据文件；每完成一个维度发布`SECTION_READY(source=insight)`事件。

### InsightAgent 内部 LangGraph DAG 流水线

```
证据召回(MySQL关键词 + Milvus BGE‑M3稠密稀疏混合召回)
    ↓
证据清洗重排节点（去重、过滤低质证据、RRF截断top‑N证据）
    ↓
维度路由节点（把证据集合分发到5个业务维度）
    ↓
section_summary章节生成节点（逐维度基于证据生成章节正文，强制引用证据编号）
    ↓
产物IO落盘md章节 + evidences.json
    ↓
publish SECTION_READY事件
```

### 核心业务约束

1. 证据先行原则：章节生成必须引用证据编号`[证据1]`；区分事实、用户观点、分析；证据不足必须写明证据缺口，禁止编造内容；
2. 离线在线 Embedding 隔离：**文档批量向量化全部离线脚本执行；在线 web 任务只对用户 query 做 Embedding，禁止批量编码文档，防止阻塞 uvicorn 事件循环**；
3. doc_id 复合主键：`platform:source_table:mysql_pk`，解决四张业务表自增 id 冲突，证据溯源；
4. 每完成**单个维度就发布 SECTION_READY 事件；不需要等待全部 5 个维度执行完毕**。

## 5. MediaAgent 公域 Agent 骨架

文件路径：`engines/media_agent/`

### 知识点 9：MediaAgent 业务定位

> 公域 PGC 新闻研究员；数据源 Anspire / Tavily 网页搜索 API；
>
> 输出：和 InsightAgent**严格对齐五维契约**的公域章节、evidences.json；每完成一个维度发布`SECTION_READY(source=media)`事件。

### MediaAgent 内部 LangGraph DAG 流水线

```
分维度Query规划节点（针对五维每个维度生成多组检索query）
    ↓
公域网页搜索（tenacity重试处理429、网络抖动）
    ↓
网页正文抽取（过滤导航栏、广告、页脚噪声，提取干净新闻正文作为证据）
    ↓
分维度章节生成节点
    ↓
产物IO落盘md章节 + evidences.json
    ↓
publish SECTION_READY事件
```

### 核心业务约束

1. 五维契约强制对齐 InsightAgent；就算搜索不到证据，也要输出证据不足章节，禁止跳过维度；
   - 跳过维度 BUG：SectionPairStore 会永久等待该维度的 SECTION_READY 事件，HostAgent 静默卡死，无 ERROR 日志。
2. 网页抽取必须过滤 HTML 噪声；广告导航混入证据，LLM 会基于噪声生成错误章节。
3. 搜索调用加 tenacity 异步重试，设置最大重试次数，避免无限重试打爆 API 配额。

## 6. SECTION_READY 事件业务含义

### 知识点 10：SECTION_READY 事件

1. 触发时机：InsightAgent / MediaAgent**完成单个 section_key 维度章节，产物已经完整写入磁盘之后，才发布 SECTION_READY 事件**。
2. payload 只携带元数据：`task_id`、`role(source)`、`section_key`、产物文件路径；**事件 payload 不携带章节正文**；Host 收到事件后根据文件路径读取磁盘 md 章节。
3. 事件作用：通知 HostAgent 的 SectionPairStore：某一个角色的某一个维度章节已经就绪。
4. 配对逻辑：`(task_id, section_key)`作为配对 key；必须同时收到 insight、media 两份 SECTION_READY，才触发该维度 Host 研判；只收到其中一份就继续等待另一半事件。

### 业务收益

实现**流水线增量研判**：不需要 Insight、Media 把全部 5 个维度全部跑完；同一个维度公私域两份就绪就立刻启动研判，有效降低整体任务耗时，提升系统吞吐。

## 7. 第二天课后自测题

1. 简述从前端 POST `/api/research`到双 Agent 开始执行完整调用链路；说明 Web 层 Service、Orchestrator 各自职责边界。
2. 统一日志组件`route_logs_by_role`上下文管理器执行时序；为什么退出 with 必须 remove handler；忘记 remove 会出现什么现象？
3. Loguru 三种 Sink 分别是什么？filter 参数作用；为什么 format 字符串不能调用 dict`.get()`方法？
4. contracts 契约层定位；为什么业务禁止硬编码 section_key 字符串，必须引用枚举常量？
5. tenacity 重试装饰器需要区分可重试 / 不可重试异常，并且设置最大重试次数，原因是什么？
6. 内存事件总线 publish 是同步串行回调，callback 回调里面为什么不能跑 LLM、IO 耗时业务；正确处理方案是什么？
7. 内存事件总线没有事件回放，会引发什么线上 BUG，该如何规避？
8. 区分`ResearchTask业务任务记录`和`asyncio.Task底层协程任务`；`TypeError: a coroutine was expected, got None`报错根因与修复方案？
9. Orchestrator 使用`asyncio.gather()`并发 InsightAgent、MediaAgent；双 Agent 并发是什么并发（asyncio 协程并发，不是多进程并行）。
10. InsightAgent 和 MediaAgent 数据源、产出有什么异同点？MediaAgent 如果跳过某一个维度会产生什么后果？
11. SECTION_READY 事件 payload 为什么不能携带完整章节正文？Host 拿到 SECTION_READY 之后如何获取章节内容？