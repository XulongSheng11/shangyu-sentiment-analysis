from dataclasses import dataclass, field
from datetime import datetime

@dataclass(slots=True)
class Engagement:
    """互动指标契约：点赞、评论、分享、收藏、回复"""
    likes: float
    comments: float
    shares: float
    collects: float
    replies: float


@dataclass(slots=True)
class EvidenceDocument:
    """
    文档本体：来自MySQL/Milvus归一化后的原始舆情文档。
    ✨重点：这部分内容是固定不变的，同一篇帖子多次检索，本体不会改变；
    变化的是召回元信息，放在 RetrievalMeta。
    """
    platform: str                # 平台，如 weibo / douyin
    source_table: str            # 来源数据库表名
    mysql_primary_key: int       # mysql数据表主键
    content: str                 # 帖子/评论正文内容
    published_at: datetime       # 发布时间
    # published_at
    engagement: dict[str, float] = field(default_factory=dict)  # 互动数据字典
    hotness_score: float = 0.0   # 热度分值

    @property
    def doc_id(self) -> str:
        """
        生成全局唯一文档ID
        格式：平台:表名:主键，解决多表之间id冲突问题
        """
        return f"{self.platform}:{self.source_table}:{self.mysql_primary_key}"


@dataclass(slots=True)
class RetrievalMeta:
    """
    召回元数据 ,每次检索会发生变化！
    同一个EvidenceDocument文档，可以被多次检索命中，每次命中的查询词、分数不一样。
    matched_queries：触发这条记录命中的搜索词
    channel_scores：各个检索通道得分，key为通道名(db_call/semantic_recall)，value为分数
    """
    matched_queries: list[str] = field(default_factory=list) # 后续会去重复
    channel_scores: dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class EvidenceRecord:
    """
    流水线全程流转的证据对象
    =【不变文档本体 EvidenceDocument】 +【可变召回元信息 RetrievalMeta】
    """
    document: EvidenceDocument
    retrieval: RetrievalMeta = field(default_factory=RetrievalMeta)

    @property
    def id(self) -> str:
        """快捷获取全局唯一文档id，用于去重、映射、路由"""
        return self.document.doc_id