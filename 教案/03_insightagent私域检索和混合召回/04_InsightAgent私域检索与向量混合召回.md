# 04 InsightAgent 私域检索与向量混合召回

## 1. 章节目标和介绍

InsightAgent 私域检索模块，完成**私域 UGC 数据双通道证据召回**，产出标准化证据集合，为后续 LLM 五维分析、Host 裁判交叉研判提供可信原始素材。

1. 离线侧：实现 MySQL 四张舆情表全量读取，完成文档向量化，增量 / 全量写入 Milvus 向量库；**在线 Web 任务禁止执行批量文档向量化**。
2. 在线侧：提供两套召回能力
   - MySQL 关键词模糊召回：命中字面关键词，依托热度分数做排序；[后续可以切换成其他数据源]
   - Milvus BGE‑M3 混合向量召回：dense 语义 + sparse 词法两路，RRF 排名融合，召回语义相似内容；
3. 统一数据契约：MySQL、Milvus 查询结果全部映射为`EvidenceDocument`；再组装可变召回元数据`RetrievalMeta`，生成流水线标准`EvidenceRecord`；

**模块目录总览**

```python
engines/
├── contracts/
│   └── evidence.py              # 全局证据契约：Engagement / EvidenceDocument / RetrievalMeta / EvidenceRecord / EvidenceContext 全部在此
insight_agent/
├── tools/
│   ├── db_connection.py          # MySQL异步连接池管理器（工具底座，直接复用）
│   ├── search_results.py         # 仓储层容器模型 SearchResult / SearchHit（仅召回层内部流转）
│   ├── sql.py                     # SQL语句：在线关键词检索SQL、离线全量读取SQL
│   ├── row_mapper.py              # 公共映射工具：MySQL行dict → EvidenceDocument，消除重复代码
│   └── vector/
│       ├── embedder.py            # BGE‑M3编码器（工具底座，直接复用）
│       └── builder.py              # Milvus集合Schema构建器（工具底座，直接复用）
├── repositories/
│   ├── db_repository.py            # MySQL关键词在线检索仓储【业务仓储，动手实现】
│   ├── vector_repository.py       # Milvus混合检索+upsert写入仓储【业务仓储，动手实现】
│   └── sync/
│       ├── __init__.py
│       ├── reader.py              # 离线同步：全量读取MySQL，输出list[EvidenceDocument]
│       └── synchronizer.py         # 离线同步总协调器：MySQL→向量化→写入Milvus
├── sync_main.py                   # 离线同步脚本入口
└── agent.py                       # InsightAgent编排器调用入口（后续章节实现）
```

**任务目标**

1. **MySQL 关键词检索**：对 `douyin_aweme`、`douyin_aweme_comment`、`weibo_note`、`weibo_note_comment` 四张舆情表做关键词 `LIKE` 模糊匹配，按热度、发布时间排序返回文档。
2. **Milvus 向量混合检索**：BGE‑M3 生成 dense/sparse 向量，`hybrid_search` + `RRFRanker` 实现语义召回。
3. **离线同步能力**：Milvus 不会自动拿到 MySQL 数据；需要离线脚本把 MySQL 全量数据读取、向量化、写入 Milvus。**禁止在线上 HTTP 请求做全量同步**。
4. **统一数据契约**：MySQL 查询结果、Milvus 查询结果全部归一化为 `EvidenceDocument`，上层 Agent 不需要感知底层数据源。

当前工具层有两条独立路径：

```text
MySQL 关键词检索
    四张舆情表 UNION ALL
    统一字段并按热度、发布时间排序
    返回 SearchResult[EvidenceDocument]

Milvus 向量检索
    从 MySQL 全量读取四张表
    BGE-M3 生成 dense / sparse 向量
    Milvus hybrid_search + RRFRanker
    返回 list[SearchHit]
```

## 2. MySQL 搜索范围、热度权重业务规则

### 2.1 MySQL 检索覆盖数据表

MySQL 关键词检索一次性覆盖 4 张私域舆情业务表，覆盖抖音、微博的主帖与评论数据：

| 数据表名               | 业务含义     |
| :--------------------- | :----------- |
| `douyin_aweme`         | 抖音主帖子   |
| `douyin_aweme_comment` | 抖音帖子评论 |
| `weibo_note`           | 微博笔记主帖 |
| `weibo_note_comment`   | 微博笔记评论 |

**查询实现要点**

1. **使用 `UNION ALL` 合并四张表结果，禁止使用 `UNION`**

   - `UNION`：会执行**全局全量去重**，四张大表合并场景性能开销巨大；
   - `UNION ALL`：只做结果拼接，**数据库层不去重**；重复文档交给上层`hybrid_recall`模块，基于业务主键`doc_id`做业务去重；

   > 核心原则：数据库只负责原始数据检索；**业务层面的去重逻辑放在业务代码层，不要下压到 SQL 层**，兼顾性能与可控性。

2. **每一条 SELECT 分支字段别名、字段数量、字段顺序必须完全对齐**

   - 四张表字段不完全一样（例如评论表没有分享、收藏字段）；
   - 缺失字段直接填充常量`0`，保证`UNION ALL`语法不报错，上层代码可以统一读取字段。

3. **关键词匹配：`LIKE :search_term` 参数绑定，禁止字符串拼接 SQL**

   - 通配符`%`放在**params 参数值里面**，不要写在 SQL 文本中；
   - 严禁使用 f‑string 把用户输入直接拼接到 SQL 语句，防范 SQL 注入漏洞。

4. **排序规则**

   - 第一优先级：`hotness_score DESC` 热度分数从高到低；
   - 热度分数相同时，第二优先级：`published_at DESC`，新发布内容优先；
   - 末尾`LIMIT :limit`截断返回 Top‑N 条结果，避免返回海量数据撑爆内存。

### 2.2 表查询字段说明

#### 2.2.1 通用字段映射总览（四张表统一输出字段）

> **UNION‑ALL 强制约束：4 个 SELECT 分支输出的字段个数、别名顺序必须严格一致**。
>
> 下面是每一条 SELECT 语句统一向外输出的全部字段列表，在线 SQL、离线同步 SQL 都遵守这套输出规范

| SQL 输出别名        | 字段类型   | 来源说明                                                     | 映射到 EvidenceDocument 字段                  |
| :------------------ | :--------- | :----------------------------------------------------------- | :-------------------------------------------- |
| `platform`          | 字符串常量 | SQL 硬编码常量：`'douyin'` / `'weibo'`                       | `platform`                                    |
| `source_table`      | 字符串常量 | SQL 硬编码表名字符串，如`'douyin_aweme'`                     | `source_table`                                |
| `mysql_primary_key` | int        | 各表原生主键`id`                                             | `mysql_primary_key`                           |
| `title_or_content`  | varchar    | **在线关键词检索 SQL**使用：主帖取 title，评论取 content；离线全量 SQL 别名改为`content` | `content`                                     |
| `published_at`      | int        | 原始库`create_time`时间戳                                    | `published_at`（datetime.fromtimestamp 转换） |
| `eng_likes`         | float      | 各表点赞原始字段                                             | `engagement["likes"]`                         |
| `eng_comments`      | float      | 评论数量；评论表无此字段，填充常量`0`                        | `engagement["comments"]`                      |
| `eng_shares`        | float      | 分享数量；评论表无此字段，填充常量`0`                        | `engagement["shares"]`                        |
| `eng_collects`      | float      | 收藏数量；评论表无此字段，填充常量`0`                        | `engagement["collects"]`                      |
| `eng_replies`       | float      | 回复子评论数量；主帖表无此字段，填充常量`0`                  | `engagement["replies"]`                       |
| `hotness_score`     | float      | **SQL 内计算派生字段**，根据互动字段套用权重公式计算         | `hotness_score`                               |

重要区分：

1. **常量字段**：`platform`、`source_table`不是数据库表里存在的列，是 SQL SELECT 里面写死字符串常量，用来标记这条记录来自哪个平台、哪张表；**这是后面生成 doc_id 的关键原料！**
2. **原生物理字段**：`id`、`create_time`、`liked_count`、`comment_count`等，是业务 MySQL 表真实存在的列；
3. **派生计算字段**：`hotness_score`，SQL 内部直接使用权重公式计算得出，数据表没有该物理列；
4. **补齐常量字段**：部分表不存在的互动字段（例如评论表没有 shares、collects），SELECT 分支直接写`0 AS eng_shares`，保证 UNION‑ALL 字段对齐。

在线 SQL(直接查询) vs 离线 SQL(同步milvus) 微小差异

- 在线`db_sql_statement()`：主帖取`title AS title_or_content`，评论取`content AS title_or_content`；因为抖音主帖检索是匹配标题；
- 离线`vector_sql_statement()`：全部统一别名`content`；因为离线同步全部需要抽取正文文本给 BGE‑M3 向量化；
- 两套 SQL 其余字段、别名、补齐 0 的逻辑完全一模一样。

#### 2.3.2 四张业务表逐表字段拆解

##### 表 1：`douyin_aweme`｜抖音主帖子表

> 业务含义：抖音短视频主帖记录，一条代表一条短视频。
>
> 主帖：具备完整互动字段：点赞、评论、分享、收藏；没有子回复 replies 字段。

**在线检索 SQL 分支（db_sql_statement）**

```sql
SELECT
    'douyin' AS platform,
    'douyin_aweme' AS source_table,
    id AS mysql_primary_key,
    title AS title_or_content,
    create_time AS published_at,
    liked_count AS eng_likes,
    comment_count AS eng_comments,
    share_count AS eng_shares,
    collected_count AS eng_collects,
    0 AS eng_replies, -- 主帖没有评论回复replies字段，补齐常量0，对齐UNION ALL
    liked_count + comment_count * 4 + share_count * 5 + collected_count * 2 AS hotness_score
FROM douyin_aweme
WHERE title LIKE :search_term
```

