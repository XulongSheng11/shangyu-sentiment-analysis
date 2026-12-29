# 02_FastAPI 的 Web 应用层

> 本章在项目全景的基础上，进一步认识 FastAPI Web 应用层。  
> 学习重点是“一次请求如何进入系统”，暂不深入 Agent 内部算法。

## 1. 任务目标

完成本章后，应该能够回答：

1. FastAPI Web 层在整套受控多‑Agent 项目中职责边界是什么？哪些事做、哪些事绝对不做？
2. 后端程序的启动入口有哪两处，`main.py`与`app/app.py`职责区分？
3. Router、Schema、Dependency、Service 四者各自职责是什么，请求流经四者的先后顺序？
4. 前端发起配置更新请求，完整链路：`前端→Router→Schema校验→Service→写入.env`每一步发生了什么
5. Pydantic 的`BaseModel`、`RootModel`、`@field_validator`分别解决什么问题，在配置更新接口中如何使用？
6. REST API 与 SSE 在 Web 层定位、数据流向、适用场景的核心区别；为什么舆情长耗时 AI 任务需要两套通信配合？

## 2. Web 应用层的位置

在整体系统中，Web 应用层位于浏览器和分析引擎之间。

```mermaid
flowchart LR
    Browser["浏览器 / 前端"] --> Web["FastAPI Web 应用层"]
    Web --> Services["应用服务层"]
    Services --> Engines["Agent 与报告引擎"]
```

Web 层主要解决：

> 外部请求如何安全、清晰地进入系统。

它负责：

- 定义全部接口访问地址、HTTP 请求方法（GET/POST 等）
- 接收前端的请求，借助 Pydantic 完成请求参数合法性校验
- 通过依赖注入找到对应的业务 Service 服务
- 调用 Service 完成业务动作，Service 再向下调用 engines 引擎
- 将内部处理结果，组装成标准 HTTP 响应返回前端
- 捕获系统内部自定义异常，转换为符合语义的 HTTP 状态码与错误报文
- 通过 SSE 长连接向前端持续推送任务实时进度事件

它不直接负责：

> 所有下面业务逻辑，严禁写在 router、web 层代码，全部下沉到`engines`引擎层

- MySQL/Milvus 数据库召回、证据检索算法
- MediaAgent 公域网页搜索逻辑
- 各个 Agent 内部 Prompt 编排、LLM 调用逻辑
- HostAgent 跨源证据交叉研判、共识分歧生成裁决逻辑
- ReportEngine 报告模板组装、报告渲染生成逻辑

这些复杂逻辑分别位于 `engines/` 的对应模块中。

## 3. Web 层目录结构

```python
app/
├── app.py                         # FastAPI 应用对象实例、路由挂载、生命周期注册
├── dependencies.py                # 服务实例统一管理、FastAPI依赖注入定义
├── exceptions/
│   └── exception_handlers.py      # 全局异常处理器，内部异常转HTTP响应
├── routers/
│   ├── rest/
│   │   ├── research.py            # 舆情研究任务相关REST接口
│   │   ├── report.py              # 报告生成、下载、状态查询接口
│   │   ├── host.py                # Host主持人研讨记录查询接口
│   │   └── config.py              # 系统配置读写接口
│   └── sse/
│       └── research_progress.py   # SSE实时任务进度流接口
├── schemas/
│   ├── research_schema.py         # 研究任务请求、响应Pydantic模型
│   ├── report_schema.py           # 报告相关出入参模型
│   ├── host_schema.py             # Host研讨记录出入参模型
│   └── config_schema.py            # 配置接口专用出入参模型
└── services/
    ├── research/                  # 研究任务业务协调服务
    ├── report/                    # 报告业务协调服务
    ├── host/                      # Host研讨记录查询服务
    ├── realtime/                  # SSE事件转发、消息广播服务
    └── system/                    # 系统配置、生命周期管理服务

main.py                            # 项目程序启动入口，导入app.py，启动uvicorn服务
```

## 4. FastAPI 应用对象

`app/app.py` 是 Web 应用的装配入口。

核心代码可以概括为：

```python
# app.py
from fastapi import FastAPI
# from app.routers.rest import config_router
# from app.exceptions.exception_handlers import register_exception_handlers

# 创建FastAPI应用实例
app = FastAPI(
    description="舆情应用的FastAPI实例",
)

# @app.get / post / put (地址..)

# 注册全局异常处理器：把自定义异常映射为HTTP响应
# register_exception_handlers(app)

# 挂载路由
# app.include_router(config_router.router)
```

它负责：

- 创建 FastAPI 实例
- 注册应用生命周期
- 注册全局异常处理器
- 挂载 REST 路由
- 挂载 SSE 路由

`app.py` 只做“组装”，不写具体业务逻辑。

##  4. 配置模块接口实现

<img src="assets/image-20260907153935255.png" alt="image-20260907153935255" style="zoom:30%;" />

### 4.1 业务需求

配置页面需要两个能力：

1. **读取配置**：前端页面打开配置页，拉取系统当前配置；**API 密钥必须脱敏，原始密钥不能返回前端**。
2. **更新配置**：前端修改部分配置项，提交保存；只允许修改白名单内的 key；写入`.env`并且刷新内存配置；非法 key 直接拒绝。

> 业务约束
>
> 1. 更新配置之后，**已经正在运行的任务不会生效；只有新提交的舆情任务才会读取新配置**。
> 2. 只能修改白名单内配置，数据库密码、内部开关不在白名单，HTTP 接口不可读写。

### 4.2 接口文档

