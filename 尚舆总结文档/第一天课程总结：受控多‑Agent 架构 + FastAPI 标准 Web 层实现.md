# 第一天课程总结：受控多‑Agent 架构 + FastAPI 标准 Web 层实现

> 来源教案：`01_项目全景整体架构分析.md`、`02_FastAPI 的 Web 应用层.md`
>
> 学习目标：
>
> 1. 掌握**受控多‑Agent 核心思想、和自主 Agent (CrewAI/AutoGPT) 选型差异、五大约束**；
> 2. 掌握本项目整套分层架构，各层职责边界；
> 3. 掌握 FastAPI 标准 Web 层完整工程范式：分层职责、Router‑Schema‑Dependency‑Service 四层分工、Pydantic 模型、配置模块完整实现、REST 与 SSE 区别；
> 4. 明确**Web 层红线：禁止写业务 / Agent / 检索逻辑，全部下沉 engines 引擎层**。

------

## 模块一：受控多‑Agent 整体架构（业务底座）

### 知识点 1：两类多 Agent 范式选型对比

| 对比维度     | **受控多‑Agent（本项目尚舆）**                               | 自主多‑Agent（CrewAI/AutoGPT）           |
| :----------- | :----------------------------------------------------------- | :--------------------------------------- |
| 流程编排     | LangGraph 预定义 DAG 固定工作流，步骤提前预定义              | LLM 运行时动态规划任务路径，流程不可预知 |
| Agent 权限   | 职责强隔离，工具边界硬约束；Insight 只私域、Media 只公域、Host 只研判、Report 只渲染，禁止越权 | Agent 工具完全开放，运行时自主挑选工具   |
| 输出约束     | **N 维业务契约（本项目五维舆情契约）**，强制统一输出结构，缺证据也要输出证据不足，不能跳过章节 | 无强制契约，自由文本输出，章节随机变化   |
| 证据规则     | **证据先行原则**：LLM 所有分析必须基于检索得到原始证据，严禁编造事实，抑制幻觉 | 目标优先，证据约束弱，容易产生幻觉       |
| Agent 通信   | **内存事件总线 (只传元数据)+ 磁盘产物文件 (传完整业务数据)**；Agent 之间不直接函数调用，不使用自然语言对话协商 | Agent 之间自然语言对话协商，直接函数调用 |
| 可审计可复现 | 全链路中间产物落盘`var/{task_id}`；每一条结论绑定原始证据，任务可以完整复盘复现 | 中间过程不可控，产物不落地，很难审计复现 |
| 适用业务     | B 端政企舆情、风控、供应商尽调；**多源冲突证据、审计留痕、结果稳定优先** | 创意生成、头脑风暴、开放式调研草稿类业务 |

> 关键认知：**不是自主 Agent 不好，是业务场景选型问题**
>
> 受控多‑Agent 代价：前期需要业务专家梳理 N 维业务契约；业务维度变更，需要修改契约、提示词；不适合业务目标完全未知的探索类任务。

### 知识点 2：受控多‑Agent 五大硬性约束（面试必背）

1. 使用 LangGraph 预定义 DAG 工作流，**不让 LLM 动态规划流程**；
2. Agent 职责、工具权限强隔离，禁止越权；
3. **证据先行**：LLM 分析必须依托检索原始证据，禁止凭空编造；
4.  Agent 之间禁止直接函数调用；采用**事件总线传通知元数据 + 磁盘文件存放完整产物**双通信模型；
5. 全部中间产物落盘，证据、章节、研判 JSON、日志完整保存，支持审计复盘复现。

### 知识点 3：项目五层完整系统架构

