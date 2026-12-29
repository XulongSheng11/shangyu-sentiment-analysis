# 第四天课程笔记：Insight 私域 Agent 架构搭建（LangGraph 工作流骨架）

> 来源教案：`05_Insight私域Agent架构搭建.md`
>
> 学习目标

1. 分清业务视角 7 步流水线：检索→重排过滤→证据分章→游标循环生成章节→汇总报告→产物落盘。
2. 理解核心业务难点：**不用 Python for 循环，使用 LangGraph 条件边 + cursor 游标实现可断点的多章节循环生成**，支持任务崩溃后从当前章节恢复，而不是全部从头重跑。
3. 分清两个核心对象：`ResearchRunContext`运行时上下文（不可序列化，禁止存入 LangGraph State）、`ResearchGraphState`图状态（全部字段可序列化，LangGraph 流转唯一载体）。
4. 掌握 LangGraph State 四种定义方式：普通 TypedDict、Annotated + 自定义 Reducer、Pydantic BaseModel、嵌套 TypedDict；掌握 Reducer 覆盖 / 追加合并规则。
5. 完整搭建 InsightAgent LangGraph 拓扑图，每个节点输入输出、边界职责；节点内部业务逻辑全部占位 pass，只定义接口契约，不实现算法。
6. 掌握证据索引设计：全流程维护一份`doc_id -> EvidenceRecord`权威证据字典，流程尽量传递 doc_id 字符串，不拷贝完整证据对象，控制内存占用。
7. 掌握章节路由约束：**5 个章节固定，LLM 不能新增、删除、调整章节顺序；一条证据可以分配到多个章节，只存储 doc_id 列表，不拷贝完整证据**。
8. 理解完整图执行流程，图执行结束之后落盘 report.md、evidence.json，对外发布`SECTION_READY`事件。

## 1. InsightAgent 业务视角端到端流程

### 1.1 业务输入输出

- 输入：用户舆情研究 query，例如`分析本次高考加油私域传播舆情`
- 输出：
  1. 固定 5 维度私域 markdown 报告 report.md
  2. evidence.json 本次任务全部证据快照
  3. 每一个章节生成完毕后发布`SECTION_READY(role=insight,section_key)`事件

> 固定五维章节（禁止 LLM 动态增减）

1. 事件背景与概览
2. 舆情热度与传播
3. 公众情感与观点
4. 平台与群体差异
5. 深层原因与影响

### 1.2 两大核心业务难点

#### 难点 1：多章节重复摘要逻辑

5 个章节执行完全一样的 “证据渲染 Prompt → LLM 生成章节正文” 逻辑；只是每一章输入证据集合不一样。

