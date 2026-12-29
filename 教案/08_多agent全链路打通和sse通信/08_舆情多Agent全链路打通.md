# 报告生成模块 ReportEngine

## 1 报告生成模块总览

### 1.1 业务背景

经过上游多 Agent 流水线执行，系统会在任务目录下产出三份独立的磁盘中间产物：

1. insight Agent：`insight/report.md`，私域视角完整章节正文
2. media Agent：`media/report.md`，公域视角完整章节正文
3. Host Agent：`host/judgements.json`，五维章节结构化研判裁决，**只有全部章节研判闭环后该文件才会生成**

三份产物相互独立、碎片化，不能直接对外交付使用。

> 报告生成模块核心目标：读取上述磁盘产物，做完整性与合法性校验，组装内存结构化报告模型，基于模板渲染输出完整 Markdown 与 HTML 报告；同时对外提供全套 HTTP 接口，支持状态查询、手动触发生成、HTML 预览、文件下载。

> 重要约束：本模块**不调用 LLM 做改写、二次推理**，所有内容完全复用上游已经产出的磁盘文件，只做读取、校验、结构化组装、模板渲染、落盘。

### 1.2 模块文件清单

engines/report_engine/models.py

报告引擎领域模型，包含报告生成状态枚举、报告输入输出结构体、报告生成记录；依赖`SectionJudgement`，源码待补充。

app/services/report/input_loader.py

报告输入加载器，负责磁盘文件存在性校验、读取磁盘文件、JSON 反序列化，组装报告输入对象；依赖公共磁盘工具`get_output_dir`与`SectionJudgement`，已有源码。

engines/report_engine/renderer.py

报告渲染器，接收结构化内存输入，通过模板生成 Markdown、HTML 文本；依赖本模块 models、全局章节配置`SECTION_DEFINITIONS`，源码待补充。

engines/report_engine/engine.py

报告生成主引擎，编排完整的加载‑渲染‑落盘业务流程；依赖 input_loader、renderer、models，源码待补充。

app/services/report/report_service.py

上层业务服务层，封装对外能力，维护报告生成记录，提交后台任务，捕获业务异常；依赖 report_engine、input_loader、models、任务管理器`research_task_manager`，已有源码。

app/api/report_router.py

FastAPI 路由层，对外暴露全套报告 HTTP 接口；依赖 ReportService、pydantic schema，已有源码。

app/schemas/report_schema.py

API 请求、响应 Pydantic 数据契约；依赖 FastAPI，源码待补充。

### 1.3 业务触发模式

两套触发入口**复用同一套底层生成逻辑**，保证业务逻辑只有一份，避免分支差异。

1. **手动 API 触发（调试、兜底、重跑场景）**：调用`POST /api/report/generate`传入`task_id`；服务层校验磁盘产物就绪，提交后台协程执行报告生成。
2. **事件自动触发（待实现扩展点）**：监听 HostAgent「全任务研判完成事件」，当`judgements.json`完整落盘后自动启动报告生成，生产环境推荐使用。

### 1.4 报告生成前置硬性条件

全部条件必须同时满足，任意一项不满足直接抛出业务异常，终止生成流程：

1. 任务目录下三份文件实体全部存在且非空：
   - `{task_dir}/insight/report.md`
   - `{task_dir}/media/report.md`
   - `{task_dir}/host/judgements.json`
2. `judgements.json`可以正常反序列化，并且包含全部 5 个五维章节的`SectionJudgement`研判对象。

> 说明：insight、media 提供原始叙述材料，host 提供公私域交叉比对的研判结论，三者缺一不可。

<img src="assets/image-20260915222950475.png" alt="image-20260915222950475" style="zoom:50%;" />

### 1.5 完整业务时序数据流

前置：HostAgent 完成全部章节研判，通过`save_judgements`节点将结构化裁决写入磁盘`host/judgements.json`。

触发入口：① 前端 HTTP 调用`POST /api/report/generate`手动触发；

1. `ReportService.request_report_generation(task_id)`接收生成请求
2. 调用`InputLoader.get_report_input_status(task_id)`**快速前置校验磁盘文件是否存在**；文件不齐抛出异常`报告输入尚未就绪`。
3. 创建`ReportGeneration`生成记录，做并发保护，禁止同一个 task 同时运行多个生成任务。
4. 通过`research_task_manager.submit_task()`提交报告生成逻辑到后台协程；HTTP 接口立刻返回，不阻塞等待渲染。
5. 后台协程执行`_run_report_generation`：调用`InputLoader.load_report_input()`，读取全部文件、反序列化 JSON，组装内存`ReportInput`输入对象，做深度内容合法性校验。
6. 调用`ReportEngine.generate_report()`执行模板渲染，产出内存中的 Markdown、HTML 字符串`ReportOutput`。
7. 渲染成功：更新生成记录状态为`COMPLETED`，绑定报告产物；渲染异常：捕获异常，状态置为`ERROR`并记录错误信息。

> 对外配套接口：
>
> - `GET /api/report/status`：查询 task 的报告输入文件就绪状态；
> - `GET /api/report/result/{generation_id}`：获取 HTML 用于网页预览；
> - `GET /api/report/download/{generation_id}/{file_type}`：下载 md/html 磁盘报告文件。

### 1.6 对外 HTTP 接口文档

> 路由统一前缀：`/api/report`，标签：`报告路由`

#### 接口 1：GET `/api/report/status`

**功能**：查询任务的报告输入产物就绪状态，供前端轮询，判断是否可以发起报告生成。

请求参数：

| 参数    | 位置  | 类型   | 必填 | 说明            |
| :------ | :---- | :----- | :--- | :-------------- |
| task_id | query | string | 是   | 舆情任务唯一 ID |

响应示例：`ReportStatusResponse`

```json
{
  "task_id": "task_001",
  "prepared": true,
  "found_files": ["insight:report.md","media:report.md","host:judgements.json"]
}
```

- `prepared`：`true`代表三份输入文件全部存在，可触发生成；`false`产物不全，不可生成。
- `found_files`：扫描到的产物清单，用于问题排查定位缺失文件。

异常：task_id 或者任务目录不存在，返回对应业务错误码。

#### 接口 2：POST `/api/report/generate`

**功能**：手动发起报告生成，任务提交后台异步执行，接口直接返回`generation_id`，**不等待渲染完成**。前端拿到 id 之后轮询结果接口。

请求体：`GenerateReportRequest`

```json
{
  "task_id":"task_001"
}
```

响应模型：`GenerateReportResponse`

```json
{
  "generation_id":"generation_xxxxxx",
  "task_id":"task_001"
}
```

业务异常：

1. 输入产物不齐 → `400`，提示`报告输入尚未就绪`
2. 当前 task 已有正在运行的报告任务 → `400`，提示`当前研究任务已有报告正在生成`，防止并发竞态。

#### 接口 3：GET `/api/report/result/{generation_id}`

**功能**：预览报告，返回完整 HTML 文本，浏览器直接渲染；仅生成完成才可访问。

路径参数：

| 参数          | 位置 | 类型   | 必填 | 说明                                       |
| :------------ | :--- | :----- | :--- | :----------------------------------------- |
| generation_id | path | string | 是   | 报告生成记录唯一 ID，来自`/generate`返回值 |

成功响应：`text/html`，直接返回完整 HTML 文本，浏览器可以直接渲染预览。

业务异常：

1. `LookupError:报告生成记录不存在`：generation_id 无效；
2. `RuntimeError:报告生成失败:xxx`：生成流程内部抛出异常，携带错误信息；
3. `RuntimeError:报告尚未完成`：后台任务还在执行，未渲染完毕，需要前端继续轮询。

#### 接口 4：GET `/api/report/download/{generation_id}/{file_type}`

**功能**：下载已经生成完毕的报告文件，支持`html`、`md`两种格式，返回浏览器文件下载响应。

路径参数：

| 参数          | 位置 | 类型   | 必填 | 说明                                    |
| :------------ | :--- | :----- | :--- | :-------------------------------------- |
| generation_id | path | string | 是   | 报告生成记录 ID                         |
| file_type     | path | string | 是   | 枚举：`html` / `md`；其他值返回参数异常 |

成功：二进制文件流，携带下载头触发浏览器保存文件。

业务异常：记录不存在、任务未完成、file_type 非法、磁盘文件丢失，返回对应错误。

------

## 2 报告代码实现

### 2.1 文件：`engines/report_engine/models.py`

```python
"""
engines/report_engine/models.py
报告引擎领域模型
说明：定义报告生成相关全部dataclass与枚举；纯数据载体，无业务逻辑。
"""
from dataclasses import dataclass
from enum import Enum

from engines.contracts.judgement import SectionJudgement


@dataclass(slots=True)
class ReportInput:
    """综合报告生成所需的输入
    承载报告渲染全部上游输入数据：任务id、查询query、双agent原始报告、host结构化研判列表
    """
    generation_id: str
    task_id: str
    query: str
    insight_report: str
    media_report: str
    host_judgements: list[SectionJudgement]


@dataclass(slots=True)
class ReportOutput:
    """综合报告生成后的输出
    保存渲染产物：内存html文本、磁盘html路径/文件名、磁盘md路径/文件名
    """
    html_content: str  #预览
    report_filepath: str  # html的地址
    report_filename: str  # html文件名字
    markdown_filepath: str  # md的地址
    markdown_filename: str  # md的名字


class ReportGenerationStatus(str, Enum):
    """综合报告生成状态枚举
    RUNNING：报告生成任务运行中
    COMPLETED：报告生成执行成功完成
    ERROR：报告生成流程发生异常失败
    """
    RUNNING = "running"
    COMPLETED = "completed"
    ERROR = "error"


@dataclass(slots=True)
class ReportGeneration:
    """单次综合报告生成过程记录
    保存一次报告生成全生命周期数据；内存存储，进程重启丢失。
    """
    report_input: ReportInput
    report_output: ReportOutput | None = None
    status: ReportGenerationStatus = ReportGenerationStatus.RUNNING
    error_message: str = ""

    @property
    def generation_id(self) -> str:
        """获取本次报告生成标识"""
        return self.report_input.generation_id

    @property
    def task_id(self) -> str:
        """获取关联的研究任务标识"""
        return self.report_input.task_id

    def complete(self, report_output: ReportOutput):
        """记录报告输出并标记生成完成：状态置COMPLETED，绑定ReportOutput产物"""
        self.report_output = report_output

        self.status = ReportGenerationStatus.COMPLETED

    def fail(self, message: str):
        """记录错误并标记生成失败：状态置ERROR，写入错误描述信息"""
        self.error_message = message
        self.status = ReportGenerationStatus.ERROR
```

### 2.2 文件：`engines/report_engine/renderer.py`

```python
"""
engines/report_engine/renderer.py
Markdown → HTML 渲染 + HTML 页面模板
职责：提供基础工具函数，完成markdown文本转html，以及html页面外壳模板组装；
仅文本转换，不参与报告业务内容生成。
依赖第三方库：mistune
"""
import html as html_lib

import mistune

# HTML页面内置CSS样式，控制报告网页预览样式
_HTML_CSS = """
body { font-family: 'Segoe UI', system-ui, sans-serif; max-width: 900px; margin: 0 auto; padding: 2em; line-height: 1.8; color: #333; }
h1 { color: #1a1a2e; border-bottom: 3px solid #e94560; padding-bottom: 0.3em; }
h2 { color: #16213e; border-bottom: 1px solid #ddd; padding-bottom: 0.2em; margin-top: 1.5em; }
h3 { color: #0f3460; }
h4 { color: #0f3460; background: #f3f6fa; border-left: 4px solid #e94560; padding: 0.45em 0.75em; margin: 1.4em 0 0.7em; }
table { border-collapse: collapse; width: 100%; margin: 1em 0; }
th, td { border: 1px solid #ddd; padding: 0.6em 1em; text-align: left; }
th { background: #16213e; color: #fff; }
blockquote { border-left: 4px solid #e94560; padding-left: 1em; color: #555; margin-left: 0; }
code { background: #f4f4f4; padding: 0.2em 0.4em; border-radius: 3px; }
pre { background: #1a1a2e; color: #eee; padding: 1em; border-radius: 6px; overflow-x: auto; }
"""
# HTML文档头部固定模板
_HTML_HEAD = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>"""
# HTML中间片段：插入title + css + body开标签
_HTML_MID = """</title>
<style>
""" + _HTML_CSS + """
</style>
</head>
<body>
"""
# HTML文档尾部闭合标签
_HTML_TAIL = """
</body>
</html>"""


def render_markdown(text: str) -> str:
    """Markdown → HTML(mistune 硬依赖)
    将原始markdown文本转换为html片段（不含完整html外壳）
    """
    return mistune.html(text)


def render_html(body_html: str, title: str = "研究报告") -> str:
    """包裹 HTML body 为完整样式页面
    输入已经转换完成的html片段，拼接头部css、title、尾部闭合标签，返回完整可直接浏览器打开的html文档
    """
    return _HTML_HEAD + html_lib.escape(title) + _HTML_MID + body_html + _HTML_TAIL
```