| 方法 | 接口路径      | 业务说明             | 请求体                                                       | 返回值                                 |
| :--- | :------------ | :------------------- | :----------------------------------------------------------- | :------------------------------------- |
| GET  | `/api/config` | 读取脱敏后的系统配置 | 无请求体                                                     | 返回`{"config":{key:value}}`，密钥脱敏 |
| POST | `/api/config` | 提交更新配置         | JSON 字典，只传需要修改的 key {"key":"新值" , "key":"value"} | `{"status":"ok"}`                      |

### 4.3 Schema：定义接口出入参数据契约

> 文件路径：`app/schemas/config_schema.py`
>
> 完成接口外壳之后，第二步定义接口的入参、出参 Pydantic 模型，完成字段校验。
>
> Schema 的价值：前后端统一数据说明书；请求非法在进入业务代码前拦截；自动生成 OpenAPI 文档。

```python
# app/schemas/config_schema.py
from pydantic import RootModel, BaseModel, field_validator, Field
from typing import Any

class ConfigUpdateRequest(RootModel[dict[str, Any]]):
    """
    配置更新请求体模型
    继承 RootModel[dict[str, Any]]：
    含义：整个HTTP请求体本身就是一个字典，而不是一个包含若干固定属性的对象。

    适用场景：配置更新，前端可以只提交部分需要修改的key，key集合不固定；
    不适合：字段固定的业务请求（例如创建任务），固定字段优先使用BaseModel。

    示例前端提交JSON：
    {
      "SEARCH_SWITCH": "AnspireAPI",
      "DB_PORT": 3306
    }
    解析完成之后：request.root 就是这个原始字典。

    对比BaseModel写法：
    class DemoRequest(BaseModel):
        name: str
        age: int
    BaseModel要求预先写死全部字段，如果前端传了类没有定义的字段，默认会被丢弃或者报错。
    """

    @field_validator("root")
    @classmethod  # @classmethod 是必须要加。在 Pydantic v2 中，@field_validator 要求被装饰的函数必须是类方法
    def not_empty(cls, value: dict[str, Any]) -> dict[str, Any]:
        """
        @field_validator：Pydantic V2字段校验装饰器
        在模型实例化阶段自动执行，**在进入路由函数之前完成校验**。

        :param cls: 类本身，校验器必须是@classmethod
        :param value: RootModel解析出来root对应的原始字典
        :return: 校验通过之后返回原始字典；返回值会覆盖root字段
        :raises ValueError: 校验失败抛出异常，FastAPI捕获后返回HTTP 422
        """
        if not value:
            raise ValueError("配置更新请求体不能为空!")
        return value


class ConfigResponse(BaseModel):
    """配置读取接口返回报文模型"""
    config: dict[str, Any] = Field(default_factory=dict, description="读取完成的脱敏配置字典")
```

关键知识点

1. BaseModel vs RootModel
   - `BaseModel`：字段固定，提前把所有字段写死；适合创建任务这类字段确定的接口。
   - `RootModel[dict[str,Any]]`：**整个请求体就是一个字典，key 动态可变**；适配配置部分更新场景。
   - 注意：`root`是模型**内部属性名**，前端 JSON 不需要外层包`{"root": {...}}`。
2. `@field_validator("root")`：**在校验阶段（路由执行之前）拦截非法入参**；例如空字典直接返回 422，不会执行路由内部代码。

### 4.4 定义config_router骨架

 Schema 已经完成，回到`config.py`，给路由绑定请求模型、响应模型；**但 Service 还没写，函数内部依旧 pass 占位**。

```python
# app/routers/rest/config.py
from typing import Any
from fastapi import APIRouter
# 导入刚刚编写完成的Schema
from app.schemas.config_schema import ConfigResponse, ConfigUpdateRequest

router = APIRouter(prefix="/api/config", tags=['系统配置应用路由'])

@router.get("", response_model=ConfigResponse, summary="读取系统配置")
def get_config_endpoint():
    """获取脱敏后的系统配置"""
    # TODO：后续接入Service实现，当前仅完成接口+Schema绑定
    pass

@router.post("", summary="更新系统配置")
def update_config_endpoint(request: ConfigUpdateRequest):
    """
    更新系统配置
    :param request: Pydantic校验之后的配置更新请求对象
    """
    # TODO：后续接入Service实现，当前仅完成接口+Schema绑定
    pass
```

> 此时效果：访问`/docs`，接口文档已经完整展示请求 JSON、返回 JSON 样例；提交空字典 POST 请求，Pydantic 直接返回 422；**但是接口调用会 pass 占位，没有真实读写配置能力**。

### 4.5 Service 业务层分析与定义

> 前置依赖说明
>
> `ConfigService` 内部导入使用了引擎层的配置工具模块：`engines/contracts/settings.py`。
>
> 该文件是整个项目全局配置的底层实现，**负责读取`.env`环境变量、提供全局配置单例、支持清空缓存重载配置**；`ConfigService`是 Web 层业务封装，它本身**不直接做.env 文件解析**，解析能力全部下沉到`settings.py`。
>
> 本小节先介绍底层`settings.py`的实现思路与完整源码，再讲解上层`ConfigService`业务服务。

#### 4.5.1 底层依赖：全局配置模块

文件路径：`engines/contracts/settings.py`

**模块实现思路**

1. 基于`pydantic‑settings.BaseSettings`实现，自动从项目根目录`.env`文件读取全部环境变量；
2. 使用`@lru_cache()`装饰器包装`get_settings()`，生成**进程全局缓存单例**，避免每次读取配置都重复解析`.env`文件；
3. 提供`reload_settings()`函数：清空 lru 缓存，再次调用`get_settings()`会重新加载磁盘上的`.env`，实现配置内存 “热刷新”；
4. 集中定义项目全部配置字段：数据库、LLM 模型、搜索服务、向量库、聚类等全部参数；
5. `model_config`配置：指定 env 文件路径，允许配置文件存在额外字段，大小写不敏感。

