# 尚舆｜受控式多‑Agent 舆情研判系统 项目总结

## 目录

[项目简介](#1-项目简介)

[核心概念：受控多‑Agent vs 自主多‑Agent](#2-核心概念受控多-agent-vs-自主多-agent)

[业务能力 & 五维业务契约](#3-业务能力--五维业务契约)

[系统整体架构与业务时序](#4-系统整体架构与业务时序)

[四大核心 Agent 组件详解](#5-四大核心agent组件详解)

[公共基础设施工程模块](#6-公共基础设施工程模块)

[完整技术栈](#7-完整技术栈)

[架构设计亮点](#8-架构设计亮点)

[现存局限性 & 后续迭代规划](#9-现存局限性--后续迭代规划)

[项目学习收获](#10-项目学习收获)

[答辩 / 讲课 / 面试模拟提问题库](#11-答辩--讲课--面试模拟提问题库)

[简历项目描述三套可复用模板](#12-简历项目描述三套可复用模板)

------

# 1. 项目简介

**项目名称：尚舆 — 受控式多‑Agent 舆情研判系统**

> 项目定位：面向政企舆情分析场景，一套**Constrained Multi‑Agent 受控多 Agent 舆情研判平台**。
>
> 区别于 CrewAI/DeepAgents这类自主式 多Agent，本项目坚持**证据先行、流程预定义、产物可复现、全链路审计留痕**，解决大模型自由生成带来幻觉、证据溯源缺失、结果不稳定等政企业务痛点。

**业务背景痛点**

1. 直接让大模型一次性输出舆情报告：幻觉严重，结论无法溯源原始证据，无法满足政企审计复核要求；
2. 自主式多 Agent（AutoGPT/CrewAI）：Agent 运行时动态规划流程，输出不稳定，步骤不可复现；
3. 舆情研判需要双源数据交叉比对：
   - 私域 UGC(Generated Content)：抖音、微博普通用户帖子评论，代表民间真实观点情绪；
   - 公域 PGC(Generated Content)：新闻媒体、公开网页报道，代表官方、媒体视角；
4. 业务诉求：**先检索原始证据 → 分固定维度产出章节 → 公私域交叉研判 → 生成可溯源综合报告**。

**业务完整流程简述**

1. 用户输入舆情主题，提交异步研究任务，接口立刻返回`task_id`；
2. Orchestrator 总调度并行启动`InsightAgent(私域)`、`MediaAgent(公域)`后台协程；
3. 两个 Agent 分别完成证据召回，按照**统一五维分析框架**生成标准化章节；**每完成一个维度，发布`SECTION_READY`章节就绪事件**；
4. `HostAgent（主持人裁判Agent）`订阅事件总线，`SectionPairStore`做维度配对：**同一个 task_id + 同一个维度，公私域两份章节全部就绪，立刻触发该维度交叉研判，不需要等待全部任务跑完**；
5. HostAgent 输出共识、分歧、证据完备度、风险等级，对外推送`HOST_DISCUSSION_MESSAGE`研判事件；SSE 长连接实时推送前端；
6. 全部维度研判完成后，ReportEngine 读取磁盘全部中间产物，模板渲染输出 Markdown、HTML 双版本研判报告。
7. 全链路中间产物、日志全部落盘`var/{task_id}`目录，支持事后复盘人工复核。

# 2. 核心概念：受控多‑Agent vs 自主多‑Agent

| 对比维度   | 受控多‑Agent（本项目尚舆）                                   | 自主多‑Agent (CrewAI/AutoGPT)            |
| :--------- | :----------------------------------------------------------- | :--------------------------------------- |
| 流程编排   | LangGraph 预定义 DAG 固定工作流，步骤预先约束                | LLM 运行时动态规划任务路径，流程不固定   |
| Agent 权限 | 职责强隔离，工具边界写死；Insight 只私域、Media 只公域、Host 只研判，禁止越权 | Agent 工具完全开放，运行时自主选择工具   |
| 输出契约   | **N 维业务契约（本项目五维分析框架）**，强制统一输出结构，章节固定 | 无强制契约，自由文本输出，章节随机变化   |
| 证据规则   | **证据先行**，所有 LLM 分析必须基于检索得到原始证据，禁止编造事实 | 目标优先，证据约束弱，容易幻觉           |
| Agent 通信 | 内存事件总线 + 结构化磁盘产物通信，不使用自然语言对话        | Agent 之间自然语言对话协商               |
| 可复现审计 | 全链路中间产物落盘，每一条结论绑定原始证据，支持复盘复核     | 中间过程不可控，很难审计复现             |
| 适用场景   | 舆情、风控、法务、供应链，**多源冲突证据 + 审计留痕**        | 开放式调研、创意生成、原型开发草稿类任务 |

------

# 3. 业务能力 & 五维业务契约(限制模型数据格式)

**多AGENTS系统核心能力:**

1. 异步舆情任务提交，FastAPI REST 接口，任务后台协程运行，接口快速返回 task_id；
2. **InsightAgent 私域智能体**：MySQL 关键词召回 + Milvus+BGE‑M3 稠密稀疏混合向量召回，五维章节产出；
3. **MediaAgent 公域智能体**：Anspire/Tavily 公域网页搜索，产出对齐五维标准化章节；
4. **HostAgent 主持人裁判 Agent**：事件驱动流水线交叉研判，输出共识、分歧、证据完备度、风险定级；
5. **ReportEngine 报告渲染引擎**：只读磁盘中间产物，模板组装，LLM 仅做行文润色，**禁止修改 Host 已经产出事实结论**，输出 md/html 报告；
6. SSE 长连接实时推送任务进度、Host 研判讨论事件利用前端轮询进行实时更新；
7. 产物隔离持久化：`var/{task_id}`每个任务独立目录；日志按角色分文件存储（insight.log/media.log/host.log）；
8. 统一 LLM 客户端、异步重试、全局异常捕获、配置管理整套工程底座。

五维契约是整套系统的基石**：InsightAgent、MediaAgent**必须完整产出全部 5 个维度；哪怕该维度证据不足，也要输出证据不足说明，禁止跳过章节。

> 目的：保证 HostAgent 可以**同维度做公私域材料比对，避免拿苹果对比橘子**。

| 维度名称       | Agent 产出内容                             | HostAgent 研判动作                               |
| :------------- | :----------------------------------------- | :----------------------------------------------- |
| 事件背景与概览 | 事件起因、完整时间线、基础客观事实         | 比对公私域事实描述，识别事实冲突，评估背景完备度 |
| 舆情热度与传播 | 热度时序、传播关键节点、扩散平台           | 对比私域传播数据与公域报道热度，识别传播认知差异 |
| 公众情感与观点 | 主流情绪倾向、支持 / 反对 / 中立代表性观点 | 归纳公私域观点共识；提炼分歧点，识别极端观点     |
| 平台与群体差异 | 不同平台、不同用户群体观点表达差异         | 比对公私域群体结论差异，分析差异形成原因         |
| 深层原因与影响 | 事件背后驱动因素、潜在社会影响、衍生风险   | 综合双源证据评估风险等级，评估证据支撑强度       |

------

# 4. 系统整体架构与业务时序

**五层系统架构**

```
┌───────────────┐ 前端Vue3
│    front/     │ 任务提交、SSE进度展示、报告预览下载
└───────┬───────┘
        │ HTTP / SSE
┌───────────────┐ Web接入层 app/ FastAPI（薄路由，重引擎！）
│      app/     │ REST接口、SSE接口、依赖注入、全局异常处理器
└───────┬───────┘
        │ 业务调用
┌────────────────────────────────────┐ 核心引擎层 engines/（全部业务逻辑）
│ contracts       契约层（Pydantic/dataclass模型、五维、证据、角色元数据，只定义无业务） │
│ common          公共底座：事件总线、LLMClient、重试、日志、产物IO工具 │
│ orchestration   Orchestrator任务总调度 │
│ insight_agent   私域检索Agent │
│ media_agent     公域检索Agent │
│ host_agent      Host裁判LangGraph研判Agent │
│ report_engine   报告渲染引擎 │
└──────────┬─────────────────────────┘
           │
┌──────────▼─────────────────────────┐ 数据层
│ MySQL        抖音微博UGC爬虫原始数据 │
│ Milvus       BGE‑M3向量库，混合检索 │
│ 第三方API    Anspire / Tavily公域搜索 │
│ 本地文件var/ 任务中间产物、报告、日志 │
└─────────────────────────────────────┘
```

![image-20260918111351373](assets/image-20260918111351373.png)

**两大通信设计：事件负责通知，文件负责完整产物**

1. **内存事件总线 (Pub/Sub)**：只传递轻量元数据通知，**不传递大体积章节正文**
   - `SECTION_READY`：章节维度完成通知；
   - `HOST_DISCUSSION_MESSAGE`：Host 研判讨论消息；
   - `ROLE_PROGRESS` / `ROLE_RESULT` / `ROLE_ERROR`：角色进度、完成、异常事件。
2. **磁盘文件产物**：完整章节、evidence 证据 json、host judgements.json、报告 md/html 全部落盘`var/{task_id}`；事件只通知 “产物写完了”，业务读取完整内容读磁盘。

**后台异步任务核心模型**

1. research_task_manager任务管理器，两层任务模型
   - `ResearchTask`：业务任务记录，保存 query、task_id；
   - `asyncio.Task`：asyncio 底层协程任务集合，管理后台任务生命周期；
2. Orchestrator 关键点：只构造协程对象 coroutine，禁止提前 await(避免阻塞)
   - `coro = self._execute_research_task(task_id,role,query)`，**仅获取协程对象，交给 submit_task → create_task 丢入事件循环后台调度**；
3. HTTP 提交任务后立刻返回 task_id，LLM、检索全部后台协程执行，不阻塞 HTTP 连接；
4. Agent 异常在切面`try‑except`捕获，仅打印日志，**禁止向上 raise，防止单个 Agent 异常摧毁整个 asyncio 事件循环**。

------

# 5. 四大核心 Agent 组件详解

## 5.1 InsightAgent｜私域舆情智能体

> 数据源：MySQL（抖音、微博主帖 + 评论四张业务表） + Milvus 向量库

### 双通道证据召回

1. MySQL 关键词召回
   - 使用`UNION ALL`合并四张舆情表，**禁止 UNION（全局去重，性能灾难）**；
   - 缺失字段统一补 0，保证四张表 SELECT 字段顺序、别名完全对齐；
   - 热度权重：`分享×5，评论×4，回复×3，收藏×2，点赞×1`；
   - SQL 参数绑定防注入，`%`放在参数值，禁止 f‑string 拼接 SQL。
2. Milvus BGE‑M3 混合向量召回
   - BGE‑M3 同时输出 dense 稠密向量（语义）+ sparse 稀疏向量（词法）；
   - 两路检索结果使用**RRFRanker 排名融合**，**禁止直接相加分数（值域不一致）**；
3. 统一证据契约
   - `EvidenceDocument`原始文档本体；`doc_id = f"{platform}:{source_table}:{mysql_primary_key}"`解决多表自增主键冲突；
   - `EvidenceRecord = EvidenceDocument + RetrievalMeta`，全系统流转标准证据对象；
4. 离线在线严格隔离
   - 离线同步脚本：读取 MySQL 全量数据 → BGE‑M3 向量化 → upsert 写入 Milvus；
   - **在线 Web 任务禁止批量文档向量化！在线仅对用户 query 做向量化，避免阻塞 uvicorn 事件循环。**

证据召回 → 证据清洗重排 → 维度路由 → 逐维度生成章节正文 → 落盘 md → 发布`SECTION_READY`事件；**产出一个维度就发事件，不用等待全部五个维度完成**。

## 5.2 MediaAgent｜公域舆情智能体

1. 数据源：Anspire / Tavily 第三方网页搜索 API，抓取新闻、媒体 PGC 网页报道；
2. 通过配置不同参数形成三种不同的搜索策略,更加匹配问题+章节内容搜索;
3. 采用异步请求架构httpx和对应异步客户端进行请求,避免同步io阻塞;
4. 严格对齐**五维业务契约**，输出和 InsightAgent 结构完全一致的五个维度章节；
5. 流水线：生成多维度检索 Query → 调用公域搜索 → 网页证据抽取 → 分维度章节生成 → 磁盘落盘 → 发布`SECTION_READY`事件；

> 业务区分：Insight 看普通用户 UGC 民间观点；Media 看媒体、官方 PGC 事件事实报道。

## 5.3 HostAgent｜主持人裁判 Agent项目核心创新

> HostAgent**不做原始信息检索！只消费上游已经产出的章节证据做交叉研判**

1. `SectionReadyListener`订阅`SECTION_READY`事件；
2. 事件总线回调是同步函数，**回调内禁止执行 LLM、IO 等耗时业务**；使用`asyncio.Queue`把事件入队，后台协程`_process_events()`串行消费队列；
3. `SectionPairStore`配对组件：key=`(task_id,section_key)`，等待**Insight+Media 同一个维度两份章节全部到达，才触发该维度研判**，实现流水线处理，不用等完整报告全部生成；
4. Host 内部 LangGraph：读取公私域同维度章节 → 归纳共识 → 识别事实分歧 → 证据完备度评估 → 风险定级；
5. 产物：
   - 磁盘`judgements.json`结构化研判结果（共识、分歧、证据评估、风险等级）；
   - 发布`HOST_DISCUSSION_MESSAGE`事件，SSE 实时推送给前端展示研判对话；
6. **HostState 内存快照裁剪优化**：内存只保留`task_id、section_pair_store、judgements`；`discussion_events`、`section_judgement`属于瞬时产物，**不持久存入内存快照，防止长时间运行内存膨胀**。

## 5.4 ReportEngine｜报告渲染引擎

> 定位：**不是 Agent，是后处理组装引擎，严禁做事实推理**

1. 输入全部来自磁盘已经落盘产物：insight 报告、media 报告、host judgements.json；
2. 按照业务模板填充各个维度板块；
3. LLM 仅做行文轻度润色，**严禁修改 Host 已经产出的共识、分歧、风险结论，禁止二次推理改写业务事实**；
4. 输出`report.md`、`report.html`两份报告文件。
5. 前端利用接口直接查询,进行返回结果查询!

------

# 6. 公共基础设施工程模块

## 6.1 LLMClient 统一模型客户端 `engines/common/llm.py`

1. 根据`role`角色自动读取`.env`配置；insight/media/host/report 各自独立一套模型 key/base_url；

2. 对外两套接口：

   - `generate_text()`：普通文本生成；
   - `generate_object()`：结构化输出，返回 Pydantic 校验后的对象；

3. 三种结构化输出方案对比

   | 方案             | 说明                                           | 约束强度 | 兼容性                                |
   | :--------------- | :--------------------------------------------- | :------- | :------------------------------------ |
   | json_schema      | 服务端原生结构化约束                           | 最强     | 部分模型不支持（DeepSeek‑chat 等）    |
   | function_calling | 伪装工具调用，本项目兜底方案                   | 中等     | 绝大多数支持 function call 模型都可用 |
   | json_mode        | 仅保证返回合法 JSON 字符串，字段靠 prompt 诱导 | 最弱     | 几乎全部模型支持                      |

4. 厂商兼容适配：Kimi 开启 thinking 思考模式会污染 JSON 结构化输出；结构化调用强制关闭 thinking；

5. 叠加`@with_retry`异步重试装饰器：处理 LLM、搜索 API 网络抖动、429 限流；区分可重试 / 不可重试异常。

## 6.2 Loguru 日志系统 `route_logs_by_role` 上下文管理器

1. 功能：进入`with`上下文注入`extra={"role":"insight"}`，动态新增文件 handler，日志分流写入`insight.log/media.log`；退出 with 自动 remove handler，防止 handler 残留造成日志重复打印。
2. 方式host模块没有进行role传入：
   - 文件 handler 增加 filter 过滤，保证进入该文件的日志一定带有对应 role，文件模板可以安全写`{extra[role]}`；
   - **全局控制台 handler 改用自定义 Python 回调 sink，在代码中使用`.get("role","global")`做兜底，不要在 format 字符串调用方法**。

## 6.3 内存事件总线 Pub/Sub

> 文件位置：`engines/common/events.py`

### 6.3.1 组件定位

本项目自研**进程内内存型发布‑订阅事件总线**，作为系统内部模块解耦的核心基础设施。

> 核心目标：实现 Agent 之间**零直接函数调用**，发布者不需要感知谁是订阅者；新增、删除订阅方不需要修改发布方业务代码。

- 适用：进程内部不同组件之间传递**轻量事件元数据**；
- 不适合：传输大体积业务正文（完整章节、大证据列表）；大体积原始产物统一写入磁盘，事件只传递 “产物已经生成” 的通知；
- 不支持分布式多实例、服务重启数据丢失、没有事件回放、没有持久化；仅单实例 uvicorn 进程内生效。

### 6.3.2 核心数据结构

内存 Pub/Sub 事件总线完整细化讲解

```python
from typing import Callable, Any
from collections import defaultdict
from enum import Enum

class EventType(Enum):
    SECTION_READY = "SECTION_READY"
    ROLE_PROGRESS = "ROLE_PROGRESS"
    ROLE_RESULT = "ROLE_RESULT"
    ROLE_ERROR = "ROLE_ERROR"
    HOST_DISCUSSION_MESSAGE = "HOST_DISCUSSION_MESSAGE"

# key：事件枚举EventType
# value：该事件类型注册的全部回调函数对象列表
_subscribers: defaultdict[EventType, list[Callable[[EventType, dict[str, Any]], None]]] = defaultdict(list)
```

三大基础 API函数

```python
def subscribe(event_type: EventType, callback: Callable[[EventType, dict[str, Any]], None]) -> None:
    """注册事件回调，必须在publish发布事件之前调用"""
    _subscribers[event_type].append(callback)


def unsubscribe(event_type: EventType, callback: Callable[[EventType, dict[str, Any]], None]) -> None:
    """取消订阅，移除回调，防止内存泄漏、同一个callback重复执行多次"""
    if callback in _subscribers[event_type]:
        _subscribers[event_type].remove(callback)


def publish(event_type: EventType, payload: dict[str, Any]) -> None:
    """发布事件：同步串行调用该事件下全部注册回调"""
    callback_list = _subscribers[event_type]
    for cb in callback_list:
        try:
            # 同步直接调用回调函数，串行执行！！
            cb(event_type, payload)
        except Exception as e:
            # 单个callback异常隔离，一个回调报错，不能打断其余订阅者
            logger.exception(f"事件总线回调执行异常 callback={cb.__name__}, event={event_type}")
            continue
```

重点特性: 

1. subscribe(event_type, callback)`：注册订阅回调，把回调函数对象存入对应事件的列表；**必须在事件 publish 之前完成注册**。
2. `unsubscribe(event_type, callback)`：取消订阅，从列表移除 callback，防止内存泄漏、重复触发。
3. publish(event_type: EventType, payload: dict[str, Any])：发布事件。

   - 遍历该事件下全部注册的 callback；
   - **同步串行依次调用每一个回调函数**。




### 6.3.3 项目全部事件：事件类型、发布方、订阅方

| 事件类型 EventType        | 发布方（哪里调用 publish）                                   | 订阅方（哪里 subscribe 注册回调）        | payload 核心字段                                             | 数据流向【模块 A → 事件总线 → 模块 B】                      |
| :------------------------ | :----------------------------------------------------------- | :--------------------------------------- | :----------------------------------------------------------- | :---------------------------------------------------------- |
| `SECTION_READY`           | InsightAgent / MediaAgent，每写完一个维度章节总结section_summary之后 publish | SectionReadyListener（HostAgent 监听器） | task_id、role(insight/media)、section_key、report_file_path  | InsightAgent/MediaAgent → 事件总线 → HostAgent 主持人监听器 |
| `ROLE_PROGRESS`           | InsightAgent/MediaAgent 的  每个节点都会触发! orchestrator中也会触发起始0进度! | SSE 事件转发服务                         | task_id、role、progress_msg 进度文本                         | Agent → 事件总线 → SSE 模块 → 前端浏览器                    |
| `ROLE_RESULT`             | InsightAgent/MediaAgent 执行完成节点                         | SSE 事件转发服务                         | task_id、role、status                                        | Agent → 事件总线 → SSE → 前端                               |
| `ROLE_ERROR`              | Agent 切面 try‑except 捕获异常的时候 publish                 | SSE 事件转发服务                         | task_id、role、error_msg 错误信息                            | Agent 异常捕获切面 → 事件总线 → SSE → 前端展示错误          |
| `HOST_DISCUSSION_MESSAGE` | HostAgent `publish_discussion_event_node`研判节点            | SSE 事件转发服务                         | task_id、source=host、section_key、content 研判 markdown 文本 | HostAgent → 事件总线 → SSE 模块 → 前端浏览器                |

### 6.3.4 内存事件总线的短板 & 后续升级方案

**当前内存总线短板**

1. **仅单进程有效**：uvicorn 多 worker、多实例部署完全失效；不同 worker 进程事件互相隔离；
2. **无持久化**：服务重启，全部内存订阅、未消费事件全部丢失；正在运行的任务全部中断；
3. **无事件回放**：晚注册的订阅者拿不到历史事件；
5. **没有消息确认机制**：队列消费者崩溃，事件直接丢失。

**生产环境升级方案**: 替换内存事件总线为外部中间件 RabbitMQ / Kafka：

1. 事件持久化磁盘，服务重启可以恢复未消费消息；
2. 支持多实例多 worker 分布式部署；
3. 支持消息 ack、死信队列、重试机制；
4. 支持事件回放；

> 改造注意：业务层「同步回调→asyncio 队列消费」的业务解耦逻辑依然可以保留，只替换底层 publish/subscribe 存储介质。

## 6.4 产物 IO 工具 `common/reports.py`

> 文件位置：`engines/common/reports.py`

### 6.4.1 组件定位

整套系统**唯一统一的产物读写基础设施**；所有 Agent（Insight/Media/Host/ReportEngine）全部使用本模块读写任务产物；**业务代码禁止手写硬编码`var/{task_id}/insight/report.md`这类路径字符串**。

**设计动机**

1. 统一路径规则：所有任务产物根目录来自配置文件`.env`中`RUNTIME_DIR`；默认值`./var`；部署的时候可以通过修改环境变量整体迁移产物目录，不需要全局搜索替换代码路径字符串。
2. 目录隔离规范：{RUNTIME_DIR}/{task_id}/{role}/
   - task_id：每一次舆情任务独立根目录；
   - role：`insight` / `media` / `host` / `report`不同角色产物子目录；
3. 自动目录创建：写文件之前自动递归创建父目录`parents=True, exist_ok=True`；并发多任务场景，不会因为目录不存在抛出`FileNotFoundError`。
4. 统一编码：全部文件读写强制`utf‑8`编码；Windows/Linux 跨平台不会出现中文乱码。
5. 统一返回 Path 对象：方便上层做日志打印、文件存在判断、读取文件。

### 6.4.2 对外两个核心 API

#### ① `get_output_dir(task_id: str, role: ROLE_KEY) -> str`

> 根据 task_id 与角色，生成该角色产物目录绝对路径。

```python
def get_output_dir(task_id: str, role: ROLE_KEY) -> str:
    runtime_base = Path(get_settings().RUNTIME_DIR)
    output_path = runtime_base / task_id / role
    return str(output_path)
```

#### ② `save_report(output_dir: str | Path, filename: str, content: str) -> Path`

> 把字符串内容写入指定目录的文件；自动创建父目录，固定 utf‑8；返回写入完成的 Path 对象。

- 适用文件：`report.md`、`evidences.json`、`judgements.json`、章节片段 md；
- 注意：**只负责文本文件写入；二进制文件（图片、docx）不在此工具覆盖范围**。

```
def save_report(output_dir: str | Path, filename: str, content: str) -> Path:
    target_path = Path(output_dir) / filename
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(content, encoding="utf‑8")
    return target_path
```

### 6.4.3 系统全部产物目录完整规范示例

```python
var/
└── d995e535d854463abbb79cc2b4801b71/   # task_id任务根目录
    ├── insight/                         # 私域Agent产物
    │   ├── report.md                    # 私域完整五维章节报告
    │   └── evidences.json               # 私域召回原始证据集合
    ├── media/                           # 公域Agent产物
    │   ├── report.md                     # 公域完整五维章节报告
    │   └── evidences.json                # 公域网页证据
    ├── host/                            # Host裁判Agent产物
    │   └── judgements.json               # 每一个维度结构化研判结果（共识、分歧、风险、证据评估）
    └── reports/                          # ReportEngine最终报告产物
        ├── report.md
        └── report.html
```

### 6.4.4 业务读取产物的标准写法

读取某个任务 insight 报告：

```python
output_dir = get_output_dir(task_id, "insight")
report_path = Path(output_dir) / "report.md"
if report_path.exists():
    md_text = report_path.read_text(encoding="utf‑8")
```

## 6.5 FastAPI 全局异常处理器

```pyThon
app/exceptions/exception_handlers.py

def register_exception_handlers(app: FastAPI) -> None:
    """
    全局异常处理器注册入口
    将Python语义异常映射成标准HTTP JSON响应；
    业务层只需要raise对应异常，不需要到处写try‑except。
    """

    @app.exception_handler(LookupError) # 处理哪个异常
    async def handle_missing_resource(_request: Request, exc: LookupError) -> JSONResponse:
        # 函数必须是两个参数 参数1: 正常的请求对象  参数2: 异常对象
        # 打印日志
        """资源不存在异常，映射404"""
        return JSONResponse(
            status_code=404, # 200 http协议的响应状态
            content={"detail": str(exc)}  # content => json -> {code:101}
        )
......
```

- 业务异常映射 HTTP 状态码：`ValueError →400`、`LookupError→404`、`RuntimeError→409`；未知异常兜底 500；
- 后端完整记录异常堆栈日志；**绝对禁止把 Python 堆栈直接返回前端，对外仅返回简短 detail 错误信息**。

------

# 7. 完整技术栈

| 分层       | 技术                                                 | 作用                                                      |
| :--------- | :--------------------------------------------------- | :-------------------------------------------------------- |
| Web 层     | FastAPI、uvicorn、Pydantic                           | HTTP 接口、依赖注入、全局异常、SSE 长连接                 |
| 异步底层   | asyncio、asyncio.Queue                               | 后台协程任务、异步队列解耦同步事件回调                    |
| Agent 编排 | LangGraph                                            | Agent 内部 DAG 工作流、State 状态快照管理、条件分支       |
| LLM        | LangChain、DeepSeek/Kimi/Gemini OpenAI 兼容接口      | 大模型调用，function‑calling 结构化输出                   |
| 私域检索   | MySQL+SQLAlchemy (aiomysql 异步驱动)、Milvus、BGE‑M3 | MySQL 关键词召回、Milvus 稠密 + 稀疏混合检索 RRF 排名融合 |
| 公域搜索   | Anspire / Tavily                                     | 公域网页搜索 API                                          |
| 日志       | loguru                                               | 日志上下文、分角色文件日志、自定义 sink                   |
| 工具库     | 重试装饰器、dotenv、uv 包管理器                      | 异步重试、环境配置、项目依赖管理                          |
| 报告渲染   | Mistune                                              | Markdown 转 HTML 报告                                     |

------

# 8. 架构设计亮点

1. **受控多‑Agent 范式落地**：区别自主 Agent，流程预定义、权限隔离、证据先行，适配政企舆情业务审计留痕需求；
2. **五维业务契约设计**：Insight/Media 强制统一输出维度，Host 可以按维度流水线研判，不需要等待全部报告生成，提升系统吞吐；
3. **事件总线 + 磁盘产物双重通信模型**：事件传轻量通知，文件传完整结构化产物；Agent 之间零直接函数调用，模块高度解耦；新增 Agent 只需要遵守契约即可接入 Host；
4. **后台异步任务架构**：HTTP 提交立刻返回 task_id，大模型检索全部后台协程执行，避免 HTTP 长连接阻塞超时；
5. **HostAgent 事件驱动流水线研判**：章节就绪即触发对应维度研判，不用等待公私域全部任务跑完；
6. **HostState 内存快照裁剪优化**：区分瞬时字段与持久字段，避免长时间运行内存泄漏；
7. **全链路产物可复盘**：`var/{task_id}`完整保存证据、章节、研判 JSON、日志、报告；任意任务可以事后复盘每一步原始输入输出；
8. **基础设施和业务代码严格分层**：contracts 契约层、common 公共工具层、业务 Agent 层、Web 接入层边界清晰；底座可以迁移到风控、法务尽调、供应链风险等其他多源比对业务。

------

# 9. 现存局限性 & 后续迭代规划

**当前版本局限**

1. HostAgent 当前**不能自主发起检索补充证据**，只能基于上游 Agent 产出章节研判；证据不足只能记录缺口，不能自动补齐；
2. 内存事件总线，服务重启所有内存状态全部丢失，没有持久化事件；
3. HostState 完全存内存，服务重启 Host 配对状态全部清空，**任务断点恢复能力缺失**；
4. ReportEngine 需要前端手动调用接口触发生成报告；**没有监听 Host 全部完成事件自动触发报告渲染**；
5. SSE + 内存事件总线只适合单实例部署；多实例部署内存总线失效，需要替换外部 MQ；
6. Milvus 离线同步是手动脚本，没有定时增量同步任务。

**未来迭代扩展**

架构升级

1. 内存事件总线替换为 RabbitMQ/Kafka：事件持久化、支持多实例部署、支持事件回放、任务断点续跑；
2. MySQL 持久化任务元信息 + HostState，服务重启任务状态不丢失；
3. ReportEngine 监听 Host 全部维度研判完成事件，**自动生成报告，不再需要前端手动调用接口**。

业务增强

1. Host 研判识别证据缺口时，下发检索子任务补充证据，补齐之后重新研判；
2. 单元测试体系：mock LLM、mock 搜索、mock 事件总线，对 Agent 节点、Host 配对逻辑做自动化测试；
3. 增加接口鉴权、限流、权限管理；

**底座复用（跨行业迁移）**

> 整套受控多‑Agent 底座可以直接更换 N 维业务契约，切换业务场景：企业贷前风控、合同合规审核、供应商风险监控、专利侵权排查、政策影响评估。

**混合架构思路**

> 全局大流程保持受控 DAG(有向流程图)；局部子节点引入小规模自主 Agent；**自主 Agent 输出必须经过校验节点校验过滤，禁止自主 Agent 直接输出业务最终结论**。

**不适合本底座的业务**

完全开放头脑风暴、创意生成、纯对话聊天、业务目标完全未知需要 AI 自己发明业务维度、实时临床诊断。



# 10. 面试模拟提问题库

> 分为基础概念题、架构设计题、代码 BUG 排错题、业务扩展面试题；适合模拟学生答辩、面试手撕提问。

## 基础概念

1. 什么是受控多‑Agent？对比自主式多 Agent（CrewAI/DeepAgent），两者核心区别？本项目为什么选择受控多‑Agent 而不是 DeepAgent？
2. 解释本项目**五维业务契约**设计，为什么 InsightAgent 和 MediaAgent 必须输出完全一样的 5 个维度？如果维度不一致 HostAgent 会发生什么？
3. 什么是证据先行原则，本项目是如何落地证据先行，抑制大模型幻觉？
4. 项目两套通信机制：**内存事件总线 + 磁盘产物文件**，为什么事件总线不直接把完整章节正文放在事件 payload 里面？
5. 内存事件总线有什么致命缺陷？多实例部署如何解决？为什么启动阶段必须提前订阅事件？

## 架构 & 流程

1. 简述从前端 POST `/api/research`到 HostAgent 完成研判的完整业务链路？
2. Orchestrator 调度任务的时候，`coroutine`协程对象和`asyncio.Task`的区别？为什么不能提前`await _execute_research_task()`？
3. HostAgent 的`SectionReadyListener`收到`SECTION_READY`事件，为什么**事件总线同步回调里面不能直接跑 LLM 做研判，要用 asyncio.Queue 队列做解耦**？
4. `SectionPairStore`配对组件作用是什么？为什么要等到同一个维度公私域两份章节全部就绪才触发研判？
5. HostState 为什么要做快照裁剪，把`discussion_events`瞬时字段不存入内存快照？不裁剪会带来什么问题？
6. ReportEngine 为什么禁止 LLM 修改 HostAgent 已经产出的共识、分歧、风险结论，只能做行文润色？
7. InsightAgent 双通道召回：MySQL 关键词召回 + Milvus BGE‑M3 混合向量召回；dense 稠密向量和 sparse 稀疏向量分别代表什么信息？为什么要用 RRF 排名融合，不能直接把两路分数相加？
8. Milvus 向量化为什么要区分离线同步脚本和在线 Agent 任务？为什么在线 Web 服务不能批量文档向量化？
9. MySQL 四张舆情表使用`UNION ALL`而不是`UNION`，二者区别，使用 UNION 会带来什么性能问题？四张表查询为什么缺失字段必须补 0？
10. `doc_id`是怎么生成的？为什么需要`平台:表名:主键`复合 ID，直接用 mysql 自增 id 会出现什么问题？
11. LLM 结构化输出三种方案：`json_schema` / `function_calling` / `json_mode`， / `json_mode`，三者约束强度、兼容性对比，本项目为什么选择`function_calling`作为兜底？
12. 项目日志系统`route_logs_by_role`上下文管理器实现原理；讲下遇到的 Loguru `KeyError: role`报错根因与修复。
13. FastAPI 全局异常处理器设计，为什么不能直接把 Python 堆栈返回给前端？

## 业务扩展 & 面试拔高题

1. 当前 HostAgent 只能基于上游产出章节研判；现在需求：Host 识别证据不足，希望主动发起检索补充证据，你如何改造整套系统？
2. 当前系统单实例运行；现在要部署多实例，前端负载均衡，内存事件总线不能用，你如何改造整套事件驱动架构？
3. 如果要复用这套受控多‑Agent 底座，改造为**供应商尽调系统**，你需要改动哪些模块？哪些模块可以完全复用？
4. 什么场景不适合受控多‑Agent 架构，适合自主 Agent？
5. 如何为本项目增加任务断点恢复：服务重启之后，没有跑完的任务可以继续跑，不需要重新提交？
6. 现在要增加单元测试，如何 mock LLM、mock 事件总线测试 HostAgent 配对研判逻辑？
7. 混合架构：全局流程保持受控 DAG，局部子节点使用自主 Agent，有什么设计约束，哪些地方必须加校验，不能让自主 Agent 直接输出业务结论？

# 11. 项目面试介绍版本（3 分钟 / 5 分钟）

> 适配答辩开场口头汇报，口语化，可直接照着念，衔接上面完整 Markdown 文档。
>
> 背景：项目名称：**尚舆｜受控式多‑Agent 舆情研判系统**

## **版本一：3 分钟精简版**

各位老师好，我介绍我的项目 ——**尚舆，一套受控式多‑Agent 舆情研判系统**。

现在市面上很多大模型舆情分析，直接丢给大模型一次性生成报告，会出现幻觉、证据没法溯源；如果用 CrewAI 这类自主多 Agent，Agent 自己规划流程，结果不稳定，**政企舆情业务要求可复现、证据可审计，自主 Agent 并不适合这个场景**。

所以本项目采用**受控多‑Agent**架构：预定义 LangGraph 固定工作流，Agent 职责强隔离，坚持**证据先行**，Agent 之间不靠自然语言对话，使用**内存事件总线 + 磁盘产物文件**完成解耦通信。

系统整体分为四大核心智能体：

1. **InsightAgent 私域 Agent**：读取 MySQL 抖音微博 UGC 用户评论，结合 Milvus+BGE‑M3 做关键词 + 稠密稀疏混合向量召回，产出私域五维标准化章节。
2. **MediaAgent 公域 Agent**：调用 Anspire/Tavily 搜索 API 获取新闻媒体公域报道，产出**完全对齐的五维公域章节**。

> 五维契约是项目核心：事件背景、传播热度、公众情绪、群体差异、深层风险；两个 Agent 必须产出一模一样的维度，保证 Host 可以做同维度公私域比对，避免拿苹果比橘子。

1. **HostAgent 主持人裁判 Agent**，也是项目创新点。它不做原始检索，只消费上游产出章节；订阅`SECTION_READY`章节就绪事件，通过`SectionPairStore`做维度配对：**同一个 task_id 同一个维度，私域公域两份章节都到位，立刻触发该维度研判，不需要等全部任务跑完**。会输出共识、事实分歧、证据完备度和风险等级，通过 SSE 把研判消息实时推送给前端。
2. **ReportEngine 报告引擎**，只做模板组装和轻度行文润色，**绝对不能修改 Host 已经得出的事实和风险结论**，输出 Markdown、HTML 两份报告。

工程上我们基于 FastAPI 做异步任务接口，提交任务立刻返回 task_id，全部 LLM、检索逻辑放到 asyncio 后台协程执行。项目踩过不少真实线上 BUG：比如协程对象提前 await 导致`a coroutine was expected, got None`、Loguru 日志模板 KeyError、事件总线订阅时序错误丢失事件、Milvus 同步 SDK 阻塞事件循环等，都完成了修复。

整套底座不仅仅可以做舆情，更换业务 N 维契约，还可以迁移到商家风控、供应商尽调这类需要多源证据交叉比对、审计留痕的 B 端业务。

## 版本二：5 分钟完整版

> 语速 210 字 / 分钟，5 分钟左右，增加架构细节、业务流程、工程落地、痛点收获。

各位老师好，接下来我介绍我的课程大项目：**尚舆 —— 受控式多‑Agent 舆情研判系统**。

**业务背景**

传统舆情分析有两个很大痛点：

第一，直接让大模型一次性输出完整报告，很容易产生幻觉，每一条结论没办法回溯原始帖子、新闻证据，政企场景需要复核审计，这种方案不可用。

第二，现在很火的自主多 Agent，像 CrewAI、AutoGPT，交给 LLM 动态规划任务流程，Agent 自由调用工具，**优点是灵活，但是缺点是流程不可控，两次输入相同 query，运行路径和结果可能不一样，不适合需要稳定、可复现的舆情研判业务**。

针对以上痛点，本项目落地**Constrained Multi‑Agent 受控多‑Agent 范式**：核心五条约束：

1. 使用 LangGraph 预定义 DAG 固定工作流，不交给大模型动态规划；
2. Agent 职责、工具权限强隔离：Insight 只访问私域数据、Media 只调用公域搜索、Host 只做交叉研判，不允许越权；
3. **证据先行原则**：所有 LLM 分析必须基于检索出来的原始证据，禁止凭空编造事实；
4. Agent 之间禁止直接函数调用，使用内存事件总线做解耦；
5. 全链路中间产物落盘到`var/{task_id}`目录，证据、章节、研判 JSON、日志全部保存，支持事后人工复盘复核。

**业务核心设计 —— 五维业务契约**

项目最重要的设计就是统一五维分析契约：**事件背景概览、舆情热度传播、公众情感观点、平台群体差异、深层原因与影响**。

InsightAgent（私域）和 MediaAgent（公域）两个 Agent，**强制必须完整产出全部 5 个维度；就算该维度没有证据，也要输出证据不足说明，不能跳过章节**。

这样 HostAgent 才可以做到**同一个维度下，私域 UGC 和公域 PGC 材料做交叉比对**，避免两份报告各说各话，无法对比。

**完整业务流程**

前端提交舆情主题，调用 FastAPI 的`POST /api/research`接口；`Orchestrator`总调度并行后台启动 InsightAgent 和 MediaAgent 两个协程，**HTTP 接口立刻返回 task_id，不会阻塞等待 LLM、检索耗时操作**。

1. **InsightAgent 私域智能体**：数据源是 MySQL 抖音、微博主帖和评论四张业务表，同时对接 Milvus 向量库；实现双通道证据召回：MySQL 关键词召回 + BGE‑M3 稠密稀疏混合向量召回，RRF 排名融合；按照五维框架生成章节，写完一个维度就发布`SECTION_READY`章节就绪事件。
2. **MediaAgent 公域智能体**：调用 Anspire/Tavily 搜索 API，抓取新闻网页证据，产出对齐五维的公域章节，每完成一个维度同样发布`SECTION_READY`事件。
3. HostAgent 主持人裁判 Agent（项目核心创新）SectionReadyListener订阅事件总线，事件总线是同步回调，不能跑 LLM，所以使用`asyncio.Queue`做异步队列解耦。SectionPairStore配对组件，以(task_id, section_key)作为 key，必须等待同一个维度的私域、公域两份章节全部就绪，才触发该维度的 LangGraph 研判。不需要等待整个任务全部跑完，做到流水线式研判；Host 会输出共识、分歧点、证据完备度、风险等级；产出结构化judgements.json，同时发布HOST_DISCUSSION_MESSAGE事件，通过 SSE 长连接实时把研判对话推送到前端。
4. **ReportEngine 报告渲染引擎**：它不是 Agent，只是后处理引擎，**只读磁盘已经落盘的中间产物，LLM 仅仅做行文润色，严禁修改 Host 已经产出的事实、分歧和风险结论**，最终输出 Markdown 和 HTML 两份研判报告。

**项目价值与扩展**

整套系统底座是通用的受控多‑Agent 底座，**不局限舆情业务**。只要替换 N 维业务契约，就可以快速迁移到电商商家风控、供应链供应商尽调、法务合同审核等需要**多源证据交叉比对、审计留痕**的 B 端业务；而开放式创意、头脑风暴类业务则不适合这套架构。

# 12. 简历项目描述三套可复用模板

> 三套模板分别适配：
>
> - 模板 A：**政企舆情研判（原始项目）**，适合 AI 应用、大模型应用开发岗；
> - 模板 B：**电商商家风控多源研判**，可以投递风控、大模型工程；
> - 模板 C：**供应链供应商尽调分析系统**，投递供应链、企业尽调、企业服务 AI 岗位。

> 简历要点：突出**技术栈、业务架构、解决什么痛点、核心技术方案、性能 / 工程收益；不要写流水账**。

## 模板 A｜项目名称：尚舆 - 受控式多‑Agent 舆情研判系统

适合：大模型应用开发、AI 后端、LangGraph 项目，原始舆情项目

**项目描述**

基于 FastAPI+LangGraph 搭建一套**受控多‑Agent 舆情研判平台**，解决传统大模型一次性生成报告幻觉严重、证据不可溯源、自主 Agent 流程不可复现的政企舆情分析痛点。采用**证据先行、预定义 DAG 工作流、Agent 职责强隔离、事件总线 + 磁盘产物双通信**的受控多 Agent 范式，实现私域 UGC 与公域 PGC 数据交叉比对研判。

- 架构分层：Web 薄接入层、核心引擎层 (contracts 契约 /common 底座 /orchestrator 调度 / Insight/Media/Host/ReportEngine)、数据层、产物持久层；全链路产物落盘`var/{task_id}`支持审计复盘。
- 实现`InsightAgent私域智能体`：MySQL 多表`UNION ALL`关键词召回 + Milvus+BGE‑M3 稠密稀疏混合向量召回，RRF 排名融合；离线脚本批量向量化，在线仅对 query 做向量化，避免阻塞事件循环；输出标准化五维章节产物。
- 实现`MediaAgent公域智能体`对接 Anspire/Tavily 搜索 API 获取公域网页证据，严格对齐五维业务契约产出章节；每完成一个维度发布`SECTION_READY`事件。
- 实现`HostAgent主持人裁判Agent`：基于 LangGraph 构建研判 DAG；`SectionReadyListener`订阅事件总线，使用`asyncio.Queue`对同步事件回调做解耦；`SectionPairStore`实现按`(task_id,section_key)`维度配对，**公私域同一维度双章节就绪立刻触发研判，流水线处理无需等待全部任务结束**；输出共识、分歧、证据完备度、风险等级，对外发布研判事件。
- 封装统一`LLMClient`模型客户端，支持多角色独立模型配置；实现`generate_text`普通文本、`generate_object` function‑calling 结构化输出；封装 tenacity 异步重试，处理 LLM / 搜索 API 网络抖动；兼容 Kimi/DeepSeek/Gemini 等 OpenAI 兼容模型。
- 实现`ReportEngine报告渲染引擎`：只读磁盘中间产物，模板组装，LLM 仅行文润色，禁止改写研判事实结论；输出 Markdown/HTML 报告；
- 配套 SSE 长连接向前端实时推送任务进度与 Host 研判讨论事件；实现全局异常捕获、Loguru 分角色日志上下文管理器、内存 Pub/Sub 事件总线、异步任务管理器；修复协程对象误用、Loguru 模板坑、事件订阅时序、Milvus 同步 SDK 阻塞事件循环等线上 BUG。
- 业务收益：实现舆情任务异步后台执行，HTTP 接口快速返回 task_id；全链路证据可溯源；相比自主 Agent 方案，输出结果稳定可复现，满足政企审计复核需求。

技术栈：Python、FastAPI、uvicorn、asyncio、LangGraph、LangChain、Pydantic、Loguru、tenacity、MySQL、SQLAlchemy(aiomysql)、Milvus、BGE‑M3、Anspire/Tavily、Mistune、uv

## 模板 B｜项目名称：电商商家风险多源研判系统

（业务替换：商家风控，底座完全复用）

适配：风控 AI、大模型后端、企业 AI 应用岗位；把舆情业务替换电商商家风控；底层受控多‑Agent 架构不变。

**项目描述**

基于 FastAPI+LangGraph 实现一套**受控多‑Agent 电商商家风险研判平台**。解决大模型风控研判幻觉、证据无法溯源、自主 Agent 流程不可控问题；采用受控多 Agent 架构，完成**平台内部业务数据（私域）+ 互联网公开工商 / 司法 / 行政处罚数据（公域）双源交叉风险比对**，输出商家综合风险报告，支撑平台商家治理业务。

- 整体架构分层：Web 薄接入层、核心引擎层（契约层、公共底座、任务编排、内部数据 Agent、公开信息 Agent、Host 风险裁判 Agent、报告渲染引擎），所有中间产物落盘，支持风控审计留痕。
- `InnerDataAgent(内部私域Agent)`：读取平台 MySQL 商家交易、售后投诉、履约处罚记录；MySQL 多表联合检索 + Milvus BGE‑M3 混合向量召回历史风险案例；按照预定义 ** 风控五维契约（经营履约风险、售后投诉风险、司法失信风险、行政处罚风险、舆情负面风险）** 生成标准化维度章节，单维度完成发布章节就绪事件。
- `OpenInfoAgent(公域Agent)`：调用第三方搜索 API，抓取商家工商信息、司法诉讼、失信被执行人、行政处罚公开网页；输出和内部 Agent 完全对齐的五维风险章节，每完成一个维度发布`SECTION_READY`事件。
- `HostRiskJudgeAgent风险裁判Agent`：LangGraph 构建研判 DAG；内存事件总线订阅章节就绪事件；`asyncio.Queue`解耦同步回调；按`(task_id,risk_dimension)`做维度配对，**同一个风险维度内部 + 公开两份资料全部就绪立刻启动该维度风险交叉研判**；识别内外数据事实冲突、提取风险点、评估证据完备度、输出风险等级；输出结构化风险研判结果，推送风险讨论事件。
- 统一 LLMClient 封装，多角色独立模型配置；支持 function‑calling 结构化输出，tenacity 异步重试处理外部 API 抖动；严格证据先行，所有风险结论必须绑定原始证据，禁止模型编造风险事实。
- `ReportEngine报告引擎`读取磁盘全部中间产物，模板组装生成 Markdown/HTML 商家风险报告；LLM 仅做行文润色，严禁修改已经识别的风险事实与风险等级。
- 配套 SSE 长连接实时推送风险研判进度；实现全局异常处理、分角色日志系统、异步任务管理器；处理协程对象误用、事件订阅时序、Milvus 同步 SDK 阻塞事件循环等工程 BUG。
- 业务收益：异步后台风险研判，接口快速返回 task_id；全链路风险结论绑定原始证据，满足平台风控审计；对比自主 Agent 方案，流程固定，结果稳定可复现。

技术栈：Python、FastAPI、uvicorn、asyncio、LangGraph、LangChain、Pydantic、Loguru、tenacity、MySQL、SQLAlchemy (aiomysql)、Milvus、BGE‑M3、网页搜索 API、Mistune、uv

## 模板 C｜项目名称：供应链供应商尽调多‑Agent 分析系统

适配：供应链 AI、企业尽调、B 端大模型应用岗位；底座完全复用，业务切换供应商尽调场景。

**项目描述**

基于 FastAPI+LangGraph 搭建一套**受控多‑Agent 供应商尽调分析系统**。解决供应商尽调场景下，大模型自由生成报告幻觉、证据不可溯源、自主 Agent 流程不可复现业务痛点；采用受控多‑Agent 架构，**内部供应链业务数据（私域）与互联网公开工商、司法、环保处罚、招投标公开信息（公域）做双源交叉比对，输出供应商综合尽调风险报告**，支撑采购准入、季度复评业务。

- 系统分层：Web 接入层、核心引擎层（契约层、公共底座、编排调度、内部业务 Agent、公开信息 Agent、Host 尽调裁判 Agent、报告引擎），全部中间产物落盘，支持采购审计留痕复盘。
- `InnerSupplierAgent内部私域Agent`：读取 MySQL 内部供应商历史订单、履约交付质量、历史考核记录；MySQL 多表联合检索 + Milvus+BGE‑M3 混合向量召回历史尽调档案；遵循**供应商尽调五维契约：履约交付风险、产品质量风险、司法失信风险、环保 & 安全生产处罚风险、经营稳定性风险**；逐维度生成标准化尽调章节；每完成一个维度发布`SECTION_READY`章节就绪事件。
- `PublicSupplierAgent公域Agent`：调用网页搜索 API，抓取供应商工商、裁判文书、环保处罚、招投标公开信息；输出和内部 Agent**完全对齐的五维尽调章节**，单维度完成发布就绪事件。
- `HostJudgeAgent尽调裁判Agent`：LangGraph 构建研判 DAG；订阅内存事件总线，使用`asyncio.Queue`解耦同步回调；以`(task_id,dimension_key)`作为配对 key；**同一个尽调维度，内部业务材料 + 公开外部材料两份章节全部就绪，立刻触发该维度交叉研判**；识别内外信息事实冲突、梳理风险点、评估证据完备度、输出风险等级；输出结构化 judgements.json 研判结果，推送研判讨论事件。
- 封装统一 LLMClient，多角色独立模型配置，function‑calling 结构化输出；tenacity 异步重试处理 LLM / 搜索 API 网络抖动；严格证据先行，所有尽调结论必须绑定原始证据 ID，禁止模型编造事实。
- `ReportEngine报告渲染引擎`读取磁盘全部中间产物，模板组装输出 Markdown、HTML 供应商尽调报告；LLM 仅行文润色，**禁止修改 Host 输出的风险结论与事实判断**。
- 配套 SSE 长连接推送尽调实时进度；实现全局异常处理器、分角色日志上下文管理器、内存 Pub/Sub 事件总线、异步任务管理器；解决协程对象误用、事件订阅时序、Milvus 同步 SDK 阻塞事件循环等工程 BUG。
- 业务收益：任务异步后台执行，接口快速返回 task_id；尽调结论全部溯源原始证据，满足采购审计；相比自主 Agent 方案，流程预定义，输出稳定可复现。

**技术栈**：Python、FastAPI、uvicorn、asyncio、LangGraph、LangChain、Pydantic、Loguru、tenacity、MySQL、SQLAlchemy (aiomysql)、Milvus、BGE‑M3、网页搜索 API、Mistune、uv