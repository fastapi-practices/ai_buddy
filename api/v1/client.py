from fastapi import APIRouter, Request

from backend.common.response.response_schema import ResponseSchemaModel, response_base
from backend.common.security.jwt import DependsJwtAuth
from backend.plugin.ai_buddy.schema.client import GetAIBuddyClientOptionDetail

router = APIRouter()


@router.get('', summary='获取 AI Buddy 客户端可用功能', dependencies=[DependsJwtAuth])
async def get_ai_buddy_client_options(request: Request) -> ResponseSchemaModel[GetAIBuddyClientOptionDetail]:
    return response_base.success(data=request.app.state.ai_buddy_client_options)
