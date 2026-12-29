# Host主持人研判全链路

## 要业务边界

> 四条硬性约束，开发编码必须遵守

1. **Host 不做原始资料检索**：只消费 Insight、Media 已经产出的章节正文，不会主动调用检索工具获取原始证据。
2. **Host 不生成完整综合报告**：仅产出**章节粒度结构化研判数据 `SectionJudgement`**，交由 ReportEngine 组装渲染最终交付报告。
3. **Host 内部 LangGraph 禁止磁盘 IO**：研判结果只保留在内存状态快照；磁盘持久化写入`judgements.json`由外层任务管理器统一完成。
4. **研判触发硬规则**：同一个`section_key`，**必须同时集齐 insight + media 两份章节才会调用 LLM 执行研判**。仅单边收到章节，只推送讨论事件，不触发大模型；**单方面信息缺失，不属于事实冲突**。

**涉及工作目录**

```python
engines
├── host_agent                      # Host主持人智能体包
│   ├── __init__.py
│   ├── models.py                   # Host本地领域模型：AgentSectionOutput / AgentSectionPair
│   ├── state.py                    # Host LangGraph State（快照模式）
│   ├── section_pair_store.py       # 章节配对内存存储、就绪判断
│   ├── section_judge.py            # 章节LLM研判器
│   ├── discussion_events.py        # 领域对象 → 总线讨论事件转换器
│   ├── nodes.py                     # 补齐：LangGraph三大业务节点：collect / generate / apply
│   ├── graph.py                     # LangGraph图编排、条件路由
│   ├── section_ready_listener.py    # 事件监听器：订阅SECTION_READY、串行消费队列、驱动Graph
│   └── service.py                   # Host上层应用服务：讨论记录内存缓冲、对外查询接口、生命周期管理
├── contracts
│   ├── judgement.py                 # 跨模块公共契约：SectionJudgement（研判结构化模型，报告引擎也依赖）
│   └── section_definitions.py       # 全局固定五章配置 SECTION_DEFINITIONS
├── common
│   ├── events.py                    # 事件总线定义：SECTION_READY、HostDiscussionMessageEvent
│   └── task_manager.py
└── prompts
    └── host.py                      # Host研判 Prompt 常量
```

## 1. HostAgent 业务定位、价值、边界与业务时序

### 1.1 为什么需要 HostAgent

Insight、Media 两个智能体拥有完全不同信息源与分析视角：

| 组件               | 角色定位       | 数据源                           | 输出产物                  | 固有短板                                                 |
| :----------------- | :------------- | :------------------------------- | :------------------------ | :------------------------------------------------------- |
| Insight 私域 Agent | 私域视角撰稿人 | 社群 UGC、内部私域舆情数据       | 5 个维度私域章节 Markdown | 缺少公开官方叙事，容易被社群个体情绪影响，仅代表民间视角 |
| Media 公域 Agent   | 公域视角撰稿人 | 新闻报道、官方通报、公开媒体网页 | 5 个维度公域章节 Markdown | 缺少普通用户小众社群真实观点，偏向公开、官方口径         |

两份独立产出的章节正文，会产生三类业务现象：

1. **共识**：公私域两份分析的事实、观点可以互相印证；
2. **实质性事实冲突**：两边均掌握该维度有效信息，但事实判断、观点结论截然相反；
3. **信息缺口**：该维度仅有一方产出有效内容，另一方无相关信息覆盖。

> 业务判定铁则：**单方面信息缺失 ≠ 事实冲突**。冲突的前提是双方均具备该维度有效输入，观点相悖；仅单方有内容，只归类为信息缺口，记录在证据评估中，不纳入冲突列表。

如果直接把两份原始 markdown 拼接交付给用户：

- 共识、冲突、信息缺口全部混杂在大段自由文本中，需要人工通读全文才能甄别；
- 无法自动化区分 “真正事实冲突” 和 “单方面信息缺失”；
- 难以支撑前端虚拟研讨会的流式交互展示；
- 没有标准化结构化输出，报告冲突高亮、后续数据分析都很难落地。

**HostAgent：中立研讨会主持人**

Host 本身不搜集原始证据素材，也不撰写原始分析稿件。它等待两份同维度章节全部上交，完成中立的**跨源结构化交叉比对研判**；识别共识、事实冲突、信息缺口，产出标准化研判结构，同时产出流式讨论事件供给前端消费。

### 1.2 HostAgent 三件核心职责

1. **事件驱动的章节配对调度**

   订阅上游`SECTION_READY`章节就绪事件，以section_key为维度做配对管理。

   - 仅收到单边章节：推送发言事件，**不调用 LLM，不执行研判**；

   - 当同一`section_key`集齐 insight 与 media 两份章节，配对状态置为就绪，才触发 LLM 执行章节研判；

   - 事件串行消费，保证业务时序稳定可控。

2. **章节粒度中立结构化交叉研判（核心 AI 能力）**

   输入：同一维度`section_key`下，insight 章节正文 + media 章节正文；

   输出：跨模块公共契约结构体`SectionJudgement`，承载共识、事实冲突、证据完备度评估、风险定级等结构化字段。

3. **双通路输出：实时事件流 + 内存结构化研判集合**

   - 通路①：生成`HOST_DISCUSSION_MESSAGE`事件投递事件总线。支撑前端虚拟研讨会交互，复现完整研讨过程：私域发言 → 公域发言 → Host 主持人点评；**章节配对就绪即可产出点评事件，无需等待全部任务执行完毕**，实现流式流水线效果。

   - 通路②：内存维护`list[SectionJudgement]`研判集合。**待全部 5 个维度研判全部完成后，由外层任务管理器读取 LangGraph 内存状态快照，序列化落盘生成`judgements.json`**。Host 内部 Graph 严禁执行磁盘 IO；这份结构化 JSON 作为标准原料，供给报告引擎渲染、冲突高亮、后续数据分析使用。

### 1.3 Host 内部 LangGraph 单事件执行流程图

核心要点：每一条`SECTION_READY`事件，触发一次 Host Graph 的短生命周期调用。Graph 本身不跨事件持久保存状态，跨事件的章节配对、研判进度全部由上层监听器维护内存快照；Graph 内部不存在 while 循环，多章节的连续研判依靠外部持续推送事件来驱动。

执行流程说明：

1. **HostGraph 单次事件调用开始**

2. 执行collect_agent_output（收集 Agent 输出）

   - 将本次`SECTION_READY`携带的章节输出存入 store 快照
   - 生成对应的 Agent 发言讨论事件，推送到事件总线

3. 条件路由has_ready_pair：判断是否存在配对齐全、且尚未研判的章节

   - 分支①：无就绪配对 → 直接跳转至本次 Graph 调用结束
   - 分支②：存在就绪配对 → 进入研判流程

4. 执行generate_judgement（生成章节研判）

   - 取出第一个满足就绪条件的公私域章节配对
   - 调用 Host 专用 LLM 研判器，产出结构化`SectionJudgement`研判结果

5. 执行apply_judgement（应用研判结果）

   - 将研判结果缓存到内存快照
   - 标记该章节为已研判，防止重复执行
   - 生成 Host 主持人点评讨论事件，对外推送

6. 条件路由is_all_sections_judged：校验 5 个固定章节是否全部完成 Host 研判

   - 分支①：尚有章节待研判 → 跳转至本次 Graph 调用结束，等待下一条`SECTION_READY`事件触发后续研判
   - 分支②：全部章节研判完成 → 跳转至本次 Graph 调用结束

7. 本次 HostGraph 调用结束

   将更新后的内存状态快照回写给监听器；

   Graph 全程不执行磁盘 IO，`judgements.json`持久化落盘交由外部任务管理器处理。

<img src="assets/image-20260904220544411.png" alt="image-20260904220544411" style="zoom:30%;" />

### 1.4 Host 架构总览 & 模块职责边界

> 分层设计原则：**事件监听层 → Graph 编排层 → 业务能力层 → Service 应用层 → API 路由层**
>
> 设计约束：每层职责单一，采用单向向下依赖，严格禁止循环导入。

**事件监听层**

文件：`section_ready_listener.py`

核心职责

1. 订阅全局`SECTION_READY`章节就绪事件；
2. 通过异步串行队列完成事件消费，保证事件处理时序；
3. 在进程内存维护每一个`task_id`对应的`HostState`内存快照；
4. 每收到一条事件，驱动一次 HostGraph 短生命周期执行；
5. 接收 Graph 执行完成返回的更新快照，对外发布`HOST_DISCUSSION_MESSAGE`讨论事件。

依赖与注意事项

- 仅依赖：HostGraph、配对存储组件、全局事件总线；**本层不实现任何研判业务逻辑**。
- 数据存放在进程内存，服务重启后全部丢失；生产环境可扩展 Redis / 数据库做快照持久化。

**Graph 编排层**

文件：`graph.py`、`nodes.py`

核心职责

1. 完成 LangGraph 工作流定义，实现三大业务节点，配置条件分支路由；
2. 只负责内存内的数据流转编排。

强制约束

> Graph 内部**禁止磁盘 IO、禁止直接操作事件总线**。

- 节点所有输出全部写入 Graph 的 state 状态对象；
- 事件发布、磁盘落盘全部交给上层监听器处理，节点本身不直接发送事件、不写文件。
- 向下依赖业务能力层组件。

**业务能力层**

> 全部为纯能力模块，不和事件总线、LangGraph 强绑定，可以脱离上层做单元测试。

文件: `section_pair_store.py` 章节配对存储

- 核心职责：纯内存数据逻辑。维护章节配对信息，判断配对就绪状态；获取第一个双端就绪待研判的章节；标记章节已完成研判；缓存研判结果。
- 依赖：仅依赖全局五维配置常量`SECTION_DEFINITIONS`。
- 约束：**不调用 LLM，不访问事件总线**。

位置: `section_judge.py` LLM 章节研判器

- 核心职责：Host 的 AI 核心逻辑。组装研判 Prompt，调用 Host 角色专属`LLMClient`，输出标准结构化对象`SectionJudgement`。
- 依赖：公共 LLM 客户端、跨模块公共契约模型。
- 约束：不触碰存储、事件总线；输入输出干净，支持独立单元测试。

位置: `discussion_events.py` 事件数据转换器

- 核心职责：**只做数据格式转换，没有任何业务判断逻辑**。
- 将内部领域对象`AgentSectionOutput`、`SectionJudgement`，转换为事件总线可投递的事件载荷；例如把结构化研判对象渲染成前端可读的 Markdown 字符串，封装成讨论事件。

**领域模型层**

文件：`host_agent/models.py`

- 核心职责：定义 Host 模块本地领域数据模型：`AgentSectionOutput`、`AgentSectionPair`；仅做数据承载，没有业务执行方法。

> 重要编码约定
>
> 跨模块共用的研判结果结构体`SectionJudgement`**不放在 host_agent 包内部**，统一维护在`contracts/judgement.py`；Host、任务管理器、报告引擎三方共用同一份契约，禁止在 host_agent 内复制一份副本。

**Graph 状态定义层**

文件：`state.py`

- 核心职责：定义`HostState` TypedDict，代表**单次 Host Graph 调用的状态快照**。

> 快照模式说明：
>
> 每一次事件驱动 Graph 执行时，传入完整 task 的状态拷贝；Graph 执行完毕，返回更新完成的完整快照，交由上层监听器写回内存。
>
> 传递的是完整数据拷贝，不是对象引用，规避 Graph 内部意外篡改外部内存状态。

- 依赖：host 本地模型、配对存储类型、公共事件模型。

**Service 应用层（门面层）**

文件：`service.py`

- 核心职责：Host 上层单例门面服务；管理组件`start / stop`生命周期；订阅`HOST_DISCUSSION_MESSAGE`事件，内存缓冲全部研讨记录；对外暴露查询接口`get_discussion_records(task_id)`，供 HTTP 路由调用；内部持有监听器实例。
- 依赖：事件监听器、事件总线。
- 约束：只做封装转发，**不修改 Graph 内部执行逻辑**，隔离 HTTP 上层与下层 Graph 实现。

**API 路由层**

文件：`host_route.py` + `dependencies.py`

- 核心职责：极薄 HTTP 接入层；对外提供接口`GET /api/host/discussion`；通过依赖注入获取 HostService；完成请求参数校验，将查询转发给 Service，组装 HTTP 响应报文。
- 依赖边界：仅依赖 HostService。
- 约束：路由不持有任何业务内存状态，无配对、研判业务逻辑。

**公共契约（不属于 host_agent 包，全引擎共享）**

文件：`contracts/judgement.py`

存放跨模块公共模型`SectionJudgement`，HostAgent、任务管理器、报告引擎共同读取，保证全系统研判产物格式统一。

**公共事件定义（不属于 host_agent 包，全引擎共享）**

文件：`common/events.py`

定义系统事件载荷：`SECTION_READY`、`HostDiscussionMessageEvent`。

> HostAgent 只负责消费、发布事件；事件的数据结构定义集中在此，Host 模块内部不修改事件 Schema。

## 2. 领域模型设计

### 2.1 文件 1：`engines/host_agent/models.py`

> Host**本地**领域模型：只在 host_agent 内部流转；**跨模块输出模型 SectionJudgement 放到 contracts，不放在本文件**。

Host 包内部专用数据信封，把原始事件载荷转成强类型对象；描述「上游单章输出」、「双 Agent 就绪配对」；

**传递**：media/insight -> host_agent传递研判章节和章节对

1. `section_ready_listener.py` 监听器 → `section_pair_store.py`（存入配对存储）
2. `section_pair_store.py` → `section_judge.py`（把配对传给 LLM 研判器，作为 LLM 入参）
3. `nodes.py` 各个 LangGraph 节点内部流转。

```python
# engines/host_agent/models.py
"""
host_agent/models.py
Host本地领域模型；仅host_agent包内部使用。
注意：跨组件公共研判输出模型 SectionJudgement 在 contracts/judgement.py，不要在此拷贝。
"""
from dataclasses import dataclass
from typing import Literal, Any


@dataclass(frozen=True)
class AgentSectionOutput:
    """单一个上游Agent产出的单章节输出；来自SECTION_READY事件解析。"""
    source: Literal["insight", "media"]
    section_key: str    # 总结对应的key!  engines/contracts/section_definitions.py
    body: str           # 章节内容

    @classmethod
    def from_section_ready_event(
            cls,
            event_payload: dict[str, Any]
    ) -> "AgentSectionOutput":
        """从章节就绪事件载荷构造 Agent 章节输出。"""
        return cls(
            source=event_payload["source"],
            section_key=event_payload["section_key"],
            body=event_payload["body"]
        )


@dataclass(frozen=True)
class AgentSectionPair:
    """就绪配对：同一个section_key，同时具备insight和media的输出；送入HostSectionJudge做LLM研判。"""
    section_key: str    # 总结对应的key!
    title: str          # 章节标题
    insight: AgentSectionOutput
    media: AgentSectionOutput
```

