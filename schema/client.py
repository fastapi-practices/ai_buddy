from pydantic import Field

from backend.common.schema import SchemaBase


class GetAIBuddyClientOptionDetail(SchemaBase):
    """AI Buddy 客户端可用功能"""

    billing: bool = Field(False, description='是否提供用量与计费功能')
