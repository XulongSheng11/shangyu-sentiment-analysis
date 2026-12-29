# 02_研究任务编排与双 Agent 运行骨架 && 基础设施

本章核心讲解：**受控多‑Agent 的任务总调度 Orchestrator、InsightAgent（私域研究智能体）、MediaAgent（公域研究智能体）的整体运行骨架、基础设施（事件总线、任务上下文、产物目录、Pydantic 契约）**。

本章学习目标

1. 理解从前端提交任务，Web 层到 engines 引擎层完整的调用流转；分清 Web 层职责与引擎层职责边界，继续巩固**薄路由、重引擎**；
2. 掌握 Orchestrator 任务编排器的定位：受控多‑Agent 的总调度中心，**不做业务研判，只负责任务生命周期、Agent 调度、事件分发、维度配对触发 HostAgent**；
3. 读懂双 Agent（InsightAgent、MediaAgent）的运行骨架，理解二者输入、输出、数据源差异，二者并行执行的设计；
4. 掌握引擎层四大基础设施：内存事件总线`event_bus`、任务上下文`TaskContext`、任务产物磁盘隔离目录、contracts 数据契约；
5. 理解 SECTION_READY 事件的含义：单维度分析完成事件，以及该事件如何驱动后续 Host 裁判 Agent；
6. 能够区分：**Agent 业务逻辑、编排调度逻辑、底层基础设施三者的职责边界**；
7. 能够读懂核心源码骨架，理清任务从创建→双 Agent 并行执行→产出维度章节→发布 SECTION_READY 事件的完整流程。

## 1. 编排双Agent流程概览

> 前端页面输入舆情研判主题，提交研究任务。整体链路严格分层，Web 层只做接入与协调，真正的多 Agent 分析全部下沉`engines`引擎层。

<img src="assets/image-20260907190525197.png" alt="image-20260907190525197" style="zoom:83%;" />

**调用流程说明:** 

1. 前端发起任务请求，到达 Web 路由；路由仅负责接收 HTTP 请求，交给`ResearchService`；
2. `ResearchService`属于 Web 层服务：完成入参合法性校验、参数格式转换，**不执行任何 Agent、LLM 分析逻辑**，调用引擎层`Orchestrator`入口；
3. `Orchestrator`生成唯一`task_id`，初始化`TaskContext`任务上下文，创建`var/{task_id}`完整产物目录，**优先注册事件监听（规避内存事件总线无回放的坑）**；
4. 通过`asyncio.gather()`**任务级并行拉起 InsightAgent、MediaAgent**；两个 Agent 互相独立；
5. InsightAgent：读取 MySQL 社交数据 + Milvus 向量库；按照 contracts 预定义的五维框架，**维度串行执行**；每完成一个维度，写入磁盘章节产物，向事件总线发布`SECTION_READY(task_id, section_key, source="insight")`；
6. MediaAgent：调用外部搜索 API 获取新闻资讯；同样遍历五维框架串行处理每个维度；每完成一个维度，落盘产物，发布`SECTION_READY(task_id, section_key, source="media")`；
7. 事件总线接收事件，交给`SectionPairStore`维度配对器；**同一个 task_id、同一个 section_key，同时收到 insight 与 media 两份 SECTION_READY，才触发 HostAgent 对该维度执行交叉研判**；
8. 后续 HostAgent、ReportEngine 生成报告，全部产物持久化在`var/{task_id}`，全链路可审计、可复现；事件总线的轻量事件经由 SSE 转发给前端展示进度。

## 2. 引擎层前置公共基础设施

> 在正式进入编排与 Agent 业务之前，先学习引擎层通用基础设施；这些组件**不属于任何一个业务 Agent，被 Orchestrator、InsightAgent、MediaAgent、HostAgent 共同复用**。
>
> 原有教案顺序：**统一日志 → contracts 统一模型调用 → 重试器 → 内存事件总线**。

### 2.1 统一日志组件

文件：`engines/common/logger.py`

多 Agent 多任务并发场景下，如果每个 Agent 各自随意打印日志，日志会混杂在一起，很难按`task_id`过滤某一次任务的完整运行记录。

统一日志组件基于`loguru`做二次封装，提供如下能力：

1. **日志上下文注入**：每一条日志自动携带`task_id`、`agent_name`（InsightAgent/MediaAgent/HostAgent），多任务并发时可以快速筛选单个任务的全部日志；
2. 日志分级：`debug/info/warning/error`；区分调试信息、业务进度、告警、异常；
3. **文件 + 控制台双输出**：控制台方便开发调试；磁盘日志写入`var/logs`目录，持久化保存，便于线上排错；
4. 异常日志专用接口：异常发生时使用`logger.exception()`自动捕获完整堆栈信息；
5. 封装 Agent 实例的快捷日志方法：后续`BaseResearchNode`基类会直接复用本组件，Agent 业务代码不需要重复构造日志对象。

```python
from contextlib import contextmanager
from pathlib import Path

from loguru import logger

from engines.contracts.agent_rules import ROLE_KEY
from engines.contracts.settings import get_settings


@contextmanager
def route_logs_by_role(role: ROLE_KEY):
    """根据Agent的角色分发日志"""
    log_handler_id = None
    settings = get_settings()
    LOG_DIR = Path(settings.LOG_DIR)

    with logger.contextualize(role=role):
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            handler_id = logger.add(
                str(LOG_DIR / f"{role}.log"),
                format=(
                    "{time:YYYY-MM-DD HH:mm:ss} | {level} | "
                    "[{extra[role]}] {name} - {message}"
                ),
                level="INFO",
                encoding="utf-8",
                rotation="1 MB",
                # 开启filter：只有带role并且等于当前role的记录才进这个文件
                filter=lambda record: record["extra"].get("role") == role,
            )
            yield
        finally:
            if log_handler_id is not None:
                logger.remove(log_handler_id)
```

角色日志不是 Insight 或 Media 独有的业务逻辑，而是所有 Agent 都需要的运行设施。因此它由编排器统一使用：

```python
with route_logs_by_role(role):
    await agent_handler(...)
```

Agent 内部只负责正常调用 `logger.info()`、`logger.warning()` 或 `logger.error()`，不需要自己创建文件 handler。

**知识点1:** 什么是上下文管理器?

> 通俗理解：**上下文管理器 = 一套「进入前做准备，退出后做清理」的代码模板**。
>
> 上文
>
> 我们的业务代码
>
> 下文
>
> 现实例子：打开文件

```
# 原生写法
f = open("demo.txt","w")
f.write("hello")
f.close()
```

风险：`write()`中间抛异常，`f.close()`不会执行 → 文件句柄泄露。

于是 Python 提供`with`语法：

```
with open("demo.txt","w") as f:
    f.write("hello")
# 离开with块，无论正常结束 / 代码抛异常，自动执行close()关闭文件
```

核心能力：

1. **进入`with`代码块：执行初始化 / 准备工作**（打开文件、创建日志 handler、注入日志上下文）
2. **执行 with 缩进内部的业务代码**
3. **离开`with`代码块（两种情况：正常跑完、中间抛出异常）：强制执行清理 / 回收资源**（关闭文件、移除日志 handler、释放句柄）

凡是需要：**申请资源 → 使用资源 → 无论如何必须释放资源** 的场景，都适合上下文管理器。

> 本项目`route_logs_by_role`就是典型：
>
> - 进入 with：新增日志文件 handler、注入`role`上下文（申请日志输出资源）
> - with 内部：执行业务 Agent 代码，打印日志
> - 退出 with：**必须移除刚刚新增的 handler，防止 handler 残留，日志重复打印**；哪怕 Agent 内部代码抛异常，清理逻辑也要跑。

Python 有两种实现上下文管理器方式：

1. 类方式：实现 `__enter__()` + `__exit__()` 魔术方法（`open()`底层就是这个）；写起来代码比较多。
2. 装饰器方式：`@contextmanager`，**把一个普通生成器函数，快速转换成上下文管理器**，本项目用的就是这种。

**知识点2:** `@contextmanager` 装饰器到底做什么

> 导入：`from contextlib import contextmanager`，是 Python 标准库，不需要第三方包。

语法格式模板

```
@contextmanager
def 你的函数(入参):   with 你的函数(xxx) | as xx:
    # ==========【进入with块时执行：初始化、申请资源】==========
    准备逻辑... [上文]

    yield  # ⭐关键暂停点！ [调用with内的业务逻辑]
    yield 值 

    # ==========【离开with块时执行：清理、释放资源】========== [下文]
    清理逻辑...
```

执行时序拆解（非常重要，教案可以画时序）：

1. 遇到代码 `with 你的函数(xxx):`

2. 执行函数**yield 之前全部代码**：做初始化、申请资源；

3. 执行到`yield`，函数在这里暂停！把执行权交给`with`缩进里面的业务代码；

   > yield 后面**没有 return 值的时候，`as 变量`拿不到东西，本项目就是这种，所以没有写 `with route_logs_by_role("insight") as xxx:`**

4. with 内部的业务代码开始跑；

5. 当 with 块执行完毕（两种场景）：

   - 场景 A：业务代码正常执行完，顺序走到块末尾；
   - 场景 B：业务代码中间抛出`Exception`异常；

6. **程序回到上下文管理器函数，从 yield 暂停的位置往下继续执行 yield 之后全部清理代码！**

**知识点3:** 项目 `route_logs_by_role(role="insight")` 完整时序

调用代码（编排器中使用）

```
with route_logs_by_role("insight"):
    await insight_agent.run()  # with块内部业务：Agent执行
```

完整执行步骤，逐行对应源码：

1. 执行`with route_logs_by_role("insight"):`，进入函数；
2. `handler_id = None`；读取`log_dir`日志目录；
3. 进入 `with logger.contextualize(role=role):`，给 loguru 全局上下文打上 extra`role="insight"`；
4. 进入try代码块：
   - 创建日志目录；
   - `logger.add()`新增一个文件处理器，输出到`insight.log`，拿到返回的`handler_id`；
   - 执行到 `yield` → **函数在这里暂停！把执行权交出去，开始跑 with 内部 `await insight_agent.run()` Agent 业务代码**；
5. Agent 内部到处调用logger.info("xxx")；
   - 因为`logger.contextualize`已经注入 extra.role，日志记录带上`[insight]`标记；
   - 刚刚新增的 handler 会把日志写入`insight.log`；
6. 两种结束分支：
   - 分支①：Agent 正常全部跑完，退出 with 缩进块；程序回到 yield 之后，继续往下走，进入`finally`；
   - 分支②：`insight_agent.run()`执行中途抛出任意异常；**异常不会卡在 yield，会回到 try 块，直接跳转到 finally**；
7. 执行 finally：`if handler_id is not None: logger.remove(handler_id)`，把刚才新增的文件处理器删掉！
8. 退出内层`logger.contextualize`，清除 extra 里面 role 标记；退出整个上下文管理器。

**知识点4:** loguru sink 扩展

**什么是 Sink**

> **Sink = 日志输出通道**
>
> Loguru 的核心设计：日志消息产生后，会**分发到所有注册成功的 Sink**，每一条 Sink 独立决定是否处理这条日志。
>
> `logger.add(sink, **kwargs)`：新增一路输出通道；**不会覆盖原有 Sink，多路并行**。
>
> `logger.add()` 返回 `handler_id`，用完必须 `logger.remove(handler_id)` 清理，防止多次注册造成日志重复。

**Sink 通用配置参数（所有 3 类 Sink 全部支持）**

| 参数     | 含义                                                         |
| :------- | :----------------------------------------------------------- |
| `sink`   | 输出目标，是第一个入参。常用 3 种类型 [自己查查]：文件路径字符串 /sys 文件流 / 自定义函数 |
| `level`  | 日志级别，只处理**大于等于该级别**的日志。可选：`"DEBUG"` `"INFO"` `"WARNING"` `"ERROR"` |
| `filter` | 过滤函数 `lambda record: bool`。`record` 是日志完整元数字典；返回`True`则接收这条日志，`False`丢弃。常用于按`extra`上下文做日志隔离 |
| `format` | 日志格式化模板字符串。**只对文件、控制台这类文本输出 Sink 生效；自定义回调 Sink 不使用 format，直接读取 record 字典** |