### 2.2 文件 2：`engines/contracts/judgement.py`

定义主持人单章节结构化裁决`SectionJudgement`；LLM 结构化输出 schema、内存缓存、磁盘`judgements.json`序列化 / 回读全部复用；

**把 Markdown 渲染逻辑收敛到本文件**：`@property content`直接对外输出讨论区 markdown 文本；配套工具函数`render_judgement_markdown`、`format_markdown_list`；

**传递**：host_agent -> 外 (缓存json文件/前端反馈)

1. `host_agent/section_judge.py`：LLM 结构化输出，产出`SectionJudgement`对象；
2. `host_agent/section_pair_store.py`：内存缓存`list[SectionJudgement]`；
3. `host_agent/nodes.py`：调用`judgement.content`拿到渲染好 markdown，构造`HostDiscussionMessageEvent`；
4. `host_agent/section_ready_listener.py`：task 内存快照持有该对象列表；
5. **外部任务管理器**：读取快照，序列化结构化字段写入`judgements.json`；**注意：序列化不会写入 content 属性**；
6. **报告引擎**：读取磁盘`judgements.json`，反序列化为`SectionJudgement`对象；既可以读取结构化字段做冲突高亮，也可以调用`.content`获取完整 markdown 文本。

> **跨包！不属于 host_agent 私有**；Host、任务管理器、报告引擎三方共用同一份模型!

```python
"""主持人结构化裁决契约:Host 与 Report 引擎共享的裁决模型与 Markdown 渲染。"""

from pydantic import BaseModel, Field


def format_markdown_list(items: list[str]) -> str:
    """渲染无序列表"""
    return "\n".join(f"- {item}" for item in items) or "- 暂无"


def render_judgement_markdown(judgement: "SectionJudgement") -> str:
    """将结构化裁决渲染为 Markdown,标题层级按嵌入上下文调整。"""
    heading_level = "#" * 3
    blocks = [
        judgement.host_judgement or "暂无研判",
        f"{heading_level} 双方一致观点\n"
        f"{format_markdown_list(judgement.aligned_points)}",
        f"{heading_level} 关键分歧\n"
        f"{format_markdown_list(judgement.conflicts)}",
        f"{heading_level} 证据情况与信息缺口\n"
        f"{judgement.evidence_review or '暂无补充'}",
    ]
    return "\n\n".join(blocks)


class SectionJudgement(BaseModel):
    """主持人对单个章节的结构化裁决。
    跨模块公共契约：Host产出、磁盘judgements.json序列化、报告引擎读取全部复用；
    .content 是@property运行时计算属性，**不会序列化写入磁盘json**；磁盘仅保存原始结构化字段。
    """
    #aligned_points：哪些是两边都认可的确定事实（共识，list）
    # conflicts：哪些是两边都有信息但是真的打架（真冲突，list）
    # evidence_review：哪些资料缺、哪边视角没覆盖、证据质量怎么样（证据缺口，长文本，不输出观点）
    # host_judgement：主持人综合全部信息，给出本章最终综合研判（主持人总结，长文本，面向决策者）
    # section_key：元数据：标记这份裁决归属哪一章，用于路由、索引、回填报告
    section_key: str
    aligned_points: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    evidence_review: str
    host_judgement: str

    @property
    def content(self) -> str:
        """渲染讨论区展示用的 Markdown 文本。运行时动态计算，不落地磁盘。"""
        return render_judgement_markdown(self)
```

### 2.3 文件 3: `engines/common/events.py` 

全局事件总线模型 + 发布订阅工具

全系统进程内事件总线的**标准消息信封 + 发布订阅工具库**；

1. 枚举全部事件类型；定义事件 Pydantic 模型：`SectionReadyEvent`、`HostDiscussionMessageEvent`；
2. 提供底层原语：`subscribe/unsubscribe/publish`通用回调机制；
3. 封装业务快捷函数：`publish_section_ready`（上游 Agent 发布章节就绪）、`publish_host_discussion_message`（Host 发布讨论消息）；

> Host 角色：**只调用提供好的 publish 快捷函数，禁止修改事件定义、禁止修改底层订阅发布实现**。

**事件 1**：`SectionReadyEvent` / `EventType.SECTION_READY`

Insight/Media 每完成一个章节，向外广播章节就绪事件；Host 监听器订阅该事件，作为 Host 的输入源。

**传递**：

`insight_agent` / `media_agent` 图节点 → `publish_section_ready()` → 事件总线 → `host_agent/section_ready_listener.py` 监听器消费。

**事件 2**：`HostDiscussionMessageEvent` / `EventType.HOST_DISCUSSION_MESSAGE`

host 产出虚拟研讨会的单条消息；消息分两类：

- Agent 发言：insight/media 原始章节正文截断后的文本；
- Host 主持人发言：直接读取`SectionJudgement.content`（property 渲染好的 markdown）填入`content`字段；

**传递**：

`host_agent/nodes.py` 构造事件对象 → 调用`publish_host_discussion_message()` → 事件总线 → `host_agent/service.py`（内存缓冲） → FastAPI 路由 → 前端页面。

```python
"""
# common/events.py
## 模块定位：进程内存内事件总线（同步回调式事件系统）
> 重要：这是**单机进程内内存事件总线，不是分布式MQ**；仅用于本服务内部模块解耦通信，不能跨机器。

## 核心能力
1. 定义全系统标准事件枚举 EventType；
2. 定义标准事件Pydantic数据模型：
   - SectionReadyEvent：Agent单章节产出完成事件；HostAgent的输入事件
   - HostDiscussionMessageEvent：Host主持人输出的虚拟研讨会消息事件，供给前端
3. 提供底层原语：subscribe / publish / unsubscribe，实现订阅‑回调模式；
4. 提供业务层快捷发布工具函数 publish_section_ready / publish_host_discussion_message；
   > 业务代码优先调用快捷发布函数，不要直接调用底层publish，便于统一埋点、日志、格式校验。

## 关键实现约束（踩坑点）
1. publish发布时，调用 event.model_dump()，**总线流转的是普通dict字典，不是Pydantic对象实例**；
   订阅者回调拿到payload是dict；需要手动解析为Pydantic模型，不要直接强转。
2. 事件回调是**同步执行**：publish会串行调用所有订阅者callback；回调内部不要做耗时IO、不要长时间阻塞；耗时逻辑丢到后台协程队列。
3. 内置异常隔离：单个订阅callback抛异常，只打印error日志，**不会打断其他订阅者执行，也不会向上抛给发布方**。
4. unsubscribe：传入callback函数对象，会从全部事件类型的订阅集合移除该回调。
5. 内存总线：进程重启，内存订阅关系、队列中未分发事件全部丢失；生产如需持久化/跨实例，需要外接MQ。

## 事件流转一览
### 1. SECTION_READY
生产方：insight_agent / media_agent（上游两个研究Agent）
消费方：host_agent/section_ready_listener.py（Host监听器）
数据：task_id、source(agent角色)、section_key章节id、body章节正文

### 2. HOST_DISCUSSION_MESSAGE
生产方：host_agent/nodes.py（Host LangGraph节点）
消费方：
  ① host_agent/service.py：内存缓冲讨论消息，给API查询前端展示
  ② 可扩展：日志、事件落库持久化组件
数据：task_id、source[insight/media/host]、content渲染后markdown、section_key
"""

from enum import Enum
from typing import Any, Callable, Literal, Mapping

from loguru import logger
from pydantic import BaseModel

from engines.contracts.agent_rules import role_display_name


class EventType(str, Enum):
    """
    全系统事件类型枚举。
    所有业务事件都在此注册，统一管理事件字符串常量，避免魔法字符串散落业务代码。

    事件分类：
    - ROLE_*：Agent执行进度、错误、最终结果类通用事件
    - SECTION_READY：【核心】Agent单章节生成完毕，通知下游Host主持人模块
    - HOST_DISCUSSION_MESSAGE：【核心】Host主持人产出虚拟研讨会消息事件，用于前端讨论区
    """
    ROLE_PROGRESS = "role_progress"          # Agent执行进度更新事件
    ROLE_ERROR = "role_error"                # Agent执行报错事件
    ROLE_RESULT = "role_result"              # Agent整体全部执行完成返回总结果
    # 以上 media/insight -> 前端返回进度
    
    # 
    SECTION_READY = "section_ready"         # 单章节产出就绪事件；Host模块输入源
    # 接收 media/insight -> host 
    HOST_DISCUSSION_MESSAGE = "host_discussion_message"  # Host输出讨论消息事件
    # host -> 前端

# todo 新添加内容
class RoleProgressEvent(BaseModel):
    """
    角色增量进度更新事件（对应EventType.ROLE_PROGRESS）
    触发时机：角色启动、内部各个业务节点执行完成、百分比变更；可多次发布。
    注意：当前模型**不携带结构化section_key**；单章节信息只能放在message字符串内；
    字段：
        task_id: 全局任务唯一id
        role: 角色枚举 "insight" / "media"
        status: 状态字符串：starting/searching/planning/summary 等，由各个node上报传入
        message: 人类可读进度描述文案，前端UI展示用
        progress_pct: 当前角色整体进度百分比，0‑100整数
    """
    task_id: str
    role: str
    status: str
    message: str
    progress_pct: int = 0

# todo 新添加内容
class RoleResultEvent(BaseModel):
    """
    角色执行成功终态事件（EventType.ROLE_RESULT）
    触发时机：insight/media整个角色全部业务流程完整执行完毕，无异常；一个角色任务只发布一次。
    代表：该role下全部证据检索、证据处理、全部5个章节摘要全部生成完成；
    字段：
        task_id:全局任务id
        role: "insight" / "media"
    """
    task_id: str
    role: str


# todo 新添加内容
class RoleErrorEvent(BaseModel):
    """
    角色执行失败终态事件（EventType.ROLE_ERROR）
    触发时机：orchestrator顶层捕获该role任务的未处理异常；
    局限：仅捕获**整个Agent任务顶层抛出的异常**；如果异常发生在graph内部node，被LangGraph内部捕获吃掉，不会走到这里，不会发布ROLE_ERROR；
    字段：
        task_id:全局任务id
        role:发生异常的角色
        error: 异常字符串描述，前端错误提示展示
    """
    task_id: str
    role: str
    error: str


class SectionReadyEvent(BaseModel):
    """
    章节就绪事件：上游Insight/Media Agent完成**单个章节**之后发布。
    > 生产：insight_agent / media_agent，调用 publish_section_ready
    > 消费：host_agent.section_ready_listener 监听器订阅该事件，作为Host模块入口输入

    注意：
    - source字段为字符串，不一定是严格Literal；角色展示请统一使用 role_display_name(source)，不要硬编码判断字符串；
    - body：该章节完整生成正文，注意正文可能很大，事件总线传递大字符串会占用内存；超长正文建议传对象存储URL。
    - 该事件**每完成一个章节就发一次**；一个task会产生N次SECTION_READY。
    """
    task_id: str          # 任务全局唯一ID，用来区分不同用户的舆情分析任务
    source: str           # 产出该章节的Agent角色："insight" / "media"；通用字符串，不强制Literal
    section_key: str      # 章节唯一标识，来自 SECTION_DEFINITIONS，例如 bg_overview risk_analysis
    body: str             # 该章节Agent生成的完整正文内容


class HostDiscussionMessageEvent(BaseModel):
    """
    Host虚拟研讨会讨论消息事件。
    > 生产：host_agent/nodes.py，构建对象后调用 publish_host_discussion_message
    > 消费：HostService内存缓冲 → FastAPI接口 → 前端页面讨论区；也可以订阅做事件持久化落库

    业务区分source：
    - source="insight"：Insight私域Agent的章节发言，content是截断后的章节正文
    - source="media"：Media公域Agent的章节发言，content是截断后的章节正文
    - source="host"：Host主持人裁决发言，content = SectionJudgement.content 属性渲染完成的Markdown

    重要：content字段**永远是给前端直接展示的渲染后Markdown字符串**；
    结构化原始裁决数据不在这个事件里；结构化数据保存在Host内存快照，由任务管理器写入 judgements.json。
    """
    task_id: str
    source: Literal["insight", "media", "host"]  # 这条讨论消息是谁发出的
    content: str                                 # 前端直接渲染展示的markdown文本
    section_key: str                             # 该消息归属哪个业务章节tab


# ====================== 底层事件总线原语（不要业务直接调用，优先用业务封装函数） ======================

"""
事件回调函数签名定义：
回调入参：(事件类型枚举, model_dump之后的dict载荷)
重点：callback收到的payload是dict，**不是Pydantic模型实例**，需要业务代码手动解析。
"""
EventCallback = Callable[[EventType, dict[str, Any]], None]

# 全局订阅注册表
# key: EventType 事件类型
# value: set[EventCallback] 该事件的全部订阅回调函数集合
# 使用set：避免同一个callback重复订阅造成重复执行
_subscribers: dict[EventType, set[EventCallback]] = {}


def subscribe(event_type: EventType, callback: EventCallback):
    """
    订阅某一类事件。
    :param event_type: 需要监听的事件类型枚举
    :param callback: 回调函数，签名 EventCallback；回调入参是dict载荷，非Pydantic对象
    注意：回调函数内部禁止阻塞、禁止长耗时IO；publish是同步串行调用全部回调；耗时逻辑请丢到asyncio队列。
    重复传入同一个callback函数对象，set会自动去重，不会重复触发。
    """
    _subscribers.setdefault(event_type, set()).add(callback)
    # 方法(事件类型,接收参数dict)-> {事件类型:(方法,方法,方法),其他类型:(1,2,3)}


def publish(event_type: EventType, data: dict[str, Any]):
    """
    底层通用发布原语：发布一个事件，同步调用该事件全部订阅回调。
    :param event_type: 事件类型枚举
    :param data: 已经model_dump完成的dict载荷；**禁止传入Pydantic实例，必须传dict**

    内置异常隔离：
    遍历订阅者时使用 list()做快照；避免回调内部订阅集合发生变化引发迭代异常；
    单个callback抛出异常，捕获、打印error日志；**不会终止循环，不会把异常抛给发布方**。

    业务代码禁止直接调用本函数；请调用上层业务封装：publish_section_ready / publish_host_discussion_message；
    上层封装会负责Pydantic模型序列化、日志打印、后续统一埋点扩展。
    """
    # 取当前订阅者快照，防止回调中增删订阅导致迭代器异常
    callback_list = list(_subscribers.get(event_type, set()))
    for callback in callback_list:
        try:
            callback(event_type, data)
        except Exception as exc:
            logger.error(f"事件订阅者执行失败 event_type={event_type}, err={exc}")


def unsubscribe(callback: EventCallback):
    """
    取消回调函数在**全部事件类型**上的订阅。
    :param callback: 需要取消的回调函数对象（必须和subscribe传入的是同一个函数引用）
    > 使用场景：服务停止、组件销毁的时候调用，防止内存泄漏、僵尸回调。
    > 注意：只根据函数对象匹配；lambda匿名函数无法取消订阅，不要用lambda做订阅回调。
    """
    for subscribers in _subscribers.values():
        subscribers.discard(callback)


# ====================== 业务层快捷发布封装函数（业务代码优先调用这些） ======================
# media/insight -> host
def publish_section_ready(
        state: Mapping[str, Any],
        section: Mapping[str, Any]
):
    """
    【上游Agent调用】构造并且发布 SECTION_READY 章节就绪事件。
    > 调用方：insight_agent / media_agent 的LangGraph节点，单章节生成完成后触发。
    :param state: Agent graph运行state，从中取出task_id、role角色
    :param section: graph内章节输出dict，包含section_key、body字段
    内部逻辑：
    1. 从graph state提取task_id、role；
    2. 组装SectionReadyEvent Pydantic模型；
    3. model_dump转为dict，调用底层publish；
    4. 打印业务日志，标记哪个Agent、哪个章节发布就绪。
    """
    role = state["role"]
    agent_name = role_display_name(role)
    event = SectionReadyEvent(
        task_id=state["task_id"],
        source=role,
        section_key=section["section_key"],
        body=section.get("body", "")
    )
    publish(EventType.SECTION_READY, event.model_dump())
    logger.info(f"【{agent_name}】 发布 [章节{event.section_key}] SECTION_READY 事件")

# host -> service -> fastapi -> 前端
def publish_host_discussion_message(event: HostDiscussionMessageEvent):
    """
    【Host模块调用】发布HOST_DISCUSSION_MESSAGE虚拟研讨会消息事件。
    > 调用方：host_agent/nodes.py 业务节点；构造完成HostDiscussionMessageEvent对象后调用。
    :param event: 已经填充完成的Pydantic HostDiscussionMessageEvent实例
    内部：模型dump为dict，调用底层publish；
    所有Host对外讨论消息统一走这个入口；后续可以在此处统一加埋点、事件持久化开关。
    """
    publish(EventType.HOST_DISCUSSION_MESSAGE, event.model_dump())

# ------------------- 业务层封装发布工具函数（业务代码统一调用入口） -------------------
def publish_role_progress(event: RoleProgressEvent):
    """发布角色研究进度事件【进度模块】
    入参：强类型RoleProgressEvent pydantic对象；内部model_dump转dict，调用底层publish；
    调用方：orchestrator._publish_progress，接收来自Agent graph各个node的ProgressUpdate回调。
    """
    publish(EventType.ROLE_PROGRESS, event.model_dump())


def publish_role_result(event: RoleResultEvent):
    """发布角色研究结果成功事件【进度模块】
    角色全部执行完成终态；入参RoleResultEvent pydantic模型。
    """
    publish(EventType.ROLE_RESULT, event.model_dump())


def publish_role_error(event: RoleErrorEvent):
    """发布角色研究错误异常事件【进度模块】
    角色顶层执行失败终态；入参RoleErrorEvent pydantic模型。
    """

```