**settings.py 完整源码[直接复制]**

```python
# engines/contracts/settings.py
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# 项目根目录：当前文件向上回溯两层
PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]
# .env配置文件完整磁盘路径
ENV_FILE: str = str(PROJECT_ROOT / ".env")


class Settings(BaseSettings):
    """全局配置：由.env文件加载服务、模型、数据库、检索全部参数"""

    # ############################################################################
    # 1. 服务与网络基础配置 (Server Base Config)
    # ############################################################################
    HOST: str = Field("0.0.0.0", description="监听地址")
    PORT: int = Field(5000, description="监听端口")

    # ############################################################################
    # 2. 关系型数据库配置 (Relational Database Config)
    # ############################################################################
    DB_DIALECT: str = Field("mysql", description="数据库类型:mysql 或 postgresql")
    DB_HOST: str = Field("localhost", description="数据库主机")
    DB_PORT: int = Field(3306, description="数据库端口")
    DB_USER: str = Field("root", description="数据库用户名")
    DB_PASSWORD: str = Field("", description="数据库密码")
    DB_NAME: str = Field("media_crawler", description="数据库名称")
    DB_CHARSET: str = Field("utf8mb4", description="字符集")

    # ############################################################################
    # 3. LLM 引擎与 Agent 模型配置 (LLM Model Engines)
    # ############################################################################
    # --- Insight 角色模型 ---
    INSIGHT_ENGINE_MODEL_PROVIDER: str = Field(
        "openai", description="Insight 角色厂商(langchain provider)"
    )
    INSIGHT_ENGINE_MODEL_NAME: str = Field("kimi‑k2.6", description="Insight 角色模型名")
    INSIGHT_ENGINE_API_KEY: Optional[str] = Field(None, description="Insight 角色 API 密钥")
    INSIGHT_ENGINE_BASE_URL: Optional[str] = Field(
        "https://api.moonshot.cn/v1", description="Insight 角色 BaseUrl"
    )

    # --- Media 角色模型 ---
    MEDIA_ENGINE_MODEL_PROVIDER: str = Field(
        "openai", description="Media 角色厂商(langchain provider)"
    )
    MEDIA_ENGINE_API_KEY: Optional[str] = Field(None, description="Media 角色 API 密钥")
    MEDIA_ENGINE_MODEL_NAME: str = Field("gemini‑2.5‑pro", description="Media 角色模型名")
    MEDIA_ENGINE_BASE_URL: Optional[str] = Field(
        "https://aihubmix.com/v1", description="Media 角色 BaseUrl"
    )

    # --- Report 报告引擎模型 ---
    REPORT_ENGINE_MODEL_PROVIDER: str = Field(
        "openai", description="报告引擎厂商(langchain provider)"
    )
    REPORT_ENGINE_MODEL_NAME: str = Field("gemini‑2.5‑pro", description="报告引擎模型名")
    REPORT_ENGINE_API_KEY: Optional[str] = Field(None, description="报告引擎 API 密钥")
    REPORT_ENGINE_BASE_URL: Optional[str] = Field(
        "https://aihubmix.com/v1", description="报告引擎 BaseUrl"
    )

    # --- Host Agent 主控模型 ---
    HOST_MODEL_PROVIDER: str = Field("openai", description="HostAgent 厂商(langchain provider)")
    HOST_MODEL_NAME: Optional[str] = Field(None, description="HostAgent 模型名")
    HOST_API_KEY: Optional[str] = Field(None, description="HostAgent API 密钥")
    HOST_BASE_URL: Optional[str] = Field(None, description="HostAgent BaseUrl")

    # ############################################################################
    # 4. Web 外部搜索服务配置 (Web Search Services)
    # ############################################################################
    SEARCH_SWITCH: Literal["TavilyAPI", "AnspireAPI"] = Field(
        "TavilyAPI", description="Web 搜索提供方"
    )
    TAVILY_API_KEY: Optional[str] = Field(None, description="Tavily API 密钥")
    TAVILY_BASE_URL: Optional[str] = Field(
        "https://api.tavily.com/search", description="TAVILY BaseUrl"
    )
    ANSPIRE_API_KEY: Optional[str] = Field(None, description="Anspire API 密钥")
    ANSPIRE_BASE_URL: Optional[str] = Field(
        "https://plugin.anspire.cn/api/ntsearch/search", description="Anspire BaseUrl"
    )

    # ############################################################################
    # 5. 系统运行时与日志目录配置 (Runtime & Directory Paths)
    # ############################################################################
    RUNTIME_DIR: str = Field(str(PROJECT_ROOT / "var"), description="运行时数据根目录")
    LOG_DIR: str = Field(str(PROJECT_ROOT / "var" / "logs"), description="角色日志目录")

    # ############################################################################
    # 6. 向量检索与 Milvus 配置 (Vector Search & Milvus Config)
    # ############################################################################
    INSIGHT_VECTOR_ENABLED: bool = Field(
        False, description="是否为 InsightAgent 启用 Milvus 向量检索"
    )
    MILVUS_URI: str = Field("http://localhost:19530", description="Milvus 服务器地址(URI)")
    MILVUS_DB_NAME: str = Field("default", description="Milvus 数据库名称")
    MILVUS_INSIGHT_COLLECTION: str = Field(
        "insight_evidence", description="Milvus 证据集合(Collection)名称"
    )
    INSIGHT_EMBEDDING_MODEL: str = Field(
        "BAAI/bge‑m3", description="Insight 检索所使用的 Embedding 模型名称/路径"
    )
    INSIGHT_EMBEDDING_DEVICE: Optional[str] = Field(
        None, description="Embedding 模型运行设备，例如 'cuda' 或 'cpu'"
    )
    INSIGHT_DENSE_DIM: int = Field(1024, description="BGE‑M3 稠密向量维度")
    INSIGHT_VECTOR_TOP_K: int = Field(30, description="Milvus 每个检索通道的召回数量(Top K)")
    INSIGHT_VECTOR_FILTER_DAYS: int = Field(
        365, description="Milvus 检索的时间窗口天数限制；小于等于0则禁用时间过滤"
    )

    INSIGHT_SEMANTIC_ROUTING_ENABLED: bool = Field(
        True, description="是否为 InsightAgent 启用章节语义路由"
    )
    INSIGHT_SEMANTIC_ROUTING_MODEL: Optional[str] = Field(
        None,
        description="用于章节语义路由的 SentenceTransformer 模型路径/名称；为None回退INSIGHT_EMBEDDING_MODEL；仅用于章节路由，不影响Milvus"
    )

    # ############################################################################
    # 7. 语义聚类配置 (Semantic Clustering Config)
    # ############################################################################
    INSIGHT_CLUSTERING_ENABLED: bool = Field(True, description="是否为 InsightAgent 启用语义聚类")
    INSIGHT_CLUSTER_MODEL: Optional[str] = Field(
        None, description="用于语义聚类的 SentenceTransformer 模型路径或名称"
    )
    INSIGHT_CLUSTER_MAX_RECORDS: int = Field(50, description="用于语义聚类的最大证据记录条数限制")
    INSIGHT_CLUSTER_MAX_CLUSTERS: int = Field(
        5, description="最大允许划分的语义聚类簇数，桶的数量"
    )
    INSIGHT_CLUSTER_MIN_CLUSTER_SIZE: int = Field(
        10, description="期望的最小语义聚类簇大小，桶的记录数量"
    )

    model_config = SettingsConfigDict(
        env_file=ENV_FILE, # 根据env_file=ENV_FILE读取磁盘项目根目录.env文本；
        env_prefix="",     # 环境变量前缀 环境变量前缀。例如设置env_prefix="APP_"，那么模型字段DB_HOST会去读环境变量APP_DB_HOST。
        case_sensitive=False, # 是否区分大小写
        extra="allow", # 是否允许额外的配置项 控制.env文件里面出现模型没有定义的额外 key如何处理。
        # extra="allow" # 允许，忽略多余字段，不抛异常；
        # extra="forbid" # 禁止，读到未知 key 直接抛出校验异常，程序启动失败；
    )


@lru_cache()
def get_settings() -> Settings:
    """获取带缓存的全局配置单例
    默认只会读取一次磁盘.env；后续全部复用内存对象
    """
    return Settings()


def reload_settings() -> Settings:
    """清理缓存以触发配置热更新
    只清空内存缓存，**不会修改磁盘.env文件**；
    调用之后再次get_settings()会重新从磁盘加载.env
    """
    get_settings.cache_clear()
    return get_settings()
```