```
前端Vue3
    ↓ HTTP / SSE
【Web接入层 FastAPI(app/)】 薄路由！只做协议处理，严禁业务逻辑
    ↓ Service业务协调
【核心引擎层 engines/】业务全部在这里
    ├─ contracts：契约层(Pydantic模型、五维契约、证据模型、角色元数据，**只有定义，无业务实现**)
    ├─ common：公共底座（事件总线、LLMClient、日志、产物IO、重试装饰器、settings配置）
    ├─ orchestration：Orchestrator任务编排调度
    ├─ insight_agent：私域UGC检索Agent
    ├─ media_agent：公域PGC搜索Agent
    ├─ host_agent：主持人裁判LangGraph研判Agent（项目核心创新）
    └─ report_engine：报告渲染引擎（不是Agent，只做模板组装）
    ↓
【数据层】MySQL、Milvus向量库、第三方搜索API
    ↓
【产物持久层 var/{task_id}】每个任务独立目录，全部中间产物落盘
```

### 知识点 4：整套舆情业务完整时序

1. 前端 POST `/api/research`提交舆情研究主题；
2. FastAPI Web 层接收请求，参数校验，调用 ResearchService；
3. Service 调用 Orchestrator 编排器，**并发提交 InsightAgent、MediaAgent 后台协程；HTTP 立刻返回 task_id，不阻塞等待 LLM / 检索**；
4. InsightAgent（私域 MySQL+Milvus）、MediaAgent（公域搜索）各自跑 LangGraph 流水线；**每生成完成一个五维章节，发布`SECTION_READY`事件（仅元数据）**；完整章节写入磁盘`var/task_id/*`；
5. HostAgent 的`SectionReadyListener`订阅事件总线；使用`asyncio.Queue`解耦同步回调；`SectionPairStore`以`(task_id,section_key)`配对，**同一个维度私域 + 公域两份章节全部就绪，立刻触发该维度研判，流水线增量研判，不需要等待全部任务跑完**；
6. HostAgent 产出共识、分歧、证据完备度、风险等级，生成`judgements.json`落盘；发布`HOST_DISCUSSION_MESSAGE`事件；
7. SSE 接口消费事件，实时向前端推送研判对话消息；
8. 全部维度研判结束，ReportEngine 读取磁盘全部中间产物，模板组装输出`report.md`/`report.html`；

### 知识点 5：双通信设计（事件总线 + 磁盘产物）

1. 内存事件总线 Pub/Sub：只传轻量元数据通知
   - payload 只携带：`task_id`、`role`、`section_key`、产物文件路径；
   - 严禁把完整章节、大证据塞进事件 payload，会造成 SSE 消息膨胀、内存飙升；
2. 磁盘产物文件：保存完整业务数据
   - 事件只是告诉消费者：产物写完了；真正的章节、证据、研判结果从`var/{task_id}`磁盘读取；
   - 磁盘是系统**真相源**；服务重启内存全部丢失，磁盘产物还在，具备复盘基础。

> 内存事件总线短板：**单进程有效、无事件回放、服务重启事件丢失；多实例部署要替换 RabbitMQ/Kafka**。

------

## 模块二：FastAPI 标准 Web 层工程实现

> 核心思想：**薄 Web 层，重引擎；Router 只处理 HTTP 协议，所有业务逻辑下沉 Service，再下沉 engines 引擎层**。

### 知识点 1：Web 层职责边界【面试高频】

 Web 层允许做的事情：

1. 定义接口路由地址、HTTP 方法 GET/POST；
2. 使用 Pydantic 完成请求入参、出参 Schema 校验；**非法请求在进入业务前直接拦截**；
3. 通过 Depends 依赖注入获取业务 Service 实例；
4. 调用 Service 层执行业务；
5. 把业务返回结果组装成标准 HTTP 响应返回前端；
6. 全局异常处理器：内部异常转换成语义化 HTTP 状态码，**禁止把 Python 堆栈 traceback 返回前端**；
7. SSE 长连接，向前端持续推送任务实时进度事件。

 **Web Router 层绝对禁止写的逻辑（全部下沉 engines）**

- MySQL/Milvus 检索、证据召回；
- MediaAgent 网页搜索；
- Agent 内部 Prompt 组装、LLM 调用；
- HostAgent 交叉研判、共识分歧生成；
- ReportEngine 报告模板渲染生成。

> 一句话记忆：Router 只管 “http 报文怎么收怎么返回”，业务怎么做交给 Service 和 Engine。