> 踩坑清单 events.py
>
> 1. `SectionReadyEvent.source`是 str，不是 Literal；不要在 Host 内部写死 Literal 做解析；展示名称统一用`role_display_name()`；
> 2. 业务代码优先调用封装好的`publish_host_discussion_message`，不要直接调用底层`publish()`；统一日志、后续埋点可集中改造；
> 3. 底层 publish 已经做了订阅者异常隔离：**某一个订阅回调抛异常，不会把发布方搞崩**；但是业务消费回调（监听器）内部依然建议自己加 try‑except，防止业务逻辑异常；
> 4. 事件总线传递的是`model_dump()`之后的**dict 字典**，不是 Pydantic 对象实例！监听器收到回调 payload 是 dict，需要手动解析成模型。

### 2.4 文件 4:  `engines/host_agent/state.py`

 Host LangGraph State（快照模式）

每一条`SECTION_READY`事件触发一次 Graph 短生命周期调用；state 承载本次调用全部输入、中间临时产物；

> 快照模式：
>
> 1. 监听器从内存`_host_states[task_id]`取出该 task 上一轮完整 state 快照；
> 2. 组装本次调用`invocation_state`送入`graph.ainvoke()`；
> 3. Graph 全部节点执行完毕返回全新`updated_state`；
> 4. 监听器**完整覆盖回写**`_host_states[task_id] = updated_state`；
>
> 重要：state 里面的`section_pair_store`是**快照内的实例**，不是外部全局对象引用；Graph 内部全部操作这份快照里的对象；**state 本身不落磁盘；磁盘产物由外部任务管理器读取 state 快照内部的`judgements`列表，再序列化写入 judgements.json**。

**传递**：

1. `section_ready_listener.py`（监听器组装快照） → `host_agent/graph.py`（LangGraph 图实例）
2. Graph 内部流转：`graph.py` → `nodes.py`三大业务节点；
3. Graph 执行结束：`updated_state`传回`section_ready_listener.py`，写入进程内存`_host_states`字典。

```python
# engines/host_agent/state.py
"""
流转范围：仅host_agent包内部：section_ready_listener ↔ graph ↔ nodes；
不经过事件总线；不直接写磁盘。
"""
from typing import Any, TypedDict

from engines.common.events import HostDiscussionMessageEvent
from engines.contracts.judgement import SectionJudgement
from engines.host_agent.section_pair_store import SectionPairStore # 此处后补


class HostState(TypedDict, total=False):
    """Host LangGraph单次调用State；快照模式"""
    task_id: str
    # 本次触发Graph执行的原始SECTION_READY事件载荷，事件总线回调拿到的dict
    event_payload: dict[str, Any]  # media/insight -> 发布的dict数据
    # 快照内的配对存储实例；本次Graph全部配对、就绪判断都操作该store
    section_pair_store: SectionPairStore # 存储证据对 -> 检查 是否凑齐了一对
    # 已经完成的结构化裁决缓存；类型是公共契约SectionJudgement对象列表
    judgements: list[SectionJudgement]  # 存储研判结果  5
    # 本次Graph调用新产出的全部讨论事件对象；Graph结束，监听器取出批量publish总线
    discussion_events: list[HostDiscussionMessageEvent]  # 本次要发送给前端的
    # 本次generate节点生成的单条裁决；瞬时字段；仅本次调用generate→apply节点之间传递
    section_judgement: SectionJudgement | None # 本次研判结果
```

### 2.5 完整对比小结

| 文件                     | 模型 / 容器                         | 核心干什么                                                   | **在哪几个 py 之间传递**                                     | 是否跨包 / 是否落磁盘                                        |
| :----------------------- | :---------------------------------- | :----------------------------------------------------------- | :----------------------------------------------------------- | :----------------------------------------------------------- |
| `host_agent/models.py`   | Host 本地领域模型                   | Host 内部：描述单 Agent 章节输出、双 Agent 就绪配对；作为 LLM 研判入参 | `section_ready_listener` ↔ `section_pair_store` ↔ `section_judge` ↔ `nodes.py` | 仅 host_agent 包内；**不落磁盘，报告引擎不可见**             |
| `contracts/judgement.py` | 跨模块公共契约 `SectionJudgement`   | 结构化裁决模型 + 内置 @property `.content` Markdown 渲染；LLM 输出校验、内存缓存、磁盘 json 序列化、报告引擎解析；**渲染逻辑全部收敛在此** | `section_judge` ↔ `section_pair_store` ↔ `nodes.py` ↔ `section_ready_listener` ↔ 任务管理器 ↔ 报告引擎 | ✅跨包；**结构化字段序列化写入 judgements.json；`.content`是运行时属性，不存磁盘** |
| `common/events.py`       | 全局事件总线消息信封 + 发布订阅工具 | 模块间异步通信；定义 SECTION_READY、HOST_DISCUSSION_MESSAGE；提供 publish/subscribe 工具与快捷发布函数 | `insight/media_agent` → Host 监听器；Host nodes → HostService → API 路由 → 前端 | ✅全系统共享；事件是内存 dict 流转；事件本身默认不落盘，可额外做事件持久化 |
| `host_agent/state.py`    | LangGraph 编排层状态容器（快照）    | 单次 Graph 调用输入 + 中间临时数据；task 全量内存快照载体；快照模式 | `section_ready_listener` ↔ `graph.py` ↔ `nodes.py`           | 仅 host_agent 包内；**state 本身不落磁盘；任务管理器读取 state 内部 judgements 字段再写文件** |

## 3 Host 核心能力层

> 本章定位：Host 能力层，是 LangGraph 节点所依赖的底层工具集合。本层只做纯能力实现，**不编排业务流程、不订阅事件、不做 IO、不发布事件**；所有能力被后续`nodes.py`业务节点调用。
>
> 模块清单：
>
> - 3.1 section_pair_store.py：章节配对内存存储
> - 3.2 section_judge.py：Host LLM 研判器
> - 3.3 discussion_events.py：讨论事件转换器

### 3.1 section_pair_store.py：章节配对内存存储

#### 3.1.1 主要作用

`SectionPairStore`是**HostState 快照内部的内存存储对象，禁止创建全局单例**，每一个 task_id 对应一份独立实例。

核心职责：

1. 接收由`SECTION_READY`事件解析得到的`AgentSectionOutput`，按`section_key`做分组缓存；
2. 等待同一个`section_key`集齐`insight`与`media`双端输出，组装成`AgentSectionPair`就绪配对；
3. 判断章节配对就绪状态，过滤掉已经完成研判的章节，避免重复调用 LLM；
4. 缓存 LLM 产出的结构化裁决`SectionJudgement`；
5. 对外提供查询接口：获取就绪配对、按章节 key 查询裁决、导出全部裁决列表。

边界约束：

1. 只做内存缓存，**不直接操作磁盘**；磁盘落盘`judgements.json`由外部任务管理器读取快照中的 judgements 列表完成；
2. 支持上游 Agent 重跑同一个章节，相同`section_key+source`会覆盖旧输出；
3. 区分三种状态：未就绪（仅单边到达）、已就绪（双边全部到达，待研判）、已研判（已经生成`SectionJudgement`，不再送入 LLM）；
4. 只负责内存增查，不调用 LLM、不发布事件，职责单一。

#### 3.1.2 在哪些 py 之间传递

1. `section_ready_listener.py`：解析事件 dict 生成`AgentSectionOutput`，调用`append_output(output)`存入存储；
2. 存储实例保存在`HostState`快照内部，随快照在`graph.py`与`nodes.py`之间传递；
3. `nodes.py generate_judgement_node`：调用`get_ready_pairs()`获取就绪配对，传给`section_judge.py`执行 LLM 研判；
4. `nodes.py apply_judgement_node`：LLM 生成`SectionJudgement`之后，调用`save_judgement(judgement)`保存裁决；
5. 外部任务管理器：调用`list_all_judgements()`获取全部裁决列表，序列化写入磁盘`judgements.json`。

#### 3.1.3 完整源码

```python
from engines.contracts.section_definitions import SECTION_DEFINITIONS
from engines.host_agent.models import AgentSectionOutput, AgentSectionPair
from typing import cast
# 省略导入：AgentSectionOutput, AgentSectionPair, SECTION_DEFINITIONS

# 需要集齐的两个数据源来源标识：insight私域、media公域
_REQUIRED_SOURCES = ("insight", "media")


class SectionPairStore:
    """
    章节配对内存存储
    按章节key累积保存 Insight / Media 两个Agent输出；
    提供判断就绪、获取待研判配对、标记已研判、全局完成状态判断。
    仅内存逻辑，无IO、无LLM调用，可独立单元测试。
    """

    def __init__(self) -> None:
        # key: section_key 章节唯一标识
        # value: dict[source, AgentSectionOutput]，key为来源"insight"/"media"，值为Agent章节输出对象
        self._outputs_by_section: dict[str, dict[str, AgentSectionOutput]] = {}
        # 已经完成Host研判的章节key集合，避免重复研判同一章节
        self._judged_sections: set[str] = set()

    def store_output(self, output: AgentSectionOutput) -> None:
        """
        保存单份Agent章节输出。
        :param output: Agent章节输出对象，携带 section_key、source(insight/media)、章节正文等信息
        逻辑：按section_key分组，再按来源source存入字典；同一来源同一章节会覆盖旧数据。
        """
        # 不存在该章节则新建空dict，再把该来源输出存入
        self._outputs_by_section.setdefault(output.section_key, {})[
            output.source
        ] = output

    def has_ready_pair(self) -> bool:
        """
        判断：是否存在【双来源齐全，并且还没有做过研判】的章节配对。
        :return: True 存在待研判配对；False 暂无可以研判的配对
        遍历全局固定五维章节配置，任意一个满足就绪条件即返回True。
        """
        return any(self._is_pair_ready(section_key) for section_key in SECTION_DEFINITIONS)

    def get_ready_pair(self) -> AgentSectionPair:
        """
        获取**第一个**待研判的章节配对，严格遵循SECTION_DEFINITIONS定义的固定章节顺序。
        :raises StopIteration: 没有就绪配对时会抛出（调用方必须先调用 has_ready_pair() 判断）
        :return: 组装完成的 AgentSectionPair，包含 section_key、title、insight、media两份章节输出
        """
        section_key = next(
            section_key
            for section_key in SECTION_DEFINITIONS
            if self._is_pair_ready(section_key)
        )
        return self._build_section_pair(section_key)

    def mark_judged(self, section_key: str) -> None:
        """
        标记指定章节已经完成Host研判。
        :param section_key: 章节唯一key
        加入 _judged_sections集合，后续 _is_pair_ready 会直接跳过该章节，防止重复LLM研判。
        """
        self._judged_sections.add(section_key)

    def all_sections_judged(self) -> bool:
        """
        判断：**全部五维固定章节是否都已经完成研判**。
        :return: True 所有章节研判完毕；False 还有章节待研判
        使用issuperset：判断已研判集合是否包含全部定义的章节key。
        """
        return self._judged_sections.issuperset(SECTION_DEFINITIONS)

    def _is_pair_ready(self, section_key: str) -> bool:
        """
        【私有辅助方法】判断单个章节是否满足研判就绪条件
        就绪两个条件必须同时成立：
        1. 该章节**尚未被标记为已研判**；
        2. 该章节同时集齐 insight、media 两个来源的输出。
        :param section_key: 待检测章节key
        :return: True 配对就绪，可以执行LLM研判；False 不满足条件
        """
        outputs = self._outputs_by_section.get(section_key, {})
        return section_key not in self._judged_sections and all(
            source in outputs for source in _REQUIRED_SOURCES
        )

    def _build_section_pair(self, section_key: str) -> AgentSectionPair:
        """
        【私有辅助方法】根据section_key组装AgentSectionPair配对对象
        从缓存取出insight、media两份输出，拼接章节标题，构造配对结构体。
        :param section_key: 就绪章节key
        :return: AgentSectionPair 供Host LLM研判器直接消费
        前置调用保证：_is_pair_ready已经为True，两个source一定存在，不会报KeyError。
        """
        outputs = self._outputs_by_section[section_key]
        return AgentSectionPair(
            section_key=section_key,
            title=SECTION_DEFINITIONS[section_key].title,
            insight=outputs["insight"],
            media=outputs["media"]
        )
```

