# 第五天课程笔记：Insight 私域 Agent 全链路实现 + Media 公域 Agent 全链路实现

> 来源教案：`06_私域研究智能体全链路实现.md`、`07_公域研究智能体全链路实现.md`
>
> 学习目标

1. 完成 InsightAgent LangGraph 各个节点业务逻辑落地实现：证据重排过滤、证据路由、单章节摘要生成、产物落盘、事件发布，打通私域 Agent 完整端到端链路。
2. 掌握证据过滤、重排的业务规则，理解噪声证据识别策略。
3. 掌握证据路由节点的两种实现方案：启发式规则路由、LLM 语义路由，对比两者优缺点与适用场景。
4. 掌握 section_summary 单章节摘要生成 Prompt 约束，落实证据先行原则，强制证据编号引用，证据不足的标准化输出范式。
5. 掌握 MediaAgent 公域 Agent 整体骨架，对比和 InsightAgent 的相同点与差异化点。
6. 掌握 MediaAgent 网页文档采集链路：query 规划、网页搜索、网页正文抽取、网页证据归一化。
7. 理解 MediaAgent 为什么同样强制使用五维契约，禁止跳过维度，理解跳过维度带来的连锁故障。
8. 对比私域与公域证据的差异：UGC 用户言论 vs PGC 媒体报道，证据质量、噪声类型、召回逻辑的区别。
9. 完整跑通双 Agent：Orchestrator 调度 → Insight 执行 → Media 执行 → 各自产出章节、evidence.json → 逐维度发布 SECTION_READY 事件，为下一天 HostAgent 研判做输入准备。

## 第一部分 InsightAgent 私域 Agent 节点业务落地

### 1.1 rerank_node 证据重排过滤节点

> 输入：raw_doc_ids（双通道召回全部 doc_id），内存 doc_index 完整证据字典（不存入 state）
>
> 输出：filtered_doc_ids，docid_score_map（写入 state）

#### 业务目标

1. 过滤无效噪声证据，过滤低价值样本，减少后续 LLM 无效输入，降低幻觉风险，节约 token 消耗。
2. 融合 MySQL 热度分数、Milvus RRF 融合分数，生成综合业务分数，完成证据全局重排。
3. 保留原始的热度分、RRF 分，用于问题排查调试，不覆盖原始分数。

#### 过滤规则（业务黑名单）

1. 内容为空或者内容长度低于最小阈值，直接丢弃；
2. 广告、营销灌水文本：关键词黑名单过滤；
3. 重复高度相似内容：基于内容 simhash 做近似去重；doc_id 不同，但是文本高度近似，保留综合分数高的那一条；
4. 发布时间超出任务查询时间范围的证据过滤；
5. 互动全部为 0，同时内容过短的无效评论过滤。

> 注意：过滤属于业务软过滤，不要做过度激进过滤，防止把有效舆情证据误删。

#### 综合分数融合逻辑

原始两路分数

- db_hotness：MySQL 召回得到的业务热度权重分数
- rrf_score：Milvus 混合召回输出 RRF 排名融合分数

问题：db_hotness 和 rrf_score 值域完全不一样，不能直接相加。

处理策略：分别做 **min‑max 归一化**到 0‑1 区间，再配置业务权重系数加权融合。

```
composite_score = alpha * norm_hotness + beta * norm_rrf
```

alpha、beta 配置在 settings 配置文件，方便调参。

- 舆情 UGC 场景经验：热度权重 alpha 偏高，优先保留传播度高的真实舆情内容。

#### 节点执行流程

1. 根据 raw_doc_ids 从内存 doc_index 取出全部 EvidenceRecord；
2. 依次执行五条过滤规则，得到过滤之后证据集合；
3. 分别取出每一条证据 db_hotness、rrf_score；
4. 对两组分数分别 min‑max 归一化；
5. 根据 alpha/beta 权重计算 composite_score 综合分；
6. 按照 composite_score 降序排序；
7. 截断全局 Top‑K 证据，K 为配置项，控制送入后续流程证据总量，防止 LLM 上下文溢出；
8. 生成 docid_score_map 字典 {doc_id: composite_score} 写入 state；
9. 返回 filtered_doc_ids 列表写入 state。