| SQL 输出别名      | 本表原始物理字段     | 说明                                                         |
| :---------------- | :------------------- | :----------------------------------------------------------- |
| platform          | 常量`'douyin'`       | 标记平台                                                     |
| source_table      | 常量`'douyin_aweme'` | 标记来源表                                                   |
| mysql_primary_key | `id`                 | 抖音 aweme 主键                                              |
| title_or_content  | `title`              | 短视频标题，关键词检索匹配标题                               |
| published_at      | `create_time`        | 记录创建时间戳                                               |
| eng_likes         | `liked_count`        | 短视频点赞数                                                 |
| eng_comments      | `comment_count`      | 短视频总评论数                                               |
| eng_shares        | `share_count`        | 短视频分享数                                                 |
| eng_collects      | `collected_count`    | 短视频收藏数                                                 |
| eng_replies       | 常量`0`              | **主帖表没有子评论回复字段，补齐 0**                         |
| hotness_score     | 计算派生             | 主帖权重公式：`likes*1 + comments*4 + shares*5 + collects*2` |

> 离线同步 SQL 分支：仅仅把`title AS title_or_content`改为`title AS content`；其余字段完全不变。

##### 表 2：`douyin_aweme_comment`｜抖音短视频评论表

> 业务含义：抖音短视频下面的评论，一条代表一条评论；
>
> 评论表特点：**没有分享、收藏字段；拥有点赞 + 子回复数量`sub_comment_count`**。

**在线检索 SQL 分支**

```sql
SELECT
    'douyin' AS platform,
    'douyin_aweme_comment' AS source_table,
    id AS mysql_primary_key,
    content AS title_or_content,
    create_time AS published_at,
    like_count AS eng_likes,
    0 AS eng_comments,   -- 评论本身没有评论字段，补齐0
    0 AS eng_shares,      -- 评论没有分享字段，补齐0
    0 AS eng_collects,    -- 评论没有收藏字段，补齐0
    sub_comment_count AS eng_replies,
    like_count + sub_comment_count * 3 AS hotness_score
FROM douyin_aweme_comment
WHERE content LIKE :search_term
```

| SQL 输出别名      | 本表原始物理字段             | 说明                                           |
| :---------------- | :--------------------------- | :--------------------------------------------- |
| platform          | 常量`'douyin'`               | 标记平台                                       |
| source_table      | 常量`'douyin_aweme_comment'` | 标记来源表                                     |
| mysql_primary_key | `id`                         | 评论主键 ID                                    |
| title_or_content  | `content`                    | 评论正文，关键词检索匹配评论内容               |
| published_at      | `create_time`                | 评论创建时间戳                                 |
| eng_likes         | `like_count`                 | 这条评论的点赞数                               |
| eng_comments      | 常量`0`                      | 评论本身不存在 “对评论的评论总数” 字段，补齐 0 |
| eng_shares        | 常量`0`                      | **评论没有分享行为，补齐常量 0**               |
| eng_collects      | 常量`0`                      | **评论没有收藏行为，补齐常量 0**               |
| eng_replies       | `sub_comment_count`          | 该评论下面的子回复数量                         |
| hotness_score     | 计算派生                     | 评论权重公式：`likes*1 + replies*3`            |

> 离线同步 SQL：`content AS title_or_content`改为`content AS content`；其余完全一致。

##### 表 3：`weibo_note`｜微博笔记主帖表

> 业务含义：微博博文主帖记录；主帖拥有点赞、评论、转发（对应 shares）；无 replies 子回复字段。

**在线检索 SQL 分支**

```sql
SELECT
    'weibo' AS platform,
    'weibo_note' AS source_table,
    id AS mysql_primary_key,
    content AS title_or_content,
    create_time AS published_at,
    liked_count AS eng_likes,
    comments_count AS eng_comments,
    shared_count AS eng_shares,
    0 AS eng_collects,  -- 微博笔记表没有收藏统计字段，补齐0
    0 AS eng_replies,   -- 主帖没有子回复字段，补齐0
    liked_count + comments_count * 4 + shared_count * 5 AS hotness_score
FROM weibo_note
WHERE content LIKE :search_term
```

| SQL 输出别名      | 本表原始物理字段   | 说明                                                         |
| :---------------- | :----------------- | :----------------------------------------------------------- |
| platform          | 常量`'weibo'`      | 标记平台                                                     |
| source_table      | 常量`'weibo_note'` | 标记来源表                                                   |
| mysql_primary_key | `id`               | 微博笔记主键                                                 |
| title_or_content  | `content`          | 微博博文正文，关键词匹配正文                                 |
| published_at      | `create_time`      | 博文发布时间戳                                               |
| eng_likes         | `liked_count`      | 博文点赞数                                                   |
| eng_comments      | `comments_count`   | 博文评论总数                                                 |
| eng_shares        | `shared_count`     | 博文转发数，映射为 shares 分享权重                           |
| eng_collects      | 常量`0`            | 当前业务库未采集微博收藏字段，补齐 0                         |
| eng_replies       | 常量`0`            | 主帖无评论子回复字段，补齐 0                                 |
| hotness_score     | 计算派生           | 主帖权重公式：`likes*1 + comments*4 + shares*5 + collects*2`，collects=0 |

##### 表 4：`weibo_note_comment`｜微博笔记评论表

> 业务含义：微博博文下面的评论记录；评论只有点赞、子回复；**无分享、收藏字段**。

**在线检索 SQL 分支**

```
SELECT
    'weibo' AS platform,
    'weibo_note_comment' AS source_table,
    id AS mysql_primary_key,
    content AS title_or_content,
    create_time AS published_at,
    comment_like_count AS eng_likes,
    0 AS eng_comments,   -- 评论无评论统计，补齐0
    0 AS eng_shares,      -- 评论无分享，补齐0
    0 AS eng_collects,    -- 评论无收藏，补齐0
    sub_comment_count AS eng_replies,
    comment_like_count + sub_comment_count * 3 AS hotness_score
FROM weibo_note_comment
WHERE content LIKE :search_term
```

| SQL 输出别名      | 本表原始物理字段           | 说明                                |
| :---------------- | :------------------------- | :---------------------------------- |
| platform          | 常量`'weibo'`              | 标记平台                            |
| source_table      | 常量`'weibo_note_comment'` | 标记来源表                          |
| mysql_primary_key | `id`                       | 评论主键                            |
| title_or_content  | `content`                  | 评论正文，关键词检索匹配评论内容    |
| published_at      | `create_time`              | 评论发布时间戳                      |
| eng_likes         | `comment_like_count`       | 评论点赞数量                        |
| eng_comments      | 常量`0`                    | 评论没有二级评论总数字段            |
| eng_shares        | 常量`0`                    | 评论不存在分享行为，补齐 0          |
| eng_collects      | 常量`0`                    | 评论不存在收藏行为，补齐 0          |
| eng_replies       | `sub_comment_count`        | 该评论下子回复数量                  |
| hotness_score     | 计算派生                   | 评论权重公式：`likes*1 + replies*3` |

### 2.3 热度权重业务规则

> **业务背景**
>
> hotness_score单纯直接累加点赞数会出现业务偏差：点赞是最低成本的交互行为，随手即可点击；而**分享、评论、回复、收藏代表用户更强的观点表达、传播、深度讨论行为**。
>
> 如果直接简单相加全部互动数字，会出现：低质量但是点赞极高的内容，把真正高讨论度、高传播价值的舆情内容挤到列表底部。

> 重要说明：这套权重是**业务经验假设，不是数学公理**。上线之后需要人工抽样评估召回效果，持续迭代调参，不是写死永远不变。

**权重系数定义表**

| 用户行为      | 权重 | 业务解释                       |
| :------------ | :--- | :----------------------------- |
| 分享 shares   | ×5   | 主动向外扩散内容，传播能力最强 |
| 评论 comments | ×4   | 公开表达观点，代表讨论强度     |
| 回复 replies  | ×3   | 评论区二次对话，代表讨论深度   |
| 收藏 collects | ×2   | 用户认为内容具备留存参考价值   |
| 点赞 likes    | ×1   | 最轻量级认可，基础信号         |

**两套热度计算公式**

① 主帖记录（`douyin_aweme` / `weibo_note`）

主帖拥有点赞、评论、分享、收藏完整指标

```
hotness_score
= likes * 1
+ comments * 4
+ shares * 5
+ collects * 2
```

② 评论记录（`douyin_aweme_comment` / `weibo_note_comment`）

评论数据没有分享、收藏字段，只统计点赞 + 回复

```
hotness_score
= likes * 1
+ replies * 3
```

### 2.4 引出问题：多表数据，主键冲突怎么办？

思考：四张表各自都有自增`id`主键！

- `douyin_aweme.id=100`（抖音帖子）
- `weibo_note.id=100`（微博帖子）

两张完全不同业务文档，**MySQL 自增主键数字完全重复**！

如果我们直接拿原始`mysql_primary_key`当做全局唯一 ID，会发生文档 ID 冲突，后续去重、Milvus 主键、证据关联全部错乱。

解决方案：**封装`doc_id`复合全局唯一标识，也就是`EvidenceDocument`里面的 property 属性**。

```python
@property
def doc_id(self) -> str:
	"""
	生成全局唯一文档ID
	格式：平台:表名:主键，解决多表之间id冲突问题
	"""
	return f"{self.platform}:{self.source_table}:{self.mysql_primary_key}"
```

除此之外,还有两个其他作用:

1. MySQL 关键词召回、Milvus 向量召回**完全可能命中同一篇原始帖子**；

   `hybrid_recall`合并两路结果的时候，**依靠`doc_id`判断是不是同一篇文档，做业务去重!**

2. **跨 Agent 统一证据识别，给 Host 裁判 Agent 使用**

   InsightAgent 私域、后续 MediaAgent 公域，全部使用统一契约；Host 裁判 Agent 读取两边`evidence.json`，通过`doc_id`识别证据实体，做证据配对、冲突观点比对。

`doc_id`是`@property`属性，运行时动态拼接生成，数据库 / Milvus 存储字段直接保存这个字符串，不需要额外冗余存储一份字段；

