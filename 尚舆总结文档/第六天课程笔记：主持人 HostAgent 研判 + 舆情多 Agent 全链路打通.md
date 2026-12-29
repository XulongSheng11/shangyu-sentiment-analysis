# 第六天课程笔记：主持人 HostAgent 研判 + 舆情多 Agent 全链路打通

> 来源教案：`08_主持人Agent研判.md`、`08_舆情多Agent全链路打通.md`
>
> 学习目标

1. 完整掌握 HostAgent 整套事件驱动架构：SectionReadyListener、事件总线同步回调、asyncio.Queue 解耦、后台消费协程。
2. 掌握 SectionPairStore 维度配对组件完整逻辑，理解配对触发条件、各种异常输入场景。
3. 掌握 HostAgent LangGraph 研判 DAG，输入输出契约、研判四步业务逻辑、function‑calling 结构化输出研判结果。
4. 掌握 HostState 内存快照裁剪机制，区分持久字段与瞬时字段，解决长时间运行内存膨胀问题。
5. 掌握 Host 产物输出：judgements.json 结构化研判结果、HOST_DISCUSSION_MESSAGE 事件、SSE 前端实时推送。
6. 完整复盘整套舆情系统端到端全链路，从前端请求到最终报告生成全流程。
7. 梳理整套系统全部线上典型故障，理解静默类无报错 BUG 产生根因与规避方案。
8. 理解系统当前架构局限，单实例内存总线短板、任务断点恢复缺失、多实例部署改造思路。

## 第一部分 HostAgent 主持人裁判 Agent

### 1.1 HostAgent 业务定位

HostAgent 不做原始信息检索，不调用搜索、不读取 MySQL/Milvus。

只消费 InsightAgent 私域、MediaAgent 公域落盘后的章节产物与证据文件。

业务目标：对**同一个 task_id、同一个 section_key**的私域 UGC 章节、公域 PGC 章节做交叉比对研判。

输出四类业务结果

1. 公私域事实共识集合
2. 公私域事实 / 观点分歧集合
3. 证据完备度评估（充足 / 部分缺失 / 严重缺失，分别标注私域缺失、公域缺失）
4. 综合风险等级定级（低 / 中 / 高）

产物

1. 磁盘`var/{task_id}/host/judgements.json`，结构化研判结果，是 ReportEngine 报告渲染的真相源；
2. 发布`HOST_DISCUSSION_MESSAGE`事件，SSE 推送给前端，实时展示主持人研判对话。

业务核心价值：流水线增量研判。不需要 Insight、Media 把 5 个维度全部执行完毕；只要某一个维度的私域、公域两份章节全部落盘并发布 SECTION_READY 事件，立刻触发该维度研判，缩短整体任务耗时。

### 1.2 HostAgent 事件驱动整体架构

#### 完整组件分工

1. 内存事件总线：接收`SECTION_READY`事件，同步调用 SectionReadyListener 注册的 callback 回调函数。
2. SectionReadyListener：事件监听入口，订阅 SECTION_READY 事件。
3. asyncio.Queue 异步队列：**同步回调只执行 put_nowait 入队，禁止在回调里面执行 LLM、文件 IO、LangGraph 研判**。
4. 后台消费协程`_process_events`：死循环 await 队列，取出事件 payload，执行配对逻辑，满足条件之后启动 HostAgent LangGraph 研判。
5. SectionPairStore 维度配对组件：内存维护配对状态，key = (task_id, section_key)，记录已经到达的 role 集合 {insight, media}。
6. HostAgent LangGraph 研判 DAG：读取磁盘公私域章节、证据，执行交叉研判，输出结构化 judgement 单维度结果。
7. 事件发布模块：研判完成之后写入 judgements.json，发布 HOST_DISCUSSION_MESSAGE 事件。

#### 数据流

