from collections.abc import Sequence
from itertools import batched
from typing import Any

from sqlalchemy import Select, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.enums import AIBuddyModelCapability
from backend.plugin.ai_buddy.model import (
    AIBuddyConversation,
    AIBuddyCron,
    AIBuddyDefaultModel,
    AIBuddyKnowledge,
    AIBuddyKnowledgeBase,
    AIBuddyKnowledgeIndex,
    AIBuddyModel,
    AIBuddyProvider,
)
from backend.plugin.ai_buddy.schema.model import CreateAIBuddyModelParam
from backend.plugin.ai_buddy.utils.model_catalog import has_model_capability
from backend.plugin.ai_buddy.utils.ownership import SYSTEM_OWNER_USER_ID
from backend.utils.timezone import timezone

SYNC_BATCH_SIZE = 200


class CRUDAIBuddyModel(CRUDPlus[AIBuddyModel]):
    """AI 模型数据库操作类"""

    async def get(self, db: AsyncSession, pk: int) -> AIBuddyModel | None:
        """
        获取模型

        :param db: 数据库会话
        :param pk: 模型 ID
        :return:
        """
        return await self.select_model(db, pk, deleted=0)

    async def get_by_model_and_provider(self, db: AsyncSession, model_id: str, provider_id: int) -> AIBuddyModel | None:
        """
        通过模型和供应商获取模型

        :param db: 数据库会话
        :param model_id: 模型
        :param provider_id: 供应商
        :return:
        """
        return await self.select_model_by_column(db, model_id=model_id, provider_id=provider_id, deleted=0)

    async def get_by_bindings(
        self, db: AsyncSession, bindings: set[tuple[int, str]]
    ) -> dict[tuple[int, str], AIBuddyModel]:
        """
        按本批供应商和模型的组合键查询，避免匹配到其他供应商的同名模型

        :param db: 数据库会话
        :param bindings: 供应商 ID 和模型 ID 的组合
        :return:
        """
        if not bindings:
            return {}
        stmt = select(self.model).where(
            tuple_(self.model.provider_id, self.model.model_id).in_(bindings), self.model.deleted == 0
        )
        return {(row.provider_id, row.model_id): row for row in await db.scalars(stmt)}

    async def get_by_ids(self, db: AsyncSession, pks: list[int]) -> Sequence[AIBuddyModel]:
        """
        批量获取模型

        :param db: 数据库会话
        :param pks: 模型 ID 列表
        :return:
        """
        return await self.select_models(db, id__in=pks, deleted=0)

    async def get_by_provider_model_pairs(
        self, db: AsyncSession, pairs: list[tuple[int, str]]
    ) -> Sequence[AIBuddyModel]:
        """
        批量获取已存在的模型

        :param db: 数据库会话
        :param pairs: 供应商 ID 与模型 ID 组合列表
        :return:
        """
        if not pairs:
            return []

        models: list[AIBuddyModel] = []
        for batch in batched(dict.fromkeys(pairs), SYNC_BATCH_SIZE):
            models.extend((await self.get_by_bindings(db, set(batch))).values())
        return models

    async def get_select(
        self,
        provider_id: int | None,
        model_id: str | None,
        status: int | None,
        kind: str | None = None,
        capability: str | None = None,
    ) -> Select:
        """
        获取模型列表查询表达式

        :param provider_id: 供应商 ID
        :param model_id: 模型 ID
        :param status: 状态
        :param kind: 模型类型
        :param capability: 模型能力
        :return:
        """
        filters: dict[str, Any] = {'deleted': 0}
        if provider_id is not None:
            filters['provider_id'] = provider_id
        if model_id is not None:
            filters['model_id__ilike'] = f'%{model_id}%'
        if status is not None:
            filters['status'] = status
        if kind is not None:
            filters['kind'] = kind
        stmt = await self.select_order(['sort', 'id'], ['asc', 'desc'], **filters)
        stmt = stmt.join(AIBuddyProvider, AIBuddyProvider.id == self.model.provider_id).where(
            AIBuddyProvider.user_id == SYSTEM_OWNER_USER_ID,
            AIBuddyProvider.deleted == 0,
        )
        if capability is not None:
            # PostgreSQL 数组包含运算，直接按数组元素匹配能力项
            stmt = stmt.where(self.model.capabilities.contains([capability]))
        return stmt

    async def get_all(
        self,
        db: AsyncSession,
        provider_id: int,
        *,
        status: int | None = None,
        kind: str | None = None,
        capability: str | None = None,
    ) -> Sequence[AIBuddyModel]:
        """
        获取所有模型

        :param db: 数据库会话
        :param provider_id: 供应商 ID
        :param status: 状态
        :param kind: 模型类型
        :param capability: 模型能力
        :return:
        """
        filters: dict[str, Any] = {'provider_id': provider_id, 'deleted': 0}
        if status is not None:
            filters['status'] = status
        if kind is not None:
            filters['kind'] = kind

        models = await self.select_models_order(db, ['sort', 'id'], ['asc', 'desc'], **filters)
        if capability is None:
            return models
        wanted = AIBuddyModelCapability(capability)
        return [model for model in models if has_model_capability(model, wanted)]

    async def get_all_by_providers(
        self,
        db: AsyncSession,
        provider_ids: list[int],
        *,
        status: int | None = None,
    ) -> Sequence[AIBuddyModel]:
        """
        通过供应商 ID 列表获取所有模型

        :param db: 数据库会话
        :param provider_ids: 供应商 ID 列表
        :param status: 状态
        :return:
        """
        if not provider_ids:
            return []
        filters: dict[str, Any] = {'provider_id__in': provider_ids, 'deleted': 0}
        if status is not None:
            filters['status'] = status
        return await self.select_models_order(db, ['sort', 'id'], ['asc', 'desc'], **filters)

    async def create(
        self, db: AsyncSession, obj: CreateAIBuddyModelParam, *, baseline: dict[str, Any] | None = None
    ) -> AIBuddyModel:
        """
        创建模型

        :param db: 数据库会话
        :param obj: 创建模型参数
        :param baseline: 目录自动填入的字段
        :return:
        """
        return await self.create_model(
            db,
            obj,
            flush=True,
            architecture_baseline=baseline,
            thinking_policy=None if obj.thinking_policy is None else obj.thinking_policy.model_dump(mode='json'),
        )

    async def bulk_create(self, db: AsyncSession, objs: list[dict[str, Any]]) -> None:
        """
        批量创建模型

        :param db: 数据库会话
        :param objs: 批量创建模型参数
        :return:
        """
        now = timezone.now()
        payloads = [
            {
                **obj,
                'created_time': obj.get('created_time', now),
            }
            for obj in objs
        ]
        await self.bulk_create_models(db, payloads)

    async def update(self, db: AsyncSession, pk: int, obj: dict[str, Any]) -> int:
        """
        更新模型

        :param db: 数据库会话
        :param pk: 模型 ID
        :param obj: 更新模型参数
        :return:
        """
        return await self.update_model_by_column(db, obj, id=pk, deleted=0)

    async def get_sync_models(
        self,
        db: AsyncSession,
        *,
        owner_id: int,
        provider_id: int | None = None,
        after_id: int = 0,
        model_ids: Sequence[int] | None = None,
    ) -> list[tuple[AIBuddyModel, AIBuddyProvider]]:
        """联表按归属分页，提交时只锁定本批选中的模型和供应商并重读最新值"""
        if model_ids is not None and not model_ids:
            return []
        stmt = (
            select(self.model, AIBuddyProvider)
            .join(AIBuddyProvider, self.model.provider_id == AIBuddyProvider.id)
            .options(
                load_only(
                    AIBuddyProvider.id,
                    AIBuddyProvider.name,
                    AIBuddyProvider.type,
                    AIBuddyProvider.api_host,
                    AIBuddyProvider.status,
                )
            )
            .where(
                self.model.deleted == 0,
                self.model.id > after_id,
                AIBuddyProvider.user_id == owner_id,
                AIBuddyProvider.deleted == 0,
            )
            .order_by(self.model.id)
            .limit(SYNC_BATCH_SIZE)
        )
        if provider_id is not None:
            stmt = stmt.where(self.model.provider_id == provider_id)
        if model_ids is not None:
            stmt = stmt.where(self.model.id.in_(model_ids)).with_for_update().execution_options(populate_existing=True)
        return [(model, provider) for model, provider in await db.execute(stmt)]

    @staticmethod
    async def get_type_references(db: AsyncSession, pairs: set[tuple[int, str]]) -> dict[tuple[int, str], list[str]]:
        """分批按绑定对投影去重，仅返回受影响的业务类型，不暴露用户资料"""
        references: dict[tuple[int, str], list[str]] = {}
        for batch in batched(sorted(pairs), SYNC_BATCH_SIZE):
            for table, reason in (
                (AIBuddyDefaultModel, 'defaultModel'),
                (AIBuddyKnowledgeBase, 'knowledge'),
                (AIBuddyKnowledgeIndex, 'knowledge'),
                (AIBuddyKnowledge, 'knowledge'),
                (AIBuddyConversation, 'conversation'),
                (AIBuddyCron, 'cron'),
            ):
                stmt = (
                    select(table.provider_id, table.model_id)
                    .where(table.deleted == 0, tuple_(table.provider_id, table.model_id).in_(batch))
                    .distinct()
                    .limit(len(batch))
                )
                for provider_id, model_id in await db.execute(stmt):
                    reasons = references.setdefault((provider_id, model_id), [])
                    if reason not in reasons:
                        reasons.append(reason)
        return references

    async def update_architecture(self, db: AsyncSession, updates: list[dict[str, Any]]) -> int:
        """对调用方已按归属锁定的一批模型仅写入有变化的列和同步基线"""
        return await self.bulk_update_models(db, updates) if updates else 0

    async def delete(self, db: AsyncSession, pks: list[int]) -> int:
        """
        批量删除模型

        :param db: 数据库会话
        :param pks: 模型 ID 列表
        :return:
        """
        return await self.delete_model_by_column(
            db,
            allow_multiple=True,
            logical_deletion=True,
            deleted_flag_column='deleted',
            deleted_flag_value=self.model.id,
            deleted_at_column='deleted_time',
            deleted_at_factory=timezone.now(),
            id__in=pks,
            deleted=0,
        )

    async def delete_by_providers(self, db: AsyncSession, provider_ids: list[int]) -> int:
        """
        通过供应商 ID 列表批量删除模型

        :param db: 数据库会话
        :param provider_ids: 供应商 ID 列表
        :return:
        """
        return await self.delete_model_by_column(
            db,
            allow_multiple=True,
            logical_deletion=True,
            deleted_flag_column='deleted',
            deleted_flag_value=self.model.id,
            deleted_at_column='deleted_time',
            deleted_at_factory=timezone.now(),
            provider_id__in=provider_ids,
            deleted=0,
        )


ai_buddy_model_dao: CRUDAIBuddyModel = CRUDAIBuddyModel(AIBuddyModel)
