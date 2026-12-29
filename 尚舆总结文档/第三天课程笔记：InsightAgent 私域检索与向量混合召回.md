# 第三天课程笔记：InsightAgent 私域检索与向量混合召回

> 来源教案：`04_InsightAgent私域检索与向量混合召回.md`
>
> 学习目标

1. 掌握 InsightAgent 私域双通道召回整体架构：MySQL 关键词召回 + Milvus+BGE‑M3 稠密稀疏混合向量召回。
2. 掌握四张 UGC 业务表`UNION ALL`合并查询细节、字段对齐、热度权重公式、SQL 注入防护。
3. 理解全局证据契约`EvidenceDocument / RetrievalMeta / EvidenceRecord`各个实体职责、生命周期，区分不变文档本体和可变召回元数据。
4. 理解`doc_id`复合全局唯一 ID 的设计背景、格式、四大业务作用，解决多表自增主键冲突。
5. 掌握 BGE‑M3 模型 dense/sparse 双向量含义，Milvus 混合检索、RRF 排名融合原理；明白为什么不能直接相加两路分数。
6. 分清离线同步脚本与在线 Web 任务边界：**在线禁止批量文档 Embedding，文档向量化全部放到离线脚本**。
7. 掌握两路召回结果`hybrid_recall`合并、基于 doc_id 业务去重、证据截断；掌握证据对象渲染为 LLM 可读 Prompt 上下文`EvidenceContext`。
8. 梳理完整链路：离线 MySQL→Milvus 同步；在线任务 MySQL 关键词召回 + Milvus 混合召回 → 合并去重 → 证据清洗截断 → 渲染证据 Prompt 上下文，为后续五维章节生成准备素材。

## 1. InsightAgent 私域检索模块总览

### 1.1 模块业务定位

InsightAgent 私域检索模块负责**私域 UGC 数据双通道证据召回**，产出标准化证据集合`list[EvidenceRecord]`，供给上层 LangGraph 维度路由、section_summary 章节生成，为 Host 裁判交叉研判提供可信原始素材。

两条召回通道：

1. MySQL 关键词模糊召回：字面关键词命中，依托业务热度分数排序；
2. Milvus BGE‑M3 混合向量召回：dense 稠密语义向量 + sparse 稀疏词法向量两路检索，RRF 排名融合，召回语义相似但是字面不匹配的舆情内容。

离线与在线严格隔离

1. 离线侧：读取 MySQL 四张舆情全量数据，BGE‑M3 批量生成 dense/sparse 向量，写入 Milvus 向量库；**在线 Web 任务绝对不允许执行批量文档向量化**；
2. 在线侧：用户 query 只做一次 query 向量化，执行 MySQL 关键词检索 + Milvus hybrid_search 混合向量检索；两路结果合并去重、过滤截断，输出标准证据集合。

### 1.2 模块目录结构

```
engines/
├── contracts/
│   └── evidence.py              # 全局证据契约：Engagement / EvidenceDocument / RetrievalMeta / EvidenceRecord / EvidenceContext
insight_agent/
├── tools/
│   ├── db_connection.py          # MySQL异步连接池管理器
│   ├── search_results.py         # 召回层内部私有容器 SearchResult / SearchHit
│   ├── sql.py                     # SQL语句：在线关键词检索SQL、离线全量读取SQL
│   ├── row_mapper.py              # MySQL行dict → EvidenceDocument映射工具
│   └── vector/
│       ├── embedder.py            # BGE‑M3编码器
│       └── builder.py              # Milvus集合Schema构建器
├── repositories/
│   ├── db_repository.py            # MySQL关键词在线检索仓储
│   ├── vector_repository.py       # Milvus混合检索+upsert写入仓储
│   └── sync/
│       ├── reader.py              # 离线同步：全量读取MySQL输出list[EvidenceDocument]
│       └── synchronizer.py         # 离线同步总协调器：MySQL→向量化→写入Milvus
├── sync_main.py                   # 离线同步脚本入口
└── agent.py                       # InsightAgent编排器调用入口
```

### 1.3 两条数据通路