```
InsightAgent / MediaAgent
        ↓ publish SECTION_READY(task_id, role, section_key, file_path)
内存事件总线 → SectionReadyListener同步callback
        ↓ 仅put_nowait写入asyncio.Queue（禁止耗时业务）
后台协程 _process_events() 循环消费队列
        ↓
SectionPairStore 配对判断
    条件：(task_id,section_key)同时收到insight、media两个role的事件
        → 条件成立：触发Host单维度LangGraph研判
        → 条件不成立：保存当前到达角色，继续等待另一半SECTION_READY事件
        ↓
读取磁盘：insight报告章节、media报告章节、evidences.json证据文件
        ↓
Host LangGraph研判DAG
        ↓
1. 追加写入judgements.json
2. publish HOST_DISCUSSION_MESSAGE事件
        ↓
SSE转发，前端实时接收主持人研判消息
```

### 知识点 1：SectionReadyListener 监听与同步回调解耦

#### 业务背景

内存事件总线 publish 是同步串行执行全部 callback。

如果 callback 回调函数内部直接调用 LLM、执行 LangGraph、读取磁盘大文件 IO，会阻塞当前 publish 调用，**阻塞整个事件总线，后续所有 SECTION_READY、ROLE_PROGRESS 事件全部卡住，整个任务完全停滞，不会抛出异常，属于静默故障**。

#### 标准工程解法

1. callback 回调函数只做一件事：`queue.put_nowait(payload)`，把事件 payload 丢进 asyncio 队列；put_nowait 是非阻塞写入。
2. 独立后台 asyncio 协程`_process_events`，死循环`payload = await queue.get()`从队列取出事件，所有耗时业务全部放到这个后台协程内部执行。

```
# 同步回调，事件总线调用，绝对不能await
def _enqueue_event(self, event_type, payload):
    self._event_queue.put_nowait(payload)

# 后台独立异步消费协程
async def _process_events(self):
    while True:
        payload = await self._event_queue.get()
        await self._handle_section_ready(payload)
```

#### 生命周期时序硬性约束

SectionReadyListener.start() **必须在 FastAPI startup 生命周期钩子里面执行，服务启动、还未接收任何 HTTP 请求的时候完成订阅监听**。

故障场景：等到任务创建之后才 start 监听。已经发布出去的 SECTION_READY 事件，内存事件总线没有回放机制，历史事件直接永久丢失。现象：Insight、Media 全部执行完成日志正常，HostAgent 完全没有任何研判日志，无 ERROR 报错，业务静默卡死。

### 知识点 2：SectionPairStore 维度配对组件

#### 存储结构

内存字典，key 为元组`(task_id:str, section_key:str)`

value：已经接收到该维度的角色集合`set[str]`，集合元素只能是 insight /media。

```
_pair_state: dict[tuple[str, str], set[str]] = {}
```

#### 配对处理逻辑

收到一条 SECTION_READY payload：`{task_id, role, section_key, file_path}`

1. 构造配对 key `pair_key = (task_id, section_key)`
2. 如果 pair_key 不在字典，初始化空集合 `_pair_state[pair_key] = set()`
3. 将当前 role 加入集合 `_pair_state[pair_key].add(role)`
4. 判断集合是否同时包含 insight 和 media
   - 条件成立：**双份章节全部就绪，可以触发该维度 Host 研判**；触发研判之后，该 pair_key 可以保留或者清理；保留用于日志调试，清理释放内存；
   - 条件不成立：只保存当前 role 集合，直接 return，继续等待另一半 SECTION_READY 事件。

#### 四种业务输入场景

场景 1：先收到 insight 的 SECTION_READY，再收到 media 的 SECTION_READY

> 第一次：集合 {insight}，缺少 media，等待；第二次加入 media，集合 {insight,media}，触发研判。

场景 2：先收到 media，后收到 insight

> 逻辑同上，补齐双角色之后触发研判。

场景 3：Insight 或者 Media 某一个维度直接跳过，不发布 SECTION_READY

> 集合永远只有一个 role，永远无法满足双角色条件。Host 该维度永久等待，整个任务该维度研判静默卡死，**没有任何 ERROR 日志，极难排查**。
>
> 根因：MediaAgent/InsightAgent 没有遵守五维契约，维度没有证据也必须输出证据不足章节，并且必须发布对应 SECTION_READY 事件，不能直接跳过 section_key。