源头数据`platform`、`source_table`、`mysql_primary_key`三者必须完整，否则 doc_id 生成会出错。

## 3. 全链路实体模型详解

| 实体类             | 文件位置                                | 定位                                                         | 生命周期                                                     |
| ------------------ | --------------------------------------- | ------------------------------------------------------------ | ------------------------------------------------------------ |
| `EvidenceDocument` | `engines/contracts/evidence.py`         | **不变文档本体**：帖子 / 评论固有的原始素材信息              | MySQL/Milvus 读出即生成，贯穿召回全流程                      |
| `RetrievalMeta`    | `engines/contracts/evidence.py`         | **可变召回元数据**：单次检索产生的分数、命中查询词；同一篇文档多次检索该部分会变化 | `hybrid_recall`两路合并阶段生成                              |
| `EvidenceRecord`   | `engines/contracts/evidence.py`         | **流水线标准证据 = EvidenceDocument + RetrievalMeta**，Insight/Media/HostAgent 全系统统一契约 | 合并完成生成，LLM 分析、Host 裁判全程使用                    |
| `SearchResult`     | `insight_agent/tools/search_results.py` | 仓储私有容器：MySQL 关键词召回返回集合                       | db_repository 输出，`hybrid_recall`输入，合并之后直接丢弃    |
| `SearchHit`        | `insight_agent/tools/search_results.py` | 仓储私有容器：Milvus 单条向量命中（携带 RRF 排序分 + 文档本体） | vector_repository 输出，`hybrid_recall`输入，合并之后直接丢弃 |
| `EvidenceContext`  | `engines/contracts/evidence.py`         | LLM Prompt 渲染**临时内存对象**，把证据列表渲染为大模型可读文本 | 五维分析阶段构建，调用完 LLM 即销毁                          |

### 3.1 全局契约完整代码

位置: `engines/contracts/evidence.py`

```python
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class Engagement:
    """互动指标契约：点赞、评论、分享、收藏、回复"""
    likes: float
    comments: float
    shares: float
    collects: float
    replies: float


@dataclass(slots=True)
class EvidenceDocument:
    """
    文档本体：来自MySQL/Milvus归一化后的原始舆情文档。
    不变本体：同一篇帖子/评论，无论多少次检索，本体字段内容不会变化；
    不存放每次检索会变化的信息：比如本次检索命中分数、命中哪些query关键词；
    【可变的召回信息】放到独立的 RetrievalMeta。

    字段说明：
    platform: 平台，如 weibo / douyin
    source_table: 来源数据库表名
    mysql_primary_key: mysql数据表原始自增主键
    content: 帖子/评论正文内容
    published_at: 发布时间datetime对象
    engagement: 互动指标字典，key对应Engagement字段
    hotness_score: SQL计算得到的业务热度分数
    url / title / source_name: 预留字段，后续MediaAgent公域爬虫产出文档本体使用
    """
    platform: str                # 平台，如 weibo / douyin
    source_table: str            # 来源数据库表名
    mysql_primary_key: int       # mysql数据表主键 / 也代表网络数据的唯一标识
    content: str                 # 帖子/评论正文内容
    published_at: datetime       # 发布时间
    engagement: dict[str, float] = field(default_factory=dict)  # 互动数据字典
    hotness_score: float = 0.0   # 热度分值

    # 添加网络查询的数据参数[后续media_agent会使用]
    # media_agent -> 数据
    url: str = ""
    title: str = ""
    source_name: str = ""

    @property
    def doc_id(self) -> str:
        """
        生成全局唯一文档ID
        格式：平台:表名:主键，解决多表之间id冲突问题

        作用：
        1. 解决多张业务表自增主键数字重复冲突；
        2. Milvus向量库主键，用于upsert增量更新；
        3. hybrid_recall两路召回结果基于doc_id做业务去重；
        4. Host裁判Agent跨Agent证据配对、冲突识别的唯一标识。
        """
        return f"{self.platform}:{self.source_table}:{self.mysql_primary_key}"

    
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    
    

@dataclass(slots=True)
class RetrievalMeta:
    """
    召回元数据 ,**每次检索会发生变化！**
    同一个EvidenceDocument文档，可以被多次检索命中，每次命中的查询词、分数不一样。

    matched_queries：触发这条记录命中的搜索词列表，支持多query召回场景，后续会做去重
    channel_scores：各个检索通道得分；key=通道名(db_call / semantic_recall)，value=对应通道分数
        - db_call通道：值为hotness_score业务热度分
        - semantic_recall通道：值为Milvus混合检索RRF融合排序分
    """
    matched_queries: list[str] = field(default_factory=list)  # 后续会去重复
    channel_scores: dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class EvidenceRecord:
    """
    流水线全程流转的证据对象
    =【不变文档本体 EvidenceDocument】 +【可变召回元信息 RetrievalMeta】
    全系统统一契约：InsightAgent、MediaAgent输出该对象；HostAgent读取evidence.json；LLM分析输入证据集合。
    """
    document: EvidenceDocument
    retrieval: RetrievalMeta = field(default_factory=RetrievalMeta)

    @property
    def id(self) -> str:
        """快捷获取全局唯一文档id，用于去重、映射、路由；直接复用document.doc_id"""
        return self.document.doc_id


# ===================== LLM渲染上下文（后续五维分析章节使用，本章仅占位 =====================
@dataclass(slots=True)
class EvidenceContext:
    """
    供 LLM 提示词使用的已渲染证据上下文。
    把原始证据对象，加工成可以直接塞进Prompt的纯文本容器。
    retrieval_text: 用户原始检索/研究query
    evidence_text: 多条证据格式化之后拼接完成的大文本，直接喂给大模型
    内存临时对象，**不做磁盘持久化**，仅在调用LLM的生命周期内有效。
    """
    retrieval_text: str = ""
    evidence_text: str = ""


def build_evidence_context(
        retrieval_text: str,
        records: list[EvidenceRecord],
        max_rendered: int,
) -> EvidenceContext:
    """
    统计命中数并渲染有限证据，构建 LLM 提示词上下文。
    :param retrieval_text: 用户原始查询词/研究主题
    :param records: 当前章节对应的全部证据对象列表
    :param max_rendered: 最多送入LLM的证据条数，防止prompt超长上下文溢出
    :return: EvidenceContext 封装好的上下文对象，输出给PromptTemplate使用
    """
    return EvidenceContext(
        retrieval_text=retrieval_text,
        # 切片取前N条证据，每一条渲染成文本块，用两个换行分隔多条证据
        evidence_text="\n\n".join(
            _render_evidence_records(records[:max_rendered])
        ),
    )


def _render_evidence_records(records: list[EvidenceRecord]) -> list[str]:
    """
    将证据记录渲染为带稳定编号的 LLM 文本块。
    :param records: 需要渲染的证据列表（已经经过max_rendered切片）
    :return: list[str] 每条证据对应一段字符串，外层再做join拼接
    """
    # enumerate start=1：证据编号从1开始，方便LLM引用证据序号，不要0
    return [
        _render_evidence_record(record, evidence_number)
        for evidence_number, record in enumerate(records, start=1)
    ]


def _render_evidence_record(record: EvidenceRecord, evidence_number: int) -> str:
    """
    单条证据 → 格式化可读文本块。
    输出样例：
    [证据 1]
    平台/检索提供方: douyin
    来源表/工具: douyin_aweme
    命中查询: 高考
    内容: xxxxx
    发布时间/抓取时间: 2026‑06‑07
    热度分: 12345.0
    互动数据: 点赞 100 / 评论 20 ...
    """
    document = record.document
    # 定义需要输出给LLM的字段：(展示标签, 取值)
    fields = (
        ("平台/检索提供方", document.platform),
        ("来源表/工具", document.source_table),
        ("命中查询", " / ".join(record.retrieval.matched_queries)),
        ("内容", _truncate_content(document.content)),
        ("发布时间/抓取时间", document.published_at),
        ("热度分", document.hotness_score),
        ("互动数据", _render_engagement(document.engagement))
    )
    lines = [f"[证据 {evidence_number}]"]
    # if value：过滤掉值为空/None的字段，不输出无用行
    lines.extend(f"{label}: {value}" for label, value in fields if value)
    return "\n".join(lines)


def _truncate_content(content: str, max_length: int = 3000) -> str:
    """
    对单条证据正文做截断保护，避免单条文本过长撑爆prompt。
    :param content: 原始舆情文本
    :param max_length: 单条证据最大字符上限
    :return: 原始文本或者截断+省略号
    """
    if len(content) <= max_length:
        return content
    return content[:max_length] + "..."


def _render_engagement(engagement: dict[str, Any]) -> str:
    """
    将互动数字字典，渲染成一行可读字符串给LLM。
    输出示例：点赞 2040392.0 / 评论 194848.0 / 转发 3644422.0 / 收藏 59823.0 / 回复 0.0
    """
    values = (
        ("点赞", engagement.get('likes')),
        ("评论", engagement.get('comments')),
        ("转发", engagement.get('shares')),
        ("收藏", engagement.get('collects')),
        ("回复", engagement.get('replies')),
    )
    return " / ".join(f"{label} {value}" for label, value in values)
```

### 3.2 仓储层私有容器 

位置: `insight_agent/tools/search_results.py`

> 重点：**该文件属于 InsightAgent 召回层内部工具，不属于全局契约；不会被 MediaAgent 复用**