### 2.3 文件：`engines/report_engine/engine.py`

```python
"""
engines/report_engine/engine.py
报告生成引擎：负责驱动 LLM 生成 Markdown 报告、渲染 HTML 并落盘
业务流程：
1. _generate_markdown：组装prompt，调用report角色LLM，由大模型整合insight、media、host_judgements生成最终报告markdown；
2. 调用renderer工具：markdown转html片段，再套完整html页面模板；
3. _save_final_report：将md、html两份产物调用公共save_report落盘磁盘，组装ReportOutput返回。
"""
import json

from langchain_core.prompts import PromptTemplate
from loguru import logger

from engines.common.llm import LLMClient
from engines.common.reports import save_report, get_output_dir
from engines.contracts.section_definitions import SECTION_DEFINITIONS
from engines.prompts.report import (
    FINAL_REPORT_GENERATION_SYSTEM_PROMPT,
    FINAL_REPORT_GENERATION_USER_PROMPT
)
from engines.report_engine.models import ReportInput, ReportOutput
from engines.report_engine.renderer import render_html, render_markdown


class ReportEngine:
    """报告生成引擎：负责驱动 LLM 生成 Markdown 报告、渲染 HTML 并落盘"""

    def __init__(self):
        """初始化报告引擎并绑定LLM客户端
        使用role=report专用的LLMClient实例，用于最终综合报告生成
        """
        # 1. 实例化专门用于报告生成角色的 LLM 客户端
        self._llm_client = LLMClient.from_role("report")

    async def generate_report(
            self,
            report_input: ReportInput
    ) -> ReportOutput:
        """完整综合报告生成的工作流：生成 Markdown、渲染 HTML 并保存文件
        入参：ReportInput，包含query、双agent报告、host全部结构化judgements
        返回：ReportOutput，内存html文本 + 两份磁盘产物路径、文件名
        """
        # 1. 以 Host 研判为结论依据，结合双 Agent 报告生成最终 Markdown
        markdown = await self._generate_markdown(report_input)
        # 2. 将 Markdown 渲染为 HTML 格式文本
        html = render_html(render_markdown(markdown), report_input.query)
        # 3. 将生成的 Markdown 和 HTML 文件保存到本地磁盘并返回元数据
        return self._save_final_report(
            report_input.task_id,
            report_input.generation_id,
            markdown,
            html
        )

    async def _generate_markdown(self, report_input: ReportInput) -> str:
        """根据结构化 Host 研判和双 Agent 报告生成最终 Markdown。
        核心：组装system+user prompt，把章节元数据、host裁决json、insight原始md、media原始md全部送入LLM，由大模型输出整合后的完整报告markdown。
        """
        # 1. 提取固定章节定义，构建最终报告的章节上下文
        section_contexts = [
            {
                "section_key": section.key,
                "title": section.title
            }
            for section in SECTION_DEFINITIONS.values()
        ]
        # 2. 将 Host 章节研判转换为可序列化数据
        host_judgements = [
            judgement.model_dump()
            for judgement in report_input.host_judgements
        ]
        # 3. 将章节上下文和 Host 研判序列化为提示词所需的 JSON
        section_contexts_json = json.dumps(
            section_contexts,
            ensure_ascii=False,
            indent=2
        )
        host_judgements_json = json.dumps(
            host_judgements,
            ensure_ascii=False,
            indent=2
        )
        # 4. 结合研究主题、结构化上下文和双 Agent 原始报告构建用户提示词
        user_prompt_template = PromptTemplate.from_template(
            FINAL_REPORT_GENERATION_USER_PROMPT
        )
        user_prompt = user_prompt_template.format(
            research_topic=report_input.query,
            section_contexts=section_contexts_json,
            host_judgements=host_judgements_json,
            insight_report=report_input.insight_report,
            media_report=report_input.media_report
        )
        # 5. 调用报告角色的 LLM 生成最终 Markdown
        return await self._llm_client.generate_text(
            FINAL_REPORT_GENERATION_SYSTEM_PROMPT,
            user_prompt
        )

    def _save_final_report(
            self,
            task_id: str,
            generation_id: str,
            markdown: str,
            html: str
    ) -> ReportOutput:
        """将生成的 Markdown 和 HTML 综合报告写入本地磁盘
        文件命名：使用generation_id作为文件名，区分每一次报告生成产物；
        存储路径：{task_output_dir}/report/
        """
        # 1. 使用本次研究运行的独立最终报告目录(save_report 内部会建目录)
        report_dir = get_output_dir(task_id, "report")
        # 2. 将 Markdown 和 HTML 报告分别保存到磁盘
        markdown_path = save_report(report_dir, f"{generation_id}.md", markdown)
        html_path = save_report(report_dir, f"{generation_id}.html", html)
        # 3. 记录落盘成功日志并组装返回综合报告元数据
        logger.info(f"报告已落盘: {html_path}")
        return ReportOutput(
            html_content=html,
            report_filepath=str(html_path),
            report_filename=html_path.name,
            markdown_filepath=str(markdown_path),
            markdown_filename=markdown_path.name,
        )
```

### 2.4 文件：`app/schemas/report_schema.py`

```python
"""
app/schemas/report_schema.py
报告模块API接口Pydantic请求/响应Schema
全部HTTP接口入参出参模型，和业务domain模型做解耦。
"""
from pydantic import BaseModel, Field


class GenerateReportRequest(BaseModel):
    """报告生成请求体
    POST /api/report/generate 的请求json体
    """
    task_id: str = Field(..., min_length=1, description="关联的研究任务 ID")


class ReportStatusResponse(BaseModel):
    """报告生成状态响应体
    GET /api/report/status 返回；返回输入产物文件扫描结果
    prepared：仅代表磁盘文件全部存在，**不代表文件内容合法、可生成报告**
    """
    task_id: str
    prepared: bool = False
    found_files: list[str] = Field(default_factory=list)


class GenerateReportResponse(BaseModel):
    """报告生成过程创建响应体
    POST /api/report/generate 返回；返回生成记录id，前端用来轮询结果
    """
    generation_id: str
    task_id: str
```

### 2.5 文件：`app/services/report/input_loader.py`

**文件职责**

报告输入加载器；职责边界：只做磁盘产物扫描、文件存在性检查、文件读取、json 反序列化、组装`ReportInput`输入对象；**不做报告渲染，不做业务生成调度**。

- `get_report_input_status`：快速扫描磁盘，返回输入文件准备状态；给`report_service`做前置快速校验；只判断文件是否存在，不深度解析内容。
- `load_report_input`：深度读取全部三份文件，反序列化`judgements.json`为`List[SectionJudgement]`；关联 research_task 的原始 query；组装完整`ReportInput`，供报告引擎消费。

**输入输出**

1. ```
   get_report_input_status(task_id)
   ```

   - 入参：`task_id` 舆情任务 ID
   - 返回：`ReportInputStatus`；包含 task_id、已发现文件列表、输入文件路径字典；`prepared`属性判断三份文件是否全部存在。

2. ```
   load_report_input(generation_id,task_id,file_paths)
   ```

   - 入参：报告生成记录 ID、task_id、已经确认存在的三份文件路径字典
   - 返回：`ReportInput`完整报告输入内存对象；包含 query、insight 全文、media 全文、host 结构化裁决列表。
   - 会抛出异常：文件读取失败、json 解析失败、judgement 模型校验失败；异常向上抛给上层`report_service`捕获，标记本次 generation 为 ERROR。

```python
"""
app/services/report/input_loader.py
报告输入加载器
职责：
1. get_report_input_status：快速扫描task磁盘输出目录，检查insight/media/host三份必需产物文件是否存在；
   只做文件存在性判断，不解析文件内部内容；用于生成报告前的前置快速校验。
2. load_report_input：深度读取三份磁盘产物；读取md正文、反序列化judgements.json为List[SectionJudgement]；
   关联原始任务query，组装ReportInput输入模型，交给报告引擎做渲染。

注意边界：
- 本模块只负责【读与校验输入】，不参与报告渲染、不参与生成任务调度；
- get_report_input_status ≠ 内容合法性校验；文件存在不代表内容合法；合法性在load_report_input做深度校验；
- 上游输出路径强约定：insight/report.md 、 media/report.md 、 host/judgements.json
"""
import json
from dataclasses import dataclass
from pathlib import Path

from engines.common.reports import get_output_dir
from engines.common.task_manager import research_task_manager
from engines.contracts.judgement import SectionJudgement
from engines.report_engine.models import ReportInput


@dataclass(slots=True)
class ReportInputStatus:
    """
    综合报告输入文件的准备状态
    用于前置快速判断：磁盘上三份必需产物文件是否全部存在。
    注意：prepared=True 仅代表文件全部存在，**不代表文件内容合法、非空、json可解析**。
    """
    task_id: str
    found_files: list[str]
    input_file_paths: dict[str, str]

    @property
    def prepared(self) -> bool:
        """判断综合报告所需输入文件是否【全部磁盘存在】；不校验内容合法性"""
        return len(self.input_file_paths) == 3


class ReportInputLoader:
    """
    报告输入加载器
    两个对外方法：
    1. get_report_input_status：快速扫描磁盘，返回文件就绪状态，用于接口层前置拦截；
    2. load_report_input：深度读取+解析磁盘文件，组装ReportInput；会抛出IO/JSON/Pydantic校验异常。
    """

    def get_report_input_status(self, task_id: str) -> ReportInputStatus:
        """
        检查所有必需角色的报告文件是否已就绪。
        仅做文件存在性扫描，不读取、不解析文件内容。
        :param task_id: 舆情任务ID
        :return: ReportInputStatus，包含已发现文件清单、输入文件路径字典、prepared布尔标记
        """
        found_files = []
        input_file_paths = {}
        # 约定三份报告输入产物的磁盘相对路径
        expected_files = {
            "insight": Path(get_output_dir(task_id, "insight")) / "report.md",
            "media": Path(get_output_dir(task_id, "media")) / "report.md",
            "host": Path(get_output_dir(task_id, "host")) / "judgements.json"
        }
        for role_key, path in expected_files.items():
            if path.exists():
                found_files.append(f"{role_key}: {path.name}")
                input_file_paths[role_key] = str(path)
        return ReportInputStatus(
            task_id=task_id,
            found_files=found_files,
            input_file_paths=input_file_paths
        )

    def load_report_input(
            self,
            generation_id: str,
            task_id: str,
            file_paths: dict[str, str]
    ) -> ReportInput:
        """
        读取双Agent报告与Host研判，封装最终报告输入
        执行动作：
        1. 从task_manager获取原始research_task，拿到任务原始query；
        2. 读取insight/report.md、media/report.md原始markdown全文；
        3. 读取host/judgements.json，json.loads，再用SectionJudgement.model_validate做pydantic反序列化校验；
        4. 组装ReportInput对象返回，供ReportEngine渲染报告。

        :param generation_id: 本次报告生成记录唯一ID
        :param task_id: 舆情任务ID
        :param file_paths: 已经过get_report_input_status确认存在的三份文件路径字典
        :return: ReportInput 报告引擎输入对象
        :raises: 会抛出IOError、json.JSONDecodeError、pydantic.ValidationError；上层需要捕获异常，标记generation状态为ERROR
        """
        research_task = research_task_manager.get_research_task(task_id)
        raw_judgements = json.loads(Path(file_paths["host"]).read_text(encoding="utf-8"))
        return ReportInput(
            generation_id=generation_id,
            task_id=task_id,
            query=research_task.query,
            insight_report=Path(file_paths["insight"]).read_text(encoding="utf-8"),
            media_report=Path(file_paths["media"]).read_text(encoding="utf-8"),
            host_judgements=[SectionJudgement.model_validate(item) for item in raw_judgements]
        )
```

