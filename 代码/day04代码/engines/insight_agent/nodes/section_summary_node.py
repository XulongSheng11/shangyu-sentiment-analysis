from engines.common.section_summary import BaseSectionSummaryNode
from engines.prompts.insight import (
    INSIGHT_SECTION_SUMMARY_SYSTEM_PROMPT,
)


class SectionSummaryNode(BaseSectionSummaryNode):
    """基于私域证据生成章节正文。"""
    # 只覆盖父类里的配置项，**不用重写__call__执行逻辑**
    system_prompt = INSIGHT_SECTION_SUMMARY_SYSTEM_PROMPT
    max_rendered_evidence = 20