```python
# insight_agent/tools/search_results.py
from dataclasses import dataclass, field
from typing import List
from engines.contracts.evidence import EvidenceDocument

# mysql结果
@dataclass(slots=True)
class SearchResult:
    """
    MySQL关键词召回结果集合【仓储私有容器】
    retrieval_channel: 来源通道标记，固定 db_call，标识这批文档来自MySQL关键词检索通道
    retrieval_results: 文档本体列表，内部存放EvidenceDocument
    MySQL关键词检索使用hotness_score做排序，没有每条记录独立的向量相似度分数，因此容器不携带单条score。
    仅在db_repository输出，hybrid_recall模块输入；合并之后该容器直接销毁，不向外透出、不持久化。
    """
    # 我们为啥没有分??? mysql就没有分 -> 自定义分
    retrieval_channel: str   # db_call
    retrieval_results: List[EvidenceDocument] = field(default_factory=list)

    # mysql => sql -> 100条 -> 1 SearchResult 对象 -> retrieval_channel | list 
    
	# hotness_score 
    
# milvus
@dataclass(slots=True)
class SearchHit:
    """
    Milvus向量检索单条命中记录【仓储私有容器】
    retrieval_score: Milvus hybrid_search返回RRF融合排序分数，**仅用于排序，不等于原始向量语义相似度**
    retrieval_channel: 来源通道标记，固定 semantic_recall，标识来自向量语义召回通道
    retrieval_document: Milvus还原出的文档本体EvidenceDocument
    仅vector_repository输出，hybrid_recall模块输入；两路合并完成之后容器销毁。
    """
    retrieval_score: float  # 查询相似度 distance 
    retrieval_channel: str  # semantic_recall
    retrieval_document: EvidenceDocument  # 单条查询结果
    
    # milvus -> 100条 -> 100 SearchHit 对象 -> retrieval_channel | retrieval_score | retrieval_document
```

## 4. 基础工具底座

> 定位：工具底座，提供数据库连接、SQL 语句、行映射工具、BGE‑M3 向量编码器、Milvus 集合 Schema 构建、召回私有容器模型。

### 4.1 MySQL 连接管理器 

位置: `insight_agent/tools/db_connection.py`

```python
"""MySQL 异步引擎与会话工厂的生命周期管理。
项目业务仓储、离线同步脚本：全部使用 get_async_session_factory() 获取会话工厂；
统一范式 async with session_factory() as session: 执行数据库操作；
业务代码禁止直接调用 engine.connect()裸连接；仅DDL迁移维护脚本可以使用。
"""
from typing import Optional
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from engines.contracts.settings import get_settings


class DataBaseConnectionManager:
    """封装 MySQL 异步引擎与会话工厂与释放
    核心设计：懒加载 + 全局单例连接池；禁止每个查询新建引擎，防止耗尽数据库连接。
    """
    def __init__(self) -> None:
        self._settings = get_settings()
        self._async_engine: Optional[AsyncEngine] = None
        self._async_session_factory: Optional[async_sessionmaker[AsyncSession]] = None

    def get_async_engine(self) -> AsyncEngine:
        if self._async_engine is None:
            self._async_engine = create_async_engine(
                url=self._build_db_url(),
                echo=False,
            )
        return self._async_engine

    def get_async_session_factory(self) -> async_sessionmaker[AsyncSession]:
        """
        业务代码统一入口，获取会话工厂；
        使用范式：
            factory = connection_manager.get_async_session_factory()
            async with factory() as session:
                await session.execute(...)
        每一次数据库操作，都新建独立session；上下文退出自动归还连接池。
        """
        if self._async_session_factory is None:
            self._async_session_factory = async_sessionmaker(
                self.get_async_engine(),
                expire_on_commit=False,
            )
        return self._async_session_factory

    async def dispose_engine(self) -> None:
        """优雅释放连接池；脚本结束、服务关闭调用，防止连接泄露"""
        self._async_session_factory = None
        if self._async_engine is not None:
            try:
                await self._async_engine.dispose()
            finally:
                self._async_engine = None

    def _build_db_url(self) -> URL:
        settings = get_settings()
        return URL.create(
            drivername="mysql+aiomysql",
            username=settings.DB_USER,
            password=settings.DB_PASSWORD,
            host=settings.DB_HOST,
            port=settings.DB_PORT,
            database=settings.DB_NAME,
        )


connection_manager = DataBaseConnectionManager()
```

知识点回顾:

1. **懒加载全局单例连接池**：程序启动不会立刻创建 DB 连接；第一次访问才实例化`AsyncEngine`；
2. `get_async_session_factory()`对外唯一标准入口；**所有业务、离线脚本全部从这里拿会话工厂**；
3. `expire_on_commit=False`：异步 SQLAlchemy 最佳实践；commit 之后不会自动把对象过期，避免再次访问字段触发二次查询；
4. 每一次数据库操作：`async with factory() as session:`；**每次新建独立 session；协程之间严禁共用同一个 session**；上下文退出自动归还连接池；
5. `dispose_engine()`：脚本结束、服务关闭主动释放连接池，防止事件循环关闭 GC 析构抛出警告；
6. 驱动使用`mysql+aiomysql`纯异步驱动，不能使用同步 mysql 驱动。

### 4.2 MySQL公共映射工具

位置:  `insight_agent/tools/row_mapper.py`

```python
"""
MySQL数据库行字典 → 全局契约 EvidenceDocument 公共映射工具
真实项目架构：取消中间仓储层DocumentRecord；数据库查询结果直接映射contracts层EvidenceDocument。
使用位置：
 1. DataBaseSearchRepository（在线MySQL关键词召回）
 2. DocumentRecordReader（离线同步脚本，全量读取MySQL）
"""
from dataclasses import fields
from datetime import datetime
from typing import Any

from engines.contracts.evidence import Engagement, EvidenceDocument


def map_db_row_to_evidence_document(row: dict[str, Any]) -> EvidenceDocument:
    """
    将MySQL UNION‑ALL查询返回的行字典，映射为全局契约 EvidenceDocument
    :param row: dict，数据库行字典，来自 result.mappings() 转换得到
    :return: EvidenceDocument 全局契约实体
    """
    # 反射组装互动指标字典，适配Engagement契约字段
    engage_dict = {
        field.name: float(row[f"eng_{field.name}"])
        for field in fields(Engagement)
    }

    return EvidenceDocument(
        platform=row["platform"],
        source_table=row["source_table"],
        mysql_primary_key=row["mysql_primary_key"],
        content=row.get("title_or_content") or row.get("content"),
        published_at=datetime.fromtimestamp(row["published_at"]),
        engagement=engage_dict,
        hotness_score=float(row["hotness_score"])
    )
```

知识点回顾:

1. 入参：`dict`行对象，是`result.mappings().all()`之后`dict(r)`转换而来；
2. 使用`dataclasses.fields(Engagement)`反射遍历互动指标字段；**新增互动字段只需要修改 Engagement 契约，映射逻辑不用手写硬编码**；
3. `content=row.get("title_or_content") or row.get("content")`：兼容两套 SQL 字段别名；在线 SQL 输出`title_or_content`，离线 SQL 输出`content`；一份 mapper 兼容两套 SQL 返回结果；
4. `published_at`数据库存储 unix 时间戳 int，转换为 Python datetime 对象，适配`EvidenceDocument`类型；

### 4.3 SQL 语句工具 

位置: `insight_agent/tools/sql.py`

> 两套 SQL：
>
> 1. `db_sql_statement()`：**在线业务关键词检索，带 WHERE LIKE 过滤；db_repository 调用**；
> 2. vector_sql_statement()：离线全量读取，不带 WHERE；仅 sync/reader 离线脚本调用；在线业务绝对禁止调用，会全表扫描打爆 DB。

```python
"""固定四表检索 SQL。
db_sql_statement：在线业务关键词查询，带WHERE LIKE过滤；
vector_sql_statement：离线同步全量读取，不带WHERE条件；
两张SQL所有SELECT分支字段顺序、字段名必须完全对齐，保证UNION ALL正常执行。
安全规范：使用text()+命名参数params；%通配符放在参数值，禁止f-string拼接用户输入SQL，防止注入。
"""
from sqlalchemy import text

#  mysql -> 关键字 -> 相关的数据 
def db_sql_statement():
    """MySQL关键词检索：带LIKE过滤，用于线上db_repository"""
    return text("""
        SELECT * FROM (
            SELECT 'douyin' AS platform, 'douyin_aweme' AS source_table, id AS mysql_primary_key, title AS title_or_content, create_time AS published_at,
                liked_count AS eng_likes, comment_count AS eng_comments, share_count AS eng_shares, collected_count AS eng_collects, 0 AS eng_replies,
                liked_count + comment_count * 4 + share_count * 5 + collected_count * 2 AS hotness_score
            FROM douyin_aweme WHERE title LIKE :search_term
            UNION ALL
            SELECT 'douyin' AS platform, 'douyin_aweme_comment' AS source_table, id AS mysql_primary_key, content AS title_or_content, create_time AS published_at,
                like_count AS eng_likes, 0 AS eng_comments, 0 AS eng_shares, 0 AS eng_collects, sub_comment_count AS eng_replies,
                like_count + sub_comment_count * 3 AS hotness_score
            FROM douyin_aweme_comment WHERE content LIKE :search_term
            UNION ALL
            SELECT 'weibo' AS platform, 'weibo_note' AS source_table, id AS mysql_primary_key, content AS title_or_content, create_time AS published_at,
                liked_count AS eng_likes, comments_count AS eng_comments, shared_count AS eng_shares, 0 AS eng_collects, 0 AS eng_replies,
                liked_count + comments_count * 4 + shared_count * 5 AS hotness_score
            FROM weibo_note WHERE content LIKE :search_term
            UNION ALL
            SELECT 'weibo' AS platform, 'weibo_note_comment' AS source_table, id AS mysql_primary_key, content AS title_or_content, create_time AS published_at,
                comment_like_count AS eng_likes, 0 AS eng_comments, 0 AS eng_shares, 0 AS eng_collects, sub_comment_count AS eng_replies,
                comment_like_count + sub_comment_count * 3 AS hotness_score
            FROM weibo_note_comment WHERE content LIKE :search_term
        ) AS db_call_candidates
        ORDER BY hotness_score DESC, published_at DESC
        LIMIT :limit
    """)

# mysql -> milvus
def vector_sql_statement():
    """全量同步读取SQL：不带WHERE条件，给sync/reader.py使用
    仅离线同步脚本调用；在线业务绝对禁止调用该SQL，会全表扫描打爆数据库。
    """
    return text("""
        SELECT 'douyin' AS platform, 'douyin_aweme' AS source_table, id AS mysql_primary_key, title AS content, create_time AS published_at,
            liked_count AS eng_likes, comment_count AS eng_comments, share_count AS eng_shares, collected_count AS eng_collects, 0 AS eng_replies,
            liked_count + comment_count * 4 + share_count * 5 + collected_count * 2 AS hotness_score
        FROM douyin_aweme
        UNION ALL
        SELECT 'douyin' AS platform, 'douyin_aweme_comment' AS source_table, id AS mysql_primary_key, content AS content, create_time AS published_at,
            like_count AS eng_likes, 0 AS eng_comments, 0 AS eng_shares, 0 AS eng_collects, sub_comment_count AS eng_replies,
            like_count + sub_comment_count * 3 AS hotness_score
        FROM douyin_aweme_comment
        UNION ALL
        SELECT 'weibo' AS platform, 'weibo_note' AS source_table, id AS mysql_primary_key, content AS content, create_time AS published_at,
            liked_count AS eng_likes, comments_count AS eng_comments, shared_count AS eng_shares, 0 AS eng_collects, 0 AS eng_replies,
            liked_count + comments_count * 4 + shared_count * 5 AS hotness_score
        FROM weibo_note
        UNION ALL
        SELECT 'weibo' AS platform, 'weibo_note_comment' AS source_table, id AS mysql_primary_key, content AS content, create_time AS published_at,
            comment_like_count AS eng_likes, 0 AS eng_comments, 0 AS eng_shares, 0 AS eng_collects, sub_comment_count AS eng_replies,
            comment_like_count + sub_comment_count * 3 AS hotness_score
        FROM weibo_note_comment
    """)
```