### 2.6 文件：`app/services/report/report_service.py`

**文件职责**

报告业务服务层；是 HTTP 路由与底层报告引擎之间的中间编排层；

1. 内存维护全部报告生成记录字典`_report_generations`；
2. `get_report_status`：代理调用 input_loader，对外暴露输入文件就绪状态；给`/api/report/status`接口调用；
3. `request_report_generation`：报告生成入口；做前置文件就绪校验；做并发保护（同一个 task 禁止同时多个 RUNNING 生成任务）；创建 generation 记录；把报告完整生成逻辑提交给全局任务管理器后台协程；**HTTP 接口立刻返回 generation_id，不阻塞等待渲染完成**；
4. `_run_report_generation`：后台协程内部真正执行完整生成链路；调用 input_loader 深度加载输入 → 调用 ReportEngine 生成报告；成功则`generation.complete()`绑定输出；任何异常捕获，`generation.fail()`记录错误信息；
5. `get_completed_report_output`：根据 generation_id，获取已经成功完成的报告输出对象；做状态校验：不存在、ERROR、RUNNING 全部抛业务异常；给预览接口调用；
6. `get_download_file`：根据 generation_id+file_type，拿到磁盘文件元信息（路径、文件名、mime 类型），给下载接口返回 FileResponse。

**输入输出**

- `request_report_generation(task_id)`：入参 task_id；返回`ReportGeneration`生成记录；提交后台任务；前置不满足抛 RuntimeError。
- `_run_report_generation(generation)`：后台协程；无返回；内部修改 generation 对象状态；全部异常内部捕获，写入 generation.error_message。
- `get_completed_report_output(generation_id)`：入参 generation_id；返回`ReportOutput`；如果记录不存在 / 未完成 / 失败，抛 LookupError/RuntimeError。
- `get_download_file(generation_id,file_type)`：返回下载文件元数据 dict：`file_path`、`file_name`、`media_type`；文件不存在 / 类型非法抛异常。

**风险点**

1. `_report_generations`是内存字典；**进程重启全部报告生成记录全部丢失**；重启后旧的 generation_id 调用接口全部返回记录不存在；
2. 并发保护只在内存字典生效；多进程部署场景下该并发保护失效；多进程需要 Redis 分布式锁；
3. `_run_report_generation`是后台协程；异常已经捕获写入 generation，**不会向外抛出给 HTTP 接口**；调用方必须通过 generation_id 轮询查看状态；
4. 磁盘文件下载只做路径存在性判断；不会校验文件内容完整性；
5. 本服务层不监听 Host 完成事件；当前只能由 API 手动触发报告生成。

```python
"""
app/services/report/report_service.py
综合报告服务：协调输入加载、任务状态跟踪与报告引擎生成报告

职责边界：
1. 维护内存全部报告生成任务记录；做同一个task并发生成的互斥保护；
2. 对外提供接口层可调用的能力：查询输入就绪状态、提交报告生成任务、获取已完成报告输出、获取下载文件元数据；
3. 将完整报告生成逻辑交给research_task_manager后台协程执行，HTTP请求不阻塞；
4. 后台协程内部：调用input_loader深度加载输入 → ReportEngine生成报告；成功/失败都回写generation记录状态；
5. 本层不直接处理HTTP请求；路由层调用本服务的公开方法。

重要限制：
- _report_generations 为内存存储；服务进程重启，全部generation记录丢失；
- 并发互斥保护仅单进程内存生效；多进程部署需要引入分布式锁；
- 当前版本仅支持API手动触发报告生成；Host研判完成自动触发属于扩展点，不在本文件实现。
"""
from pathlib import Path
from typing import Any
from uuid import uuid4

from loguru import logger

from app.services.report.input_loader import ReportInputLoader, ReportInputStatus
from engines.report_engine.engine import ReportEngine
from engines.report_engine.models import (
    ReportGeneration,
    ReportGenerationStatus,
    ReportOutput
)
from engines.common.task_manager import research_task_manager


class ReportService:
    """综合报告服务：协调输入加载、任务状态跟踪与报告引擎生成报告"""

    def __init__(self):
        """初始化最终综合报告服务以及组件"""
        # 内存保存全部报告生成记录；key = generation_id；进程重启全部记录丢失
        self._report_generations: dict[str, ReportGeneration] = {}
        # 报告输入加载器：磁盘文件扫描、读取、反序列化
        self._input_loader = ReportInputLoader()
        # 底层报告渲染引擎：负责ReportInput → ReportOutput（md/html文本）
        self._report_engine = ReportEngine()

    def get_report_status(self, task_id: str) -> ReportInputStatus:
        """
        获取最终报告输入文件的准备状态
        代理调用input_loader快速扫描磁盘三份产物文件是否全部存在；
        注意：返回prepared=True仅代表文件磁盘存在，不代表文件内容合法。
        :param task_id: 舆情任务ID
        :return: ReportInputStatus
        """
        return self._input_loader.get_report_input_status(task_id)

    def request_report_generation(self, task_id: str) -> ReportGeneration:
        """
        创建并异步启动报告生成过程
        业务步骤：
        1. 快速校验输入文件磁盘是否全部就绪；prepared=False直接抛异常，不提交后台任务；
        2. _prepare_report_generation：做task并发互斥；创建generation记录；加载输入文件路径；
        3. 将完整生成逻辑提交给research_task_manager后台协程；HTTP接口立刻返回generation_id，不阻塞。

        :param task_id: 舆情任务ID
        :return: ReportGeneration 报告生成记录实例（此时状态为RUNNING，后台还未执行完毕）
        :raises RuntimeError：输入未就绪 / 当前task已有RUNNING生成任务，禁止重复提交
        """
        # 1. 获取报告状态，快速校验磁盘三份输入文件是否全部存在
        input_status = self._input_loader.get_report_input_status(task_id)
        if not input_status.prepared:
            raise RuntimeError("报告输入尚未就绪")
        generation = self._prepare_report_generation(
            task_id,
            input_status.input_file_paths
        )
        # 2. 丢到后台事件循环中异步执行生成逻辑(纳入统一任务登记)
        research_task_manager.submit_task(self._run_report_generation(generation))
        # 3. 立即返回生成记录供前端轮询
        return generation

    def get_download_file(self, generation_id: str, file_type: str) -> dict[str, Any]:
        """
        获取已生成报告文件的下载路径、文件名和媒体类型
        业务步骤：
        1. 校验generation_id对应报告必须COMPLETED完成，拿到ReportOutput；
        2. 根据file_type选择html/md对应的磁盘路径、文件名、http media_type；
        3. 检查磁盘物理文件真实存在；
        4. 返回字典，交给report_router组装FileResponse下载响应。

        :param generation_id: 报告生成记录ID
        :param file_type: 下载文件类型，枚举："html" / "md"
        :return: dict: file_path、file_name、media_type
        :raises LookupError / ValueError / RuntimeError：记录不存在、类型不支持、报告未完成、磁盘文件丢失
        """
        # 1. 获取已完成的报告输出
        report_output = self.get_completed_report_output(generation_id)
        # 2. 根据文件类型匹配对应的路径和媒体类型
        if file_type == "html":
            file_path = report_output.report_filepath
            file_name = report_output.report_filename
            media_type = "text/html"
        elif file_type == "md":
            file_path = report_output.markdown_filepath
            file_name = report_output.markdown_filename
            media_type = "text/markdown"
        else:
            raise ValueError("不支持的报告文件类型")
        # 3. 确认落盘文件仍然存在
        if not file_path or not Path(file_path).exists():
            raise LookupError("报告文件不存在或已被清理")
        # 4. 返回文件下载所需的元数据
        return {"file_path": file_path, "file_name": file_name, "media_type": media_type}

    def get_completed_report_output(self, generation_id: str) -> ReportOutput:
        """
        获取已完成报告生成过程的输出
        前置校验：
        - generation_id必须存在；
        - generation状态不能是ERROR；
        - generation状态必须是COMPLETED；
        任意条件不满足抛出业务异常。

        :param generation_id:报告生成记录ID
        :return: ReportOutput 报告渲染完成后的输出对象（内存html/md字符串 + 磁盘文件路径）
        """
        generation = self._report_generations.get(generation_id)
        if generation is None:
            raise LookupError("报告生成记录不存在")
        if generation.status == ReportGenerationStatus.ERROR:
            raise RuntimeError(f"报告生成失败: {generation.error_message}")
        if generation.status != ReportGenerationStatus.COMPLETED:
            raise RuntimeError("报告尚未完成")
        return generation.report_output

    def _prepare_report_generation(
            self,
            task_id: str,
            input_file_paths: dict[str, str]
    ) -> ReportGeneration:
        """
        创建报告生成记录，并阻止同一研究任务重复生成
        业务步骤：
        1. 遍历内存全部generation记录：判断该task是否已经存在一条RUNNING状态的生成任务；存在则抛异常，防止并发重复生成；
        2. 生成全局唯一generation_id；
        3. 调用input_loader.load_report_input：深度读取+解析全部输入文件，构造ReportInput；
        4. 实例化ReportGeneration对象，存入内存字典`_report_generations`；
        5. 返回新创建的generation记录（状态RUNNING）。

        :param task_id:舆情任务ID
        :param input_file_paths:已经确认全部存在的三份输入文件路径字典
        :return: ReportGeneration 新建的运行中报告生成记录
        :raises RuntimeError：当前task已有RUNNING报告生成任务，拒绝重复提交
        """
        # 1. 检查是否存在正在运行的生成任务，防止重复提交
        if any(
                generation.task_id == task_id
                and generation.status == ReportGenerationStatus.RUNNING
                for generation in self._report_generations.values()
        ):
            raise RuntimeError("当前研究任务已有报告正在生成")
        # 2. 生成唯一的记录 ID 并加载报告输入数据
        generation_id = f"generation_{uuid4().hex}"
        report_input = self._input_loader.load_report_input(
            generation_id=generation_id,
            task_id=task_id,
            file_paths=input_file_paths
        )
        # 3. 创建报告生成记录并存入_report_generations容器
        generation = ReportGeneration(report_input=report_input)
        self._report_generations[generation.generation_id] = generation
        # 4. 返回创建好的生成记录实例
        return generation

    async def _run_report_generation(self, generation: ReportGeneration):
        """
        在后台异步执行报告生成的完整工作流
        注意：本协程交给research_task_manager托管；**内部全部异常捕获，不会向外抛出**；
        成功：调用generation.complete(report_output)，状态置COMPLETED，绑定ReportOutput；
        失败：捕获全部Exception，写error日志，调用generation.fail(str(e))，状态置ERROR，保存异常信息；

        :param generation: RUNNING状态的报告生成记录实例
        """
        try:
            # 1. 调用综合报告引擎生成最终报告
            report_output = await self._report_engine.generate_report(
                generation.report_input
            )
            # 2. 将生成结果绑定到本次报告生成过程并标记完成
            generation.complete(report_output)
        except Exception as e:
            # 3. 记录日志并更新任务状态为失败
            logger.exception(f"报告生成失败: {str(e)}")
            generation.fail(str(e))
```

修改依赖文件: `app/dependencies.py`

```python
_report_service = ReportService()


def get_report_service() -> ReportService:
    """提供全局报告生成服务单例"""
    return _report_service

ReportServiceDep = Annotated[ReportService, Depends(get_report_service)]
```

### 2.6 文件：`app/api/report_router.py`

**文件职责**

FastAPI 路由层；只做 HTTP 入参解析、调用 ReportService 方法、把 service 层异常转化为 HTTP 响应；**不写业务逻辑，业务全部下沉 ReportService/ReportEngine**。

对外 4 个接口：

1. `GET /status`：查询 task 报告输入产物准备状态；
2. `POST /generate`：提交报告生成后台任务；
3. `GET /result/{generation_id}`：预览已经完成的 HTML 报告，直接返回 html 文本；
4. `GET /download/{generation_id}/{file_type}`：下载磁盘 md/html 报告文件，返回 FileResponse。

