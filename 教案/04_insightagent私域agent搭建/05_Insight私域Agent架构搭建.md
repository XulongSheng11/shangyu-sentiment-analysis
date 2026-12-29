# 05‑InsightAgent 私域 Agent 架构搭建

**本章定位**

**只做工作流骨架搭建，定义模块、契约、状态、节点接口、LangGraph 拓扑；所有节点业务处理逻辑全部占位`pass`，不实现内部算法**。

不写任何节点内部业务代码：证据去重、重排、路由、摘要、报告生成都**放到下一章实现**。

实体契约`evidence.py`、`SearchResult/SearchHit`全部沿用 04 章定义，**本章不复刻完整实体源码，只做引用，只讲实体在图工作流中的流转角色**。

区分两大核心概念：`ResearchRunContext`（运行时依赖，**不可序列化，严禁存入 LangGraph State**）、`ResearchGraphState`（业务状态，全部可序列化，LangGraph 流转载体）。

## 1. InsightAgent 端到端执行流程【业务视角】

### 1.1 业务场景简介

> 用户输入：**一个舆情研究 query（例如：“分析本次高考加油私域传播舆情”）**
>
> 系统产出：**一份结构固定的 5 章节私域舆情分析报告 + 配套证据快照 report.md**。

<img src="assets/image-20260908180849512.png" alt="image-20260908180849512" style="zoom:60%;" />

业务诉求关键点：

1. 证据来源：两路召回，① MySQL 关键词检索私域帖子评论；② Milvus 向量语义检索；两路结果要合并、去重；
2. 报告章节是固定 5 个，不允许 LLM 随便新增 / 删减章节：事件概览、热度传播、情感观点、平台群体差异、深层原因影响；
3. 检索出来一大堆证据，需要把证据**分配到对应的报告章节**；
4. 5 个章节，每一章都需要拿分配给本章的证据，调用 LLM 生成该章节正文；**5 章是重复的摘要逻辑，需要循环执行**；
5. 5 章全部写完之后，把章节正文拼接成完整报告，把报告、原始证据快照落盘到本地文件；
6. 任务运行过程，需要对外输出进度（例如：「已完成证据检索｜正在生成第 2/5 章节」），供日志 / 前端展示(最后添加即可)；
7. 支持任务中断之后**可以从已经写完的章节位置恢复执行**，不用从头全部重跑。

重点业务难点: 

> 难点 1：**多章节循环生成正文**；5 次执行相同的 “章节摘要” 逻辑，但是每轮输入证据集合不一样；
>
> 难点 2：**任务可重入、可观测进度**；如果我们直接写普通 python `for section in sections: 调用LLM写一章`，一旦跑到第 3 章程序 crash，再次启动必须从头跑 5 章，无法从第 3 章断点恢复；同时很难精细化上报 “当前第 3/5 章” 进度。
>
> 解决方案：**把循环上推到 LangGraph 图的条件边，不在业务节点内部写 for 循环；用 cursor 游标记录当前执行到第几章**。

### 1.2 业务流水线7步骤【纯业务视角】

> 业务目标：输入一条舆情研究 Query，经过「检索→重排过滤→证据分章→循环生成各章节正文→汇总报告→落盘」，产出固定 5 章节舆情 markdown 报告

**整体业务链路简图**

<img src="assets/image-20260908181338904.png" alt="image-20260908181338904" style="zoom:33%;" />

#### Step1：证据双通道检索

> 目标：从 MySQL、Milvus 两路召回原始证据，完成合并、全局 doc_id 去重，产出完整的原始证据全集。

**输入**：用户舆情研究 Query

**业务动作**

1. **MySQL 关键词检索**：根据 query 检索私域帖子、评论，获取一批关键词命中的证据；
2. **Milvus 向量混合检索**：对 query 做 BGE‑M3 向量化，执行 dense/sparse 混合召回，获取语义相似的一批证据；
4. 过滤极端脏数据（可选轻量过滤：如完全空内容）。

**输出**：**原始证据全集**

- 集合内每一条证据都携带：帖子本体内容、发布信息、互动指标、两路召回来源分数、命中 query 元信息；
- 尚未做重排打分，尚未分配到任何报告章节。

#### Step2：证据重排 & 过滤

> 目标：对原始证据全集做质量过滤、统一业务打分；同时构建`doc_id → 完整证据`的索引字典，给后续路由、查表提供高效查找。

**输入**：Step1 产出的原始证据全集

**业务动作**

1. **无效证据过滤**：剔除过短、无实质内容、低质量、噪声垃圾证据，缩减后续处理体量；

2. 证据统一重排打分：结合舆情热度、向量召回 RRF 分数、证据时效性等维度，计算一条综合业务分数；

   > 注意：这里产出的是**上层业务重排分**，不会修改、覆盖 Step1 保留的原始双通道召回分数，原始召回分数完整留存，用于排查、评估、调试；

3. 构建 doc_id 证据索引字典：

   - key = 全局唯一`doc_id`；value = 完整证据对象；
   - 设计意图：后续大量业务需要根据 doc_id 快速拿到完整证据，避免反复遍历大列表，提升查找效率；
   - 这个字典是全流程**完整证据的唯一权威副本**，后续尽量传递 doc_id 字符串，不要到处拷贝完整证据，避免数据膨胀。

**输出**

1. 经过过滤、重排打分后的证据全集；
2. `doc_id → 完整证据`索引字典（唯一权威证据副本）；
3. `doc_id → 重排业务分数`的分数字典。

#### Step3：证据章节路由分配

> 目标：基于预定义的章节路由规则，把证据分配给对应报告章节；**只记录 “doc_id 属于哪些章节” 的映射关系，不拷贝完整证据本体**。

**输入**

1. Step2 产出：过滤重排后的证据全集 + doc_id 证据索引字典 + 每条证据的重排分数；
2. **静态预定义配置**：固定 5 个报告章节，每一章配置一组业务路由关键词（事件背景、热度传播、情感观点等维度关键词）。

**业务动作**

> 前提：报告章节是**业务固定 5 章，不会由 LLM 动态生成章节**；每一章绑定一组业务路由关键词。

1. 遍历全部证据：结合证据正文内容、证据重排分数、路由关键词匹配度，判断这条证据应该分配到哪一个 / 哪几个章节作为分析素材；
   - 一条证据可以分配给 1 个，也可以分配给多个章节；
   - 例如一条同时包含事件起因 + 群众情绪的评论，可以同时分配给「事件背景概览」和「公众情感与观点」两章；
2. 核心约束：只记录映射关系，不拷贝完整证据
   - 输出结构：`{章节key: [doc_id1, doc_id3, doc_id5...], 章节key2: [doc_id2 ...]}`
   - 字典的 value**仅仅是 doc_id 字符串列表，不存放完整证据对象**；
   - 好处：避免同一条证据分配多章节就多份拷贝，控制内存 / 序列化体积；证据本体统一从 Step2 的 doc_id 索引字典查表获取。

**输出**

> 章节 → doc_id 列表 的映射字典；只存字符串 id，不存完整证据。

#### Step4：章节执行前准备

> 目标：初始化报告章节骨架；根据 Step3 的 id 映射，查表组装每一章专属的证据子集；初始化循环游标`cursor`，为后续循环摘要做好全部前置准备。

**输入**

1. Step3 产出：章节‑doc_id 分配映射（仅 id 字符串）；
2. Step2 产出：`doc_id → 完整证据`权威索引字典；
3. **静态预定义章节配置**：5 个章节的固定元数据（章节 key、对外展示中文标题、各章节 LLM 写作指导、路由关键词）。

**业务动作**

1. 初始化报告章节骨架
   - 读取静态章节配置，生成 5 个章节的运行时骨架；
   - 骨架初始仅填充：`section_key`（程序内部唯一标识）、`title`（报告展示中文标题）；
   - **章节正文 body 此时不存在！还没有调用 LLM 生成，body 字段留空，等待循环摘要阶段填充**；
2. 按章节查表组装分章证据子集
   - 遍历每一个章节 key，拿到该章节分配到的 doc_id 字符串列表；
   - 拿着 doc_id，去 Step2 的**doc_id 权威索引字典查表，取出完整 EvidenceRecord 证据对象**；
   - 根据该章节配置的单章证据上限 + 证据重排分数，做证据截断，取 Top‑N；控制喂给 LLM 的证据规模，防止 Prompt 超限；
   - 得到**该章节专属、裁剪完成的证据子集**；
3. 对齐数组下标：
   - 产出二维数组：`section_evidence_records: list[list[EvidenceRecord]]`
   - 数组下标和`sections`章节骨架数组**严格一一对应**：下标 0 = 第一章，下标 1 = 第二章…… 下标 4 = 第五章；后续 cursor 游标直接取下标拿到对应章节的证据集合；
4. 初始化循环游标 cursor = 0
   - cursor 含义：下一轮循环，处理**数组下标为 0**的第一章；
   - cursor 是**流程控制字段，不是业务证据字段**，专门用于 LangGraph 条件边判断循环终止。

**输出**

1. 5 个章节运行时骨架列表：仅包含`section_key`、`title`，**body 正文尚未生成（NotRequired）**；
2. 二维数组`section_evidence_records`：下标与章节一一对应，每个下标存放该章节裁剪完成的证据子集；
3. 循环游标 `cursor = 0`，标记下一轮待处理章节下标。

#### Step5：循环：逐章节 LLM 生成章节正文

> 业务：重复执行 5 次相同的摘要逻辑，每一轮只处理**一个章节**；输入是当前 cursor 指向章节的专属证据子集；输出是该章节的正文 body。
>
> 重要架构约束：**本步骤内部不写 Python 原生`for`循环！循环逻辑交给 LangGraph 条件边 + cursor 游标实现**。

**单次循环输入（由 cursor 游标定位）**

1. 当前 cursor 下标，定位到：
   - 当前待处理章节的骨架（section_key、title，body 尚未生成）；
   - `section_evidence_records[cursor]`：该章节裁剪完成的专属证据子集；
2. 从**静态章节配置查表**获取本章节专属 LLM 写作 Guidance（写作边界、分析要求、输出约束）。

**单次循环内部业务动作（处理 1 个章节）**

1. 根据`cursor`，定位当前待处理章节元数据、该章节专属证据子集；
2. 读取静态配置中该章节的 LLM 写作指导（guidance）；
3. 将该章节的证据子集，渲染成 LLM 可接受的 Prompt 上下文（证据摘要、关键信息抽取，控制上下文长度）；
4. 组装完整 Prompt：用户原始 query + 章节写作 guidance + 渲染后的证据上下文；
5. 调用 LLM 大模型，生成**本章节的分析正文 body**；
6. 将生成的 body 回填到当前章节骨架的 body 字段；
7. 游标自增：`cursor = cursor + 1`，代表本章处理完毕，游标移动到下一章下标；
8. 上报进度：例如`正在生成第 {cursor+1}/5 章节`，供日志、前端页面消费。

**循环分支判断（公共路由逻辑，不属于章节摘要业务本身）**

> 循环判断逻辑抽成公共纯路由函数，Insight/Media 两套 Agent 可以直接复用；**不做业务计算，只读 state 的 cursor 和 sections 数组，返回分支字符串**。

- 判断条件：cursor < len(sections)（当前游标还小于总章节数，说明还有章节未生成）
  - 分支 1：还有未完成章节 → **回到 Step5 循环体，继续处理下一章**；
- 判断条件：cursor >= len(sections)（5 个章节 body 全部生成完成）
  - 分支 2：全部章节完成 → 跳出循环，进入 Step6 报告汇总。

#### Step6：汇总生成完整报告

> 目标：5 个章节 body 全部生成完毕，按照业务固定顺序，把分章节内容拼接成一份完整 markdown 报告。

**输入**

- state 中完整的 sections 数组：5 个章节`section_key`、`title`、全部已经生成完成的`body`正文。

**业务动作**

1. 按照**静态配置定义的固定章节顺序**（不能打乱顺序，不允许 LLM 重排章节）遍历 sections；
2. 组装完整 markdown 报告：
   - 报告头部：任务说明、原始用户 query、报告生成时间、数据来源说明；
   - 逐章节拼接：`## 章节标题` + 该章节生成的 body 正文；
   - 报告尾部：风险提示、证据边界说明（AI 生成内容仅供参考、结论基于现有证据等）；
3. 生成完整报告大文本字符串。

**输出**：完整的 markdown 格式报告文本（内存字符串，尚未落盘）。

#### Step7：报告 & 证据快照落盘

> 目标：把内存中的完整报告、原始证据集合持久化写入磁盘文件；整个舆情研究任务正式结束。

**输入**

1. Step6 产出：完整 markdown 报告文本；
2. Step1 原始证据全集（用于输出证据快照 evidence.json，保存本次检索全部证据，方便后续复现、人工核验证据、评估报告质量）；
3. 运行上下文配置：本次任务输出目录、task_id。

**业务动作**

1. 将完整 markdown 报告，写入磁盘：`{output_dir}/{task_id}/report.md`；
2. 执行完成，任务结束；

**输出：磁盘产物**

1. `report.md`：最终舆情分析报告；

### 1.3 Langgrah技术回顾

#### 1.3.1 State & Reducer（4 种 State 定义方式 + 运行时存取）

> 四种 State：基础 TypedDict、Annotated 自定义 Reducer、Pydantic BaseModel、带嵌套结构 TypedDict；演示运行时读取 / 增量更新规则

**1）基础 TypedDict（默认覆盖 reducer）**

```python
from typing import TypedDict
from langgraph.graph import StateGraph, START, END

class StateBase(TypedDict):
    msg: str
    count: int

def node_a(state: StateBase):
    # 运行时读取state
    print(f"读取state: {state}")
    # 返回增量，默认覆盖
    return {"msg": "hello base", "count": state["count"] + 1}

builder = StateGraph(StateBase)
builder.add_node("a", node_a)
builder.add_edge(START, "a")
builder.add_edge("a", END)
graph = builder.compile()
res = graph.invoke({"msg": "init", "count": 0})
print(res)
```

> 规则：字段无 Annotated，节点返回字段**直接覆盖原值**

**2）Annotated 自定义 Reducer（追加合并，最常用）**

```python
from typing import TypedDict, Annotated
from langgraph.graph import StateGraph, START, END

# reducer：旧值 + 新值合并
def add_list(a: list, b: list):
    return a + b

class StateAppend(TypedDict):
    messages: Annotated[list, add_list]

def node_b(state: StateAppend):
    print(f"读取messages: {state['messages']}")
    # 返回增量列表，reducer自动追加而不是覆盖
    return {"messages": ["ai: reply"]}

builder = StateGraph(StateAppend)
builder.add_node("b", node_b)
builder.add_edge(START, "b")
builder.add_edge("b", END)
graph = builder.compile()
res = graph.invoke({"messages": ["user: hi"]})
print(res) # messages 是合并后的列表
```

**3）Pydantic BaseModel State（强类型校验）**

```python
from pydantic import BaseModel
from langgraph.graph import StateGraph, START, END

class StatePydantic(BaseModel):
    name: str
    score: float

def node_c(state: StatePydantic):
    print(f"pydantic state读取: {state}")
    # 返回字典增量更新pydantic字段
    return {"score": state.score + 10}

builder = StateGraph(StatePydantic)
builder.add_node("c", node_c)
builder.add_edge(START, "c")
builder.add_edge("c", END)
graph = builder.compile()
res = graph.invoke({"name":"test", "score": 60})
print(res)
```

**4）嵌套结构 TypedDict State（复杂业务状态）**

```python
from typing import TypedDict
from langgraph.graph import StateGraph, START, END

class Address(TypeDict)
    city:str

class UserInfo(TypedDict):
    uid: str
    age: int
    address:Address 

# 最外层    
class StateNested(TypedDict):
    user: UserInfo
    task: str

def node_d(state: StateNested):
    print(f"嵌套state读取 uid: {state['user']['uid']}")
    # 增量只更新嵌套内部字段
    return {"user": {"age": state["user"]["age"] + 1,"address":{"city":"绥中县"}}}

builder = StateGraph(StateNested)
builder.add_node("d", node_d)
builder.add_edge(START, "d")
builder.add_edge("d", END)
graph = builder.invoke({"user":{"uid":"001","age":20}, "task":"query"})
print(graph)
```

#### 1.3.2 checkpointer快照回溯

> **案例核心讲解目标**

1. 演示 `Checkpointer`（检查点器）核心能力：**每一个超步自动保存完整快照（State 状态 + 图执行指针）**
2. 演示 `thread_id`：会话隔离，同一个会话下保存全部历史执行快照
3. 演示 `get_state()` 获取最新状态、`get_state_history()` 获取该会话全量历史快照
4. 演示**状态回溯（回滚）**：拿到历史某一步快照的完整 config，重新 invoke，**从快照断点继续往后执行，不是从头跑整张图**
5. 区分：快照不仅仅存业务 state，还存「执行位置指针」，这是 LangGraph Checkpointer 最关键特性（不只是存数据，还存程序跑到哪了）

