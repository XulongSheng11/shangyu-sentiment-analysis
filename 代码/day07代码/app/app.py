# main.py
from fastapi import FastAPI

from app.dependencies import get_lifecycle_manager
from app.routers.rest import config_router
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