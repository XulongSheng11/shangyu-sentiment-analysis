from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from loguru import logger

from engines.contracts.settings import get_settings


@contextmanager
def route_logs_by_role(role: str) -> Iterator[None]:
    """
    上下文管理器：按角色分流日志到独立文件
    作用：进入with块时，临时新增一个角色专属日志处理器；退出with块自动清理，不污染全局logger配置。
    使用示例：
        with route_logs_by_role("insight"):
            logger.info("任务日志")  # 该日志会写入 insight.log
    :param role: 角色标识，用于区分日志文件，同时作为日志extra标记
    :return: Iterator[None] 上下文管理器无返回值
    """
    handler_id = None  # 保存loguru新增处理器id，用于后续移除
    log_dir = Path(get_settings().LOG_DIR)  # 读取配置中的日志根目录

    # logger.contextualize：loguru内置上下文管理器
    # 作用：在当前with作用域内，所有logger调用自动附加 extra={"role": role}
    # 退出该上下文，extra标记自动清除
    with logger.contextualize(role=role):
        try:
            # 确保日志目录存在，不存在则递归创建
            log_dir.mkdir(parents=True, exist_ok=True)

            # 新增一个文件日志处理器，只输出当前role的日志
            handler_id = logger.add(
                str(log_dir / f"{role}.log"),  # 日志文件路径：日志目录/角色名.log
                format=(
                    "{time:YYYY-MM-DD HH:mm:ss} | {level} | "
                    "[{extra[role]}] {name} - {message}"
                ),  # 日志输出格式，会打印extra里的role标识
                level="INFO",  # 日志级别
                encoding="utf-8",
                rotation="1 MB",  # 文件轮转，达到1MB自动切割新日志文件
                # 过滤器：只处理extra中role等于当前传入role的日志记录
                # filter=lambda record: record["extra"].get("role") == role,
            )

            # ✅ yield 暂停点
            # 函数执行到这里暂停，把执行权交给with内部的业务代码
            # 业务代码运行完毕，或者业务抛出异常，会回到这里继续执行finally
            yield
        finally:
            # finally块保证：无论with内部正常结束，还是抛出异常，一定执行清理逻辑
            # 如果handler成功创建，则移除该文件处理器，防止handler残留造成日志重复输出
            if handler_id is not None:
                logger.remove(handler_id)

if __name__ ==  "__main__":
    with route_logs_by_role("insight"):
        logger.info("xxx")