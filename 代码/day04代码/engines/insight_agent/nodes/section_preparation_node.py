from typing import Any

from engines.common.research_graph_runtime import ResearchNode
from engines.insight_agent.state import InsightState


class SectionPreparationNode(ResearchNode):
    """初始化固定章节并准备各章节证据。"""

    async def __call__(
        self,
        state: InsightState,
    ) -> dict[str, Any]:
        pass