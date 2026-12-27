from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy_crud_plus import CRUDPlus
from starlette_context import context, request_cycle_context

from backend.app.admin.model.dept import Dept
from backend.app.admin.model.user import User
from backend.common.exception import errors
from backend.plugin.ai_buddy.model import (
    AIBuddyKnowledge,
    AIBuddyKnowledgeBase,
    AIBuddyKnowledgeIndex,
    AIBuddyKnowledgePage,
    AIBuddyKnowledgeStrategy,
)
from backend.plugin.ai_buddy.model.knowledge_publication import AIBuddyKnowledgePublication
from backend.plugin.ai_buddy.schema.knowledge import AIBuddyKnowledgeScope, CreateAIBuddyKnowledgeParam
from backend.plugin.ai_buddy.utils.ownership import visible_owner_ids
from backend.plugin.s3.model import S3Storage
from backend.utils.timezone import timezone


@contextmanager
def knowledge_visibility_context(*, user_id: int, is_superuser: bool = False) -> Generator[None, None, None]:
    """
    为知识可见性查询提供显式用户上下文

    :param user_id: 当前用户 ID
    :param is_superuser: 是否为后台超级管理员
    :return:
    """
    if type(user_id) is not int or user_id < 0:
        raise errors.AuthorizationError(msg='知识访问缺少用户上下文')
    user_context = dict(context.data) if context.exists() else {}
    user_context.update(user_id=user_id, is_superuser=is_superuser)
    with request_cycle_context(user_context):
        yield