### 1.2 route_evidence_node 证据路由节点

> 输入：filtered_doc_ids，docid_score_map，内存 doc_index 完整证据字典
>
> 输出：section_docid_map {section_key: list [doc_id]} 写入 state

#### 业务目标

把全局过滤后的证据集合，分配到 5 个五维业务章节；**一条证据可以分配给一个或者多个章节，不做互斥分配**。

#### 两套实现方案对比

##### 方案 A：启发式规则路由（项目当前采用）

基于预定义每个 section_key 的关键词集合、业务语义规则[内积计算]做证据匹配。

优点：

1. 完全不消耗 LLM 调用，速度快，token 成本为 0；
2. 结果确定可复现，每次运行同样证据得到同样分配结果，适合 B 端审计复现；
3. 无 LLM 随机抖动，不会出现偶发路由错乱。

缺点：

1. 需要业务专家维护每个维度关键词集合；
2. 复杂语义上下文场景，规则很难覆盖全部语义场景。

##### 方案 B：LLM 语义路由（备选扩展方案）

把证据片段 + 5 个章节的业务描述喂给 LLM，让 LLM 输出该证据归属哪些 section_key。

优点：复杂语义理解能力更强，不用大量维护关键词规则。

缺点：

1. 每一条证据都要调用 LLM，大量消耗 token，任务耗时显著增加；
2. LLM 存在随机性，同样证据两次运行分配结果可能不一样，破坏可复现性；
3. 证据量大的时候成本会很高。

> 项目选型结论：现阶段优先启发式规则路由；后续可以做混合策略：简单证据走规则，规则无法判定的难样本再送入 LLM 语义路由。

### 1.3 prepare_section_loop_node 循环准备节点

> 输入：state 中的 section_docid_map，内存 doc_index
>
> 输出：sections 章节骨架、section_evidence_records 二维数组、cursor=0 写入 state

#### 业务流程

1. 读取 contracts 中静态五维章节完整配置：section_key、title、章节写作 guidance（LLM 章节生成提示词）；
2. 初始化 sections 骨架数组：每一项 {"section_key":xxx, "title":xxx, "body":None}，body 全部置空；**5 个章节强制全部初始化，哪怕 section_docid_map 对应 doc_id 为空，也不能删掉章节**；
3. 初始化 section_evidence_records 二维数组，数组下标和 sections 数组下标严格一一对应；
4. 循环遍历每一个章节下标：
   - 获取当前 section_key，取出 section_docid_map 对应 doc_id 列表；
   - 根据 doc_id 从 doc_index 取出完整 EvidenceRecord 列表；
   - 根据单章节最大证据条数配置，做章节内证据 Top‑N 截断，按照 composite_score 从高到低取前 N 条；
   - 将截断之后证据列表放入 section_evidence_records 对应下标位置；
   - 如果该章节 doc_id 为空，该位置存放空列表；
5. 初始化 cursor 游标等于 0，代表下一次循环处理下标 0 的章节；
6. 将 sections、section_evidence_records、cursor 全部写入 state。

#### 关键踩坑

1. 即便某个章节没有任何证据，sections 骨架里面必须保留该章节对象，body 保持 None；不能直接删除该章节条目；
2. 每个章节独立做 Top‑N 截断，**不能使用全局过滤后的 Top‑K 直接复用**；全局 topK 是全部证据排序，单章节需要在分配给自己的证据内部重新截断。

### 1.4 generate_single_section_node 单章节生成节点（section_summary 核心）

> 输入：state cursor、sections、section_evidence_records；context 运行时上下文（LLMClient、progress_callback）
>
> 输出：回填 body 之后 sections，cursor+1 写入 state；发布 ROLE_PROGRESS 进度事件

#### 业务流程

1. 通过 cursor 拿到当前待生成章节下标；
2. 取出 sections 对应章节元数据 section_key、title；
3. 取出 section_evidence_records [cursor] 当前章节的证据列表；
4. 调用 EvidenceContext 工具，把证据列表渲染为带证据编号`[证据1]`、`[证据2]`的 prompt 证据文本；单条证据超长做正文截断；
5. 读取该章节预定义写作 guidance 提示词；
6. 组装完整 section_summary prompt，prompt 三层组成：
   - 第一层：全局任务指令，证据先行硬性约束；
   - 第二层：当前章节专属写作 guidance；
   - 第三层：渲染好的 EvidenceContext 证据文本；
