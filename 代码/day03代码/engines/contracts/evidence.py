from dataclasses import dataclass

@dataclass(slots=True)
class Engagement:
    """互动指标契约：点赞、评论、分享、收藏、回复"""
    likes: float
    comments: float
    shares: float
    collects: float
    replies: float