import asyncio
import json

from collections.abc import Mapping
from hashlib import sha256
from itertools import batched
from typing import Any
from uuid import uuid4

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.common.exception import errors
from backend.common.log import log
from backend.database.redis import redis_client
from backend.plugin.ai_buddy.crud.crud_model import SYNC_BATCH_SIZE, ai_buddy_model_dao
from backend.plugin.ai_buddy.crud.crud_provider import ai_buddy_provider_dao
from backend.plugin.ai_buddy.enums import (
    MODEL_INPUT_MODALITIES,
    AIBuddyChatThinkingType,
    AIBuddyModelKind,
    AIBuddyModelModality,
)
from backend.plugin.ai_buddy.model import AIBuddyModel, AIBuddyProvider
from backend.plugin.ai_buddy.schema.model import AIBuddyThinkingPolicy, CreateAIBuddyModelParam, UpdateAIBuddyModelParam
from backend.plugin.ai_buddy.schema.model_architecture import (
    AIBuddyModelArchitectureComparison,
    AIBuddyModelArchitectureSyncParam,
    GetAIBuddyModelArchitectureCandidateDetail,
    GetAIBuddyModelArchitectureChangeDetail,
    GetAIBuddyModelArchitectureDetail,
    GetAIBuddyModelArchitectureItemDetail,
    GetAIBuddyModelArchitecturePreviewDetail,
    GetAIBuddyModelArchitectureSyncDetail,
    GetAIBuddyModelArchitectureSyncSkippedDetail,
)
from backend.plugin.ai_buddy.utils.model_catalog import validate_model_binding
from backend.plugin.ai_buddy.utils.models_dev import (
    CATALOG_KEY,
    Catalog,
    CatalogModel,
    get_catalog,
)
from backend.plugin.ai_buddy.utils.ownership import SYSTEM_OWNER_USER_ID

_PREVIEW_PREFIX = 'fba:ai_buddy:model_capabilities'
_FIELDS = ('kind', 'capabilities', 'input_modalities', 'thinking_policy', 'context_window', 'max_output_tokens')


def _snapshot(model: AIBuddyModel, provider: AIBuddyProvider) -> str:
    """比对模型身份、能力、来源和启用状态，预览不保存密钥"""
    state = [
        provider.id,
        provider.type,
        provider.api_host,
        provider.status,
        model.model_id,
        model.status,
        model.architecture_baseline,
        *(getattr(model, field) for field in _FIELDS),
    ]
    return sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def _model_kind(data: dict[str, Any], output: object) -> AIBuddyModelKind | None:
    """优先读取明确的类型，混合文本和图片输出不代表独立生图接口"""
    declared = data.get('type')
    if declared is None:
        return AIBuddyModelKind.image if output == ['image'] else None
    kind = AIBuddyModelKind(declared)
    if kind == AIBuddyModelKind.image and isinstance(output, list) and 'text' in output:
        return None
    return kind