**风险点**

1. 路由层没有全局异常捕获；service 抛出的`RuntimeError`、`LookupError`、`ValueError`，**需要在全局异常处理器做统一转换为 HTTP 400/404 响应**；如果项目没有全局异常 handler，异常会直接返回 500；这是集成注意点。
2. `/result`接口直接返回内存 html 字符串；如果报告 HTML 体积巨大，HTTP 响应体过大，会产生性能问题；大文件优先使用 download 接口下载磁盘文件。
3. FileResponse 直接读取磁盘路径；确保报告输出目录在 fastapi 静态文件 / 沙箱安全范围内，防止路径穿越漏洞。

```python
"""
app/api/report_router.py
报告模块FastAPI路由层
职责：
1. HTTP接口入参解析、参数校验；
2. 直接调用ReportService对外公开方法；业务逻辑全部下沉service，路由不实现业务；
3. 将service返回对象转换为pydantic响应模型；下载接口组装FileResponse；

注意：
- service层抛出的RuntimeError / LookupError / ValueError，需要项目全局异常处理器捕获，映射为400/404 HTTP业务错误；
- GET /result/{generation_id}直接返回内存HTML字符串；超大报告优先使用download下载接口，避免HTTP响应体过大。
"""
from fastapi import APIRouter
from fastapi.responses import FileResponse, Response

from app.dependencies import ReportServiceDep
from app.schemas.report_schema import (
    GenerateReportRequest,
    GenerateReportResponse,
    ReportStatusResponse
)

router = APIRouter(prefix="/api/report", tags=["报告路由"])


@router.get("/status", response_model=ReportStatusResponse, description="获取报告状态")
def get_report_status_endpoint(
        service: ReportServiceDep,
        task_id: str
):
    """
    查询报告生成前置输入文件准备状态
    返回prepared布尔标记、已经扫描到的产物文件清单；
    prepared=True仅代表磁盘文件全部存在，不等于文件内容合法、可以生成报告。
    """
    input_status = service.get_report_status(task_id)
    return ReportStatusResponse(
        task_id=input_status.task_id,
        prepared=input_status.prepared,
        found_files=input_status.found_files
    )


@router.post("/generate", response_model=GenerateReportResponse, description="开始生成报告")
async def generate_report_endpoint(payload: GenerateReportRequest, service: ReportServiceDep):
    """
    异步触发生成报告任务
    说明：
    1. 接口不会阻塞等待报告渲染完成；提交后台协程后立刻返回generation_id；
    2. 前端拿到generation_id后，轮询 /result/{generation_id} 接口，判断是否生成完成；
    3. 前置校验：磁盘三份输入文件必须全部存在；同task不能有正在RUNNING的报告任务。
    """
    generation = service.request_report_generation(payload.task_id)
    return GenerateReportResponse(
        generation_id=generation.generation_id,
        task_id=generation.task_id
    )


@router.get("/result/{generation_id}", description="获取报告生成结果")
def get_generate_result_endpoint(generation_id: str, service: ReportServiceDep):
    """
    获取已完成报告 HTML
    直接返回内存中的 HTML 字符串，用于报告网页预览。
    异常场景：generation_id不存在 / 任务ERROR失败 / 任务还RUNNING未完成；service层抛异常，由全局异常处理器转换HTTP响应。
    """
    report_output = service.get_completed_report_output(generation_id)
    # 直接返回内存中的 HTML 字符串，用于报告预览
    return Response(content=report_output.html_content, media_type="text/html")


@router.get("/download/{generation_id}/{file_type}", description="下载HTML/MD格式报告")
def download_report_endpoint(
        generation_id: str,
        file_type: str,
        service: ReportServiceDep
):
    """
    下载 HTML 或 MD 报告文件
    file_type 枚举：html / md；
    返回FileResponse，浏览器触发文件下载；读取磁盘真实报告文件。
    """
    file_info = service.get_download_file(generation_id, file_type)
    # 读取磁盘文件并设置附件响应头，用于文件下载
    return FileResponse(
        file_info["file_path"],
        media_type=file_info["media_type"],
        filename=file_info["file_name"]
    )
```

## 3. SSE 任务实时进度反馈模块:事件发送（生产者侧）

### 3.1 进度事件生产者总览

整体调用链路（从任务调度→Agent 图节点→事件总线）

```
OrchestratorAgent.dispatch_task()  总调度分发insight/media任务
        ↓ 提交后台任务 research_task_manager.submit_task
OrchestratorAgent.execute_research_task()
        ├─ 任务刚启动：调用 _publish_progress → publish_role_progress(ROLE_PROGRESS) status=starting progress_pct=0
        ├─ 调用对应agent_handler(insight_agent_handler / media_agent_handler)，启动Agent LangGraph执行
        │   └── Agent Graph内部各个Node节点（证据召回/证据重排/证据路由/章节准备/章节摘要基类BaseSectionSummaryNode）
        │       └── self.context.report_progress() 节点内部细粒度进度上报
        │           └── 底层回调链路：report_progress → 构造ProgressUpdate → 回调传入orchestrator的 _publish_progress
        │               └── publish_role_progress(RoleProgressEvent) 发布进度事件到事件总线
        ├─ Agent正常全部跑完：publish_role_result(RoleResultEvent) → ROLE_RESULT
        └─ Agent执行发生异常except捕获：publish_role_error(RoleErrorEvent) → ROLE_ERROR

┌────────────────────────────────────────────┐
│  events.py 核心底座：                      │
│ 1. 定义三个pydantic模型：                  │
│    RoleProgressEvent / RoleResultEvent / RoleErrorEvent │
│ 2. 定义EventType枚举；                     │
│ 3. 实现通用subscribe/publish/unsubscribe总线原语；
│ 4. 封装专用发布工具函数 publish_role_progress / publish_role_result / publish_role_error
└────────────────────────────────────────────┘

事件总线内存分发
        ↓
【第二层：注册订阅】lifecycle_service.py启动阶段注册ResearchProgressStream回调
        ↓
【第三层：SSE推送】ResearchProgressStream消费事件，序列化，推送到浏览器前端
```

三类进度事件业务语义

| 事件枚举        | pydantic 模型       | 业务含义                                                     | 典型触发位置                                                 |
| :-------------- | :------------------ | :----------------------------------------------------------- | :----------------------------------------------------------- |
| `ROLE_PROGRESS` | `RoleProgressEvent` | **增量进度更新**：角色启动、某个节点执行完成、百分比变更、状态变更；可以多次重复发布；携带`progress_pct`百分比、status 状态、message 描述 | 1. orchestrator 任务启动 starting；2. Agent Graph 内部每一个 node 执行前后（证据检索、路由、章节生成）；每生成一个章节摘要也会上报进度 |
| `ROLE_RESULT`   | `RoleResultEvent`   | **角色完整执行成功终态**；一个角色（insight/media）全部业务流程完整跑完，只发布**一次**；代表该角色所有章节全部处理完成 | orchestrator.execute_research_task try 块全部执行完毕，没有异常，在 return 之前发布 |
| `ROLE_ERROR`    | `RoleErrorEvent`    | **角色执行失败终态**；角色执行抛出未捕获异常，进入 except 分支；发布一次，携带 error 错误信息 | orchestrator.execute_research_task 外层大 try/except 捕获 Agent 整体异常时发布；注意：当前实现：**只能捕获整个 Agent 顶层异常；Agent Graph 内部 node 局部异常（单章节失败、局部报错向上被 graph 内部吃掉）不会触发 ROLE_ERROR**，这是现有代码风险点 |

> 重要：**当前这套进度事件粒度是【role 角色维度】：insight 整体、media 整体；事件模型顶层字段只有 task_id、role、status/message/progress_pct；没有 section_key 字段！**

模块文件归属（生产者侧）

1. `engines/common/events.py`：**进度事件的定义层 + 发布工具层**；枚举 EventType、三套 pydantic 事件模型、事件总线原语、`publish_role_progress/publish_role_result/publish_role_error`三个封装发布函数；
2. `engines/orchestrator.py`：**任务调度入口层**；OrchestratorAgent，分发任务；实现`_publish_progress`封装；在任务启动、成功、异常三个点位调用发布函数；接收 Agent graph 传回来的`ProgressUpdate`回调；
3. Agent Graph 各个 Node 节点（insight 为例子，media 同理复用基类）
   - `evidence_retrieval_node.py`：证据召回节点，调用`self.context.report_progress()`上报节点进度；
   - `evidence_reranking_node.py`：证据重排节点；
   - `section_evidence_routing_node.py`：证据路由节点；
   - `section_preparation_node.py`：章节准备节点；
   - `section_summary.py`（基类`BaseSectionSummaryNode`）：**章节摘要生成基类**，每生成一个章节 body，调用`self.context.report_progress()`上报进度，同时发布`SECTION_READY`业务事件；
   - `section_summary_node.py`：insight 的具体子类，继承基类，无重写进度逻辑；media 侧同理。

> 关键机制：`self.context.report_progress(status, message, progress_pct)` 不是直接 publish 事件！！
>
> 1. Agent 各个 Node 内部，只调用上下文对象的`report_progress(status,message,pct)`；
> 2. LangGraph 运行时`research_graph_runtime`会把这个调用转化为回调`ProgressUpdate`对象；
> 3. 回调函数是**从 orchestrator.execute_research_task 传入的 lambda：`lambda update: self._publish_progress(task_id, role, update)`**
> 4. 回调回到 orchestrator → 组装`RoleProgressEvent`pydantic 对象 → 调用`publish_role_progress(event)`真正往事件总线发事件。
>
> 好处：Agent 内部各个 node**完全不直接依赖 events.py**；node 只调用 runtime 上下文的 report_progress；发布事件逻辑全部收敛在 orchestrator 调度层；Agent 图业务和事件总线解耦。

### 3.2 源码：events.py 事件模型与发布工具