> 重点：`record["extra"]` 存放上下文数据，由 `logger.contextualize()` 注入，不属于日志 message 正文，可在 filter、format 中读取。

**四大 Sink 类型介绍**

1. 控制台流 Sink

   - 用途：开发调试，终端实时查看日志；容器环境日志采集。

   - 特点：默认 Loguru 自带一路 stderr 控制台输出。可以先`logger.remove(0)`删掉默认，再自定义格式。

   - 适用场景：本地调试、线上容器标准输出采集。

2. 文件 Sink（本地持久化日志）

   - 用途：日志落盘保存，支持文件自动切割、压缩。

   - 特点：支持 rotation 自动分割，防止单个日志文件过大；支持 filter 实现按角色分文件存储。

   - 适用场景：项目持久化留存日志，本项目用来按 role 拆分`insight.log` / `media.log`。

3. 自定义回调函数 Sink（对接事件总线 / SSE）

   - 用途：**不是打印日志，是拿到日志记录执行业务回调**。

   - 特点：传入普通 Python 函数，每产生一条满足条件日志，Loguru 自动调用该函数，传入完整`record`。

   - 适用场景：把日志消息发布到事件总线，推送给前端 SSE 做实时进度展示。

**实现案例 Demo（`loguru_sink_demo.py`）**

```python
"""
Loguru Sink完整Demo
3种sink：控制台、文件、回调函数
用于教案：演示Loguru多输出、filter过滤、上下文、handler注册/移除
"""
import sys
from loguru import logger


def log_callback_sink(log_str: str):
    """回调Sink：接收格式化后的日志字符串"""
    print(f"【回调捕获】收到日志文本：{log_str}")


def run_demo():
    # 清空全部原有handler，保证环境干净
    logger.remove()

    # 1.控制台Sink
    console_handler_id = logger.add(
        sink=sys.stderr,
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name} - {message}",
        level="INFO"
    )
    print(f"注册控制台Sink, handler_id={console_handler_id}")

    # 2.文件Sink
    file_handler_id = logger.add(
        sink="insight_agent.log",
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name} - {message}",
        level="INFO",
        encoding="utf-8",
        rotation="1MB",
        compression="zip",
        # filter：只处理role=insight的日志
        filter=lambda r: r["extra"].get("role") == "insight"
    )
    print(f"注册文件Sink, handler_id={file_handler_id}")

    # 3.回调函数Sink
    callback_handler_id = logger.add(
        sink=log_callback_sink,
        level="INFO",
        filter=lambda r: r["extra"].get("role") == "insight"
    )
    print(f"注册回调Sink, handler_id={callback_handler_id}")

    # ========= 业务代码，logger.contextualize注入role上下文 =========
    print("\n===== 开始输出带role=insight的日志 =====")
    with logger.contextualize(role="insight"):
        logger.info("私域Agent启动，执行双通道检索")
        logger.warning("召回证据数量偏少")

    print("\n===== 不带role的日志，会被filter过滤，不写入文件、不触发回调 =====")
    logger.info("这条没有role标记，filter拦截，仅控制台可见")

    # ========= 移除handler，销毁输出通道 =========
    logger.remove(console_handler_id)
    logger.remove(file_handler_id)
    logger.remove(callback_handler_id)
    print("\n全部handler移除完成")
    logger.info("移除handler后，这条日志不会被任何sink接收")


if __name__ == "__main__":
    run_demo()
```

### 2.2 统一模型调用入口 

位置: `engines/common/llm.py`

> 前置背景：InsightAgent、MediaAgent、HostAgent、ReportEngine，每一个业务角色都需要调用大模型，但是每个角色使用一套独立的模型配置。

各个 Agent 角色与配置前缀映射关系：

```ini
Insight Agent -> INSIGHT_ENGINE_* 配置
Media Agent   -> MEDIA_ENGINE_* 配置
Host Agent    -> HOST_* 配置
Report Engine -> REPORT_ENGINE_* 配置
```

如果每一个 Agent 业务代码里面都直接手动初始化 LangChain ChatModel，会产生大量重复样板代码，需要到处重复处理：

- API Key
- 模型名称
- Base URL
- 模型提供商

> 解决方案：抽离公共基础设施 `LLMClient`，把所有大模型调用的通用逻辑收口统一封装。各个 Agent 只需要传入`role`角色标识，即可拿到适配该角色配置的模型客户端，不需要关心底层配置读取、模型初始化、厂商兼容细节。

#### 2.2.1 角色配置元数据 `engines/contracts/agent_rules.py`

> 为了实现 “按角色加载对应模型配置”，新增角色元数据定义；每一个业务角色绑定配置前缀，后续可扩展更多元字段。在原有`RoleInfo`数据类**新增`agent_name`中文展示名字段**，同时提供工具函数`role_display_name()`，输入 role_key 直接返回中文名称，用于日志打印、事件推送、SSE 前端展示。

文件路径：`engines/contracts/agent_rules.py`

```python
# engines/contracts/agent_rules.py
"""
角色元数据定义
1. 为每一个业务Agent角色绑定对应的配置前缀，用于从settings读取.env对应的模型参数；
2. 新增agent_name：角色中文展示名称，用于日志打印、SSE事件、前端页面展示；
3. 对外提供工具函数 role_display_name()，输入role_key返回可读中文角色名；
4. 可扩展：未来可以继续扩充字段：temperature、max_tokens、角色系统描述、权限标签等。

角色key枚举：Literal["insight","media","host","report"]
"""
from dataclasses import dataclass
from typing import Literal

# 角色key字面量类型别名：约束系统全部合法角色标识
ROLE_KEY = Literal["insight", "media", "host", "report"]


@dataclass(slots=True)
class RoleInfo:
    """
    角色元数据结构体
    :param confix_prefix: 配置前缀，拼接 _MODEL_NAME / _API_KEY / _BASE_URL，读取settings全局配置
    :param agent_name: 角色中文展示名称，用于日志、事件推送、前端页面展示；例："私域检索智能体专家"
    """
    confix_prefix: str     # 角色的配置前缀，读取.env配置使用
    agent_name: str        # 新增：智能体中文名称，用于日志打印、SSE事件、前端展示


# 业务角色key → 角色完整元数据映射表
ROLE_INFOS: dict[ROLE_KEY, RoleInfo] = {
    "insight": RoleInfo(confix_prefix="INSIGHT_ENGINE", agent_name="私域检索智能体专家"),
    "media": RoleInfo(confix_prefix="MEDIA_ENGINE", agent_name="公域检索智能体专家"),
    "host": RoleInfo(confix_prefix="HOST", agent_name="研判智能体专家"),
    "report": RoleInfo(confix_prefix="REPORT_ENGINE", agent_name="报告引擎")
}


def role_display_name(role_key: ROLE_KEY) -> str:
    """
    根据角色key，返回角色的中文展示名称。
    使用场景：
    1. 日志打印：日志中输出中文角色名，排错阅读友好；
    2. SSE实时事件：推送给前端页面，展示当前是哪个Agent在执行；
    3. 报告产物、进度提示文案；

    :param role_key: 系统内部角色标识：insight / media / host / report
    :return str: 中文可读角色名称
    """
    return ROLE_INFOS[role_key].agent_name
```

#### 2.2.2 LLMClient 模型客户端工具类

文件路径：`engines/common/llm.py`

前置结构:  基于此基础进行实现

```python
# engines/common/llm.py
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, TypeVar

from langchain.chat_models import init_chat_model
from langchain_core.messages import BaseMessage, SystemMessage, HumanMessage
from pydantic import BaseModel

from engines.contracts.agent_rules import ROLE_KEY, ROLE_INFOS, RoleInfo
from engines.contracts.settings import get_settings

# 泛型约束：结构化输出的返回对象必须继承自Pydantic BaseModel
T = TypeVar("T", bound=BaseModel)


@dataclass(slots=True, frozen=True)
class LLMClient:
    """
    LLMClient：大模型客户端参数载体 + 调用工具
    frozen=True：实例属性不可修改，实例是只读对象，避免运行中参数被意外篡改
    slots=True：优化对象内存占用
    """
    model_name: str
    model_provider_name: str
    api_key: str
    base_url: str

    @classmethod
    def from_role(cls, role: ROLE_KEY) -> LLMClient:
        """
        类方法：根据业务角色role，构建对应角色的LLMClient实例
        流程：
        1. 根据role拿到RoleInfo角色元数据；
        2. 获取该角色对应的配置前缀；
        3. 读取全局settings配置，拼接前缀，取出模型名、服务商、api_key、base_url；
        4. 返回填充完成的只读LLMClient实例。

        :param role: 角色标识，支持 insight / media / host / report
        :return: LLMClient 只读客户端实例
        """
        pass

    def _build_chat_model(self, is_structured: bool):
        """
        内部工具方法：构建LangChain ChatModel实例
        :param is_structured: True=后续要做结构化输出；False=普通文本输出
        :return: langchain BaseChatModel实例

        厂商兼容坑点：
        Kimi‑k2.6 /k2.5 默认开启思考模式，模型会先输出一段 reasoning_content（思考推理文本），再输出真正的回答内容。
        当你使用 response_format=json_schema 结构化输出时：
        模型会把思考过程混入输出，导致返回的 JSON 被破坏、解析失败；
        关闭 thinking.type:disabled，模型就不会输出推理片段，只输出干净 JSON，适配结构化解析。
        """
        pass

    def _build_input(self, system_prompt: str, user_prompt: str) -> list[BaseMessage]:
        """
        内部工具方法：统一组装LangChain消息列表
        固定格式：SystemMessage(系统提示) + HumanMessage(用户业务输入)
        :param system_prompt: 系统角色提示词
        :param user_prompt: 用户侧业务输入prompt
        :return: langchain消息对象列表，直接可以传给模型调用
        """
        pass

    async def generate_text(self,
                            system_prompt: str,
                            user_prompt: str) -> str:
        """
        普通文本生成接口：流式astream调用，把分片chunk文本拼接成完整字符串返回
        适用场景：不需要严格结构化，自由文本输出（例如普通摘要、叙述类文本）
        :param system_prompt: 系统提示词
        :param user_prompt: 用户业务输入
        :return: 完整拼接后的模型输出文本字符串
        """
        pass

    async def generate_object(self,
                              system_prompt: str,
                              user_prompt: str,
                              object_model: type[T]
                              ) -> T:
        """
        结构化输出接口：返回Pydantic校验后的结构化对象
        适用场景：需要强约束返回字段、类型；证据抽取、维度章节输出、Host研判结果等业务场景。

        三种结构化模式选型说明：
        1. method="json_schema"：模型服务端原生json_schema约束，约束最强；但不是所有模型厂商支持；
        2. method="function_calling"：伪装工具调用，兼容性最强，作为通用兜底方案；本项目当前采用该方案；
        3. method="json_mode"：仅保证返回合法JSON字符串，字段结构靠prompt诱导，约束最弱。

        :param system_prompt: 系统提示词
        :param user_prompt: 用户业务输入
        :param object_model: 需要输出的Pydantic模型类
        :return: 已经完成Pydantic校验的结构化模型实例
        :raises ValueError: 模型返回None时抛出业务异常，交给上层全局异常处理器处理
        """
        pass
```

代码实现:

```python
# engines/common/llm.py
"""
统一大模型调用客户端基础设施
职责：
1. 根据角色role，结合role_rules元数据，读取settings对应角色全套模型配置；
2. 封装LangChain模型实例构建，处理不同厂商模型兼容逻辑（例如Kimi/moonshot结构化输出关闭thinking思考模式）；
3. 封装prompt组装逻辑，统一构造SystemMessage + HumanMessage消息列表；
4. 对外提供两类能力：
   - generate_text：流式调用，返回拼接后的普通文本；
   - generate_object：结构化输出，返回Pydantic模型对象；
5. 封装三种结构化输出模式（json_schema / function_calling / json_mode），适配不同模型厂商能力差异。
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, TypeVar

from langchain.chat_models import init_chat_model
from langchain_core.messages import BaseMessage, SystemMessage, HumanMessage
from pydantic import BaseModel

from engines.contracts.agent_rules import ROLE_KEY, ROLE_INFOS, RoleInfo
from engines.contracts.settings import get_settings

# 泛型约束：结构化输出的返回对象必须继承自Pydantic BaseModel
T = TypeVar("T", bound=BaseModel)


@dataclass(slots=True, frozen=True)
class LLMClient:
    """
    LLMClient：大模型客户端参数载体 + 调用工具
    frozen=True：实例属性不可修改，实例是只读对象，避免运行中参数被意外篡改
    slots=True：优化对象内存占用
    """
    model_name: str
    model_provider_name: str
    api_key: str
    base_url: str

    @classmethod
    def from_role(cls, role: ROLE_KEY) -> LLMClient:
        """
        类方法：根据业务角色role，构建对应角色的LLMClient实例
        流程：
        1. 根据role拿到RoleInfo角色元数据；
        2. 获取该角色对应的配置前缀；
        3. 读取全局settings配置，拼接前缀，取出模型名、服务商、api_key、base_url；
        4. 返回填充完成的只读LLMClient实例。

        :param role: 角色标识，支持 insight / media / host / report
        :return: LLMClient 只读客户端实例
        """
        # 1. 获取角色的信息对象
        role_info: RoleInfo = ROLE_INFOS.get(role)
        # 2. 获取前缀信息
        config_prefix: str = role_info.confix_prefix
        # 3. 获取全局settings配置对象
        settings = get_settings()
        return cls(
            model_name=getattr(settings, f"{config_prefix}_MODEL_NAME"),
            model_provider_name=getattr(settings, f"{config_prefix}_MODEL_PROVIDER"),
            api_key=getattr(settings, f"{config_prefix}_API_KEY"),
            base_url=getattr(settings, f"{config_prefix}_BASE_URL")
        )

    def _build_chat_model(self, is_structured: bool):
        """
        内部工具方法：构建LangChain ChatModel实例
        :param is_structured: True=后续要做结构化输出；False=普通文本输出
        :return: langchain BaseChatModel实例

        厂商兼容坑点：
        Kimi‑k2.6 /k2.5 默认开启思考模式，模型会先输出一段 reasoning_content（思考推理文本），再输出真正的回答内容。
        当你使用 response_format=json_schema 结构化输出时：
        模型会把思考过程混入输出，导致返回的 JSON 被破坏、解析失败；
        关闭 thinking.type:disabled，模型就不会输出推理片段，只输出干净 JSON，适配结构化解析。
        """
        model_name = self.model_name.lower()
        kwargs: dict[str, Any] = {}

        if is_structured and ("kimi" in model_name or "moonshot" in model_name):
            # 结构化输出场景，针对Kimi/Moonshot关闭思考模式，避免思考文本污染JSON结果
            kwargs['extra_body'] = {
                "thinking": {
                    "type": "disabled"
                }
            }

        return init_chat_model(
            model_provider=self.model_provider_name,
            model=self.model_name,
            api_key=self.api_key,
            base_url=self.base_url,
            **kwargs
        )

    def _build_input(self, system_prompt: str, user_prompt: str) -> list[BaseMessage]:
        """
        内部工具方法：统一组装LangChain消息列表
        固定格式：SystemMessage(系统提示) + HumanMessage(用户业务输入)
        :param system_prompt: 系统角色提示词
        :param user_prompt: 用户侧业务输入prompt
        :return: langchain消息对象列表，直接可以传给模型调用
        """
        return [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ]

    async def generate_text(self,
                        system_prompt: str,
                        user_prompt: str) -> str:
        """
        普通文本生成接口：ainvoke一次性获取完整模型输出。
        适用场景：不需要严格结构化，自由文本输出（例如普通摘要、叙述类文本）
        :param system_prompt: 系统提示词
        :param user_prompt: 用户业务输入
        :return: 完整拼接后的模型输出文本字符串
        """
        # 1. 构建普通模式chat模型实例（非结构化）
        llm_client = self._build_chat_model(is_structured=False)
        # 2. ainvoke异步调用，直接获取完整返回结果
        resp = await llm_client.ainvoke(self._build_input(system_prompt, user_prompt))
        # 3. 返回完整文本字符串
        return resp.content

    async def generate_object(self,
                              system_prompt: str,
                              user_prompt: str,
                              object_model: type[T]
                              ) -> T:
        """
        结构化输出接口：返回Pydantic校验后的结构化对象
        适用场景：需要强约束返回字段、类型；证据抽取、维度章节输出、Host研判结果等业务场景。

        三种结构化模式选型说明：
        1. method="json_schema"：模型服务端原生json_schema约束，约束最强；但不是所有模型厂商支持；
        2. method="function_calling"：伪装工具调用，兼容性最强，作为通用兜底方案；本项目当前采用该方案；
        3. method="json_mode"：仅保证返回合法JSON字符串，字段结构靠prompt诱导，约束最弱。

        :param system_prompt: 系统提示词
        :param user_prompt: 用户业务输入
        :param object_model: 需要输出的Pydantic模型类
        :return: 已经完成Pydantic校验的结构化模型实例
        :raises ValueError: 模型返回None时抛出业务异常，交给上层全局异常处理器处理
        """
        # 1. 构建结构化模式chat模型实例，会自动处理Kimi关闭thinking等厂商兼容逻辑
        llm_client = self._build_chat_model(is_structured=True)

        # 2. 启用LangChain结构化输出包装，method="function_calling"兜底兼容各类模型
        """
        三种结构化输出method对比：
        1. method="json_schema"（原生schema）
        模型服务端硬约束，官方原生能力，LangChain把Pydantic结构直接发给模型API，服务器强制要求必须按这个格式返回。
        约束最强，嵌套复杂结构很稳。
        不是所有模型支持，Kimi‑k2.5/2.6支持，k2.7‑code/k3部分版本、DeepSeek chat/completions接口不支持。
        坑：Kimi开启thinking思考模式会污染JSON，结构化场景必须关掉thinking。

        2. method="function_calling"（本项目当前使用，万能兜底）
        假装调用工具，借工具调用能力输出结构。LangChain内部构造一个假工具，告诉模型调用该工具，参数填写业务结果。
        兼容性最好，只要模型支持工具调用就能跑。
        约束弱于json_schema，极少数模型会出现输出异常。

        3. method="json_mode"（最弱）
        只保证输出是JSON字符串，**不做schema字段、类型强制校验**；只告诉模型返回JSON。字段正确性完全依靠prompt诱导 + 本地Pydantic二次校验。
        几乎所有模型都支持。
        服务端不校验字段，模型可以乱返回字段，容易解析失败；仅适合超简单场景，复杂业务不推荐。
        """
        structured_output = llm_client.with_structured_output(object_model,
                                                              method="function_calling")
        llm_result = await structured_output.ainvoke(self._build_input(system_prompt, user_prompt))
        if llm_result is None:
            raise ValueError(f"{self.model_name}模型调用失败，返回None")
        # 3. 返回已经校验完成的Pydantic结构化对象，上层Agent可以直接点属性访问字段
        return llm_result


# ====【测试Demo：仅本地调试使用，业务运行不调用】=========
# 自定义Pydantic返回模型，HOST agent场景：主机信息分析结果，仅用于本地验证LLMClient结构化能力
class HostAnalyzeResult(BaseModel):
    host_name: str
    os_type: str
    cpu_core: int
    memory_gb: float
    risk_level: str  # low / medium / high
    suggest_actions: list[str]


async def host_agent_llm():
    """本地调试测试用例：验证普通文本生成 + 结构化对象生成两条链路是否正常工作"""
    # 使用HOST角色构建LLMClient
    client = LLMClient.from_role(role="host")

    print(f"加载HOST角色模型: {client.model_name}")

    # 1. 测试普通文本生成
    print("\n===== 测试 generate_text 文本输出 =====")
    text_resp = await client.generate_text(
        system_prompt="你是主机运维助手，简短回答问题",
        user_prompt="简单描述Linux系统特点"
    )
    print(f"文本返回:\n{text_resp}")

    # 2. 测试结构化对象输出 generate_object
    print("\n===== 测试 generate_object 结构化输出 =====")
    obj_resp: HostAnalyzeResult = await client.generate_object(
        system_prompt="你是主机安全分析专家，按照给定结构输出主机分析结果",
        user_prompt="分析一台Linux服务器：8核CPU，16G内存，存在弱密码风险",
        object_model=HostAnalyzeResult
    )

    print("结构化对象返回：")
    print(f"主机名: {obj_resp.host_name}")
    print(f"系统: {obj_resp.os_type}")
    print(f"CPU核心: {obj_resp.cpu_core}")
    print(f"内存GB: {obj_resp.memory_gb}")
    print(f"风险等级: {obj_resp.risk_level}")
    print(f"建议操作: {obj_resp.suggest_actions}")
    # 可以直接转字典
    print(f"\n完整dict: {obj_resp.model_dump()}")


if __name__ == "__main__":
    import asyncio
    asyncio.run(host_agent_llm())
# ====================== 测试代码 END ======================
```

#### 2.2.3 三种结构化输出模式原理 

重点面试 / 考点：**如何保证大模型输出符合指定 Pydantic 结构？三种方案的优缺点、适配模型**。

> 概念区分：
>
> - `json_schema`：**模型服务端原生结构化输出**；服务端接收 JSON Schema，生成阶段强制约束字段、类型、必填项；约束最强；
> - `function_calling`：**伪装工具调用模式**，LangChain 把 Pydantic 转为虚拟 tool 定义，让模型返回 tool_call，解析 tool 的 arguments；兼容性最强，本项目默认兜底方案；
> - `json_mode`：仅要求返回合法 JSON 字符串；**服务端不校验 schema**；字段正确性依赖 prompt 诱导 + 本地 Pydantic 二次校验；约束最弱。

##### 模式 1：function_calling 工具调用模式

![image-20260907200440878](assets/image-20260907200440878.png)

特点：

1. LangChain 内部把 Pydantic 模型转换成一个虚构工具的 tool schema；
2. 诱导模型输出工具调用，业务结果全部放在`tool_call.arguments`；
3. LangChain 提取 arguments 的 json，再做本地 Pydantic 校验；
4. 优势：**只要模型支持 tool/function‑calling 就可以跑，跨厂商兼容性最好**；
5. 劣势：不是服务端强制校验，极少数模型会出现工具调用输出异常；适合作为项目兜底方案。

举个极简伪代码理解

```python
from pydantic import BaseModel

class SectionJudge(BaseModel):
    section_key: str
    consensus: str
    divergence: str

# 交给 with_structured_output
structured_llm = llm.with_structured_output(
    SectionJudge,
    method="function_calling"
)
```

LangChain 内部自动生成虚构 tool schema 大致等价：

```json
{
  "type": "function",
  "function": {
    "name": "SectionJudge",
    "description": "...",
    "parameters": {
      "type":"object",
      "properties": {
        "section_key": {"type":"string"},
        "consensus": {"type":"string"},
        "divergence": {"type":"string"}
      },
      "required": ["section_key","consensus","divergence"]
    }
  }
}
```

##### 模式 2：json_mode JSON 对象模式

底层 OpenAI 兼容接口传参：`response_format={"type": "json_object"}`

> 注意：LangChain 参数名叫`method="json_mode"`；底层 http 字段叫`json_object`，名字容易混淆，授课需要点明。

![image-20260907200803096](assets/image-20260907200803096.png)