### 3.2 section_judge.py：Host LLM 研判器

#### 3.2.1 干什么

能力层工具类，被`nodes.py generate_judgement_node`节点调用。

输入：已经配对就绪的`AgentSectionPair`，同一个`section_key`集齐 insight 与 media 双份章节输出。

输出：公共契约模型`SectionJudgement`结构化裁决对象。

核心职责：

1. 将配对对象组装为 LLM 可识别的 JSON 上下文，对 insight、media 正文做长度截断，控制 prompt 总 token；
2. 加载 Host 专属 system、user prompt；
3. 使用 role=host 的独立 LLM 配置调用大模型，开启结构化输出校验；
4. 防御性强制覆盖`section_key`：不信任 LLM 输出的 section_key，强制使用输入 pair 的 section_key，规避大模型幻觉造成章节张冠李戴。

边界约束：

1. 本类只做 LLM 研判；不访问存储、不发布事件、不做磁盘 IO；纯能力，支持独立单元测试；
2. 业务研判规则全部下沉到`prompts/host.py`的 system prompt，Python 代码不写业务判断；
3. LLM 调用发生网络异常、结构化 schema 校验失败，会向外抛出异常；上层节点、监听器捕获异常，该章节不会标记已研判，下一次 SECTION_READY 事件到达可以重试。

#### 3.2.2 在哪些 py 之间传递

1. `section_pair_store.py`：取出就绪`AgentSectionPair` → `nodes.py generate_judgement_node`；
2. `nodes.py generate_judgement_node`：将 pair 传入`HostSectionJudge.judge_section(pair)`；
3. `HostSectionJudge`调用 LLM 生成`SectionJudgement`，返回给 generate 节点；
4. generate 节点将`SectionJudgement`写入 HostState 快照瞬时字段`section_judgement`，交给后续 apply 节点；
5. 依赖导入：
   - 入参模型：`host_agent/models.py AgentSectionPair`
   - 输出模型：`contracts/judgement.py SectionJudgement`
   - LLM 客户端：`engines/common/llm.py LLMClient`
   - Prompt 常量：`engines/prompts/host.py`

#### 3.2.3 完整源码

```python
"""
engines/host_agent/section_judge.py
Host LLM研判器｜能力层工具类

归属：Host能力层；被 generate_judgement_node LangGraph节点调用。

职责：接收已经配对就绪 AgentSectionPair，调用Host专用LLM，产出结构化裁决 SectionJudgement。

边界：只做LLM研判；不操作存储、不发布事件、不磁盘IO；纯能力，支持独立单元测试。

数据流：
section_pair_store(取出就绪AgentSectionPair)
        → nodes.generate_judgement_node
            → HostSectionJudge.judge_section(pair)
                → LLM生成结构化输出
                    → 返回 SectionJudgement 回到nodes节点，写入state瞬时字段

关键业务防御点：
1. insight/media正文各自截断前3000字符，控制prompt总token；
2. 组装结构化JSON上下文给到LLM，提升结构化输出稳定性；
3. 强制覆盖section_key：不信任LLM返回的section_key字段；使用输入pair真实section_key做model_copy更新；
   规避大模型幻觉：输入A章节，LLM输出B章节key，造成报告、讨论区全部张冠李戴。

Prompt约束全部下沉prompts/host.py，代码不写业务规则。
业务铁律：单方信息缺失不等于实质性冲突；不能凭空编造原始两份材料不存在的事实。

单元测试提示：
- 可mock llm_client.generate_object返回mock SectionJudgement；
- 重点回归防御逻辑：即使LLM返回错误section_key，输出会被强制覆盖成输入pair的key。

优化建议（仅教案记录，不改业务源码）：
当前 llm_client 是类静态属性；单元测试mock静态属性语法繁琐；建议改为构造函数注入llm_client，build_graph的时候注入judge实例，mock会非常简单。
"""
import json
from langchain_core.prompts import PromptTemplate

from engines.common.llm import LLMClient
from engines.contracts.judgement import SectionJudgement
from engines.host_agent.models import AgentSectionPair
from engines.prompts.host import (
    HOST_SECTION_JUDGE_SYSTEM_PROMPT,
    HOST_SECTION_JUDGE_USER_PROMPT
)


class HostSectionJudge:
    """调用 Host 角色LLM，对 Insight 与 Media 的同章节就绪配对输出，执行结构化研判。"""
    # 静态类属性：Host角色独立LLM配置 role="host"，和insight/media模型配置隔离
    llm_client: LLMClient = LLMClient.from_role("host")

    async def judge_section(
            self,
            section_pair: AgentSectionPair
    ) -> SectionJudgement:
        """
        对一组已经配对就绪的章节，执行Host结构化研判。
        :param section_pair: 就绪配对对象，同一个section_key集齐insight+media双份输出
        :return: SectionJudgement 结构化裁决对象；section_key已经被代码强制覆盖，不使用LLM输出的key
        """
        # 1.组装LLM输入上下文JSON字符串
        judgement_evidence = self._build_judgement_context(section_pair)

        # 2.填充user prompt模板
        prompt = PromptTemplate.from_template(HOST_SECTION_JUDGE_USER_PROMPT).format(
            judgement_evidence=judgement_evidence
        )

        # 3.调用Host角色LLM，指定输出schema=SectionJudgement，做结构化输出校验
        judgement = await self.llm_client.generate_object(
            HOST_SECTION_JUDGE_SYSTEM_PROMPT,
            prompt,
            SectionJudgement,
        )

        # 核心防御：强制覆盖section_key，不信任LLM输出
        # 风险：大模型幻觉，输入是A章节，LLM返回judgement里面section_key错写成别的章节；
        # 使用输入pair的真实section_key覆盖，杜绝后续存储、事件、报告全部张冠李戴BUG
        return judgement.model_copy(update={"section_key": section_pair.section_key})

    def _build_judgement_context(
            self,
            section_pair: AgentSectionPair,
    ) -> str:
        """
        组装当前双Agent同章节输出的LLM上下文。
        输出：json字符串给到user prompt；
        处理：insight、media正文各截断前3000字符，防止prompt超长token爆炸；
        结构化JSON入参，相比直接塞大段自由文本，LLM更容易区分两块材料边界，提升结构化输出稳定性。
        """
        judgement_context = {
            "section": {
                "key": section_pair.section_key,
                "title": section_pair.title,
            },
            "insight": {"body": section_pair.insight.body[:3000]},
            "media": {"body": section_pair.media.body[:3000]},
        }
        return json.dumps(judgement_context, ensure_ascii=False)
```

#### 3.2.4 API 方法解读

| 方法                           | 作用                              | 调用方                           | 重点说明                                                     |
| :----------------------------- | :-------------------------------- | :------------------------------- | :----------------------------------------------------------- |
| judge_section(section_pair)    | 对外主入口；完整一次 LLM 研判流程 | nodes.py generate_judgement_node | 入参必须是配对就绪的 AgentSectionPair；返回 SectionJudgement；强制覆盖 section_key |
| _build_judgement_context(pair) | 组装 JSON 上下文，正文截断        | judge_section 内部私有           | insight/media 各截断 3000；结构化 JSON 入参，提升 LLM 结构化稳定性 |

### 3.3 discussion_events.py：讨论事件转换器

#### 3.3.1 干什么

能力层薄转换工具，被`collect_agent_output_node`、`apply_judgement_node`两个 LangGraph 节点调用。

本模块只做**对象转换，零业务逻辑**，提供两个转换能力：

1. `build_agent_discussion_event`：`AgentSectionOutput`（上游单 Agent 章节输出）→ `HostDiscussionMessageEvent`总线事件；Agent 正文截断前 2000 字符，用于前端讨论区预览；
2. `build_judgement_discussion_event`：`SectionJudgement`结构化裁决对象 → `HostDiscussionMessageEvent`总线事件；直接读取`judgement.content`（`contracts/judgement.py`中 @property 运行时渲染的 Markdown）。

边界约束：

1. 本文件不调用 LLM、不访问存储、**不调用 publish 发布事件**；仅仅构造 Pydantic 事件对象；
2. nodes 只把事件对象塞进 state ["discussion_events"] 列表；Graph 执行结束，由`section_ready_listener`监听器统一批量 publish 事件总线；
3. Host 主持人消息 Markdown 渲染逻辑 100% 收敛在`contracts/judgement.py`的`@property content`；本文件绝不复制渲染代码，避免两份渲染逻辑分裂。

#### 3.3.2 在哪些 py 之间传递

1. `collect_agent_output_node(nodes.py)`调用`build_agent_discussion_event`：入参`AgentSectionOutput`，产出`HostDiscussionMessageEvent`，写入 state.discussion_events；
2. `apply_judgement_node(nodes.py)`调用`build_judgement_discussion_event`：入参`SectionJudgement`，读取`.content` property，产出 Host 讨论事件对象，写入 state.discussion_events；
3. Graph 执行完毕，监听器取出 state.discussion_events，循环调用`publish_host_discussion_message`发布事件总线；
4. 依赖导入：
   - `host_agent/models.py AgentSectionOutput`
   - `contracts/judgement.py SectionJudgement`（使用它的`.content` @property）
   - `common/events.py HostDiscussionMessageEvent`

#### 3.3.3 完整源码

```python
"""
engines/host_agent/discussion_events.py
讨论事件转换器｜能力层薄工具类

归属：Host能力层；被LangGraph nodes.py节点调用。

职责：纯对象转换；零业务逻辑、零LLM、零IO、零发布；
将领域对象，转换为事件总线的 HostDiscussionMessageEvent Pydantic对象。

重要：只构造事件对象；不调用publish发布！
nodes把事件放入state["discussion_events"]；
Graph执行完毕，由section_ready_listener监听器统一批量publish事件总线。

两个转换函数：
1. build_agent_discussion_event
    AgentSectionOutput（insight/media单章节输出） → HostDiscussionMessageEvent
    业务：Agent原始body截断前2000字符；前端讨论区仅做预览；完整正文保存在上游原始产物。
2. build_judgement_discussion_event
    SectionJudgement（结构化裁决） → HostDiscussionMessageEvent
    关键：渲染逻辑收敛 contracts/judgement.py；直接读取 judgement.content @property；
    禁止本文件二次手写Markdown渲染，避免两份渲染逻辑分裂、输出格式不一致BUG。

数据流：
collect_agent_output_node → build_agent_discussion_event → state.discussion_events
apply_judgement_node → build_judgement_discussion_event → state.discussion_events
        ↓
section_ready_listener监听器取出state.discussion_events，统一publish_host_discussion_message发布总线

设计约束：
1. 只做转换，不执行业务判断；共识/冲突/研判逻辑全部在section_judge LLM；
2. Host主持人消息Markdown渲染逻辑100%收敛在 contracts/judgement.py 的 @property content；本文件绝不复制渲染代码；
3. 仅构造Pydantic对象；publish动作上移到监听器统一处理；便于单元测试：单元测试可以直接断言state内事件列表，不需要mock事件总线publish。
"""
from engines.common.events import HostDiscussionMessageEvent
from engines.contracts.judgement import SectionJudgement
from engines.host_agent.models import AgentSectionOutput


def build_agent_discussion_event(
        task_id: str,
        output: AgentSectionOutput,
) -> HostDiscussionMessageEvent:
    """
    构造 Insight 或 Media 的章节讨论事件。
    :param task_id: 当前任务唯一ID
    :param output: AgentSectionOutput 上游单Agent单章节输出
    :return: HostDiscussionMessageEvent Pydantic对象；body截断前2000字符，前端讨论区预览
    注意：只构造对象，不publish发布；由监听器后续统一批量发布事件总线。
    """
    return HostDiscussionMessageEvent(
        task_id=task_id,
        source=output.source,  # type: ignore
        content=output.body[:2000],
        section_key=output.section_key,
    )


def build_judgement_discussion_event(
        task_id: str,
        judgement: SectionJudgement,
) -> HostDiscussionMessageEvent:
    """
    构造 Host 单章节研判讨论事件。
    :param task_id: 当前任务唯一ID
    :param judgement: 结构化裁决对象 SectionJudgement
    :return: HostDiscussionMessageEvent Pydantic对象
    关键：直接读取 judgement.content；content是contracts/judgement.py内部@property，自动渲染完整Markdown；
    禁止在本文件重复写markdown渲染逻辑，防止多版本渲染逻辑分裂。
    注意：只构造对象，不publish发布；监听器后续统一批量发布。
    """
    return HostDiscussionMessageEvent(
        task_id=task_id,
        source="host",
        content=judgement.content,
        section_key=judgement.section_key,
    )
```

#### 3.3.4 API 方法解读

| 函数                                                 | 作用                               | 调用方                    | 重点说明                                                     |
| :--------------------------------------------------- | :--------------------------------- | :------------------------ | :----------------------------------------------------------- |
| build_agent_discussion_event(task_id, output)        | Agent（insight/media）发言事件构造 | collect_agent_output_node | body 截断前 2000；仅构造对象，不 publish                     |
| build_judgement_discussion_event(task_id, judgement) | Host 主持人发言事件构造            | apply_judgement_node      | 直接读 judgement.content property；渲染逻辑收敛在 judgement 模型；仅构造对象，不 publish |