```python
"""
engines/common/events.py
事件总线定义模块
职责分为两大块：
1. 全部事件枚举EventType；包含【进度类事件】和Host业务类事件；
    进度类（SSE进度反馈使用）：ROLE_PROGRESS / ROLE_ERROR / ROLE_RESULT
    Host业务类（主持人业务，和进度无关）：SECTION_READY / HOST_DISCUSSION_MESSAGE
2. Pydantic事件数据模型：每一类事件对应独立强类型pydantic模型；
    RoleProgressEvent：角色增量进度更新
    RoleResultEvent：角色执行成功终态
    RoleErrorEvent：角色执行异常失败终态
    SectionReadyEvent：章节就绪Host配对业务事件
    HostDiscussionMessageEvent：host讨论消息业务事件
3. 内存事件总线底层原语：subscribe / publish / unsubscribe；回调式内存分发；
4. 上层封装发布工具函数：publish_role_progress / publish_role_result / publish_role_error / publish_section_ready / publish_host_discussion_message
    业务代码优先调用封装工具函数，不要直接调用底层publish，保证模型序列化统一。

重要契约：
- 事件总线为**进程内内存总线**；回调是同步执行；publish的时候，所有注册的callback同步依次执行；
- publish入参优先传pydantic模型，工具内部调用model_dump()转dict，再交给底层publish；
- 总线内部做了try-except保护：单个订阅者callback抛异常，只会打印error日志，**不会打断其他订阅者回调执行，也不会中断发布方业务流程**。

现状约束（现有代码，不修改）
1. RoleProgressEvent模型字段：task_id、role、status、message、progress_pct；
   没有结构化section_key字段；章节信息只能写在message人类可读字符串；
2. 全部事件data投递到回调是dict（model_dump之后），不是原始pydantic对象；订阅方拿到的是字典。
"""
from enum import Enum
from typing import Any, Callable, Literal, Mapping
from loguru import logger
from pydantic import BaseModel

from engines.contracts.agent_roles import role_display_name


class EventType(str, Enum):
    """研究流程中可发布的事件类型
    分类：
    【进度反馈事件 → SSE模块消费】
    ROLE_PROGRESS：角色增量进度更新；多次发生
    ROLE_ERROR：角色执行异常失败；终态，一个角色最多一次
    ROLE_RESULT：角色全部执行成功完成；终态，一个角色最多一次

    【Host主持人业务事件 → HostListener/DiscussionBuffer消费，SSE进度模块不消费】
    SECTION_READY：单章节生成完毕，章节就绪，等待host配对研判
    HOST_DISCUSSION_MESSAGE：host主持人产出一条讨论消息，讨论区展示
    """
    ROLE_PROGRESS = "role_progress"
    ROLE_ERROR = "role_error"
    ROLE_RESULT = "role_result"
    SECTION_READY = "section_ready"
    HOST_DISCUSSION_MESSAGE = "host_discussion_message"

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

# 业务层封装发布工具函数（业务代码统一调用入口） 
# todo 新添加内容 
def publish_role_progress(event: RoleProgressEvent):
    """发布角色研究进度事件【进度模块】
    入参：强类型RoleProgressEvent pydantic对象；内部model_dump转dict，调用底层publish；
    调用方：orchestrator._publish_progress，接收来自Agent graph各个node的ProgressUpdate回调。
    """
    publish(EventType.ROLE_PROGRESS, event.model_dump())

# todo 新添加内容 
def publish_role_result(event: RoleResultEvent):
    """发布角色研究结果成功事件【进度模块】
    角色全部执行完成终态；入参RoleResultEvent pydantic模型。
    """
    publish(EventType.ROLE_RESULT, event.model_dump())

# todo 新添加内容 
def publish_role_error(event: RoleErrorEvent):
    """发布角色研究错误异常事件【进度模块】
    角色顶层执行失败终态；入参RoleErrorEvent pydantic模型。
    """
    publish(EventType.ROLE_ERROR, event.model_dump())
    


class SectionReadyEvent(BaseModel):
    """
    Host业务事件：单章节生成就绪事件（EventType.SECTION_READY）
    注意：**不属于进度反馈事件！是host配对研判业务输入事件；SSE进度模块不订阅此事件**
    触发：BaseSectionSummaryNode每生成完一个章节body，publish_section_ready发布；
    """
    task_id: str
    source: str
    section_key: str
    body: str


class HostDiscussionMessageEvent(BaseModel):
    """
    Host业务事件：主持人讨论消息事件（EventType.HOST_DISCUSSION_MESSAGE）
    注意：**不属于进度反馈！用于讨论区页面展示；SSE进度模块不消费**
    """
    task_id: str
    source: Literal["insight", "media", "host"]
    content: str
    section_key: str


# ------------------- 事件总线底层原语 -------------------
EventCallback = Callable[[EventType, dict[str, Any]], None]
# 总线全局订阅注册表：key=事件类型；value=该事件类型全部回调函数集合
_subscribers: dict[EventType, set[EventCallback]] = {}


def subscribe(event_type: EventType, callback: EventCallback):
    """为指定事件类型注册订阅回调
    调用位置：lifecycle_service启动阶段，ResearchProgressStream注册对ROLE_*三类事件的回调；
    HostListener注册SECTION_READY回调；DiscussionBuffer注册HOST_DISCUSSION_MESSAGE回调。
    """
    _subscribers.setdefault(event_type, set()).add(callback)


def publish(event_type: EventType, data: dict[str, Any]):
    """
    向指定事件类型的所有订阅者发布数据；底层原始发布函数。
    同步执行：publish调用时，全部callback在当前协程内同步依次执行。
    内部保护：遍历回调用list拷贝；每个callback外层try‑except，单个订阅者异常不会打断其他回调，仅打error日志。

    业务层**尽量不要直接调用本底层publish；优先调用上层封装publish_role_xxx工具函数，保证pydantic模型校验**。
    """
    for callback in list(_subscribers.get(event_type, set())):
        try:
            callback(event_type, data)
        except Exception as exc:
            logger.error(f"事件订阅者执行失败：{exc}")


def unsubscribe(callback: EventCallback):
    """从所有事件类型中移除指定订阅回调；应用shutdown生命周期调用，释放回调"""
    for subscribers in _subscribers.values():
        subscribers.discard(callback)



def publish_section_ready(
        state: Mapping[str, Any],
        section: Mapping[str, Any]
):
    """从研究 Agent 图状态构造并发布章节就绪事件【Host业务事件，不属于SSE进度】
    触发点：BaseSectionSummaryNode基类，每生成完一个章节body之后调用；
    """
    role = state["role"]
    agent_name = role_display_name(role)
    event = SectionReadyEvent(
        task_id=state["task_id"],
        source=role,
        section_key=section["section_key"],
        body=section.get("body")
    )
    publish(EventType.SECTION_READY, event.model_dump())
    logger.info(f"【{agent_name}】 发布 [章节{event.section_key}] 事件,内容={event.body[:20]}...")


def publish_host_discussion_message(event: HostDiscussionMessageEvent):
    """发布主持人讨论消息事件【Host业务事件，不属于SSE进度】"""
    publish(EventType.HOST_DISCUSSION_MESSAGE, event.model_dump())
```

### 3.3 源码：orchestrator.py 任务调度层 

> 核心要点：
>
> 1. `orchestrator.py` 定义 lambda；
>
> 2. 把 lambda 作为实参`progress_callback`传给`media_agent_handler` / `insight_agent_handler`；
>
> 3. handler 把这个 lambda 塞进`ResearchRunContext(progress_callback=progress_callback)`上下文对象；
>
> 4. graph 运行时`research_graph_runtime`把 context 注入每一个 Node；
>
> 5. 节点内部调用 `self.context.report_progress(status, message, progress_pct)`；
>
> 6. runtime 内部组装`ProgressUpdate`对象，**调用我们传进去的 lambda 回调，把 ProgressUpdate 实例赋值给形参`update`**；
>
> 7. lambda 内部执行：`self._publish_progress(task_id, role, update)`，发出进度事件。
>
> 关键：**Agent 内部 node 不直接 import events；进度上报只调用 runtime 上下文 report_progress；发布全部收敛在 orchestrator**，实现解耦。

```python
from typing import Callable, Awaitable
from loguru import logger

from engines.common.events import (
    RoleErrorEvent,
    publish_role_error,
    publish_role_result,
    RoleResultEvent,
    publish_role_progress, RoleProgressEvent
)
from engines.common.llm import LLMClient
from engines.common.logger import route_logs_by_role
from engines.common.research_graph_runtime import ProgressCallback, ProgressUpdate
from engines.contracts.agent_rules import ROLE_KEY
from engines.common.research_tasks import research_task_manager
from engines.common.reports import get_output_dir
from engines.media_agent.agent import media_agent_handler
from engines.insight_agent.agent import invoke_insight_agent
# ---------------- AgentHandler 协议定义：所有Agent必须遵守该函数签名 ----------------
AgentHandler = Callable[
    [
        str, str, str, LLMClient, str, ProgressCallback | None,  # progress_callback 进度回调 回调参数可以传"一个返回 Awaitable 的函数"，也可以传 None（不传
    ],
    Awaitable[None]  # 异步函数 没有返回值
]

# 获取输出路径
def run_report_dir(task_id:str,role:ROLE_KEY) -> str:
    """
    为每个角色输出对应的文件夹
    :param task_id:
    :param role:
    :return:
    """
    return f"var/reports/{task_id}/{role}"

class ResearchAgentOrchestrator:

    def __init__(self):
        # 存储每个角色对应的Agent处理函数
        self._agent_handlers:dict[ROLE_KEY,AgentHandler] = {
            "insight": invoke_insight_agent,
            "media": media_agent_handler
        }

    def dispatch_tasks(self,task_id:str,query:str)->None:
        """
        分发任务给对应的Agent处理
        :param task_id:
        :param query:
        :return:
        """
        print(f"2 [agent_orchestrator.py] 分发任务,{task_id},{query}")
        for role in self._agent_handlers:
            # 获取的外层包装的协程函数 -> 内部调用 -> 多智能体函数
            coro = self._execute_research_task(task_id, role, query)
            research_task_manager.submit_task(coro)


    async def _execute_research_task(self,task_id:str,role:ROLE_KEY,query:str):
        """
            这一层 _execute_research_task 的职责，就是干这 5 件事
	        日志上下文 with router_log_by_role(role)：每个 agent 协程运行时，绑定角色日志；
	        构造 LLMClient.from_role(role)：按角色拿到模型客户端；
	        生成 output_dir 输出路径；
	        try‑except 全局捕获单个 agent 的异常：一个 agent 崩掉，不能把整个 asyncio 事件循环搞炸，打日志；
        :param task_id:
        :param role:
        :param query:
        :return:
        """
        with route_logs_by_role(role):

            # todo: 新添加内容
            # ---------- 任务刚启动，发送第一条进度事件 starting 0% ----------
            self._publish_progress(
                task_id,
                role,
                ProgressUpdate(status="starting", message="开始执行研究", progress_pct=0)
            )
            try:
                llm_client = LLMClient.from_role(role)
                output_dir = run_report_dir(task_id,role)
                # 调用对应的Agent处理函数
                print(f"3 [agent_orchestrator.py] 触发任务包装层,进行任务包装! ,{task_id},{query},{role},{output_dir}")
                await self._agent_handlers[role](task_id,
                                                 query,
                                                 role,
                                                 llm_client,
                                                 output_dir,
                                                 # todo: 新添加内容
                                                 # 拆分语法：lambda update: self._publish_progress(task_id, role, update)
                                                 #    lambda：python 匿名函数关键字；
                                                 #    update：是这个匿名函数的【形参变量名】！！
                                                 #    名字叫update，完全是自定义起名，你改成xxx、pu都可以，只是变量名；
                                                 #    但是！调用这个 lambda 的时候，会把一个ProgressUpdate对象赋值给这个形参update。
                                                 #    :冒号后面：是这个 lambda 函数的函数体；
                                                 #    python
                                                 #    self._publish_progress(task_id, role, update)
                                                 #    调用静态方法_publish_progress，传 3 个实参：
                                                 #    task_id：来自外层 orchestrator 当前局部变量（闭包捕获）
                                                 #    role：来自外层 orchestrator 当前局部变量（闭包捕获）
                                                 #    update：就是 lambda 收到的那个入参，也就是 runtime 传过来的 ProgressUpdate 对象
                                                 lambda update: self._publish_progress(task_id, role, update)
                                                 )
            except Exception as e:
                logger.error(f"{role} 研究智能体执行期间出现了异常: {e}")
                # todo 新添加内容
                # 顶层捕获角色任务异常：发布ROLE_ERROR终态事件
                publish_role_error(
                    RoleErrorEvent(task_id=task_id, role=role, error=str(exec))
                )
                return
            # todo 新添加内容
            publish_role_result(RoleResultEvent(task_id=task_id, role=role))

    # todo: 新添加内容
    @staticmethod
    def _publish_progress(
            task_id: str, role: ROLE_KEY, update: ProgressUpdate
    ) -> None:
        """发布指定研究角色的进度事件。
        【ROLE_PROGRESS事件唯一收敛出口】
        所有Agent Graph内部各个node上报的进度，全部回调到这里；
        入参：ProgressUpdate（来自research_graph_runtime运行时封装）
        动作：组装强类型RoleProgressEvent pydantic对象 → 调用publish_role_progress，投递事件总线。

        注意：ProgressUpdate里面只有status/message/progress_pct；**不存在section_key**；
        如果需要携带结构化章节，需要扩展ProgressUpdate结构，再同步扩展RoleProgressEvent模型；当前版本不做。
        """
        publish_role_progress(
            RoleProgressEvent(
                task_id=task_id,
                role=role,
                status=update.status,
                message=update.message,
                progress_pct=update.progress_pct
            )
        )
```

### 3.4 Agent内部各个 Node：进度上报埋点位置

只调用`self.context.report_progress`，**不直接 publish 事件**

> 非常关键的设计：**Agent 内部任何 node，都不直接 import events、不直接 publish_role_progress！！**
>
> node 只调用 runtime 上下文提供的接口：`self.context.report_progress(status:str, message:str, progress_pct:int)`
>
> 底层链路：
>
> ```
> node代码 self.context.report_progress(a,b,c)
> ```
>
> → `research_graph_runtime`运行时捕获，组装成`ProgressUpdate`数据对象
>
> → 调用外部传入的回调 lambda（来自 orchestrator.execute_research_task）
>
> → 回调进入`OrchestratorAgent._publish_progress()`
>
> → 构造`RoleProgressEvent` → `publish_role_progress()` → 事件总线
>
> 好处：Agent 业务图完全解耦事件总线；未来进度上报逻辑要改，**全部只改 orchestrator 一处，不需要逐个修改每一个 node**；也可以关闭进度事件，Agent 图照常跑。