**技术点说明:**

普通`pydantic.BaseModel`：主要用来解析 HTTP JSON 请求、内存字典数据。

`pydantic‑settings.BaseSettings`：**专门用来读取配置**，可以自动从三处来源加载字段值，优先级：

①操作系统真实环境变量 > ②`.env`磁盘文件 > ③类里面 Field 写的默认值。

BaseSettings = 「.env 文件解析器」+「Pydantic 类型校验器」，把杂乱的文本`.env`，变成类型安全的 Python 对象。

假设你的 Settings 类只定义了两个字段：

```
class Settings(BaseSettings):
    db_host: str
    db_port: int
    # 只声明 db_host、db_port
```

你的`.env`文件内容：

```
db_host=127.0.0.1
db_port=3306
redis_url=redis://127.0.0.1  # !!!重点：redis_url 在 Settings类没有定义！属于多余key
```

1. `extra="allow"`读到redis_url，这个 key 类里面不存在。不会报错；

   会把这个多余的值存到 settings 对象里面，可以读取 `settings.redis_url`

   >  特点：保留这个额外属性，对象上能访问。

2. `extra="ignore"`读到redis_url，这个 key 类里面不存在。不会报错；直接扔掉这个值，不会加到 settings 对象上，不能访问 settings.redis_url

   > 特点：直接丢弃多余 key，不保存。

3. `extra="forbid"`（禁止）读到redis_url，类里面没有这个字段。直接抛出校验异常，程序启动失败。

> 生产推荐：防止手敲.env 的时候，把字段名拼写错误（比如把 db_host 写成 db_hos），程序直接报错，快速发现笔误。

#### 4.5.2 settings 模块与 ConfigService 职责边界

| 模块                                | 职责                                                         | 能不能修改磁盘.env       |
| :---------------------------------- | :----------------------------------------------------------- | :----------------------- |
| `engines.contracts.settings`        | 读取解析`.env`、内存缓存、重载内存缓存；**只负责读配置**     | 完全不写磁盘             |
| `app.services.config.ConfigService` | Web 业务层：白名单过滤、密钥脱敏、调用 dotenv 写入磁盘、调用 reload_settings 刷新内存；**读写双能力** | 使用 dotenv 修改磁盘.env |

> 一句话记忆：
>
> `settings.py`只管**读配置、管内存缓存**；
>
> `ConfigService`是 Web 业务外壳，负责**安全校验、磁盘写入、调用 settings 做内存刷新**。

#### 4.5.3  Service 业务层分析&实现

现状：接口、Schema 已经定义完成；但是 Router 里面不能直接写读写`.env`、密钥脱敏、白名单校验逻辑。

**为什么业务逻辑要下沉 Service，不能写在 Router:** 