### 知识点 2：Web 层完整目录结构

```
app/
├── app.py                         # FastAPI应用装配入口：实例创建、生命周期、注册异常处理器、挂载所有路由
├── dependencies.py                # 统一维护全部Service依赖注入Annotated别名
├── exceptions/
│   └── exception_handlers.py      # 全局异常处理器，内部异常映射HTTP状态码
├── routers/
│   ├── rest/                       # REST普通接口
│   │   ├── research.py            # 舆情任务提交、查询
│   │   ├── report.py               # 报告下载、状态查询
│   │   ├── host.py                 # Host研讨记录查询
│   │   └── config.py               # 系统配置读写接口
│   └── sse/
│       └── research_progress.py    # SSE长连接进度推送接口
├── schemas/                        # Pydantic出入参模型，前后端契约
│   ├── research_schema.py
│   ├── report_schema.py
│   ├── host_schema.py
│   └── config_schema.py
└── services/                       # Web业务协调Service层，Router和engines中间层
    ├── research/
    ├── report/
    ├── host/
    ├── realtime/                   # SSE事件转发广播
    └── system/                     # 系统配置服务

main.py                             # 程序启动入口，导入app对象，启动uvicorn
```

### 知识点 3：请求流经四层：`Router → Schema校验 → Depends(Service) → Service → engines`

完整链路示例（配置更新接口）：前端POST /api/config

1. FastAPI Router 接收 http 请求；
2. `ConfigUpdateRequest(RootModel)` Pydantic Schema**路由执行前完成入参校验**；空请求直接抛出 ValueError，返回 422，不会进入业务代码；
3. `Depends(ConfigServiceDep)`依赖注入拿到 Service 单例对象；
4. Router 薄薄一层，调用`config_service.update_config_info(request.root)`；
5. ConfigService 执行业务：白名单过滤 key、密钥脱敏、dotenv 写入`.env`、调用`reload_settings()`重载内存配置；
6. `settings.py`（engines.contracts）底层读取解析.env，提供缓存单例；
7. Service 返回处理结果；Router 组装 Response 返回前端。

### 知识点 4：Pydantic V2：BaseModel VS RootModel VS @field_validator

1. **`BaseModel`**：字段固定，预先定义所有属性；适合创建任务这类字段确定接口；
2. **`RootModel[dict[str,Any]]`**：**整个 http 请求体本身就是一个字典，key 动态不固定**；适合配置部分更新场景，前端只传需要修改的 key；访问原始字典使用`.root`属性；
3. **`@field_validator("root") @classmethod`**：**在模型实例化阶段（进入 router 函数之前）执行校验**；校验失败直接抛异常，FastAPI 返回 422，业务代码完全不会执行；

> 注意：`@field_validator`修饰函数**必须加`@classmethod`**（PydanticV2 硬性要求）。

### 知识点 5：settings.py 全局配置模块

> 文件路径：`engines/contracts/settings.py`

1. pydantic‑settings.BaseSettings：专门用来读取.env环境变量；读取优先级：

   ```
   操作系统环境变量 > .env磁盘文件 > Field默认值
   ```

2. `@lru_cache()`装饰`get_settings()`：生成进程全局缓存单例，避免重复解析`.env`文件；

3. `reload_settings()`：清空 lru 缓存，再次 get_settings 会重新读取磁盘.env，实现内存配置热刷新；**该函数只刷新内存，不会修改磁盘.env 文件**；

4. model_config 关键参数：

   - `env_file=ENV_FILE`：指定.env 文件路径；
   - `case_sensitive=False`：配置 key 大小写不敏感；
   - `extra="allow"`：允许.env 里面出现模型没有定义的额外 key，不会启动报错。

### 知识点 6：ConfigService 配置业务核心规则