## 4 Host 事件入口：section_ready_listener.py

### 4.1 主要作用

极简核心：**SectionReadyListener 是 HostAgent 唯一外部入口**

Insight、Media 写完章节，只往事件总线发 `SECTION_READY`事件，**绝不直接调用 Host 内部代码**，全部交给这个监听器来驱动 Host 整套逻辑。

![image-20260915212613809](assets/image-20260915212613809.png)

### 4.2 在哪些 py 之间传递

1. 输入：`engines/common/events.py`事件总线，订阅`SECTION_READY`；回调拿到的是`dict`载荷，**不是 Pydantic 对象**，需要手动做字段校验；
2. 内部实例依赖：
   - `engines/host_agent/graph.py`：调用`build_graph(judge)`构建编译后的 LangGraph 实例，注入`HostSectionJudge`；
   - `engines/host_agent/section_judge.py`：LLM 研判器，支持外部注入 mock 实例，单元测试隔离真实 LLM；
   - `engines/host_agent/state.py`：`HostState`快照 TypedDict；
   - `engines/host_agent/section_pair_store.py`：每个 task 快照内部持有一份独立 Store 实例；
   - `engines/host_agent/models.py`：`AgentSectionOutput`领域对象，解析事件 payload 生成；
3. 执行链路：监听器组装`invocation_state` → 调用`graph.ainvoke(invocation_state)`；Graph 执行完毕返回`updated_state`完整快照回传给监听器；
4. 输出：调用`engines/common/events.py`中`publish_host_discussion_message`，批量发布`HOST_DISCUSSION_MESSAGE`事件；
5. 对外透出：对外`get_task_host_snapshot(task_id)`，供**外部任务管理器**读取快照，提取`judgements`列表序列化写入磁盘`judgements.json`；任务归档调用`remove_task_snapshot(task_id)`释放内存。

### 4.3 完整源码 section_ready_listener.py

```python
"""
engines/host_agent/section_ready_listener.py
HostAgent 事件入口监听器 SectionReadyListener

模块定位
Host模块唯一外部事件入口；订阅全局事件总线的 SECTION_READY 事件；
接收上游Insight/Media Agent章节产出完成通知；通过异步队列解耦事件总线回调阻塞；
维护每个task_id独立HostState内存快照，驱动LangGraph Host图执行；
Graph执行完成之后，取出本次调用产出的discussion_events，打印消息摘要日志，批量发布HOST_DISCUSSION_MESSAGE讨论事件到事件总线。
"""
import asyncio
from typing import Any

from loguru import logger

from engines.common.events import (
    EventType,
    publish_host_discussion_message,
    subscribe,
    unsubscribe
)
from engines.common.research_tasks import research_task_manager
from engines.contracts.agent_rules import role_display_name
from engines.host_agent.graph import build_graph
from engines.host_agent.section_judge import HostSectionJudge
from engines.host_agent.section_pair_store import SectionPairStore
from engines.host_agent.state import HostState


class SectionReadyListener:
    """串行消费章节就绪事件并驱动 Host LangGraph"""

    def __init__(self) -> None:
        """
        监听器构造函数
        现状缺口：硬编码实例化HostSectionJudge，无法外部注入mock研判器；单元测试mock LLM困难；
        优化建议：增加judge入参，可选外部注入，build_graph传入该实例。
        """
        # 硬编码创建LLM研判实例；当前无法外部替换mock对象
        self._graph = build_graph(HostSectionJudge())
        # task维度内存快照仓库
        # key: task_id；value：裁剪之后的HostState快照，仅保留task_id、section_pair_store、judgements
        self._host_states: dict[str, HostState] = {}
        # 异步串行消费队列；仅start()执行之后才会被实例化；start前访问会抛AttributeError
        self._event_queue: asyncio.Queue[dict[str, Any]]

    def start(self) -> None:
        """
        订阅章节就绪事件并启动消费任务
        执行步骤：
        1. 实例化异步事件队列；
        2. 向事件总线订阅SECTION_READY，绑定回调_enqueue_event；
        3. 将后台消费协程提交全局任务管理器执行；
        4. 打印启动日志。
        """
        self._event_queue = asyncio.Queue()
        subscribe(EventType.SECTION_READY, self._enqueue_event)
        research_task_manager.submit_task(self._process_events())
        logger.info("SectionReadyListener: 已启动 Host 章节研判")

    def stop(self) -> None:
        """
        取消事件订阅并释放运行状态

        执行步骤：
        1. 取消SECTION_READY事件总线订阅；后续新事件不会再进入回调；
        2. 清空全部task内存快照字典，释放内存；
        """
        unsubscribe(self._enqueue_event)
        self._host_states.clear()
        logger.info("SectionReadyListener: 已停止")

    def _enqueue_event(
            self,
            _event_type: EventType,
            event_payload: dict[str, Any],
    ) -> None:
        """
        将章节就绪事件加入串行消费队列

        事件总线同步回调入口；**只做入队，禁止await、禁止LLM、禁止IO、禁止执行业务逻辑**。
        put_nowait 同步入队，不会阻塞事件总线回调。
        前提：必须已经调用start()初始化_event_queue；未start调用会直接抛AttributeError。

        :param _event_type: 事件枚举，固定EventType.SECTION_READY
        :param event_payload: 事件总线model_dump后的原始dict载荷，非Pydantic对象
        """
        self._event_queue.put_nowait(event_payload)

    async def _process_events(self) -> None:
        """
        持续消费章节就绪事件并发布 Host 讨论事件

        业务主循环：死循环从队列阻塞获取SECTION_READY事件payload；
        每一条payload触发一次完整Host Graph调用。

        快照裁剪逻辑：
        graph.ainvoke返回完整updated_state，里面包含本次瞬时字段discussion_events、section_judgement；
        但是回写_host_states的时候，**手动重建字典，只持久保存task_id、section_pair_store、judgements**；
        瞬时产物discussion_events、section_judgement不会跨事件保存在内存快照；
        设计意图：discussion_events是本次调用对外输出事件，不需要留存；section_judgement是generate→apply节点瞬时传递，apply节点已经置None，不需要持久。
        """
        while True:
            # 阻塞等待队列事件
            event_payload = await self._event_queue.get()
            task_id = event_payload["task_id"]

            # 读取该task已有快照；没有则初始化全新快照+全新SectionPairStore实例
            host_state = self._host_states.get(task_id)
            if host_state is None:
                host_state = {
                    "task_id": task_id,
                    "section_pair_store": SectionPairStore(),
                    "judgements": []
                }

            # 组装本次Graph调用输入快照：基于历史快照，灌入本次原始事件payload
            invocation_state: HostState = {
                **host_state,
                "event_payload": event_payload
            }

            # 执行一次短生命周期Host LangGraph调用
            updated_state: HostState = await self._graph.ainvoke(invocation_state)

            # 取出本次Graph调用产出的讨论事件列表（瞬时产物，不会写入持久快照）
            discussion_events = updated_state["discussion_events"]

            # ==========【快照裁剪：手动重建持久快照，丢弃瞬时字段】==========
            # 只把跨事件需要保留的三个字段写回 _host_states；
            # discussion_events、section_judgement 属于本次调用瞬时字段，不做跨事件持久化。
            self._host_states[task_id] = {
                "task_id": task_id,
                "section_pair_store": updated_state["section_pair_store"],
                "judgements": updated_state["judgements"]
            }

            # 逐条遍历本次产出的全部讨论事件：打印摘要日志 + 发布事件总线
            for discussion_event in discussion_events:
                logger.info(
                    f"【{role_display_name('host')}】发送讨论事件 "
                    f"来源={role_display_name(discussion_event.source):<12} "
                    f"章节={discussion_event.section_key:<10} "
                    f"内容={discussion_event.content[:20]}..."
                )
                publish_host_discussion_message(discussion_event)
```



## 5 Host LangGraph 编排层 

### 5.1 host graph 整体设计思路

#### 5.1.1 host graph 整体设计思路

Host Graph 是短生命周期事件驱动图，每一条`SECTION_READY`事件触发一次完整 Graph 执行，调用结束 Graph 实例就销毁。跨事件的状态不存放在 Graph 内部，全部托管在上层监听器`SectionReadyListener`按 task 维度维护的`HostState`内存快照。

Graph 把全部业务节点封装在`HostNodes`类实例中，构造函数注入`HostSectionJudge`研判器，所有业务节点都是类的 async 异步方法。一共 4 个业务节点，2 处条件路由。

1. `collect_agent_output`：解析本次 SECTION_READY 事件载荷，构造`AgentSectionOutput`存入`SectionPairStore`，生成 Agent 发言事件写入 state。只要单边章节到达就可以执行，不需要等待配对就绪，同时打印接收章节的运行日志。
2. 条件路由`cond_has_ready_pair`：判断存储内是否存在就绪且未研判的章节配对。没有就绪配对直接走到后置节点`save_judgements`然后结束流程；存在就绪配对就进入`generate_section_judgement`研判节点。
3. `generate_section_judgement`：调用`store.get_ready_pair()`拿到一个就绪配对，调用 LLM 生成`SectionJudgement`，放到 state 瞬时字段`section_judgement`。代码存在缺陷：条件路由判定为 True 之后，如果在进入节点前配对被消耗或者标记完成，没有判空保护，会触发`None.section_key`属性报错。时序规则：该节点只负责生成裁决，不会执行 mark_judged 标记。
4. `apply_section_judgement`：接收上一步生成的`section_judgement`，先执行 mark_judged 标记章节已研判，再把裁决结果追加到 state 的 judgements 列表，同时生成 Host 主持人讨论事件，返回增量 state。存在时序风险：先标记章节为已研判，再写入 judgements 列表；如果追加列表的过程抛出异常，章节已经被标记完成，但 judgements 列表缺失这条裁决，产生数据不一致。
5. `save_judgements`后置统一节点，每一次 Graph 调用无论是否执行过 LLM 研判，最后都会执行。读取 state 里的 judgements，调用 save_report 把全部结构化裁决写入磁盘`judgements.json`，返回空增量。
6. 条件路由`cond_is_all_sections_judged`：apply 节点执行完毕后判断是否全部章节研判完成，无论结果如何都流向`save_judgements`节点，之后流程结束。

#### 5.1.2 Graph 单事件执行流程图

![image-20260915213032128](assets/image-20260915213032128.png)

#### 5.1.3 上下游调用总览

```python
SectionReadyListener
    └─ build_graph(host_nodes) → compiled_graph
        └─ compiled_graph.ainvoke(invocation_state=task快照)
            ├─ HostNodes.collect_agent_output
            │   └─ SectionPairStore.store_output()
            │   └─ build_agent_discussion_event()
            ├─ cond_has_ready_pair
            │   └─ store.has_ready_pair()
            ├─ HostNodes.generate_section_judgement（条件命中才执行）
            │   └─ store.get_ready_pair()
            │   └─ HostSectionJudge.judge_section()
            ├─ HostNodes.apply_section_judgement（generate成功才执行）
            │   ├─ store.mark_judged()
            │   ├─ 拼接更新state["judgements"]
            │   └─ build_judgement_discussion_event()
            ├─ cond_is_all_sections_judged
            └─ HostNodes.save_judgements【每次Graph必执行】
                └─ get_output_dir / save_report 写judgements.json磁盘文件
        ← 返回 updated_state完整快照
← 监听器拿到updated_state；裁剪快照回写_host_states[task_id]
← 监听器批量publish discussion_events
```

### 5.2 nodes.py 三大业务节点完整源码

`HostNodes`是封装全部 LangGraph 节点的类，构造函数注入`HostSectionJudge`研判器实例，所有节点都是 async 方法。节点只做流程胶水，核心业务逻辑下沉到下层能力模块。节点返回增量字典由 LangGraph 自动合并到`HostState`。

**节点1: collect_agent_output **

**作用**：处理收到的章节就绪事件，保存 Agent 输出，生成 Agent 发言事件。只要收到`SECTION_READY`就执行，单边章节到达也运行。

**入参**：`state: HostState`，携带本次事件 payload、`section_pair_store`。

**执行步骤**

1. 从 state 取出`event_payload`，转为`AgentSectionOutput`领域对象。
2. 把章节输出存入 state 内部`section_pair_store`。
3. 构造 Agent 发言事件对象，只写入 state，不直接发布事件总线。
4. 打印收到章节的业务日志。返回增量：更新后的section_pair_store新增的discussion_events列表。

**节点2: generate_section_judgement**

**作用**：获取就绪的公私域章节配对，调用 LLM 做研判，产出结构化裁决对象。仅条件路由判断存在就绪未研判配对时才进入该节点。

**入参**：`state: HostState`，包含已经存入章节输出的`section_pair_store`。

**执行步骤**

1. 调用`section_pair_store.get_ready_pair()`拿到待研判章节配对。
2. 打印开始研判日志。
3. 使用注入的`self._section_judge`执行 LLM 研判，得到`SectionJudgement`。

> **返回增量**：瞬时字段`section_judgement`，存放本次 LLM 生成的研判结果。

**节点3: apply_section_judgement**

**作用**：消费上一步生成的研判结果，标记章节已研判，保存裁决记录，生成 Host 主持人发言事件。

**入参**：`state: HostState`，携带瞬时字段`section_judgement`、`judgements`列表、`section_pair_store`。

**执行步骤**

1. 读取 state 中`section_judgement`研判对象。
2. 调用`mark_judged()`标记该章节研判完成。

3. 构造全新 judgements 列表，追加新的研判结果，不原地修改原列表。

4. 构造 Host 主持人研讨事件，合并进`discussion_events`。

5. 打印章节研判完成日志。返回增量：更新后的section_pair_store、judgements、discussion_events

**节点4: save_judgements**

**作用**：磁盘持久化节点，Graph 所有分支最后必执行。把内存全部研判结果覆盖写入`judgements.json`。

**入参**：`state: HostState`，携带完整`judgements`裁决列表。

**执行步骤**

1. 根据`task_id`获取 host 产物目录。
2. 将列表内所有`SectionJudgement`模型对象 dump 为字典，序列化为 JSON 字符串。
3. 调用公共工具`save_report`覆盖写入`judgements.json`文件。
4. 打印文件保存路径日志。返回增量：空字典，不修改内存 state。

