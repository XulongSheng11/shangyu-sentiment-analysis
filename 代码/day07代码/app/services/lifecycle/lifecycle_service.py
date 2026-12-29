"""
app/services/lifecycle/lifecycle_service.py
应用生命周期管理器:统一启动与关闭host后台服务组件及引擎共享资源。
"""
from app.services.host.host_service import HostService
from engines.common.task_manager import research_task_manager
from loguru import logger


class AppLifecycleManager:
    """应用生命周期管理器:统一启动与关闭后台服务组件及引擎共享资源。"""

    def __init__(self, host_service: HostService | None = None) -> None:
        """初始化生命周期管理器并注入依赖组件；不传则内部实例化真实HostService，方便测试注入mock/fake实例"""
        if host_service is None:
            host_service = HostService()
        self.host_service = host_service

    def register(self) -> None:
        """
        统一注册并启动所有关联的后台服务组件
        """
        logger.info("AppLifecycleManager: 开始注册Host后台组件")
        # 【顺序1】优先注册讨论消息buffer订阅：先监听HOST_DISCUSSION_MESSAGE，防止host产出消息无人接收
        self.host_service.register_discussion_buffer()
        # 【顺序2】再启动 Host 章节研判监听器：订阅SECTION_READY，启动消费协程
        self.host_service.register_host_listener()
        logger.info("AppLifecycleManager: Host相关后台服务全部启动完成")

    async def shutdown(self) -> None:
        """
        统一注销并停止所有关联的后台服务组件,释放持有的资源
        关闭顺序：和register完全反向
        """
        logger.info("AppLifecycleManager: 开始执行Host组件shutdown")
        # 1. 停止 Host 章节监听 worker：不再接收SECTION_READY，不再产生新host讨论消息
        self.host_service.stop_host_listener()
        # 2. 停止讨论缓冲服务，释放HOST_DISCUSSION_MESSAGE订阅
        self.host_service.stop_discussion_buffer()
        # 3. 取消仍在执行的研究/报告后台任务
        await research_task_manager.cancel_all_tasks()
        logger.info("AppLifecycleManager: Host组件shutdown完成")