> 如果直接写`for section in sections:` Python 原生循环：
>
> - 程序运行到第 3 章发生 crash，再次启动任务**必须从头重新跑全部 5 章**，无法断点恢复；
> - 很难精细化上报进度：`很难精细化上报进度：`正在生成第 3/5 章节 `。

解决方案：**把循环上推到 LangGraph 图的条件分支边；不在节点内部写 for 循环；使用 cursor 游标记录当前待处理章节下标，实现图层面循环，支持断点恢复、进度上报。**

#### 难点 2：证据对象内存膨胀问题

证据集合数量大，如果每一次分章都拷贝完整 EvidenceRecord 对象，内存会成倍膨胀。

解决方案：全程维护**唯一权威 doc_id 证据索引字典`doc_id:EvidenceRecord`**；业务流转尽量传递 doc_id 字符串列表，需要完整证据的时候查表获取，禁止大量拷贝完整证据对象。

### 1.3 业务视角 7 步流水线

#### Step1：证据双通道检索

输入：用户舆情 query

业务动作

1. MySQL 关键词召回获取 UGC 证据集合
2. Milvus BGE‑M3 dense/sparse 混合向量召回
3. 合并两路结果，doc_id 去重，轻量过滤完全空内容脏数据输出：原始证据全集（未重排、未分配章节）

#### Step2：证据重排 & 过滤

输入：Step1 原始证据全集

业务动作

1. 过滤低质量、过短噪声证据
2. 综合热度、RRF 分数、时效性计算业务综合重排分；**保留原始两路召回分数，不覆盖原始分数，方便后续调试排查**
3. 构建全局权威证据索引字典：`doc_id → EvidenceRecord`，全流程唯一完整证据副本
4. 构建doc_id → 业务重排分数分数字典输出
5. 过滤重排后的证据全集
6. doc_id 权威证据索引字典
7. doc_id 重排分数字典

#### Step3：证据章节路由分配

输入

1. Step2 过滤重排证据全集、doc_id 索引字典、重排分数字典
2. 静态预定义 5 个章节配置（章节 key、标题、路由关键词、LLM 写作指导 guidance）

业务动作

1. 遍历全部证据，根据证据正文、重排分数、章节路由关键词，判断证据归属哪些章节；

2. 重要约束：

   只保存 doc_id 字符串列表，禁止拷贝完整 EvidenceRecord 对象

   ```
   # 输出结构示例
   section_docid_map = {
       "event_background": ["doc1","doc3"],
       "public_opinion": ["doc3","doc7"]
   }
   ```

输出：`section_docid_map` 章节 key 到 doc_id 列表映射字典。

#### Step4：章节执行前准备

输入

1. section_docid_map 章节‑doc_id 映射
2. doc_id 权威证据索引字典
3. 静态五维章节配置

业务动作

1. 初始化章节骨架列表：只填充`section_key`、`title`；**body 正文字段留空，还没有调用 LLM 生成**。
2. 遍历每一个章节 key，取出该章节 doc_id 列表，查表拿到完整证据；根据章节证据上限做截断 Top‑N 证据，防止 prompt 上下文溢出。
3. 生成二维数组section_evidence_records: list[list[EvidenceRecord]]
   - 数组下标与章节骨架数组严格一一对应；下标 0 对应第一章，下标 4 对应第五章；
4. 初始化循环游标`cursor = 0`；cursor 含义：**下一轮图循环要处理的章节数组下标**。

输出

1. 章节骨架列表 sections（body 全部为空）
2. `section_evidence_records`二维数组：每个下标对应该章节裁剪后的证据子集
3. `cursor = 0`循环游标

#### Step5：LangGraph 条件边 + cursor 游标循环生成章节正文

> 节点内部**禁止写 for 循环**；循环逻辑交给 Graph 条件分支实现。

单次循环输入（由 cursor 定位）

1. cursor 下标定位当前待处理章节骨架（section_key，title，body 为空）
2. `section_evidence_records[cursor]` 当前章节专属证据子集
3. 当前章节静态 LLM 写作指导 guidance

单次循环业务动作

1. 根据 cursor 拿到当前章节元数据、该章节证据子集
2. 获取章节专属 LLM 写作 guidance
3. 将证据子集渲染为带证据编号`[证据1]`的 Prompt 上下文 EvidenceContext
4. 组装完整 Prompt：原始 query + 章节写作 guidance + 证据上下文
5. LLM 调用生成章节 body 正文
6. 将生成 body 回填到 sections 对应章节骨架
7. `cursor +=1`游标自增
8. 上报进度事件：`ROLE_PROGRESS`，例如`正在生成第 {cursor+1}/5 章节`

循环分支判断（纯路由函数，Insight/MediaAgent 可以复用）

- 分支 A `cursor < len(sections)`：还有章节未完成，回到章节生成节点继续下一章；
- 分支 B `cursor >= len(sections)`：全部 5 个章节 body 生成完毕，跳出循环，进入报告汇总节点。

> 断点恢复能力：任务中途 crash，state 里面已经保存 sections（部分 body 已经生成）、cursor 当前下标；重启图 invoke，可以直接从 cursor 位置继续生成剩余章节，**不需要从头跑全部 5 章**。

#### Step6：汇总生成完整报告

输入：state 中完整 sections 数组，5 个章节全部拥有 body 正文

业务动作

1. **严格使用静态配置定义章节顺序，LLM 不允许重排章节顺序**

2. 组装完整 markdown 报告：报告头部（query、生成时间、数据来源） + 循环拼接 ## 章节标题 + body

    报告尾部风险提示（AI 分析仅供参考，结论基于现有证据）

   输出：完整 report.md 内存字符串，尚未落盘。

#### Step7：报告 & 证据快照落盘，发布 SECTION_READY 事件

输入

1. Step6 完整 markdown 报告文本
2. 原始证据全集 evidence 集合
3. task_id、output_dir 产物目录

业务动作

1. save_report 写入`var/{task_id}/insight/report.md`
2. 导出 evidence.json 证据快照写入磁盘
3. **循环遍历 5 个 section_key，逐个 publish 发布`SECTION_READY(task_id,role=insight,section_key,file_path)`事件**；每一个章节磁盘落盘完成之后发布事件。

输出：磁盘产物 report.md、evidence.json；对外发布 5 条 SECTION_READY 事件。

## 2. 两大核心对象区分面试高频

### 知识点 1：ResearchRunContext 运行时上下文

```python
class ResearchRunContext:
    task_id: str
    query: str
    output_root: str
    llm_client: LLMClient
    progress_callback: Callable