> 业务流程：START → step_1 → step_2 → END
>
>  快照产生顺序：
>
>  快照 0：初始输入（START 之后，step_1 还没执行）
>
>  快照 1：step_1 执行完成（执行指针指向 step_2）[我们回溯用这一步]
>
>  快照 2：step_2 执行完成（执行指针指向 END，图结束）

```python
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver

# 定义图的状态结构
class StateCp(TypedDict):
    count: int
    msg: str


def step_1(state: StateCp):
    """业务节点1：count+1，标记step1执行完毕"""
    print("【节点 step_1】读取state：", state)
    # 返回增量state更新，只返回变更字段
    return {"count": state["count"] + 1, "msg": "执行完step1"}


def step_2(state: StateCp):
    """业务节点2：count继续+1，标记step2执行完毕"""
    print("【节点 step_2】读取state：", state)
    return {"count": state["count"] + 1, "msg": "执行完step2"}


# 1.构建图拓扑
builder_cp = StateGraph(StateCp)
builder_cp.add_node("step_1", step_1)
builder_cp.add_node("step_2", step_2)
builder_cp.add_edge(START, "step_1")
builder_cp.add_edge("step_1", "step_2")
builder_cp.add_edge("step_2", END)

# 2.【核心】挂载Checkpointer检查点器 MemorySaver内存版
# Checkpointer功能：每一轮超步执行结束，自动持久化一份快照
# 快照存储两部分关键内容：
#   ① 当前完整的业务State（所有字段）
#   ② 图的执行指针：记录下一步该跑哪个节点（执行位置）
# MemorySaver：内存存储，进程重启所有快照全部丢失；生产用Postgres/Redis检查点
checkpointer = MemorySaver()
graph_cp = builder_cp.compile(checkpointer=checkpointer)

# 3.会话配置：LangGraph v0.2+ thread_id必须放在configurable嵌套字典内
# thread_id：会话唯一标识，同一个thread_id下所有执行快照归属这一个会话，互相隔离
config = {"configurable": {"thread_id": "thread_001"}}


print("\n=====【Checkpointer快照回溯Demo】=====")
print("===== 第一次 invoke，完整跑一遍图：START→step1→step2→END =====")
# 传入初始输入，完整执行整张图；每跑完一个节点（超步）checkpointer自动落快照
res_cp1 = graph_cp.invoke({"count": 0, "msg": "初始值"}, config=config)
print("完整跑完图最终返回结果：", res_cp1)


print("\n===== 获取当前会话【最新状态】 get_state(config) =====")
# get_state：读取该thread_id会话的**最新一份快照**
current_state = graph_cp.get_state(config)
print("最新state业务数据：", current_state.values)
# current_state.config：这份快照完整配置，里面包含 thread_id、checkpoint_id、parent_checkpoint_id
print("当前快照完整config(携带checkpoint_id)：", current_state.config)


print("\n===== 获取该thread【全部历史快照】 get_state_history(config) =====")
# get_state_history：返回该thread_id下所有历史快照，按时间倒序排列（最新在前，最旧在末尾）
history = list(graph_cp.get_state_history(config))
print(f"历史快照总数量: {len(history)}")
for idx, snapshot in enumerate(history):
    # snapshot.values：快照保存的业务state
    # snapshot.config["checkpoint_id"]：每一份快照的全局唯一ID
    print(f"完整快照:{snapshot}")
    print(f"快照{idx} | state={snapshot.values} | checkpoint_id={snapshot.config['configurable']['checkpoint_id']}")

"""
快照列表说明（history是倒序！history[-1]最老，history[0]最新）
重点：history[1]这份快照不仅仅保存 state={"count":1,"msg":"执行完step1"}
还保存了【执行指针】：下一步应该执行 step_2，所以回溯的时候不会从头跑！
"""

print("\n===== 回溯：回到step1执行完成后的快照，重新执行 =====")
# rollback_config 直接拿历史快照的完整config对象，里面包含：
# thread_id、checkpoint_id(目标快照版本)、parent_checkpoint_id
rollback_config = history[1].config

# invoke(input=None)：input传None代表【复用快照里面已经保存的state，不从外部传入新输入】
# 关键行为：不是从头跑START→step1；直接从快照记录的执行位置继续往下跑，直接执行step2
rollback_res = graph_cp.invoke(None, config=rollback_config)
print("回溯执行结果：", rollback_res)
```

**Checkpointer（检查点器）完整功能总结（面试背诵）**

Checkpointer 四大核心功能

1. 快照持久化,每一轮执行结束，自动保存一份完整快照。快照两份内容：
   - 业务 State：当前全部状态字段
   - 执行指针：记录下一步待执行哪个节点（关键！区别普通只存数据的数据库）
2. 会话隔离（thread_id）用thread_id区分不同会话；同一个 thread 下所有快照归属于同一会话；不同 thread 之间快照完全隔离。
3. 时间旅行: 版本回溯 / 回放每个快照拥有唯一checkpoint_id；拿到历史快照的完整 config，invoke 可以从该断点继续执行，实现回滚、回放调试。
4. 支撑 Human‑in‑the‑loop 人机中断 interrupt执行到interrupt()暂停图的时候，Checkpointer 把当前挂起的状态 + 执行指针落盘；后续resume恢复时，从该快照断点继续跑。

**Checkpointer 三种实现选型**

| 实现类                     | 存储位置         | 特点                                    | 适用场景               |
| :------------------------- | :--------------- | :-------------------------------------- | :--------------------- |
| MemorySaver                | 内存             | 进程销毁数据全部丢失；仅本地 Demo、调试 | 开发测试，**禁止生产** |
| SqliteSaver                | 本地 sqlite 文件 | 单机持久化，不支持多进程分布式          | 单机小工具、原型       |
| PostgresSaver / RedisSaver | 数据库           | 分布式多实例共享会话快照                | 线上生产环境           |

#### 1.3.3 . human-in-the-loop 人机中断 interrupt

> 知识点
>
> 1. 必须挂载 checkpointer，interrupt 才能生效
> 2. 在**节点内部**调用 interrupt ()，立刻冻结当前超步，保存快照，退出 invoke
> 3. 恢复：`invoke(None, config, resume=xxx)`，resume 的值就是 interrupt 返回值
> 4. graph.get_state(config).next查看暂停后下一个待运行节点，判断图是否处于中断

```python
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import interrupt

class StateHuman(TypedDict):
    task_content: str
    approve_result: str

def agent_prepare(state: StateHuman):
    print("\n【agent_prepare】准备待审核任务")
    return {"task_content": "删除数据库中过期日志", "approve_result": "待审核"}

def human_review(state: StateHuman):
    print("\n【human_review】进入人工审核节点，准备暂停图")
    print(f"待审核任务：{state['task_content']}")
    # 执行到这里，节点函数挂起，保存现场；payload存入快照interrupts
    user_input = interrupt("请人工确认：是否允许执行该操作？输入 approve / reject")
    # 第一次invoke不会执行下面！只有resume恢复之后才走到这里
    print(f"\n【human_review】收到人工输入：{user_input}")
    return {"approve_result": user_input}

def agent_execute(state: StateHuman):
    print("\n【agent_execute】执行节点")
    if state["approve_result"] == "approve":
        return {"task_content": "任务已执行：清理过期日志"}
    else:
        return {"task_content": "任务拒绝，不执行操作"}

builder_h = StateGraph(StateHuman)
builder_h.add_node("agent_prepare", agent_prepare)
builder_h.add_node("human_review", human_review)
builder_h.add_node("agent_execute", agent_execute)

builder_h.add_edge(START, "agent_prepare")
builder_h.add_edge("agent_prepare", "human_review")
builder_h.add_edge("human_review", "agent_execute")
builder_h.add_edge("agent_execute", END)

checkpointer = MemorySaver()
graph_h = builder_h.compile(checkpointer=checkpointer)
config = {"configurable": {"thread_id": "thread_001"}}

print("\n=====【Human in the loop 人机审核Demo】=====")
print("===== 第一次调用invoke，执行到interrupt自动暂停 =====")
res = graph_h.invoke({"task_content": "", "approve_result": ""}, config=config)
print(f"第一次invoke返回(仅暂停时刻快照，不是最终结果): {res}")

# 查看暂停状态
pause_state = graph_h.get_state(config)
print("\n===== 当前暂停状态 =====")
print("state值：", pause_state.values)
print("下一个待执行节点next：", pause_state.next)
print("interrupts载荷(给前端展示给审核人看)：", pause_state.interrupts)

print("\n===== 恢复执行，传入 resume='approve' =====")
# resume的值会作为interrupt()的返回值，恢复断点继续执行human_review剩下代码
resume_result = graph_h.invoke(None, config=config, resume="approve")
print("最终结果：", resume_result)
```

**面试常见问题**

讲一下节点内部`interrupt()`的执行流程，resume 参数是怎么生效的？

1. `interrupt(payload)`是 LangGraph 的特殊原语，不是普通函数。节点函数执行到`interrupt(payload)`时，**不会继续向下执行节点后续代码；会把当前节点的局部执行上下文、局部变量全部冻结保存**，payload 存入快照的`interrupts`字段给前端展示给人工审核。
2. 立刻终止当前这一轮超步，Checkpointer 生成一份中断快照；invoke 正常返回，工作流挂起等待人工输入。此时节点没有执行完成，快照`next`指向当前卡住的节点。
3. 外部系统拿到人工输入后，调用`graph.invoke(None, config, resume=人工输入值)`；引擎加载中断快照，**把 resume 的值注入回当初挂起的 interrupt 调用点，作为 interrupt 的返回值**。
4. 恢复节点函数的执行上下文，**从 interrupt 那一行断点继续向下执行节点剩余代码，不会从头重新跑整个节点**；节点执行完成之后继续正常走边路由、后续超步，直到图运行结束。

interrupt 快照和普通回溯快照有什么区别？

1. 普通回溯快照：**一轮超步完整全部跑完**之后落盘；next 是下一轮将要启动的节点，节点全部执行完毕。
2. interrupt 中断快照：**某一个节点执行中途就暂停**；节点本身没有跑完；next 等于当前卡住的节点名字；快照携带`interrupts`载荷。恢复的时候是恢复节点内部断点，继续执行剩余代码，而不是开启全新超步从头跑节点。

resume 参数是什么？resume 可以传什么？

1. resume 是 invoke 的专用参数，只有快照处于 interrupt 中断状态的时候才需要传入；
2. resume 的值就是interrupt () 调用点的返回值；可以传字符串、字典等可序列化数据。真实业务场景：前端页面人工审核输入内容，后端把输入内容当做 resume 传给 invoke 恢复图。

#### 1.3.4 subgraph 子图模块化 

节点内`sub_graph.invoke()`

```python
from typing import TypedDict
from langgraph.graph import StateGraph, START, END

# ---------------- 子图：独立业务模块，自有State ----------------
class SubState(TypedDict):
    sub_input: str
    sub_out: str

def sub_process(state: SubState):
    """子图业务逻辑：处理输入生成输出"""
    print(f"【子图】收到输入：{state['sub_input']}")
    return {"sub_out": f"子图处理结果：{state['sub_input']}"}

# 构建编译子图
sub_builder = StateGraph(SubState)
sub_builder.add_node("sub_process", sub_process)
sub_builder.add_edge(START, "sub_process")
sub_builder.add_edge("sub_process", END)
sub_graph = sub_builder.compile()

# ---------------- 父图：自有独立State ----------------
class MainState(TypedDict):
    main_in: str
    main_out: str

def call_sub_node(state: MainState):
    """父图普通节点：调用子图，【显式映射输入输出】"""
    print(f"【父图】调用子图，父图输入：{state['main_in']}")
    # 父state → 子图输入：只传递需要的字段，解耦
    sub_in = {"sub_input": state["main_in"]}
    sub_resp = sub_graph.invoke(sub_in)
    # 子图输出 → 父state：只拿需要返回字段
    return {"main_out": sub_resp["sub_out"]}

# 组装父图
main_builder = StateGraph(MainState)
main_builder.add_node("call_sub", call_sub_node)
main_builder.add_edge(START, "call_sub")
main_builder.add_edge("call_sub", END)
main_graph = main_builder.compile()

# 运行
if __name__ == "__main__":
    result = main_graph.invoke({"main_in": "来自父图的数据"})
    print("\n【父图最终结果】", result)

    # 子图可以脱离父图，单独单元测试
    print("\n==== 子图独立单元测试 ====")
    sub_test = sub_graph.invoke({"sub_input":"单独测试子图"})
    print("子图单元测试输出：", sub_test)
```

`add_node("xxx", compiled_subgraph)`原生嵌入：父子共用同一个 thread/checkpoint，子图 interrupt 可以抛到父图；要求字段尽量对齐，适合完整嵌套工作流。

```python
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver

# ===================== 【子图】 =====================
# 重点：子图State字段 和 父图State字段【名字必须保持一致】，原生子图才会自动拷贝
class SubState(TypedDict):
    content: str   # 和父图字段同名！
    sub_result: str

def sub_business(state: SubState):
    print(f"【原生子图内部】接收到 content={state['content']}")
    return {"sub_result": f"子图处理>>{state['content']}"}

# 构建子图，编译，这里子图不要挂载独立checkpointer！！
sub_builder = StateGraph(SubState)
sub_builder.add_node("sub_business", sub_business)
sub_builder.add_edge(START, "sub_business")
sub_builder.add_edge("sub_business", END)
sub_graph_native = sub_builder.compile() # 无独立checkpointer

# ===================== 【父图】 =====================
# 父图state字段 和子图同名：content、sub_result
class MainState(TypedDict):
    content: str
    sub_result: str

# 父图：不需要写包装调用函数！直接把编译好的子图实例add_node
main_builder = StateGraph(MainState)
# 核心API：add_node(节点名称, 编译完成的子图实例)
main_builder.add_node("my_native_sub", sub_graph_native)

main_builder.add_edge(START, "my_native_sub")
main_builder.add_edge("my_native_sub", END)

# 父图挂载唯一一份checkpointer，父子共用
parent_checkpointer = MemorySaver()
main_graph = main_builder.compile(checkpointer=parent_checkpointer)
config = {"configurable": {"thread_id": "thread_parent_001"}}

if __name__ == "__main__":
    res = main_graph.invoke({"content":"父图传入的内容"}, config=config)
    print("\n【父图最终输出】", res)

    # 重点：子图内部快照会合并进父图同一个thread，可以直接在父图查询完整历史！
    history = list(main_graph.get_state_history(config))
    print(f"\n父图可以看到完整快照链，快照总数：{len(history)}")
    for idx, snap in enumerate(history):
        print(f"快照{idx} | values={snap.values}")
```

**适合使用子图的场景**

场景 1：同一套 Agent 工作流，多处重复使用

> - NL2SQL 系统：「Schema 字段召回 + 元数据校验」这套流程，指标查询、临时即席查询两条分支都要用，封装子图。
> - 客服 Agent：「用户意图识别 + 敏感词校验」多处分支复用。

场景 2：父流程内部包含一套完整独立子业务链路（多节点、有分支、有条件边）

>  主 Agent：接收用户问题 →【RAG 检索子图（解析文档→分块→多路召回→重排）】→ 大模型生成回答。
>
>  子图内部一整条复杂链路，父图只传 query，拿返回结果。

场景 3：子流程内部需要人机介入 interrupt、断点回溯（**必须选方式 2 原生嵌入子图**）

>  多智能体诊断平台：子图执行风险操作（删除数据、变更配置），子流程中途触发人工审核；父图统一管理 thread，统一 resume 恢复，整条链路快照统一保存，支持回溯审计。

场景 4：多智能体架构，子 Agent 的完整工作流封装为子图

> 主规划 Agent 拆解任务，分发给多个子 Agent；每个子 Agent 自己的思考‑工具调用‑反思流程封装成子图。
>
>  主图只负责任务分发、结果聚合；每个子 Agent 内部逻辑下沉子图。

**子图相关高频面试题**

**Q1：LangGraph 中子图（subgraph）的作用是什么？**

> 参考答案：子图本质是对一整套工作流（节点、边、分支）进行模块化封装
>
> ，类似普通开发的函数组件。

主要作用：

1. **解耦**：把复杂子业务下沉，简化主图编排，主图不用关心子图内部细节。
2. **复用**：同一套子流程可以在父图多处节点 / 分支调用，避免重复写节点与边。
3. **测试**：节点 invoke 模式下子图可以脱离父图，独立做单元测试、批量回归。
4. **支持人机中断与回溯（原生嵌入）**：原生嵌入子图共享父图 thread/checkpoint；子图内部 interrupt 可以向上抛给父图，整条会话统一快照、统一回溯审计。
5. **多智能体场景**：每个子 Agent 完整思考工具调用流程封装为子图，主图负责任务分发聚合。

> 补充：子图不是必选项，如果只是简单 1‑2 个节点，不需要过度封装。

**Q2：LangGraph 实现子图有哪两种实现方式？分别简单说明。**