```
【通路1 MySQL关键词召回】
四张舆情表 UNION ALL → 统一字段对齐 → 热度分排序LIMIT截断 → SearchResult → 映射EvidenceDocument

【通路2 Milvus向量混合召回】
离线脚本读取MySQL全量文档 → BGE‑M3生成dense/sparse向量 → upsert写入Milvus
在线任务：用户query向量化 → Milvus hybrid_search + RRFRanker → SearchHit列表 → 映射EvidenceDocument

两路结果进入hybrid_recall合并；基于doc_id业务去重；融合RRF+热度分数重排；截断Top‑N证据；输出list[EvidenceRecord]
```

## 2. MySQL 关键词召回业务规则

### 知识点 1：四张私域 UGC 业务表

| 数据表名               | 业务含义     |
| :--------------------- | :----------- |
| `douyin_aweme`         | 抖音主帖子   |
| `douyin_aweme_comment` | 抖音帖子评论 |
| `weibo_note`           | 微博笔记主帖 |
| `weibo_note_comment`   | 微博笔记评论 |

### 知识点 2：UNION ALL 合并多张表核心约束

1. 必须使用`UNION ALL`，严禁使用`UNION`
   - `UNION`：合并结果集之后执行全局全量去重；四张大 UGC 表千万级数据场景，全局 hash 去重，数据库 CPU 打满，查询超时；
   - `UNION ALL`：仅做结果集直接拼接，数据库层面不做任何去重；**重复文档交给上层业务代码，基于 doc_id 做业务去重，不要下压 SQL 层**。
2. **四张 SELECT 分支，字段数量、字段别名、输出顺序必须完全对齐**；评论表缺失分享、收藏、回复字段，直接填充常量`0 AS 字段名`保证语法合法。
3. 关键词匹配使用`LIKE :search_term`**参数绑定**；通配符`%`放在 params 参数值里面；**禁止 f‑string 字符串拼接用户输入，防范 SQL 注入漏洞**。
4. 排序规则
   - 第一优先级：`hotness_score DESC`热度分数从高到低；
   - 热度相同第二优先级：`published_at DESC`新发布内容优先；
   - 末尾`LIMIT :limit`截断返回 Top‑N，避免返回海量记录撑爆内存。

### 知识点 3：统一输出字段规范

> UNION ALL 强制约束：四张 SELECT 输出字段个数、别名、顺序严格一致。

| SQL 输出别名        | 字段类型   | 来源说明                                               | 映射 EvidenceDocument 字段 |
| :------------------ | :--------- | :----------------------------------------------------- | :------------------------- |
| `platform`          | 字符串常量 | SQL 硬编码`douyin`/`weibo`                             | platform                   |
| `source_table`      | 字符串常量 | SQL 硬编码表名字符串                                   | source_table               |
| `mysql_primary_key` | int        | 各表原生主键 id                                        | mysql_primary_key          |
| `title_or_content`  | varchar    | 主帖取 title，评论取 content；离线同步统一改为 content | content                    |
| `published_at`      | int        | 原始库 create_time 时间戳                              | published_at               |
| `eng_likes`         | float      | 点赞原始字段                                           | engagement["likes"]        |
| `eng_comments`      | float      | 评论数量；评论表缺失补 0                               | engagement["comments"]     |
| `eng_shares`        | float      | 分享数量；评论表缺失补 0                               | engagement["shares"]       |
| `eng_collects`      | float      | 收藏数量；评论表缺失补 0                               | engagement["collects"]     |
| `eng_replies`       | float      | 回复子评论；主帖表缺失补 0                             | engagement["replies"]      |
| `hotness_score`     | float      | SQL 内计算派生热度分                                   | hotness_score              |

字段分类

1. 常量字段：`platform`、`source_table`，SQL select 硬编码字符串，是生成`doc_id`的核心原料；
2. 原生物理字段：业务表真实存在 id、create_time、liked_count；
3. 派生计算字段：`hotness_score`，SQL 内部使用权重公式计算，数据表不存在该物理列；
4. 补齐常量字段：评论表缺失互动字段，`0 AS xxx`补齐，保证 UNION ALL 字段对齐。

> 在线 SQL 与离线 SQL 微小区别
>
> - 在线检索 SQL：主帖`title AS title_or_content`，评论`content AS title_or_content`；关键词检索匹配标题 / 评论正文；
> - 离线同步 SQL：全部统一别名`content`；全部正文文本给 BGE‑M3 做文档向量化；
> - 其余字段、补齐 0 逻辑完全一致。

