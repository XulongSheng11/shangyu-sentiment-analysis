from typing import Any

from engines.common.research_graph_runtime import ResearchNode


class BaseSectionSummaryNode(ResearchNode):
    """Insight 与 Media 共享的章节摘要节点基类。"""
    # 这些是【可被子类覆盖的配置变量】
    system_prompt: str = ""
    user_prompt_template: str = ""
    fallback_body: str = ""
    max_rendered_evidence: int = 8

    async def __call__(self, state: dict[str, Any]) -> dict[str, Any]:
        # ✅这里会写完整的业务流程：
        # 1.从state读取章节、证据列表
        # 2.截取最多 max_rendered_evidence 条证据
        # 3.用 system_prompt + user_prompt_template 组装LLM请求
        # 4.调用大模型生成摘要
        # 5.把生成结果写回state，更新游标，推进章节
        # 6.异常降级，使用 fallback_body
        pass