1. **方式 1：父图普通节点内部调用 sub_graph.invoke()**
   - 子图是编译好的 Graph 实例，在 node 函数内部手动 invoke 调用。
   - 父子拥有**相互独立的 thread_id、独立 checkpoint**，会话隔离。
   - 需要**手动写代码完成父子 state 输入输出字段映射**，父子 state 可以完全不一样。
   - 优点：子图可以脱离父图直接 invoke，方便单元测试。
   - 缺点：子图内部 interrupt 人机中断不会向上冒泡，父图感知不到，会卡死；父图 get_state_history 看不到子图内部快照。
2. **方式 2：原生嵌入子图 add_node(node_name, compiled_subgraph)**
   - 直接把编译后的子图实例，作为节点添加到父图，**不需要手写包装调用函数**。
   - **父子共用同一个 thread_id、同一份 checkpoint**。子图产生的快照、interrupt 全部合并进父图会话。
   - 默认规则：**只自动拷贝父子 state 中名字完全相同的字段**；字段名不一致需要 transform 转换器做映射。
   - 优点：子图内部 interrupt 可以抛到父图，父图可以 resume 恢复；父图可以看到子图全部快照，支持完整链路回溯审计；适合嵌套多智能体、子流程带人工审核。
   - 缺点：子图不方便独立单元测试；字段名不对齐容易踩空字段 bug；子图**不要挂载独立 checkpointer**。

**Q3：使用子图有哪些工程上的坑点？**

1. **方式 1 坑：子图内部不要写 interrupt，中断不会冒泡，父图卡死。**

   >**冒泡（bubble up）：** 子图内部产生的中断事件，**向上传递给父图**，让父图感知到：现在工作流暂停了、拿到中断 payload、父图可以调用`resume`恢复。
   >
   >**不会冒泡 = 中断只发生在【子图自己的内部上下文】，父图完全收不到、看不见这个中断信号；父图卡在调用子图的那一行代码，僵住。**

2. **方式 2 坑：原生嵌入子图不要给子图单独挂载 checkpointer**，会造成两套存储隔离，失去原生子图共享会话的意义；checkpointer 统一由父图 compile 的时候传入。

3. **方式 2 坑：字段名不一致，自动拷贝失效，子图拿到空字段；要么对齐字段名，要么使用 transform 转换器。**

4. 不要过度嵌套子图：子图套子图多层嵌套，快照历史会变得非常复杂，排错调试成本急剧上升；工程实践建议嵌套层级不超过 2 层。

5. 无论哪种子图，都要遵循最小状态传递原则：不要把父图全部 state 一股脑传给子图，只传递子流程真正需要的字段；返回也只返回必要字段，避免 checkpoint 快照体积膨胀，序列化性能变差。

6. 方式 1 节点 invoke 子图是**同步阻塞调用**，不要在循环里面大量调用子图，容易出现超时问题。

**Q4**：我现在做一个多智能体系统，主规划 Agent 把任务拆分，分发给 3 个子 Agent；每个子 Agent 内部有思考、调用工具、甚至中间人工复核；要求：父会话可以看到每一个子 Agent 内部完整执行快照，支持整体回溯。请问选择哪种子图方案？为什么？

> 参考答案：选用方式 2 原生嵌入子图 add_node (compiled_subgraph)

原因:

1. 每个子 Agent 内部存在**人工复核 interrupt**，需要向上抛给父图，父图统一 resume 恢复。方式 1 节点 invoke 子图，子图 interrupt 不会冒泡，会直接卡死，不能选。
2. 业务要求父会话可以看到每一个子 Agent 内部完整快照，支持整体回溯；原生嵌入子图父子共用同一个 thread/checkpoint，子 Agent 内部所有快照全部合并进入父图 history，可以完整审计整条链路。
3. 缺点：子 Agent 子图不方便单独单元测试；可以单独写单元测试用例，构造模拟父 state 输入，把子图嵌入临时父图来做测试。

#### 1.3.5 近期班级反馈企业面试真题

**LangGraph vs LangChain 对比（最高频）**

1. LangChain 和 LangGraph 的区别是什么？(盛业控股集团)
2. **使用 LangGraph 和 LangChain 在实现并联和串联工作流上有何显著区别？**（猎户座公寓）
3. **LangChain 里面的 Middleware 是干嘛的？**（水滴公司，石从伟 Q16，对比配套题）
4. **LangChain 中的 LCEL | prompt |  model |  parser  |  |  是什么概念？**（猎户座公寓，对比配套题）

**LangGraph 核心机制（Checkpoint /thread_id/ State / 反思）**

1. **LangGraph 中的 checkpoint 有什么作用？**（猎户座公寓）
2. **LangGraph 里面的 thread_id 是干什么的？**（水滴公司 / 无限极）
3. **一次对话怎么和 LangGraph 结合起来的？**（水滴公司 / 无限极）
4. **state / context 怎么理解？**（盛业控股集团）
5. **LangGraph 中的反思机制是如何实现的？**（世芯可铭）

> 这组直接对应你学的 Checkpointer + thread_id + Superstep 快照原理。反思机制（Reflection）本质：LLM 生成 → 评估 → 回到节点重新生成，对应条件边 / Command 循环。

**LangGraph 多智能体构建（问得最多的一类）**

1. **LangGraph 如何构建多智能体？**（盛业控股集团）
2. **多智能体任务板怎么设计？主智能体如何规划任务？子智能体如何接收任务？**（三一集团 / 树根互联）
3. **任务状态如何追踪？任务之间的顺序依赖、并行执行、失败返回怎么处理？**（三一集团 / 树根互联）
4. **搜索、片段整理、聚合报告生成这类任务，如何拆分和重聚合？任务拆分和状态依赖怎么实现？**（三一集团 / 树根互联）
5. **工单抽取、工单查询这类能力是作为工具调用，还是固定 LangGraph 节点？**（三一集团 / 树根互联）
6. **如何保证大模型按照你们预设的流程执行？有用到 Guardrails 吗？**（水滴公司 / 无限极）
7. **多 Agent 如何做任务规划与通信设计？如何区分单 Agent、多 Agent 适用场景？**（中关村科金）
8. **单个 Agent 挂载 200 个业务工具，上下文超限、工具误调用怎么解决？**（中关村科金）

**LangGraph 项目落地 / 选型（高频追问 "为什么选它"）**

1. **你们项目中 LangGraph 用了哪些功能？**（水滴公司 / 无限极）
2. **LangGraph 在项目中落地了哪几块业务？**（达卯智能）
3. **项目选型 LangGraph、DeepAgent 的原因？了解 SpringAI、AgentCorp 这类 Java 智能体框架吗？**（中关村科金）
4. **为什么项目用 DeepAgents，不用 LangGraph？**（linkdoc）
5. **你如何看待 LangGraph 在业界已被淘汰的说法？**（岫川网络）
6. **是否了解脱离 LangGraph 这类框架，直接裸开发智能体？**（三一集团 / 树根互联）
7. **平时 Skill 是如何设计的？讲讲 SKILL-MCP 和 SKILL-CLI**（智慧芽，聂志斌）

**LangGraph 工程实践（结合项目细节）**

1. **文档分片（Chunk）逻辑：使用 LangGraph 自带分片还是自研？按标题切分的具体思路？**（量之智能，）
2. **你们的人机交互是怎么做的？**（水滴公司 / 无限极）
3. **这个智能体的调用链是什么？在哪一层？**（水滴公司 / 无限极）
4. **如果模型会调用工具，你们是否评估工具调用成功率、工具使用率？**（三一集团 / 树根互联）

## 2. 业务存储对象设计

整个 Agent 运行时，有两类完全不同的数据：

1）**运行时工具资源**：LLM 客户端、回调函数、输出目录；属于 “干活的工具”；**不可序列化；绝对禁止塞进 LangGraph State**；放在`ResearchRunContext`；在**节点实例化阶段注入给每一个节点**，节点内部`self.context`访问。

2）**业务过程产出数据**：query、证据集合、章节、cursor 游标、报告文本；属于业务分析产出；**全部字段要求可序列化**；放在`InsightState`，作为 LangGraph 节点之间的 “数据传送带”，节点读 state，返回增量字典，LangGraph 自动合并更新。

### 2.1 ResearchRunContext 运行时上下文

文件路径：`engines/common/research_graph_runtime.py`

```python
from dataclasses import dataclass
from typing import Callable

from engines.common.llm import LLMClient
from engines.contracts.agent_rules import ROLE_KEY

# 本次不用关注
@dataclass(slots=True)
class ProgressUpdate:
    """
    节点进度更新载荷【数据载体】
    作用：节点调用report_progress()向上层业务推送进度时，封装状态、提示消息、进度百分比
    """
    status: str  # 状态标记，例如 "starting" / "finished"
    message: str  # 人类可读进度提示文本
    progress_pct: int  # 进度百分比 0‑100


ProgressCallback = Callable[[ProgressUpdate], None]


@dataclass(slots=True)
class ResearchRunContext:
    """
    单次 Insight/Media 研究任务运行所需的共享依赖与元数据。
    红线：本类存放【运行时工具资源】，**对象整体不可序列化，严禁写入LangGraph State！**

    生命周期：
        每一次调用agent.run()启动新舆情任务，new一份独立ResearchRunContext；
        Graph构建、实例化每一个Node节点的时候，通过节点__init__(context)构造函数注入；
        节点内部通过 self.context.xxx 访问资源；
        任务执行完毕，graph实例销毁，context随之销毁；**全程不进入LangGraph state字典流转！**
    context中的task_id/role只是给节点运行时快速读取；
    """
    task_id: str  # 当前研究任务唯一ID
    role: ROLE_KEY  # Agent角色: insight / media
    llm_client: LLMClient  # LLM大模型IO客户端实例 不可序列化！禁止进state
    output_dir: str  # 报告输出本地目录路径（运行环境配置字符串，不放state）
    progress_callback: ProgressCallback | None  # 上层传入进度回调函数,函数对象不可序列化！严禁存入state

    def report_progress(self, status: str, message: str, pct: int) -> None:
        """节点统一上报进度；存在回调则推送进度；无回调空执行 / 后续更新"""
        if self.progress_callback:
            self.progress_callback(ProgressUpdate(status, message, pct))
            
            
async def handle_research_graph(
        context: ResearchRunContext,
        graph: Any,
        query: str,
):
    """
    以统一初始状态执行研究 Agent 的 LangGraph。
    Insight、Media两套Agent共用该执行函数，消除重复代码
    - 只构造最小初始state：task_id / query / role
    - 其余全部业务字段，在各个节点运行过程中逐步产出
    :param context: 运行上下文工具包
    :param graph: 已经编译完成的langgraph图对象
    :param query: 用户原始查询问题
    """
    initial_state = {"task_id": context.task_id, "query": query, "role": context.role}
    await graph.ainvoke(initial_state)


def route_after_section_summary(state: dict[str, Any]) -> str:
    """
    按游标判断继续下一章节摘要或全部完成。
    公共同步路由函数，**不是业务节点**，两套Agent直接复用
    逻辑：读取state中的cursor游标与sections章节列表
        cursor < len(sections) → 返回 "next_section"：继续循环，写下一个章节
        cursor >= len(sections) → 返回 "all_done"：全部章节完成，退出循环进入报告生成
    :param state: graph状态字典，读取cursor、sections字段
    :return: 字符串key，匹配SECTION_SUMMARY_LOOP_MAPPING映射表
    """
    cursor = state.get("cursor", 0)
    sections = state.get("sections")
    return "next_section" if cursor < len(sections) else "all_done"


SECTION_SUMMARY_LOOP_MAPPING = {
    "next_section": "summarize_sections",
    "all_done": "generate_agent_report",
}
```

传递规则: 

1. **每一次`agent.run()`执行一个舆情任务，新建一份独立的`ResearchRunContext`实例；多并发任务各自拥有自己 context 实例，严禁多任务共用同一个 context，防止 task_id、callback 串任务。**
2. Graph 构建阶段：**实例化每一个 Node 节点的时候，把 context 传入每一个节点的构造函数`__init__(context)`；节点实例保存`self.context`；**
3. `ResearchRunContext`属于**图实例的运行期资源；全程不会进入 LangGraph 的 state 字典流转；**
4. state 里面依然保留`task_id`、`role`；**不要认为 context 有，state 就可以删掉这两个字段**。state 快照必须自包含，任务中断重入的时候，context 已经销毁，state 要能完整恢复业务。

### 2.2 公共节点抽象基类 `ResearchNode(ABC)`

> 为什么节点用**可调用类（实现`__call__`），而不是普通 async 函数节点**?

文件路径：`engines/common/research_graph_runtime.py`

```python
class ResearchNode(ABC):
    """
    研究 Agent 图节点抽象基类。
    所有LangGraph业务节点（检索/重排/路由/摘要/报告生成/持久化）必须继承该基类

    选择【可调用类实例】而不是普通async函数节点，解决4个工程痛点：
    1. 规避循环构建graph时lambda闭包延迟绑定bug：
    实例__init__立刻绑定变量存入self，不会出现变量串值。
    2. ABC抽象约束，IDE编码阶段校验节点签名；普通函数只有运行时报错。
    3. __init__一次性初始化service/模型，实例持有资源，多次任务复用，无全局变量，并发安全。
    4. 业务语义清晰：节点是独立处理单元，self挂载自己的上下文、依赖服务。

    强制两条编码规约：
    ① 所有业务节点构造函数签名：def __init__(self, context: ResearchRunContext)；保存self.context；可以在__init__实例化内部service、加载静态配置；不要在__call__里面做重量级初始化；
    ② 必须实现抽象方法：async def __call__(self, state: dict[str, Any]) -> dict[str, Any]
        - 入参state：LangGraph流转完整state字典；节点只读自己需要的key；
        - 禁止原地修改入参state里面的list/dict可变对象！会导致LangGraph增量合并失效！【高频坑】
        - 返回值：**只返回发生变更字段的增量字典，不要返回完整state大对象！LangGraph自动把返回dict合并到全局state**
    """
    def __init__(self, context: ResearchRunContext) -> None:
        self.context = context

    @abstractmethod
    async def __call__(self, state: dict[str, Any]) -> dict[str, Any]:
        """
        节点执行入口。
        :param state: LangGraph流转的状态字典（传送带，业务数据）
        :return: dict，仅返回变更字段增量字典，不要返回完整state
        """
        ...
```

痛点 1：规避循环构建 graph 时 lambda 闭包延迟绑定 bug

用普通 lambda / 普通函数作为 LangGraph 节点，在循环批量注册多个节点场景下，会出现

闭包延迟绑定（late binding），全部节点都拿到循环最后一次的变量值，发生「变量串值」。

解决方案：不用 lambda，改用**可调用类实例（实现__call__）**；`__init__`构造函数在实例创建时刻立刻把变量捕获存入`self`，**立刻绑定，不是运行时才去读外部循环变量**。

核心原理区分：

- lambda 闭包：**保存变量的引用，调用的时候才去读取变量当前值（延迟绑定 late‑binding）**
- 类实例`__init__`：**实例构造瞬间，直接把值拷贝存入实例属性 self（立即绑定 eager‑binding）**

**先看：错误版本｜lambda  / 循环闭包 bug（复现问题）**

```python
from langgraph.graph import StateGraph, START, END
from typing import TypedDict

class State(TypedDict):
    msg: str

def build_graph_with_lambda():
    builder = StateGraph(State)

    node_names = ["node_A", "node_B", "node_C"]
    for name in node_names:
        # ==========去掉默认参数 name=name！纯闭包！==========
        def node_func(state):
            # 运行时才去外层作用域找name（late binding 延迟绑定）
            print(f"当前节点内部拿到的name = {name}")
            return {"msg": f"处理完成:{name}"}

        builder.add_node(name, node_func)

    builder.add_edge(START, "node_A")
    builder.add_edge("node_A", "node_B")
    builder.add_edge("node_B", "node_C")
    builder.add_edge("node_C", END)
    graph = builder.compile()
    return graph

if __name__ == "__main__":
    g = build_graph_with_lambda()
    res = g.invoke({"msg": "测试"})
    print("最终结果：", res)
```

运行bug: 

```
当前节点内部拿到的name = node_C
当前节点内部拿到的name = node_C
当前节点内部拿到的name = node_C
最终结果： {'msg':'处理完成:node_C
```



> 为什么？
>
>  for 循环迭代完毕，循环变量name最后等于node_C。
>
>  lambda / 函数闭包不拷贝当时的值，只保存变量引用；等到图真正 invoke 执行节点的时候（循环早就跑完了），才读取name，此时变量已经是循环末尾的值。这就是闭包延迟绑定，循环构建图出现串值 bug。
>
>  这个 bug 在批量动态生成大量 LangGraph 节点（比如批量生成工具节点、批量生成子 agent）的时候，非常容易踩坑。

**【可调用类实例】（也就是ResearchNode 基类思路）**

核心：循环的时候，实例化对象，__init__立刻把循环变量拷贝到 self 的实例属性，每个实例拥有自己独立的 self，后续节点执行时读self.xxx，不会再去读外层循环变量。类要成为 LangGraph 节点：实现 __call__(self, state)