场景 4：同一个 (task_id,section_key) 重复收到同 role 的 SECTION_READY（Agent 重试重跑章节产生重复事件）

> set 集合 add 重复 role 不会改变集合；不会重复触发多次研判。天然支持重复事件幂等。

#### 重大局限

SectionPairStore 状态完全保存在内存。uvicorn 服务重启，全部配对状态直接清空。正在执行的任务，已经收到一半配对状态直接丢失，任务无法继续研判。

后续优化方向：把 pair_state 持久化 MySQL，实现服务重启任务断点续跑。

### 知识点 3：HostAgent LangGraph 研判 DAG

#### 输入前置准备

当 SectionPairStore 配对条件达成之后，拿到 payload 里面两份文件路径：

1. insight_section_file_path：私域该维度章节 md 文件路径
2. media_section_file_path：公域该维度章节 md 文件路径

Host 不接收完整章节正文作为事件 payload，**全部通过文件路径读取磁盘产物，磁盘 judgements.json、章节 md 是系统真相源**。

> 事件 payload 只保存元数据，不携带大体积章节正文，避免 SSE 消息膨胀、内存占用飙升。

#### HostGraphState 图状态设计HostState 快照裁剪核心考点

HostState 区分两类字段

1. 持久保留字段（必须常驻内存，跨多次维度研判不能丢弃）

- task_id：任务 id
- section_pair_store：配对状态字典
- judgements：list [SingleSectionJudgement]，已经完成全部维度结构化研判结果，最终写入 judgements.json

1. 瞬时产物字段（单次维度研判临时输出，**研判结束后不能常驻 HostState，必须丢弃**）

- current_section_key：当前正在处理维度
- insight_section_text：本次读取私域章节文本
- media_section_text：本次读取公域章节文本
- single_judgement：本次 LLM 输出单维度研判临时对象
- discussion_messages：本次产生 HOST_DISCUSSION_MESSAGE 消息列表

> 风险：如果把瞬时产物全部保留进 HostState。连续批量提交大量舆情任务，瞬时消息、章节文本持续堆积内存，造成内存持续上涨，内存泄漏。

#### HostState 快照裁剪规则

每一次单维度 LangGraph ainvoke 执行完成之后：

1. 把本次 single_judgement 追加写入 HostState.judgements 持久列表；
2. 只保留 task_id、section_pair_store、judgements 这三份持久字段；
3. **current_section_key、insight_section_text、media_section_text、single_judgement、discussion_messages 全部瞬时字段直接丢弃，不写回全局 HostState**；
4. discussion_messages 只用来发布 HOST_DISCUSSION_MESSAGE 事件，事件发布完成直接释放内存。

#### HostAgent 内部 LangGraph 研判 DAG 节点

| 节点名称                      | 输入                        | 输出                                     | 职责                                                         |
| :---------------------------- | :-------------------------- | :--------------------------------------- | :----------------------------------------------------------- |
| load_dual_section_node        | payload 中的磁盘文件路径    | insight_section_text，media_section_text | 读取磁盘公私域同维度章节 md；读取两份 evidences.json 证据快照 |
| build_host_prompt_node        | 两份章节文本 + 两份证据集合 | 完整研判 Prompt                          | 组装研判提示词，带上证据溯源 id                              |
| host_judge_llm_node           | 完整 prompt                 | SingleSectionJudgement 结构化对象        | function‑calling 结构化输出：共识、分歧、证据完备度、风险等级 |
| persist_host_judgement_node   | single_judgement            | 无 state 输出                            | 追加写入磁盘 judgements.json 文件                            |
| publish_discussion_event_node | discussion_messages         | 无 state 输出                            | 发布 HOST_DISCUSSION_MESSAGE 事件，SSE 推送前端              |

##### 节点执行流程

```
触发研判
    ↓
load_dual_section_node 读取磁盘私域、公域章节与证据
    ↓
build_host_prompt_node 组装交叉研判prompt
    ↓
host_judge_llm_node function‑calling强制输出SingleSectionJudgement结构化结果
    ↓
persist_host_judgement_node 追加写入judgements.json
    ↓
publish_discussion_event_node 发布HOST_DISCUSSION_MESSAGE事件
    ↓
执行HostState快照裁剪，丢弃瞬时字段，只保留持久字段，等待下一组SECTION_READY配对触发
```

