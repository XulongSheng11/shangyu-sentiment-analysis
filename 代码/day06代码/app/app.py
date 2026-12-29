# main.py
from fastapi import FastAPI
from app.routers.rest import config_router
from app.exceptions.exception_handlers import register_exception_handlers

# 创建FastAPI应用实例
app = FastAPI(
    description="舆情应用的FastAPI实例",
)

# 注册全局异常处理器：把自定义异常映射为HTTP响应
register_exception_handlers(app)

# 挂载路由
app.include_router(config_router.router)