方法，LangGraph 调用节点的时候，会调用实例对象，等价调用obj(state)。

```python
from abc import ABC, abstractmethod
from langgraph.graph import StateGraph, START, END
from typing import TypedDict

# 抽象基类，对应你文档的ResearchNode
class ResearchNode(ABC):
    """LangGraph业务节点抽象可调用基类"""
    def __init__(self, node_label: str):
        # 【构造时刻立刻捕获变量，存入实例self，立即绑定】
        self.node_label = node_label

    @abstractmethod
    def __call__(self, state):
        """LangGraph节点入口：可调用对象，实现__call__"""
        raise NotImplementedError

# 具体业务节点实现
class PrintLabelNode(ResearchNode):
    def __call__(self, state):
        # 执行节点的时候，读取自己实例的self.node_label，不读外部循环变量！
        print(f"【类实例节点】内部self.node_label = {self.node_label}")
        return {"msg": f"处理完成:{self.node_label}"}


def build_graph_with_class_node():
    builder = StateGraph(StateGraph)
    node_names = ["node_A", "node_B", "node_C"]

    for name in node_names:
        # 循环每一轮：实例化对象！__init__立刻执行，name拷贝进self.node_label
        node_obj = PrintLabelNode(node_label=name)
        # add_node 第二个参数可以传【可调用实例】，langgraph会调用obj(state)
        builder.add_node(name, node_obj)

    builder.add_edge(START, "node_A")
    builder.add_edge("node_A", "node_B")
    builder.add_edge("node_B", "node_C")
    builder.add_edge("node_C", END)
    graph = builder.compile()
    return graph


class State(TypedDict):
    msg: str

if __name__ == "__main__":
    g = build_graph_with_class_node()
    res = g.invoke({"msg": "测试"})
    print("最终结果：", res)
```

正确输出，bug 消失

```
【类实例节点】内部self.node_label = node_A
【类实例节点】内部self.node_label = node_B
【类实例节点】内部self.node_label = node_C
最终结果： {'msg': '处理完成:node_C'}
```

###  2.3 跨 Agent 通用业务状态实体 

这是 LangGraph 的**传送带 state**；所有字段必须可以序列化；Insight 私域、Media 公域两套 Agent 共用这份基础骨架；各自扩展自己的专属字段。

技术选型：`TypedDict` 实现**渐进式状态**；`Generic[SectionStateT]`泛型；`NotRequired`语义。

文件路径：`engines/contracts/research_graph_state.py`

```python
from typing import Generic, TypeVar
from typing_extensions import NotRequired, TypedDict
from engines.contracts.agent_rules import ROLE_KEY

# media/insight -> media -> 网络检索 -> 属性扩展
class SectionState(TypedDict):
    """
    【运行时章节状态】极度容易混淆：区分静态SectionDefinition配置！！

    section_key: str，程序内部唯一标识，例如 background_overview
    title: str，报告展示用章节标题
    body: NotRequired[str]
    NotRequired含义：**该键不是必须存在！**
    """
    section_key: str
    title: str
    body: NotRequired[str]

# 定义泛型,必须是
SectionStateT = TypeVar("SectionStateT", bound=SectionState)

class ResearchGraphState(TypedDict, Generic[SectionStateT]):
    """
    研究图全流程共享的运行标识、章节与报告状态。
    Generic[SectionStateT] 泛型：
        InsightAgent、MediaAgent可以各自扩展自己的章节字段，同时复用这套基础state。
    total=False：渐进式状态
        不需要初始化就拥有全部key；各个节点执行过程中，一点点产出各个字段。
        LangGraph节点返回增量字典，自动合并更新状态。

    公共字段说明：
        task_id: 本次研究任务唯一id
        query: 用户原始查询问题
        role: Agent角色，insight私域 / media公域
        sections: 章节数组，泛型，支持Insight/Media各自扩展章节结构；数组元素是SectionState运行时章节，不是静态SectionDefinition配置！
        cursor: 章节循环游标，标记当前处理到第几个章节，用来控制循环；【流程控制字段，不是业务证据字段】
        final_report: 全部章节处理完成后生成的完整报告文本
    """
    task_id: str
    query: str
    role: ROLE_KEY   # 为了方便打日志 和数据持久化
    # 现状：当前 05 只实现 InsightAgent，看起来完全可以直接写sections: list[SectionState]；
    # 但是这份契约设计是面向后续 Media 公域 Agent，两份 Agent 的章节状态未来可能扩展字段。
    sections: list[SectionStateT]  # 章节的信息 5个 章节英文名字 / 中文名字 / 章节的总结内容
    cursor: int    # 已经完成章节的识别的数量 0 1 2 3 4 5 
    final_report: str  # 最终整体md内容
```

### 2.4 章节循环核心字段 `cursor` 游标

- `cursor`：int 整型；**流程控制字段，不是业务证据字段**；初始值 = 0；`section_preparation_node`产出并初始化为 0；
- 每完成一章摘要，`section_summary_node`把`cursor += 1`；返回增量 state 更新 cursor；
- 公共路由函数 route_after_section_summary(state)读取cursor与len(state["sections"])做判断：
  - `cursor < len(sections)` → 返回`next_section`，条件边跳转回`section_summary_node`，继续循环下一章；
  - `cursor >= len(sections)` → 返回`all_done`，跳出循环，进入报告生成节点；

> 关键设计：**章节循环不在`section_summary_node`节点内部写 python for 循环！！** 循环交给 LangGraph 条件边实现；

### 2.5 InsightState 私域 Agent 扩展状态

> 继承泛型基类`ResearchGraphState[SectionState]`；复用公共字段`task_id/query/role/sections/cursor/final_report`；扩展**私域召回链路专属证据状态字段**。

文件路径：`engines/insight_agent/state.py`

```python
from engines.contracts.evidence import EvidenceRecord
from engines.contracts.research_graph_state import ResearchGraphState, SectionState

class InsightState(ResearchGraphState[SectionState]):
    """
    Insight(私域)Agent专属LangGraph状态
    1. 继承泛型基类 ResearchGraphState[SectionState]，自动复用公共字段：task_id、query、role、sections、cursor、final_report
    2. 本State只定义字段；**字段的产出节点、消费节点、语义，写下面表格；业务逻辑全部放到06章节实现**
    """
	# mysql milvus
    retrieved_records: list[EvidenceRecord]
    """
    产出节点：evidence_retrieval_node
    消费节点：evidence_reranking_node
    含义：检索完成之后，hybrid_recall输出的**完整原始召回证据集合**；两路召回合并完成，未经过重排、未做章节分配的全部原始证据；
    约束：state中证据的标准载体；SearchResult/SearchHit到此已经全部销毁，不会进入state。
    """
	# 去重后的数据  {doc_id,数据}
    records_by_id: dict[str, EvidenceRecord]
    """
    产出节点：evidence_reranking_node
    消费节点：section_evidence_routing_node、section_preparation_node
    含义：证据id映射表；key=doc_id；value=完整EvidenceRecord对象；
    设计：证据唯一权威副本字典；后续路由、准备节点频繁按doc_id查找完整证据对象；避免反复遍历list做查找，提升路由阶段查找效率；
    架构原则：**完整EvidenceRecord对象尽量只在这个字典保存一份权威副本；其他状态字段优先传递doc_id字符串，不要反复拷贝完整EvidenceRecord对象，防止state序列化体积爆炸**。
    """
	# 每个数据得分 {doc_id,分 = mysql + milvus  +  hotness_score}
    rerank_scores: dict[str, float]
    """
    产出节点：evidence_reranking_node
    消费节点：section_evidence_routing_node
    含义：重排打分结果；key=doc_id，value=重排之后的分数；
    约束：**只存id‑分数映射，不重复存完整EvidenceRecord，控制state体积；分数语义由重排节点业务定义；本章仅定义字段，打分逻辑pass占位06实现**。
    """
	# 章节 -> 章节关联数据的id列表
    section_record_ids: dict[str, list[str]]
    """
    产出节点：section_evidence_routing_node
    消费节点：section_preparation_node
    含义：**章节‑证据ID映射**；key=section_key章节标识；value：分配给该章节的doc_id字符串列表；
    架构强约束：**只存doc_id字符串，绝对不存完整EvidenceRecord对象！！**
    设计意图：解耦“证据分配关系”和“证据实体本身”；降低state体积；后续章节准备节点拿着id，去records_by_id唯一字典查表取出完整证据组装章节证据列表；
    """
	# 章节 -> 真实的数据列表
    section_evidence_records: list[list[EvidenceRecord]]
    """
    产出节点：section_preparation_node
    消费节点：section_summary_node（循环读取cursor下标）
    含义：按章节分组证据集合；**外层数组下标严格对齐state.sections数组下标、cursor游标三者一一对应！！**；
    每一个下标元素，是对应章节裁剪过滤之后、专供该章节摘要使用的证据对象列表；
    循环逻辑：cursor=0，取下标0的证据列表，生成第一章；cursor=1取下标1，生成第二章，以此类推；
    """
```

**InsightState 证据字段总表**

| state 字段                 | 类型                         | 产出节点     | 消费节点                   |
| :------------------------- | :--------------------------- | :----------- | :------------------------- |
| `retrieved_records`        | `list[EvidenceRecord]`       | 证据检索节点 | 证据重排节点               |
| `records_by_id`            | `dict[str,EvidenceRecord]`   | 证据重排节点 | 章节路由节点、章节准备节点 |
| `rerank_scores`            | `dict[str,float]`            | 证据重排节点 | 证据路由节点               |
| `section_record_ids`       | `dict[str,list[str]]`        | 证据路由节点 | 章节准备节点               |
| `section_evidence_records` | `list[list[EvidenceRecord]]` | 章节准备节点 | 章节摘要循环节点           |

> 架构红线写进教案：
>
> 1. 底层召回私有容器`SearchResult`、`SearchHit`**生命周期截止在`retrieval_service`工具内部；绝对不能写入任何 Graph State；**
> 2. 图 state 证据唯一标准载体：SearchResult -> `EvidenceRecord` < - SearchHit；
> 3. 尽量传递 doc_id 字符串，完整证据只在`records_by_id`字典存唯一副本；不要到处拷贝完整`EvidenceRecord`对象；证据量大的时候，state 会急剧膨胀，序列化、重入恢复性能灾难。

**初始 initial_state 最小集合**

> `insight_agent`入口，**只构造最小 initial_state；其余所有 state 业务字段全部由各个节点逐步增量产出；不需要一开始就把整个大 state 全部填满**。

```python
# initial_state，graph启动的初始状态，只有3个必填字段；剩下全部是NotRequired，后续节点逐步产出
initial_state = {
    "task_id": task_id_str,
    "query": user_input_query,
    "role": RoleKey.INSIGHT
}
```

### 2.6 固定章节配置模型 `section_definitions.py`

位置: `engines/contracts/section_definitions.py`

> 业务约束：整套报告一共固定 5 个章节：
>
> `background_overview`事件背景概览、`heat_and_spread`舆情热度与传播、`sentiment_and_opinion`公众情感与观点、`platform_and_group_diff`平台与群体差异、`deep_causes_and_impact`深层原因与影响。

**核心 5 点业务作用**

1. 硬编码定义整套舆情报告的全部章节，**不交给 LLM 自由生成章节**，保证报告输出结构可控；报告永远固定 5 大章节，不会出现 AI 乱新增、乱删减章节。
2. 同一套章节，同时提供 `insight私域`、`media公域`两套不同的写作指导；相同章节 key，两套 Agent 拿到不一样 prompt 约束。
3. 保存私域证据路由关键词，用于把证据自动分配到对应章节；证据检索完成后，根据关键词命中，把证据投递到对应章节上下文。
4. 提供工具函数：查询章节、按角色获取章节配置、提取路由关键词。

**源码完整**

```python
"""
固定报告章节配置与检索路由规则。
核心作用：
1. 硬编码定义整套舆情报告的全部章节，不交给LLM自由生成章节，保证报告输出结构可控；
2. 同一套章节，同时提供 insight私域、media公域两套不同的写作指导；
3. 保存私域证据路由关键词，用于把证据自动分配到对应章节；
4. 提供工具函数：查询章节、按角色获取章节配置、提取路由关键词。
"""
from dataclasses import dataclass
from engines.contracts.agent_roles import RoleKey


@dataclass(slots=True)
class SectionDefinition:
    """
    单份章节定义【静态配置对象，程序启动就固定，任务运行全程不变】
    key: 章节唯一标识，程序内部使用，和state当中section_key一一对应
    title: 报告最终展示的中文标题，输出markdown/html报告对外展示
    insight_section_guidance: insight私域Agent的章节写作提示要求，给LLM做输出约束
    media_section_guidance: media公域Agent的章节写作提示要求
    insight_routing_keywords: 私域证据路由关键词，命中关键词的证据会倾向分配给该章节
    """
    key: str
    title: str
    insight_section_guidance: str
    media_section_guidance: str
    insight_routing_keywords: tuple[str, ...] = ()

    def section_guidance_for(self, role: RoleKey) -> str:
        """
        根据传入Agent角色，返回对应版本的章节写作指导
        :param role: 角色枚举 insight / media
        :return: 该角色使用的章节guidance文本，送入LLM Prompt
        """
        if role == "insight":
            return self.insight_section_guidance
        if role == "media":
            return self.media_section_guidance
        raise ValueError(f"角色不支持章节写作指导: {role}")


# 全局字典：存放全部5个固定章节配置，程序加载模块时初始化
SECTION_DEFINITIONS: dict[str, SectionDefinition] = {
    "background_overview": SectionDefinition(
        key="background_overview",
        title="事件背景与概览",
        insight_section_guidance=(
            "基于当前可见的微博、抖音帖子和评论样本梳理事件主线、讨论范围和"
            "关键时间点；仅概括材料中明确陈述的信息，不将用户表达视为已核实事实。"
        ),
        media_section_guidance=(
            "基于公开网页梳理事件主线、关键时间点、主要信源和事实框架，"
            "区分信源直接陈述、媒体转述与尚未核实的信息。"
        ),
        insight_routing_keywords=(
            "通报",
            "公告",
            "声明",
            "官方回应",
            "事发",
            "经过",
            "时间线",
            "调查",
            "进展",
            "结果",
            "现场",
        ),
    ),
    "heat_and_spread": SectionDefinition(
        key="heat_and_spread",
        title="舆情热度与传播",
        insight_section_guidance=(
            "结合热度分与点赞、评论、转发等互动数据，分析微博和抖音样本中的"
            "高热内容与传播特征；不同平台指标口径不一致时避免直接比较绝对数值。"
        ),
        media_section_guidance=(
            "梳理公开报道中可识别的传播时间线、扩散节点和平台热度描述；"
            "缺少量化数据时不推断实际传播规模。"
        ),
        insight_routing_keywords=(
            "热搜",
            "热度",
            "话题榜",
            "传播",
            "阅读量",
            "播放量",
            "转发量",
            "讨论量",
            "发酵",
            "刷屏",
            "扩散",
            "引爆",
            "冲上热搜",
        ),
    ),
    "sentiment_and_opinion": SectionDefinition(
        key="sentiment_and_opinion",
        title="公众情感与观点",
        insight_section_guidance=(
            "提炼微博、抖音帖子及评论样本中的主要情绪、观点类型和典型表达，"
            "归纳重复出现或相互冲突的观点，不将当前样本视为总体民意。"
        ),
        media_section_guidance=(
            "分析公开报道的叙事倾向及其引用的公众反馈，"
            "区分媒体表述、受访者观点和用户意见。"
        ),
        insight_routing_keywords=(
            "支持",
            "反对",
            "赞同",
            "质疑",
            "吐槽",
            "愤怒",
            "担心",
            "理解",
            "争议",
            "不满",
            "失望",
            "焦虑",
            "同情",
            "谴责",
            "抵制",
            "期待",
            "嘲讽",
        ),
    ),
    "platform_and_group_diff": SectionDefinition(
        key="platform_and_group_diff",
        title="平台与群体差异",
        insight_section_guidance=(
            "比较微博帖子及评论、抖音作品文案及评论的讨论重点和表达差异；"
            "任一平台样本不足时明确说明，不推断缺乏证据支持的用户画像。"
        ),
        media_section_guidance=(
            "比较不同媒体网站和信源类型的选题重点、叙事角度与表达差异，"
            "说明比较范围和证据限制。"
        ),
        insight_routing_keywords=(
            "微博",
            "抖音",
            "不同平台",
            "群体差异",
            "专家",
            "大V",
            "粉丝",
            "消费者",
            "家长",
            "学生",
            "年轻人",
            "从业者",
            "当地居民",
        ),
    ),
    "deep_causes_and_impact": SectionDefinition(
        key="deep_causes_and_impact",
        title="深层原因与影响",
        insight_section_guidance=(
            "基于微博、抖音可见样本分析争议成因、潜在影响和后续舆情风险，"
            "区分用户归因、材料陈述与分析性推断。"
        ),
        media_section_guidance=(
            "基于公开报道分析社会背景、争议成因、潜在影响和传播风险，"
            "区分信源结论与媒体分析，避免将相关性表述为因果关系。"
        ),
        insight_routing_keywords=(
            "原因",
            "根源",
            "机制",
            "制度",
            "结构性",
            "利益",
            "治理",
            "风险",
            "危机",
            "信任",
            "后果",
            "隐患",
            "公信力",
            "连锁反应",
            "长期影响",
            "监管",
            "问责",
        ),
    ),
}


def find_section_definition(key: str) -> SectionDefinition | None:
    """
    根据章节key查找章节配置对象
    :param key: 章节内部key，例如 background_overview
    :return: 找到返回SectionDefinition，找不到返回None
    """
    return SECTION_DEFINITIONS.get(key)


def get_section_definitions_for_role(role: RoleKey) -> list[dict[str, str]]:
    """
    根据Agent角色，获取该角色全部章节配置列表
    返回简化字典，包含章节key、展示标题、对应角色的写作指导，供给LLM提示词使用
    """
    return [
        {
            "section_key": section.key,
            "title": section.title,
            "section_guidance": section.section_guidance_for(role),
        }
        for section in SECTION_DEFINITIONS.values()
    ]


def get_insight_routing_rules() -> dict[str, tuple[str, ...]]:
    """
    提取私域Agent证据路由规则
    key：章节key；value：该章节匹配的关键词元组
    给证据路由节点使用，用来把证据分配到对应章节
    """
    return {
        section.key: section.insight_routing_keywords
        for section in SECTION_DEFINITIONS.values()
    }
```