#### 节点 1：engines/insight_agent/nodes/evidence_retrieval_node.py

```python
async def __call__(self, state: InsightState) -> dict[str, Any]:
    """执行私域召回并返回尚未合并的原始命中记录。"""
    role = state['role']
    role_info = ROLE_INFOS[role]
    logger.info(f"{role_info.agent_name} 开始执行私域信息检索")
    # 调用双通道检索服务
    self.context.report_progress("searching", f"{role_info.agent_name} 开始执行私域信息搜索", 10)
    evidence_records = await InsightRetrievalService().retrieve_evidence(state["query"])
    self.context.report_progress("searching", f"{role_info.agent_name} 执行私域信息搜索完成", 20)
    logger.info(f"{role_info.agent_name} 私域信息检索完成，原始召回数量:{len(evidence_records)}")
    return {"retrieved_records": evidence_records}
```

#### 节点 2：engines/insight_agent/nodes/section_preparation_node.py

```python
async def __call__(
    self,
    state: InsightState,
) -> dict[str, Any]:
    """生成固定章节状态及供摘要节点消费的章节证据列表。"""
    role = state['role']
    role_info = ROLE_INFOS[role]
    logger.info(f"{role_info.agent_name} 开始初始化固定章节并为各章节选择、排序和截取证据。")
    self.context.report_progress("planning", f"{role_info.agent_name} 开始固定章节与证据准备", 30)
    # 从Graph状态取出上游输出
    records_by_id: Mapping[str, EvidenceRecord] = state["records_by_id"]
    section_record_ids: Mapping[str, list[str]] = state["section_record_ids"]
    rerank_scores: Mapping[str, float] = state["rerank_scores"]

    sections: list[SectionState] = []
    section_evidence_records: list[list[EvidenceRecord]] = []

    # 遍历全局定义全部章节；循环顺序 = 报告最终输出章节顺序
    for definition in SECTION_DEFINITIONS.values():
        # 组装章节基础元数据 key + 中文标题
        sections.append(
            {
                "section_key": definition.key,
                "title": definition.title,
            }
        )
        # 获取章节证据对象，按分数降序，最多取20条
        chapter_records:list[EvidenceRecord] = _select_section_records(
            definition.key,
            records_by_id,
            section_record_ids,
            rerank_scores,
        )[:20] # 最多保留20条
        section_evidence_records.append(chapter_records)
        logger.info(
            f"{role_info.agent_name} 初始化章节完成，总章节数:{len(sections)}，"
            f"各章节证据数量：{[len(x) for x in section_evidence_records]}"
        )
        self.context.report_progress("planning", f"{role_info.agent_name} 固定章节与证据准备完成", 40)
        return {
            "sections": sections,
            "section_evidence_records": section_evidence_records,
        }
```

#### 节点 3：engines/media_agent/nodes/search_planning_node.py

```python
class SearchPlanningNode(ResearchNode):
    """为固定 Media 章节生成搜索工具与关键词。"""

    async def __call__(self, state: MediaAgentState) -> dict[str, Any]:
        """
        langgraph的节点实现函数
        :param state:
        :return:
        """
        # 打印日志
        role = state['role']
        role_info = ROLE_INFOS[role]
        research_topic = state['query']
        logger.info(f"开始生成搜索计划，角色：{role_info.agent_name}, 研究主题：{research_topic}")
        self.context.report_progress("planning", f"{role_info.agent_name} 开始规划公域搜索策略", 10)
        # 调用模型进行结构化输出
        plan_output:MediaSearchPlanOutput = await self._generate_search_plan(research_topic)
        logger.info(f"角色：{role_info.agent_name},研究主题：{research_topic},生成的搜索计划：{plan_output}")
        # 把章节信息和对应的搜索工具/关键词结合
        sections:list[MediaSectionState] = [
            {
                "section_key": section_def.key,
                "title": section_def.title,
                "search_tool": plan_item.search_tool,
                "search_keywords": [kw.strip() for kw in plan_item.search_keywords]
            } for section_def,plan_item in zip(SECTION_DEFINITIONS.values(),plan_output.sections)
        ]
        logger.info(f"【{role_info.agent_name}】搜索规划完成，共生成{len(sections)}个章节搜索策略配置")
        # LangGraph规范：只返回发生变更的字段
        self.context.report_progress("planning", f"{role_info.agent_name} 公域搜索策略规划完成", 20)
        return {"sections": sections}
```

#### 节点 4：engines/media_agent/nodes/section_search_node.py

```python
class SearchNode(ResearchNode):
    """遍历章节组合关键词检索并聚合去重证据。"""

    def __init__(self, context: ResearchRunContext) -> None:
        super().__init__(context)
        self._retrieval_service = MediaRetrievalService()

    async def __call__(self, state: MediaAgentState) -> dict[str, Any]:
        """遍历章节执行检索并去重产出证据池。"""
        role = state["role"]
        role_info = ROLE_INFOS[role]
        logger.info(f"【{role_info.agent_name}】网页检索执行节点开始执行")
        self.context.report_progress("searching", f"{role_info.agent_name} 开始执行公域信息搜索", 30)

        research_topic: str = state["query"]
        sections: list[MediaSectionState] = state["sections"]

        # 输出两个核心数组，下标必须与sections严格对齐，长度=5
        section_evidence_records: list[list[EvidenceRecord]] = []
        section_queries: list[str] = []

        for section in sections:
            tool = section["search_tool"]
            keywords = section["search_keywords"]
            # 拼接完整检索query：原始研究主题 + 每一条补充关键词
            full_query_list = [f"{research_topic} {kw}".strip() for kw in keywords]
            # =========同一个章节内部：多条查询并发执行 =========
            query_tasks = [
                self._retrieval_service.retrieve_evidence(
                tool_name=tool, query=full_q)
                for full_q in full_query_list
            ]
            per_query_evidence_list:list[list[EvidenceRecord]] = await asyncio.gather(*query_tasks)

            # 执行核心业务算法：章内平衡合并、排序、章内去重
            # 把同一个查询问题 + 不同关键词的内容进行合并!
            chapter_final_evidences:list[EvidenceRecord] = _merge_query_results(per_query_evidence_list)

            # 后续章节查询提示词!
            chapter_query_log:str = "\n".join(f"[{tool}] {full_q}" for full_q in full_query_list)
            section_evidence_records.append(chapter_final_evidences)
            section_queries.append(chapter_query_log)
        logger.info(f"【{role_info.agent_name}】网页检索执行节点结束执行")
        self.context.report_progress("searching", f"{role_info.agent_name} 执行公域信息搜索完成", 40)
        return {
            "section_evidence_records": section_evidence_records,
            "section_queries": section_queries,
        }
```

#### 节点 5：engines/common/section_summary.py

```python
class BaseSectionSummaryNode(ResearchNode):
    """章节摘要节点基类:游标推进、证据组装、LLM 生成摘要与事件发布。"""
    # 子类可以重写这几个类变量
    system_prompt: str = ""
    user_prompt_template: str = SECTION_SUMMARY_USER_PROMPT
    max_rendered_evidence: int = 10   # 每个章节最多喂给LLM多少条证据，防止上下文溢出
    fallback_body: str = ""           # 章节无证据时候填充的默认正文

    async def __call__(self, state: dict[str, Any]) -> dict[str, Any]:
        """按游标取证据包生成章节正文并发布就绪事件。"""
        role = state['role']
        role_info = ROLE_INFOS[role]
        logger.info(f"{role_info.agent_name} 开始按游标取章节证据包生成章节正文。")
        self.context.report_progress("summary", f"{role_info.agent_name} 开始生成章节摘要", 50)
        cursor = state.get("cursor", 0)   # 取出当前游标，默认0
        sections = list(state.get("sections", [])) # copy一份列表，不修改原始state对象
        # 终止条件：游标超过/等于章节总数，循环结束，直接返回sections
        if cursor >= len(sections):
            return {"sections": sections}

        section = sections[cursor]   # 拿到当前需要处理的章节dict

        # 取出当前章节对应的证据列表 section_evidence_records[cursor]
        section_records = self._section_records(state, cursor)
        if not section_records:
            # 当前章节没有证据，跳过LLM调用，直接填充fallback_body
            logger.info(f"【章节 {section.get('section_key')}】证据上下文为空,跳过生成。")
            section["body"] = self.fallback_body
        else:
            # 把证据列表组装成LLM可用的文本上下文对象 EvidenceContext
            evidence_context = build_evidence_context(
                retrieval_text=self._retrieval_text(state,cursor),
                records=section_records,
                max_rendered=self.max_rendered_evidence,
            )
            # 调用LLM生成章节正文body
            section["body"] = await self._generate_section_body(
                state,
                section,
                evidence_context,
            )
        # 把修改完body的章节写回数组对应下标
        sections[cursor] = section

        # TODO 发布摘要生成事件给HostAgent，做章节研判（事件总线预留点）
        publish_section_ready(state, section)

        logger.info(f"{role_info.agent_name} 按游标取章节证据包生成章节正文完成。")
        # 返回：更新后的sections，游标+1，下一轮处理下一章
        self.context.report_progress("summary", f"{role_info.agent_name} 生成章节摘要完成", 60)
        return {"sections": sections, "cursor": cursor + 1}
```

#### 节点 6：engines/common/agent_report_generation_node.py

```python
class AgentReportGenerationNode(ResearchNode):
    """将 Agent 的章节正文整合为独立研究报告。"""

    async def __call__(self, state: ResearchGraphState[Any]) -> dict[str, Any]:
        """
        LangGraph节点入口
        :param state: 研究图状态，包含role、query、sections
        :return: 增量state字典，写入final_report
        """
        # 获取当前执行角色，角色信息仅用于日志输出，不送入大模型
        role = state['role']
        role_info = ROLE_INFOS[role]
        logger.info(f"{role_info.agent_name} 开始将章节正文整合为独立研究报告")
        self.context.report_progress("generating", f"{role_info.agent_name} 开始生成独立报告", 70)
        # 读取业务输入：研究话题、已经全部生成完成的章节列表
        query = state["query"]
        sections = state["sections"]
        logger.info(f"开始生成独立报告,舆论话题: {query},待整合章节数: {len(sections)}")

        # 只提取title、body，丢弃section_key、原始证据、分数，减少token消耗
        # ensure_ascii=False：中文不转义为\uXXXX
        report_context = json.dumps(
            [{"title": section["title"], "body": section["body"]} for section in sections],
            ensure_ascii=False,
        )

        # 调用内部方法，使用LLM整合完整报告
        report = await self._generate_report(report_context, query)
        logger.info(f"{role_info.agent_name} 章节正文整合为独立研究报告完成")
        self.context.report_progress("generating", f"{role_info.agent_name} 独立报告生成完成", 80)
        # LangGraph约定：只返回需要更新的字段，框架自动合并到state
        return {"final_report": report}
```

#### 节点 7: engines/common/report_persistence_node.py

```python
class ReportPersistenceNode(ResearchNode):
    """将 Agent 独立报告落盘并注册到研究运行。"""

    async def __call__(self, state: ResearchGraphState[Any]) -> dict[str, Any]:
        """
        LangGraph节点入口，报告持久化落盘
        :param state: 研究图状态，需要包含role、query、final_report
        :return: 空字典，本节点不更新graph状态，只做文件IO副作用
        """
        # 获取角色信息，仅用于日志打印，不参与文件逻辑
        role = state['role']
        role_info = ROLE_INFOS[role]
        logger.info(f"{role_info.agent_name} 开始进行独立报告落盘")
        self.context.report_progress("completed", f"{role_info.agent_name} 开始保存独立报告", 90)
        # 读取上游节点生成完毕的完整markdown报告文本
        final_report = state["final_report"]

        # 调用公共保存工具：输出目录来自运行上下文，文件名使用query，传入报告文本
        md_path = save_report(
            self.context.output_dir,
            f"{state['query']}_report.md",
            final_report,
        )

        logger.info(f"{role_info.agent_name} 独立报告落盘完成：{md_path}")
        # 节点约定：无状态变更，返回空字典
        self.context.report_progress("completed", f"{role_info.agent_name} 独立报告保存完成", 100)
        return {}
```