特点：

1. **服务端只强制保证返回的字符串是合法 JSON，不会校验字段名、字段类型；**
2. 字段、类型约束完全靠 Prompt 写清楚 + **本地 Pydantic 二次校验兜底**；
3. 优势：几乎所有大模型兼容；
4. 劣势：约束能力弱；模型可以返回合法 JSON，但是字段缺失、类型错乱，直接本地抛异常；**复杂业务不建议优先使用**。

##### 模式 3：json_schema JSON Schema 原生模式

模型服务商原生 Structured Output 能力；把 Pydantic 导出完整 JSON Schema 交给模型服务。

![image-20260907200912229](assets/image-20260907200912229.png)

特点：

1. **模型服务生成阶段就强制约束 schema：字段名、类型、必填、嵌套结构全部约束；**
2. 约束最强，复杂嵌套结构体稳定性最好；
3. 硬依赖模型厂商接口支持；DeepSeek chat/completions、Kimi k2.7‑code 等接口不支持，直接报 400；**无法作为通用兜底**。

##### 主流模型结构化能力对照表

> 授课重点：选型不能只看 LangChain 的 API，要看**底层模型厂商接口是否支持**；同一个模型不同版本能力差异巨大。

| 模型                                                | json_schema（原生） | function_calling（工具调用） | json_mode(json_object) |
| --------------------------------------------------- | ------------------- | ---------------------------- | ---------------------- |
| OpenAI gpt‑4o / gpt‑4o‑mini                         | ✅支持               | ✅支持                        | ✅支持                  |
| Kimi‑k2.5 / Kimi‑k2.6                               | ✅支持               | ✅支持                        | ✅支持                  |
| Kimi‑k2.7‑code                                      | ❌不支持             | ✅支持                        | ❌不支持                |
| Kimi‑k3                                             | ✅支持               | ✅支持                        | ✅支持                  |
| DeepSeek‑chat / deepseek‑v4‑flash / deepseek‑v4‑pro | ❌不支持             | ✅支持                        | ✅支持                  |

### 2.3 通用重试工具 retrier

文件路径：`engines/common/retrier.py`

#### 2.3.1 设计说明

Agent 运行过程中大量调用不稳定的外部依赖：LLM 大模型 API、Milvus 向量库、Tavily/Anspire 搜索 API、MySQL 数据库。

> 外部服务常见瞬时故障：网络抖动、API 限流、服务瞬时不可用；这类故障不需要直接终止整个任务，合理重试即可恢复。

通用重试器是**装饰器工具**，可以给任意异步函数增加重试能力；主要特性：

1. 支持配置最大重试次数；
2. 支持退避策略：固定间隔 / 指数退避，避免短时间疯狂打第三方 API，加重对方压力；
3. 支持异常白名单 / 黑名单：区分 “可重试异常” 和 “不可重试异常”；
   - <font color='green'>可重试</font>：网络超时、API 429 限流、瞬时连接失败；
   - <font color='red'>不可重试</font>：入参错误、密钥非法、业务校验失败；遇到这类异常直接抛出，不浪费重试次数；
4. 每次重试可以打印 warning 日志，记录重试次数、异常原因，方便排错；
5. 全部为异步实现，适配本项目`async/await`全异步引擎。

#### 2.3.2 代码实现[直接复制]

```python
# engines/common/retrier.py
"""
通用异步重试装饰器工具
适用：LLM、向量库、搜索API、数据库等外部瞬时故障重试
特性：最大重试次数、退避策略、可重试异常过滤、重试日志告警；
只处理瞬时外部异常；业务校验异常不重试；重试耗尽向上抛出异常，交给上层业务降级处理。
"""
import asyncio
from functools import wraps

from loguru import logger


class RetryConfig:
    """重试配置类，统一管理重试策略参数"""
    max_retries: int = 3  # 最大重试次数，总共会执行 max_retries+1 次调用(首次+重试)
    init_delay: float = 1.0  # 第一次重试等待初始秒数
    max_delay: float = 60.0  # 重试间隔最大上限，防止无限等待
    backoff_factor: float = 2.0  # 指数退避因子：间隔 = 初始延时 * 因子^重试次数

    def _get_delay(self, attempt: int) -> float:
        """
        根据当前重试次数计算指数退避延迟
        attempt：当前失败的第几次(从0开始)
        公式：init_delay * (backoff_factor ** attempt)，不超过max_delay上限
        """
        # 1 ->  1 * 2 1 =2
        # 2 ->  1 * 2 2 =4
        # 3 .....       =8
        return min(self.init_delay * (self.backoff_factor ** attempt), self.max_delay)

    def _is_no_retrable(self, exc: Exception) -> bool:
        """
        判断异常是否**不允许重试**
        返回True：不能重试，直接抛出异常
        返回False：可以重试
        规则：
        - 4xx 客户端错误(400~499)，除了429限流，全部不重试
        - 5xx服务端错误、网络异常、429限流 → 允许重试
        """
        # 优先取异常自带status_code；如果没有，尝试从response对象拿状态码
        status_code = getattr(exc, 'status_code', None)
        if status_code is None:
            resp = getattr(exc, 'response', None)
            status_code = getattr(resp, 'status_code', None)
        # 400~499，且不等于429 → 不可重试
        return isinstance(status_code, int) and 400 <= status_code < 500 and status_code != 429

    def get_retry_delay(self,
                        fun_name: str,
                        attempt: int,
                        exc: Exception) -> float | None:
        """
        核心方法：判断是否需要重试，返回等待秒数；返回None代表不再重试
        :param fun_name: 函数名，用于日志打印
        :param attempt: 当前失败的尝试序号，从0开始
        :param exc: 捕获到的异常
        :return: 等待秒数 / None(不重试)
        """
        # 原代码：if self._is_no_retrable or attempt >= self.max_retries:
        if self._is_no_retrable(exc) or attempt >= self.max_retries:
            return None

        # 计算本次重试等待时间
        delay = self._get_delay(attempt)

        current_try = attempt + 1
        next_try = current_try + 1
        logger.warning(f"函数 {fun_name} 第 {current_try} 次尝试失败: {exc}")
        logger.info(f"将在 {delay:.1f} 秒后进行第 {next_try} 次尝试...")

        return delay


# 全局重试配置单例
retry_config = RetryConfig()


def with_retry(func):
    """
    异步重试装饰器，只支持async协程函数
    使用示例：
        @with_retry
        async def llm_call():
            ...
    """
    # 校验：必须是异步函数
    if not asyncio.iscoroutinefunction(func):
        raise TypeError(
            "重试装饰器只能装饰 async 函数,"
            f"得到的是同步函数 {func.__name__}"
        )

    @wraps(func)
    async def wrapper(*args, **kwargs):
        """包装器，循环执行重试逻辑"""
        # 循环：最大重试次数+1，代表：首次调用 + max_retries次重试
        for attempt in range(retry_config.max_retries + 1):
            try:
                # 执行目标函数
                return await func(*args, **kwargs)
            except Exception as exc:
                # 获取重试延迟，None=不再重试
                delay = retry_config.get_retry_delay(func.__name__, attempt, exc)
                if delay is None:
                    # 不能重试，抛出原始异常，而不是ValueError
                    raise exc
                # 等待延时后进入下一轮循环重试
                await asyncio.sleep(delay)
    # 正确：返回wrapper函数本身，不要加括号
    return wrapper


# ------------------- 简单使用示例 -------------------
if __name__ == "__main__":
    @with_retry
    async def demo_test_llm():
        print("调用llm")
        raise Exception("模拟调用失败")

    asyncio.run(demo_test_llm())
```

#### 2.3.3  LLMClient 与重试器的关系

```mermaid
sequenceDiagram
    participant Agent
    participant Client as LLMClient
    participant Retry as with_retry
    participant Model as ChatModel

    Agent->>Client: generate_text / generate_object
    Client->>Retry: 进入装饰器 wrapper
    Retry->>Model: 调用模型
    alt 调用成功
        Model-->>Retry: 返回结果
        Retry-->>Agent: 返回结果
    else 可重试错误
        Model--xRetry: 抛出异常
        Retry->>Retry: sleep + 再次调用
    else 不可重试或次数耗尽
        Retry--xAgent: 抛出异常
    end
```

Agent 不需要自己编写重试循环。所有模型调用遵循同一套失败策略。

修改模型调用类:  engines/common/llm.py

```python
@with_retry
async def generate_text(self,
                            system_prompt: str,
                            user_prompt: str) -> str:

@with_retry
async def generate_object(self,
system_prompt: str,
user_prompt: str,
object_model: type[T]
) -> T:
```



## 3. ResearchService：双Agent编排

### 3.1 调用流程说明

<img src="assets/image-20260907203417066.png" alt="image-20260907203417066" style="zoom:67%;" />

时序流程说明

1. **入口：外部调用 `ResearchService.research(query)`**

   - 调用任务管理器 `create_research_task(query)`
   - 生成唯一`task_id(uuid)`，创建业务对象`ResearchTask`，存入字典`research_tasks`

2. **进入编排器 `OrchestratorAgent.dispatch_task(query, task_id)`**

   - 循环遍历注册 agent 角色：`insight`、`media`
   - 对每一个角色：构造协程对象 `_execute_research_task(query,task_id,role)`
   - 把协程丢给 `research_task_manager.submit_task(协程)`

3. **submit_task 内部（任务管理器）**

   - `asyncio.create_task(协程)`：交给事件循环，**后台启动 asyncio.Task**
   - 将 task 实例加入集合`async_tasks`（保存正在运行的底层协程任务）
   - 注册回调：`add_done_callback(self.async_tasks.discard)`

   > 任务不管成功 / 异常 / 取消，结束自动把**自己这一个 task 对象**从集合删除，防止内存泄漏

4. **API 立刻返回 task_id 给前端，不等待 Agent 执行完成**

   > 接口快速响应；Agent 逻辑在事件循环后台继续跑。

5. **后台并发执行 `_execute_research_task`（事件循环中，和 HTTP 响应无关）**

   1. `router_log_by_role(role)`：切换日志上下文，按角色打日志
   2. `LLMClient.from_role(role)`：根据角色 key 读取配置，构造 LLMClient 实例
   3. `run_report_dir(task_id, role)`：获取该角色报告输出目录
   4. `await agent_handler(...)`：执行对应 agent 业务逻辑（insight 私域、media 公域）

6. **Agent 执行完毕（成功 OR 抛出异常）**

   - 触发 task 的 done 回调，执行 `async_tasks.discard(task)`
   - 该底层协程任务从`async_tasks`集合移除。

### 3.2 实现顺序理解

目标：实现「Web 路由 → ResearchService → Orchestrator 编排器 → TaskManager 任务管理 → Insight/Media 双 Agent 后台并发执行」

> 设计模式：**同步接口快速返回 task_id，后台 asyncio 并发跑 Agent，前端轮询拿结果**
>
> 实现顺序：
>
> 1. 先定义类型、数据结构（TaskManager）
> 2. 实现 ResearchTaskManager（任务管理器，业务任务 + 底层 asyncio 任务管理）
> 3. 实现 Agent Handler 类型协议 + 两个 Agent 占位实现
> 4. 实现 ResearchAgentOrchestrator 编排器
> 5. 实现 ResearchService 对外业务服务层
> 6. 简单模拟 web 调用入口 + 使用示例

文件目录约定

```
engines/
├─ common/
│  └─ research_tasks.py      # ResearchTaskManager
├─ orchestration/
│  └─ agent_orchestrator.py  # ResearchAgentOrchestrator
├─ insight_agent/
│  └─ agent.py               # invoke_insight_agent
├─ media_agent/
│  └─ agent.py               # invoke_media_agent
app/services/research/
└─ research_service.py       # ResearchService
```

### 3.3 步骤 1：实现任务管理器 

位置: `engines/common/research_tasks.py`