**三个工具函数业务场景**

| 函数                                     | 调用位置                         | 业务作用                                                     |
| :--------------------------------------- | :------------------------------- | :----------------------------------------------------------- |
| `find_section_definition(key)`           | 各个节点通用，摘要节点、准备节点 | 通过 section_key 拿到静态配置；拿标题、拿写作 guidance       |
| `get_section_definitions_for_role(role)` | graph 初始化、prompt 渲染        | 输出给 LLM 的提示词，告诉 AI 当前角色一共有哪些章节，每个章节写什么要求 |
| `get_insight_routing_rules()`            | 证据路由分配节点 Step3           | 返回全部章节的关键词映射，执行证据文本关键词匹配，把证据归类到对应章节 |

## 3.  私域 Agent 双通道检索辅助实现

> 文件路径：`engines/insight_agent/tools/retrieval_service.py`
>
> 前置依赖：04 仓储层（MySQL 仓储`db_repository`、Milvus 向量仓储`vector_repository`）、`search_results.py`检索结果模型、全局证据契约`evidence.py`。

### 3.1 模块定位与整体架构

#### 3.1.1 职责边界

`InsightRetrievalService`（双通道检索编排服务）**处于底层检索仓储与 LangGraph 图节点中间层，不属于 Graph 业务节点**。

- 做什么：
  1. 对用户原始 query 做 jieba TF‑IDF 关键词提取，扩充 MySQL 检索词，扩大召回；
  2. **并发并行执行 MySQL 关键词检索 + Milvus 稠密 / 稀疏混合向量检索**；
  3. Milvus 增加时间标量过滤，限定最近 N 天舆情数据；
  4. 底层仓储返回的`EvidenceDocument`，统一包装为`EvidenceRecord`，填充`RetrievalMeta`召回元数据（命中查询词、通道分数）；
  5. 向量检索原始相似度得分做**组内 Min‑Max 简化归一化**，把向量通道分数缩放到`[0,1]`，和 MySQL 通道分数统一尺度，供后续`evidence_reranking_node`重排打分使用；
  6. 内部临时对象`SearchResult`、`list[SearchHit]`在处理完成之后全部释放，**对外只输出`list[EvidenceRecord]`，底层容器绝不泄露到 Graph 层**。
- 不做什么：
  1. 不做 doc_id 全局去重！**两路结果去重交给上层 04 的`hybrid_recall`模块处理**；本服务只管两路分别召回、包装对象；
  2. 不做证据重排、过滤；重排属于 Graph 节点`evidence_reranking_node`职责；
  3. 完全不感知 LangGraph State，无任何 graph 包依赖；可以脱离整个 Agent 图，单独单元测试检索链路；
  4. 不做 Milvus 全量数据同步；同步是独立离线脚本，本服务只负责**在线业务检索**。

#### 3.1.2 整体数据流

![image-20260908220058064](assets/image-20260908220058064.png)

### 3.2 全局契约(实体类)回顾 

位置: `engines/contacts/evidence.py`

```python
from dataclasses import dataclass, field
from datetime import datetime
from typing import dict, List


@dataclass(slots=True)
class Engagement:
    """互动指标"""
    like: float = 0.0
    comment: float = 0.0
    share: float = 0.0
    view: float = 0.0


@dataclass(slots=True)
class EvidenceDocument:
    """【不变证据本体】帖子/评论原始素材，MySQL/Milvus统一归一化文档模型
    全链路只读，任何Graph节点禁止修改内部字段
    """
    platform: str
    source_table: str
    mysql_primary_key: int
    content: str
    published_at: datetime
    engagement: Engagement = field(default_factory=Engagement)
    hotness_score: float = 0.0

    @property
    def doc_id(self) -> str:
        """全局唯一复合主键：platform:source_table:mysql_primary_key"""
        return f"{self.platform}:{self.source_table}:{self.mysql_primary_key}"


@dataclass(slots=True)
class RetrievalMeta:
    """【可变召回元数据】单次检索附属信息，不属于帖子本体
    注意：channel_scores 保存【原始通道分数】，后续rerank分数独立存在state.rerank_scores，禁止覆盖此字段
    """
    matched_queries: list[str] = field(default_factory=list)
    channel_scores: dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class EvidenceRecord:
    """Graph全链路唯一证据载体 = 不变本体 + 可变召回元数据"""
    document: EvidenceDocument
    retrieval: RetrievalMeta = field(default_factory=RetrievalMeta)

    @property
    def id(self) -> str:
        return self.document.doc_id
```

### 3.3 关键技术：jieba TF‑IDF 关键词扩充 MySQL 检索词

> 依赖：`pip install jieba` / `uv add jieba`

#### 3.3.1 为什么做关键词扩充(切割)?

MySQL 使用**文本模糊匹配**。

 

- 直接传入完整用户长 query 做模糊搜索：精准，但召回量极低；大量帖子不会完整包含用户整句；
- 策略：**保留原始完整 query 作为一条检索；再使用 jieba.analyse.extract_tags (TF‑IDF) 提取 query 中权重最高的 N 个核心关键词，追加多轮 MySQL 并行检索**；扩大召回样本；**后续交给 rerank 做质量过滤，牺牲一点精度换取召回完备性**。

边界约束：

1. **jieba 提取的关键词，只用于 MySQL 关键词检索**；
2. Milvus 向量检索**永远使用完整原始 query，不使用切分关键词**；向量模型 BGE‑M3 擅长完整语义理解，切分会破坏语义。

#### 3.3.2 `_build_db_search_terms(query)` 工具函数

位置: `engines/insight_agent/tools/retrieval_service.py`

```python
import jieba.analyse


def _build_db_search_terms(query: str) -> list[str]:
    """
    构建MySQL多轮检索词列表
    算法：jieba.analyse.extract_tags TF‑IDF，提取query内高权重核心词
    规则：
        1. 第一条：完整原始query，保证精准召回；
        2. 提取topK=2个关键词；过滤长度2‑4个字符；去重；追加到检索列表；
    返回示例：
        query="某地校园安全事件引发网友热议"
        return ["某地校园安全事件引发网友热议", "校园安全", "热议"]
    """
    search_terms = [query]
    # TF‑IDF提取top2高权重词
    tags = jieba.analyse.extract_tags(query, topK=2)
    for term in tags:
        # 过滤过短、过长词；避免单字噪声，避免超长无意义短语
        if 2 <= len(term) <= 4 and term not in search_terms:
            search_terms.append(term)
    return search_terms
```

### 3.4 关键技术：向量检索得分【组内 Min‑Max 归一化算法】

#### 3.4.1 业务背景

Milvus 混合检索（dense+BGE‑M3 sparse + RRF rank 融合）返回的原始`retrieval_score`**分数尺度每一次查询都不固定**：

> 查询 A，最高分 0.91；查询 B 最高分 0.73；
>
> 如果直接使用原始分数参与后续 rerank 加权，两次查询分数分布不一致，无法和 MySQL 通道分数做统一融合。

MySQL 关键词通道：本项目统一**固定分数 = 1.0**；只要 MySQL 模糊匹配命中，该条证据 DB 通道分数赋值`1.0`。

 需要把向量通道**单次查询返回的全部 hit 做组内归一化，压缩到`[0,1]`区间；本组最高分固定为 1.0，其余按比例缩放**。

> 重点：**组内归一化！仅针对本次 query 返回的向量结果做缩放；不同 query 之间归一化后的分数不能跨查询对比，只能用于同一次任务内部 rerank 加权**。

#### 3.4.2 公式（简化 Min‑Max算法，本组最小值视为 0 基线）

<img src="assets/image-20260901183811288.png" alt="image-20260901183811288" style="zoom:50%;" />



- \(max\_score\)：**本次向量检索返回全部 hit 的原始最高分**；
- 边界：向量返回空列表 /max_score=0，全部归一化分数 = 0；避免除零异常。

示例：

​	向量原始分数列表：`[0.8,0.6,0.4]`

​	max_score = 0.8

​	归一化结果：`1.0，0.75，0.5`

#### 3.4.3 代码片段

```python
# vector_hits: list[SearchHit] 向量仓储返回原始命中结果
if not vector_hits:
    return []

# 提取本组全部原始向量得分
raw_scores = [hit.retrieval_score for hit in vector_hits]
max_retrieval_score = max(raw_scores, default=0.0)

normalized_records: list[EvidenceRecord] = []
for hit in vector_hits:
    if max_retrieval_score > 0.0:
        channel_score = hit.retrieval_score / max_retrieval_score
    else:
        channel_score = 0.0

    rec = map_document_to_evidence(
        document=hit.retrieval_document,
        retrieval_channel="semantic_recall",
        matched_query=query,
        channel_score=channel_score
    )
    normalized_records.append(rec)
```

#### 3.4.4 MySQL 通道分数约定

MySQL 关键词检索，只要检索词命中，**该条证据 DB 通道分数统一固定 = 1.0**。

> MySQL 多关键词多轮检索：只要命中任意一个检索词，DB 通道 score=1.0；**MySQL 通道不再做内部细粒度打分，细粒度排序全部交给上层 rerank 节点综合多维度计算**。

### 3.5 关键工具函数：`map_document_to_evidence`

> 职责：把底层仓储返回的 **`EvidenceDocument`（不变本体）**，包装成 Graph 层标准`EvidenceRecord`；填充`RetrievalMeta`召回元数据：记录本次命中的查询词、对应通道分数。

位置: `engines/insight_agent/tools/retrieval_service.py`

```python
def map_document_to_evidence(
    document: EvidenceDocument,
    retrieval_channel: str,
    matched_query: str,
    channel_score: float,
) -> EvidenceRecord:
    """
    底层EvidenceDocument → Graph标准EvidenceRecord
    填充RetrievalMeta召回元数据：记录命中查询词、该通道分数
    :param document: 归一化文档本体（只读，不修改）
    :param retrieval_channel: 通道标识 "db_keyword" / "semantic_recall"
    :param matched_query: 触发这条证据命中的检索词（原始query / jieba关键词）
    :param channel_score: 当前通道得分；DB固定1.0；向量是组内归一化后的0‑1分数
    :return: EvidenceRecord，Graph标准证据对象
    """
    return EvidenceRecord(
        document=document,
        retrieval=RetrievalMeta(
            matched_queries=[matched_query],
            channel_scores={
                retrieval_channel: channel_score,
            },
        ),
    )
```

> 重要说明：
>
> 1. MySQL 多轮关键词检索：**如果同一条 doc 被多个关键词命中，会生成多条临时 EvidenceRecord（不同 matched_query）；这一步不合并；后续交给`hybrid_recall`做 doc_id 去重，合并`matched_queries`、合并`channel_scores`字典**；
> 2. **`RetrievalMeta.channel_scores`这里只写入当前单通道分数；DB 通道只写 db_keyword；向量通道只写 semantic_recall；两路的分数合并是 hybrid_recall 职责**；
> 3. **document 本体全程只读，函数内部绝不修改 document 任何字段；本体与召回元数据严格解耦**。

### 3.6 Milvus 时间过滤条件构建 `_build_published_at_filter()`

位置: `engines/insight_agent/tools/retrieval_service.py`

业务诉求：舆情分析，只分析**最近 N 天的帖子评论**；久远历史数据不参与召回；配置驱动。

Milvus 存储的`published_at`字段是**int 时间戳**；过滤表达式：`published_at >= 1756022111`；

如果配置`INSIGHT_VECTOR_FILTER_DAYS <= 0`，关闭时间过滤，返回`None`，向量检索不追加过滤条件。

```python
from datetime import datetime, timedelta
from engines.contracts.settings import get_settings


def _build_published_at_filter() -> str | None:
    """
    构建Milvus标量时间过滤表达式：只检索最近N天的舆情数据
    读取配置项 INSIGHT_VECTOR_FILTER_DAYS
    返回：
        str：过滤表达式字符串，传给vector_call
        None：配置关闭时间过滤，不追加过滤
    """
    filter_days = get_settings().INSIGHT_VECTOR_FILTER_DAYS
    if filter_days <= 0:
        return None
    start_dt = datetime.now() - timedelta(days=filter_days)
    start_ts = int(start_dt.timestamp())
    return f"published_at >= {start_ts}"
```

> 注意：Milvus 的 filter 表达式字段名必须和 collection schema 字段完全一致；字段类型是 int 时间戳，不要传入 datetime 对象。

### 3.7 完整 `InsightRetrievalService` 实现代码

完整文件：`engines/insight_agent/tools/retrieval_service.py`

注意：

1. MySQL 多检索词**并发异步执行**；
2. Milvus pymilvus SDK 是同步阻塞 IO；使用`asyncio.to_thread`丢到线程池，不阻塞 async 事件循环；
3. 向量开关：配置`INSIGHT_VECTOR_ENABLED=False`时，向量分支直接返回空列表，降级只跑 MySQL 关键词检索；
4. 本服务输出：`list[EvidenceRecord]`，**两路分开召回的原始集合，尚未做 doc_id 全局去重；上层必须调用`hybrid_recall`完成去重、合并 meta**。

基础结构:

```python
"""
Insight 双通道检索编排服务：MySQL关键词召回 + Milvus BGE‑M3混合语义召回
文件路径：engines/insight_agent/tools/retrieval_service.py

## 整体业务职责
1. 使用jieba TF‑IDF提取query核心关键词，扩充MySQL多组检索词，扩大召回样本；
    约束：jieba提取的关键词【仅用于MySQL模糊检索】；Milvus向量检索永远使用完整原始query，不做切分，保护BGE‑M3语义编码效果。
2. async并发执行MySQL多关键词检索，提升多路关键词查询效率；
3. Milvus稠密dense + 稀疏sparse混合向量检索；支持配置化最近N天时间过滤，只召回近期舆情；
4. pymilvus为同步阻塞SDK；使用asyncio.to_thread丢入线程池执行，避免阻塞整个async事件循环；
5. 向量检索原始相似度得分做【组内Min‑Max简化归一化】，缩放到 [0,1] 区间；对齐MySQL通道分数尺度，给后续rerank节点做加权融合；
6. 将底层仓储返回的EvidenceDocument（不变本体），统一包装为Graph标准EvidenceRecord；填充RetrievalMeta召回元数据；
7. SearchResult / SearchHit 属于【仓储层私有临时对象】，仅本服务局部作用域使用；处理完成后释放，绝不对外暴露，绝不流入Graph、绝不存入LangGraph State；

## 通道标识说明
- DB关键词通道：`db_call`
- Milvus语义向量通道：`semantic_recall`

## 第三方依赖
    pip install jieba / uv add jieba
"""
import asyncio
from datetime import datetime, timedelta

import jieba.analyse

from engines.contracts.evidence import EvidenceRecord, EvidenceDocument, RetrievalMeta
from engines.contracts.settings import get_settings
from engines.insight_agent.repositories.db_repository import DatabaseSearchRepository
from engines.insight_agent.repositories.vector_repository import VectorSearchRepository
from engines.insight_agent.tools.search_results import SearchResult, SearchHit


class InsightRetrievalService:
    """
    私域双通道检索编排服务
    > 定位：工具适配层，不属于LangGraph业务节点；被evidence_retrieval_node节点调用
    > 特性：完全不依赖LangGraph包；可以脱离整个Agent图，直接对本服务做单元测试，只传入query即可拿到证据列表
    > 降级能力：配置INSIGHT_VECTOR_ENABLED=False，向量库关闭；自动降级为仅MySQL关键词检索，保证服务可用性。
    """

    def __init__(self):
        # 初始化数据库检索仓库
        self._db_repository = DatabaseSearchRepository()
        # 向量仓库：根据配置开关决定是否实例化，关闭则为None
        self._vector_repository = (
            VectorSearchRepository() if get_settings().INSIGHT_VECTOR_ENABLED else None
        )

    async def retrieve_evidence(self, query: str) -> list[EvidenceRecord]:
        """
        对外统一检索入口
        并行执行DB关键词检索、向量语义检索，合并两个通道原始召回结果返回
        返回结果尚未doc_id全局去重，上层必须调用hybrid_recall做合并
        :param query: 用户原始舆情研究查询语句
        :return: 合并后的证据记录列表 EvidenceRecord（未去重）
        """
        pass

    async def _retrieve_db_evidence(self, query: str) -> list[EvidenceRecord]:
        """
        MySQL关键词检索分支
        业务流程：
          1. 使用jieba TF‑IDF提取关键词，生成多组检索词（原始query + top2关键词），扩大召回；
          2. 并行对每个检索词执行数据库db_call查询；
          3. 将数据库返回SearchResult里面的原始EvidenceDocument逐条封装为EvidenceRecord；
          4. DB通道统一固定channel_score=1.0；不做仓储层细粒度打分，打分全部后置到rerank节点。

        重要：同一个doc会被多个检索词命中，本函数会输出多条doc_id完全一致记录；不去重，留给上层hybrid_recall合并元数据。
        :param query: 用户原始查询
        :return: DB通道召回的EvidenceRecord列表（允许doc_id重复）
        """
        pass

    async def _retrieve_vector_evidence(self, query: str) -> list[EvidenceRecord]:
        """
        Milvus向量语义检索分支
        业务流程：
         1. 如果向量功能关闭直接返回空列表；
         2. vector_call底层pymilvus是同步阻塞IO，使用asyncio.to_thread丢线程池执行，不破坏asyncio事件循环；
         3. 向量原始得分做【组内Min‑Max简化归一化】，缩放到[0,1]区间；
            组内归一化：仅针对**本次query返回的全部向量hit做缩放；归一化分数只能同一次任务内部rerank使用，不能跨不同query互相比较分数**
        :param query: 用户原始查询；向量检索永远使用完整原始query，不使用jieba切分关键词
        :return: 向量通道召回的EvidenceRecord列表
        """
        pass


def _build_db_search_terms(query: str) -> list[str]:
    """
    构建数据库关键词检索词列表
    jieba.analyse.extract_tags：基于TF‑IDF算法提取query的核心关键词

    逻辑：
    1. 原始query作为第一个检索词，保证完整语义的精准召回；
    2. jieba提取top2关键词，过滤长度2‑4字，去重追加到检索词列表；

    目的：扩大MySQL数据库召回范围，避免单纯整句搜索召回过少，漏掉相关讨论；
    注意：**生成的扩充检索词，仅仅供给MySQL使用；Milvus向量检索不使用切分关键词，BGE‑M3需要完整原始query做语义编码。**
    """
    pass


def _build_published_at_filter() -> str | None:
    """
    构建Milvus向量检索时间过滤条件
    读取配置：INSIGHT_VECTOR_FILTER_DAYS，只检索最近N天舆情数据；久远历史数据过滤，降低无关噪声。
    配置为<=0则不做时间过滤，返回None，向量检索全库检索。

    Milvus存储published_at是int时间戳，过滤表达式语法：`published_at >= 1756123456`；不能传入datetime对象。
    """
    filter_days = get_settings().INSIGHT_VECTOR_FILTER_DAYS
    if filter_days <= 0:
        return None
    start_timestamp = int(
        (
            datetime.now()
            - timedelta(days=filter_days)
        ).timestamp()
    )
    return f"published_at >= {start_timestamp}"


def map_document_to_evidence(
    document: EvidenceDocument,
    retrieval_channel: str,
    matched_query: str,
    channel_score: float,
) -> EvidenceRecord:
    """
    统一转换函数：把底层返回的EvidenceDocument（不变文档本体），包装成Graph标准EvidenceRecord
    填充召回元数据RetrievalMeta：本次命中的查询词、当前单通道召回得分。

    ## 重点设计说明（matched_queries: list[str]而不是str）
    > 当前是**单次检索命中**，所以传入一个matched_query，存入列表后列表内仅有1个元素。
    > 为什么不用字符串str？
    > 同一个doc_id，会被多个检索词、多个通道分别命中；本服务会产生多条EvidenceRecord；
    > 后续hybrid_recall(_dedupe_and_merge)做doc_id去重合并时，需要把多条记录里面所有命中检索词全部收集、去重，存入合并后的EvidenceRecord.matched_queries。
    > 如果字段是简单字符串str，合并阶段会丢失多检索词命中溯源信息，无法评估、debug召回链路。

    约束：
        1. document本体只读，本函数绝不修改document任何字段；本体与召回元数据严格解耦。
        2. 本函数**只填充单通道的channel_scores字典**；如果doc同时被DB+向量命中，会生成两条记录；多通道分数合并交给上层hybrid_recall。
        3. channel_score保存【底层原始召回分数】；rerank节点产出的业务重排分，独立存state.rerank_scores；禁止把rerank分数覆盖写进RetrievalMeta.channel_scores，保护原始召回信号。
    """
    return EvidenceRecord(
        document=document,
        retrieval=RetrievalMeta(
            matched_queries=[matched_query],
            channel_scores={
                retrieval_channel: channel_score,
            },
        ),
    )


# ===================== 真实环境测试函数（连接真实DB + Milvus） =====================
async def demo_test_real_retrieval_service():
    """
    真实环境集成测试：
    前置依赖：数据库、Milvus服务正常连通，配置文件加载正确；离线同步脚本已经把数据写入Milvus集合。
    运行后打印DB召回条数、向量召回条数、每条记录的元数据、归一化分数，方便人工验证双通道召回行为。

    测试脚本区分通道使用硬编码字符串 db_call / semantic_recall；后续如果修改通道名称常量，需要同步修改本测试代码。
    """
    service = InsightRetrievalService()

    # 修改这里为你的测试query
    test_query = "校园安全事件"

    print(f"===== 真实检索测试，查询语句：{test_query} =====")
    print(f"向量检索开关：{get_settings().INSIGHT_VECTOR_ENABLED}")

    try:
        all_records = await service.retrieve_evidence(test_query)

        # 拆分DB和向量结果，方便看各自召回
        db_recs = [r for r in all_records if "db_call" in r.retrieval.channel_scores]
        vec_recs = [r for r in all_records if "semantic_recall" in r.retrieval.channel_scores]

        print(f"\n✅ 总召回记录：{len(all_records)}")
        print(f"✅ DB关键词通道召回：{len(db_recs)} 条")
        print(f"✅ 向量语义通道召回：{len(vec_recs)} 条")

        print("\n----- DB通道结果 -----")
        for idx, rec in enumerate(db_recs):
            print(f"\n【DB-{idx+1}】")
            print(f"文档id: {rec.document.doc_id}")
            print(f"命中查询词: {rec.retrieval.matched_queries}")
            print(f"通道得分: {rec.retrieval.channel_scores}")
            print(f"文档片段: {rec.document.content[:100]}...")

        print("\n----- 向量通道结果 -----")
        for idx, rec in enumerate(vec_recs):
            print(f"\n【VEC-{idx+1}】")
            print(f"文档id: {rec.document.doc_id}")
            print(f"命中查询词: {rec.retrieval.matched_queries}")
            print(f"归一化得分: {rec.retrieval.channel_scores}")
            print(f"文档片段: {rec.document.content[:100]}...")

    except Exception as e:
        print(f"\n❌ 检索发生异常：{repr(e)}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    # 运行真实环境集成测试
    asyncio.run(demo_test_real_retrieval_service())
```

实现代码:

```python
"""
Insight 双通道检索编排服务：MySQL关键词召回 + Milvus BGE‑M3混合语义召回
文件路径：engines/insight_agent/tools/retrieval_service.py

## 整体业务职责
1. 使用jieba TF‑IDF提取query核心关键词，扩充MySQL多组检索词，扩大召回样本；
    约束：jieba提取的关键词【仅用于MySQL模糊检索】；Milvus向量检索永远使用完整原始query，不做切分，保护BGE‑M3语义编码效果。
2. async并发执行MySQL多关键词检索，提升多路关键词查询效率；
3. Milvus稠密dense + 稀疏sparse混合向量检索；支持配置化最近N天时间过滤，只召回近期舆情；
4. pymilvus为同步阻塞SDK；使用asyncio.to_thread丢入线程池执行，避免阻塞整个async事件循环；
5. 向量检索原始相似度得分做【组内Min‑Max简化归一化】，缩放到 [0,1] 区间；对齐MySQL通道分数尺度，给后续rerank节点做加权融合；
6. 将底层仓储返回的EvidenceDocument（不变本体），统一包装为Graph标准EvidenceRecord；填充RetrievalMeta召回元数据；
7. SearchResult / SearchHit 属于【仓储层私有临时对象】，仅本服务局部作用域使用；处理完成后释放，绝不对外暴露，绝不流入Graph、绝不存入LangGraph State；

## 通道标识说明
- DB关键词通道：`db_call`
- Milvus语义向量通道：`semantic_recall`

## 第三方依赖
    pip install jieba / uv add jieba
"""
import asyncio
from datetime import datetime, timedelta

import jieba.analyse

from engines.contracts.evidence import EvidenceRecord, EvidenceDocument, RetrievalMeta
from engines.contracts.settings import get_settings
from engines.insight_agent.repositories.db_repository import DatabaseSearchRepository
from engines.insight_agent.repositories.vector_repository import VectorSearchRepository
from engines.insight_agent.tools.search_results import SearchResult, SearchHit


class InsightRetrievalService:
    """
    私域双通道检索编排服务
    > 定位：工具适配层，不属于LangGraph业务节点；被evidence_retrieval_node节点调用
    > 特性：完全不依赖LangGraph包；可以脱离整个Agent图，直接对本服务做单元测试，只传入query即可拿到证据列表
    > 降级能力：配置INSIGHT_VECTOR_ENABLED=False，向量库关闭；自动降级为仅MySQL关键词检索，保证服务可用性。
    """

    def __init__(self):
        # 初始化数据库检索仓库
        self._db_repository = DatabaseSearchRepository()
        # 向量仓库：根据配置开关决定是否实例化，关闭则为None
        self._vector_repository = (
            VectorSearchRepository() if get_settings().INSIGHT_VECTOR_ENABLED else None
        )

    async def retrieve_evidence(self, query: str) -> list[EvidenceRecord]:
        """
        对外统一检索入口
        并行执行DB关键词检索、向量语义检索，合并两个通道原始召回结果返回
        返回结果尚未doc_id全局去重，上层必须调用hybrid_recall做合并
        :param query: 用户原始舆情研究查询语句
        :return: 合并后的证据记录列表 EvidenceRecord（未去重）
        """
        # 并行执行两条检索任务，gather保证返回顺序与传入任务顺序一致
        db_records, vector_records = await asyncio.gather(
            self._retrieve_db_evidence(query),
            self._retrieve_vector_evidence(query)
        )
        # 合并数据库通道结果 + 向量通道结果；此处不做任何doc_id合并/去重
        return [*db_records, *vector_records]

    async def _retrieve_db_evidence(self, query: str) -> list[EvidenceRecord]:
        """
        MySQL关键词检索分支
        业务流程：
          1. 使用jieba TF‑IDF提取关键词，生成多组检索词（原始query + top2关键词），扩大召回；
          2. 并行对每个检索词执行数据库db_call查询；
          3. 将数据库返回SearchResult里面的原始EvidenceDocument逐条封装为EvidenceRecord；
          4. DB通道统一固定channel_score=1.0；不做仓储层细粒度打分，打分全部后置到rerank节点。

        重要：同一个doc会被多个检索词命中，本函数会输出多条doc_id完全一致记录；不去重，留给上层hybrid_recall合并元数据。
        :param query: 用户原始查询
        :return: DB通道召回的EvidenceRecord列表（允许doc_id重复）
        """
        # 1. 生成多组检索词：原始query + jieba提取top2关键词
        search_terms: list[str] = _build_db_search_terms(query)

        # 2. 并行执行多轮数据库查询，gather返回顺序和search_terms一一对应
        db_results: list[SearchResult] = await asyncio.gather(
            *(
                self._db_repository.db_call(search_term, limit=20)
                for search_term in search_terms
            )
        )

        # 3. 遍历每一组查询结果，转换为EvidenceRecord
        evidence_list: list[EvidenceRecord] = []
        for db_result, search_term in zip(db_results, search_terms):
            for evidence_document in db_result.retrieval_results:
                evidence_list.append(
                    map_document_to_evidence(
                        document=evidence_document,
                        retrieval_channel=db_result.retrieval_channel,
                        matched_query=search_term,  # 记录【本次真正触发命中的检索词】，不是原始query，用于后续溯源评估
                        channel_score=1.0,  # DB关键词通道统一给固定分数1.0；细粒度打分后置rerank节点
                    )
                )
        return evidence_list

    async def _retrieve_vector_evidence(self, query: str) -> list[EvidenceRecord]:
        """
        Milvus向量语义检索分支
        业务流程：
         1. 如果向量功能关闭直接返回空列表；
         2. vector_call底层pymilvus是同步阻塞IO，使用asyncio.to_thread丢线程池执行，不破坏asyncio事件循环；
         3. 向量原始得分做【组内Min‑Max简化归一化】，缩放到[0,1]区间；
            组内归一化：仅针对**本次query返回的全部向量hit做缩放；归一化分数只能同一次任务内部rerank使用，不能跨不同query互相比较分数**
        :param query: 用户原始查询；向量检索永远使用完整原始query，不使用jieba切分关键词
        :return: 向量通道召回的EvidenceRecord列表
        """
        vector_repository = self._vector_repository
        if not vector_repository:
            # 配置关闭向量检索，直接返回空
            return []

        # 向量库同步SDK，放入线程池执行，不阻塞asyncio事件循环
        vector_hits: list[SearchHit] = await asyncio.to_thread(
            vector_repository.vector_call,
            query=query,
            limit=10,
            filter_expression=_build_published_at_filter(),
        )

        # 计算本组向量检索的最大分数，用于归一化；default=0.0，防止空列表max抛异常
        max_retrieval_score = max(
            (hit.retrieval_score for hit in vector_hits),
            default=0.0
        )

        evidence_list: list[EvidenceRecord] = []
        for hit in vector_hits:
            # 归一化：本组最高分=1.0；最大分数为0时，归一化分数直接置0，避免除零异常
            if max_retrieval_score > 0:
                normalized_score = hit.retrieval_score / max_retrieval_score
            else:
                normalized_score = 0.0

            evidence_record = map_document_to_evidence(
                document=hit.retrieval_document,
                retrieval_channel=hit.retrieval_channel,
                matched_query=query,  # 向量检索输入是完整原始query，记录原始query作为本次命中触发词
                channel_score=normalized_score,
            )
            evidence_list.append(evidence_record)

        return evidence_list


def _build_db_search_terms(query: str) -> list[str]:
    """
    构建数据库关键词检索词列表
    jieba.analyse.extract_tags：基于TF‑IDF算法提取query的核心关键词

    逻辑：
    1. 原始query作为第一个检索词，保证完整语义的精准召回；
    2. jieba提取top2关键词，过滤长度2‑4字，去重追加到检索词列表；

    目的：扩大MySQL数据库召回范围，避免单纯整句搜索召回过少，漏掉相关讨论；
    注意：**生成的扩充检索词，仅仅供给MySQL使用；Milvus向量检索不使用切分关键词，BGE‑M3需要完整原始query做语义编码。**
    """
    search_terms = [query]
    for extracted_term in jieba.analyse.extract_tags(query, 2):
        if (
            2 <= len(extracted_term) <= 4
            and extracted_term not in search_terms
        ):
            search_terms.append(extracted_term)
    return search_terms


def _build_published_at_filter() -> str | None:
    """
    构建Milvus向量检索时间过滤条件
    读取配置：INSIGHT_VECTOR_FILTER_DAYS，只检索最近N天舆情数据；久远历史数据过滤，降低无关噪声。
    配置为<=0则不做时间过滤，返回None，向量检索全库检索。

    Milvus存储published_at是int时间戳，过滤表达式语法：`published_at >= 1756123456`；不能传入datetime对象。
    """
    filter_days = get_settings().INSIGHT_VECTOR_FILTER_DAYS
    if filter_days <= 0:
        return None
    start_timestamp = int(
        (
            datetime.now()
            - timedelta(days=filter_days)
        ).timestamp()
    )
    return f"published_at >= {start_timestamp}"


def map_document_to_evidence(
    document: EvidenceDocument,
    retrieval_channel: str,
    matched_query: str,
    channel_score: float,
) -> EvidenceRecord:
    """
    统一转换函数：把底层返回的EvidenceDocument（不变文档本体），包装成Graph标准EvidenceRecord
    填充召回元数据RetrievalMeta：本次命中的查询词、当前单通道召回得分。

    ## ⚠️重点设计说明（matched_queries: list[str]而不是str）
    > 当前是**单次检索命中**，所以传入一个matched_query，存入列表后列表内仅有1个元素。
    > 为什么不用字符串str？
    > 同一个doc_id，会被多个检索词、多个通道分别命中；本服务会产生多条EvidenceRecord；
    > 后续hybrid_recall(_dedupe_and_merge)做doc_id去重合并时，需要把多条记录里面所有命中检索词全部收集、去重，存入合并后的EvidenceRecord.matched_queries。
    > 如果字段是简单字符串str，合并阶段会丢失多检索词命中溯源信息，无法评估、debug召回链路。

    约束：
        1. document本体只读，本函数绝不修改document任何字段；本体与召回元数据严格解耦。
        2. 本函数**只填充单通道的channel_scores字典**；如果doc同时被DB+向量命中，会生成两条记录；多通道分数合并交给上层hybrid_recall。
        3. channel_score保存【底层原始召回分数】；rerank节点产出的业务重排分，独立存state.rerank_scores；禁止把rerank分数覆盖写进RetrievalMeta.channel_scores，保护原始召回信号。
    """
    return EvidenceRecord(
        document=document,
        retrieval=RetrievalMeta(
            matched_queries=[matched_query],
            channel_scores={
                retrieval_channel: channel_score,
            },
        ),
    )


# ===================== 真实环境测试函数（连接真实DB + Milvus） =====================
async def test_real_retrieval_service():
    """
    真实环境集成测试：
    前置依赖：数据库、Milvus服务正常连通，配置文件加载正确；离线同步脚本已经把数据写入Milvus集合。
    运行后打印DB召回条数、向量召回条数、每条记录的元数据、归一化分数，方便人工验证双通道召回行为。

    ⚠️测试脚本区分通道使用硬编码字符串 db_call / semantic_recall；后续如果修改通道名称常量，需要同步修改本测试代码。
    """
    service = InsightRetrievalService()

    # 修改这里为你的测试query
    test_query = "校园安全事件"

    print(f"===== 真实检索测试，查询语句：{test_query} =====")
    print(f"向量检索开关：{get_settings().INSIGHT_VECTOR_ENABLED}")

    try:
        all_records = await service.retrieve_evidence(test_query)

        # 拆分DB和向量结果，方便看各自召回
        db_recs = [r for r in all_records if "db_call" in r.retrieval.channel_scores]
        vec_recs = [r for r in all_records if "semantic_recall" in r.retrieval.channel_scores]

        print(f"\n总召回记录：{len(all_records)}")
        print(f"DB关键词通道召回：{len(db_recs)} 条")
        print(f"向量语义通道召回：{len(vec_recs)} 条")

        print("\n----- DB通道结果 -----")
        for idx, rec in enumerate(db_recs):
            print(f"\n【DB-{idx+1}】")
            print(f"文档id: {rec.document.doc_id}")
            print(f"命中查询词: {rec.retrieval.matched_queries}")
            print(f"通道得分: {rec.retrieval.channel_scores}")
            print(f"文档片段: {rec.document.content[:100]}...")

        print("\n----- 向量通道结果 -----")
        for idx, rec in enumerate(vec_recs):
            print(f"\n【VEC-{idx+1}】")
            print(f"文档id: {rec.document.doc_id}")
            print(f"命中查询词: {rec.retrieval.matched_queries}")
            print(f"归一化得分: {rec.retrieval.channel_scores}")
            print(f"文档片段: {rec.document.content[:100]}...")

    except Exception as e:
        print(f"\n检索发生异常：{repr(e)}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    # 运行真实环境集成测试
    asyncio.run(test_real_retrieval_service())
```