class CRUDAIBuddyKnowledge(CRUDPlus[AIBuddyKnowledge]):
    """AI 知识数据库操作类"""

    async def get(self, db: AsyncSession, pk: int) -> AIBuddyKnowledge | None:
        """
        获取知识，不限制归属，供内部管理及写入校验使用

        :param db: 数据库会话
        :param pk: 知识 ID
        :return:
        """
        return await self.select_model(db, pk, deleted=0)

    async def get_select(self, title: str | None, knowledge_base_id: int | None = None) -> Select:
        """
        获取知识文档查询表达式，不限制归属，供内部管理使用

        :param title: 知识标题
        :param knowledge_base_id: 知识库 ID
        :return:
        """
        filters: dict[str, Any] = {'deleted': 0}
        if title is not None:
            filters['title__ilike'] = f'%{title}%'
        if knowledge_base_id is not None:
            filters['knowledge_base_id'] = knowledge_base_id
        return await self.select_order('id', 'desc', **filters)

    @staticmethod
    async def get_employee_department(db: AsyncSession, user_id: int) -> str | None:
        """联查当前启用的员工和部门，仅投影业务条件所需的部门名称"""
        stmt = (
            select(Dept.name)
            .select_from(User)
            .join(Dept, Dept.id == User.dept_id)
            .where(User.id == user_id, User.deleted == 0, User.status == 1, Dept.deleted == 0, Dept.status == 1)
        )
        return await db.scalar(stmt)

    async def get_index_page(
        self, db: AsyncSession, *, base_id: int, before_id: int | None, limit: int, recipe: str
    ) -> Sequence[tuple[AIBuddyKnowledge, S3Storage | None, S3Storage | None, AIBuddyKnowledgePage | None]]:
        """游标分页联查指定知识库正文、原件存储和已提取版本"""
        original = aliased(S3Storage)
        cache = AIBuddyKnowledgePage
        stmt = (
            select(self.model, S3Storage, original, cache)
            .outerjoin(S3Storage, and_(self.model.storage_id == S3Storage.id, S3Storage.deleted == 0))
            .outerjoin(original, and_(self.model.source_storage_id == original.id, original.deleted == 0))
            .outerjoin(cache, and_(cache.knowledge_id == self.model.id, cache.recipe == recipe, cache.deleted == 0))
            .where(self.model.deleted == 0, self.model.knowledge_base_id == base_id)
        )
        if before_id is not None:
            stmt = stmt.where(self.model.id < before_id)
        return (await db.execute(stmt.order_by(self.model.id.desc()).limit(limit))).tuples().all()

    async def get_wiki(
        self,
        db: AsyncSession,
        *,
        user_id: int,
        base_id: int | None,
        topic: str,
        before_id: int | None,
        scope: AIBuddyKnowledgeScope,
    ) -> Sequence[tuple[AIBuddyKnowledge, AIBuddyKnowledgePage | None, AIBuddyKnowledgePublication | None]]:
        """按当前权限与发布时间范围联查目录，限制每次返回的来源数"""
        kb, idx, page, policy = (
            AIBuddyKnowledgeBase,
            AIBuddyKnowledgeIndex,
            AIBuddyKnowledgePage,
            AIBuddyKnowledgeStrategy,
        )
        owners = visible_owner_ids(user_id)
        stmt = (
            select(self.model, page, AIBuddyKnowledgePublication)
            .select_from(self.model)
            .join(kb, kb.id == self.model.knowledge_base_id)
            .join(
                policy,
                and_(policy.knowledge_base_id == kb.id, policy.deleted == 0, policy.options['wiki'].as_boolean()),
            )
            .outerjoin(idx, and_(idx.knowledge_base_id == kb.id, idx.active.is_(True), idx.deleted == 0))
            .outerjoin(
                page,
                and_(
                    page.knowledge_id == self.model.id,
                    page.recipe == func.coalesce(idx.details['recipe'].astext, 'source'),
                    page.deleted == 0,
                ),
            )
            .where(self.model.deleted == 0, kb.deleted == 0, kb.user_id.in_(owners), self.model.user_id.in_(owners))
        )
        if base_id is not None:
            stmt = stmt.where(kb.id == base_id)
        if before_id is not None:
            stmt = stmt.where(self.model.id < before_id)
        if topic:
            stmt = stmt.where(
                or_(
                    self.model.title.icontains(topic, autoescape=True),
                    page.outline['topic'].astext.icontains(topic, autoescape=True),
                    page.outline['summary'].astext.icontains(topic, autoescape=True),
                    page.outline['topics'].contains([topic]),
                )
            )
        return (await db.execute(self._applicable(stmt, scope).order_by(self.model.id.desc()).limit(20))).tuples().all()

    async def count_by_base(self, db: AsyncSession, base_id: int) -> int:
        """统计当前库的有效文档数"""
        return (
            await db.scalar(
                select(func.count(self.model.id)).where(
                    self.model.deleted == 0, self.model.knowledge_base_id == base_id
                )
            )
            or 0
        )

    async def get_search_bases(
        self, db: AsyncSession, *, user_id: int, before_id: int | None, base_id: int | None
    ) -> Sequence[tuple[int, AIBuddyKnowledgeIndex | None, bool, str | None]]:
        """在分组可见性上下文中分页联查知识库和当前索引版本"""
        stmt = (
            select(
                AIBuddyKnowledgeBase.id,
                AIBuddyKnowledgeIndex,
                select(AIBuddyKnowledgePublication.id)
                .where(
                    AIBuddyKnowledgePublication.knowledge_base_id == AIBuddyKnowledgeBase.id,
                    AIBuddyKnowledgePublication.deleted == 0,
                )
                .exists(),
                AIBuddyKnowledgeStrategy.options['search'].astext,
            )
            .select_from(AIBuddyKnowledgeBase)
            .outerjoin(
                AIBuddyKnowledgeStrategy,
                and_(
                    AIBuddyKnowledgeStrategy.knowledge_base_id == AIBuddyKnowledgeBase.id,
                    AIBuddyKnowledgeStrategy.deleted == 0,
                ),
            )
            .outerjoin(
                AIBuddyKnowledgeIndex,
                and_(
                    AIBuddyKnowledgeIndex.knowledge_base_id == AIBuddyKnowledgeBase.id,
                    AIBuddyKnowledgeIndex.active.is_(True),
                    AIBuddyKnowledgeIndex.deleted == 0,
                ),
            )
            .where(AIBuddyKnowledgeBase.deleted == 0, AIBuddyKnowledgeBase.user_id.in_(visible_owner_ids(user_id)))
        )
        stmt = stmt.where(
            select(self.model.id)
            .where(
                self.model.knowledge_base_id == AIBuddyKnowledgeBase.id,
                self.model.user_id.in_(visible_owner_ids(user_id)),
                self.model.deleted == 0,
            )
            .exists()
        )
        if before_id is not None:
            stmt = stmt.where(AIBuddyKnowledgeBase.id < before_id)
        if base_id is not None:
            stmt = stmt.where(AIBuddyKnowledgeBase.id == base_id)
        return (await db.execute(stmt.order_by(AIBuddyKnowledgeBase.id.desc()).limit(128))).tuples().all()

    def _applicable(self, stmt: Select, scope: AIBuddyKnowledgeScope) -> Select:
        """两个检索阶段共用生效区间，未配置规则的资料按普通参考资料处理"""
        pub = AIBuddyKnowledgePublication
        return stmt.outerjoin(pub, and_(pub.knowledge_id == self.model.id, pub.deleted == 0)).where(
            or_(pub.id.is_(None), pub.status.in_(('published', 'reference'))),
            or_(pub.effective_from.is_(None), pub.effective_from <= scope.on),
            or_(pub.effective_until.is_(None), pub.effective_until >= scope.on),
            *(func.coalesce(pub.conditions[key].astext, value) == value for key, value in scope.conditions.items()),
        )

    async def get_search_documents(
        self, db: AsyncSession, *, user_id: int, ids: list[int], scope: AIBuddyKnowledgeScope
    ) -> Sequence[tuple[AIBuddyKnowledge, str | None, AIBuddyKnowledgePublication | None]]:
        """仅对候选文档联查权限和最新发布集合"""
        if not ids:
            return []
        owners = visible_owner_ids(user_id)
        stmt = (
            select(self.model, AIBuddyKnowledgeIndex.collection, AIBuddyKnowledgePublication)
            .select_from(self.model)
            .join(AIBuddyKnowledgeBase, self.model.knowledge_base_id == AIBuddyKnowledgeBase.id)
            .outerjoin(
                AIBuddyKnowledgeIndex,
                and_(
                    AIBuddyKnowledgeIndex.knowledge_base_id == AIBuddyKnowledgeBase.id,
                    AIBuddyKnowledgeIndex.active.is_(True),
                    AIBuddyKnowledgeIndex.deleted == 0,
                ),
            )
            .where(
                self.model.id.in_(ids),
                self.model.deleted == 0,
                self.model.user_id.in_(owners),
                AIBuddyKnowledgeBase.deleted == 0,
                AIBuddyKnowledgeBase.user_id.in_(owners),
            )
            .execution_options(populate_existing=True)
        )
        return (await db.execute(self._applicable(stmt, scope))).tuples().all()

    async def get_scoped_page(
        self,
        db: AsyncSession,
        *,
        user_id: int,
        base_ids: list[int],
        before_id: int | None,
        scope: AIBuddyKnowledgeScope,
    ) -> Sequence[tuple[int, int, int | None, str | None]]:
        """按日期和资料状态过滤后分页投影，避免把全库文档装入内存"""
        if not base_ids:
            return []
        stmt = select(self.model.id, self.model.knowledge_base_id, self.model.provider_id, self.model.model_id).where(
            self.model.deleted == 0,
            self.model.user_id.in_(visible_owner_ids(user_id)),
            self.model.knowledge_base_id.in_(base_ids),
        )
        if before_id is not None:
            stmt = stmt.where(self.model.id < before_id)
        return (
            (await db.execute(self._applicable(stmt, scope).order_by(self.model.id.desc()).limit(256))).tuples().all()
        )

    async def get_visible_select(
        self,
        db: AsyncSession,
        title: str | None = None,
        knowledge_base_id: int | None = None,
        *,
        user_id: int,
        is_superuser: bool = False,
    ) -> Select:
        """
        获取同时满足文档归属及知识库可见性的查询表达式

        :param db: 数据库会话
        :param title: 知识标题
        :param knowledge_base_id: 知识库 ID
        :param user_id: 当前用户 ID
        :param is_superuser: 是否为后台超级管理员
        :return:
        """
        statement = await self.get_select(title, knowledge_base_id)
        statement = statement.join(AIBuddyKnowledgeBase, self.model.knowledge_base_id == AIBuddyKnowledgeBase.id).where(
            AIBuddyKnowledgeBase.deleted == 0
        )
        if not is_superuser:
            owners = visible_owner_ids(user_id)
            statement = statement.where(self.model.user_id.in_(owners), AIBuddyKnowledgeBase.user_id.in_(owners))
        return statement

    async def get_visible(
        self,
        db: AsyncSession,
        pk: int,
        *,
        user_id: int,
        is_superuser: bool = False,
    ) -> AIBuddyKnowledge | None:
        """
        获取当前用户可见知识

        :param db: 数据库会话
        :param pk: 知识 ID
        :param user_id: 当前用户 ID
        :param is_superuser: 是否为后台超级管理员
        :return:
        """
        statement = await self.get_visible_select(db, user_id=user_id, is_superuser=is_superuser)
        with knowledge_visibility_context(user_id=user_id, is_superuser=is_superuser):
            return await db.scalar(statement.where(self.model.id == pk).execution_options(populate_existing=True))

    async def get_all_visible(
        self,
        db: AsyncSession,
        knowledge_base_id: int | None = None,
        *,
        user_id: int,
        is_superuser: bool = False,
    ) -> Sequence[AIBuddyKnowledge]:
        """
        获取当前用户可见知识文档

        :param db: 数据库会话
        :param knowledge_base_id: 知识库 ID
        :param user_id: 当前用户 ID
        :param is_superuser: 是否为后台超级管理员
        :return:
        """
        statement = await self.get_visible_select(
            db,
            knowledge_base_id=knowledge_base_id,
            user_id=user_id,
            is_superuser=is_superuser,
        )
        with knowledge_visibility_context(user_id=user_id, is_superuser=is_superuser):
            return (await db.scalars(statement.execution_options(populate_existing=True))).all()

    async def create_many(
        self, db: AsyncSession, user_id: int, objs: list[CreateAIBuddyKnowledgeParam]
    ) -> Sequence[AIBuddyKnowledge]:
        """按上传顺序创建一批知识，刷新主键供正文与源文件定位"""
        return await self.create_models(db, objs, user_id=user_id, flush=True)

    async def get_by_base_for_delete(self, db: AsyncSession, knowledge_base_id: int) -> Sequence[AIBuddyKnowledge]:
        """
        每次只读取指定知识库尚未删除的一批文档

        :param db: 数据库会话
        :param knowledge_base_id: 知识库 ID
        :return:
        """
        return await self.select_models_order(db, 'id', 'asc', knowledge_base_id=knowledge_base_id, deleted=0, limit=50)

    async def delete(self, db: AsyncSession, pks: Sequence[int]) -> int:
        """
        批量删除当前批次的知识

        :param db: 数据库会话
        :param pks: 知识 ID 列表
        :return:
        """
        if not pks:
            return 0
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


ai_buddy_knowledge_dao: CRUDAIBuddyKnowledge = CRUDAIBuddyKnowledge(AIBuddyKnowledge)
