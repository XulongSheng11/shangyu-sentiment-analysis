import asyncio
import uuid
from dataclasses import dataclass
from typing import Coroutine,Any

@dataclass(slots=True)
class ResearchTask:
    """单次研究任务的数据记录
      task_id: 跨接口、Agent、文件目录全局唯一标识
      query: 用户研究主题
      """
    task_id: str
    query: str

# 任务管理工具
class ResearchTaskManager:

    def __init__(self):
        # 存储任务状态对象
        self._tasks:dict[str,ResearchTask] = {}
        # 存储具体的异步任务 : asyncio.Task[Any]   # 任务返回什么类型都行（不关心）
        self._async_tasks:set[asyncio.Task[Any]] = set()

    def create_task(self,query) -> ResearchTask:
        """
        创建和存储任务信息!
        :param query:
        :return:
        """
        # uid.hex       # '550e8400e29b41d4a716446655440000'       32位，纯十六进制
        task = ResearchTask(task_id=f"task_{uuid.uuid4().hex}", query=query)
        self._tasks[task.task_id] = task
        return task

    def get_task(self, task_id) -> ResearchTask:
        """
        获取任务信息!
        :param task_id:
        :return:
        """
        return self._tasks.get(task_id)

    def submit_task(self,coroutine:Coroutine):
        """
        提交并运行异步任务!!!
        :param coroutine:
        :return:
        """
        task = asyncio.create_task(coroutine)
        self._async_tasks.add(task)
        # task.add_done_callback(self._async_tasks.discard)`：
        # 回调会自动把**当前结束的 task 对象**作为入参传给 discard，只删除单个元素，不是清空集合
        task.add_done_callback(self._async_tasks.discard)
        return task

    async def cancel_tasks(self):
        """程序优雅关闭：取消全部还在运行的后台协程任务"""
        running_tasks = [task for task in self._async_tasks if not task.done()]
        for running_task in running_tasks:
            running_task.cancel()
        #
        # return_exceptions=True 的作用：被取消的任务在 gather 时会把 CancelledError 作为"异常结果"返回给 gather，不会抛出打断整体流程。没有这个参数的话，gather 遇到第一个取消任务就会抛异常，后面任务的清理流程就中断了。
        await asyncio.gather(*running_tasks, return_exceptions=True)

# 模块全局单例,共用一套任务管理器
research_task_manager = ResearchTaskManager()


