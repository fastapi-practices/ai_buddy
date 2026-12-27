from fastapi import APIRouter, Depends
from redis_fastapi import cache_evict

from backend.common.response.response_schema import ResponseModel, ResponseSchemaModel, response_base
from backend.common.security.jwt import DependsJwtAuth
from backend.common.security.permission import RequestPermission
from backend.common.security.rbac import DependsRBAC
from backend.database.db import CurrentSession, CurrentSessionTransaction
from backend.plugin.ai_buddy.schema.web_search import (
    GetAIBuddyWebSearchAvailabilityDetail,
    GetAIBuddyWebSearchSettingsDetail,
    UpdateAIBuddyWebSearchParam,
)
from backend.plugin.ai_buddy.service.web_search_service import ai_buddy_web_search_service

router = APIRouter()


@router.get('', summary='获取联网搜索可用性', dependencies=[DependsJwtAuth])
async def get_ai_buddy_web_search_availability(
    db: CurrentSession,
) -> ResponseSchemaModel[GetAIBuddyWebSearchAvailabilityDetail]:
    data = await ai_buddy_web_search_service.get_availability(db=db)
    return response_base.success(data=data)


@router.get(
    '/settings',
    summary='获取联网搜索策略与当日用量',
    dependencies=[Depends(RequestPermission('sys:config:edit')), DependsRBAC],
)
async def get_ai_buddy_web_search_settings(
    db: CurrentSession,
) -> ResponseSchemaModel[GetAIBuddyWebSearchSettingsDetail]:
    data = await ai_buddy_web_search_service.get_settings(db=db)
    return response_base.success(data=data)


@router.put(
    '/settings',
    summary='更新联网搜索策略与供应商',
    dependencies=[
        Depends(RequestPermission('sys:config:edit')),
        DependsRBAC,
        Depends(cache_evict(eviction_group='config'), scope='function'),
    ],
)
async def update_ai_buddy_web_search_settings(
    db: CurrentSessionTransaction, obj: UpdateAIBuddyWebSearchParam
) -> ResponseModel:
    await ai_buddy_web_search_service.update_settings(db=db, obj=obj)
    return response_base.success()
