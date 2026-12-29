from typing import Callable, Awaitable, Optional
from engines.common.llm import LLMClient
from engines.common.research_tasks import research_task_manager
from engines.contracts.role_rules import ROLE_KEY
from engines.insight_agent.agent import invoke_insight_agent
from engines.media_agent.agent import invoke_media_agent
from engines.common.logger import route_logs_by_role
from loguru import logger

# ---------------- AgentHandler 协议定义：所有Agent必须遵守该函数签名 ----------------
AgentHandler = Callable[
    [
        str, str, str, LLMClient, str, Awaitable | None,  # progress_callback 进度回调 回调参数可以传"一个返回 Awaitable 的函数"，也可以传 None（不传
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
            "media": invoke_media_agent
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

            try:
                llm_client = LLMClient.from_role(role)
                output_dir = run_report_dir(task_id,role)
                # 调用对应的Agent处理函数
                print(f"3 [agent_orchestrator.py] 触发任务包装层,进行任务包装! ,{task_id},{query},{role},{output_dir}")
                await self._agent_handlers[role](task_id,
                                                 query,
                                                 role,
                                                 llm_client,
                                                 output_dir)
            except Exception as e:
                logger.error(f"{role} 研究智能体执行期间出现了异常: {e}")
                raise e