1. Router 是 HTTP 层，职责只处理协议：接收请求、参数转发、组装响应；**业务逻辑不应该侵入 HTTP 路由层**；
2. 这套配置读取、更新逻辑，后续 CLI 脚本、单元测试也需要复用；如果写死在 Router，脱离 FastAPI 就无法调用；
3. 业务逻辑集中在 Service，方便单元测试；可以直接调用 Service 方法，不需要发起 HTTP 请求；也可以对上层入参做 mock；
4. 关注点分离：Router 关心 “HTTP 怎么收怎么返回”；Service 关心 “配置业务怎么做”。

**文件路径：`app/services/config/config_service.py`业务梳理，Service 需要实现两个核心方法:**

1. `get_config_info()`
   - 遍历配置白名单；
   - 调用`get_settings()`读取内存全局配置；
   - 对`*_API_KEY`密钥字段做掩码脱敏；
   - 返回脱敏之后的配置字典，给前端页面回显。
2. `update_config_info(config_info: dict[str,Any])`
   - 白名单过滤入参字典；不在白名单的 key 直接丢弃；全部非法则抛`ValueError`；
   - 使用`dotenv.set_key()`逐条写入磁盘`.env`；
   - 调用`reload_settings()`清空 lru 缓存，内存重新加载配置；
   - 调用`get_config_info()`返回脱敏后的最新配置。

**完整 Service 源码**

```python
# app/services/config/config_service.py
from typing import Any
#导入引擎层底层配置工具：读配置、重载配置、获取.env磁盘路径
from engines.contracts.settings import get_settings, reload_settings, ENV_FILE
from dotenv import set_key
import os

# ---------------- 配置白名单 ----------------
# 允许通过HTTP接口读写、修改.env的key清单
# 硬性约束：必须和engines.contracts.settings.Settings类定义字段一一对应；
# 不在白名单的配置项，前端接口禁止读取、禁止修改，保障系统安全。
ALLOWED_CONFIG_KEYS = [
    "DB_HOST", "DB_PORT", "DB_USER", "DB_NAME",
    "INSIGHT_ENGINE_API_KEY", "INSIGHT_ENGINE_BASE_URL", "INSIGHT_ENGINE_MODEL_NAME", "INSIGHT_ENGINE_MODEL_PROVIDER",
    "MEDIA_ENGINE_API_KEY", "MEDIA_ENGINE_BASE_URL", "MEDIA_ENGINE_MODEL_NAME", "MEDIA_ENGINE_MODEL_PROVIDER",
    "REPORT_ENGINE_API_KEY", "REPORT_ENGINE_BASE_URL", "REPORT_ENGINE_MODEL_NAME", "REPORT_ENGINE_MODEL_PROVIDER",
    "HOST_API_KEY", "HOST_BASE_URL", "HOST_MODEL_NAME", "HOST_MODEL_PROVIDER",
    "SEARCH_SWITCH", "TAVILY_API_KEY",
    "ANSPIRE_API_KEY", "ANSPIRE_BASE_URL"
]


def _mark_secret(value: str) -> str:
    """
    密钥脱敏工具函数
    对API_KEY这类敏感密钥字段掩码处理：只保留末尾4位，前面全部替换为****；
    前端页面只展示脱敏后的字符串，完整密钥不会返回前端，降低密钥泄露风险。

    :param value: 原始完整密钥字符串
    :return: 脱敏后的掩码字符串；空输入返回空字符串
    """
    if not value:
        return ""
    return f"****{value[-4:]}"


class ConfigService:
    """
    配置服务：负责读取、更新系统.env配置
    两大核心能力：
    1. 读取配置：从pydantic‑settings的Settings读取配置；对API_KEY等敏感字段做脱敏，再返回给前端；
    2. 更新配置：执行白名单校验；写入.env磁盘文件；内存重载settings配置实例，刷新进程内配置；

    注意：
    1. 修改.env之后，**已经运行中的Agent任务不会自动生效；新提交的任务才会使用新配置**。
    2. 本服务依赖底层 engines.contracts.settings，settings只负责读配置、管理内存缓存；真正磁盘写入由dotenv完成。
    """
    def get_config_info(self) -> dict[str, Any]:
        """
        获取前端展示用配置信息
        遍历白名单全部key，读取全局settings实例；API密钥调用_mark_secret做掩码脱敏。

        :return: dict 配置字典，所有密钥字段已经脱敏
        """
        config_info: dict[str, Any] = {}
        # 获取全局缓存的Settings单例实例（底层来自engines.contracts.settings）
        settings = get_settings()
        for key in ALLOWED_CONFIG_KEYS:
            # 从settings对象反射读取配置值，key不存在返回None
            raw_value: str = getattr(settings, key, None)
            # None转为空字符串，避免返回None给前端造成JSON序列化异常
            raw_value = raw_value or ""
            # 如果是密钥类字段，执行脱敏；普通字段原样返回
            if key.endswith("_API_KEY"):
                # xxxx ->  xxx****  ||  ****xxxx -> 标准的脱敏
                config_info[key] = _mark_secret(raw_value)
            else:
                config_info[key] = raw_value
        return config_info

    def update_config_info(self, config_info: dict[str, Any]) -> dict[str, Any]:
        """
        执行配置更新主流程
        步骤：
        1. 过滤入参：只保留ALLOWED_CONFIG_KEYS白名单里面的key，非法key直接丢弃，拒绝修改；
        2. 循环调用dotenv set_key，逐条写入磁盘.env文件；
        3. 调用reload_settings()，内存重新加载.env，刷新进程内部Settings实例；
        4. 调用get_config_info返回脱敏后的最新配置给前端。

        :param config_info: 前端提交的待更新配置字典
        :return: 更新完成、脱敏后的配置字典
        """
        # 过滤：只允许白名单内key，防御前端尝试修改不允许的配置项
        valid_update_items = {
            k: v for k, v in config_info.items()
            if k in ALLOWED_CONFIG_KEYS
        }
        if not valid_update_items:
            raise ValueError("提交的配置项全部不在允许修改白名单内，拒绝更新！")

        # 逐条写入磁盘.env文件
        for key, value in valid_update_items.items():
            # dotenv set_key 写入.env磁盘文件；ENV_FILE来自settings模块导出的磁盘路径常量
            # dotenv  load / set_key -> 更新 .env文件
            
            set_key(dotenv_path=ENV_FILE, key_to_set=key, value_to_set=str(value))

        # 关键：磁盘写完之后，内存中重载settings实例，进程内部立刻拿到新配置
        # reload_settings()只清空lru缓存，重新读磁盘，本身不写磁盘
        reload_settings()

        # 返回脱敏后的最新配置给前端页面展示
        return self.get_config_info()
```

