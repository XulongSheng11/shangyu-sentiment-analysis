# 定义不同Agent的规则和五个思考维度
from dataclasses import dataclass
from typing import Literal

ROLE_KEY =Literal["insight","media","host","report"]

# 每一个业务角色（insight/media/host/report），绑定一组固定元数据。
# 现在只有confix_prefix（配置前缀，用来读取环境变量 / 配置文件，例如INSIGHT_ENGINE_XXX），
# 未来可以直接扩展字段
@dataclass(slots=True)
class RoleInfo:
    confix_prefix:str     # 角色的配置前缀

# 不考虑扩展可以直接字典 key = role  value = 前缀
ROLE_INFOS:dict[ROLE_KEY,RoleInfo]={
    "insight": RoleInfo(confix_prefix="INSIGHT_ENGINE"),
    "media": RoleInfo(confix_prefix="MEDIA_ENGINE"),
    "host": RoleInfo(confix_prefix="HOST"),
    "report": RoleInfo(confix_prefix="REPORT_ENGINE")
}