1. **配置白名单 ALLOWED_CONFIG_KEYS**：只有白名单内 key 允许 HTTP 接口读写；数据库密码、内部开关禁止通过接口访问修改；安全防护；
2. **密钥脱敏 _mark_secret ()**：所有`*_API_KEY`密钥返回前端只保留末尾 4 位，前面`****`掩码；原始密钥绝不返回前端，防止密钥泄露；
3. 更新配置生效规则：**修改.env 并且内存 reload 之后，已经正在运行的旧任务不会生效，只有新提交任务读取新配置**；
4. dotenv`set_key()`：负责逐条写入磁盘`.env`；写完必须调用`reload_settings()`清空 lru 缓存，否则内存还是旧配置！

### 知识点 7：FastAPI Depends 依赖注入 + Annotated 类型别名

> 文件：`app/dependencies.py`

1. 为什么不在 router 里面直接service = ConfigService()每次请求新建实例？
   - 频繁实例化对象；如果 Service 持有连接池 / 内存状态，多实例造成资源浪费、状态错乱；
2. 最佳实践：**应用启动阶段实例化 Service 全局单例**；
3. `Depends(回调函数)`：Depends 不能直接传对象实例，必须传入返回实例的可调用函数；
4. Annotated[业务类型, Depends(get_config_service)]类型别名：
   - 第一个参数：真实业务类，给 IDE 做静态类型提示；
   - 第二个参数 Depends 回调，告诉 FastAPI 如何获取依赖；
   - 别名`ConfigServiceDep`，所有 router 入参直接写别名，代码整洁统一管理全部 service 依赖。

### 知识点 8：REST API VS SSE 长连接

| 维度       | REST 接口                                         | SSE Server‑Sent Events                                       |
| :--------- | :------------------------------------------------ | :----------------------------------------------------------- |
| 连接模式   | 短连接，请求‑响应，请求完成立刻断开               | 长 HTTP 连接，服务端单向持续推送消息给前端                   |
| 数据流向   | 前端发请求，服务端一次性返回结果                  | **前端只建立一次连接，服务端源源不断推送事件**，前端不重复发请求 |
| 适用场景   | 查询、提交任务、下载报告这类一次性交互            | **长耗时 AI 任务实时进度、研判消息流式推送**（本项目舆情任务） |
| 本项目示例 | `POST /api/research`、`GET /api/config`、报告下载 | `GET /api/events/stream`实时推送 Host 研判讨论事件           |

业务痛点：舆情 Agent 任务耗时几十秒～几分钟；反复轮询 REST 接口会产生大量无效请求；**SSE 更适合 AI 任务进度推送**。

### 知识点 9：全局异常处理器基础认知

1. `@app.exception_handler()`只能捕获**HTTP 请求上下文内抛出异常**；
2. `asyncio.create_task()`后台协程抛出异常**完全不会进入 FastAPI 全局异常处理器！** 后台任务异常必须协程内部`try‑except`就地捕获；
3. 业务异常映射：
   - `ValueError` → 400 请求参数业务非法；
   - `LookupError` →404 资源 (task_id / 文件) 不存在；
   - `RuntimeError` →409 业务状态冲突；
   - 兜底 Exception →500；
4. 后端必须完整 logger.exception 记录完整堆栈；**返回给前端绝对不能返回 Python traceback 堆栈，只返回简短 detail**，防止泄露内部文件路径、密钥。

## 第一天课后自测题

1. 受控多 Agent 对比自主 Agent (CrewAI/DeepAgents) 核心区别？本项目为什么选择受控多 Agent？受控多 Agent 有什么代价？
2. 简述受控多‑Agent 五大硬性约束？
5. BaseModel 和 RootModel 分别适用什么场景？`@field_validator`作用，为什么必须加`@classmethod`？
6. `pydantic‑settings.BaseSettings`的作用，`get_settings()`加 lru_cache 目的，reload_settings 能干什么，不能干什么？
8. FastAPI Depends+Annotated 依赖注入解决什么问题，为什么不能 Depends 直接传实例对象？
9. REST 和 SSE 的区别，本项目舆情任务为什么需要 SSE 推送进度？
10. FastAPI 全局异常处理器能不能捕获`asyncio.create_task()`后台协程抛出异常？后台任务异常应该怎么处理？