**完整源码 nodes.py**

```python
"""
engines/host_agent/nodes.py
Host LangGraph 三大业务节点
原则：节点只做胶水编排；复杂业务全部下沉能力层(section_pair_store / section_judge / discussion_events)

数据流：
collect → 条件路由判断是否存在就绪配对
    → 有就绪配对 → generate（调用LLM） → apply（保存+mark+生成host事件） → END
    → 无就绪配对 → END

重要时序约束：
mark_judged 只能放在apply节点；必须拿到合法SectionJudgement之后才标记章节完成；
如果generate节点提前mark，LLM异常没有产出裁决，章节被永久标记完成，无法重试研判。
"""
import json
from typing import Any, List

from loguru import logger

from engines.common.events import HostDiscussionMessageEvent
from engines.common.reports import get_output_dir, save_report
from engines.contracts.agent_rules import role_display_name
from engines.contracts.judgement import SectionJudgement
from engines.host_agent.models import AgentSectionOutput, AgentSectionPair
from engines.host_agent.section_judge import HostSectionJudge
from engines.host_agent.section_pair_store import SectionPairStore
from engines.host_agent.discussion_events import (
    build_agent_discussion_event,
    build_judgement_discussion_event
)
from engines.host_agent.state import HostState



class HostNodes:
    """
    Host LangGraph 的章节收集、研判、记录与持久化节点。

    整体说明：
    1. 本类全部为LangGraph业务节点，全部是async异步方法，适配LangGraph异步执行模型；
    2. 研判器HostSectionJudge不在节点内部new，通过构造函数外部注入，便于单元测试mock LLM；
    3. 所有节点禁止直接操作事件总线publish；事件对象全部写入state["discussion_events"]，交由上层SectionReadyListener监听器统一批量发布；
    4. 状态存储全部复用入参state快照内部对象，节点不持有任何task全局状态；
    5. 链路末尾固定执行save_judgements持久化节点，每次Graph调用都会覆盖写judgements.json磁盘文件。
    """

    def __init__(self,section_judge:HostSectionJudge):
        """
        HostNodes构造方法
        :param section_judge: 外部传入的Host LLM研判器实例；由build_graph上层工厂传入，支持mock注入用于单元测试
        """
        # 保存LLM研判器实例，供generate_section_judgement节点调用
        self._section_judge = section_judge

    async def collect_agent_output(self,state:HostState)->dict[str,Any]:
        """
        节点1: 保存当前Agent章节输出并生成对应讨论事件
        业务流程:
            1. 从本次Graph调用的state快照中取出SECTION_READY原始事件payload
            2. 通过AgentSectionOutput静态from_section_ready_event方法,将原始dict载体转成强类型的领域模型AgentSectionOutput
            3. 将Agent章节输出存入state快照内的SectionPairStore,支持重跑场景覆盖同source+section_key旧输出
            4. 调用能力层build_agent_discussion_event构造Agent发言事件对象
            5. 打印业务日志,记录收到章节就绪事件
            6. 返回Langgraph状态增量字典,Langgraph会自动合并返回state快照
        注意：
        本节点无论单边/双边Agent到达都会执行；只要收到SECTION_READY事件就会执行；
        仅构造事件对象写入state，本节点不调用publish；由监听器Graph调用结束后统一批量发布；
        :param state:  HostState，本次Graph调用的task维度快照，包含event_payload、section_pair_store、task_id等信息
        :return:  dict[str, Any] LangGraph状态增量字典；更新section_pair_store、discussion_events
        """
        # 从state快照的原始事件payload,构建强类型Agent章节输出对象
        agent_output:AgentSectionOutput = AgentSectionOutput.from_section_ready_event(event_payload=state['event_payload'])
        # 将Agent输出存入快照内存的配对存储, 重跑会覆盖同来源同章节旧数据
        state['section_pair_store'].store_output(agent_output)
        # 构造单条Agent发言讨论事件；仅写入state，不对外发布
        discussion_events = [
            build_agent_discussion_event(state['task_id'],agent_output)
        ]
        # 获取host角色展示名称,打印业务链路日志,便于上线排查链路
        host_name  = role_display_name("host")
        logger.info(
            f"【{host_name}】收到章节就绪事件 "
            f"章节={agent_output.section_key} 来源={agent_output.source}"
        )
        return {
            "section_pair_store": state["section_pair_store"],
            "discussion_events": discussion_events,
        }

    async def generate_section_judgement(self,state:HostState)->dict[str,Any]:
        """
        节点2：调用 Host LLM 为当前已齐备章节生成结构化研判。
        触发条件: collect_agent_output节点执行完成后，条件路由cond_has_ready_pair判定store存在就绪未研判配对，才会进入本节点。
        业务流程:
        1. 从state快照内SectionPairStore获取一个就绪待研判的章节配对(双方Agent章节全部到达)
        2. 打印业务日志,标记LLM开始研判,记录章节key
        3. 调用注入的self._section_judge研判器,传入配对对象,调用LLM生成结构化SectionJudgement对象
        4. 返回Langgraph增量字典,把SectionJudgement写入state字段section_judgement,交给后续app_section_
        judgement节点进行消费!

        :param state:
        :return:
        """
        # 获取还未研判的章节配对列表
        section_pair:AgentSectionPair = state['section_pair_store'].get_ready_pair()
        host_name = role_display_name("host")
        logger.info(
            f"【{host_name}】双 Agent 章节已齐备，开始研判 "
            f"章节={section_pair.section_key}"
        )
        # 从存储取出一个就绪双Agent章节配对；未做None判空保护
        section_judgement:SectionJudgement = await self._section_judge.judge_section(section_pair)

        # 返回增量，将裁决写入state瞬时字段，供apply节点使用
        return {"section_judgement": section_judgement}

    async def apply_section_judgement(
            self,
            state: HostState,
    ) -> dict[str, Any]:
        """
        节点3: 将章节研判应用到host状态并生成讨论事件
        触发条件: generate_section_judgement节点执行完成后，条件路由cond_has_judgement判定store存在未应用的judgement，才会进入本节点。
        业务流程：
        1. 从state快照的瞬时字段取出LLM生成的SectionJudgement结构化裁决；
        2. 【时序关键点】优先调用mark_judged，把该section_key标记为Host研判完成；
        3. 将新生成的裁决追加到state["judgements"]完整裁决列表；使用列表解包生成新列表，不原地修改原list；
        4. 调用能力层build_judgement_discussion_event，构造Host主持人的讨论事件；追加到discussion_events；
        5. 打印业务日志，记录该章节研判完成；
        6. 返回LangGraph增量字典；LangGraph合并更新state中的section_pair_store、judgements、discussion_events。
        :param state:
        :return:
        """
        # 获取研判结果
        section_judgement:SectionJudgement = state['section_judgement']
        # 先标记该章节host已经研判完成
        state['section_pair_store'].mark_judged(section_judgement.section_key)
        # 解包旧列表 + 追加新裁决；生成全新judgements列表，不原地修改state原list
        judgements = [*state["judgements"], section_judgement]

        # 原有全部讨论事件 + 新增Host主持人裁决事件；生成新的事件列表
        discussion_events = [
            *state["discussion_events"],
            build_judgement_discussion_event(
                state["task_id"],
                section_judgement,
            ),
        ]
        logger.info(
            f"【{role_display_name('host')}】章节研判完成 "
            f"章节={section_judgement.section_key}"
        )
        return {
            "section_pair_store": state["section_pair_store"],
            "judgements": judgements,
            "discussion_events": discussion_events,
        }

    async def save_judgements(self, state: HostState) -> dict[str, Any]:
        """
        节点4：后置持久化节点，保存 Host 结构化研判到磁盘judgements.json。
        触发条件：
        【必执行节点】Graph的**全部业务分支最后都会流转进入本节点**；
        无论本次Graph是单边Agent到达（没有触发LLM研判）、还是已经完成LLM研判，都会执行磁盘覆盖写。

        业务流程：
        1. 根据task_id与模块host，调用get_output_dir获取该任务host产物输出目录；
        2. 遍历state["judgements"]裁决列表，调用model_dump()把每一个结构化裁决模型转为dict；
        3. 使用json.dumps序列化为格式化json字符串；ensure_ascii=False保证中文正常输出；indent=2美化缩进；
        4. 调用公共工具save_report，把json内容写入输出目录下judgements.json；**覆盖写原有文件**；
        5. 打印业务日志，输出json文件保存绝对路径；
        6. 返回空增量字典；本节点只做磁盘IO，**不会修改state快照中任何内存字段**。

        :param state:
        :return:
        """
        # 获取当前task下host模块产物输出目录
        output_dir = get_output_dir(state["task_id"], "host")

        # 将内存中全部结构化裁决Pydantic对象序列化为json字符串；全量导出，覆盖写磁盘
        structured_content = json.dumps(
            [judgement.model_dump() for judgement in state["judgements"]],
            ensure_ascii=False,
            indent=2,
        )
        # 调用通用报告存储工具，写入judgements.json；覆盖已有文件
        json_path = save_report(
            output_dir,
            "judgements.json",
            structured_content,
        )
        logger.info(f"Host 结构化研判已保存 {json_path}")
        # save_judgements仅做磁盘导出，不修改内存state，返回空增量
        return {}
```

### 5.3 graph.py 图定义、条件路由源码说明

`graph.py`是 Host 的 LangGraph 工厂模块，只负责图结构组装、节点注册、条件路由、编译输出可执行 Graph 实例，**不实现任何业务逻辑**，业务逻辑全部下沉到`nodes.py`与下层能力模块。

**核心职责**

1. 纯组装层，不写业务；业务判断逻辑复用`SectionPairStore`对外 API，条件路由函数只做结果转发，不在路由内重复手写业务判断，防止业务逻辑多份副本不一致。
2. 支持依赖注入：接收`HostSectionJudge`研判器入参，内部实例化`HostNodes`，单元测试可以传入 mock 研判器，隔离真实 LLM 调用。
3. `build_graph()`是工厂函数，每次调用返回全新编译后的 Graph 实例；Graph 实例本身不保存任何 task 业务状态，所有任务状态全部由外部传入的`HostState`快照携带。
4. 业务链路约束：所有执行分支，无论有没有执行 LLM 研判，都必须流转到`save_judgements`节点之后才结束，保证每一次 Graph 调用都会执行 judgements.json 磁盘覆盖写入。

**模块调用关系**

1. `section_ready_listener.py`监听器初始化调用`build_graph(section_judge)`拿到编译完成的图实例。
2. 监听器每收到一条事件，调用`graph.ainvoke(invocation_state)`，传入对应 task 的 HostState 快照。
3. Graph 内部流转调用`nodes.py`中各个节点方法。
4. Graph 执行完成把完整`updated_state`返回给监听器，由监听器做快照裁剪、事件发布。
5. 依赖：`nodes.py`节点实现、`state.py`状态定义、`section_pair_store`、`section_judge`研判器。

**完整源码 graph.py**

```python
from typing import Any

from langgraph.graph import END, START, StateGraph

from engines.host_agent.nodes import HostNodes
from engines.host_agent.section_judge import HostSectionJudge
from engines.host_agent.state import HostState


def build_graph(section_judge: HostSectionJudge) -> Any:
    """
    Host研判图工厂函数
    :param section_judge: 研判器实例，支持传入mock对象用于单元测试
    :return: 编译完成的LangGraph可执行实例
    """
    # 实例化节点类，注入研判器
    nodes = HostNodes(section_judge)
    graph = StateGraph(HostState)

    # 注册业务节点
    graph.add_node("collect_agent_output", nodes.collect_agent_output)
    graph.add_node("generate_section_judgement", nodes.generate_section_judgement)
    graph.add_node("apply_section_judgement", nodes.apply_section_judgement)
    graph.add_node("save_judgements", nodes.save_judgements)

    # 起始边：启动后先收集章节输出
    graph.add_edge(START, "collect_agent_output")

    # 条件路由1：收集输出完毕，判断是否存在就绪待研判配对
    graph.add_conditional_edges(
        "collect_agent_output",
        _route_after_output_collection,
        {
            "ready": "generate_section_judgement",  # 配对就绪，进入LLM研判
            "waiting": END,                         # 无就绪配对，直接结束
        },
    )

    # 研判生成完成，流转到apply应用研判结果
    graph.add_edge("generate_section_judgement", "apply_section_judgement")

    # 条件路由2：apply执行完毕，判断是否全部章节研判完成
    graph.add_conditional_edges(
        "apply_section_judgement",
        _route_after_judgement,
        {
            "save": "save_judgements",  # 全部章节完成，执行磁盘持久化
            "waiting": END,             # 尚有章节未完成，直接结束
        },
    )

    # 持久化节点执行完毕，结束图流程
    graph.add_edge("save_judgements", END)

    return graph.compile()


def _route_after_output_collection(state: HostState) -> str:
    """
    collect_agent_output之后的条件路由
    直接调用store的API做业务判断，不手写重复业务逻辑
    """
    if state["section_pair_store"].has_ready_pair():
        return "ready"
    return "waiting"


def _route_after_judgement(state: HostState) -> str:
    """
    apply_section_judgement之后的条件路由
    直接调用store的API做业务判断，不手写重复业务逻辑
    """
    if state["section_pair_store"].all_sections_judged():
        return "save"
    return "waiting"
```

## 6. 事件流转和订阅配置

整条业务链路一共两类核心事件，区分事件的发布方、订阅方、数据流向与携带载荷。

### 6.1 事件类型说明

**事件 ① `EventType.SECTION_READY`**

流向：insight_agent /media_agent → host 研判引擎

1. InsightAgent/MediaAgent（`BaseSectionSummaryNode`）生成完**单章节 body**；
2. 调用：`publish_section_ready(state, section)`，发布 `SECTION_READY`；
3. 订阅方：`SectionReadyListener` 监听该事件；
4. 动作：收到事件入 asyncio 队列串行消费，取出事件 payload，驱动 Host LangGraph 执行研判。

> 事件携带内容：`task_id、source(insight/media)、section_key、body`

**事件 ② `EventType.HOST_DISCUSSION_MESSAGE`**

流向：host 研判引擎 → host‑service（讨论缓冲区）

1. Host Graph 执行完成，产出`discussion_events`；
2. 在`SectionReadyListener._process_events`中，循环调用`publish_host_discussion_message(disc_event)`，发布 `HOST_DISCUSSION_MESSAGE`；
3. 订阅方：`HostService`监听该事件；
4. 动作：收到消息调用`DiscussionBuffer.append_message()`存入内存；
5. 上层：FastAPI 接口读取 buffer 返回给前端。