```

1. **属性特征：存在大量不可序列化对象，例如 LLMClient、回调函数 progress_callback**
2. **严禁存入 LangGraph State！**
3. 生命周期：**Graph 外部创建，通过节点入参手动注入每一个节点，不会被 graph state 序列化 / 反序列化**
4. 存放内容：IO 句柄、LLM 客户端、回调函数、task 全局配置，所有不能序列化运行时资源。

### 知识点 2：ResearchGraphState LangGraph 图状态

> **全部字段必须可以 JSON 序列化，是 LangGraph 节点之间唯一流转载体**
>
> 只存纯数据：证据 id 列表、sections 章节骨架、cursor 游标、分数字典，**不存 LLMClient、回调、文件句柄等运行时对象**。

| 对象               | 是否可序列化       | 是否存入 LangGraph State | 存放内容                                                  |
| :----------------- | :----------------- | :----------------------- | :-------------------------------------------------------- |
| ResearchRunContext | 部分对象不可序列化 | 禁止存入                 | LLMClient、回调函数、文件 IO 运行时资源，节点手动传参注入 |
| ResearchGraphState | 全部可序列化       | 唯一图流转状态           | 纯业务数据：doc_id 列表、sections、cursor、分数字典       |

> 高频踩坑：把 LLMClient、callback 回调放进 Graph State；LangGraph 做 checkpoint 序列化直接报错。

## 3. LangGraph State 四种定义方式与 Reducer 规则

> LangGraph 的 StateGraph，节点 return 返回字典，字段根据 Reducer 规则合并更新 state。默认 Reducer 是**直接覆盖原值**；使用`Annotated[类型,reducer_func]`自定义合并逻辑。

### 方式 1：普通 TypedDict（默认 Reducer：直接覆盖）

```
from typing import TypedDict
class StateBase(TypedDict):
    msg: str
    count: int
```

规则：节点返回`{"count":state["count"]+1}`，对应字段直接覆盖 state 里面旧值。适合标量：字符串、数字。

### 方式 2：Annotated + 自定义 Reducer 函数（列表追加，最常用）

```
from typing import TypedDict, Annotated

def add_list(a:list,b:list) -> list:
    return a + b

class StateAppend(TypedDict):
    messages: Annotated[list, add_list]
```

规则：返回增量列表，reducer 执行旧列表 + 新列表**追加合并，不会覆盖旧数据**；适合消息列表、证据 id 列表。

> reducer 函数签名：`func(old_value,new_value)`；old 是 state 里面旧值，new 是节点返回的新值；返回合并之后的新值。

### 方式 3：Pydantic BaseModel 作为 State

```
from pydantic import BaseModel

class StatePydantic(BaseModel):
    name: str
    score: float
```

> 优点：自动类型校验；
>
> 注意：LangGraph 内部会把 Pydantic 对象转为字典处理；节点返回字典更新字段；不要直接返回 Pydantic 实例。

### 方式 4：嵌套 TypedDict State

适合分层复杂业务，例如 state 内部嵌套 sections 章节数组、嵌套分数字典。

```
class SectionItem(TypedDict):
    section_key: str
    title: str
    body: str | None

class ResearchGraphState(TypedDict):
    raw_doc_ids: Annotated[list[str], add_list]
    sections: list[SectionItem]
    cursor: int
    docid_score_map: dict[str,float]