7. 调用 LLMClient 生成章节正文；
8. 证据为空分支处理：
   - 不要让 LLM 自由发挥；使用标准化固定模板输出证据不足说明；
   - 示例：`【本章节暂无足够有效私域UGC证据，无法完成对应维度分析，请补充更多相关原始舆情素材】`
9. 将 LLM 返回的正文回填 sections 对应条目的 body 字段；
10. cursor 自增 + 1；
11. 调用 progress_callback 发布 ROLE_PROGRESS 事件，上报进度：`InsightAgent正在生成第{cursor}/5章节：{title}`；
12. 返回更新后的 sections、cursor 写入 state。

#### section_summary Prompt 强制约束（证据先行核心）

1. 所有事实、观点描述，**必须带上证据编号引用`[证据x]`**；
2. 禁止编造证据中不存在的事实；证据不足必须输出标准化证据不足文本，禁止脑补内容；
3. 区分客观事实、用户主观观点，不要把用户观点直接当成客观事实；
4. 禁止跨章节去推演其他维度的结论；当前章节只处理本维度证据；
5. 输出不要额外增加标题，只输出章节正文，标题由外部 report 组装的时候填充。

#### 高频 BUG

1. 章节证据为空，但是没有做特殊分支，直接丢给 LLM，LLM 会幻觉编造舆情内容；
2. prompt 约束写的不够强，LLM 输出不引用证据编号，破坏证据先行原则，HostAgent 无法溯源；
3. 忘记上报 ROLE_PROGRESS 进度事件，前端 SSE 看不到 Agent 实时进度。

### 1.5 assemble_report_node 报告汇总节点

> 输入：state 完整 sections 数组，全部 body 已经生成完毕
>
> 输出：full_report_md 完整 markdown 字符串写入 state

#### 业务流程

1. 使用固定模板组装完整 markdown 报告；
2. 报告头部：任务 query、任务 task_id、报告类型（私域 UGC 分析报告）、生成时间；
3. 循环遍历 sections 数组，严格使用 sections 里面预定义顺序拼接；

```
## 事件背景与概览
{body正文}

## 舆情热度与传播
{body正文}
```

1. 报告尾部增加免责声明：分析全部基于采集到 UGC 证据生成，仅供舆情研判参考，不能直接作为客观事实定论；
2. 拼接完整 markdown 字符串 full_report_md 写入 state。

#### 约束

1. **完全禁止 LLM 参与报告组装**，纯字符串模板拼接；
2. 章节顺序严格使用静态配置，不允许 LLM 调整、新增、删除章节；

### 1.6 persist_artifact_node 产物持久化 & 事件发布节点

> 输入：state full_report_md、raw_doc_ids、sections；context 运行上下文 output_root
>
> 输出：无 state 返回，全部磁盘 IO、事件 publish

#### 业务流程

1. 拿到 insight 产物目录`output_dir = get_output_dir(context.task_id, role="insight")`；
2. 调用 save_report 写入 report.md；
3. 将 doc_index 里面 EvidenceRecord 列表序列化为 evidences.json，写入产物目录；
4. 循环遍历 5 个 section_key：
   - 读取当前章节对应的 report 文件路径；
   - publish 发布 SECTION_READY 事件；
   - payload 字段：task_id、role="insight"、section_key、report_file_path；
5. 节点结束，InsightAgent 整个 LangGraph 执行完成。

#### 核心关键点

> 每写完一个章节产物，就发布一条 SECTION_READY 事件，不是等全部 5 章节写完一次性发布。这样 HostAgent 的 SectionPairStore 一旦收到同维度公私域两份事件就可以立刻启动研判，实现流水线增量研判，降低整体任务耗时。

#### 踩坑

1. 不要把章节完整正文塞进 SECTION_READY 的 payload；payload 只传元数据和文件路径，Host 需要正文自己读取磁盘 md 文件；
2. evidences.json 必须完整导出全部证据，HostAgent 做证据溯源的时候需要读取这份文件。