### 4.6 Dependency：定义服务依赖注入

> 在每一个路由函数内部直接`service = ConfigService()`，每次 HTTP 请求到来都新建一份 Service 实例。
>
> 弊端：
>
> 1. 重复实例化，对象无法复用；
> 2. 如果后续 Service 内部维护内存状态、连接池，多实例会造成状态错乱、资源浪费；

#### 4.6.1 依赖注入设计思想

FastAPI 的`Depends()`依赖注入核心收益：

1. **统一管理对象生命周期**：可以全局创建单例，整个 Web 应用复用同一个`ConfigService`；
2. **解耦**：Router 只声明 “我需要 ConfigService”，**不关心对象怎么实例化**；
3. **集中管控**：后续新增`ResearchService`、`ReportService`、`HostService`全部统一在`dependencies.py`维护，集中管理全部业务服务。

**案例 1：基础单例注入（统一生命周期，全局单例）**

文件 `demo1_singleton.py`

```python
from typing import Annotated
from fastapi import Depends, FastAPI

app = FastAPI()

# 业务服务类
class ConfigService:
    def __init__(self):
        print("==== ConfigService 实例被创建【全局只执行一次】====")
        self.version = "v1.0"

# 全局：应用启动就实例化，全局唯一单例
_global_config_svc = ConfigService()

# 依赖getter
def get_config_service() -> ConfigService:
    return _global_config_svc

# 类型别名
ConfigDep = Annotated[ConfigService, Depends(get_config_service)]

# 路由：直接声明依赖
@app.get("/demo1")
def demo1(cfg: ConfigDep):
    return {"service_version": cfg.version, "id": id(cfg)}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("demo1_singleton:app", reload=True)
```

 运行效果：

1. 启动服务，控制台立刻打印 `==== ConfigService 实例被创建【全局只执行一次】====`(2次)
2. 多次访问 `http://127.0.0.1:8000/demo1`
3. 返回的`id`**永远相同**，全程复用同一个对象；不会反复 new。

> 对比：如果路由内部每次`ConfigService()`，每次请求 id 都会变，反复创建实例。

**案例 2：嵌套依赖（要点 2：自动递归解析依赖，Depends 核心强项）**

文件 `demo2_nested_dep.py`

```python
from typing import Annotated
from fastapi import Depends, FastAPI

app = FastAPI()

# 第一层服务
class ConfigService:
    def __init__(self):
        self.redis_url = "redis://127.0.0.1:6379"

def get_config() -> ConfigService:
    return ConfigService()
ConfigDep = Annotated[ConfigService, Depends(get_config)]

# 第二层服务，依赖 ConfigService
class RedisService:
    def __init__(self, cfg: ConfigService):
        self.redis_addr = cfg.redis_url
        print(f"RedisService 初始化，连接地址：{self.redis_addr}")

# getter 依赖 ConfigDep，自动注入上层依赖
def get_redis(cfg: ConfigDep) -> RedisService:
    return RedisService(cfg)
RedisDep = Annotated[RedisService, Depends(get_redis)]

# 路由只需要声明最底层依赖，框架自动一层层解析
@app.get("/demo2")
def demo2(redis: RedisDep):
    return {"redis_addr": redis.redis_addr}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8001)
```

运行效果：

访问`/demo2`，FastAPI 自动：

1. 先执行`get_config()`拿到 ConfigService
2. 把 ConfigService 自动传给`get_redis()`，生成 RedisService

> 依赖链自动递归，**不用手动写实例化顺序**。
>
> 依赖层级再多，写法不变。

**案例 3：yield 实现【请求级依赖】，请求结束自动释放资源**

文件 `demo3_yield_request_scope.py`

```python
from typing import Annotated
from fastapi import Depends, FastAPI

app = FastAPI()

class DBSession:
    def __init__(self):
        print(">>> 创建数据库连接")
    def query(self):
        return "查询结果"
    def close(self):
        print("<<< 关闭数据库连接，释放资源")

# getter 使用 yield
def get_db_session():
    sess = DBSession()
    try:
        yield sess   # 交给路由使用
    finally:
        sess.close() # 请求处理完毕，**自动执行，释放资源**

DBDep = Annotated[DBSession, Depends(get_db_session)]

@app.get("/demo3")
def demo3(db: DBDep):
    res = db.query()
    return {"data": res, "obj_id": id(db)}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8001)
```

运行效果：

每次访问接口：

1. `>>> 创建数据库连接`
2. 执行路由逻辑
3. 请求返回之后，自动执行`finally`，打印`<<< 关闭数据库连接`

> 每一次 HTTP 请求，都是全新 DBSession 实例；请求结束自动关闭连接。
>
> 这个能力，**单纯导入全局变量根本实现不了**！

#### 4.6.2  业务依赖注入实现：Annotated版

文件路径：`app/dependencies.py`