## 4. 业务节点占位 + Graph 拓扑 + Agent 入口

本章目标：**架构先行，先把全部节点文件、类、入参输出字段、职责、LangGraph 拓扑、入口全部骨架搭建完成；业务`__call__`内部全部先`pass`，不实现细节**。

> 设计原则：
>
> 1. 单一职责：一个节点只做一个阶段的事；
> 2. 数据驱动：节点只依赖上游产出的 state 字段；
> 3. 公共逻辑抽公共包：`BaseSectionSummaryNode`、报告生成、报告落盘、循环路由函数，Insight/Media 两套 Agent 复用；
> 4. 循环使用`add_conditional_edges`条件边，`cursor`游标控制章节循环，具备断点恢复、细粒度进度上报、单章单元测试；
> 5. 入口层轻量化：入口只组装`ResearchRunContext`、构建 graph、调用通用执行器；**不手动拼装完整 state 字典，初始 state 交给公共`run_research_graph`统一生成**。

### 4.1 原始证据接入节点

文件路径：`engines/insight_agent/nodes/evidence_retrieval_node.py`

```python
"""
节点：原始证据接入节点
文件：engines/insight_agent/nodes/evidence_retrieval_node.py

## 节点职责
1. 读取state中的用户原始query；
2. 调用工具层 InsightRetrievalService 双通道检索（MySQL关键词 + Milvus混合向量）；
3. 获取**尚未doc_id全局去重**的原始EvidenceRecord列表；
4. 将原始召回列表写入state["retrieved_records"]；
> 本节点约定：**只做调用检索服务，不做去重、不做重排打分**；去重合并交给下游evidence_reranking_node。

## 输入 state字段
- query：用户原始舆情研究query

## 输出 state增量字段
- retrieved_records：list[EvidenceRecord]，双通道召回原始证据集合，尚未全局doc_id去重

## 上下游
上游：Graph入口 START
下游：evidence_reranking_node 证据去重重排节点
"""
from typing import Any, Dict

from engines.common.research_graph_runtime import ResearchNode
from engines.insight_agent.state import InsightState


class EvidenceRetrievalNode(ResearchNode):
    """调用私域双通道召回服务，获取未做全局去重的原始召回证据。"""

    async def __call__(
        self,
        state: InsightState,
    ) -> Dict[str, Any]:
        # 业务实现下一章补齐；当前仅占位
        pass
```

### 4.2 证据去重、合并元数据 + 重排打分节点

文件路径：`engines/insight_agent/nodes/evidence_reranking_node.py`

```python
"""
节点：证据去重合并与重排打分节点
文件：engines/insight_agent/nodes/evidence_reranking_node.py

## 节点职责
1. 读取上游retrieved_records（存在doc_id重复，多通道/多关键词命中产生多条记录）；
2. 调用hybrid_recall(_dedupe_and_merge)：按doc_id全局去重；合并同doc的matched_queries、合并多通道channel_scores；
3. 执行证据质量过滤：剔除过短、噪声、无效证据；
4. 综合：各通道原始召回分数、帖子热度、发布时效性，计算业务重排分数；
5. 产出：
    - records_by_id：dict[str,EvidenceRecord]，**全链路唯一权威证据副本字典，key=doc_id**；
    - rerank_scores：dict[str,float]，key=doc_id，value=本任务业务综合重排分；

> 重要约束：
> 1. 只修改/产出rerank_scores业务分；**绝对禁止改写EvidenceRecord内部RetrievalMeta.channel_scores原始召回分数，保留原始信号用于评估复现**；
> 2. records_by_id是后续全流程证据唯一权威来源；后续链路优先传递doc_id字符串，不拷贝完整EvidenceRecord，控制state体积。

## 输入 state字段
- retrieved_records：list[EvidenceRecord]，双通道原始召回，存在doc_id重复

## 输出 state增量字段
- records_by_id：dict[str, EvidenceRecord]；doc_id → 完整证据，全局唯一权威副本
- rerank_scores：dict[str, float]；doc_id → 业务综合重排分数

## 上下游
上游：evidence_retrieval_node
下游：section_evidence_routing_node 证据章节路由节点
"""
from typing import Any, Dict

from engines.common.research_graph_runtime import ResearchNode
from engines.insight_agent.state import InsightState


class EvidenceRerankingNode(ResearchNode):
    """合并重复召回证据、合并召回元数据，执行证据过滤，计算统一业务重排分。"""

    async def __call__(
        self,
        state: InsightState,
    ) -> Dict[str, Any]:
        # 业务实现下一章补齐；当前仅占位
        pass
```

### 4.3 证据章节路由节点

文件路径：`engines/insight_agent/nodes/section_evidence_routing_node.py`

```python
"""
节点：证据‑章节路由分配节点
文件：engines/insight_agent/nodes/section_evidence_routing_node.py

## 节点职责
1. 从运行时上下文或者初始化加载静态章节配置SECTION_DEFINITIONS，拿到私域各章节路由关键词；
2. 读取records_by_id证据权威字典、rerank_scores重排分数；
3. 遍历全部证据：依据证据正文、命中检索词、路由关键词匹配度、重排分数，把证据分配到一个/多个章节；
> 一条证据允许分配给多个章节（例如同时包含事件起因+群众情绪）；
4. 核心输出：section_record_ids；**字典value只存doc_id字符串列表，不拷贝完整EvidenceRecord，避免state数据膨胀**；
> 不做证据裁剪topN；topN截断放到下游section_preparation_node；路由阶段只建立映射关系。

## 输入 state字段
- records_by_id：dict[str,EvidenceRecord] 证据唯一权威副本
- rerank_scores：dict[str,float] 每条证据业务重排分数

## 输出 state增量字段
- section_record_ids：dict[str, list[str]]；key=section_key；value=归属该章节的doc_id字符串列表

## 构造阶段初始化动作【重要】
__init__构造阶段调用一次 get_insight_routing_rules()，把路由关键词加载到self.routing_rules；
禁止在__call__每轮业务执行反复读取全局配置，避免重复解析。

## 上下游
上游：evidence_reranking_node
下游：section_preparation_node 章节输入装配节点
"""
from typing import Any, Dict

from engines.common.research_graph_runtime import ResearchNode
from engines.insight_agent.state import InsightState


class SectionEvidenceRoutingNode(ResearchNode):
    """依据静态章节路由规则，把证据分配到对应报告章节；仅产出章节‑doc_id映射，不拷贝完整证据。"""

    async def __call__(
        self,
        state: InsightState,
    ) -> Dict[str, Any]:
        # 业务实现下一章补齐；当前仅占位
        pass
```

### 4.4 章节输入装配节点

文件路径：`engines/insight_agent/nodes/section_preparation_node.py`

```python
"""
节点：章节输入装配节点
文件：engines/insight_agent/nodes/section_preparation_node.py

## 节点职责
1. 读取静态全局SECTION_DEFINITIONS固定5章节配置；
2. 初始化state["sections"]章节骨架数组：**只拷贝section_key、title；body字段为NotRequired，此时key完全不存在；不复制guidance、路由关键词到state**；
> 运行时需要guidance，拿着section_key调用find_section_definition()查表静态配置；
3. 读取section_record_ids（章节‑doc_id字符串映射）；拿着doc_id去records_by_id权威字典查表，取出完整EvidenceRecord；
4. 对每一个章节的证据集合，基于rerank_scores做top‑N截断，控制单章LLM上下文规模，防止Prompt超限；
5. 组装二维数组 section_evidence_records: list[list[EvidenceRecord]]
   数组下标与sections数组下标**严格一一对齐**；后续cursor游标直接取下标，定位当前章节+对应证据子集；
6. 初始化循环游标 cursor = 0；含义：下一轮循环处理下标=0的第一章；
> cursor是流程控制字段，不是业务证据字段；cursor自增逻辑不在本节点；cursor +=1由循环体section_summary_node执行并写回state。

## 输入 state字段
- records_by_id：dict[str,EvidenceRecord] 证据权威副本
- rerank_scores：dict[str,float] 业务重排分数
- section_record_ids：dict[str,list[str]] 章节‑doc_id字符串映射

## 输出 state增量字段
- sections：list[SectionState]；5个章节骨架，仅有section_key、title；body尚未生成（NotRequired，key不存在）
- section_evidence_records：list[list[EvidenceRecord]]；二维数组；下标与sections、cursor三者严格对齐
- cursor：int；初始化等于0，循环游标

## 上下游
上游：section_evidence_routing_node
下游：条件边跳转到循环体 section_summary_node

"""
from typing import Any, Dict

from engines.common.research_graph_runtime import ResearchNode
from engines.insight_agent.state import InsightState


class SectionPreparationNode(ResearchNode):
    """初始化固定5章节骨架；查表组装每一章专属证据子集；初始化循环游标cursor=0。"""

    async def __call__(
        self,
        state: InsightState,
    ) -> Dict[str, Any]:
        # 业务实现下一章补齐；当前仅占位
        pass
```

### 4.5 单章摘要生成｜跨 Agent 公共基类 + 私域子类

业务背景：Insight 私域、Media 公域，**循环处理、读取 state、组装 prompt、调用 LLM、写回 body、cursor 推进、异常降级的流程 100% 一致**；只有 system_prompt、max_rendered_evidence、fallback 文案等配置不一样；

把通用执行逻辑抽公共基类`BaseSectionSummaryNode`（common 包）；Insight/Media 只做子类，**仅覆盖配置常量，完全不用重写__call__业务流程**。

公共基类文件：`engines/common/section_summary.py`

```python
"""
跨Agent公共：章节摘要生成基类
文件：engines/common/section_summary.py

> Insight私域、Media公域共用本套循环执行逻辑；子类仅覆盖prompt、最大证据条数、降级fallback文案等配置；
> __call__完整通用流程：
> 1. 读取cursor，定位当前待处理章节sections[cursor]、对应章节证据section_evidence_records[cursor]
> 2. 读取全局静态章节配置，拿到当前章节role专属写作guidance
> 3. 对当前章节证据做切片，最多取max_rendered_evidence条，防止Prompt过长
> 4. 内存临时构造EvidenceContext（Prompt渲染中间对象；仅本调用栈存活；**绝不存入state，用完销毁**）
> 5. system_prompt + user_prompt_template + 证据上下文，组装完整LLM请求
> 6. 调用LLM生成章节body正文；捕获LLM异常，使用fallback_body降级兜底
> 7. 高频大坑：**禁止原地修改state["sections"]！做浅拷贝副本，给副本中当前section新增body字段**
> 8. cursor = cursor + 1；
> 9. 调用context.progress_callback上报细粒度进度：例如「正在生成第 {cursor+1}/{总章节数} 章节」
> 10. 返回增量字典：更新后的完整sections数组 + 新cursor；

## 子类可覆盖配置（子类只改这些，不用碰执行流程）
- system_prompt：系统提示词
- user_prompt_template：用户侧prompt模板
- fallback_body：LLM调用失败时的降级兜底章节文案
- max_rendered_evidence：单章送入LLM最大证据条数，做截断，控prompt长度

## 输入 state（通用，Insight/Media都兼容）
- query：用户原始查询
- role：Agent角色枚举
- sections：list[SectionState]，章节骨架；部分章节可能已经生成body（断点恢复场景）
- section_evidence_records：list[list[EvidenceRecord]]；下标与sections、cursor对齐
- cursor：int；当前待处理章节下标

## 输出 state增量字段
- sections：list[SectionState]；浅拷贝后的新数组；当前cursor对应章节新增body字段
- cursor：int；自增之后的游标
"""
from typing import Any, Dict

from engines.common.research_graph_runtime import ResearchNode


class BaseSectionSummaryNode(ResearchNode):
    """Insight 与 Media 共享的章节摘要节点基类；子类仅覆写配置，复用全部__call__执行逻辑。"""
    # ========== 子类可覆写配置项 ==========
    system_prompt: str = ""
    user_prompt_template: str = ""
    fallback_body: str = "【本章内容生成失败：大模型调用异常，无法产出章节正文】"
    max_rendered_evidence: int = 8

    async def __call__(self, state: dict[str, Any]) -> Dict[str, Any]:
        # 完整通用业务流程，下一章补齐；当前占位pass
        pass
```

私域子类文件：`engines/insight_agent/nodes/section_summary_node.py`

```python
"""
私域：单章摘要生成节点（子类）
文件：engines/insight_agent/nodes/section_summary_node.py

> 只覆写父类配置：system_prompt、max_rendered_evidence；
> __call__执行逻辑100%继承公共BaseSectionSummaryNode，**不重写**；
> Media公域Agent同样只需要写一个子类，替换自己的prompt、max证据数即可。

## 输入 state字段（继承基类）
query、role、sections、section_evidence_records、cursor

## 输出 state增量字段（继承基类）
sections（更新body）、cursor（+1）
"""
from engines.common.section_summary import BaseSectionSummaryNode
from engines.prompts.insight import (
    INSIGHT_SECTION_SUMMARY_SYSTEM_PROMPT,
)


class SectionSummaryNode(BaseSectionSummaryNode):
    """基于私域证据生成章节正文；仅注入私域专属Prompt与参数，复用公共循环摘要流程。"""
    # 覆写父类配置；业务执行逻辑全部继承基类，无需重写__call__
    system_prompt = INSIGHT_SECTION_SUMMARY_SYSTEM_PROMPT
    max_rendered_evidence = 20
```

注意: 需要导入`engines/prompts` 提示词