> 职责：管理**业务任务记录 ResearchTask** 和 **底层 asyncio.Task 协程任务**；提供提交后台协程、程序关闭时批量取消任务能力。

```python
"""统一任务管理器"""
import asyncio
import uuid
from dataclasses import dataclass
from typing import Coroutine

# 调研任务 -> 查询内容 -> query -> 任务 task_id 唯一 uuid
@dataclass(slots=True)  # dataclass _init_  || slots=True 加速 不允许随意扩展属性
class ResearchTask:
    """业务层研究任务记录，对外给前端/上层服务使用"""
    query: str
    task_id: str
    
# 对象 =ResearchTask()  对象.query = x 对象.task_id = x    对象.没有声明的属性 = 值  
# 底层 __slots__ 声明一个dict -> 对象的属性 -> dict 
# slots=True -> 提高性能 ->  __slots__ 去掉了这个函数 -> 数据不会额外字典存储 -> 对象的属性存储 -> 只能存储声明的属性
# frozen=True  不能修改属性 属性赋值 不能二次赋值


class ResearchTaskManager:
    """研究任务的任务管理器
    区分两层任务：
    1. research_tasks：业务任务记录，存储查询、task_id
    2. async_tasks：底层asyncio.Task集合，管理事件循环后台协程生命周期
    """

    def __init__(self):
        """初始化研究任务与异步任务容器"""
        # key = task_id  | value 对象(task_id / query)
        self.research_tasks: dict[str, ResearchTask] = {}  # 后面判断 task_id 在这个字典
        # [协程 -> 运行 -> task] -> 方便批量关闭任务
        self.async_tasks: set[asyncio.Task] = set()

        
    # 开启一个任务 -> ResearchTask对象 -> 存储 -> dict -> 对象返回了 
    def create_research_task(self, query: str) -> ResearchTask:
        """创建并登记新的研究任务"""
        research_task = ResearchTask(query=query, task_id=str(uuid.uuid4().hex))
        self.research_tasks[research_task.task_id] = research_task
        return research_task
    
	# 获取
    def get_research_task(self, task_id: str) -> ResearchTask:
        """按任务标识获取研究任务"""
        return self.research_tasks[task_id]
	
    # 开启task->并且进行存储
    # Coroutine -> 协程 -> async 函数() 
    def submit_task(self, coroutine: Coroutine) -> asyncio.Task:
        """提交协程并跟踪其异步任务
        :param coroutine: 待执行协程对象
        :return: asyncio.Task 事件循环任务实例
        """
        # 执行的
        task = asyncio.create_task(coroutine)
        self.async_tasks.add(task)
        # done回调：任务结束自动把自身task实例从集合剔除，防止内存泄漏
        task.add_done_callback(self.async_tasks.discard)
        return task
    
	# 关闭所有task运行的函数 
    async def cancel_all_tasks(self):
        """取消并等待所有未完成的异步任务；服务关闭生命周期调用"""
        tasks = tuple(task for task in self.async_tasks if not task.done())
        for task in tasks:
            # task.cancel() 不是立刻杀死任务！只是发送一个取消标记。
            # 任务只有恢复到事件循环、执行到下一个 await 点的时候，才会抛出 CancelledError 真正终止。
            task.cancel()
        if tasks:
            # cancel 是发信号；await gather 是等待任务收到信号、跑完收尾逻辑
            # return_exceptions=True：不会因为CancelledError把 gather 本身炸掉，保证服务能继续走完关闭流程。
            await asyncio.gather(*tasks, return_exceptions=True)


# 全局单例，项目全局统一任务管理器实例
research_task_manager = ResearchTaskManager()



# 前端->fastapi->router->service-> 1. create_research_task 2.submit_task
```

> 关键知识点:
>
> 1. 两套任务：`ResearchTask` 业务记录给业务 / 前端使用；`asyncio.Task` 事件循环底层协程调度对象。
> 2. `task.add_done_callback(self.async_tasks.discard)`：回调会自动把**当前结束的 task 对象**作为入参传给 discard，只删除单个元素，不是清空集合。

**协程知识点小结**

1. 进程 / 线程 / 协程 

   - **进程**：操作系统资源隔离单位，独立内存，开销最大。

   - **线程**：进程内的执行单元，共享进程内存；由 OS 内核调度（抢占式），切换开销中等。

   - **协程（asyncio）**：**用户态轻量任务**，在单线程内手动切换；由代码主动让出 CPU（非抢占），开销极小。

2. 开启线程 和 协程 的基础语法

   ```python
   # 1）开启线程（threading，内核调度）
   import threading
   t = threading.Thread(target=func, args=(1,))
   t.start()
   
   # 2）开启协程（asyncio，单线程内用户态调度）
   import asyncio
   async def work():
       await asyncio.sleep(1)
   
   coro = work()                # 协程对象，**此时函数不执行**
   task = asyncio.create_task(coro) # 包装成Task，放入事件循环，开始调度执行
   ```

3. Coroutine 与 asyncio.Task 的区别

   * `Coroutine`：协程对象，只是**待执行的函数包装**，不会自动运行。类似一个 “待启动的任务定义”。
   * `asyncio.Task`：协程的**可调度实例**，把协程注册进事件循环，**自动后台执行**，可以跟踪状态、取消、添加回调。

   任务管理器代码里：`submit_task(coroutine)`，传入 coro，内部`create_task`转为 Task，加入集合跟踪生命周期

4. asyncio 常用核心方法

   | 方法                                                   | 作用                                                         |
   | ------------------------------------------------------ | ------------------------------------------------------------ |
   | `asyncio.create_task(coro)`                            | 创建 Task，提交到事件循环后台执行（项目任务管理器核心）      |
   | `await asyncio.sleep(n)`                               | 协程版休眠，主动让出事件循环，**不阻塞线程**                 |
   | `await asyncio.gather(*coros, return_exceptions=True)` | 并发批量等待多个协程 / Task，收集全部结果；`return_exceptions=True` 捕获异常不中断整体等待 |
   | `asyncio.run(main_coro)`                               | **程序入口**：新建事件循环，执行主协程，协程结束自动关闭循环；**整个程序只能调用一次** |
   | `task.cancel()`                                        | 给 Task 发送取消标记，不是立刻杀死；任务执行到下一个`await`时抛出`CancelledError` |
   | `task.add_done_callback(callback)`                     | Task 结束后自动执行回调（咱们任务管理器用来自动清理集合，防止内存泄漏） |
   | `asyncio.get_running_loop()`                           | 获取**当前正在运行**的事件循环；跨线程提交任务时会用到       |

### 3.4 步骤 2：实现 Agent 统一入口占位

位置: insight agent：`engines/insight_agent/agent.py`

```python
from typing import Optional
from engines.common.llm import LLMClient


async def invoke_insight_agent(
        task_id: str,
        query: str,
        role: str,
        llm_client: LLMClient,
        output_dir: str,
        progress_callback: Optional = None
) -> None:
    """
    Insight智能体：私域数据分析
    统一AgentHandler入口，编排器会调用该函数
    """
    # 业务逻辑占位：检索私域数据、调用LLM、输出报告到 output_dir/report.md
    pass
```

位置: media agent：`engines/media_agent/agent.py`

```python
from typing import Optional
from engines.common.llm import LLMClient


async def invoke_media_agent(
        task_id: str,
        query: str,
        role: str,
        llm_client: LLMClient,
        output_dir: str,
        progress_callback: Optional = None
) -> None:
    """
    Media智能体：公域网络数据检索
    统一AgentHandler入口，编排器会调用该函数
    """
    # 业务逻辑占位：公域搜索、调用LLM、输出报告到 output_dir/report.md
    pass
```

### 3.5 步骤 3：实现编排器 

#### 3.5.1 新建：`engines/common/reports.py` [复制]

> 职责：**产物目录生成、报告 / 中间文件通用落盘工具**；属于 common 公共基础设施，所有模块（编排器、insight_agent、media_agent、后续 host_agent、report_engine）都可以导入使用。

```python
# engines/common/reports.py
"""
报告与任务产物公共IO工具
职责：
1. get_output_dir：根据task_id、agent角色生成隔离的产物输出目录；读取全局settings.RUNTIME_DIR，禁止业务代码硬编码路径。
2. save_report：通用文本产物落盘工具；自动创建父目录、统一utf‑8编码；用于md报告、json证据、中间产物文件写入。

- 多任务、多角色天然目录隔离：{RUNTIME_DIR}/{task_id}/{role}
"""
from pathlib import Path
from engines.contracts.settings import get_settings
from engines.contracts.agent_rules import ROLE_KEY


def get_output_dir(task_id: str, role: ROLE_KEY) -> str:
    """
    根据task_id与agent角色，生成该角色专属产物输出根目录路径。
    - 根目录取自全局配置 settings.RUNTIME_DIR，不硬编码var路径；
    - 目录格式：`{RUNTIME_DIR}/{task_id}/{role}`
    - 同一个task_id下，insight/media各自独立子目录，产物隔离，不会互相覆盖。

    :param task_id: 本次研究任务唯一UUID标识
    :param role: 智能体角色key，insight / media / host / report
    :return: 字符串格式的完整产物根目录
    """
    runtime_base = Path(get_settings().RUNTIME_DIR)
    return str(runtime_base / f"{task_id}/{role}")


def save_report(
    output_dir: str | Path,
    filename: str,
    content: str,
) -> Path:
    """
    使用明确文件名将文本报告/产物写入指定目录；自动兜底创建父级目录。
    适用：Agent输出md报告、中间产物文本文件、证据json文本。

    流程：
    1. 拼接完整文件路径 output_dir / filename
    2. 若上级目录不存在，递归创建目录(parents=True, exist_ok=True)
    3. 使用utf‑8编码写入文本内容
    4. 返回写入完成的Path对象，上层可以用于日志打印、后续读取文件

    :param output_dir: 产物输出根目录（调用get_output_dir返回的目录）
    :param filename: 目标文件名，例如 report.md / evidences.json / section_01.md
    :param content: 需要写入的字符串文本内容
    :return: Path 已经写入完成的文件绝对路径对象
    """
    target_path = Path(output_dir) / filename
    # 保证目录一定存在，多任务并发不会因为目录未创建抛FileNotFound
    target_path.parent.mkdir(parents=True, exist_ok=True)
    # utf‑8固定编码，避免Windows/linux编码乱码问题
    target_path.write_text(content, encoding="utf-8")
    return target_path
```

#### 3.5.2 任务编排分发实现

位置: `engines/orchestration/agent_orchestrator.py` 

**受控多‑Agent 编排核心模块**；前置依赖：`ResearchTaskManager`任务管理器、`common.reports`产物 IO 工具、`LLMClient`模型客户端、角色日志上下文`router_log_by_role`、各个 Agent 的入口函数。

**编排器的定位**

**只做调度 + 统一前置切面，不做业务分析、不读写报告文件**。

1. **后台并发执行 Agent**：HTTP 接口不等待大模型 / 检索耗时操作，立刻返回`task_id`，insight、media 两个 Agent 后台并发跑。
2. **抽公共重复逻辑到切面**：每个 Agent 启动前都要做：切换角色日志、按角色生成 LLMClient、生成任务角色隔离产物目录、异常隔离。不把这套样板代码复制到每个 Agent 里面。
3. **Agent 可插拔**：新增 Agent，尽量不改编排器主体，只需要实现统一签名入口，注册到映射字典。
4. **异常隔离**：一个 Agent 报错，只打印日志，不影响另一个 Agent，不搞崩整个 asyncio 事件循环。

**组件分工**

| 部分                       | 作用                                                         |
| :------------------------- | :----------------------------------------------------------- |
| `AgentHandler`             | 类型协议，约束所有 Agent 入口函数的入参与返回，给 IDE/mypy 静态检查 |
| `_agent_handlers`          | 角色→Agent 入口函数映射字典，实现可插拔注册                  |
| `dispatch_tasks()`         | **对外同步入口**，遍历所有 Agent 角色，构造协程，交给任务管理器后台提交，立刻返回，不阻塞 HTTP |
| `_execute_research_task()` | **私有协程切面**，单个 Agent 完整执行流程：日志上下文→构造 LLM→获取产物目录→调用 Agent 业务入口→捕获异常 |