### 知识点 4：host_judge_llm_node function‑calling 结构化研判输出

#### SingleSectionJudgement Pydantic 结构化模型字段

```
class SingleSectionJudgement(BaseModel):
    section_key: str
    consensus: list[str]          # 公私域达成共识事实列表
    divergence: list[str]         # 公私域观点/事实分歧点列表
    evidence_completeness: str    # 枚举：SUFFICIENT / PARTIAL_LACK / SEVERE_LACK
    lack_detail: str               # 证据缺失描述，标注私域缺失还是公域缺失
    risk_level: str                # 枚举 LOW / MEDIUM / HIGH
    reasoning: str                 # 研判推理过程
```

#### 结构化输出选型

项目兜底采用 function‑calling 伪装工具调用实现结构化输出。

1. json_schema：约束最强，但是部分模型不支持；
2. function‑calling 伪装工具调用：兼容性最好，绝大多数大模型支持，本项目首选；
3. json_mode：仅仅保证返回合法 json 字符串，字段正确性靠 prompt 诱导，约束最弱。

#### 厂商适配坑点

Kimi 模型开启 thinking 思考模式的时候，会在 JSON 外层输出思考文本，直接破坏 JSON 解析。

HostAgent 所有结构化 LLM 调用必须强制关闭 Kimi thinking 模式。

#### Prompt 硬性约束

1. 必须同时传入私域章节、公域章节以及对应证据 doc_id，研判结论可以溯源回原始证据；
2. 共识：找出私域 UGC 网民观点与公域媒体报道二者达成一致的客观事实；
3. 分歧：区分**事实分歧（两边描述客观事实不一样）\**和\**观点分歧（事实一致，双方评价、情绪不一样）**；
4. 证据完备度必须分别评估私域证据充足度、公域证据充足度；
5. 风险等级必须给出推理 reasoning，不能只输出等级数字；
6. 禁止脱离输入章节凭空编造事实，全部研判结论必须能够回溯 doc_id 原始证据。

### 知识点 5：Host 产物与事件

1. `judgements.json`：磁盘持久化，**ReportEngine 报告渲染的真相源**，ReportEngine 不允许再次调用 LLM 重新做研判；
2. `HOST_DISCUSSION_MESSAGE`事件 payload 字段：task_id、section_key、source=host、content 研判对话文本；
3. SSE 模块订阅 HOST_DISCUSSION_MESSAGE，实时推送到前端浏览器；用户不需要轮询 REST 接口，实时看到主持人研判输出。

#### HostAgent 整体故障汇总

1. startup 阶段没有 start Listener → 事件丢失，Host 静默卡死无报错；
2. 同步 callback 回调内部直接跑 LLM → 事件总线全局阻塞，全部进度事件卡住；
3. Insight/Media 跳过某一个 section_key 不发布 SECTION_READY → SectionPairStore 永远凑不齐双 role，该维度永久等待；
4. HostState 没有做快照裁剪，瞬时章节、消息全部留存 → 批量任务内存持续上涨内存泄漏；
5. 结构化调用没有关闭 Kimi thinking 模式 → JSON 解析失败，Host 节点抛出异常；
6. 服务重启 SectionPairStore 内存状态清空，正在运行任务配对信息全部丢失，任务无法继续执行。

## 第二部分 ReportEngine 报告渲染引擎

### 2.1 ReportEngine 业务定位

ReportEngine**不是 Agent，不执行任何事实推理、不做研判、不调用检索**。

全部输入只读磁盘已经落盘产物：

1. insight/report.md 私域完整章节
2. media/report.md 公域完整章节
3. host/judgements.json Host 结构化研判结果

业务边界红线

> LLM 只允许做行文润色，**严禁修改 HostAgent 输出的共识、分歧、证据完备度、风险等级结论**。
>
> 如果允许 LLM 二次研判改写 judgements.json 里面结论，会引入二次幻觉，研判结论和磁盘真相源不一致，证据溯源链路直接断裂。