```python
# app/dependencies.py
from typing import Annotated
from fastapi.params import Depends
# 导入已经编写完成的业务Service类
from app.services.config.config_service import ConfigService

# ========== 1. 全局单例：程序启动阶段实例化一次 ==========
# 应用启动时创建唯一ConfigService实例，全路由共享这一份对象
_config_service = ConfigService()


def get_config_service() -> ConfigService:
    """
    依赖获取回调函数
    FastAPI收到HTTP请求，会自动调用本函数，返回全局单例ConfigService。
    注意：Depends不能直接传入实例，必须传入可调用函数。
    """
    return _config_service


# ========== 2. 依赖类型别名（工程最佳实践） ==========
"""
Annotated[真实业务类型, Depends(回调函数)]
- 第一个参数 ConfigService：给IDE静态类型检查、代码智能提示使用；
- 第二个参数 Depends(get_config_service)：告诉FastAPI，如何获取这个依赖对象；
- ConfigServiceDep：类型别名，后续所有Router入参直接写这个别名，代码简洁。
"""
ConfigServiceDep = Annotated[
    ConfigService,
    Depends(get_config_service)
]

# xx = Depends(get_config_service)
# xx = Annotated[类型,Depends(get_config_service)]  -> 开发工具有类型提示


# --------------------------
# 后续扩展：其他业务服务同样在这里注册
# ResearchServiceDep、ReportServiceDep、HostServiceDep ...
# --------------------------
```

### 4.7 完善 config_router 路由

> 前置状态：
>
> 1. Schema 模型（`ConfigUpdateRequest`、`ConfigResponse`）已经完成；
> 2. Service 业务层`ConfigService`开发完成，可独立单元测试；
> 3. `dependencies.py`定义好`ConfigServiceDep`依赖注入别名；
> 4. ⚠当前`config.py`路由还只是**骨架版本，函数内部全部 pass 占位**。

文件路径：`app/routers/rest/config.py`

#### 4.7.1 Router 骨架（改造前，旧版本 pass 占位）

```python
# app/routers/rest/config.py 改造前：骨架版本
from typing import Any
from fastapi import APIRouter

router = APIRouter(prefix="/api/config", tags=['系统配置应用路由'])

@router.get("", summary="读取系统配置")
def get_config_endpoint():
    """获取脱敏后的系统配置"""
    # TODO 后续接入Schema、Service完成实现，当前骨架占位
    pass

@router.post("", summary="更新系统配置")
def update_config_endpoint():
    """更新系统配置"""
    # TODO 后续接入Schema、Service完成实现，当前骨架占位
    pass
```

#### 4.7.2 完善之后完整 Router 

```python
# app/routers/rest/config.py 
from typing import Any
from fastapi import APIRouter
# 1.导入Pydantic Schema：出入参契约
from app.schemas.config_schema import ConfigResponse, ConfigUpdateRequest
# 2.导入依赖注入别名，路由自动拿到ConfigService单例
from app.dependencies import ConfigServiceDep

# 路由对象，统一url前缀 /api/config，OpenAPI文档分组标签
router = APIRouter(prefix="/api/config", tags=['系统配置应用路由'])


@router.get("", response_model=ConfigResponse, summary="读取系统配置")
def get_config_endpoint(service: ConfigServiceDep):
    """
    获取系统当前允许对外展示的配置信息。
    > Router职责：仅接收http请求，调用service，组装返回；不实现业务。

    :param service: FastAPI通过Depends自动注入全局单例ConfigService
    :return: ConfigResponse 结构化脱敏配置返回对象
    """
    # 直接调用Service业务方法，全部业务逻辑下沉Service
    config_info_dict: dict[str, Any] = service.get_config_info()
    return ConfigResponse(config=config_info_dict)


@router.post("", summary="更新系统配置")
def update_config_endpoint(
        # Pydantic自动解析HTTP JSON请求体，执行@field_validator校验
        request: ConfigUpdateRequest,
        # 依赖注入得到Service单例
        service: ConfigServiceDep
):
    """
    更新系统配置接口。
    1. HTTP请求体进入路由前，Pydantic ConfigUpdateRequest完成校验，空字典直接返回422；
    2. Router不直接读写.env文件，业务全部交给ConfigService处理；
    3. Service抛出的ValueError业务异常，向上抛出，交给全局异常处理器统一处理。

    :param request: RootModel封装后的更新配置字典，使用 request.root 获取原始dict
    :param service: 依赖注入的配置服务实例
    :return: 简单成功状态报文
    """
    # request.root：RootModel内部属性，拿到前端提交的原始配置字典
    service.update_config_info(request.root)
    return {"status": "ok"}
```

## 5. 运行启动和测试

### 5.1 在 app.py 挂载路由

> 前置状态：`config.py`路由已经全部编码完成；但是路由对象还没有注册到 FastAPI app 实例；访问`/api/config`会报 404。
>
> 文件路径：`app/app.py`
>
> 职责：FastAPI 应用装配入口；**只做装配，不写业务逻辑**；主要工作：
>
> 1. 创建 FastAPI 实例；
> 2. 注册全局异常处理器（下一节实现）；
> 3. 注册应用生命周期钩子（呼应前面章节 Host 事件监听器启动注册）；
> 4. `app.include_router()`挂载各个业务 router；
> 5. 后续在此文件继续挂载 research、report、host、sse 等其他路由。