**执行流程**

1. `ResearchService`调用`orchestrator.dispatch_tasks(task_id, query)`；
2. 循环 insight、media 角色，调用`_execute_research_task`生成协程对象；
3. 协程交给`research_task_manager.submit_task()`，内部`asyncio.create_task`丢进事件循环后台；
4. `dispatch_tasks`直接 return，HTTP 返回 task_id 给前端；
5. 后台事件循环调度执行协程：执行切面逻辑，再调用真正 Agent 业务`invoke_xxx_agent`；
6. 单个 Agent 抛出异常，切面内 try‑except 捕获，仅打日志，异常不向外冒泡。

**前置结构:  基于此基础进行实现**

```python
# engines/orchestration/agent_orchestrator.py
from pathlib import Path
from typing import Callable, Awaitable

from engines.common.llm import LLMClient
from engines.common.research_tasks import research_task_manager
from engines.common.reports import get_output_dir
from engines.contracts.agent_rules import ROLE_KEY
from engines.insight_agent.agent import invoke_insight_agent
from engines.media_agent.agent import invoke_media_agent
from engines.common.logger import route_logs_by_role
from loguru import logger

# 代表一个agent-handler函数
# Callable[[入参类型列表], 返回值类型]：Python typing 用来描述函数类型。
AgentHandler = Callable[
    [
        str, # task_id
        str, # query
        str, # role
        LLMClient, # 模型对象
        str,   # 输出目标
        Awaitable | None  # 异步的回到函数,参数不确定! 后续用于返回进度 progress_callback 进度回调
    ] , # 参数 每个AGENT参数
    Awaitable[None]
]

# Awaitable[None] -> 调用的agent异步没有返回值函数 -> 这是一个可等待对象（协程）；当你 await 这个对象 执行完毕之后，最终函数返回 None。

class ResearchAgentOrchestrator:

    def __init__(self):
        # Agent映射表：RoleKey → AgentHandler异步函数
        # 新增智能体：只需要实现符合AgentHandler签名的入口函数，在这里增加一条映射，编排器主体无需改动
        self._agent_handlers : dict[ROLE_KEY,AgentHandler] = {

        }

    def dispatch_tasks(self, task_id: str, query: str) -> None:
        """
        分派任务：遍历所有注册Agent，构造协程对象，提交后台并发执行。

        重要特性：本函数是同步函数，**不会阻塞当前HTTP请求**；
        协程对象只是被打包，由research_task_manager.submit_task交给asyncio.create_task放到事件循环后台运行；
        HTTP接口拿到task_id可以立刻返回给前端，不需要等待Agent大模型、检索耗时逻辑执行完毕。

        :param task_id: 全局唯一任务UUID
        :param query: 用户提交的舆情研究主题/查询
        """


    async def _execute_research_task(self, task_id: str, role: ROLE_KEY, query: str) -> None:
        """
        【Agent执行切面层】单个角色Agent完整执行流程
        本层职责（统一横切逻辑，避免每个Agent复制粘贴重复样板）：
        1. 进入角色专属日志上下文 router_log_by_role(role)，日志自动分流到对应角色日志文件；
        2. 根据角色role读取配置，构造对应角色LLMClient实例；
        3. 调用公共工具 get_output_dir 获取该Agent专属产物输出目录；
        4. 调用真正Agent业务入口invoke_xxx_agent，将output_dir路径传递给Agent；
        5. 全局捕获单个Agent内部全部异常；**一个Agent失败，不影响另外一个Agent运行，不崩整个事件循环**。

        本切面层不做：
            - 文件IO落盘（save_report交给Agent业务层，common.reports提供工具）
            - 业务检索、Prompt组装、LLM调用、报告生成；全部下沉各个Agent内部。

        :param task_id: 全局任务id
        :param role: 当前要执行的智能体角色 insight / media
        :param query: 用户原始研究query
        """
```

**完整实现:**

```python
# engines/orchestration/agent_orchestrator.py
from pathlib import Path
from typing import Callable, Awaitable

from engines.common.llm import LLMClient
from engines.common.research_tasks import research_task_manager
from engines.common.reports import get_output_dir
from engines.contracts.agent_rules import ROLE_KEY
from engines.insight_agent.agent import invoke_insight_agent
from engines.media_agent.agent import invoke_media_agent
from engines.common.logger import route_logs_by_role
from loguru import logger

# 代表一个agent-handler函数
# Callable[[入参类型列表], 返回值类型]：Python typing 用来描述函数类型。
AgentHandler = Callable[
    [
        str, # task_id
        str, # query
        str, # role
        LLMClient, # 模型对象
        str,   # 输出目标
        Awaitable | None  # 异步的回到函数,参数不确定! 后续用于返回进度 progress_callback 进度回调
    ] , # 参数 每个AGENT参数
    Awaitable[None]
]
# Awaitable = 可等待对象。凡是能放到 await xxx 后面的东西，类型上就是 Awaitable
# Awaitable[None] -> 调用的agent异步没有返回值函数 -> 这是一个可等待对象（协程）；当你 await 这个对象 执行完毕之后，最终函数返回 None。

class ResearchAgentOrchestrator:

    def __init__(self):
        # Agent映射表：RoleKey → AgentHandler异步函数
        # 新增智能体：只需要实现符合AgentHandler签名的入口函数，在这里增加一条映射，编排器主体无需改动
        self._agent_handlers : dict[ROLE_KEY,AgentHandler] = {
            "insight": invoke_insight_agent,
            "media": invoke_media_agent,
        }

    def dispatch_tasks(self, task_id: str, query: str) -> None:
        """
        分派任务：遍历所有注册Agent，构造协程对象，提交后台并发执行。
        重要特性：本函数是同步函数，**不会阻塞当前HTTP请求**；
        协程对象只是被打包，由research_task_manager.submit_task交给asyncio.create_task放到事件循环后台运行；
        HTTP接口拿到task_id可以立刻返回给前端，不需要等待Agent大模型、检索耗时逻辑执行完毕。
        :param task_id: 全局唯一任务UUID
        :param query: 用户提交的舆情研究主题/查询
        """
        for role in self._agent_handlers:
            # 仅仅构造协程对象，此处还没有真正执行协程内部代码
            coro = self._execute_research_task(task_id, role, query)
            # 提交给任务管理器，创建asyncio.Task，后台调度运行
            research_task_manager.submit_task(coro)

    async def _execute_research_task(self, task_id: str, role: ROLE_KEY, query: str) -> None:
        """
        【Agent执行切面层】单个角色Agent完整执行流程
        本层职责（统一横切逻辑，避免每个Agent复制粘贴重复样板）：
        1. 进入角色专属日志上下文 router_log_by_role(role)，日志自动分流到对应角色日志文件；
        2. 根据角色role读取配置，构造对应角色LLMClient实例；
        3. 调用公共工具 get_output_dir 获取该Agent专属产物输出目录；
        4. 调用真正Agent业务入口invoke_xxx_agent，将output_dir路径传递给Agent；
        5. 全局捕获单个Agent内部全部异常；**一个Agent失败，不影响另外一个Agent运行，不崩整个事件循环**。
        本切面层不做：
            - 文件IO落盘（save_report交给Agent业务层，common.reports提供工具）
            - 业务检索、Prompt组装、LLM调用、报告生成；全部下沉各个Agent内部。

        :param task_id: 全局任务id
        :param role: 当前要执行的智能体角色 insight / media
        :param query: 用户原始研究query
        """
        # 上下文管理器：with块内全部日志，会打上role角色标记，分流写入insight.log/media.log
        with route_logs_by_role(role):
            try:
                # 1. 根据角色元数据，读取.env对应角色全套模型配置，生成LLMClient只读实例
                llm_client = LLMClient.from_role(role)

                # 2.【公共基础设施】调用common.reports工具，生成当前Agent专属产物目录
                # 目录规则：RUNTIME_DIR/{task_id}/{role}，公私域产物物理隔离
                output_dir = get_output_dir(task_id, role)

                # 3. 调用注册好的Agent业务handler
                # 编排器只负责把output_dir路径参数传递给Agent；
                # 真正的文件写入save_report，由Agent业务代码内部导入common.reports完成。
                await self._agent_handlers[role](
                    task_id,
                    query,
                    role,
                    llm_client,
                    output_dir,
                    None  # 回调先不传递后续处理
                )

            except Exception as error:
                # 捕获单个Agent全部运行期异常：检索异常、LLM调用异常、文件IO异常等
                # 仅打印错误日志，不向上抛异常；避免一个Agent崩溃把整个asyncio事件循环破坏
                logger.error(f"{role} 研究智能体执行期间出现了异常: {error}")
                return
```

技术要点：

1. `AgentHandler` 使用`Callable[...]`定义协议，约束所有 Agent 入口函数参数与返回值，新增 Agent 只需要实现同样签名注册到字典即可，编排器代码不用改动。
2. `dispatch_tasks`循环生成协程，交给`research_task_manager.submit_task`，insight 与 media**并发运行**，不是串行。
3. `_execute_research_task`内部 try‑except 捕获 Agent 异常，异常打日志，不会导致整个服务崩溃。
4. `router_log_by_role(role)`：日志上下文隔离；每个 Agent 独立输出目录，报告文件不会互相覆盖。

调用关系:

```ini
dispatch_tasks（普通同步函数）
    └── submit_task(协程对象)
         └── asyncio.Task 后台调度执行协程
              └── _execute_research_task【切面层：日志、LLM、目录、异常捕获】
                   └── await agent_handler(真正agent业务逻辑)
```

**技术点: OOP / AOP** 

**OOP 面向对象编程**：以**对象、类**为核心，把业务能力封装进类 / 方法。

例：`insight_agent`、`media_agent` 两个 Agent，各自封装自己的检索、LLM、报告生成业务逻辑，属于 OOP。

**AOP 面向切面编程**：**把通用横切逻辑抽离出来，和核心业务代码分离**。

横切逻辑：不是业务主逻辑，但是每个业务流程都要执行的通用代码。

> 咱们代码里 `_execute_research_task` 就是**切面层**。

**AOP 特点**

1. **业务与通用逻辑解耦**：Agent 只关心核心业务，日志、目录、异常处理放在切面统一处理
2. **一处修改，全局生效**：改动切面代码，所有 Agent 自动生效，不用逐个改 Agent
3. **非侵入**：不需要修改 Agent 业务函数内部代码，在外层包装增强
4. 关注点分离：业务逻辑、基础设施横切逻辑分开维护

**AOP 适用场景**

日志记录、统一异常捕获、资源初始化、权限校验、埋点 / 进度事件上报、链路追踪。

一句话总结

OOP：**把业务能力分到不同对象**（insight/media 两个 Agent）；

AOP：**抽取所有对象共用的通用横切逻辑，在外层统一包装增强**

### 3.6 步骤 4：业务服务层 

位置: `app/services/research/research_service.py`

> 职责：对外业务入口；创建业务任务记录；调用编排器分发任务；返回 task_id；**不关心 Agent 内部实现，不等待 Agent 执行完成**。