### 1.7 InsightAgent 完整链路整体校验清单

1. 双通道召回输出 raw_doc_ids；
2. rerank_filter_node 完成过滤、归一加权融合分数、输出 filtered_doc_ids、docid_score_map；
3. route_evidence_node 规则路由生成 section_docid_map，5 个 section_key 全部保留，空证据也保留 key；
4. prepare_section_loop_node 初始化 sections 骨架、section_evidence_records 二维数组，cursor=0；
5. 图条件循环 generate_single_section_node，逐章节生成 body，证据空输出固定证据不足模板，发布进度事件；
6. assemble_report_node 模板拼接完整 report.md；
7. persist_artifact_node 落盘 report.md、evidences.json，循环发布 5 条 SECTION_READY；
8. graph 执行完毕，把控制权交还给 Orchestrator。

## 第二部分 MediaAgent 公域 Agent 全链路实现

### 2.1 MediaAgent 整体定位与和 InsightAgent 异同

> MediaAgent 产出公域 PGC 新闻媒体分析报告，同样遵守五维业务契约；整体 LangGraph 拓扑结构和 InsightAgent 高度复用，节点名字、图拓扑几乎一模一样。

#### 相同点

1. LangGraph 工作流拓扑完全一致：

   证据召回 → 证据重排过滤 → 证据路由 → prepare 循环准备 → cursor 游标循环逐章节生成 section_summary → assemble_report → persist_artifact 落盘 + 逐维度 publish SECTION_READY；

2. 同样使用 ResearchRunContext 运行上下文（不可序列化，不存入 state）、ResearchGraphState 可序列化状态；

3. 同样使用 cursor 游标实现图层面章节循环，支持断点恢复；

4. 同样强制五维契约，5 个章节 key 固定，不允许 LLM 增删改章节；

5. 每完成一个章节就发布 SECTION_READY 事件；

6. 产物目录 var/task_id/media，输出 report.md、evidences.json；

7. 章节生成 section_summary 同样证据先行，强制引用证据编号，证据不足输出标准化模板；

8. 同样 ROLE_PROGRESS 上报进度事件。

#### 核心业务差异

| 对比项       | InsightAgent 私域 UGC                              | MediaAgent 公域 PGC                                          |
| :----------- | :------------------------------------------------- | :----------------------------------------------------------- |
| 数据源       | MySQL 抖音微博 UGC + Milvus BGE‑M3 向量库          | Anspire/Tavily 网页搜索 API，新闻网页、公开资讯              |
| 证据类型     | 普通用户帖子、评论，主观观点多，噪声大，灌水广告多 | 媒体新闻、官方通告网页，客观事实占比更高，噪声是网页导航、广告、页脚 HTML 碎片 |
| 证据召回     | MySQL 关键词 + Milvus dense/sparse 混合召回        | 分维度 Query 规划 → 网页搜索 → HTML 网页正文抽取             |
| 证据 id      | doc_id = platform:source_table:mysql_pk            | doc_id = source_url:doc_uuid；url 作为核心标识，网页 url 重复则视为同一篇报道 |
| 证据过滤规则 | 过滤短评论、灌水营销评论、simhash 近似重复 UGC     | 过滤导航页、列表页、广告页，抽取网页有效正文，过滤残缺网页   |
| 证据路由     | 基于 UGC 文本关键词规则路由                        | 基于网页标题、新闻正文做规则 / LLM 路由                      |
| 章节写作侧重 | 重点分析网民情绪、群体观点、舆情传播热度           | 重点梳理客观事件时间线、官方通报、媒体报道事实               |

### 2.2 MediaAgent 核心特有模块：公域搜索链路

#### 知识点 1：分维度 Query 规划节点

> Insight 是用户原始 query 直接做召回；Media 不能直接拿用户原始 query 一次性搜索全部内容。
>
> 业务逻辑：针对五维当中每一个 section_key 章节，基于用户主 query 生成**多组维度专属检索 query**。
>
> 示例：