### 知识点 4：热度权重业务规则

#### 业务背景

单纯点赞不能真实反映舆情传播讨论强度；点赞是最轻交互；分享、评论、回复、收藏代表更强传播、观点表达、深度讨论。直接简单累加互动数，低质高点赞内容会挤占高讨论舆情内容。

> 权重是**业务经验调参，不是数学公理**，上线后需要抽样评估召回效果迭代系数。

| 用户行为      | 权重 | 业务解释                     |
| :------------ | :--- | :--------------------------- |
| 分享 shares   | ×5   | 主动向外扩散，传播能力最强   |
| 评论 comments | ×4   | 公开表达观点，讨论强度高     |
| 回复 replies  | ×3   | 评论区二次对话，讨论深度     |
| 收藏 collects | ×2   | 用户认为内容具备留存参考价值 |
| 点赞 likes    | ×1   | 最轻量级认可，基础信号       |

两套计算公式

1. **主帖（douyin_aweme /weibo_note）**

```
hotness_score
= likes * 1
+ comments * 4
+ shares * 5
+ collects * 2
```

1. 评论记录（douyin_aweme_comment /weibo_note_comment）

   评论没有分享、收藏字段，仅统计点赞与子回复

```
hotness_score
= likes * 1
+ replies * 3
```

### 知识点 5：doc_id 复合全局唯一标识高频面试考点

#### 问题根源

四张业务表各自独立自增主键 id，不同表 id 会重复；

`douyin_aweme.id=100`抖音帖子；`weibo_note.id=100`微博帖子；原始数字 id 直接作为全局 ID 会出现文档 ID 冲突；去重、Milvus 主键、证据溯源全部错乱。

#### doc_id 设计

```
@property
def doc_id(self) -> str:
    return f"{self.platform}:{self.source_table}:{self.mysql_primary_key}"
```

示例：`douyin:douyin_aweme:12345`

#### doc_id 四大核心作用

1. **解决多表自增主键冲突，全局唯一标识单条证据文档**；
2. **hybrid_recall 两路召回结果业务去重**：MySQL 关键词召回、Milvus 向量召回完全可能命中同一条原始帖子，依靠 doc_id 判断是否为同一篇文档，做业务去重；
3. **Milvus 向量库主键**，用于 upsert 增量同步文档；
4. **跨 Agent 证据唯一识别**：Insight 私域证据、后续 Media 公域证据，Host 裁判 Agent 读取 evidence.json，依靠 doc_id 识别证据实体，做证据比对、冲突观点识别。

> doc_id 是`@property`运行时动态拼接，不需要数据库、Milvus 额外冗余存储；前提：`platform`、`source_table`、`mysql_primary_key`三个字段必须完整。

## 3. 全局证据契约模型

### 知识点 6：证据实体分层，区分不变本体与可变召回元数据

> 核心思想：**文档本体 EvidenceDocument 是固定不变；一次检索产生的分数、命中 query 属于可变召回元数据 RetrievalMeta；二者组合得到流水线标准 EvidenceRecord**。

表格

| 实体类             | 文件位置                                | 定位                                                         | 生命周期                                             |
| :----------------- | :-------------------------------------- | :----------------------------------------------------------- | :--------------------------------------------------- |
| `EvidenceDocument` | `engines/contracts/evidence.py`         | **不变文档本体**：帖子评论固有的原始素材；不会随检索变化     | MySQL/Milvus 读出即生成，贯穿召回全流程              |
| `RetrievalMeta`    | `engines/contracts/evidence.py`         | **可变召回元数据**：单次检索命中 query、各个通道分数；同一篇文档多次检索元数据不一样 | hybrid_recall 两路合并阶段生成                       |
| `EvidenceRecord`   | `engines/contracts/evidence.py`         | **流水线标准证据 = EvidenceDocument + RetrievalMeta**；全系统统一证据契约 | 合并完成生成；LLM 分析、Host 裁判全程流转            |
| `SearchResult`     | `insight_agent/tools/search_results.py` | 召回仓储私有容器：MySQL 关键词召回输出集合                   | db_repository 输出；合并之后直接销毁，不向外暴露     |
| `SearchHit`        | `insight_agent/tools/search_results.py` | 召回仓储私有容器：Milvus 单条向量命中，携带 RRF 分数         | vector_repository 输出；合并之后直接销毁             |
| `EvidenceContext`  | `engines/contracts/evidence.py`         | LLM Prompt 临时内存对象，把证据列表渲染为大模型可读文本      | 五维分析阶段构建；LLM 调用完成立刻销毁，不持久化磁盘 |