```python
# app/app.py
from fastapi import FastAPI
# 导入我们已经写好的配置模块router对象
from app.routers.rest import config
# 导入全局异常处理器注册函数（下一节实现）
from app.exceptions.exception_handlers import register_exception_handlers

# 创建FastAPI应用实例
app = FastAPI(
    title="尚舆受控多‑Agent舆情分析系统",
    description="Web接入层：薄路由，重引擎；配置模块接口演示",
)

# ---------- 1.注册全局异常处理器 ----------
# register_exception_handlers(app)

# ---------- 2.注册应用生命周期钩子（重要，和前面源码章节打通） ----------
# 应用启动回调：AppLifecycleManager，服务启动阶段完成HostAgent事件监听器注册
# 代码此处省略，详见项目完整源码
# @app.on_event("startup")
# async def startup_event():
#     lifecycle_manager = AppLifecycleManager()
#     await lifecycle_manager.on_startup()

# ---------- 3.挂载业务路由 ----------
# 挂载配置模块路由
app.include_router(config.router)

# 后续项目扩展，在这里依次挂载其他业务路由
# app.include_router(research_router.router)
# app.include_router(report_router.router)
# app.include_router(host_router.router)
# app.include_router(sse_router.router)
```

### 5.2 main.py添加启动入口 

位置: `main.py`

```python
import uvicorn
from app.app import app
from engines.contracts.settings import get_settings

uvicorn.run(app=app,host=get_settings().HOST,port=get_settings().PORT)
```

启动 uvicorn 之后，访问 `http://127.0.0.1:5000/docs`

### 5.3 启动前端项目测试

```
cd  front
npm install 
npm run dev
```

测试发现配置文件带有 ``

```python
# 写入.env文件持久保存，quote_mode="never" 不自动加引号 ''  否则 .env  KEY = 'value'
set_key(ENV_FILE, key, value, quote_mode="never")
```

## 6. 全局异常处理

> 前置状态：配置接口全部编码完成，路由已经挂载；但是 Service 抛出业务异常（例如白名单全部非法`raise ValueError("提交的配置项全部不在允许修改白名单内，拒绝更新！")`），框架会直接返回 500，把 Python 堆栈暴露给前端，不安全，前端难以解析错误。

### 6.1 设计目标

1. **业务异常统一翻译 HTTP 状态码与标准 JSON 格式**，统一返回格式`{"detail":"错误描述"}`；
2. **禁止把 Python 原始堆栈返回给前端**；后端日志完整记录异常堆栈，用于开发排错；
3. Service、Router 业务代码**不需要到处写 try‑except**；业务层只负责 raise 对应语义异常；异常交给框架统一拦截处理；
4. 区分异常语义：
   - `ValueError`：入参 / 业务参数非法 → HTTP 400 Bad Request；
   - `LookupError`：资源找不到 → HTTP 404 Not Found；
   - `RuntimeError`：业务状态冲突，例如任务状态不允许操作 → HTTP409 Conflict；
   - 其他未捕获兜底 Exception → HTTP500，日志记录完整堆栈，对外只返回简短错误消息。

### 6.2 完整源码

文件路径：`app/exceptions/exception_handlers.py`

```python
# app/exceptions/exception_handlers.py
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from loguru import logger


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

    @app.exception_handler(ValueError)
    async def handle_invalid_input(_request: Request, exc: ValueError) -> JSONResponse:
        """参数、业务校验失败，映射400 Bad Request；配置更新白名单非法会抛出该异常"""
        return JSONResponse(
            status_code=400,
            content={"detail": str(exc)}
        )

    @app.exception_handler(RuntimeError)
    async def handle_state_conflict(_request: Request, exc: RuntimeError) -> JSONResponse:
        """业务状态冲突，例如任务已经完成不允许再次操作，映射409 Conflict"""
        return JSONResponse(
            status_code=409,
            content={"detail": str(exc)}
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        """兜底全局未知异常
        后端loguru记录完整堆栈，方便排错；
        对外返回简短提示，绝对不能把traceback堆栈返回前端。
        """
        logger.exception(f"服务端未捕获异常: {exc}")
        return JSONResponse(
            status_code=500,
            content={"detail": f"服务内部异常：{str(exc)}"}
        )
```

技术点: `@app.exception_handler(异常类)` 装饰器

`@app.exception_handler(SomeException)` 是 FastAPI 提供的**异常注册装饰器**：

1. 把「Python 异常类型」和「异常处理函数」建立映射关系，保存到 FastAPI app 对象内部的映射表；
2. HTTP 请求处理链路中，如果代码抛出异常，**并且没有被本地 try‑except 捕获**，异常会向上冒泡到 FastAPI 框架；
3. FastAPI 遍历内部异常映射表，**优先匹配最精确的子类异常**；匹配成功，执行对应的 handler 函数；
4. handler 函数返回`JSONResponse`对象，作为本次 HTTP 最终响应返回浏览器。

> 关键前提：**异常不能在 Service、Router 内部被 try‑except 吃掉！**
>
> 如果 Service 内部写了`try: ... except ValueError: return {"err":"xxx"}`，异常就被就地消化，不会冒泡到全局异常处理器，全局 handler 完全不会执行。

**handler 函数签名规范**

```
async def handle_xxx(_request: Request, exc: SomeException) -> JSONResponse:
```

1. 必须两个入参：

   - `_request: Request`：当前 HTTP 请求对象；下划线`_request`代表本 handler 没有使用请求对象，是编码习惯；
   - `exc: 捕获到的异常实例`，可以读取`exc.args`、`str(exc)`拿到异常描述；

2. 返回值：

   必须返回 Response 子类（JSONResponse/PlainTextResponse 等），不能返回 dict！

3. 函数可以是`async`异步函数，也可以是普通同步函数；FastAPI 两种都支持。

### 6.3 绑定全局异常

位置: `app/app.py`

```python
from fastapi import FastAPI
from app.routers.rest import config
from app.exceptions.exception_handlers import register_exception_handlers

app = FastAPI(description="尚舆")

# 注册全局异常处理器
register_exception_handlers(app)

# 注册其他层路由处理
app.include_router(config.router)
```