### 4.6 报告汇总生成节点（Insight/Media 公共）

文件路径：`engines/common/agent_report_generation_node.py`

```python
"""
公共节点：报告汇总生成节点
文件：engines/common/agent_report_generation_node.py

> 完全通用；Insight、Media两套Agent共用；**不感知任何私域/公域证据特有字段**；
> 只读取跨Agent公共state字段：query、role、sections；
> 业务：
> 1. 按照**静态SECTION_DEFINITIONS固定顺序**拼接报告,不要直接遍历state["sections"]数组做拼接，防止state数组顺序被bug打乱；
> 2. 组装markdown报告头部：task_id、原始query、报告生成时间、数据来源说明；
> 3. 循环按配置顺序拼接每一章标题 + 已经生成完成的body正文；
> 4. 追加报告尾部风险免责说明（AI生成仅供参考，结论基于现有证据等）；
> 5. 产出完整markdown大文本，写入state["final_report"]；

## 输入 state字段
- query：用户原始查询
- role：Agent角色
- sections：list[SectionState]；**全部章节body字段都已经生成完毕**

## 输出 state增量字段
- final_report：str；完整markdown格式报告文本，内存字符串，尚未落盘

## 上下游
上游：章节循环全部结束，条件边all_done跳转进入本节点
下游：ReportPersistenceNode 报告落盘节点
"""
from typing import Any, Dict

from engines.common.research_graph_runtime import ResearchNode
from engines.contracts.research_graph_state import ResearchGraphState


class AgentReportGenerationNode(ResearchNode):
    """将已经生成完毕的各章节正文，按固定顺序整合输出完整markdown研究报告；Insight/Media共用。"""

    async def __call__(
        self,
        state: ResearchGraphState[Any],
    ) -> Dict[str, Any]:
        # 业务实现下一章补齐；当前仅占位pass
        pass
```

### 4.7 报告 & 证据快照落盘节点（Insight/Media 公共）

文件路径：`engines/common/report_persistence_node.py`

```python
"""
公共节点：报告与证据快照落盘持久化节点
文件：engines/common/report_persistence_node.py

> 完全通用；Insight、Media共用；**不修改任何报告业务内容，只负责IO持久化**；
> 数据源：
> 1. final_report：完整markdown报告文本，写入report.md；
> 2. retrieved_records：**Step1原始召回证据全集，写入evidence.json证据快照**；
>    > 快照使用原始全集，而不是重排/分章子集；目的：完整复现本次任务全部原始证据，人工核验报告结论、做评估回归测试。
> 3. 输出目录不从state读取！输出目录属于运行环境配置，从self.context.output_dir（ResearchRunContext）获取；state不存文件路径。

## 输入 state字段
- final_report：str，完整markdown报告文本
- retrieved_records：list[EvidenceRecord]，原始召回证据全集，用于输出evidence.json快照
- task_id：任务唯一标识，用于拼接子目录

## 输出 state增量字段
- 本节点**只做磁盘IO，不产出新业务state字段；返回空增量字典 {}**；
> 全部业务产物输出到磁盘文件：
> - {output_dir}/{task_id}/report.md
> - {output_dir}/{task_id}/evidence.json

## 上下游
上游：AgentReportGenerationNode
下游：Graph END，任务结束
"""
from typing import Any, Dict

from engines.common.research_graph_runtime import ResearchNode
from engines.contracts.research_graph_state import ResearchGraphState


class ReportPersistenceNode(ResearchNode):
    """将完整报告、原始证据快照写入磁盘；仅IO持久化，不修改报告业务内容；Insight/Media共用。"""

    async def __call__(
        self,
        state: ResearchGraphState[Any],
    ) -> Dict[str, Any]:
        # 业务实现下一章补齐；当前仅占位pass
        return {}
```

### 4.8 私域 Agent 完整 LangGraph 拓扑 graph.py

文件路径：`engines/insight_agent/graph.py`

架构先行原则：**节点业务逻辑还没有实现，但是整张图注册、节点实例化、边、条件循环边、映射全部先搭建完成**。

前置数据:

```python
"""
私域舆情Agent LangGraph图构建
文件：engines/insight_agent/graph.py

## 整体流程
START
    → retrieve_evidence          # 1 双通道原始证据召回
    → rerank_evidence            # 2 doc_id去重合并、证据过滤、业务重排打分
    → route_section_evidence     # 3 证据按规则路由分配到各个章节，产出章节‑doc_id映射
    → prepare_sections           # 4 初始化5章节骨架、组装分章证据子集、cursor=0
    → summarize_sections         # 5 循环体：生成cursor指向的单章正文；cursor +=1
        ↓（条件边route_after_section_summary）
        ├─ next_section → summarize_sections （还有章节未完成，继续循环）
        └─ all_done → generate_agent_report （全部章节完成，跳出循环）
    → generate_agent_report      # 6 按固定顺序拼接完整markdown报告
    → persist_agent_report       # 7 report.md + evidence.json落盘
    → END

## 架构自检清单（写代码前后逐条核对）
[ ] 所有节点文件全部存在，类定义齐全
[ ] 公共节点（报告生成、落盘）来自common包，不在insight_agent重复拷贝
[ ] state字段数据流闭环：每一个节点输入字段，确认是上游节点输出字段；不存在未定义字段
[ ] 依赖方向正确：节点依赖state，节点不互相直接import调用；全部通过state解耦
[ ] 循环存在出口：条件边存在all_done分支，不会死循环
[ ] 条件边不是普通边；章节循环使用add_conditional_edges
[ ] 节点实例化全部传入ctx；不使用lambda闭包捕获上下文，规避延迟绑定
[ ] SearchResult / SearchHit仓储私有对象，不流入Graph层；Graph只操作EvidenceRecord
[ ] 区分三类对象：ResearchRunContext（运行时，不进state）、InsightState（可序列化业务状态）、SectionDefinition（静态配置，不进state）
"""
from typing import Any

from langgraph.graph import END, START, StateGraph

from engines.common.agent_report_generation_node import AgentReportGenerationNode
from engines.common.report_persistence_node import ReportPersistenceNode
from engines.common.research_graph_runtime import (
    SECTION_SUMMARY_LOOP_MAPPING,
    ResearchRunContext,
    route_after_section_summary,
)
from engines.insight_agent.nodes.evidence_reranking_node import EvidenceRerankingNode
from engines.insight_agent.nodes.evidence_retrieval_node import EvidenceRetrievalNode
from engines.insight_agent.nodes.section_evidence_routing_node import (
    SectionEvidenceRoutingNode,
)
from engines.insight_agent.nodes.section_preparation_node import SectionPreparationNode
from engines.insight_agent.nodes.section_summary_node import SectionSummaryNode
from engines.insight_agent.state import InsightState


def build_graph(ctx: ResearchRunContext) -> Any:
    """
    构建并编译私域舆情智能体的 LangGraph 工作流。
    :param ctx: 单次任务运行时上下文（llm_client、task_id、role、output_dir、progress_callback），**不可序列化，不写入state**
    :return: CompiledGraph，编译完成可直接执行的图实例
    """
    # 1. 创建StateGraph，绑定私域Agent完整状态InsightState
    

    # 2. 实例化全部节点；所有节点构造传入同一个运行时上下文ctx；禁止lambda闭包捕获ctx
    

    # 3. 线性主流程边
    

    # 4. 进入章节循环：prepare_sections → summarize_sections循环体
    

    # 核心：章节摘要节点输出后，走【条件边】；公共路由函数route_after_section_summary判断cursor
    # 返回next_section 继续回到summarize_sections；返回all_done跳出循环进入报告生成
   

    # 5. 循环结束之后：报告汇总 → 持久化 → END
    

    # 6. 编译Graph；返回编译后的可执行对象，交给公共run_research_graph执行
   
    return compiled_graph
```

完整代码:

```python
"""
私域舆情Agent LangGraph图构建
文件：engines/insight_agent/graph.py

## 整体流程
START
    → retrieve_evidence          # 1 双通道原始证据召回
    → rerank_evidence            # 2 doc_id去重合并、证据过滤、业务重排打分
    → route_section_evidence     # 3 证据按规则路由分配到各个章节，产出章节‑doc_id映射
    → prepare_sections           # 4 初始化5章节骨架、组装分章证据子集、cursor=0
    → summarize_sections         # 5 循环体：生成cursor指向的单章正文；cursor +=1
        ↓（条件边route_after_section_summary）
        ├─ next_section → summarize_sections （还有章节未完成，继续循环）
        └─ all_done → generate_agent_report （全部章节完成，跳出循环）
    → generate_agent_report      # 6 按固定顺序拼接完整markdown报告
    → persist_agent_report       # 7 report.md + evidence.json落盘
    → END

## 架构自检清单（写代码前后逐条核对）
[ ] 所有节点文件全部存在，类定义齐全
[ ] 公共节点（报告生成、落盘）来自common包，不在insight_agent重复拷贝
[ ] state字段数据流闭环：每一个节点输入字段，确认是上游节点输出字段；不存在未定义字段
[ ] 依赖方向正确：节点依赖state，节点不互相直接import调用；全部通过state解耦
[ ] 循环存在出口：条件边存在all_done分支，不会死循环
[ ] 条件边不是普通边；章节循环使用add_conditional_edges
[ ] 节点实例化全部传入ctx；不使用lambda闭包捕获上下文，规避延迟绑定
[ ] SearchResult / SearchHit仓储私有对象，不流入Graph层；Graph只操作EvidenceRecord
[ ] 区分三类对象：ResearchRunContext（运行时，不进state）、InsightState（可序列化业务状态）、SectionDefinition（静态配置，不进state）
"""
from typing import Any

from langgraph.graph import END, START, StateGraph

from engines.common.agent_report_generation_node import AgentReportGenerationNode
from engines.common.report_persistence_node import ReportPersistenceNode
from engines.common.research_graph_runtime import (
    SECTION_SUMMARY_LOOP_MAPPING,
    ResearchRunContext,
    route_after_section_summary,
)
from engines.insight_agent.nodes.evidence_reranking_node import EvidenceRerankingNode
from engines.insight_agent.nodes.evidence_retrieval_node import EvidenceRetrievalNode
from engines.insight_agent.nodes.section_evidence_routing_node import (
    SectionEvidenceRoutingNode,
)
from engines.insight_agent.nodes.section_preparation_node import SectionPreparationNode
from engines.insight_agent.nodes.section_summary_node import SectionSummaryNode
from engines.insight_agent.state import InsightState


def build_graph(ctx: ResearchRunContext) -> Any:
    """
    构建并编译私域舆情智能体的 LangGraph 工作流。
    :param ctx: 单次任务运行时上下文（llm_client、task_id、role、output_dir、progress_callback），**不可序列化，不写入state**
    :return: CompiledGraph，编译完成可直接执行的图实例
    """
    # 1. 创建StateGraph，绑定私域Agent完整状态InsightState
    graph = StateGraph(InsightState)

    # 2. 实例化全部节点；所有节点构造传入同一个运行时上下文ctx；禁止lambda闭包捕获ctx
    graph.add_node("retrieve_evidence", EvidenceRetrievalNode(ctx))
    graph.add_node("rerank_evidence", EvidenceRerankingNode(ctx))
    graph.add_node("route_section_evidence", SectionEvidenceRoutingNode(ctx))
    graph.add_node("prepare_sections", SectionPreparationNode(ctx))
    graph.add_node("summarize_sections", SectionSummaryNode(ctx))
    graph.add_node("generate_agent_report", AgentReportGenerationNode(ctx))
    graph.add_node("persist_agent_report", ReportPersistenceNode(ctx))

    # 3. 线性主流程边
    graph.add_edge(START, "retrieve_evidence")
    graph.add_edge("retrieve_evidence", "rerank_evidence")
    graph.add_edge("rerank_evidence", "route_section_evidence")
    graph.add_edge("route_section_evidence", "prepare_sections")

    # 4. 进入章节循环：prepare_sections → summarize_sections循环体
    graph.add_edge("prepare_sections", "summarize_sections")

    # 核心：章节摘要节点输出后，走【条件边】；公共路由函数route_after_section_summary判断cursor
    # 返回next_section 继续回到summarize_sections；返回all_done跳出循环进入报告生成
    graph.add_conditional_edges(
        source="summarize_sections",
        path=route_after_section_summary,
        path_map=SECTION_SUMMARY_LOOP_MAPPING,
    )

    # 5. 循环结束之后：报告汇总 → 持久化 → END
    graph.add_edge("generate_agent_report", "persist_agent_report")
    graph.add_edge("persist_agent_report", END)

    # 6. 编译Graph；返回编译后的可执行对象，交给公共run_research_graph执行
    compiled_graph = graph.compile()
    return compiled_graph
```

### 4.9 私域 Agent 统一入口 agent.py

文件路径：`engines/insight_agent/agent.py`

> 设计原则：**入口层极度轻量化，只做三件事：组装本次任务 ResearchRunContext、调用 build_graph 构建编译图、调用公共通用执行器 run_research_graph；入口不手动拼装完整初始 state 字典！初始 state 交给公共`run_research_graph`统一创建**。
>
> 职责分离：
>
> - `insight_agent_handler`：对外 API / 脚本调用入口；接收外部传入 task_id、query、role、llm_client、输出目录、进度回调；
> - `ResearchRunContext`：把本次任务全部运行时依赖聚合在一起，统一注入 Graph 全部节点；
> - `build_graph(ctx)`：输入上下文，输出编译好的 LangGraph 实例；
> - `run_research_graph`（common 公共）：**统一负责创建初始 state 字典、调用 graph.invoke、处理快照、异常统一封装**；入口不要重复实现 state 初始化逻辑。

```python
"""
私域舆情Agent对外调用入口
文件：engines/insight_agent/agent.py

## 设计原则：入口层轻量化，业务逻辑全部下沉Graph节点；入口不实现任何业务逻辑
1. 接收外部调用方传入参数：task_id、用户query、role角色、llm客户端、输出根目录、进度回调callback；
2. 组装本次任务运行时上下文 ResearchRunContext（运行时对象，不序列化，不写入state）；
3. 调用build_graph(ctx)，构建编译完成的LangGraph图；
4. 调用公共通用执行器 run_research_graph，把ctx、编译后的graph、原始query传入；
> 初始state字典**不在本入口手动拼装**；初始state由公共run_research_graph统一构造；
> 初始state最小集合：
> {
>    "run_id": context.run_id,
>    "query": query,
>    "role": context.role,
> }
> 其余state字段（retrieved_records、records_by_id、sections、cursor、final_report等）全部由Graph各个节点逐步增量产出。

## 入参说明
- task_id：外部业务系统分配的任务唯一ID；用于目录命名、日志、快照命名
- query：用户原始舆情研究查询
- role：RoleKey枚举，这里固定为insight；本入口是私域Agent入口
- llm_client：全局统一大模型客户端实例；注入context，所有节点从context获取，节点不自己新建llm连接
- output_dir：任务输出根目录；每个task会在下面新建task_id子目录，存放report.md、evidence.json
- progress_callback：进度回调；Graph内部各节点通过context调用，向上推送进度字符串、百分比；可为None

## 返回
协程async函数；无返回值；全部输出产物写磁盘；异常会向上抛出，由上层调用方捕获处理。
"""
from engines.common.llm import LLMClient
from engines.common.research_graph_runtime import (
    ProgressCallback,
    ResearchRunContext,
    handle_research_graph,
)
from engines.contracts.agent_rules import ROLE_KEY
from engines.insight_agent.graph import build_graph


async def insight_agent_handler(
    task_id: str,
    query: str,
    role: ROLE_KEY,
    llm_client: LLMClient,
    output_dir: str,
    progress_callback: ProgressCallback | None = None,
) -> None:
    """
    私域舆情分析Agent对外入口函数。
    :param task_id: 业务侧任务唯一id
    :param query: 用户原始舆情研究query
    :param role: Agent角色枚举；私域入口调用传入RoleKey.INSIGHT
    :param llm_client: 大模型客户端实例；注入上下文，节点统一从context访问
    :param output_dir: 文件输出根目录；每个任务会创建 {output_dir}/{task_id}/ 子目录
    :param progress_callback: 可选进度回调；节点内部上报进度使用；None代表不需要进度推送
    :return: None；分析产物全部输出到磁盘；异常向上抛出，上层调用方捕获
    """
    # Step1：组装单次任务运行时上下文；聚合全部运行期依赖；不做序列化，不写入state
    context = ResearchRunContext(
        task_id=task_id,
        role=role,
        llm_client=llm_client,
        output_dir=output_dir,
        progress_callback=progress_callback,
    )

    # Step2：传入上下文，构建并编译完整私域Agent LangGraph工作流
    compiled_graph = build_graph(context)

    # Step3：调用公共通用执行器；统一负责初始化state、invoke执行、快照、异常处理
    # 注意：初始state字典不在本入口手动组装；交给公共run_research_graph内部统一生成最小初始state
    await handle_research_graph(
        context=context,
        graph=compiled_graph,
        query=query,
    )
```

