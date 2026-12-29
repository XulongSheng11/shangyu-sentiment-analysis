from typing import Optional
from engines.common.llm import  LLMClient

async def invoke_media_agent(
        run_id: str, # 唯一标识 task_id
        query:str , # 查询的问题
        role: str , # 角色
        llm_client: LLMClient, # 模型客户端对象
        output_dir:str, # 输出目录
        progress_callback: Optional = None # 回调,稍后设置
):
    """
    公域数据检索
    :param run_id:
    :param query:
    :param role:
    :param llm_client:
    :param output_dir:
    :param progress_callback:
    :return:
    """
    print(f"4 [insight_agent.py] 进行具体公域数据检索! ,{run_id},{query},{role},{output_dir}")
    pass