- 维度：事件背景与概览 → 生成 query 列表：`“xx事件 事件起因”`，`“xx事件完整时间线”`
- 维度：公众情感与观点 → 生成 query 列表：`“xx事件媒体评论”`，`“xx事件各方表态”`

> 为什么要分维度生成 query：
>
> 网页搜索返回结果高度依赖 query；如果只用一个总 query，返回的内容混杂各个维度，后续很难拆分到 5 个章节，会破坏五维契约。

Query 规划两种实现方案

1. 规则模板填充方案：预定义每个 section_key 的 query 模板，直接填充用户 query；速度快，零 LLM 消耗，结果稳定可复现；适合主题比较规整舆情任务。
2. LLM 生成 query 方案：输入用户 query + 章节业务描述，让 LLM 生成多条检索 query；适合复杂、模糊的研究主题；会增加 token 开销，结果有随机性。

项目当前优先规则模板填充方案，保留 LLM 生成作为可选开关。

#### 知识点 2：网页搜索调用 +  重试

1. 调用 Anspire/Tavily 搜索客户端；
2. 装饰器`@with_retry`处理网络超时、429 限流；区分可重试、不可重试异常，设置最大重试次数，防止无限重试打满 API 配额；
3. 返回原始网页搜索结果列表：title、url、html 原始页面、摘要、发布时间、来源媒体名称。

#### 知识点 3：网页正文抽取（网页噪声清洗）

网页原始 HTML 里面大量导航栏、侧边广告、相关推荐、页脚版权声明，这些不属于新闻正文，如果不做清洗直接喂 LLM，会引入大量噪声，造成章节生成错误。

业务流程：

1. 输入搜索返回原始 HTML；
2. 使用正文抽取库，剥离导航、广告、弹窗、页脚等噪声 DOM；
3. 提取干净的新闻正文文本；
4. 过滤抽取失败、正文过短、列表页 / 导航页无效网页；
5. 归一化输出 MediaEvidenceDocument，doc_id 设计：`web:{source_url}:{uuid}`，url 是核心标识，相同 url 视为同一篇网页报道；
6. 保存网页原始 url、发布时间、媒体来源名称，作为证据溯源字段。

> Media 的 evidences.json 里面必须完整保存网页 url，HostAgent 研判溯源可以直接跳转原始新闻网页。

#### 知识点 4：MediaAgent 证据召回整体流程

1. 输入用户研究 query；
2. 分维度 query 规划，为 5 个 section_key 各自生成一组搜索 query；
3. 循环每个维度 query 集合，调用搜索 API 获取网页原始结果；
4. 对每一个网页执行 HTML 正文抽取，清洗网页噪声；
5. 基于 url 做网页证据去重：同一个 url 多次搜索命中，只保留一份证据；
6. 构建 MediaEvidenceDocument 证据对象集合；
7. 计算网页证据分数：综合媒体权威性、发布时间新鲜度、搜索相关度生成综合分数；
8. 输出 raw_doc_ids 给到 rerank_filter_node，后续**重排、过滤、证据路由、cursor 循环章节生成逻辑完全复用 InsightAgent 的节点范式**。

### 2.3 MediaAgent 节点差异化说明

1. `retrieve_evidence_node`：和 Insight 完全不一样，内部执行分维度 query 规划、网页搜索、网页正文抽取、网页证据去重，输出 raw_doc_ids；
2. `rerank_filter_node`：整体逻辑复用，但是过滤规则替换成网页证据专属规则：过滤抽取失败、导航页、广告网页，基于媒体权威度 + 时效性 + 相关度打分；
3. `route_evidence_node`：路由规则适配 PGC 新闻证据，关键词规则适配新闻报道文本；
4. `prepare_section_loop_node`、`generate_single_section_node`、`assemble_report_node`、`persist_artifact_node`：**业务逻辑几乎完全复用 InsightAgent**；只是写入产物目录变成 media，SECTION_READY 事件 role="media"；
5. generate_single_section_node 的 prompt 写作 guidance 替换为公域媒体报道写作导向，侧重客观事实、事件时间线、官方通报梳理；证据先行规则不变，强制证据编号引用，证据不足输出固定模板。

#### MediaAgent 致命业务坑点（面试高频）