> 事件携带内容：`task_id、source(host/insight/media)、section_key(dimension_key)、content(消息文本)、sent_at`

### 6.2 完整数据流简图

```
InsightAgent / MediaAgent (BaseSectionSummaryNode)
     ↓ publish_section_ready()
【SECTION_READY】
     ↓ 订阅：SectionReadyListener
SectionReadyListener 队列消费 → host_graph.ainvoke()
     ↓ graph产出 discussion_events
     ↓ publish_host_discussion_message()
【HOST_DISCUSSION_MESSAGE】
     ↓ 订阅：HostService
HostService → DiscussionBuffer(内存缓存)
     ↓ FastAPI /api/host/discussion?task_id=xxx 对外查询
```

### 6.3 事件处理代码添加

1. `engines/host_agent/section_ready_listener.py` 【核心事件消费，SECTION_READY 接收，产出 HOST_DISCUSSION_MESSAGE】
2. `app/services/host/discuss_buffer.py` 【内存讨论消息 buffer】
3. `app/services/host/host_service.py`【HostService：订阅 HOST_DISCUSSION_MESSAGE，写入 buffer；对外 get 接口】
4. `app/services/host/lifecycle_service.py`【生命周期管理器，保证启动顺序】
5. `app/schemas/host_schema.py`【API 响应 schema】
6. `app/dependencies.py`【FastAPI 依赖注入】
7. `app/api/host_router.py`【FastAPI 路由】

#### 6.3.1 `engines/host_agent/section_ready_listener.py` (已存在)

#### 6.3.2 `app/services/host/discuss_buffer.py`

> 职责：**接收 HOST_DISCUSSION_MESSAGE 事件，内存缓存讨论记录；给 FastAPI 读取**

```python
"""
app/services/host/discuss_buffer.py
主持人Agent讨论消息内存缓冲

# 数据流位置
生产者：SectionReadyListener 发布【HOST_DISCUSSION_MESSAGE】事件
消费者：HostService收到事件 → 调用本类append_message写入内存
对外读取：HostService.get_discussion_records → FastAPI接口返回前端

纯内存存储！进程重启所有讨论记录全部丢失；未来生产需要持久化，需要在此层扩展数据库写入。
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class DiscussionRecord:
    """单条讨论记录数据模型
    task_id: 任务唯一id
    source: 消息来源，枚举：insight / media / host
    message_text: 讨论消息正文
    sent_at: 记录入库时间 HH:MM:SS
    dimension_key: 关联章节section_key
    """
    task_id: str
    source: str
    message_text: str
    sent_at: str
    dimension_key: str


class DiscussionBuffer:
    def __init__(self) -> None:
        # 内存列表，存储全量DiscussionRecord；多task全部混存，读取时按task_id过滤
        self._discuss_records: list[DiscussionRecord] = []

    def append_message(self, data: dict[str, Any]):
        """
        收到HOST_DISCUSSION_MESSAGE事件原始payload，转为DiscussionRecord追加内存
        :param data: 事件总线投递的HOST_DISCUSSION_MESSAGE原始dict payload
        """
        self._discuss_records.append(DiscussionRecord(
            task_id=data.get("task_id"),
            source=data.get("source"),
            message_text=data.get("content"),
            sent_at=datetime.now().strftime("%H:%M:%S"),
            dimension_key=data.get("section_key"),
        ))

    def read_messages(self, task_id: str) -> dict[str, Any]:
        """
        根据task_id，过滤返回该task全部讨论记录；返回结构化dict，上层HostService/FastAPI直接使用
        :param task_id: 任务id
        :return: {"discussion_records": [dict]}
        """
        return {
            "discussion_records": [
                {
                    "task_id": record.task_id,
                    "source": record.source,
                    "message_text": record.message_text,
                    "sent_at": record.sent_at,
                    "dimension_key": record.dimension_key
                }
                for record in self._discuss_records
                if record.task_id == task_id
            ]}
```

#### 6.3.3`app/services/host/host_service.py`

> 职责：Host 领域服务；订阅 HOST_DISCUSSION_MESSAGE 事件；持有 Listener+Buffer；对外 get 接口

```python
"""
app/services/host/host_service.py
Host主持人Agent 领域服务层
# 对外能力
get_discussion_records(task_id): 给FastAPI路由调用，返回该task全部讨论记录
"""
from loguru import logger
from typing import Any

from engines.common.events import EventType, subscribe, unsubscribe
from engines.host_agent.section_ready_listener import SectionReadyListener
from app.services.host.discuss_buffer import DiscussionBuffer


class HostService:
    def __init__(self):
        # 实例化章节就绪事件监听器：内部会实例化host graph
        self._listener = SectionReadyListener()
        # 实例化讨论消息内存缓冲：接收HOST_DISCUSSION_MESSAGE写入内存
        self.discussion_buffer = DiscussionBuffer()
        # 保存回调函数原始对象！unsubscribe必须传入同一个函数对象，禁止lambda，否则取消订阅失效内存泄漏
        self._on_discussion_msg_callback = self._on_discussion_message

    def register_discussion_buffer(self):
        """
        订阅【HOST_DISCUSSION_MESSAGE】事件；host graph产出主持人讨论消息，写入内存buffer
        生命周期第一步：优先调用】必须在start listener之前调用，防止host产出消息无人接收发生丢包
        """
        subscribe(EventType.HOST_DISCUSSION_MESSAGE, self._on_discussion_msg_callback)
        logger.info("HostService: 已注册 HOST_DISCUSSION_MESSAGE 事件订阅，讨论消息buffer就绪")

    def stop_discussion_buffer(self):
        """取消HOST_DISCUSSION_MESSAGE事件订阅"""
        unsubscribe(self._on_discussion_msg_callback)
        logger.info("HostService: 已取消 HOST_DISCUSSION_MESSAGE 事件订阅")

    def _on_discussion_message(self, _event_type: EventType, data: dict[str, Any]):
        """
        事件总线回调：收到【HOST_DISCUSSION_MESSAGE】事件，把payload交给buffer写入内存
        :param _event_type: 事件枚举 HOST_DISCUSSION_MESSAGE
        :param data: 事件原始payload dict
        """
        logger.info(f"收到讨论消息...")
        self.discussion_buffer.append_message(data)

    def get_discussion_records(self, task_id: str) -> dict[str, Any]:
        """
        对外查询接口：获取指定task全部讨论记录；FastAPI路由直接调用
        :param task_id: 任务id
        :return: {"discussion_records": list[dict]}
        """
        return self.discussion_buffer.read_messages(task_id)

    def register_host_listener(self):
        """
        注册并启动 Host 研判监听器。
        内部调用 SectionReadyListener.start() → 订阅【SECTION_READY】事件，启动后台消费协程
        【生命周期第二步】必须在 register_discussion_buffer() 之后调用！
        """
        self._listener.start()
        logger.info("HostService: 研判引擎启动成功")

    def stop_host_listener(self):
        """停止 Host 章节监听 worker；取消SECTION_READY订阅、释放内存状态"""
        self._listener.stop()
        logger.info("HostService: 研判引擎已停止")
```

#### 6.3.4 生命周期注册事件

> 职责：**应用生命周期管理器；严格控制启动 / 关闭顺序；接入 FastAPI lifespan**

位置: `app/services/lifecycle/lifecycle_service.py`

```python
"""
app/services/lifecycle/lifecycle_service.py
应用生命周期管理器:统一启动与关闭host后台服务组件及引擎共享资源。
"""
from app.services.host.host_service import HostService
from engines.common.task_manager import research_task_manager
from loguru import logger


class AppLifecycleManager:
    """应用生命周期管理器:统一启动与关闭后台服务组件及引擎共享资源。"""

    def __init__(self, host_service: HostService | None = None) -> None:
        """初始化生命周期管理器并注入依赖组件；不传则内部实例化真实HostService，方便测试注入mock/fake实例"""
        if host_service is None:
            host_service = HostService()
        self.host_service = host_service

    def register(self) -> None:
        """
        统一注册并启动所有关联的后台服务组件
        """
        logger.info("AppLifecycleManager: 开始注册Host后台组件")
        # 【顺序1】优先注册讨论消息buffer订阅：先监听HOST_DISCUSSION_MESSAGE，防止host产出消息无人接收
        self.host_service.register_discussion_buffer()
        # 【顺序2】再启动 Host 章节研判监听器：订阅SECTION_READY，启动消费协程
        self.host_service.register_host_listener()
        logger.info("AppLifecycleManager: Host相关后台服务全部启动完成")

    async def shutdown(self) -> None:
        """
        统一注销并停止所有关联的后台服务组件,释放持有的资源
        关闭顺序：和register完全反向
        """
        logger.info("AppLifecycleManager: 开始执行Host组件shutdown")
        # 1. 停止 Host 章节监听 worker：不再接收SECTION_READY，不再产生新host讨论消息
        self.host_service.stop_host_listener()
        # 2. 停止讨论缓冲服务，释放HOST_DISCUSSION_MESSAGE订阅
        self.host_service.stop_discussion_buffer()
        # 3. 取消仍在执行的研究/报告后台任务
        await research_task_manager.cancel_all_tasks()
        logger.info("AppLifecycleManager: Host组件shutdown完成")
```

位置: `app/dependencies.py`

```python
_lifecycle_manager = AppLifecycleManager(_host_service)


def get_lifecycle_manager() -> AppLifecycleManager:
    """提供全局生命周期管理器单例。"""
    return _lifecycle_manager
```

位置: `app/app.py`

```python
async def lifespan(app: FastAPI):
    """应用启停时注册与关闭生命周期管理器。"""
    lifecycle_manager = get_lifecycle_manager()
    try:
		# 初始化方法
        lifecycle_manager.register()
        yield # 调用fastapi 
    finally:
        # 销毁
        await lifecycle_manager.shutdown()


app = FastAPI(lifespan=lifespan)
```

核心语法解析

- ‌**`async def lifespan(app: FastAPI)`**‌:
  定义了一个异步生成器函数。FastAPI 要求 `lifespan` 参数必须是一个异步上下文管理器。这个函数接收当前的 FastAPI 应用实例作为参数。
- ‌**`lifecycle_manager = get_lifecycle_manager()`**‌:
  在应用正式接收请求之前（启动阶段），获取一个生命周期管理器实例。这通常用于初始化数据库连接池、加载机器学习模型、建立 Redis 连接等耗时或需要复用的资源。
- ‌**`try ... finally` 结构**‌:
  - ‌**`try` 块中的 `lifecycle_manager.register()`**‌: 执行注册或初始化逻辑。如果这里抛出异常，应用启动将失败，且不会进入 `yield` 阶段，从而避免启动一个状态不完整的服务。
  - ‌`yield`‌: 这是关键分界点。
    - `yield` ‌**之前**‌的代码相当于旧版的 `@app.on_event("startup")`，在应用启动时执行一次。
    - `yield` ‌**之后**‌的代码相当于旧版的 `@app.on_event("shutdown")`，在应用关闭时执行一次。
    - 当代码执行到 `yield` 时，控制权交还给 ASGI 服务器（如 Uvicorn），应用开始正常接收和处理 HTTP 请求。
  - ‌**`finally` 块中的 `await lifecycle_manager.shutdown()`**‌: 无论应用是正常关闭还是因错误退出，`finally` 块中的代码都会执行。这确保了资源（如数据库连接、文件句柄）能被正确释放，避免内存泄漏或连接堆积。
- ‌**`app = FastAPI(lifespan=lifespan)`**‌:
  将定义好的 `lifespan` 函数传递给 FastAPI 应用实例。FastAPI 会在内部使用 `async with lifespan(app):` 来包裹整个应用的运行过程。

其他实现生命周期的 3 种方式(了解)

**方式 1：旧版本装饰器 `@app.on_event`（旧方案，官方不推荐新项目）**

> FastAPI 官方提示：`on_event`已经逐步废弃，新项目优先用`lifespan`。

```python
@app.on_event("startup")
async def on_startup():
    """服务启动前执行"""
    lm = get_lifecycle_manager()
    lm.register()

@app.on_event("shutdown")
async def on_shutdown():
    """服务关闭时执行"""
    lm = get_lifecycle_manager()
    await lm.shutdown()
```

缺点：

1. 启动和关闭逻辑分散在两个函数；
2. 很难共享变量（startup 里面创建的对象，shutdown 拿不到，只能存全局变量）；
3. 不适合需要成对初始化 + 释放的资源。

**方式 2：手动写异步生成器，不写装饰器，直接构造 `LifespanContext`**

可以显式构造`LifespanContext`对象，适合把生命周期逻辑抽离到别的模块，不在`app.py`堆代码。

```python
from contextlib import asynccontextmanager
from fastapi import FastAPI
from app.services.host.lifecycle_service import get_lifecycle_manager

@asynccontextmanager
async def app_lifespan(app: FastAPI):
    lm = get_lifecycle_manager()
    lm.register()
    yield
    await lm.shutdown()

app = FastAPI(lifespan=app_lifespan)
```

> 本质和你原来写法一模一样；`async def + yield`就是`@asynccontextmanager`装饰器实现。
>
> 你写的不带装饰器的`async def lifespan(app): yield`，FastAPI 内部会自动把它包装成`asynccontextmanager`。

**方式 3：uvicorn 层包装（极少用，测试脚本、脚本启动用）**

> 不在 FastAPI 内部注册生命周期；在 main.py 入口，uvicorn 外层自己做初始化，适合脚本测试，**不适合 Web 生产项目**。

```python
# main.py
import uvicorn
from app.app import app
from app.services.host.lifecycle_service import get_lifecycle_manager

async def main():
    lm = get_lifecycle_manager()
    lm.register()
    try:
        config = uvicorn.Config(app, host="0.0.0.0", port=5000)
        server = uvicorn.Server(config)
        await server.serve()
    finally:
        await lm.shutdown()

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
```

### 6.4 实现host相关的api接口

#### 6.4.1 Host 主持人模块对外接口设计

Host 模块对外仅暴露**一个 HTTP 查询接口**：`GET /api/host/discussion`。

业务用途：前端根据`task_id`，查询本次舆情任务虚拟研讨会的全部对话记录，包含 Insight 发言、Media 发言、Host 主持人研判点评。

数据来源：内存事件总线消费`HOST_DISCUSSION_MESSAGE`事件，收到事件就写入内存缓冲区，接口直接读取缓冲区返回前端。