## 4 事件订阅绑定层解析 (接收侧)

位置:`lifecycle_service.py` + `research_progress_stream.py`

### 文件 1：`app/services/sse/research_progress_stream.py`

```python
"""研究进度 SSE 事件流
模块归属：SSE进度反馈模块 · 消费转发核心
整体职责：
1. 【事件总线绑定入口】register_progress_update()：调用全局subscribe，把自身的_broadcast_progress_update回调函数注册绑定到事件总线的ROLE_PROGRESS / ROLE_RESULT / ROLE_ERROR三类事件；
    这里就是**生产者与消费者的绑定点**！不是赋值，是调用subscribe函数，把回调函数引用注册进总线内部注册表；
2. stop_progress_update()：执行解绑unsubscribe；清空所有浏览器客户端队列池；应用shutdown生命周期调用；
3. _broadcast_progress_update(event_type, data)：【事件总线回调函数】；
    当事件总线收到三类进度事件，会同步调用这个方法；做payload序列化，广播写入全部在线浏览器的asyncio队列；
4. stream_research_progress(request)：【浏览器HTTP SSE长连接生成器】；
    浏览器GET /api/events/stream进入本生成器；为每一个浏览器连接新建专属asyncio.Queue；加入_subscribers池；
    循环阻塞等待队列数据，yield给sse‑starlette库组装SSE协议报文；客户端断开finally清理队列，防止内存泄漏。

监听绑定的事件总线事件集合：
- EventType.ROLE_PROGRESS：角色增量进度更新
- EventType.ROLE_RESULT：角色执行成功终态
- EventType.ROLE_ERROR：角色执行异常失败终态
"""
import asyncio
import json
from loguru import logger

from engines.common.events import EventType, subscribe, unsubscribe


class ResearchProgressStream:
    """订阅角色进度、结果和错误事件，并推送给在线 SSE 客户端"""

    # 需要转发给前端的事件总线事件集合
    FORWARDED_EVENT_TYPES = (
        EventType.ROLE_PROGRESS,
        EventType.ROLE_RESULT,
        EventType.ROLE_ERROR
    )

    def __init__(self):
        """初始化 SSE 客户端订阅队列池
        self._subscribers：存储**每一条浏览器SSE长连接**专属asyncio.Queue实例；
        注意：这个list存放的是浏览器会话队列，**不是事件总线的回调绑定！！**
        __init__构造函数里面**不会做事件总线subscribe绑定**；绑定动作需要显式调用 register_progress_update()；
        如果只new实例，不调用register_progress_update，就算有浏览器连上SSE，也永远收不到任何进度事件！！
        """
        self._subscribers: list[asyncio.Queue] = []

    def register_progress_update(self):
        """向全局事件总线注册研究进度事件监听【事件总线绑定动作在这里！】
        调用时机：AppLifecycleManager.register() 应用启动阶段，**必须在Agent/Host业务任务开始之前调用！**

        内部逻辑：
        遍历三类目标事件EventType；调用全局subscribe(event_type, callback)；
        把本实例的回调方法 self._broadcast_progress_update，**注册绑定到事件总线的全局注册表 _subscribers字典**（注意：这里是events.py模块的全局_subscribers，和本类实例self._subscribers是完全两个变量！名字一样，所属作用域不一样，极易混淆！！）

        绑定完成效果：
        后续事件总线每当收到 ROLE_PROGRESS / ROLE_RESULT / ROLE_ERROR，就会同步调用 self._broadcast_progress_update(event_type, data)。

        时序强约束：
        >> 必须**先执行本函数完成总线回调绑定，再启动HostListener、再提交Agent后台任务**；
        >> 如果顺序颠倒：Agent任务先跑，第一批发出来的进度事件，此时回调还没有注册；事件总线没有匹配的订阅者，事件直接丢弃，前端丢失任务起始阶段的进度消息。
        """
        # 1. 遍历关注的事件类型，将转发方法绑定到事件中心
        for event_type in self.FORWARDED_EVENT_TYPES:
            subscribe(event_type, self._broadcast_progress_update)

    def stop_progress_update(self):
        """注销事件监听并清空 SSE 客户端订阅队列【解绑动作】
        调用时机：AppLifecycleManager.shutdown()应用关闭阶段；
        做两件独立事情：
        1. unsubscribe(self._broadcast_progress_update)：从**事件总线全局注册表**解绑回调；之后事件总线收到进度事件，不再调用_broadcast_progress_update；
        2. self._subscribers.clear()：清空**本实例的浏览器会话队列池**；所有现存SSE长连接会因为队列清空逐步断开，释放内存。

        两件事不要搞混：
        - 解绑总线回调：解决“不再接收新的业务事件”；
        - 清空浏览器队列：解决“释放已经建立的http长连接资源”；
        """
        # 1. 从事件中心注销当前转发函数
        unsubscribe(self._broadcast_progress_update)
        # 2. 清空所有客户端队列以释放连接
        self._subscribers.clear()

    def _broadcast_progress_update(
        self,
        event_type: EventType,
        data: dict
    ):
        """将事件总线中的研究进度事件转发给当前在线客户端。
        【事件总线回调入口函数】；当总线收到FORWARDED_EVENT_TYPES内事件，自动同步执行本函数。
        入参：
            event_type：事件枚举 ROLE_PROGRESS / ROLE_RESULT / ROLE_ERROR
            data：pydantic模型model_dump()之后的原始字典载荷（来自events.py publish）

        业务动作：
        1. 组装SSE外层payload：{"event":event_type, "data":原始业务dict}，序列化为json字符串；
        2. 遍历当前所有浏览器会话队列池 self._subscribers；list拷贝副本，防止遍历过程队列增删引发迭代异常；
        3. put_nowait(payload)：把同一份消息拷贝写入**每一条在线浏览器专属队列**；实现多浏览器同时收到同一条进度。

        现存风险：
        1. **没有task_id过滤！！不管是哪个task产生的事件，全部推送给全部在线浏览器连接；前端JS必须自己解析payload.data.task_id过滤不属于当前页面的消息；后端不做隔离。**
        2. put_nowait无try‑except捕获QueueFull；任意一个客户端队列满，直接抛出异常；本回调是事件总线同步回调，一旦异常，总线内部try‑except只会打error日志，**本回调后续循环会中断，剩下的客户端收不到这条消息；更严重，后续到来的全部进度事件，本回调不会再执行！**
        3. 同步执行，本函数内禁止耗时IO；会阻塞发布事件的Agent业务协程。
        """
        # 1. 将原生事件字典序列化为 JSON 字符串
        payload = json.dumps({"event": event_type, "data": data}, ensure_ascii=False)
        # 2. 将事件推送到所有活跃客户端的专属队列
        for queue in list(self._subscribers):
            queue.put_nowait(payload)

    async def stream_research_progress(self, request):
        """管理 SSE 客户端连接并持续推送研究进度事件
        【浏览器HTTP长连接生成器；每一个浏览器页面访问GET /api/events/stream，就会进入这个生成器一次】
        :param request: starlette原始Request对象；用于检测浏览器客户端是否已经断开网络/关闭页面。
        :return: async生成器，产出SSE协议字典，交给sse‑starlette的EventSourceResponse封装成标准SSE字节流返回浏览器。

        单条浏览器连接完整生命周期：
        1. 浏览器发起GET /api/events/stream请求 → FastAPI路由调用本生成器；
        2. 为**当前这一个浏览器连接**新建一条独立asyncio.Queue；append加入self._subscribers浏览器会话队列池；
        3. 第一条yield：立刻向浏览器推送 connected 连接建立成功消息；
        4. while True循环：
            a. 检测request.is_disconnected()浏览器是否关闭；断开直接跳出循环，进入finally；
            b. await queue.get()阻塞等待**属于本浏览器自己队列**的新payload；
            c. yield payload字典，交给sse‑starlette输出SSE报文给浏览器；
        5. finally块：无论正常跳出、网络异常、页面关闭，都会执行；把当前这条连接的queue从self._subscribers移除，防止内存泄漏。

        重要：
        >> 本生成器**只管浏览器连接的队列；完全不做事件总线subscribe绑定！**
        >> 就算一百个浏览器连上这个SSE接口，如果之前没有调用register_progress_update()绑定事件总线回调；所有浏览器队列永远是空，浏览器只会收到connected，之后再也收不到任何业务进度消息！
        >> 【这就是很多人踩坑点：只开了SSE路由，忘记生命周期调用register_progress_update绑定总线回调，SSE“能连上但是没有任何数据”】
        """
        # 1. 为当前连接创建专属异步队列
        queue: asyncio.Queue = asyncio.Queue()
        self._subscribers.append(queue)
        logger.debug("SSE 客户端连接")
        try:
            # 2. 首先向客户端推送连接成功消息
            yield {"event": "connected", "data": json.dumps({"status": "connected"})}
            # 3. 等待并消费当前连接队列中的实时事件
            while True:
                if await request.is_disconnected():
                    break
                payload = await queue.get()
                yield {"data": payload}
        finally:
            # 4. 客户端断开时移除对应队列
            if queue in self._subscribers:
                self._subscribers.remove(queue)
            logger.debug("SSE 客户端关闭")
```

### 文件 2：`app/services/lifecycle_service.py`

```python
"""
app/services/lifecycle_service.py
应用生命周期管理器:统一启动与关闭后台服务组件及引擎共享资源

职责：
1. 编排全部后台组件**启动注册顺序**；这是SSE事件总线绑定真正被调用的入口；
2. 编排shutdown关闭顺序，反向执行注册；依次解绑回调、释放连接、取消全部后台任务。


依赖注入说明：
__init__不内部new对象；HostService、ResearchProgressStream实例由外部main.py(lifespan)实例化之后传入；
目的：单元测试的时候，可以传入mock实例，不需要真实启动整套服务。
"""
from app.services.host.host_service import HostService
from app.services.sse.research_progress_stream import ResearchProgressStream
from engines.common.task_manager import research_task_manager


class AppLifecycleManager:
    """应用生命周期管理器:统一启动与关闭后台服务组件及引擎共享资源"""
    def __init__(self,
                 host_service: HostService,
                 research_progress_stream: ResearchProgressStream):
        """初始化生命周期管理器并注入依赖组件
        :param host_service: host主持人服务实例
        :param research_progress_stream: SSE进度流服务实例；main.py lifespan中实例化之后传入；
        """
        self.host_service = host_service
        self.research_progress_stream = research_progress_stream

    def register(self):
        """统一注册并启动所有关联的后台服务组件【SSE事件总线绑定的真正调用入口！】
        顺序不可修改：
        1.优先调用research_progress_stream.register_progress_update()完成事件总线回调绑定；
        2.之后才启动Host讨论buffer、HostListener；之后业务Agent任务提交。
        """
        # 1. 启动前端实时广播服务：内部调用subscribe，完成事件总线回调绑定
        self.research_progress_stream.register_progress_update()
        # 2. 启动研判讨论缓冲服务：订阅HOST_DISCUSSION_MESSAGE事件
        self.host_service.register_discussion_buffer()
        # 3. 启动 Host 章节研判监听器：开始消费SECTION_READY事件，Host业务正式开始
        self.host_service.register_host_listener()

    async def shutdown(self):
        """统一注销并停止所有关联的后台服务组件,释放持有的资源
        关闭顺序：和register启动顺序反向；先关闭广播输出，再关闭业务消费，最后取消全部后台任务。
        """
        # 1. 停止广播服务，断开事件订阅：unsubscribe解绑总线回调；清空全部浏览器SSE队列
        self.research_progress_stream.stop_progress_update()
        # 2. 停止讨论缓冲服务，释放监听
        self.host_service.stop_discussion_buffer()
        # 3. 停止 Host 章节监听 worker，不再消费SECTION_READY事件
        self.host_service.stop_host_listener()
        # 4. 取消仍在执行的研究/报告后台任务
        await research_task_manager.cancel_all_tasks()
```

## 5. SSE 返回数据链路

