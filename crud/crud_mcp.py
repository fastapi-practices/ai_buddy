from collections.abc import Sequence
from itertools import batched

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.enums import AIBuddyMcpType
from backend.plugin.ai_buddy.model import AIBuddyMcp
from backend.plugin.ai_buddy.schema.mcp import CreateAIBuddyMcpParam, UpdateAIBuddyMcpParam, UpdateAIBuddyMcpToolsParam
from backend.plugin.ai_buddy.utils.ownership import SYSTEM_OWNER_USER_ID, visible_owner_ids
from backend.utils.timezone import timezone


class CRUDAIBuddyMcp(CRUDPlus[AIBuddyMcp]):
    """AI MCP 数据库操作类"""

    async def get(self, db: AsyncSession, pk: int, user_id: int | None = None) -> AIBuddyMcp | None:
        """
        获取 MCP

        :param db: 数据库会话
        :param pk: MCP ID
        :param user_id: 用户 ID，空则不限制归属
        :return:
        """
        mcp = await self.select_model(db, pk, deleted=0)
        if mcp is None or mcp.type == AIBuddyMcpType.stdio:
            return None
        if user_id is not None and mcp.user_id not in set(visible_owner_ids(user_id)):
            return None
        return mcp

    def _available_select(self, user_id: int) -> Select:
        """只允许通过服务端访问已启用的远程 MCP"""
        model = self.model
        return select(model).where(
            model.user_id.in_(visible_owner_ids(user_id)),
            model.deleted == 0,
            model.enabled.is_(True),
            model.type.in_((AIBuddyMcpType.sse, AIBuddyMcpType.streamable_http)),
            func.length(func.trim(model.url)) > 0,
        )

    async def get_by_ids(self, db: AsyncSession, pks: list[int], user_id: int) -> Sequence[AIBuddyMcp]:
        """
        获取指定 MCP 列表，包含当前用户与预设

        :param db: 数据库会话
        :param pks: MCP ID 列表
        :param user_id: 用户 ID
        :return:
        """
        stmt = self._available_select(user_id)
        ids = dict.fromkeys(pks)
        mcps: dict[int, AIBuddyMcp] = {}
        for batch in batched(ids, 200):
            rows = await db.scalars(stmt.where(self.model.id.in_(batch)))
            mcps.update((item.id, item) for item in rows)
        return [mcps[pk] for pk in ids if pk in mcps]

    async def get_available_ids(self, db: AsyncSession, pks: set[int], user_id: int) -> set[int]:
        """批量过滤专家模板引用，仅查询当前用户可用的 MCP ID"""
        stmt = self._available_select(user_id).with_only_columns(self.model.id)
        ids: set[int] = set()
        for batch in batched(pks, 200):
            ids.update(await db.scalars(stmt.where(self.model.id.in_(batch))))
        return ids

    async def get_by_name(self, db: AsyncSession, name: str, user_id: int) -> AIBuddyMcp | None:
        """
        通过名称获取 MCP

        :param db: 数据库会话
        :param name: MCP 名称
        :param user_id: 用户 ID
        :return:
        """
        return await self.select_model_by_column(db, name=name, user_id=user_id, deleted=0)

    async def get_existing_names(self, db: AsyncSession, user_id: int, names: set[str]) -> set[str]:
        """
        导入前分批查询当前用户已有的 MCP 名称

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param names: 待导入名称
        :return:
        """
        existing: set[str] = set()
        for batch in batched(names, 200):
            stmt = select(self.model.name).where(
                self.model.user_id == user_id, self.model.name.in_(batch), self.model.deleted == 0
            )
            existing.update(await db.scalars(stmt))
        return existing

    async def get_select(self, user_id: int | None, name: str | None, type: int | None) -> Select:
        """
        获取 MCP 列表查询表达式

        :param user_id: 用户 ID，空则不限制归属
        :param name: MCP 名称
        :param type: MCP 类型
        :return:
        """
        stmt = (
            select(self.model).where(self.model.deleted == 0, self.model.type != AIBuddyMcpType.stdio)
            if user_id is None
            else self._available_select(user_id)
        )
        if name is not None:
            stmt = stmt.where(self.model.name.icontains(name, autoescape=True))
        if type is not None:
            stmt = stmt.where(self.model.type == type)
        return stmt.order_by(self.model.sort.asc(), self.model.id.desc())

    async def get_all(self, db: AsyncSession, user_id: int) -> Sequence[AIBuddyMcp]:
        """
        获取所有 MCP，包含当前用户与预设

        :param db: 数据库会话
        :param user_id: 用户 ID
        :return:
        """
        stmt = self._available_select(user_id)
        return (await db.scalars(stmt.order_by(self.model.sort.asc(), self.model.id.desc()))).all()

    async def create(self, db: AsyncSession, obj: CreateAIBuddyMcpParam, user_id: int) -> AIBuddyMcp:
        """保存单个服务并返回带主键的实例"""
        return await self.create_model(db, obj, user_id=user_id, flush=True)

    async def create_many(self, db: AsyncSession, objs: Sequence[CreateAIBuddyMcpParam], user_id: int) -> None:
        """
        分批创建 MCP

        :param db: 数据库会话
        :param objs: 已校验的 MCP 参数
        :param user_id: 用户 ID
        :return:
        """
        for batch in batched(objs, 200):
            await self.create_models(db, batch, user_id=user_id, flush=True)

    async def update(self, db: AsyncSession, pk: int, obj: UpdateAIBuddyMcpParam, user_id: int) -> int:
        """
        更新 MCP

        :param db: 数据库会话
        :param pk: MCP ID
        :param obj: 更新 MCP 参数
        :param user_id: 用户 ID
        :return:
        """
        return await self.update_model_by_column(db, obj, id=pk, user_id=user_id, deleted=0)

    async def update_tools(self, db: AsyncSession, pk: int, obj: UpdateAIBuddyMcpToolsParam) -> int:
        """独立更新内置服务工具权限，避免覆盖并发修改的连接配置"""
        return await self.update_model_by_column(db, obj, id=pk, user_id=SYSTEM_OWNER_USER_ID, deleted=0)

    async def delete(self, db: AsyncSession, pk: int, user_id: int) -> int:
        """
        删除 MCP

        :param db: 数据库会话
        :param pk: MCP ID
        :param user_id: 用户 ID
        :return:
        """
        return await self.delete_model_by_column(
            db,
            logical_deletion=True,
            deleted_flag_column='deleted',
            deleted_flag_value=self.model.id,
            deleted_at_column='deleted_time',
            deleted_at_factory=timezone.now(),
            id=pk,
            user_id=user_id,
            deleted=0,
        )


ai_buddy_mcp_dao: CRUDAIBuddyMcp = CRUDAIBuddyMcp(AIBuddyMcp)