#### 核心模型重点说明

1. `EvidenceDocument`：只存文档固有属性`platform`、`source_table`、`mysql_primary_key`、`content`、`published_at`、互动 engagement、`hotness_score`；**不保存本次检索得分、命中 query**，这些属于可变信息放到`RetrievalMeta`。
2. `RetrievalMeta`：`matched_queries`本次检索命中 query 列表；`channel_scores`字典保存不同召回通道分数：db_call (MySQL 热度分) /semantic_recall (Milvus‑RRF 融合分)。
3. `EvidenceRecord`：流水线全程流转标准对象；`record.document`不变本体，`record.retrieval`本次检索可变元数据；`record.id`快捷属性直接返回`document.doc_id`。
4. `EvidenceContext`：**临时 Prompt 渲染对象，不写入磁盘**；把`list[EvidenceRecord]`批量格式化，加上`[证据1][证据2]`编号，截断超长正文，组装可以直接丢给 LLM 的 prompt 文本；`max_rendered`控制送入 LLM 证据数量，防止上下文窗口溢出。

证据渲染规范

> - 证据编号从 1 开始，不要从 0；LLM 引用证据编号`[证据1]`；
>- 单条证据正文做截断保护，避免单条超长文本撑爆 prompt；
> - 输出字段包含：平台、来源表、命中查询、内容、发布时间、热度、互动数据。

## 4. Milvus+BGE‑M3 混合向量召回

### 知识点 7：BGE‑M3 模型 dense/sparse 双向量

BGE‑M3 可以同时输出两类向量：

1. **dense 稠密向量**：捕捉语义相似度；语义相近但是字面文字不一样的内容可以召回；适合语义类舆情查询；
2. **sparse 稀疏向量**：捕捉关键词词法匹配；精准命中字面关键词；和传统关键词检索能力互补。

> 业务收益：dense+sparse 两路同时检索，同时兼顾**语义相似召回**和**关键词字面精准命中**，比单一种类向量召回效果更好。

### 知识点 8：RRF Reciprocal‑Rank‑Fusion 排名融合面试必考题

1. 问题：dense 向量相似度分数、sparse 向量分数，两套向量空间，**分数值域完全不一样，绝对不能直接把分数算术相加融合，结果会失真**。
2. RRF 核心原理：**放弃原始绝对分数；只依赖文档在每一路召回结果里面的排名位置做融合打分**，不关心原始分数大小。
3. Milvus `hybrid_search()` + `RRFRanker`内置实现 RRF 排名融合。

> 高频面试提问：为什么 dense/sparse 两路召回不能直接相加分数？
>
> 回答：dense、sparse 属于两套完全不同向量空间，分数值域没有可比性，直接相加会让某一路结果完全压制另一路；RRF 基于排名位置做融合，规避值域不一致问题。

### 知识点 9：Milvus 仓储层 vector_repository

1. 读取 query 的 dense/sparse 向量；
2. 调用 milvus hybrid_search，使用 RRFRanker 融合两路召回结果；
3. 返回`list[SearchHit]`；SearchHit 里面存储 RRF 融合分数、doc_id；再根据 doc_id 回查 MySQL 补齐完整文档本体，映射生成`EvidenceDocument`。

> 注意：Milvus 向量库只存向量 + doc_id 主键；**完整文本正文不存 Milvus**，向量库只负责检索，完整业务文本来自 MySQL，减少向量库存储压力。

## 5. 两路召回结果合并 hybrid_recall

### 知识点 11：hybrid_recall 合并流程

输入：

1. MySQL 关键词召回输出`SearchResult`；
2. Milvus 混合向量召回输出`list[SearchHit]`；

执行步骤

