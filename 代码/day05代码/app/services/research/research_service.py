from engines.orchestration.agent_orchestrator import ResearchAgentOrchestrator
from engines.common.research_tasks import research_task_manager, ResearchTask


class ResearchService:
    """
    研究任务服务
    职责：创建研究任务记录、调用编排器分发后台任务、对外提供任务查询
    不负责：初始化LLM、Agent协程创建、Agent业务逻辑、asyncio Task集合管理
    """
    def __init__(self):
        self._orchestrator = ResearchAgentOrchestrator()

    def research(self,query:str) -> str:
        """
        启动一次任务研究
        :param query:
        :return:
        """
        # 1. 创建一次任务
        research_task:ResearchTask = research_task_manager.create_task(
            query
        )
        print(f"1. [research_service.py] 启动{query}问题的任务研究! {research_task.task_id}")
        # 2. 任务进行分发
        self._orchestrator.dispatch_tasks(
            research_task.task_id,
            query
        )
        # 3. 返回任务id
        return research_task.task_id

    def get_task(self, task_id: str) -> ResearchTask | None:
        """对外查询业务任务记录"""
        return research_task_manager.get_task(task_id)