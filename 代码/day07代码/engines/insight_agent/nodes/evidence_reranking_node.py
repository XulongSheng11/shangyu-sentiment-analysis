from typing import Any
from engines.contracts.evidence import EvidenceRecord, RetrievalMeta

from engines.common.research_graph_runtime import ResearchNode
from engines.contracts.agent_rules import ROLE_INFOS
from engines.insight_agent.state import InsightState
from loguru import logger


# def _calc_recall_channel_score(record):
#     pass


class EvidenceRerankingNode(ResearchNode):
    """
    证据去重合并与重排序节点
    输入state字段：retrieved_records：原始召回证据列表，允许同id多条重复
    输出增量：
        records_by_id: dict[str, EvidenceRecord] 全局证据索引，id映射完整证据对象
        rerank_scores: dict[str, float] 每个文档id对应的融合排序分数
    三大职责：
        1. 根据doc_id合并多路召回重复证据，只合并RetrievalMeta，document本体不变
        2. 融合【召回通道相关性】+【归一化热度】计算统一排序分数
        3. 构建id索引字典，供下游路由、章节准备节点消费
    """

    async def __call__(
        self,
        state: InsightState,
    ) -> dict[str, Any]:
        role = state['role']
        role_info = ROLE_INFOS[role]
        logger.info(f"{role_info.agent_name} 开始执行证据去重合并、重排序")

        # 接收上一个节点结果
        retrieved_records:list[EvidenceRecord] = state.get("retrieved_records", [])
        # 根据doc_进行数据合并
        merged_records:list[EvidenceRecord]= self._dedupe_and_merge(retrieved_records)
        # 计算每条证据(查询数据)融合排序分数
        rerank_scores:dict[str, float] = self._calculate_rerank_scores(merged_records)
        # 根据融合分数进行数据列表排名
        sorted_records:list[EvidenceRecord] = sorted(
            merged_records,
            key=lambda record: rerank_scores.get(record.id, 0.0),
            reverse=True
        )

        # merged_records.sort(
        #     key=lambda record: rerank_scores.get(record.id, 0.0),
        #     reverse=True
        # )
        # 4. 构建全局id证据索引字典
        records_by_id:dict[str, EvidenceRecord] = {record.id: record for record in sorted_records}
        logger.info(f"{role_info.agent_name} 证据去重合并、重排序完成")
        return {
            "records_by_id": records_by_id,
            "rerank_scores": rerank_scores
        }

    def _dedupe_and_merge(self, retrieved_records):
        id_map:dict[str,EvidenceRecord] = {} # 使用id(doc_id)作为key!
        for evidence in retrieved_records:
            r_id = evidence.id
            if r_id not in id_map:
                # 不在直接记录即可(第一次)
                id_map[r_id] = evidence
                continue
            # 存在,需要进行元数据合并
            exist_record: EvidenceRecord = id_map[r_id]
            # 合并元数据! 分数值保留一个渠道! 就算mysql db_call查询多次也记录一次分数!
            merged_meta: RetrievalMeta   = RetrievalMeta(
                # 不同路 milvus和mysql完整查询的时候可能会重复!
                matched_queries=list(set(exist_record.retrieval.matched_queries + evidence.retrieval.matched_queries)),
                # 同一路 mysql只保留一次分数
                channel_scores={
                    **exist_record.retrieval.channel_scores,**evidence.retrieval.channel_scores
                }
            )
            new_record = EvidenceRecord(
                document=exist_record.document,
                retrieval=merged_meta
            )
            id_map[r_id] =new_record
        # values -> map_values类型 -> list转成标准的list
        return list(id_map.values())

    def _calculate_rerank_scores(self, merged_records):
        """
         计算融合排序分数：recall_score*0.6 + 批次归一化热度*0.4
         recall_score：db通道0.5，向量通道0.5权重
        :param merged_records:
        :return:
        """
        score_map:dict[str,float] = {}
        if not merged_records:
            return score_map

        # 获取批次数据中最大的热度hotness_socre
        max_hotness_score = max([r.document.hotness_score for r in merged_records])

        # 进行分数计算
        for record in merged_records:
            # 热度分数计算
            if max_hotness_score > 0:
                normalized_hotness_score = record.document.hotness_score / max_hotness_score
            else:
                normalized_hotness_score = 0.0
            # 计算查询渠道分数
            channel_scores:dict[str,float] = record.retrieval.channel_scores
            db_score = channel_scores.get("db_call", 0.0)
            vector_score = channel_scores.get("semantic_recall", 0.0)
            recall_score = db_score * 0.5 + vector_score * 0.5
            final_score  = recall_score * 0.6 + normalized_hotness_score * 0.4
            logger.info(f"证据{record.id}的融合排序分数为{final_score}")
            score_map[record.id] = final_score
        return score_map

async def test_evidence_reranking_node_real():
    """
    真实链路测试：
    1. 先执行证据检索节点拿到原始retrieved_records
    2. 送入EvidenceRerankingNode执行去重合并打分
    3. 打印统计信息，观察合并效果、分数
    """
    from engines.insight_agent.nodes.evidence_retrieval_node import EvidenceRetrievalNode

    input_state: InsightState = {
        "query": "校园安全事件",
        "role": "insight"
    }

    print("===== EvidenceRerankingNode 真实环境测试 =====")
    # 第一步：执行上游检索节点，拿到原始召回
    retrieve_node = EvidenceRetrievalNode(context=None)
    retrieve_inc = await retrieve_node(input_state)
    retrieved_records = retrieve_inc["retrieved_records"]
    print(f"原始召回条数: {len(retrieved_records)}")

    # 第二步：执行本重排节点
    rerank_node = EvidenceRerankingNode(context=None)
    rerank_inc = await rerank_node({**input_state, **retrieve_inc})

    records_by_id = rerank_inc["records_by_id"]
    rerank_scores = rerank_inc["rerank_scores"]

    print(f"去重合并之后条数: {len(records_by_id)}")
    print(f"原始条数 / 去重之后条数 = {len(retrieved_records)} / {len(records_by_id)}")
    print("-"*70)

    # 打印前5条合并之后证据，查看元数据与融合分数
    show_cnt = 5
    for idx, (doc_id, rec) in enumerate(list(records_by_id.items())[:show_cnt]):
        print(f"\n【{idx+1}】doc_id={doc_id}")
        print(f"命中检索词 matched_queries: {rec.retrieval.matched_queries}")
        print(f"通道分数 channel_scores: {rec.retrieval.channel_scores}")
        print(f"融合排序分 rerank_score: {rerank_scores[doc_id]:.4f}")
        print(f"帖子片段: {rec.document.content[:100]}...")

    print("\n=====测试结束 =====")


if __name__ == "__main__":
    import asyncio
    asyncio.run(test_evidence_reranking_node_real())