> MediaAgent**禁止跳过任意 section_key 维度**，哪怕搜索之后该维度没有找到任何网页证据，也必须保留该章节骨架，输出标准化证据不足章节，并且发布该维度 SECTION_READY (role=media) 事件。
>
> 如果 MediaAgent 直接跳过这个维度，SectionPairStore 永远等不到 media 侧该维度事件，HostAgent 该维度配对永久无法完成，**业务静默卡死，无 ERROR 日志，极难排查**。

## 第三部分 Orchestrator 双 Agent 并发调度完整链路回顾

### 3.1 调用链路

1. FastAPI /api/research 接口，ResearchService 接收请求，生成 task_id，初始化 TaskContext；

2. Orchestrator 拿到 task_id，初始化产物目录 var/task_id；

3. 构造 InsightAgent、MediaAgent 两个协程对象；**注意：不 await 协程对象，只拿到 coroutine**；

4. 调用 research_task_manager.submit_task () 把两个协程提交 asyncio 后台任务，asyncio.gather 实现协程并发；

   > 注意：asyncio 并发，不是多进程并行；两个 Agent 共享同一个 uvicorn 事件循环；

5. InsightAgent 后台执行完整 LangGraph 链路，逐维度发布 SECTION_READY (insight)；

6. MediaAgent 后台执行完整 LangGraph 链路，逐维度发布 SECTION_READY (media)；

7. 两个 Agent 互相独立并发运行，互不阻塞；

8. 事件总线收到 SECTION_READY 事件，交给 SectionReadyListener，放入 asyncio.Queue 队列；HostAgent 的 SectionPairStore 做维度配对，同维度 insight+media 全部就绪立刻触发 Host 研判。

### 3.2 双 Agent 并发的坑

1. 不要 await Orchestrator 里面两个 Agent 协程，如果 await，HTTP 接口会阻塞等待两个 Agent 全部跑完才返回 task_id，违背异步任务设计；
2. Agent 内部必须使用切面 try‑except 捕获全部异常，打印日志，发布 ROLE_ERROR 事件，**禁止 raise 向上抛出异常，避免摧毁整个 asyncio 事件循环**；
3. Insight、Media 各自独立写磁盘产物，产物目录 role 隔离，不会互相覆盖文件。

## 第五天课后面试 / 答辩自测题

1. InsightAgent 的 rerank_filter_node 做哪些过滤？simhash 近似去重作用是什么？为什么需要保留原始 db_hotness、rrf_score，不能只保存融合后的 composite_score？
2. 证据路由有启发式规则路由、LLM 语义路由两种，各自优缺点是什么，本项目为什么优先选用启发式规则路由？一条证据是否只能分配给一个章节？
3. 某个章节完全没有证据，route_evidence_node/prepare_section_loop_node 该如何处理？直接删除 section_key 会引发什么连锁故障？
4. section_summary 单章节生成 prompt 有哪些证据先行强制约束？证据为空的时候为什么不能交给 LLM 自由生成，需要输出固定证据不足模板？
5. persist_artifact_node 发布 SECTION_READY 事件时机是什么，是单章节写完就发布还是全部 5 章节完成一次性发布？这样设计对 HostAgent 带来什么收益？
6. MediaAgent 和 InsightAgent LangGraph 拓扑哪些地方完全复用，哪些模块是 Media 特有？
7. MediaAgent 为什么不能直接使用用户原始 query 做全局搜索，需要做分维度 Query 规划？规则模板 query 规划对比 LLM 生成 query 的优缺点。
8. MediaAgent 网页正文抽取解决什么问题，如果不做网页噪声清洗直接喂 LLM 会出现什么现象？Media 的 doc_id 组成规则是什么，为什么要用 url 作为核心标识？
9. MediaAgent 某一个维度搜索不到任何网页证据，正确处理方式是什么？如果直接跳过该 section_key，HostAgent 会出现什么现象？
10. Orchestrator 调度 InsightAgent 与 MediaAgent，使用 asyncio.gather 并发，请问是多进程并行还是协程并发？为什么不能 await 两个 Agent 协程？
11. UGC 私域证据和 PGC 公域新闻证据在证据特点、噪声类型、打分维度上有哪些差异？