```python
from engines.orchestration.agent_orchestrator import ResearchAgentOrchestrator
from engines.common.research_tasks import research_task_manager, ResearchTask


class ResearchService:
    """
    研究任务服务
    职责：创建研究任务记录、调用编排器分发后台任务、对外提供任务查询
    不负责：初始化LLM、Agent协程创建、Agent业务逻辑、asyncio Task集合管理
    """

    def __init__(self) -> None:
        self._orchestrator = ResearchAgentOrchestrator()

    def research(self, query: str) -> str:
        """
        启动一次研究任务
        :param query: 用户研究主题
        :return: task_id，前端拿到task_id轮询查询任务状态与产物
        """
        # 1. 创建业务任务记录
        research_task: ResearchTask = research_task_manager.create_task(query)
        # 2. 将任务交给编排器分派后台Agent任务
        self._orchestrator.dispatch_tasks(
            research_task.task_id,
            query
        )
        # 3. 立刻返回task_id，不等待Agent执行完毕
        return research_task.task_id

    def get_task(self, task_id: str) -> ResearchTask | None:
        """对外查询业务任务记录"""
        return research_task_manager.get_task(task_id)
```

> 技术要点：
>
> 1. `research()`是同步函数；HTTP 接口直接调用；不会阻塞等待耗时 Agent 逻辑。
> 2. 如果 HTTP 接口等待完整 Agent 执行，会出现连接超时、连接占满问题。
> 3. 边界：ResearchService 只做编排调度转发，不侵入 Agent、LLM、任务管理器内部实现。

### 3.7 双 Agent 运行流程总结

```mermaid
flowchart TB
    Dispatch["dispatch_tasks(task_id, query)"]
    Dispatch --> InsightTask["submit_task(insight coroutine)"]
    Dispatch --> MediaTask["submit_task(media coroutine)"]

    InsightTask --> InsightLog["route_logs_by_role('insight')"]
    MediaTask --> MediaLog["route_logs_by_role('media')"]

    InsightLog --> InsightLLM["LLMClient.from_role('insight')"]
    MediaLog --> MediaLLM["LLMClient.from_role('media')"]

    InsightLLM --> InsightHandler["invoke_insight_agent"]
    MediaLLM --> MediaHandler["invoke_media_agent"]

    InsightHandler --> InsightFile["insight/report.md"]
    MediaHandler --> MediaFile["media/report.md"]
```

完整时序

```mermaid
sequenceDiagram
    participant Client as 调用方
    participant API as Research API
    participant Service as ResearchService
    participant Manager as ResearchTaskManager
    participant Orchestrator as ResearchAgentOrchestrator
    participant Insight as Insight Agent
    participant Media as Media Agent

    Client->>API: POST /api/research {query}
    API->>Service: start_research(query)
    Service->>Manager: create_task(query)
    Manager-->>Service: ResearchTask(task_id, query)
    Service->>Orchestrator: dispatch_tasks(task_id, query)
    Orchestrator->>Manager: submit_task(insight coroutine)
    Orchestrator->>Manager: submit_task(media coroutine)
    Service-->>API: task_id
    API-->>Client: run_id

    par Insight 后台执行
        Orchestrator->>Insight: invoke_insight_agent(...)
    and Media 后台执行
        Orchestrator->>Media: invoke_media_agent(...)
    end
```

需要注意：

- HTTP 请求在后台任务完成前就返回。
- Insight 和 Media 使用同一个 `task_id`。
- 两个 Agent 使用不同角色和不同输出目录。
- Manager 统一持有后台任务，后面应用关闭顺便清理。

## 4. ResearchService: 业务服务层搭建

整体链路：前端 HTTP 请求 → FastAPI 路由`research_router.py` → 依赖注入拿到`ResearchService` → `ResearchService`创建任务 + 调用编排器 → 编排器提交后台协程 → HTTP 立刻返回`task_id`。

包含 4 部分：

1. `research_service.py` 业务服务层（完善新增`get_research_results`读取磁盘产物接口，给`/results`路由使用）
2. `research_schema.py` 请求 / 响应 Pydantic 模型
3. `dependencies.py` 依赖注入`ResearchServiceDep`
4. `research_router.py` API 路由 + 接口注释文档（Swagger/OpenAPI 自动生成）
5. 联调说明、前端测试流程、接口入参出参、错误场景

### 4.1 接口说明

#### 接口 1：POST /api/research

提交舆情研究任务

**请求体示例**

```
{
  "query": "分析2026年AI大模型行业舆情趋势"
}
```

**成功返回 200 示例**

```
{
  "task_id": "3f2a91bc23ce41189abc87654321"
}
```

**异常**：query 为空返回`422`参数校验错误。

#### 接口 2：GET /api/research/results?task_id=xxx

获取任务已生成角色报告

**请求示例**

```
GET /api/research/results?task_id=3f2a91bc23ce41189abc87654321
```

**成功返回 200 三种场景**

1. 双 Agent 全部完成

   ```python
   {
     "task_id": "3f2a91bc23ce41189abc87654321",
     "results": {
       "insight": "# 私域分析报告\n内容...",
       "media": "# 公域分析报告\n内容..."
     }
   }
   ```

2. 仅 insight 完成，media 还在执行 / 异常

   ```json
   {
     "task_id": "3f2a91bc23ce41189abc87654321",
     "results": {
       "insight": "# 私域分析报告\n内容..."
     }
   }
   ```

3. 两个 Agent 都未生成报告

   ```json
   {
     "task_id": "3f2a91bc23ce41189abc87654321",
     "results": {}
   }
   ```

### 4.2 Pydantic 请求响应 Schema

位置:  `app/schemas/research_schema.py`

> 接口入参、出参模型；自带 query 非空校验；OpenAPI/Swagger 文档自动识别。

```python
# app/schemas/research_schema.py
from pydantic import BaseModel, Field, field_validator


class ResearchRequest(BaseModel):
    """
    POST /api/research 请求体
    提交舆情研究任务，传入研究主题query
    """
    # ""  None  -
    query: str = Field(..., description="舆情研究主题，不允许为空字符串")

    @field_validator("query")
    @classmethod
    def query_not_blank(cls, value: str) -> str:
        """校验query不能全是空白字符，去除首尾空格"""
        value = value.strip()
        if not value:
            raise ValueError("研究主题query不能为空，请输入有效研究内容")
        return value


class ResearchResponse(BaseModel):
    """
    POST /api/research 成功返回响应
    提交任务成功，返回task_id，任务后台继续执行
    """
    task_id: str = Field(description="全局唯一研究任务UUID")


class ResearchResultsResponse(BaseModel):
    """
    GET /api/research/results 响应模型
    results字典：key=角色(insight/media)，value=对应角色report.md完整文本；
    角色未完成/文件不存在，则该key不会出现在results字典中。
    """
    task_id: str = Field(description="查询的任务ID")
    results: dict[str, str] = Field(
        default_factory=dict,
        description="各角色已经落盘的报告文本，key：insight/media；value：md原文"
    )
```

### 4.3 业务服务层 

位置: `app/services/research/research_service.py`

```python
# app/services/research/research_service.py
from pathlib import Path
from typing import Optional, Tuple

from engines.orchestration.agent_orchestrator import ResearchAgentOrchestrator
from engines.common.research_tasks import research_task_manager, ResearchTask
from engines.common.reports import get_output_dir


class ResearchService:
    """
    研究任务服务层
    1. 创建业务任务记录；
    2. 调用编排器，分发insight/media后台Agent任务；
    3. 对外提供任务记录查询；
    4. 读取磁盘已经落盘的各角色报告产物，给查询接口使用。
    """

    def __init__(self) -> None:
        # 初始化编排器实例
        self._orchestrator = ResearchAgentOrchestrator()

    def research(self, query: str) -> str:
        """
        启动一次舆情研究任务
        :param query: 用户输入的研究主题
        :return: task_id 全局唯一任务UUID
        """
        # 1. 在任务管理器创建业务任务记录
        research_task: ResearchTask = research_task_manager.create_research_task(query)
        # 2. 交给编排器，分发后台Agent协程任务
        self._orchestrator.dispatch_tasks(
            research_task.task_id,
            query
        )
        # 3. 直接返回task_id，不等待大模型、检索等耗时业务执行
        return research_task.task_id

	# 
    def get_research_results(self, task_id: str) -> Tuple[str, dict[str, str]]:
        """
        读取任务已经生成的各角色报告产物 report.md
        > 注意：只读磁盘现有文件，**不会阻塞等待Agent执行完毕**。
        > 角色文件不存在，则该角色不放入返回字典。

        :param task_id: 研究任务ID
        :return: (task_id, results_dict)
            results_dict key=角色key(insight/media), value=report.md完整文本
        """
        # 先校验任务是否存在；任务不存在也原样返回空results，交由路由层处理异常响应
        research_task: ResearchTask =                 research_task_manager.get_research_task(task_id)
        if not research_task:
            raise ValueError(f"{task_id}:任务不存在")
        results: dict[str, str] = {}
        # 当前只处理insight、media两个Agent产物；后续host/report可以在这里扩展
        roles = ["insight", "media"]
        for role in roles:
            output_dir = get_output_dir(task_id, role)
            report_file = Path(output_dir) / "report.md"
            if report_file.exists() and report_file.is_file():
                results[role] = report_file.read_text(encoding="utf‑8")
        return task_id, results
```

> 关键技术要点
>
> 1. `research()`同步函数，调用`dispatch_tasks`，协程交给`asyncio.create_task`后台运行，HTTP 不会卡住；
> 2. get_research_results()只是磁盘文件读取，不会主动等待 Agent 跑完；
>    - 如果 Agent 还没跑完 → `report.md`还没生成 → 该 role 不在 results；
>    - 如果 Agent 执行异常崩溃 → 文件也不会生成；
> 3. 返回`Tuple[str, dict[str,str]]`，直接给路由组装响应模型。

### 4.4 FastAPI 依赖注入 `app/dependencies.py`

> 统一管理`ResearchServiceDep`；后续可以在这里扩展：数据库会话、配置对象、权限校验；
>
> FastAPI 路由通过依赖注入拿到`ResearchService`实例，避免每个路由手动 new 对象。

```python
# app/dependencies.py
from typing import Annotated
from fastapi import Depends

from app.services.research.research_service import ResearchService


# 全局单例：ResearchService；整个web应用复用同一个实例
_research_service = ResearchService()

# 全局单例：ResearchService；整个web应用复用同一个实例
def get_research_service() -> ResearchService:
    """获取研究任务服务实例"""
    return ResearchService()


# 类型别名，路由直接写：service: ResearchServiceDep = Depends(get_research_service)
ResearchServiceDep = Annotated[ResearchService, Depends(get_research_service)]
```

### 4.5  HTTP 路由 `app/api/research_router.py`

> 两个接口完整实现：
>
> 1. `POST /api/research` 提交任务；
> 2. `GET /api/research/results` 根据 task_id 读取磁盘报告；
>
> 增加异常处理：task_id 不存在时返回 404；自动生成 OpenAPI 接口文档；写清楚接口说明、请求示例、响应示例。