知识点回顾: 

1. `UNION ALL`而不是`UNION`；数据库层不做全局去重；业务去重交给`hybrid_recall`基于`doc_id`；
2. 每一条 SELECT 分支**强制输出常量`platform`、`source_table`**；这两个字段是生成`doc_id`的必要原料；
3. 缺失互动字段直接`0 AS eng_xxx`，满足 UNION‑ALL 字段对齐；
4. 在线 SQL：主帖`title AS title_or_content`，评论`content AS title_or_content`；离线 SQL 全部统一别名`content`；
5. 热度分数 hotness_score**SQL 内直接计算派生**；
6. 在线 SQL 末尾`ORDER BY hotness_score DESC, published_at DESC LIMIT :limit`；离线 SQL 无排序无 LIMIT；
7. 参数绑定：`LIKE :search_term`；`%`写在 params 字典值，**禁止 f-string 拼接用户输入，防御 SQL 注入**。

### 4.4 BGE‑M3嵌入式模型加载

位置: `insight_agent/tools/vector/embedder.py`

```python
"""BGE-M3 向量编码器：负责 Dense 与 Sparse 向量的生成
业务约束：
1. 该编码器主要给【离线同步脚本】批量文档向量化；
2. 在线检索任务，**仅对用户输入query做少量向量化，禁止批量文档向量化**；
3. @cached_property保证模型全局只加载一次，避免重复加载大模型耗尽内存。
"""
from functools import cached_property
from typing import Iterable
from FlagEmbedding import BGEM3FlagModel
from engines.contracts.settings import get_settings


def _normalize_sparse_vector(sparse_vector: dict) -> dict[int, float]:
    """将BGE-M3输出的sparse字典key从str转int，适配Milvus SPARSE_FLOAT_VECTOR字段要求"""
    return {
        int(token_id): float(weight)
        for token_id, weight in sparse_vector.items()
    }


class VectorEmbedder:
    """封装 BGE‑M3 模型的向量编码服务。"""
    @cached_property # 没有参数 property  # @lru_cache -> 有参数
    def model(self) -> BGEM3FlagModel:
        settings = get_settings()
        # cpu
        device = settings.INSIGHT_EMBEDDING_DEVICE
        return BGEM3FlagModel(
            settings.INSIGHT_EMBEDDING_MODEL,
            use_fp16="cpu" not in device.lower(),
            devices=device,
        )

    def encode(
            self, texts: Iterable[str]
    ) -> list[tuple[list[float], dict[int, float]]]:
        """生成稠密与稀疏向量组合。
        :param texts: 待编码文本可迭代对象；支持生成器，降低批量内存峰值
        :return: list[(dense_vec, sparse_weight_dict)]
        """
        # [([稠密],{稀疏}),([],{})]
        text_items = list(texts)
        model_output = self.model.encode(
            text_items,
            return_dense=True,
            return_sparse=True
        )
        return [
            (dense.tolist(), _normalize_sparse_vector(sparse))
            for dense, sparse in zip(
                model_output["dense_vecs"], model_output["lexical_weights"]
            )
        ]
```

知识点回顾

1. `@cached_property`：模型实例全局只加载一次；多次调用 encode 不会重复加载 BGE‑M3 大模型，防止内存爆炸；
2. BGE‑M3 同时输出：`dense_vecs`稠密语义向量；`lexical_weights`稀疏词法向量；
3. `_normalize_sparse_vector`：BGE‑M3 输出 sparse 字典 key 是字符串 token_id；Milvus 要求 key 是 int，做类型转换；
4. 业务红线：**在线 Agent 任务禁止批量对海量文档做 encode；只对用户 query 做少量向量化；海量文档全部离线脚本完成向量化写入 Milvus**，防止阻塞 uvicorn 事件循环。

注意配置文件 .env 

```ini
# 嵌入式模型位置
INSIGHT_EMBEDDING_MODEL=D:\ai_models\modelscope_cache\models\BAAI\bge-m3
INSIGHT_DENSE_DIM=1024
INSIGHT_VECTOR_TOP_K=40
# cpu or cuda:0
INSIGHT_EMBEDDING_DEVICE=cpu
```

下载模型工具类:

```python
"""
工具脚本，用于处理 download bgem3 相关的辅助任务。
"""
from modelscope.hub.snapshot_download import snapshot_download

# 下载模型到当前目录下的 models/bge-m3 文件夹
model_dir = snapshot_download('BAAI/bge-m3', cache_dir='D:/ai_models/modelscope_cache/models')
print(f"模型已下载到: {model_dir}")
```

### 4.5 Milvus 集合 Schema 构建器 

位置: `insight_agent/tools/vector/builder.py`

```python
"""Milvus 集合 schema 与索引参数的构建器。
仅在初始化集合、重建集合的离线脚本调用；在线检索业务不会调用。
"""
from dataclasses import fields
from typing import Any
from pymilvus import DataType
from engines.contracts.evidence import Engagement

MILVUS_OUTPUT_FIELDS: list[str] = [
    "doc_id",
    "platform",
    "source_table",
    "mysql_primary_key",
    "content",
    "published_at",
    *(metric_field.name for metric_field in fields(Engagement)),
    "hotness_score",
]


class CollectionSchemaBuilder:
    """构建 Milvus 集合的 schema 与索引参数。"""
    def __init__(self, milvus_client: Any, dense_vector_dimension: int) -> None:
        self._milvus_client = milvus_client
        self._dense_vector_dimension = dense_vector_dimension

    def build_collection_schema(self) -> Any:
        collection_schema = self._milvus_client.create_schema(
            auto_id=False, enable_dynamic_field=False,
        )
        # doc_id 作为主键，手动业务主键，不使用Milvus自增id；支持upsert增量更新
        collection_schema.add_field("doc_id", DataType.VARCHAR, is_primary=True, max_length=256)
        collection_schema.add_field("platform", DataType.VARCHAR, max_length=32)
        collection_schema.add_field("source_table", DataType.VARCHAR, max_length=64)
        collection_schema.add_field("mysql_primary_key", DataType.INT64)
        collection_schema.add_field("content", DataType.VARCHAR, max_length=65535)
        collection_schema.add_field("published_at", DataType.INT64)
        for metric_field in fields(Engagement):
            collection_schema.add_field(metric_field.name, DataType.FLOAT)
        collection_schema.add_field("hotness_score", DataType.FLOAT)
        collection_schema.add_field(
            "dense_vector",
            DataType.FLOAT_VECTOR,
            dim=self._dense_vector_dimension,
        )
        collection_schema.add_field("sparse_vector", DataType.SPARSE_FLOAT_VECTOR)
        return collection_schema

    def build_index_parameters(self) -> Any:
        index_parameters = self._milvus_client.prepare_index_params()
        index_parameters.add_index(
            field_name="dense_vector",
            index_type="AUTOINDEX",
            metric_type="COSINE",
        )
        index_parameters.add_index(
            field_name="sparse_vector",
            index_type="SPARSE_INVERTED_INDEX",
            metric_type="IP",
        )
        return index_parameters
```

知识点回顾

1. `auto_id=False`：关闭 Milvus 自增主键；使用我们业务生成的`doc_id`字符串主键，支持 upsert 增量同步；
2. `enable_dynamic_field=False`：关闭动态字段；schema 严格管控全部字段，防止脏字段写入集合；
3. 稠密向量`FLOAT_VECTOR`，度量`COSINE`余弦相似度；稀疏向量`SPARSE_FLOAT_VECTOR`，度量`IP`内积；
4. `MILVUS_OUTPUT_FIELDS`：指定向量检索返回的标量字段列表；必须包含还原`EvidenceDocument`全部需要的标量字段，否则 Milvus 返回实体不全，无法构造对象；
5. 使用`fields(Engagement)`反射生成互动指标字段；后续新增互动指标，只修改`Engagement`契约，builder 自动适配，不需要手写全部字段。

## 5. 业务仓储层实现

> 依赖上面已经粘贴完成的 tools 工具包

### 5.1 MySQL 在线检索仓储

位置: `insight_agent/repositories/db_repository.py`

**代码结构 [基于此基础实现]**

