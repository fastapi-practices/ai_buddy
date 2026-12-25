from typing import Annotated

from pydantic import PlainSerializer

from backend.common.enums import PrimaryKeyType
from backend.core.conf import settings


def serialize_resource_id(value: int) -> str | int:
    """关联 ID 与详情主键使用相同的返回类型，避免雪花 ID 在客户端丢失精度"""
    return str(value) if PrimaryKeyType.snowflake == settings.DATABASE_PK_MODE else value


type AIBuddyResourceId = Annotated[int, PlainSerializer(serialize_resource_id)]