### 2.2 ReportEngine 工作流程

1. 读取 var/{task_id} 目录下全部磁盘产物；
2. 使用预定义 Markdown 报告模板，严格对齐五维业务契约；
3. 模板填充：私域章节原文、公域章节原文、Host 的 consensus 共识、divergence 分歧、证据完备度、风险等级；
4. 调用 LLM 做轻度行文润色：优化语句通顺度、段落衔接；Prompt 强约束禁止修改任何研判事实结论；
5. 使用 mistune 库将 md 渲染成 HTML；
6. 输出两份产物：`reports/report.md`归档复盘、`reports/report.html`前端网页直接预览；
7. 产物使用统一 save_report IO 工具写入磁盘，禁止硬编码 var 路径。

### 2.3 ReportEngine 两种触发方式

1. 手动接口触发：前端调用 REST 接口手动生成报告；
2. 理想自动触发：监听 HostAgent 全部维度研判完成的自定义事件，事件驱动自动渲染报告。

> 当前版本局限：尚未实现事件自动触发，需要前端接口手动调用生成报告。

### 2.4 ReportEngine 核心踩坑

1. 不要让 LLM 重新分析舆情，只能润色文字；一旦改写 Host 研判结论，证据溯源失效；
2. 模板必须严格对齐五维 section_key，模板章节顺序必须和 Insight/Media/Host 完全保持一致；
3. HTML 渲染要做特殊字符转义，防范 XSS 风险。

## 第三部分 整套舆情多 Agent 全链路完整打通

### 3.1 完整端到端全链路时序

1. 前端 Vue 发起 POST `/api/research`，提交舆情研究 query；
2. FastAPI Web 层 Pydantic 做入参校验，Router 调用 ResearchService；
3. ResearchService 调用 Orchestrator 编排器；
4. Orchestrator 生成全局唯一 task_id，初始化 var/{task_id} 整套产物目录；
5. Orchestrator 构造 InsightAgent、MediaAgent 两个协程对象，**不 await，交给 research_task_manager.submit_task 后台提交 asyncio.gather 并发执行**；HTTP 接口立刻返回 task_id，不阻塞；
6. InsightAgent 后台 LangGraph 执行：双通道召回→重排过滤→证据路由→cursor 游标循环逐章节生成章节；每完成一个维度，落盘 md+evidences.json，publish `SECTION_READY(role=insight,section_key,file_path)`；
7. MediaAgent 后台 LangGraph 执行：分维度 query 规划→网页搜索→网页正文抽取→cursor 游标循环逐章节生成章节；每完成一个维度落盘产物，publish `SECTION_READY(role=media,section_key,file_path)`；
8. 内存事件总线收到 SECTION_READY，交给 SectionReadyListener；同步 callback 仅 put_nowait 写入 asyncio.Queue；
9. 后台消费协程消费队列事件，进入 SectionPairStore 配对；同一个 task_id+section_key 集齐 insight、media 两份事件；
10. 触发 HostAgent 单维度 LangGraph 研判：读取磁盘两份章节 + 证据，function‑calling 结构化输出 SingleSectionJudgement；追加写入 judgements.json；publish `HOST_DISCUSSION_MESSAGE`事件；
11. SSE 接口订阅 HOST_DISCUSSION_MESSAGE 事件，持续向前端推送主持人研判对话消息；
12. 当全部 5 个维度 Host 研判全部完成；
13. ReportEngine 读取磁盘全部中间产物，模板组装 + LLM 行文润色，输出 report.md、report.html；
14. 前端可以通过 REST 接口下载、预览两份报告；
15. 整套任务全部产物、日志全部保存在 var/{task_id}，可以事后人工复盘审计。

### 3.2 整套系统两套通信模型再次复盘

1. 内存事件总线：只传轻量元数据通知，task_id、section_key、文件路径、事件类型；**不传输大章节正文、大证据列表**；
2. 磁盘文件产物：完整章节、evidence.json、judgements.json、报告 md/html 全部落磁盘，磁盘是系统真相源；事件只是 “文件写完了” 的通知，业务读取完整内容读磁盘。