```

#### Reducer 选型口诀

1. int /str/float 标量：不写 Annotated，**默认覆盖**；cursor 游标、字符串标题适用；
2. list 需要增量追加（消息、doc_id 列表）：使用`Annotated[list,reducer追加函数]`；
3. 嵌套 dict 字典：默认整体覆盖；如果需要字典 key 级别合并，手写自定义 reducer。

> 高频踩坑：列表字段忘记写追加 reducer，节点返回新列表直接把 state 旧列表完整覆盖，历史数据直接丢失。

## 4. InsightAgent LangGraph 完整拓扑骨架

> 架构原则：**节点只定义输入输出契约；节点内部业务逻辑全部 pass 占位，业务算法留到下一章实现**。

### 4.1 全部节点清单

| 节点名称                       | 输入来源 (state)                           | 输出写入 state                                    | 节点职责                                                     |
| :----------------------------- | :----------------------------------------- | :------------------------------------------------ | :----------------------------------------------------------- |
| `retrieve_evidence_node`       | query                                      | raw_doc_ids 原始证据 id 集合                      | MySQL+Milvus 双通道召回，返回证据全集，不做重排              |
| `rerank_filter_node`           | raw_doc_ids                                | filtered_doc_ids、doc_index 字典、docid_score_map | 证据过滤、综合重排打分，构建全局 doc_id 权威证据索引         |
| `route_evidence_node`          | filtered_doc_ids、doc_index                | section_docid_map                                 | 证据路由分配，输出章节→doc_id 映射，**不拷贝完整证据**       |
| `prepare_section_loop_node`    | section_docid_map、doc_index               | sections 骨架、section_evidence_records、cursor=0 | 初始化章节骨架、分章证据子集、初始化循环游标 cursor          |
| `generate_single_section_node` | cursor、sections、section_evidence_records | sections（回填当前章节 body）、cursor 自增        | 基于 cursor 定位，生成单章节正文 body，游标 + 1；上报进度    |
| `assemble_report_node`         | sections                                   | full_report_md 字符串                             | 全部章节完成，拼接完整 markdown 报告                         |
| `persist_artifact_node`        | full_report_md、raw_doc_ids                | 无 state 输出，写磁盘 IO                          | 写 report.md、evidence.json；循环 publish 5 条 SECTION_READY 事件 |

### 4.2 图边与条件分支

```
START
  ↓
retrieve_evidence_node
  ↓
rerank_filter_node
  ↓
route_evidence_node
  ↓
prepare_section_loop_node
  ↓
generate_single_section_node  ←┐
  ↓条件判断                    │
cursor <5 ? → True ───────────┘
cursor >=5 ? → False → assemble_report_node
  ↓
persist_artifact_node
  ↓
END
```

> 重点：条件分支是**图层面循环**，`generate_single_section_node`节点内部**完全没有 for 循环**；靠 cursor 游标控制下一跳。

### 4.3 条件路由函数（Insight/MediaAgent 公用纯函数）

```
def route_cursor(state:ResearchGraphState) -> str:
    """纯路由函数，只读state，不执行业务计算"""
    if state["cursor"] < len(state["sections"]):
        return "generate_single_section_node"
    else:
        return "assemble_report_node"