> 前面链路回顾：
>
> 1. 生产者：Orchestrator → node.report_progress → lambda 闭包 → `_publish_progress` → `publish_role_progress` 发布事件总线
> 2. 绑定订阅：`lifecycle_service`启动时调用`research_progress_stream.register_progress_update()`，把`_broadcast_progress_update`回调注册到事件总线
> 3. 事件消费转发：事件触发回调 → 组装 payload 写入每一个浏览器连接专属`asyncio.Queue`
> 4. **本环节：`research_progress.py`路由 + `dependencies.py`全局单例，浏览器 HTTP 请求接入，消费 Queue，输出标准 SSE 字节流给前端**

> 本次涉及两份文件：
>
> 1. `app/api/research_progress.py`：**SSE HTTP 路由入口**，对外暴露`GET /api/events/stream`接口；
> 2. `app/dependencies.py`：**全局单例依赖注入**，提供`ResearchProgressStream`、`LifecycleManager`等全局实例；**这里是整个系统所有组件实例唯一初始化位置**，非常关键。

### 5.1 文件 1：`app/dependencies.py` 

```python
_research_progress_stream = ResearchProgressStream()


def get_research_progress_stream() -> ResearchProgressStream:
    """提供全局研究进度 SSE 事件流单例"""
    return _research_progress_stream
```

### 5.2 文件 2：`app/router/sse/research_progress.py` 

SSE HTTP 路由入口

> 1. 对外暴露 HTTP 接口：`GET /api/events/stream`；浏览器`EventSource`访问该 url 建立长连接；
> 2. 调用`get_research_progress_stream()`，拿到**全局唯一的 SSE 流单例**；
> 3. 调用单例的`stream_research_progress(request)`，获取异步生成器；
> 4. 将生成器交给第三方库`sse‑starlette`的`EventSourceResponse`；库内部负责把 python 生成器产出的 dict，转换成**标准 SSE 协议的 HTTP 字节流**返回浏览器；

| 项目     | 内容                                                         |
| :------- | :----------------------------------------------------------- |
| 请求方式 | `GET`（EventSource 浏览器原生只支持 GET，不能 POST）         |
| 接口路径 | `GET /api/events/stream`                                     |
| 鉴权     | EventSource 不能在请求头放 token；鉴权需要放在 url query 参数或者 cookie； |
| 返回类型 | `text/event‑stream`（SSE 标准 MIME，由 EventSourceResponse 自动设置） |

数据结构: 

```json
data: {"event":"role_progress","data":{"task_id":"task_001","role":"insight","status":"starting","message":"开始执行研究","progress_pct":0}}

data: {"event":"role_progress","data":{"task_id":"task_001","role":"insight","status":"searching","message":"私域信息搜索完成","progress_pct":20}}

data: {"event":"role_result","data":{"task_id":"task_001","role":"insight"}}
```

源码

```python
"""
app/api/research_progress.py
SSE 实时事件流路由

职责：
1. 对外暴露GET /api/events/stream SSE长连接HTTP入口；浏览器EventSource访问此接口建立长连接；
2. 从dependencies全局单例获取ResearchProgressStream实例；
3. 调用实例的stream_research_progress(request)得到异步生成器；
4. 将生成器交给 sse‑starlette 库 EventSourceResponse，由库完成SSE协议封装，返回给浏览器。
"""
from fastapi import APIRouter, Request
from sse_starlette.sse import EventSourceResponse

from app.dependencies import get_research_progress_stream

router = APIRouter(tags=["SSE实时事件流路由"])


@router.get("/api/events/stream")
async def stream_research_progress(request: Request):
    """推送研究进度 SSE 事件流
    浏览器EventSource访问本接口建立SSE长连接；
    1. request: starlette原始请求对象；内部携带客户端连接信息；会传递给stream_research_progress生成器；
    2. get_research_progress_stream()拿到全局唯一SSE流单例；
    3. 调用stream_research_progress(request)返回异步生成器；
    4. EventSourceResponse包装生成器，输出标准SSE协议字节流。

    连接生命周期：
    - 浏览器发起GET请求 → 进入本接口；
    - 内部生成器会新建浏览器专属asyncio.Queue；
    - 浏览器关闭页面/网络断开 → request.is_disconnected()检测到，生成器finally块清理队列，释放资源。

    业务约束（来自底层ResearchProgressStream）：
    1. 后端**不做task_id隔离过滤**；所有任务的进度事件全部广播给全部在线浏览器；前端JS解析payload之后，必须根据data.task_id过滤无关任务消息；
    2. 没有历史快照；页面刷新重连，只能接收连接建立之后新产生的事件；历史已发生进度全部丢失；
    3. 多worker部署本SSE模块失效；只能单worker uvicorn启动。
    """
    # EventSourceResponse 把一个持续产生事件的异步生成器转换为浏览器能够接收的SSE长连接。
    return EventSourceResponse(
        get_research_progress_stream().stream_research_progress(request)
    )
```

继承关系：**EventSourceResponse 继承自 StreamingResponse**。StreamingResponse 是底层通用流式类；EventSourceResponse 是专门封装 SSE（Server-Sent Events，服务器推送事件）的子类CSDN博...。

## 6. 舆情任务入口启动模块

### 6.1 文件 1：`app/api/research_router.py` 

研究任务 HTTP 路由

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

schema: `app/schemas/research_schema.py`

```python
from pydantic import BaseModel, Field, field_validator


class ResearchRequest(BaseModel):
    """研究任务启动请求体"""

    query: str = Field(..., description="研究主题")

    @field_validator("query")
    @classmethod
    def not_blank(cls, value: str) -> str:
        """校验研究主题非空白"""
        value = value.strip()
        if not value:
            raise ValueError("研究主题不能为空")
        return value


class ResearchResponse(BaseModel):
    """研究任务启动结果响应体"""
    task_id: str


class ResearchResultsResponse(BaseModel):
    """各角色研究结果聚合响应体"""
    task_id: str
    results: dict[str, str] = Field(default_factory=dict)

```

dependencies:`app/dependencies.py`

```python
_research_service = ResearchService()
def get_research_service() -> ResearchService:
    """提供全局研究工作流服务单例"""
    return _research_service

ResearchServiceDep = Annotated[ResearchService, Depends(get_research_service)]
```

### 6.2 文件 2：`app/services/research_service.py` 

顶层研究业务服务

```python
"""
app/services/research_service.py
顶层研究任务编排服务；是整个舆情业务的最上层业务入口

两大对外方法：
1. research(query)：创建任务记录，生成task_id，调用OrchestratorAgent.dispatch_task，提交insight/media两个角色后台任务；返回task_id；
    > 职责边界：**只做任务创建+分发Agent任务；本服务不执行任何Agent业务逻辑；真正执行交给OrchestratorAgent。**
2. get_research_results(task_id)：根据task_id，遍历insight/media角色目录，读取磁盘report.md文件；返回各个角色报告文本字典；
    > 只读磁盘产物，不触发任何业务计算；属于结果查询兜底。

依赖组件：
1. research_task_manager：全局后台任务管理器；负责创建研究任务对象、维护task内存记录、提交后台协程；
2. OrchestratorAgent：Agent调度器；接收query+task_id，分发insight/media两个Agent后台任务；
3. get_output_dir：工具函数，获取各个角色输出磁盘目录，用于读取报告md文件；
4. RESEARCH_ROLE_KEYS：常量，研究角色列表 ["insight","media"]

完整调用链（任务启动）：
前端POST /api/research
    → ResearchService.research(query)
        → research_task_manager.create_research_task(query) 生成唯一task_id，创建任务内存记录
        → self._orchestrator.dispatch_task(query, research_task.task_id)
            → orchestrator 向research_task_manager.submit_task 提交insight、media两份后台协程任务
                → 后台协程执行execute_research_task
                    → 注入进度回调lambda闭包
                    → Agent Graph各个Node运行，产出ROLE_PROGRESS进度事件
                    → Agent执行完成产出SECTION_READY事件
                        → HostListener消费SECTION_READY，启动Host主持人研判
"""
from pathlib import Path

from engines.common.reports import get_output_dir
from engines.contracts.agent_rules import ROLE_KEY
from engines.orchestration.agent_orchestrator import ResearchAgentOrchestrator as OrchestratorAgent
from engines.common.research_tasks import research_task_manager

RESEARCH_ROLE_KEYS: tuple[ROLE_KEY, ...] = ("insight", "media")

class ResearchService:
    def __init__(self):
        """初始化研究任务编排器
        内部实例化OrchestratorAgent（Agent调度器）；
        注意：这里**不会启动HostListener、不会注册事件订阅**；Host的注册启动全部在AppLifecycleManager.register()生命周期；
        """
        self._orchestrator = OrchestratorAgent()

    def research(self, query: str) -> str:
        """执行研究任务【任务启动主入口】
        :param query: 用户输入的舆情研究问题
        :return: task_id 全局唯一任务标识；前端拿着task_id做三件事：建立SSE、拉取中间结果、触发生成报告。

        业务步骤：
        1. task_manager创建一条研究任务内存记录，分配task_id；
        2. 调用orchestrator.dispatch_task，把insight、media两个角色任务提交后台协程池；
        3. 立刻返回task_id；全部业务执行在后台异步协程；HTTP接口不会阻塞。
        调用完dispatch_task之后：
        - insight/media Agent开始后台跑；产出ROLE_PROGRESS进度事件，SSE推送给前端；
        - Agent每完成一个章节publish SECTION_READY事件；HostListener收到事件，才会开始Host章节研判；
        - Host研判**不会在这里直接启动**，是事件被动驱动。
        - 综合报告**不会自动生成**；Host全部闭环之后，前端需要手动调用报告模块接口。
        """
        research_task = research_task_manager.create_research_task(query)
        self._orchestrator.dispatch_tasks(query, research_task.task_id)
        return research_task.task_id

    def get_research_results(self, task_id: str) -> tuple[str, dict[str, str]]:
        """读取指定研究任务的各角色报告内容【结果查询兜底接口业务实现】
        :param task_id: 传入的任务id
        :return: (resolved_task_id, results字典)
            results key=role(insight/media)，value=对应report.md的完整文本；
            如果某个角色report.md文件还不存在（任务没跑完），该role不会放进返回字典。

        业务逻辑：
        1. task_manager校验task_id任务是否存在；不存在抛LookupError；
        2. 遍历RESEARCH_ROLE_KEYS(insight、media)；拼接角色输出目录下report.md路径；
        3. 如果磁盘文件存在，就读取文本放进results；文件不存在跳过；
        4. 返回（解析后的task_id，结果字典）
        """
        # 1. 获取指定的研究任务，校验任务是否存在
        research_task = research_task_manager.get_research_task(task_id)
        if research_task is None:
            raise LookupError(f"研究任务不存在: {task_id}")
        # 2. 遍历各个研究角色，读取已生成的 Markdown 报告文件内容
        research_results: dict[str, str] = {}
        for role in RESEARCH_ROLE_KEYS:
            report_file = Path(get_output_dir(task_id, role)) / "report.md"
            if not report_file.exists():
                continue
            research_results[role] = report_file.read_text(
                encoding="utf-8", errors="ignore"
            )
        # 3. 返回任务 ID 及包含所有已就绪角色报告的字典
        return research_task.task_id, research_results
```

### 6.3  修改app添加路由 

```python
# main.py
from fastapi import FastAPI

from app.dependencies import get_lifecycle_manager
from app.routers.rest import config_router
from app.routers.rest import host_router
from app.routers.rest import research_router
from app.routers.rest import report_router
from app.routers.sse  import research_progress

from app.exceptions.exception_handlers import register_exception_handlers

# 创建FastAPI应用实例
# app = FastAPI(
#     description="舆情应用的FastAPI实例",
# )

async def lifespan(app: FastAPI):
    """应用启停时注册与关闭生命周期管理器。"""
    lifecycle_manager = get_lifecycle_manager()
    try:
        lifecycle_manager.register()
        yield
    finally:
        await lifecycle_manager.shutdown()


app = FastAPI(lifespan=lifespan)

# 注册全局异常处理器：把自定义异常映射为HTTP响应
register_exception_handlers(app)

# 挂载路由
app.include_router(config_router.router)
app.include_router(host_router.router)
app.include_router(research_router.router)
app.include_router(report_router.router)
app.include_router(research_progress.router)
```