```python
# engines/insight_agent/repositories/db_repository.py
import asyncio
from typing import Any

from engines.insight_agent.tools.db_connection import connection_manager
from engines.insight_agent.tools.search_results import SearchResult
from engines.contracts.evidence import EvidenceDocument
from engines.insight_agent.tools.sql import db_sql_statement
from engines.insight_agent.tools.row_mapper import map_db_row_to_evidence_document


class DataBaseSearchRepository:

    def __init__(self):
        self.connection_manager = connection_manager

    async def db_call(self,query:str,limit:int=100) -> SearchResult:
        """
        MySQL关键词在线召回入口
        :param query: 用户原始检索关键词
        :param limit: 返回topN条数
        :return: SearchResult，retrieval_results内部是EvidenceDocument列表；通道标记db_call
        """
        pass

    async def _fetch_db_rows(self, session, query, limit):
        """执行SQL，把Result结果集转为dict行列表"""
        pass


# 测试函数
async def main():
    """本地测试入口：直接运行脚本测试MySQL关键词召回"""
    db_r = DataBaseSearchRepository()
    try:
        result = await db_r.db_call("高考", limit=20)
        print(f"一共获取 {len(result.retrieval_results)} 条记录")
        for item in result.retrieval_results[:3]:
            print(item.platform, item.content[:60])
    finally:
        # 在事件循环存活期间，主动释放mysql连接池，避免GC后报错
        await connection_manager.dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
```

代码实现

```python
# engines/insight_agent/repositories/db_repository.py
import asyncio
from typing import Any

from engines.insight_agent.tools.db_connection import connection_manager
from engines.insight_agent.tools.search_results import SearchResult
from engines.contracts.evidence import EvidenceDocument
from engines.insight_agent.tools.sql import db_sql_statement
from engines.insight_agent.tools.row_mapper import map_db_row_to_evidence_document


class DataBaseSearchRepository:

    def __init__(self):
        self._connect_manager = connection_manager

    async def db_call(self, query: str, limit: int = 100) -> SearchResult:
        """
        MySQL关键词在线召回入口
        :param query: 用户原始检索关键词
        :param limit: 返回topN条数
        :return: SearchResult，retrieval_results内部是EvidenceDocument列表；通道标记db_call
        """
        # 1.获取会话工厂 统一使用session_factory，业务禁止engine.connect
        session_factory = self._connect_manager.get_async_session_factory()
        # 2. 执行sql,传入动态参数
        async with session_factory() as session:
            rows: list[dict[str, Any]] = await self._fetch_db_rows(session, query, limit)

        # 3.查询结果转成全局契约实体【使用公共映射函数，删除本类内部重复的_map_row_to_document】
        records: list[EvidenceDocument] = [map_db_row_to_evidence_document(row) for row in rows]
        return SearchResult(retrieval_channel="db_call", retrieval_results=records)

    async def _fetch_db_rows(self, session, keyword: str, limit: int) -> list[dict[str, Any]]:
        """执行SQL，把Result结果集转为dict行列表"""
        # 查询sql语句
        select_sql = db_sql_statement()
        # 拼接查询动态条件
        params = {
            "search_term": f"%{keyword}%",
            "limit": limit
        }
        # 执行查询语句
        result = await session.execute(select_sql, params)
        """
        ① await session.execute(select_sql, params)
        执行 SQL，返回的对象类型是：Result（SQLAlchemy 的 Result 结果集对象）
        Result 不是数据列表！它只是一个 “结果迭代器容器”，里面存放数据库返回的多条记录，不能直接 for 拿字段。
        ② result.mappings()
        调用.mappings()，把 Result 转为 RowMapping迭代器。
        RowMapping：按字段名访问的行对象。
        可以用数据库字段名字符串取值，不用关心 select 里面列的顺序。
        这对于我们UNION ALL多表查询非常重要，列顺序一旦调整，代码不会崩。
        ③ .all()
        all() 把迭代器全部消费掉，返回list[RowMapping]，把数据库全部行读到内存，变成 Python 列表。
        到此：拿到的是列表，每一个元素是 RowMapping 对象，还不是普通 Python dict 字典！
        ④ dict(r)
        RowMapping 是类字典对象，不是真正的 python 内置dict。
        """
        return [dict(r) for r in result.mappings().all()]


async def main():
    """本地测试入口：直接运行脚本测试MySQL关键词召回"""
    db_r = DataBaseSearchRepository()
    try:
        result = await db_r.db_call("高考", limit=20)
        print(f"一共获取 {len(result.retrieval_results)} 条记录")
        for item in result.retrieval_results[:3]:
            print(item.platform, item.content[:60])
    finally:
        # 在事件循环存活期间，主动释放mysql连接池，避免GC后报错
        await connection_manager.dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
```

技术要点讲解

1. 全部使用`session_factory`；`async with session_factory() as session:`；**每一次查询新建独立 session**；
2. `_fetch_db_rows`：执行`db_sql_statement()`在线关键词 SQL；params 字典绑定参数；`%`通配符放在参数值；
3. `result.mappings().all()`得到 RowMapping 对象；`dict(r)`转为普通字典，交给公共`row_mapper`；
4. 返回`SearchResult`仓储私有容器；`retrieval_channel="db_call"`标记来源通道；内部是`list[EvidenceDocument]`；

### 5.2 离线 MySQL 全量读取

位置: `insight_agent/repositories/sync/reader.py`

> 职责：离线同步用，**全量读取 MySQL 四张表，不接收用户 query，不做线上查询**

```python
"""从 MySQL 读取全部文档，作为Milvus同步的原料。
只给离线同步脚本调用；HTTP/Agent在线任务禁止调用，会一次性全量拉取整张表，打爆DB与内存。

统一使用 AsyncSession 会话，和在线db_repository仓储保持完全一致编码范式；
不再使用 engine.connect() 裸连接写法，全项目一套数据库会话写法。
直接映射全局契约 EvidenceDocument，无中间DocumentRecord。
复用 row_mapper 公共转换函数，消除重复映射代码。
"""
import asyncio
from typing import Any

from engines.insight_agent.tools.db_connection import connection_manager
from engines.contracts.evidence import EvidenceDocument
from engines.insight_agent.tools.sql import vector_sql_statement
from engines.insight_agent.tools.row_mapper import map_db_row_to_evidence_document


class DocumentRecordReader:
    def __init__(self):
        self._connection_manager = connection_manager

    async def read_all_document(self) -> list[EvidenceDocument]:
        """
        用于离线查询mysql全量数据，产出EvidenceDocument，交给同步器做向量化写入Milvus
        统一使用session_factory获取AsyncSession，和在线业务仓储写法保持一致
        :return: 标准化全局契约文档实体列表
        """
        session_factory = self._connection_manager.get_async_session_factory()
        async with session_factory() as session:
            stem = vector_sql_statement()
            res = await session.execute(stem)
            rows: list[dict[str, Any]] = [dict(r) for r in res.mappings().all()]

        # 复用公共映射工具，数据库行dict → EvidenceDocument
        result_list: list[EvidenceDocument] = [map_db_row_to_evidence_document(row) for row in rows]
        return result_list


async def main():
    db_r = DocumentRecordReader()
    try:
        result = await db_r.read_all_document()
        print(f"一共获取 {len(result)} 条记录")
    finally:
        # 在事件循环存活期间，主动释放mysql连接池，避免GC后报错
        await connection_manager.dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
```

> **知识点讲解**
>
> 1. `DocumentRecordReader`：**同步原料读取器，不是查询接口！** 只给同步脚本使用；禁止在线上 HTTP 调用，会一次性读取全量表，打爆数据库和内存。
> 2. 使用`vector_sql_statement()`无 WHERE 全量 SQL，读取四张表全部记录。
> 3. `_map_row_to_document`返回`DocumentRecord | None`；`content`为空 / 全空白字符串直接丢弃脏数据，不送入向量化。
> 4. 和`db_repository.py`存在一份几乎一模一样的映射逻辑；课后思考题：抽取公共工具消除重复代码。
> 5. 返回`list[DocumentRecord]`，输出标准化文档，交给上层同步器做向量化写入 Milvus。

### 5.3 Milvus 向量仓储处理

位置:  `insight_agent/repositories/vector_repository.py`

> 重点：
>
> 1. pymilvus 全部是同步阻塞 SDK；**本类内部只写同步逻辑；上层调用处必须套`asyncio.to_thread()`丢线程池，本文件不做 async 包装**；
> 2. `upsert_documents`：离线同步写入；`vector_call`：在线检索入口；
> 3. `_map_hits`：Milvus 返回实体还原`EvidenceDocument`；生成`SearchHit`仓储私有容器；
> 4. 注释明确：RRF 返回的`retrieval_score`**是排名融合分数，不是原始向量相似度，仅用于排序**；
> 5. doc_id 直接读取`EvidenceDocument.doc_id` property，不再手动拼接字符串。

代码结构基础:

```python
# engines/insight_agent/repositories/vector_repository.py
"""Milvus 向量仓储：写入upsert、混合检索
重要：pymilvus是同步阻塞SDK；在asyncio协程里面调用，**上层调用方必须套asyncio.to_thread丢线程池**，本模块内部不做异步封装。
区分两种场景：
1. 离线同步：upsert_documents，批量写入文档向量；
2. 在线检索：vector_call，接收用户query，生成查询向量，执行dense + sparse hybrid_search；

实体说明：
MySQL/Milvus两侧全部映射为全局契约 EvidenceDocument，本项目取消中间仓储DocumentRecord。
"""
from dataclasses import fields
from datetime import datetime
from typing import Any
from loguru import logger
from pymilvus import AnnSearchRequest, MilvusClient, RRFRanker
from engines.contracts.evidence import Engagement, EvidenceDocument
from engines.contracts.settings import get_settings
from engines.insight_agent.tools.search_results import SearchHit
from engines.insight_agent.tools.vector.embedder import VectorEmbedder
from engines.insight_agent.tools.vector.builder import CollectionSchemaBuilder, MILVUS_OUTPUT_FIELDS


class VectorSearchRepository:

    def __init__(self):
        self._settings = get_settings()
        self.collection_name = self._settings.MILVUS_INSIGHT_COLLECTION
        self._embedder = VectorEmbedder()
        self._milvus_client:MilvusClient | None = None

    @property
    def milvus_client(self) -> MilvusClient:
        """懒加载Milvus客户端，第一次访问才创建连接，避免程序启动就建立向量库连接"""
        if self._milvus_client is None:
            self._milvus_client = MilvusClient(
                uri=self._settings.MILVUS_URI,
                db_name=self._settings.MILVUS_DB_NAME
            )
        return self._milvus_client

    def ensure_collection(self,drop_existing:bool=False) -> None:
        """
        确保集合和索引存在，同步脚本调用
        :param drop_existing: True 删除重建集合；False 存在就直接复用，支持增量upsert
        """
        pass

    def upsert_documents(self, documents: list[EvidenceDocument]) -> int:
        """
        批量写入Milvus；同步脚本调用，同步SDK为阻塞调用，**外层调用必须套asyncio.to_thread**
        :param documents: 标准化全局契约EvidenceDocument文档对象列表
        :return: 成功写入实体条数
        """
        pass

    def _to_milvus_entity(self,doc: EvidenceDocument, dense_vector: list[float], sparse_vector: dict[int, float]) -> dict[
        str, Any]:
        """EvidenceDocument内存对象 → Milvus写入实体字典
        doc_id直接读取EvidenceDocument契约内置@property，不再手动拼接字符串
        """
        # 通过反射取出全部互动指标字段
        pass

    def vector_call(self, query: str, limit: int, filter_expression: str | None = None) -> list[SearchHit]:
        """
        线上向量混合检索入口；Agent在线任务调用
        :param query: 用户原始查询文本
        :param limit: 返回topN结果数量
        :param filter_expression: Milvus标量过滤表达式，例如 published_at >= 1750000000
        :return: 命中结果列表list[SearchHit]
        """
        pass

    def _hybrid_search(self, query_emb: tuple[list[float], dict[int, float]], limit: int, filter_expr: str | None) -> \
    list[SearchHit]:
        """执行dense稠密 + sparse稀疏两路AnnSearch，RRF做结果融合
        为什么两路融合：
        dense向量擅长语义相似（关键词不完全匹配，含义接近）；
        sparse向量擅长关键词字面命中；
        RRFRanker：基于排名融合两路结果，**不要直接相加分数，dense余弦、sparse内积值域不一样，分数不能直接算术相加**。

        注意：RRF融合之后返回的distance不是原始向量相似度，是RRF排序得分，仅用于排序，不要当做语义相似度解读。
        """
        pass

    def _map_hits(self,raw_result: Any) -> list[SearchHit]:
        """Milvus原始返回结果 → list[SearchHit]业务模型
        hit.retrieval_score：RRF融合之后排序分数，**不是原始dense/sparse向量相似度**，只用于排序，不做语义相似度解读。
        """
        pass
    
if __name__ == "__main__":
    """本地测试向量检索，注意：必须已经执行过全量同步脚本，Milvus集合内有数据"""
    repo = VectorSearchRepository()
    try:
        test_query = "高考志愿填报焦虑"
        top_k = 5
        # 调用线上向量检索入口
        hit_list = repo.vector_call(query=test_query, limit=top_k)
        print(f"\n=====向量检索测试，query:{test_query}，命中{len(hit_list)}条=====\n")
        for idx, hit in enumerate(hit_list, start=1):
            doc = hit.retrieval_document
            print(f"【{idx}】RRF排序得分:{hit.retrieval_score:.4f}")
            print(f"    平台:{doc.platform} | 表:{doc.source_table} | ID:{doc.mysql_primary_key}")
            print(f"    发布时间:{doc.published_at} | 热度:{doc.hotness_score:.1f}")
            print(f"    内容:{doc.content[:80]}...")
            print("-"*80)
    finally:
        # 测试结束关闭Milvus客户端
        #repo.close
        pass
```

实现代码:

```python
# engines/insight_agent/repositories/vector_repository.py
"""Milvus 向量仓储：写入upsert、混合检索
重要：pymilvus是同步阻塞SDK；在asyncio协程里面调用，**上层调用方必须套asyncio.to_thread丢线程池**，本模块内部不做异步封装。
区分两种场景：
1. 离线同步：upsert_documents，批量写入文档向量；
2. 在线检索：vector_call，接收用户query，生成查询向量，执行dense + sparse hybrid_search；

实体说明：
MySQL/Milvus两侧全部映射为全局契约 EvidenceDocument，本项目取消中间仓储DocumentRecord。
"""
from dataclasses import fields
from datetime import datetime
from typing import Any
from loguru import logger
from pymilvus import AnnSearchRequest, MilvusClient, RRFRanker
from engines.contracts.evidence import Engagement, EvidenceDocument
from engines.contracts.settings import get_settings
from engines.insight_agent.tools.search_results import SearchHit
from engines.insight_agent.tools.vector.embedder import VectorEmbedder
from engines.insight_agent.tools.vector.builder import CollectionSchemaBuilder, MILVUS_OUTPUT_FIELDS


class VectorSearchRepository:
    def __init__(self):
        self._settings = get_settings()
        self.collection_name = self._settings.MILVUS_INSIGHT_COLLECTION
        self._embedder = VectorEmbedder()   # BGE‑M3向量化编码器
        self._milvus_client: MilvusClient | None = None

    @property
    def milvus_client(self) -> MilvusClient:
        """懒加载Milvus客户端，第一次访问才创建连接，避免程序启动就建立向量库连接"""
        if self._milvus_client is None:
            self._milvus_client = MilvusClient(
                uri=self._settings.MILVUS_URI,
                db_name=self._settings.MILVUS_DB_NAME
            )
        return self._milvus_client

    def close(self) -> None:
        """关闭Milvus客户端，释放连接；脚本结束调用"""
        if self._milvus_client is not None:
            try:
                self._milvus_client.close()
            finally:
                self._milvus_client = None

    def ensure_collection(self, drop_existing: bool = False) -> None:
        """
        确保集合和索引存在，同步脚本调用
        :param drop_existing: True 删除重建集合；False 存在就直接复用，支持增量upsert
        """
        client = self.milvus_client
        # 需要重建并且集合已存在，则先删除
        if drop_existing and client.has_collection(self.collection_name):
            client.drop_collection(self.collection_name)
        # 集合已经存在直接返回，不重复创建
        if client.has_collection(self.collection_name):
            return
        # 使用SchemaBuilder构建schema与索引参数，创建集合
        builder = CollectionSchemaBuilder(client, self._settings.INSIGHT_DENSE_DIM)
        client.create_collection(
            collection_name=self.collection_name,
            schema=builder.build_collection_schema(),
            index_params=builder.build_index_parameters()
        )
        client.load_collection(self.collection_name)
        logger.info(f"创建Milvus集合 {self.collection_name}")

    def upsert_documents(self, documents: list[EvidenceDocument]) -> int:
        """
        批量写入Milvus；同步脚本调用，同步SDK为阻塞调用，**外层调用必须套asyncio.to_thread**
        :param documents: 标准化全局契约EvidenceDocument文档对象列表
        :return: 成功写入实体条数
        """
        self.ensure_collection()
        # 批量对文档content做向量化，得到dense/sparse向量
        embeddings = self._embedder.encode(d.content for d in documents)
        entities = []
        # 循环：文档 + 对应向量，转为Milvus可写入dict实体
        for doc, (dense_vec, sparse_vec) in zip(documents, embeddings):
            # 向量为空直接跳过这条脏数据
            if not dense_vec or not sparse_vec:
                continue
            entity = self._to_milvus_entity(doc, dense_vec, sparse_vec)
            entities.append(entity)
        if not entities:
            logger.warning("无有效数据插入Milvus")
            return 0
        # upsert: doc_id主键存在则更新，不存在则新增；支持增量同步
        self.milvus_client.upsert(collection_name=self.collection_name, data=entities)
        logger.info(f"Milvus成功写入 {len(entities)} 条")
        return len(entities)

    @staticmethod
    def _to_milvus_entity(doc: EvidenceDocument, dense_vector: list[float], sparse_vector: dict[int, float]) -> dict[str, Any]:
        """EvidenceDocument内存对象 → Milvus写入实体字典
        doc_id直接读取EvidenceDocument契约内置@property，不再手动拼接字符串
        """
        # 通过反射取出全部互动指标字段
        engage_part = {
            f.name: float(doc.engagement.get(f.name, 0.0))
            for f in fields(Engagement)
        }
        return {
            "doc_id": doc.doc_id,                     # 组合主键 platform:table:pk，来自EvidenceDocument内置property
            "platform": doc.platform,
            "source_table": doc.source_table,
            "mysql_primary_key": doc.mysql_primary_key,
            "content": doc.content,
            "published_at": int(doc.published_at.timestamp()), # datetime转时间戳整数存入Milvus
            **engage_part,
            "hotness_score": doc.hotness_score,
            "dense_vector": dense_vector,      # BGE‑M3稠密语义向量
            "sparse_vector": sparse_vector     # BGE‑M3稀疏词法向量
        }

    def vector_call(self, query: str, limit: int, filter_expression: str | None = None) -> list[SearchHit]:
        """
        线上向量混合检索入口；Agent在线任务调用
        :param query: 用户原始查询文本
        :param limit: 返回topN结果数量
        :param filter_expression: Milvus标量过滤表达式，例如 published_at >= 1750000000
        :return: 命中结果列表list[SearchHit]
        """
        # 集合不存在直接返回空列表，不报错
        if not self.milvus_client.has_collection(self.collection_name):
            logger.warning(f"Milvus集合 {self.collection_name}不存在，跳过检索")
            return []
        # 用户query生成dense+sparse向量【在线任务：只对query做向量化，不处理海量文档】
        embeddings = self._embedder.encode([query])
        if not embeddings:
            return []
        # 执行混合检索
        return self._hybrid_search(embeddings[0], limit, filter_expression)

    def _hybrid_search(self, query_emb: tuple[list[float], dict[int, float]], limit: int, filter_expr: str | None) -> list[SearchHit]:
        """执行dense稠密 + sparse稀疏两路AnnSearch，RRF做结果融合
        为什么两路融合：
        dense向量擅长语义相似（关键词不完全匹配，含义接近）；
        sparse向量擅长关键词字面命中；
        RRFRanker：基于排名融合两路结果，**不要直接相加分数，dense余弦、sparse内积值域不一样，分数不能直接算术相加**。
        注意：RRF融合之后返回的distance不是原始向量相似度，是RRF排序得分，仅用于排序，不要当做语义相似度解读。
        """
        dense_vec, sparse_vec = query_emb
        # 组装过滤参数，没有过滤条件就传空字典
        filter_arg = {"expr": filter_expr} if filter_expr else {}
        # 稠密向量检索请求：COSINE余弦相似度
        req_dense = AnnSearchRequest(
            data=[dense_vec], anns_field="dense_vector", param={"metric_type": "COSINE"}, limit=limit,** filter_arg
        )
        # 稀疏向量检索请求：IP内积
        req_sparse = AnnSearchRequest(
            data=[sparse_vec], anns_field="sparse_vector", param={"metric_type": "IP"}, limit=limit, **filter_arg
        )
        # hybrid_search混合检索；RRFRanker 基于排名融合两路结果（不要直接相加分数）
        raw = self.milvus_client.hybrid_search(
            collection_name=self.collection_name,
            reqs=[req_dense, req_sparse],
            ranker=RRFRanker(),
            limit=limit,
            output_fields=MILVUS_OUTPUT_FIELDS  # 指定返回哪些标量字段，用于还原EvidenceDocument
        )
        # Milvus原始返回结果映射为业务SearchHit对象
        return self._map_hits(raw)

    @staticmethod
    def _map_hits(raw_result: Any) -> list[SearchHit]:
        """Milvus原始返回结果 → list[SearchHit]业务模型
        hit.retrieval_score：RRF融合之后排序分数，**不是原始dense/sparse向量相似度**，只用于排序，不做语义相似度解读。
        """
        hits: list[SearchHit] = []
        if not raw_result:
            return hits
        # raw_result外层是list；raw_result[0]代表本次查询的命中集合
        for hit_dict in raw_result[0]:
            entity = hit_dict["entity"]   # Milvus返回的实体字段字典
            # 反射组装互动指标字典
            engage_dict = {
                f.name: float(entity.get(f.name, 0.0))
                for f in fields(Engagement)
            }
            # Milvus时间戳整数转回Python datetime对象
            doc = EvidenceDocument(
                platform=entity["platform"],
                source_table=entity["source_table"],
                mysql_primary_key=entity["mysql_primary_key"],
                content=entity["content"],
                published_at=datetime.fromtimestamp(int(entity["published_at"])),
                engagement=engage_dict,
                hotness_score=float(entity["hotness_score"])
            )
            # SearchHit 携带RRF排序得分、来源通道、嵌套EvidenceDocument文档
            hit = SearchHit(
                retrieval_score=float(hit_dict["distance"]),
                retrieval_channel="semantic_recall",
                retrieval_document=doc
            )
            hits.append(hit)
        return hits


# ===================== 【测试demo，教案使用，if __name__才执行】 =====================
if __name__ == "__main__":
    """本地测试向量检索，注意：必须已经执行过全量同步脚本，Milvus集合内有数据"""
    repo = VectorSearchRepository()
    try:
        test_query = "高考志愿填报焦虑"
        top_k = 5
        # 调用线上向量检索入口
        hit_list = repo.vector_call(query=test_query, limit=top_k)
        print(f"\n=====向量检索测试，query:{test_query}，命中{len(hit_list)}条=====\n")
        for idx, hit in enumerate(hit_list, start=1):
            doc = hit.retrieval_document
            print(f"【{idx}】RRF排序得分:{hit.retrieval_score:.4f}")
            print(f"    平台:{doc.platform} | 表:{doc.source_table} | ID:{doc.mysql_primary_key}")
            print(f"    发布时间:{doc.published_at} | 热度:{doc.hotness_score:.1f}")
            print(f"    内容:{doc.content[:80]}...")
            print("-"*80)
    finally:
        # 测试结束关闭Milvus客户端
        repo.close()
```