1. 将两路结果全部映射转换为`list[EvidenceRecord]`；
2. **基于 doc_id 做业务去重**：同一 doc_id 出现多次，保留两路里面分数更高的一条记录；
3. 融合 MySQL 热度分、Milvus RRF 排名分，生成综合排序；
4. 全局 LIMIT 截断 Top‑N 证据集合，避免证据数量过大，后续 LLM prompt 上下文溢出；
5. 输出标准化`list[EvidenceRecord]`给上层 LangGraph 证据清洗重排、维度路由节点。

> 去重逻辑放在业务代码层，不要下压 MySQL/Milvus 数据库层；数据库只做原始数据检索。

## 6. 证据 Prompt 上下文构建 EvidenceContext

### 知识点 12：证据渲染规则

1. 对`list[EvidenceRecord]`切片取 Top‑N，控制送入 LLM 最大证据条数，防止 prompt 超长；
2. 逐条调用`_render_evidence_record()`，生成带`[证据1]`、`[证据2]`编号的文本块；
3. 单条证据正文执行`_truncate_content()`截断，防止单条证据文本过长；
4. 拼接全部证据文本，组装`EvidenceContext`对象；`retrieval_text`保存用户原始 query；`evidence_text`是全部格式化证据文本；
5. 该对象**只是内存临时对象，不会写入磁盘**；传给 PromptTemplate 渲染，作为 section_summary 章节生成 LLM 调用输入。

> 业务约束：证据先行原则；后续 LLM 生成章节，必须引用证据编号`[证据1]`；禁止凭空编造事实；证据不足要输出证据缺口。

## 7. 完整 InsightAgent 召回全链路总流程

```
离线阶段（sync_main.py离线脚本）
MySQL四张UGC表全量读取 → 生成EvidenceDocument → BGE‑M3批量生成dense/sparse向量 → Milvus upsert写入(doc_id + 双向量)

在线任务阶段
1. 用户query传入InsightAgent
2. 并行执行双通道召回
    A MySQL关键词UNION ALL检索 → SearchResult → EvidenceRecord
    B query做BGE‑M3向量化 → Milvus hybrid_search(RRFRanker) → SearchHit回查MySQL补全文本 → EvidenceRecord
3. hybrid_recall合并两路证据集合；doc_id业务去重；综合分数重排；截断Top‑N证据
4. 证据清洗重排节点：过滤极低质量证据、过滤无效噪声
5. 维度路由节点：把证据集合分发到五个业务维度
6. 每个维度：build_evidence_context渲染维度专属证据Prompt上下文
7. section_summary章节生成：LLM基于带编号证据生成该维度章节正文；强制引用证据编号；证据不足输出证据缺口
8. 章节、evidences.json产物落盘var/task_id/insight
9. publish SECTION_READY(task_id,section_key,role=insight)事件
```

## 8. 第三天课后自测题

1. InsightAgent 双通道召回分别是什么？各自适合什么场景？离线同步脚本和在线 Web 任务为什么要严格隔离？在线为什么禁止批量文档 Embedding？
2. MySQL 四张 UGC 表合并为什么必须`UNION ALL`不能`UNION`？四张 SELECT 分支必须遵守什么字段对齐规则？缺失互动字段如何处理？SQL 如何防止 SQL 注入？
3. 热度权重设计思路；分享、评论、回复、收藏、点赞权重为什么不一样？两套公式主帖和评论的区别？
4. 为什么需要`doc_id`复合全局 ID？写出格式；doc_id 四个业务作用是什么？如果直接使用 MySQL 自增 id 会出现什么 BUG？
5. `EvidenceDocument`、`RetrievalMeta`、`EvidenceRecord`三者职责区别；为什么要把文档本体和召回元数据拆分开？
6. BGE‑M3 的 dense 稠密向量、sparse 稀疏向量分别代表什么信息？混合召回收益是什么？
7. RRF 排名融合原理；为什么 dense/sparse 两路召回分数不能直接算术相加？直接相加会出现什么问题？
8. Milvus 里面为什么只存储向量 + doc_id，不存储完整帖子正文文本？
9. hybrid_recall 合并两路召回结果，去重依据是什么？为什么业务去重放在业务层而不是数据库层？
10. `EvidenceContext`是什么对象，持久化吗？证据渲染有哪些保护规则：证据编号、单条截断、最大证据条数，目的是什么？
11. 证据先行原则：LLM 生成章节的时候对证据引用有什么硬性业务约束？