class AIBuddyModelArchitectureService:
    """模型能力补全、变更预览和受控更新"""

    @staticmethod
    def _build_suggestion(*, data: dict[str, Any], current_kind: AIBuddyModelKind) -> GetAIBuddyModelArchitectureDetail:
        """
        将模型目录条目转换为当前供应商支持的架构建议

        :param data: 模型目录条目
        :param current_kind: 当前模型类型
        :return:
        """
        modalities = data.get('modalities')
        output = modalities.get('output') if isinstance(modalities, dict) else None
        kind = _model_kind(data, output)
        effective_kind = kind or current_kind
        raw_inputs = modalities.get('input') if isinstance(modalities, dict) else None
        input_modalities = None
        if isinstance(raw_inputs, list) and 'text' in raw_inputs:
            allowed = MODEL_INPUT_MODALITIES[effective_kind]
            input_modalities = [item for item in AIBuddyModelModality if item in raw_inputs and item in allowed]
        chat_supported = effective_kind == AIBuddyModelKind.chat
        tools = data.get('tool_call') if chat_supported else None
        thinking = data.get('reasoning') if chat_supported else None
        thinking_policy = None
        options = data.get('reasoning_options')
        if thinking is True and isinstance(options, list):
            levels: list[AIBuddyChatThinkingType] = []
            can_disable = any(isinstance(option, dict) and option.get('type') == 'toggle' for option in options)
            for option in options:
                if not isinstance(option, dict) or option.get('type') != 'effort':
                    continue
                values = option.get('values')
                if not isinstance(values, list):
                    continue
                can_disable = can_disable or 'none' in values or 'off' in values
                for value in values:
                    if (
                        isinstance(value, str)
                        and value in AIBuddyChatThinkingType._value2member_map_
                        and value != 'off'
                    ):
                        level = AIBuddyChatThinkingType(value)
                        if level not in levels:
                            levels.append(level)
            if levels or can_disable:
                thinking_policy = AIBuddyThinkingPolicy(levels=levels, can_disable=can_disable)
        limit = data.get('limit')
        limit = limit if isinstance(limit, dict) else {}
        context_window = limit.get('context')
        max_output_tokens = limit.get('output')

        return GetAIBuddyModelArchitectureDetail(
            source='models.dev',
            last_updated=data.get('last_updated') if isinstance(data.get('last_updated'), str) else None,
            kind=kind,
            input_modalities=input_modalities,
            tools=tools if isinstance(tools, bool) else None,
            thinking=thinking if isinstance(thinking, bool) else None,
            thinking_policy=thinking_policy,
            context_window=context_window
            if type(context_window) is int and 0 < context_window <= 2_147_483_647
            else None,
            max_output_tokens=max_output_tokens
            if type(max_output_tokens) is int and 0 < max_output_tokens <= 2_147_483_647
            else None,
        )

    def _suggest_values(
        self,
        *,
        entry: CatalogModel,
        provider: AIBuddyProvider,
        model: AIBuddyModel | CreateAIBuddyModelParam,
    ) -> dict[str, Any]:
        """根据当前模型合并目录明确声明的能力，缺失的属性保持原值"""
        current_kind = AIBuddyModelKind(model.kind)
        suggestion = self._build_suggestion(
            data=entry.data,
            current_kind=current_kind,
        )
        kind = suggestion.kind or current_kind
        validate_model_binding(kind=kind, provider_type=provider.type)
        values = suggestion.model_dump(
            mode='json', exclude={'source', 'last_updated', 'tools', 'thinking'}, exclude_none=True
        )
        if kind != current_kind:
            values.update(capabilities=[], thinking_policy=None)
            if model.input_modalities is not None and 'input_modalities' not in values:
                values['input_modalities'] = [m for m in model.input_modalities if m in MODEL_INPUT_MODALITIES[kind]]
        if kind != AIBuddyModelKind.chat:
            return values

        flags = {'tools': suggestion.tools, 'thinking': suggestion.thinking}
        if any(flag is not None for flag in flags.values()):
            values['capabilities'] = [
                name for name, flag in flags.items() if (name in model.capabilities if flag is None else flag)
            ]
        if suggestion.thinking is False:
            values['thinking_policy'] = None
        elif suggestion.thinking_policy and model.thinking_policy:
            policy = model.thinking_policy
            default = policy.get('default_level') if isinstance(policy, dict) else policy.default_level
            if default in values['thinking_policy']['levels']:
                values['thinking_policy']['default_level'] = default
        return values

    @staticmethod
    def prepare_edit(*, model: AIBuddyModel, obj: UpdateAIBuddyModelParam) -> dict[str, Any]:
        """切换模型身份时清除旧基线，记录手动清空的值以区分从未设置的字段"""
        values = obj.model_dump(mode='json', exclude_unset=True)
        identity_changed = (model.provider_id, model.model_id, model.kind) != (obj.provider_id, obj.model_id, obj.kind)
        baseline = {} if identity_changed else dict(model.architecture_baseline or {})
        cleared = set(baseline.get('_cleared', []))
        for key in _FIELDS:
            if key in values and values[key] != getattr(model, key):
                if values[key] is None:
                    cleared.add(key)
                else:
                    cleared.discard(key)
        if cleared:
            baseline['_cleared'] = sorted(cleared)
        else:
            baseline.pop('_cleared', None)
        if baseline != (model.architecture_baseline or {}):
            values['architecture_baseline'] = baseline or None
        return values

    async def fill_new_models(
        self,
        *,
        providers: Mapping[int, AIBuddyProvider],
        items: list[CreateAIBuddyModelParam],
        imported: bool = False,
    ) -> list[dict[str, Any]]:
        """新建只填空缺，批量导入共用一次获取，目录暂不可用时仍可创建"""
        try:
            async with asyncio.timeout(3):
                catalog = await get_catalog()
        except (errors.RequestError, RedisError, TimeoutError):
            log.warning('模型目录暂不可用，保留创建时提交的模型参数')
            return [{} for _ in items]

        baselines = []
        for item in items:
            provider = providers[item.provider_id]
            baseline: dict[str, Any] = {}
            baselines.append(baseline)
            try:
                entries, trusted = catalog.match(
                    provider_type=provider.type, api_host=provider.api_host, model_id=item.model_id
                )
                if not trusted:
                    continue
                suggested = self._suggest_values(entry=entries[0], provider=provider, model=item)
                if suggested.get('kind', item.kind) != item.kind:
                    continue
                optional = ['input_modalities', 'context_window', 'max_output_tokens', 'thinking_policy']
                if imported or 'capabilities' not in item.model_fields_set:
                    optional.append('capabilities')
                baseline.update({
                    key: suggested[key] for key in optional if not getattr(item, key) and suggested.get(key)
                })
                if (
                    'thinking' not in baseline.get('capabilities', item.capabilities)
                    or 'thinking_policy' in item.model_fields_set
                ):
                    baseline.pop('thinking_policy', None)
                if baseline:
                    validated = CreateAIBuddyModelParam.model_validate({**item.model_dump(), **baseline})
                    for key in baseline:
                        setattr(item, key, getattr(validated, key))
            except (ValueError, errors.RequestError):
                baseline.clear()
        return baselines

    def _compare(
        self,
        *,
        catalog: Catalog | None,
        model: AIBuddyModel,
        provider: AIBuddyProvider,
    ) -> GetAIBuddyModelArchitectureItemDetail:
        """比较目录建议与上次同步值，既有配置来源不明时按人工值保护"""
        item = GetAIBuddyModelArchitectureItemDetail(
            id=model.id,
            provider_name=provider.name,
            model_id=model.model_id,
            status='skipped',
        )
        if not provider.status or not model.status or catalog is None:
            item.reasons.append('disabled')
            return item
        try:
            entries, trusted = catalog.match(
                provider_type=provider.type, api_host=provider.api_host, model_id=model.model_id
            )
        except ValueError:
            item.reasons.append('invalid')
            return item
        if not entries:
            item.reasons.append('notFound')
        elif len(entries) == 1:
            self._compare_entry(entry=entries[0], trusted=trusted, provider=provider, model=model, item=item)
        else:
            item.status = 'review'
            for entry in entries:
                canonical = entry.data.get('canonical_model_id')
                candidate = GetAIBuddyModelArchitectureCandidateDetail(
                    candidate_id=uuid4().hex,
                    model_id=canonical if isinstance(canonical, str) and canonical else entry.model_id,
                    status='skipped',
                )
                self._compare_entry(entry=entry, trusted=False, provider=provider, model=model, item=candidate)
                item.candidates.append(candidate)
        return item

    def _compare_entry(
        self,
        *,
        entry: CatalogModel,
        trusted: bool,
        model: AIBuddyModel,
        provider: AIBuddyProvider,
        item: AIBuddyModelArchitectureComparison,
    ) -> None:
        """独立校验各版本与本地配置的差异，单个不兼容的版本不影响其他候选"""
        item.source = entry.source
        try:
            values = self._suggest_values(entry=entry, provider=provider, model=model)
            if not values:
                item.reasons.append('missing')
                return
            current = {key: getattr(model, key) for key in _FIELDS}
            UpdateAIBuddyModelParam.model_validate({
                'provider_id': model.provider_id,
                'model_id': model.model_id,
                'status': model.status,
                **current,
                **values,
            })
        except (ValueError, errors.RequestError):
            item.reasons.append('invalid')
            return

        baseline = model.architecture_baseline or {}
        item.changes = [
            GetAIBuddyModelArchitectureChangeDetail(
                field=field,
                before=current[field],
                after=after,
                manual=current[field] != baseline.get(field) or field in baseline.get('_cleared', ()),
            )
            for field, after in values.items()
            if current[field] != after
        ]
        if not item.changes:
            item.status = 'unchanged'
            return
        if not trusted:
            item.reasons.append('indirect')
        if any(change.field == 'kind' for change in item.changes):
            item.reasons.append('kind')
        if any(change.manual and change.field != 'kind' for change in item.changes):
            item.reasons.append('manual')
        item.status = 'review' if item.reasons else 'update'

    @staticmethod
    def _prepare_changes(*, item: GetAIBuddyModelArchitectureItemDetail, references: list[str]) -> dict[str, Any]:
        """按候选检查类型变更的业务引用，仅缓存可以提交的差异"""
        if references:
            for option in item.candidates or [item]:
                if 'kind' in option.reasons:
                    option.status = 'blocked'
                    option.reasons.extend(references)
        if not item.candidates:
            return {'values': {change.field: change.after for change in item.changes}}
        choices = {
            option.candidate_id: {change.field: change.after for change in option.changes}
            for option in item.candidates
            if option.status == 'review'
        }
        if not choices:
            statuses = {option.status for option in item.candidates}
            if statuses == {'unchanged'}:
                item.status = 'unchanged'
            else:
                item.status = 'blocked' if 'blocked' in statuses else 'skipped'
                item.reasons = list(dict.fromkeys(reason for option in item.candidates for reason in option.reasons))
        return {'choices': choices}

    async def _collect(
        self,
        *,
        db: AsyncSession,
        owner_id: int,
        provider_id: int | None,
    ) -> tuple[GetAIBuddyModelArchitecturePreviewDetail, dict[int, dict[str, Any]]]:
        """按归属逐批生成差异，不把模型密钥或完整配置交给前端"""
        catalog = None
        if provider_id is not None:
            provider = await ai_buddy_provider_dao.get(db, provider_id)
            if not provider or provider.user_id != owner_id:
                raise errors.NotFoundError(msg='平台供应商不存在')
        preview = GetAIBuddyModelArchitecturePreviewDetail()
        updates: dict[int, dict[str, Any]] = {}
        after_id = 0
        while rows := await ai_buddy_model_dao.get_sync_models(
            db, owner_id=owner_id, provider_id=provider_id, after_id=after_id
        ):
            if catalog is None and any(model.status and provider.status for model, provider in rows):
                catalog = await get_catalog()
                preview.catalog_version = catalog.version
            items = [self._compare(catalog=catalog, model=model, provider=provider) for model, provider in rows]
            refs = await ai_buddy_model_dao.get_type_references(
                db,
                {
                    (model.provider_id, model.model_id)
                    for (model, _), item in zip(rows, items, strict=True)
                    if any('kind' in option.reasons for option in item.candidates or [item])
                },
            )
            for (model, provider), item in zip(rows, items, strict=True):
                changes = self._prepare_changes(item=item, references=refs.get((provider.id, model.model_id), []))
                if item.status == 'unchanged':
                    preview.unchanged += 1
                    continue
                preview.items.append(item)
                if item.status in ('skipped', 'blocked'):
                    continue
                updates[model.id] = {
                    'snapshot': _snapshot(model, provider),
                    'review': item.status == 'review',
                    **changes,
                }
            after_id = rows[-1][0].id
            if len(rows) < SYNC_BATCH_SIZE:
                break
        return preview, updates

    async def preview(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        provider_id: int | None,
    ) -> GetAIBuddyModelArchitecturePreviewDetail:
        """保存十分钟有效的操作者专属变更计划"""
        result, updates = await self._collect(db=db, owner_id=SYSTEM_OWNER_USER_ID, provider_id=provider_id)
        if updates:
            result.preview_id = uuid4()
            await redis_client.set(
                f'{_PREVIEW_PREFIX}:{user_id}:{result.preview_id}',
                json.dumps({'catalog': result.catalog_version, 'updates': updates}, ensure_ascii=False),
                ex=600,
            )
        return result

    async def apply(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        obj: AIBuddyModelArchitectureSyncParam,
    ) -> GetAIBuddyModelArchitectureSyncDetail:
        """核对已选模型与风险确认，消费一次性预览后按批提交"""
        key = f'{_PREVIEW_PREFIX}:{user_id}:{obj.preview_id}'
        raw = await redis_client.getdel(key)
        if not raw:
            raise errors.ConflictError(msg='预览已失效或已提交，请重新预览')
        plan = json.loads(raw)
        if await redis_client.hget(CATALOG_KEY, 'version') != plan['catalog']:
            raise errors.ConflictError(msg='模型目录已更新，请重新预览')
        selected = set(obj.model_ids)
        if len(selected) != len(obj.model_ids) or any(str(pk) not in plan['updates'] for pk in selected):
            raise errors.RequestError(msg='选择的模型不在本次可更新范围内')
        updates = {pk: plan['updates'][str(pk)] for pk in selected}
        if set(obj.confirmed_ids) != {pk for pk, change in updates.items() if change['review']}:
            raise errors.RequestError(msg='请单独确认需要复核的模型')
        if obj.candidate_ids.keys() != {pk for pk, change in updates.items() if 'choices' in change}:
            raise errors.RequestError(msg='请为每个有多个版本的已选模型指定目录版本')
        for pk, candidate_id in obj.candidate_ids.items():
            choices = updates[pk].pop('choices')
            if candidate_id not in choices:
                raise errors.RequestError(msg='所选版本不在本次预览的可更新范围内')
            updates[pk]['values'] = choices[candidate_id]
        count = await self._apply(db=db, owner_id=SYSTEM_OWNER_USER_ID, updates=updates)
        return GetAIBuddyModelArchitectureSyncDetail(updated_count=count)

    async def sync_user(
        self,
        *,
        db: AsyncSession,
        user_id: int,
    ) -> GetAIBuddyModelArchitectureSyncDetail:
        """个人端仅自动应用可靠来源的无冲突变化"""
        result, updates = await self._collect(db=db, owner_id=user_id, provider_id=None)
        eligible = {pk: change for pk, change in updates.items() if not change['review']}
        count = await self._apply(db=db, owner_id=user_id, updates=eligible)
        return GetAIBuddyModelArchitectureSyncDetail(
            updated_count=count,
            skipped=[
                GetAIBuddyModelArchitectureSyncSkippedDetail(
                    id=item.id,
                    model_id=item.model_id,
                    reason='未找到可靠的模型目录信息或模型已停用'
                    if item.status == 'skipped'
                    else '已保留现有配置，请手动核对模型能力',
                )
                for item in result.items
                if item.status != 'update'
            ],
        )

    @staticmethod
    async def _apply(*, db: AsyncSession, owner_id: int, updates: dict[int, dict[str, Any]]) -> int:
        """事务内锁定模型并复核绑定，避免覆盖预览后的修改"""
        count = 0
        for batch in batched(sorted(updates), SYNC_BATCH_SIZE):
            rows = await ai_buddy_model_dao.get_sync_models(db, owner_id=owner_id, model_ids=batch)
            if len(rows) != len(batch):
                raise errors.ConflictError(msg='模型已删除或归属发生变化，请重新预览')
            refs = await ai_buddy_model_dao.get_type_references(
                db, {(model.provider_id, model.model_id) for model, _ in rows if 'kind' in updates[model.id]['values']}
            )
            if refs:
                raise errors.ConflictError(msg='模型已有业务绑定，无法直接变更类型，请重新预览')
            payloads = []
            for model, provider in rows:
                change = updates[model.id]
                if change['snapshot'] != _snapshot(model, provider):
                    raise errors.ConflictError(msg='模型配置已发生变化，请重新预览')
                values = change['values']
                baseline = {**(model.architecture_baseline or {}), **values}
                cleared = set(baseline.pop('_cleared', ())).difference(values)
                if cleared:
                    baseline['_cleared'] = sorted(cleared)
                payloads.append({'id': model.id, **values, 'architecture_baseline': baseline})
            count += await ai_buddy_model_dao.update_architecture(db, payloads)
        return count


ai_buddy_model_architecture_service: AIBuddyModelArchitectureService = AIBuddyModelArchitectureService()