技术点讲解

1. Milvus 客户端懒加载`@property milvus_client`；程序启动不连接 Milvus，第一次调用才建立连接；
2. `ensure_collection`：支持`drop_existing`；首次初始化可以重建集合；生产增量同步传 False；
3. `upsert_documents`：离线同步使用；输入`list[EvidenceDocument]`；调用 embedder 批量生成向量；`_to_milvus_entity`把内存对象转为 Milvus 写入字典；**doc_id 直接读取 doc.doc_id 属性，不再手动拼接字符串**；
4. `vector_call`：在线检索入口；**仅对用户 query 做 encode，不批量文档向量化**；
5. `_hybrid_search`：dense、sparse 两路 AnnSearchRequest；使用`RRFRanker`做排名融合；**禁止直接相加两路 distance 分数；RRF 分数仅用于排序，不等于语义相似度**；
6. 检索显式传入`output_fields=MILVUS_OUTPUT_FIELDS`，保证返回全部标量字段，可以完整还原`EvidenceDocument`；
7. `_map_hits`：Milvus 返回 entity 字典 → `EvidenceDocument` → 包装成仓储私有容器`SearchHit`；`retrieval_channel="semantic_recall"`标记向量召回通道；
8. 本模块全部是**同步阻塞方法！！**；**任何 asyncio 协程调用`ensure_collection` / `upsert_documents`，外层必须`await asyncio.to_thread(函数对象, 参数)`，函数对象不要加括号 ()**；
9. 自带`__main__`本地测试入口；脚本结束调用`close()`释放 Milvus 连接。

### 5.4 离线同步协调器 

位置: `insight_agent/repositories/sync/synchronizer.py`

> 离线全量同步总调度；**只允许定时脚本、手动命令行调用；
>
> 重点：pymilvus 同步方法全部`asyncio.to_thread()`丢线程池；**注意 to_thread 第一个参数传函数对象，不能加括号 ()**。

```python
"""Milvus 知识库同步协调器，离线脚本入口
重要：本模块只用于离线脚本；**HTTP/在线Agent任务严禁调用full_sync**；
会全量读取MySQL全部数据，大批量向量化，会直接压垮服务。
"""
import asyncio
from loguru import logger
from engines.insight_agent.repositories.vector_repository import VectorSearchRepository
from engines.insight_agent.repositories.sync.reader import DocumentRecordReader
from engines.contracts.evidence import EvidenceDocument


class DocumentRecordSynchronizer:
    def __init__(self):
        self._vector_repo = VectorSearchRepository()
        self._reader = DocumentRecordReader()

    async def full_sync(self, drop_existing: bool = False) -> int:
        """
        全量同步：MySQL全量数据 → List[EvidenceDocument] → 向量化 → upsert写入Milvus
        pymilvus是【同步阻塞SDK】，不能直接在async协程调用，要用asyncio.to_thread丢线程池，防止阻塞事件循环
        :param drop_existing: True 删除重建集合；False 增量upsert，生产环境一般用False
        :return: 成功写入Milvus文档数量
        """
        logger.info("开始执行全量同步：读取MySQL全部文档...")
        # 1、读取MySQL全量数据，得到标准化EvidenceDocument列表（这一步是async异步MySQL查询）
        all_docs: list[EvidenceDocument] = await self._reader.read_all_document()
        logger.info(f"读取完成，有效文档数量：{len(all_docs)}")
        # ------------------------------
        # 重点：asyncio.to_thread(同步函数对象, 参数...)
        # 注意：第一个参数只写函数对象，【不能加括号()】，加括号会当场执行、to_thread失效！
        # drop_existing=drop_existing 是传给 ensure_collection 的关键字参数
        # 把Milvus同步阻塞操作交给后台子线程执行，主线程asyncio事件循环不被卡住
        # ------------------------------
        await asyncio.to_thread(
            self._vector_repo.ensure_collection,  # 传入函数对象，不要()
            drop_existing=drop_existing            # 函数需要的关键字参数写在这里
        )
        # 把upsert_documents同步方法丢进线程池，all_docs是该函数的位置入参
        count = await asyncio.to_thread(
            self._vector_repo.upsert_documents,   # 传入函数对象，不要()
            all_docs
        )
        logger.success(f"全量同步完成，写入Milvus {count} 条记录")
        return count


async def main():
    """同步脚本主函数，sync_main.py调用"""
    sync = DocumentRecordSynchronizer()
    try:
        await sync.full_sync(drop_existing=False)
    finally:
        sync._vector_repo.close()
        # 脚本测试环境，事件循环存活期间主动释放mysql连接池，避免GC析构报Event loop closed警告
        from engines.insight_agent.tools.db_connection import connection_manager
        await connection_manager.dispose_engine()

if __name__ == "__main__":
    asyncio.run(main())
```

技术点讲解

1. 职责：协调【MySQL 全量读取】→【Milvus 集合初始化】→【批量向量化 + upsert 写入】完整离线同步流程；
2. `read_all_document()`是 async 异步 MySQL；直接 await；
3. `ensure_collection()`、`upsert_documents()`是 pymilvus 同步阻塞方法；**必须`asyncio.to_thread()`；传函数对象，禁止加括号 ()**；这个是高频实训踩坑点；
4. 业务约束：**Web 服务运行期间绝对不能调用 full_sync ()**；会全表扫描 MySQL，大批量 BGE‑M3 文档 Embedding，直接压垮机器；
5. `drop_existing=True`仅**首次初始化 Milvus 集合使用**；生产定时增量同步设置 False，走 upsert 主键更新；
6. main 测试入口；finally 块释放 Milvus 客户端、MySQL 连接池。
