from typing import Any

from engines.common.research_graph_runtime import ResearchNode
from engines.contracts.research_graph_state import ResearchGraphState


class ReportPersistenceNode(ResearchNode):
    """将独立研究报告保存到当前运行目录。"""

    async def __call__(
        self,
        state: ResearchGraphState[Any],
    ) -> dict[str, Any]:
        pass