```python
"""
app/api/research_router.py
研究任务顶层HTTP路由模块

职责：
对外暴露舆情任务的两个核心HTTP接口：
1. POST /api/research：【启动研究任务入口】前端传入query，创建任务，后台异步启动完整舆情流水线；接口立刻返回task_id，**不会阻塞等待任务执行完成**；
    > 注意：本接口仅仅是提交任务到后台；任务真正执行全部在research_task_manager后台协程；
    > 返回task_id之后，前端两件事：
    > ① 拿着task_id去建立SSE长连接：GET /api/events/stream?task_id=xxx，实时接收进度；
    > ② 后续可以用task_id调用 /api/research/results 拉取已经产出的角色报告md文本。

2. GET /api/research/results：【获取已经产出的角色结果】传入task_id，读取磁盘上insight/media已经生成好的report.md，返回文本给前端；
    > 这个是**轮询拉取结果的兜底接口**；SSE只推进度事件，不会把大篇md报告文本塞进SSE流（避免SSE报文巨大）；报告正文单独走这个http接口拉磁盘文件。

依赖：
ResearchServiceDep：顶层编排服务；
schema：ResearchRequest/ResearchResponse/ResearchResultsResponse 为pydantic入参出参模型。

"""
from fastapi import APIRouter
from app.dependencies import ResearchServiceDep
from app.schemas.research_schema import (
    ResearchRequest,
    ResearchResponse,
    ResearchResultsResponse
)

router = APIRouter(prefix="/api/research", tags=["研究路由"])


@router.post("", response_model=ResearchResponse, description="开始研究接口")
async def start_research_endpoint(payload: ResearchRequest, service: ResearchServiceDep):
    """POST /api/research 启动研究工作流
    入参：ResearchRequest，里面携带用户研究query；
    业务流程：
    1. 调用service.research(query)；内部创建task，调用orchestrator分发insight/media后台任务；
    2. 接口立刻返回task_id；任务在后台协程异步运行；HTTP请求不阻塞；

    前端调用之后标准流程：
    1. 拿到返回task_id；
    2. 建立SSE长连接 /api/events/stream?task_id=xxx 监听实时进度；
    3. SSE收到insight/media角色ROLE_RESULT之后，可以调用GET /api/research/results拉取md原文；
    4. 后续Host研判完成之后，手动调用报告模块接口生成综合报告。
    """
    return ResearchResponse(task_id=service.research(payload.query))


@router.get("/results", response_model=ResearchResultsResponse, description="获取研究结果接口")
def get_research_result_endpoint(
        service: ResearchServiceDep,
        task_id: str
):
    """获取指定研究任务的各角色结果
    作用：兜底HTTP查询接口；读取磁盘已经落盘的insight/media report.md原始文本；
    注意：
    1. 不会等待任务完成；有什么文件就读什么文件；如果角色还没跑完、report.md还不存在，该role就不会出现在results字典；
    2. **这里只能拿到insight/media的角色原始章节报告；拿不到Host研判结果，拿不到最终综合报告；**
    3. 最终综合报告需要调用报告模块下载接口获取。
    """
    resolved_task_id, research_results = service.get_research_results(task_id)
    return ResearchResultsResponse(task_id=resolved_task_id, results=research_results)
```

### 4.6 模拟 Agent 统一入口占位

> 1. 导入 `save_report` 工具（来自`engines.common.reports`）
> 2. 占位内部模拟业务耗时（`asyncio.sleep`模拟检索 + LLM 耗时）
> 3. 构造模拟 markdown 报告，调用`save_report`写入`report.md`
> 4. 保留函数签名完全不变，**保证和前面定义的`AgentHandler`契约完全兼容，编排器不需要改任何代码**
> 5. 可以人为制造模拟异常（注释开启，用来测试 `/results`接口 key 缺失的场景）

#### 3.4.1 InsightAgent 入口

文件路径：`engines/insight_agent/agent.py`

```python
import asyncio
from typing import Optional
from engines.common.llm import LLMClient
from engines.common.reports import save_report


async def invoke_insight_agent(
        run_id: str,
        query: str,
        role: str,
        llm_client: LLMClient,
        output_dir: str,
        progress_callback: Optional = None
) -> None:
    """
    Insight智能体：私域数据分析
    统一AgentHandler入口，编排器会调用该函数
    :param run_id: 全局任务task_id
    :param query: 用户原始研究query
    :param role: 角色key insight
    :param llm_client: insight角色模型客户端实例
    :param output_dir: 该角色产物目录，RUNTIME_DIR/{task_id}/insight
    :param progress_callback: 进度上报回调（预留，当前demo暂不使用）
    """

    # ========== 模拟业务：模拟私域数据检索、大模型分析耗时，实际业务删除sleep ==========
    await asyncio.sleep(2.0)

    # 【可选：打开下面代码模拟Agent异常，测试results接口key缺失场景】
    # raise RuntimeError("模拟InsightAgent执行异常，不会生成report.md")

    # 模拟生成私域分析markdown报告
    demo_md = f"""# 私域检索分析报告【模拟占位】
    > task_id: `{run_id}`
    > 研究主题：**{query}**
    > 角色：{role}

    ## 1. 私域证据概览
    - 模拟从MySQL/Milvus拉取私域UGC证据
    - 共模拟获取12条相关证据

    ## 2. 维度分析
    1. 舆情整体态势：模拟私域舆情研判结果
    2. 风险点：模拟识别到若干风险言论
    3. 传播路径：模拟私域社群传播链路分析

    > 注意：本文件为Demo模拟产物；后续接入真实检索与LLM之后替换全部内容。
    """
    # 调用公共IO工具，写入report.md到output_dir
    save_report(
        output_dir=output_dir,
        filename="report.md",
        content=demo_md
    )
```

#### 4.6.2 MediaAgent 入口

文件路径：`engines/media_agent/agent.py`

```python
import asyncio
from typing import Optional
from engines.common.llm import LLMClient
from engines.common.reports import save_report


async def invoke_media_agent(
        run_id: str,
        query: str,
        role: str,
        llm_client: LLMClient,
        output_dir: str,
        progress_callback: Optional = None
) -> None:
    """
    Media智能体：公域网络数据检索
    统一AgentHandler入口，编排器会调用该函数

    :param run_id: 全局任务task_id
    :param query: 用户原始研究query
    :param role: 角色key media
    :param llm_client: media角色模型客户端实例
    :param output_dir: 该角色产物目录，RUNTIME_DIR/{task_id}/media
    :param progress_callback: 进度上报回调（预留，当前demo暂不使用）
    """

    # ========== 模拟业务：模拟公域搜索、大模型分析耗时，实际业务删除sleep ==========
    await asyncio.sleep(3.0)

    # 【可选：打开下面代码模拟Agent异常，测试results接口key缺失场景】
    # raise RuntimeError("模拟MediaAgent执行异常，不会生成report.md")

    # 模拟生成公域分析markdown报告
    demo_md = f"""# 公域检索分析报告【模拟占位】
    > task_id: `{run_id}`
    > 研究主题：**{query}**
    > 角色：{role}

    ## 1. 公域证据概览
    - 模拟调用外部搜索API抓取网页、新闻资讯
    - 模拟获取18条公域相关网页证据

    ## 2. 维度分析
    1. 全网舆情走势：模拟公域媒体舆情统计
    2. 重点媒体观点汇总：模拟主流媒体立场梳理
    3. 热点事件溯源：模拟公域事件时间线还原

    > 注意：本文件为Demo模拟产物；后续接入真实检索与LLM之后替换全部内容。
    """
    # 调用公共IO工具，写入report.md到output_dir
    save_report(
        output_dir=output_dir,
        filename="report.md",
        content=demo_md
    )
```

### 4.7 启动前后端测试

#### 4.7.1 挂载路由 

位置: `app/app.py`

```python
from fastapi import FastAPI
from app.routers.rest import config
from app.exceptions.exception_handlers import register_exception_handlers
from app.routers.rest import research
app = FastAPI(description="尚舆")

# 注册全局异常处理器
register_exception_handlers(app)

# 注册其他层路由处理
app.include_router(config.router)
app.include_router(research.router)
```

#### 4.7.2 启动测试

<img src="assets/image-20260907223454053.png" alt="image-20260907223454053" style="zoom:33%;" />

## 5. 发布‑订阅模式（Publish‑Subscribe）理解

章节目标

1. 理解发布‑订阅模式的核心概念、角色与应用价值
2. 掌握事件总线的基础实现原理，理解消息数据传递流程
3. 能够区分硬编码调用与发布‑订阅模式的差异，理解解耦的意义
4. 能够分析简易实现的优缺点，识别生产环境需要补齐的能力

### 5.1 模式概述

发布‑订阅是一种**事件驱动的解耦设计模式**。

系统组件之间不直接进行函数调用，全部通过 **事件总线（Event Bus)** 完成消息传递。

四大核心角色

| 角色                  | 说明                                                         |
| :-------------------- | :----------------------------------------------------------- |
| 事件总线 EventBus     | 中间调度中心，维护事件与订阅回调的映射；接收发布消息，分发给所有订阅者 |
| 事件类型 event_type   | 事件分类标识，用于区分不同业务消息，例如`weather`天气事件、`tech`科技事件 |
| 订阅者 Subscriber(收) | 关心某一类业务事件，提前向事件总线注册回调函数；当对应事件发布时，回调被触发处理消息数据 |
| 发布者 Publisher(发)  | 产生业务事件与消息数据，将事件类型与数据提交给事件总线；**发布者不感知任何订阅者的存在** |

> 核心设计思想：**发布者与订阅者完全解耦，两者只依赖事件总线。新增 / 移除订阅者，不需要修改发布者业务代码。**

类比业务场景：业务系统消息通知。

发布者产生天气变更事件，不需要硬编码调用短信、日志、报表多个模块；各个模块作为订阅者自行订阅事件，收到消息执行业务处理。

### 5.2 简易同步事件总线实现

> 说明：仅用于理解原理，**后续会调整具体实现**。

```python
from typing import Any, Callable

# 事件总线存储容器
# key:事件类型字符串；value:该事件下全部订阅回调函数列表
event_container: dict[str, list[Callable]] = {}


def subscribe(event_type: str, callback: Callable[[dict[str, Any]], None]) -> None:
    """
    订阅事件：向事件总线注册回调函数
    :param event_type: 事件类型标识
    :param callback: 回调函数，事件触发时被调用，接收发布方传递的数据字典
    """
    if event_type not in event_container:
        event_container[event_type] = []
    event_container[event_type].append(callback)


def publish(event_type: str, data: dict[str, Any]) -> None:
    """
    发布事件：向该事件的全部订阅者广播消息数据
    :param event_type: 事件类型标识
    :param data: 需要向下传递的业务数据载荷
    """
    if event_type not in event_container:
        return
    # 遍历事件下所有订阅回调，依次执行，传入消息载荷
    for cb in event_container[event_type]:
        cb(data)


# ---------------- 订阅回调函数定义 ----------------
def sms_notify_weather(data: dict[str, Any]) -> None:
    """订阅天气事件：发送短信通知"""
    print(f"[短信模块] 发送天气通知：城市={data['city']}，天气={data['condition']}")


def log_record_weather(data: dict[str, Any]) -> None:
    """订阅天气事件：记录天气日志"""
    print(f"[日志模块] 记录天气日志：{data}")


def news_handle_tech(data: dict[str, Any]) -> None:
    """订阅科技事件：处理科技新闻消息"""
    print(f"[新闻模块] 收到科技资讯：{data['title']}")


# ---------------- 1. 注册订阅：订阅必须在发布之前完成 ----------------
subscribe("weather", sms_notify_weather)
subscribe("weather", log_record_weather)
subscribe("tech", news_handle_tech)

# ---------------- 2. 发布事件，广播业务数据 ----------------
print("--- 发布 weather 天气变更事件 ---")
publish("weather", data={"city": "北京", "condition": "大雨"})

print("\n--- 发布 tech 科技资讯事件 ---")
publish("tech", data={"title": "新一代大模型正式发布"})
```

输出

```
--- 发布 weather 天气变更事件 ---
[短信模块] 发送天气通知：城市=北京，天气=大雨
[日志模块] 记录天气日志：{'city': '北京', 'condition': '大雨'}

--- 发布 tech 科技资讯事件 ---
[新闻模块] 收到科技资讯：新一代大模型正式发布
```

### 5.3 完整执行流程分析

1. **订阅阶段 `subscribe()`**

   - 判断事件类型是否存在容器，不存在则初始化回调列表；
   - 将**回调函数对象**存入对应事件的列表。

   > 重点：此时**不会执行回调函数**，仅完成函数对象的登记保存。

2. **发布阶段 `publish()`**

   - 根据`event_type`从事件总线容器取出全部订阅回调列表；
   - 循环遍历回调列表，逐个调用回调函数，将业务数据`data`作为入参传入；
   - 所有订阅回调得到同一份业务数据，执行业务处理逻辑。

**自行扩展消息中间件:** 

RabbitMQ 中文教程：https://rabbitmq.cn/tutorials

RabbitMQ 英文官网：https://www.rabbitmq.com/

Kafka 英文官网：https://kafka.apache.org/

Docker 官网文档：https://docs.docker.com/
