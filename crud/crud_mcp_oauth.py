from collections.abc import Sequence
from itertools import batched
from typing import Any

from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy_crud_plus import CRUDPlus

from backend.plugin.ai_buddy.crud.helpers import orm_values
from backend.plugin.ai_buddy.model.mcp import AIBuddyMcp
from backend.plugin.ai_buddy.model.mcp_oauth import AIBuddyMcpOauth
from backend.plugin.ai_buddy.model.mcp_oauth_config import AIBuddyMcpOauthConfig


class CRUDAIBuddyMcpOauth(CRUDPlus[AIBuddyMcpOauth]):
    """AI MCP 用户 OAuth 授权令牌数据库操作类"""

    async def get(self, db: AsyncSession, user_id: int, mcp_id: int) -> AIBuddyMcpOauth | None:
        """
        查询当前用户的授权连接

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param mcp_id: MCP ID
        :return:
        """
        return await self.select_model_by_column(db, user_id=user_id, mcp_id=mcp_id, deleted=0)

    async def get_connections(
        self, db: AsyncSession, user_id: int, mcp_ids: Sequence[int]
    ) -> dict[int, tuple[AIBuddyMcpOauthConfig, AIBuddyMcpOauth | None]]:
        """
        批量查询已启用的平台配置与当前用户的连接，保留尚未授权的配置

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param mcp_ids: 已校验可用的 MCP ID
        :return:
        """
        if not mcp_ids:
            return {}
        config = AIBuddyMcpOauthConfig
        stmt = (
            select(config, self.model)
            .outerjoin(
                self.model,
                and_(self.model.mcp_id == config.mcp_id, self.model.user_id == user_id, self.model.deleted == 0),
            )
            .where(config.deleted == 0, config.enabled.is_(True))
        )
        result = {}
        for batch in batched(dict.fromkeys(mcp_ids), 200):
            rows = await db.execute(stmt.where(config.mcp_id.in_(batch)))
            result.update({item.mcp_id: (item, connection) for item, connection in rows})
        return result

    async def create(self, db: AsyncSession, obj: AIBuddyMcpOauth) -> None:
        """
        创建用户授权连接

        :param db: 数据库会话
        :param obj: 连接对象
        :return:
        """
        await self.bulk_create_models(db, [orm_values(obj)], flush=True)

    async def update(self, db: AsyncSession, user_id: int, mcp_id: int, generation: str, values: dict[str, Any]) -> int:
        """
        仅更新仍匹配配置版本的凭据，防止旧回调覆盖断开操作

        :param db: 数据库会话
        :param user_id: 用户 ID
        :param mcp_id: MCP ID
        :param generation: 原始配置版本
        :param values: 新值
        :return:
        """
        return await self.update_model_by_column(
            db, values, user_id=user_id, mcp_id=mcp_id, generation=generation, deleted=0
        )

    async def invalidate(self, db: AsyncSession, mcp_id: int, generation: str) -> int:
        """
        平台配置或 MCP 定义变更后使所有个人授权失效

        :param db: 数据库会话
        :param mcp_id: MCP ID
        :param generation: 新连接版本
        :return:
        """
        return await self.update_model_by_column(
            db,
            {'generation': generation, 'enabled': False, 'tokens_ciphertext': None, 'expires_time': None},
            allow_multiple=True,
            mcp_id=mcp_id,
            deleted=0,
        )

    async def save_tokens(self, db: AsyncSession, row: AIBuddyMcpOauth, values: dict[str, Any]) -> int:
        """
        只为仍有效的 MCP、平台配置和个人连接写入令牌

        :param db: 数据库会话
        :param row: 原始连接版本
        :param values: 新令牌与到期时间
        :return:
        """
        config_exists = (
            select(AIBuddyMcpOauthConfig.id)
            .where(
                AIBuddyMcpOauthConfig.mcp_id == row.mcp_id,
                AIBuddyMcpOauthConfig.generation == row.config_generation,
                AIBuddyMcpOauthConfig.server_url == row.server_url,
                AIBuddyMcpOauthConfig.enabled.is_(True),
                AIBuddyMcpOauthConfig.deleted == 0,
            )
            .exists()
        )
        mcp_exists = (
            select(AIBuddyMcp.id)
            .where(
                AIBuddyMcp.id == row.mcp_id,
                AIBuddyMcp.url == row.server_url,
                AIBuddyMcp.type != 0,
                AIBuddyMcp.user_id == 0,
                AIBuddyMcp.deleted == 0,
            )
            .exists()
        )
        updated_id = await db.scalar(
            update(self.model)
            .where(
                self.model.user_id == row.user_id,
                self.model.mcp_id == row.mcp_id,
                self.model.generation == row.generation,
                self.model.config_generation == row.config_generation,
                self.model.enabled.is_(True),
                self.model.deleted == 0,
                config_exists,
                mcp_exists,
            )
            .values(**values)
            .returning(self.model.id)
        )
        return int(updated_id is not None)


ai_buddy_mcp_oauth_dao: CRUDAIBuddyMcpOauth = CRUDAIBuddyMcpOauth(AIBuddyMcpOauth)