接口详情

- 请求方式：`GET`
- 接口路径：`/api/host/discussion`
- 请求参数（Query 查询参数）

| 参数名  | 类型   | 是否必填 | 说明                 |
| :------ | :----- | :------- | :------------------- |
| task_id | string | 是       | 舆情任务全局唯一标识 |

> 无请求 Body，全部参数放在 url query 上。

* 响应 Schema 定义

```json
{
  "discussion_records": [
    {
      "task_id":"task_xxxx",
      "source":"insight",
      "message_text":"私域章节分析内容...",
      "sent_at":"2026‑09‑15 10:20:00",
      "dimension_key":"event_overview"
    },
    {
      "task_id":"task_xxxx",
      "source":"host",
      "message_text":"主持人研判点评内容...",
      "sent_at":"2026‑09‑15 10:20:05",
      "dimension_key":"event_overview"
    }
  ]
}
```

#### 6.4.2 定义响应json数据结构

位置: `app/schemas/host_schema.py`

```python
from pydantic import BaseModel, Field

class HostDiscussionRecord(BaseModel):
    """主持人讨论区单条发言记录"""
    task_id: str          # 所属任务id
    source: str           # 发言来源：insight / media / host
    message_text: str     # 发言内容文本
    sent_at: str          # 发言产生时间字符串
    dimension_key: str    # 对应五维章节section_key

class HostDiscussionRecordsResponse(BaseModel):
    """主持人讨论区发言记录列表，接口返回最外层结构体"""
    discussion_records: list[HostDiscussionRecord] = Field(default_factory=list)
```

#### 6.4.3 修改依赖注入模块

位置: `app/dependencies.py`

职责：FastAPI 全局依赖注入；路由 Dep 拿到全局单例 HostService;

```python
from app.services.host.host_service import HostService

# 全局单例，会在fastapi启动时由lifecycle_manager实例化赋值
_host_service: HostService = HostService()


def get_host_service() -> HostService:
    return _host_service

HostServiceDep = Annotated[HostService, Depends(get_host_service)]
```

#### 6.4.4 定义返回研讨结构接口

位置: `app/api/host_router.py`

职责：FastAPI HTTP 接口，对外查询讨论记录

```python
"""
app/api/host_router.py
Host主持人Agent对外HTTP接口
接口：GET /api/host/discussion?task_id=xxx
从DiscussionBuffer内存读取该task全部agent+host讨论记录返回前端
数据来自内存，进程重启全部丢失；生产持久化需要改造buffer层
"""
from fastapi import APIRouter, Query

from app.dependencies import HostServiceDep
from app.schemas.host_schema import HostDiscussionRecordsResponse

router = APIRouter(prefix="/api/host", tags=["主持人 Agent"])


@router.get(
    "/discussion",
    response_model=HostDiscussionRecordsResponse,
    description=" 获取讨论区里收集到的发言记录；数据来自内存buffer，进程重启丢失"
)
def get_host_discussion_records_endpoint(
        service: HostServiceDep,
        task_id: str = Query(..., description="任务唯一task_id")
):
    """返回讨论区发言记录。"""
    discussion_records = service.get_discussion_records(task_id)
    return HostDiscussionRecordsResponse(**discussion_records)
```

#### 6.4.5 总结节点添加section_ready事件发布

位置: `engines/common/section_summary.py`

```python
# BaseSectionSummaryNode  __call__
publish_section_ready(state, section)

sections[cursor] = section
self.context.report_progress("summary", f"{agent_name} 生成章节摘要完成", 60)
return {"sections": sections, "cursor": cursor + 1}
```



## 7. 测试脚本

> 位置: `tests/05_test_host_agent.py`

```python
from __future__ import annotations
"""
tests/host_agent/run_graph_10_invoke_main.py
直接运行脚本: python tests/host_agent/run_graph_10_invoke_main.py
不需要pytest命令行，if __name__ == "__main__"入口；

功能：循环10次原生graph.ainvoke，模拟10条SECTION_READY事件；
    轮次1‑5：insight 5个固定章节，单边输入，无配对，不会调用LLM；
    轮次6‑10：media 5个固定章节，逐个补齐配对；
        6‑9：触发LLM生成host裁决，但任务未全部闭环，不执行save_judgements，裁决仅内存；
        10：补齐最后一章，5章节全部Host研判闭环，触发原生save_judgements，真实写磁盘judgements.json。
"""
import asyncio
from typing import Dict, Any, List

# ====================== 项目内部import（已修复：移除不存在的SECTION_KEY常量） ======================
from engines.host_agent.graph import build_graph
from engines.host_agent.section_pair_store import SectionPairStore
from engines.host_agent.state import HostState
from engines.host_agent.section_judge import HostSectionJudge
from engines.contracts.section_definitions import SECTION_DEFINITIONS


def get_all_fixed_section_keys() -> List[str]:
    """
    从全局SECTION_DEFINITIONS字典提取全部5个固定章节key
    替代原来不存在的 SECTION_KEY_* 常量；和业务源码唯一数据源保持一致
    """
    return list(SECTION_DEFINITIONS.keys())


def make_section_ready_payload(
    task_id: str,
    source: str,
    section_key: str,
    body: str
) -> Dict[str, Any]:
    """
    构造SECTION_READY原始事件payload，字段完全对齐上游BaseSectionSummaryNode输出；
    正常业务模拟文本，无任何mock。
    """
    return {
        "task_id": task_id,
        "source": source,
        "section_key": section_key,
        "body": body
    }


def build_invoke_state(
    persist_state: Dict[str, Any],
    current_event_payload: Dict[str, Any]
) -> HostState:
    """
    组装每一轮graph调用的快照；
    persist_state：复刻Listener._host_states持久字段：task_id / section_pair_store / judgements
    瞬时字段 discussion_events、section_judgement 每轮重置。
    """
    return {
        **persist_state,
        "event_payload": current_event_payload,
        "discussion_events": [],
        "section_judgement": None
    }


async def run_10_times_graph_native():
    """
    核心主逻辑：原生10次调用graph.ainvoke；
    不mock LLM、不mock磁盘；全部业务逻辑走仓库原生实现。
    """
    task_id = "task_graph_main_10_001"
    # 从源码唯一数据源提取5个章节key，不再硬编码常量
    sec_keys: List[str] = get_all_fixed_section_keys()
    assert len(sec_keys) == 5, f"固定报告章节必须等于5个，实际拿到:{len(sec_keys)}个, keys={sec_keys}"

    # 原生构造graph，传入真实HostSectionJudge，会真实调用LLM
    real_judge = HostSectionJudge()
    compiled_graph = build_graph(section_judge=real_judge)

    # 构造10条SECTION_READY模拟payload
    invoke_payloads: List[Dict[str, Any]] = []
    # 1‑5 insight 单边
    for idx, sk in enumerate(sec_keys):
        payload = make_section_ready_payload(
            task_id=task_id,
            source="insight",
            section_key=sk,
            body=(
                f"【私域UGC证据摘要】章节:{sk}，收集微博、抖音、小红书用户讨论样本；"
                f"提取用户观点、情绪表达、相关话题标签；轮次={idx+1}"
            )
        )
        invoke_payloads.append(payload)

    # 6‑10 media补齐配对
    for idx, sk in enumerate(sec_keys):
        round_num = idx + 6
        payload = make_section_ready_payload(
            task_id=task_id,
            source="media",
            section_key=sk,
            body=(
                f"【公域媒体报道摘要】章节:{sk}，抓取主流新闻媒体、官方通报网页内容；"
                f"梳理报道时间线、媒体立场、引用事实材料；轮次={round_num}"
            )
        )
        invoke_payloads.append(payload)

    assert len(invoke_payloads) == 10, "必须构造10次事件"

    # 初始化跨轮持久状态，复刻SectionReadyListener._host_states
    persist_state: HostState = {
        "task_id": task_id,
        "section_pair_store": SectionPairStore(),
        "judgements": []
    }

    round_records: List[Dict[str, Any]] = []

    print("=" * 80)
    print(f"开始执行【原生10轮graph.ainvoke】")
    print(f"已加载固定报告章节列表：{sec_keys}")
    print("第6轮起会真实调用LLM，请等待模型返回...")
    print("=" * 80)

    for round_idx, event_payload in enumerate(invoke_payloads, start=1):
        print(f"\n---------- 轮次 {round_idx}/10 | source={event_payload['source']:<8} | section={event_payload['section_key']} ----------")

        invoke_state = build_invoke_state(
            persist_state=persist_state,
            current_event_payload=event_payload
        )

        # 直接调用原生编译graph，内部节点全部原生执行；generate节点真实调用LLM
        updated_state: HostState = await compiled_graph.ainvoke(invoke_state)

        disc_events = updated_state["discussion_events"]
        agent_events = [e for e in disc_events if e.source in ("insight", "media")]
        host_events = [e for e in disc_events if e.source == "host"]
        store = updated_state["section_pair_store"]
        judgements_list = updated_state["judgements"]

        rec = {
            "round": round_idx,
            "source": event_payload["source"],
            "section_key": event_payload["section_key"],
            "agent_cnt": len(agent_events),
            "host_cnt": len(host_events),
            "judge_total": len(judgements_list),
            "has_ready_pair": store.has_ready_pair(),
            "all_sections_done": store.all_sections_judged(),
            "host_secs": [e.section_key for e in host_events]
        }
        round_records.append(rec)

        print(f"agent事件:{rec['agent_cnt']} | host事件:{rec['host_cnt']} | 累计judgements:{rec['judge_total']}")
        print(f"has_ready_pair={rec['has_ready_pair']!s} | all_sections_done={rec['all_sections_done']!s}")
        if host_events:
            print(f"本轮host研判章节: {rec['host_secs']}")

        # 复刻Listener回写逻辑：只持久3个字段，丢弃全部瞬时字段
        persist_state = {
            "task_id": task_id,
            "section_pair_store": updated_state["section_pair_store"],
            "judgements": updated_state["judgements"]
        }

    # ====================== 脚本内置断言校验 ======================
    print("\n" + "="*80)
    print("10轮全部执行完毕，开始执行内部断言校验")
    print("="*80)

    # 1‑5轮 insight单边校验
    for rec in round_records[0:5]:
        if rec["host_cnt"] != 0:
            raise AssertionError(f"轮次{rec['round']} insight单边，不允许产出host事件，实际host_cnt={rec['host_cnt']}")
        if rec["judge_total"] != 0:
            raise AssertionError(f"轮次{rec['round']} 无host裁决，judgements必须为空，实际={rec['judge_total']}")
        if rec["has_ready_pair"] is True:
            raise AssertionError(f"轮次{rec['round']} 单边输入，has_ready_pair应当False")

    # 6‑9轮 media补齐，未全部闭环
    for offset, rec in enumerate(round_records[5:9], start=6):
        expect_judge = offset - 5
        if rec["host_cnt"] != 1:
            raise AssertionError(f"轮次{rec['round']} media补齐配对，host_cnt预期1，实际={rec['host_cnt']}")
        if rec["judge_total"] != expect_judge:
            raise AssertionError(f"轮次{rec['round']} 累计judge预期{expect_judge}，实际={rec['judge_total']}")
        if rec["all_sections_done"] is True:
            raise AssertionError(f"轮次{rec['round']} 任务未全部章节闭环，all_sections_done应当False")

    # 第10轮：全部闭环
    round10 = round_records[9]
    if round10["host_cnt"] != 1:
        raise AssertionError(f"第10轮host_cnt预期1，实际={round10['host_cnt']}")
    if round10["judge_total"] != 5:
        raise AssertionError(f"第10轮judgements总数预期5，实际={round10['judge_total']}")
    if round10["all_sections_done"] is not True:
        raise AssertionError(
            "第10轮全部章节mark完成，all_sections_done必须返回True！"
            "请检查SectionPairStore.all_sections_judged实现：必须校验全部5个固定章节都mark_judged。"
        )

    total_host = sum(r["host_cnt"] for r in round_records)
    if total_host != 5:
        raise AssertionError(f"全局host事件总数预期=5，实际={total_host}")

    print(f"\n全部断言校验通过！总host事件={total_host}，最终judgements数量={round10['judge_total']}")
    print("第10轮已经原生执行save_judgements，请前往项目输出目录查看judgements.json磁盘产物！")

    # 打印复盘表格
    print("\n========== 每轮完整复盘汇总 ==========")
    for r in round_records:
        print(
            f"轮{r['round']:2d} | src={r['source']:<7} | sec={r['section_key']:<28} "
            f"host={r['host_cnt']} | judgements={r['judge_total']} | "
            f"ready={r['has_ready_pair']!s:5} | all_done={r['all_sections_done']!s:5}"
        )


if __name__ == "__main__":
    """
    直接运行入口，无需pytest
    运行命令（项目根目录）：
        python tests/host_agent/run_graph_10_invoke_main.py

    注意：
    1. 需要把项目根目录加入PYTHONPATH，保证import引擎模块正常；
    2. 第6轮开始会真实调用LLM，模型配置、网络、密钥必须正常；
    3. 第10轮结束会真实落盘judgements.json。
    """
    # Windows兼容：避免asyncio默认策略警告；linux/mac执行无影响
    try:
        import asyncio
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    except Exception:
        pass

    asyncio.run(run_10_times_graph_native())
```

测试结果:

```
========== 每轮完整复盘汇总 ==========
轮 1 | src=insight | sec=background_overview          host=0 | judgements=0 | ready=False | all_done=False
轮 2 | src=insight | sec=heat_and_spread              host=0 | judgements=0 | ready=False | all_done=False
轮 3 | src=insight | sec=sentiment_and_opinion        host=0 | judgements=0 | ready=False | all_done=False
轮 4 | src=insight | sec=platform_and_group_diff      host=0 | judgements=0 | ready=False | all_done=False
轮 5 | src=insight | sec=deep_causes_and_impact       host=0 | judgements=0 | ready=False | all_done=False
轮 6 | src=media   | sec=background_overview          host=1 | judgements=1 | ready=False | all_done=False
轮 7 | src=media   | sec=heat_and_spread              host=1 | judgements=2 | ready=False | all_done=False
轮 8 | src=media   | sec=sentiment_and_opinion        host=1 | judgements=3 | ready=False | all_done=False
轮 9 | src=media   | sec=platform_and_group_diff      host=1 | judgements=4 | ready=False | all_done=False
轮10 | src=media   | sec=deep_causes_and_impact       host=1 | judgements=5 | ready=False | all_done=True 
```