### 3.3 当前整套系统现存局限汇总

1. 内存事件总线仅单 uvicorn 实例有效；多 worker、多实例负载均衡部署，内存总线完全失效，需要替换 RabbitMQ/Kafka 外部消息中间件；
2. SectionPairStore、ResearchTask 全部存储内存；服务重启，任务状态、配对状态全部丢失，**没有任务断点恢复能力**；后续改造需要 MySQL 持久化 task 元数据、pair 配对状态；
3. ReportEngine 需要前端手动调用接口生成报告，尚未实现 Host 全部维度研判完成事件自动生成报告；
4. HostAgent 当前只能基于上游产出章节做研判，**Host 不具备主动补充检索证据能力，如果证据不足只能记录缺口，不能主动下发检索子任务补齐证据**；
5. Milvus 文档同步依赖手动离线脚本，没有定时增量同步任务；
6. SSE 长连接只适配单实例；多实例部署 SSE 连接和后台任务不在同一个进程，前端收不到事件；
7. 缺少完整自动化单元测试；Mock LLM、Mock 事件总线对 Host 配对、Agent 节点逻辑做回归测试。

### 3.4 后续迭代改造路线

1. 中间件改造：内存事件总线替换为 RabbitMQ/Kafka；事件持久化、支持事件回放、死信队列、多实例分布式部署；
2. 状态持久化：MySQL 持久化 ResearchTask 任务元信息、SectionPairStore 配对状态；服务重启可以断点续跑未完成任务；
3. Host 能力增强：证据完备度判定为严重证据缺口的时候，Host 可以下发检索子任务补充证据，补齐证据之后重新研判；
4. ReportEngine 增加事件监听，Host 全部维度研判完成自动触发报告渲染，不需要前端手动调用接口；
5. 增加定时 Milvus 增量同步脚本；
6. 增加单元测试套件，mock LLM、mock 搜索、mock 事件总线，覆盖 Agent 节点、Host 配对逻辑；
7. 增加鉴权、限流、权限管理模块。

## 第六天课后面试 / 答辩自测题

1. HostAgent 为什么不能在 SECTION_READY 同步 callback 回调里面直接执行 LLM 研判？会产生什么故障？正确解决方案是什么？
2. SectionReadyListener 为什么必须在 FastAPI startup 生命周期 start 订阅监听？任务运行后才 start 监听会出现什么现象？
3. SectionPairStore 配对组件 key 是什么？配对触发条件是什么？如果 Insight 或者 MediaAgent 跳过某一个 section_key，不发布 SECTION_READY 事件，会发生什么业务现象？
4. 同一个 (task_id,section_key) 重复收到同 role 的 SECTION_READY 事件，SectionPairStore 如何保证不会重复触发研判？
5. HostState 里面区分持久字段和瞬时字段分别是什么？不做 HostState 快照裁剪，批量任务运行会出现什么问题？快照裁剪具体怎么做？
6. HostAgent 为什么不把章节正文放在 SECTION_READY 事件 payload 里面，而是传递磁盘文件路径，读取磁盘拿到章节？
7. HostAgent 结构化研判输出为什么优先选择 function‑calling 伪装工具调用？json_schema、function‑calling、json_mode 三种方案优缺点对比；Kimi 开启 thinking 模式会带来什么 BUG？
8. SingleSectionJudgement 结构化模型里面 evidence_completeness 证据完备度、lack_detail 字段业务意义是什么？为什么要区分私域、公域证据缺失？
9. ReportEngine 为什么禁止 LLM 二次研判改写 Host 输出的 judgements.json 里面共识、分歧、风险等级，只能做行文润色？改写会带来什么业务破坏？
10. 完整叙述整套舆情系统从前端 POST `/api/research`到输出最终报告完整端到端链路。
11. 本项目内存事件总线有哪些短板？多实例部署需要做什么改造？当前系统为什么没有任务断点恢复能力？哪些状态需要落库才能实现断点续跑？
12. HostAgent 当前局限：证据不足只能记录缺口，不能主动补充检索；说说你的改造思路，如何让 Host 识别证据缺口之后下发检索子任务补齐证据再重新研判？