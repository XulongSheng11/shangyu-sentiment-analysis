from typing import Annotated
from fastapi.params import Depends
from app.services.config.config_service import ConfigService


# 全局单例：程序启动时实例化一次，整个应用复用同一个ConfigService对象
_config_service = ConfigService()

def get_config_service() -> ConfigService:
    """
    依赖获取函数
    作用：给FastAPI的Depends调用，返回全局的ConfigService单例
    注意：Depends不能直接传入实例对象，必须传入可调用函数
    """
    return _config_service

# 依赖类型别名
# Annotated[类型, 元数据]：把返回值类型 和 Depends依赖规则打包在一起
# ConfigServiceDep 可以直接在路由参数中使用，FastAPI自动注入服务实例
ConfigServiceDep = Annotated[
    ConfigService,          # 声明参数的类型，给IDE做代码提示
    Depends(get_config_service)  # 告诉FastAPI：调用get_config_service()获取依赖对象
]