```

## 5. 每一个节点接口契约（只定义入参输出，内部 pass 占位）

### 节点 1 retrieve_evidence_node

- 入参：`context:ResearchRunContext`（外部注入，不可序列化，不在 state），`state:ResearchGraphState`
- 读取 state：`state["query"]`
- 返回 state 增量：`{"raw_doc_ids":[doc_id1,doc_id2...]}`
- 内部占位 pass：双通道 MySQL+Milvus 召回、合并去重逻辑下一章实现。

### 节点 2 rerank_filter_node

- 入参：context，state
- 读取 state：`raw_doc_ids`
- 返回 state 增量：

```
{
    "filtered_doc_ids": [...],
    "docid_score_map": {...}
}
```

> `doc_index`完整证据索引字典**不写入 LangGraph State！**
>
> 原因：EvidenceRecord 对象体积大，序列化开销高；**doc_index 只保存在节点内存，下一个节点通过函数参数传递，不存入 state；state 全程只存 doc_id 字符串 id 列表**。

### 节点 3 route_evidence_node

- 入参：context，state，doc_index（内存传入，不进 state）
- 读取 state：`filtered_doc_ids`、`docid_score_map`
- 返回 state 增量：`{"section_docid_map":{"section_key":["doc1","doc2"]}}`

> 约束：输出只有 doc_id 字符串列表，禁止存储完整证据对象。一条 doc_id 可以出现在多个章节数组。

### 节点 4 prepare_section_loop_node

- 入参：context，state，doc_index
- 读取 state：`section_docid_map`
- 返回 state 增量

```
{
    "sections": [{"section_key":"xxx","title":"xxx","body":None},...],
    "section_evidence_records": [[证据子集],[证据子集],...],
    "cursor": 0
}
```

> sections 章节骨架 body 全部为 None；section_evidence_records 二维数组，下标和 sections 一一对应。

### 节点 5 generate_single_section_node（循环体核心节点）

- 入参：context，state
- 读取 state：`cursor`、`sections`、`section_evidence_records`
- 业务动作：根据 cursor 拿到当前章节、章节证据子集；渲染 EvidenceContext；调用 LLM 生成 body；回填 sections 对应 body；cursor+=1；发布 ROLE_PROGRESS 进度事件。
- 返回 state 增量

```
{
    "sections": 更新之后sections数组,
    "cursor": state["cursor"] + 1
}
```

### 节点 6 assemble_report_node

- 入参：context，state
- 读取 state：`sections`全部章节 body 已经生成
- 返回 state 增量：`{"full_report_md":"完整markdown字符串"}`

### 节点 7 persist_artifact_node

- 入参：context，state，doc_index
- 读取 state：`full_report_md`、`raw_doc_ids`、`sections`
- 该节点**不返回任何 state 增量**；全部做磁盘 IO 产物落盘；循环 5 次 publish`SECTION_READY`事件。
- 写文件：report.md、evidence.json。

## 6. 关键架构约束汇总面试常考

1. `ResearchRunContext`运行时上下文包含 LLMClient、回调函数，**不可序列化，绝对禁止存入 LangGraph State；节点函数入参手动注入 context**。
2. `ResearchGraphState`所有字段必须 JSON 可序列化；**大体积完整证据对象不存 state；state 只存 doc_id 字符串 id 列表；完整证据 doc_index 索引字典节点之间内存传参，不序列化写入 state**。
3. 多章节生成**禁止节点内部写 Python for 循环**；LangGraph 条件边 + cursor 游标实现图层面循环；支持任务 crash 之后从 cursor 断点恢复，不用从头全部重跑。
4. 5 个章节是静态配置写死；**LLM 不能新增、删除、调换章节顺序**。
5. 证据路由输出`section_docid_map`，只存 doc_id 字符串列表；一条证据可以分配多个章节；禁止拷贝完整证据对象，控制内存膨胀。
6. persist_artifact_node 节点：每一个章节落盘完成，**逐个发布 SECTION_READY 事件，不需要等全部 5 章节生成完毕**，实现 HostAgent 流水线增量研判。

## 7. InsightAgent 完整图执行时序

1. 外部 Orchestrator 调用 InsightAgent 入口函数；实例化`ResearchRunContext`（task_id、query、llm_client、output_root、progress_callback）；
2. 初始化空`ResearchGraphState`，填充初始 query；
3. `graph = builder.compile()`编译 LangGraph 图；
4. 调用`await graph.ainvoke(state,config={"context":context})`，把不可序列化 context 通过 config 注入各个节点；
5. 图开始执行：
   - retrieve_evidence_node：双通道召回返回 raw_doc_ids
   - rerank_filter_node：过滤重排，构建内存 doc_index 证据索引字典（**不写入 state**）
   - route_evidence_node：输出 section_docid_map 章节‑doc_id 映射
   - prepare_section_loop_node：初始化 sections 骨架、section_evidence_records 二维数组，cursor=0
   - generate_single_section_node：根据 cursor 生成一章 body，cursor 自增；发布 ROLE_PROGRESS 进度事件
   - route_cursor 条件路由：cursor<5 跳回 generate_single_section_node 继续下一章；cursor>=5 跳出循环
   - assemble_report_node：拼接完整 markdown 报告
   - persist_artifact_node：磁盘落盘 report.md、evidence.json；循环发布 5 条 SECTION_READY 事件
6. graph 执行完毕返回最终 state；InsightAgent 执行结束，交还控制权给 Orchestrator。

## 8. 第四天课后面试 / 答辩自测题

1. InsightAgent 为什么不能直接在节点内部写`for`循环生成 5 个章节？会带来什么问题？LangGraph 如何实现多章节循环？cursor 游标作用是什么？断点恢复原理是什么？
2. `ResearchRunContext`和`ResearchGraphState`二者区别；哪些对象不能放进 LangGraph State？LLMClient 为什么禁止存入 state？
3. LangGraph State 四种定义方式分别是什么？Reducer 默认行为是什么；列表需要增量追加应该怎么写 Annotated 自定义 reducer？忘记写追加 reducer 会出现什么 BUG？
4. 为什么完整证据字典`doc_index`不存入 LangGraph State，只在节点之间内存传参，state 只存 doc_id 字符串？这样做的收益是什么？
5. 证据路由节点`route_evidence_node`输出`section_docid_map`，为什么只保存 doc_id 字符串列表，不能拷贝完整 EvidenceRecord 证据对象？一条证据能否分配给多个章节？
6. 简述 InsightAgent LangGraph 全部 7 个节点名字、各自输入输出职责；条件路由函数`route_cursor`逻辑。
7. persist_artifact_node 节点做哪两件核心事情？SECTION_READY 事件什么时候发布，是全部章节完成一次性发布，还是每一章落盘就发布？对 HostAgent 流水线研判带来什么影响？
8. 五维章节为什么必须静态配置写死，禁止 LLM 动态新增删减章节？如果 LLM 随意改动章节会对 HostAgent 造成什么后果？