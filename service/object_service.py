import asyncio

from collections.abc import Sequence
from datetime import timedelta
from itertools import batched, starmap
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.common.enums import StatusType
from backend.common.exception import errors
from backend.common.log import log
from backend.core.conf import settings
from backend.plugin.ai_buddy.crud.crud_object import ai_buddy_object_dao
from backend.plugin.ai_buddy.crud.crud_object_audit import ai_buddy_object_audit_dao
from backend.plugin.ai_buddy.crud.crud_object_ref import ai_buddy_object_ref_dao
from backend.plugin.ai_buddy.enums import (
    AIBuddyObjectAuditAction,
    AIBuddyObjectAvailability,
    AIBuddyObjectKind,
    AIBuddyObjectLocation,
    AIBuddyObjectState,
    AIBuddyQueryLimit,
)
from backend.plugin.ai_buddy.model.knowledge import AIBuddyKnowledge
from backend.plugin.ai_buddy.model.knowledge_page import AIBuddyKnowledgePage
from backend.plugin.ai_buddy.model.object import AIBuddyObject
from backend.plugin.ai_buddy.model.object_audit import AIBuddyObjectAudit
from backend.plugin.ai_buddy.schema.object import (
    AIBuddyObjectGarbageCollectParam,
    GetAIBuddyObjectEchoDetail,
    GetAIBuddyObjectGarbageCollectDetail,
)
from backend.plugin.s3.crud.crud_storage import s3_storage_dao
from backend.plugin.s3.utils.file_ops import delete_object, get_bytes, get_operator, remove_prefix
from backend.plugin.s3.utils.text_store import require_storage
from backend.utils.timezone import timezone

_OBJECT_BATCH_SIZE = 200
_TEXT_READ_CONCURRENCY = 8
# 没有持有者的临时对象保留更短，其余使用 AI_BUDDY_OBJECT_GC_GRACE_HOURS
_RETENTION_HOURS = {'tool_output': 6, 'attachment': 24}


class AIBuddyObjectService:
    """AI 统一对象服务类，统一管理附件、产物、工作区文件等对象的位置、引用与回收"""

    @staticmethod
    async def get(*, db: AsyncSession, pk: int, user_id: int) -> AIBuddyObject:
        """
        获取当前用户的对象

        :param db: 数据库会话
        :param pk: 对象 ID
        :param user_id: 用户 ID
        :return:
        """
        obj = await ai_buddy_object_dao.get_owned(db, pk, user_id)
        if obj is None:
            raise errors.NotFoundError(msg='对象不存在')
        return obj

    @staticmethod
    async def get_audits(*, db: AsyncSession, pk: int, user_id: int) -> Sequence[AIBuddyObjectAudit]:
        """
        获取对象审计记录

        :param db: 数据库会话
        :param pk: 对象 ID
        :param user_id: 用户 ID
        :return:
        """
        if await ai_buddy_object_dao.get_owned(db, pk, user_id) is None:
            raise errors.NotFoundError(msg='对象不存在')
        return await ai_buddy_object_audit_dao.get_all(db, pk)

    @staticmethod
    async def record(
        *,
        db: AsyncSession,
        object_id: int,
        action: AIBuddyObjectAuditAction,
        actor_id: int | None,
        detail: dict[str, str | int | None] | None = None,
    ) -> None:
        """
        追加对象审计记录

        :param db: 数据库会话
        :param object_id: 对象 ID
        :param action: 审计动作
        :param actor_id: 操作用户 ID，系统任务为空
        :param detail: 审计详情
        :return:
        """
        await ai_buddy_object_audit_dao.create(
            db, AIBuddyObjectAudit(object_id=object_id, action=action.value, actor_id=actor_id, detail=detail)
        )

    @staticmethod
    async def read_texts(*, db: AsyncSession, targets: Sequence[tuple[int | None, str | None]]) -> list[str]:
        """按批加载存储配置，限制并发读取正文的数量，按请求顺序返回内容"""
        ids = {storage_id for storage_id, _ in targets if storage_id is not None}
        storages = {}
        for batch in batched(sorted(ids), _OBJECT_BATCH_SIZE):
            rows = await s3_storage_dao.select_models(db, id__in=list(batch), deleted=0)
            storages.update({storage.id: storage for storage in rows})
        default = await require_storage(db=db) if any(pk is None for pk, _ in targets) else None

        async def read(storage_id: int | None, key: str | None) -> str:
            if not key:
                raise errors.NotFoundError(msg='正文对象不存在')
            storage = default if storage_id is None else storages.get(storage_id)
            if storage is None:
                raise errors.NotFoundError(msg='S3 存储不存在')
            try:
                return (await get_bytes(storage, key)).decode()
            except errors.RequestError:
                raise
            except Exception as exc:
                raise errors.NotFoundError(msg='对象不存在') from exc

        result = []
        for group in batched(targets, _TEXT_READ_CONCURRENCY):
            result.extend(await asyncio.gather(*starmap(read, group)))
        return result

    @staticmethod
    async def _register_objects(
        *, db: AsyncSession, user_id: int, storage_id: int, objects: Sequence[AIBuddyObject]
    ) -> Sequence[AIBuddyObject]:
        """由唯一约束裁决并发登记，锁定批内对象后再更新元数据和恢复已删除的登记"""
        pending = {obj.object_key: obj for obj in objects}
        inserted = await ai_buddy_object_dao.insert_missing(db, objects)
        locked = await ai_buddy_object_dao.get_by_keys_for_update(
            db, location=AIBuddyObjectLocation.s3.value, keys=[(storage_id, key) for key in pending], user_id=user_id
        )
        if len(locked) != len(pending):
            raise errors.ForbiddenError(msg='对象不属于当前用户')
        audits = []
        for obj in locked:
            incoming = pending[obj.object_key]
            obj.sha256 = incoming.sha256 or obj.sha256
            obj.size = incoming.size if incoming.size is not None else obj.size
            obj.mime_type = incoming.mime_type or obj.mime_type
            if obj.state == AIBuddyObjectState.deleted.value:
                obj.state = AIBuddyObjectState.active.value
                obj.ref_count = 0
                obj.tombstoned_time = None
                obj.delete_after_time = None
                obj.physically_deleted_time = None
            elif obj.id not in inserted:
                continue
            audits.append(
                AIBuddyObjectAudit(object_id=obj.id, action=AIBuddyObjectAuditAction.register.value, actor_id=user_id)
            )
        await ai_buddy_object_audit_dao.bulk_create(db, audits)
        return locked

    async def register(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        kind: AIBuddyObjectKind,
        object_key: str,
        storage_id: int,
        sha256: str | None = None,
        size: int | None = None,
        mime_type: str | None = None,
    ) -> AIBuddyObject:
        """
        登记 S3 对象，相同对象存储和对象键只保留一份记录

        :param db: 数据库会话
        :param user_id: 所属用户 ID
        :param kind: 对象类型
        :param object_key: 对象键
        :param storage_id: 对象存储 ID
        :param sha256: 内容 SHA-256 摘要
        :param size: 字节数
        :param mime_type: 媒体类型
        :return:
        """
        obj = AIBuddyObject(
            user_id=user_id,
            kind=kind.value,
            location=AIBuddyObjectLocation.s3.value,
            object_key=object_key,
            storage_id=storage_id,
            sha256=sha256,
            size=size,
            mime_type=mime_type,
        )
        stored = await self._register_objects(db=db, user_id=user_id, storage_id=storage_id, objects=[obj])
        return stored[0]

    async def register_expiring(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        kind: AIBuddyObjectKind,
        object_key: str,
        storage_id: int,
        size: int | None = None,
        sha256: str | None = None,
        mime_type: str | None = None,
    ) -> AIBuddyObject:
        """
        登记没有持有者、只按保留期到期的云端对象，重复写入会重新计算到期时间

        :param db: 数据库会话
        :param user_id: 所属用户 ID
        :param kind: 对象类型
        :param object_key: 对象键
        :param storage_id: 对象存储 ID
        :param size: 字节数
        :param sha256: 内容 SHA-256 摘要
        :param mime_type: 媒体类型
        :return:
        """
        obj = await self.register(
            db=db,
            user_id=user_id,
            kind=kind,
            object_key=object_key,
            storage_id=storage_id,
            sha256=sha256,
            size=size,
            mime_type=mime_type,
        )
        if obj.ref_count == 0 and obj.state != AIBuddyObjectState.deleted.value:
            now = timezone.now()
            obj.state = AIBuddyObjectState.tombstoned.value
            obj.tombstoned_time = now
            obj.delete_after_time = now + timedelta(hours=max(1, self._retention_hours(kind=obj.kind)))
        return obj

    async def add_reference(
        self, *, db: AsyncSession, obj: AIBuddyObject, owner_type: str, owner_id: str, actor_id: int | None
    ) -> None:
        """
        登记引用，重复登记同一引用方不会增加计数，墓碑对象会因新引用恢复

        :param db: 数据库会话
        :param obj: 对象记录
        :param owner_type: 引用方类型
        :param owner_id: 引用方 ID
        :param actor_id: 操作用户 ID
        :return:
        """
        locked = await ai_buddy_object_dao.get_for_update(db, obj.id)
        if locked is None:
            raise errors.NotFoundError(msg='对象不存在')
        await self._add_references(
            db=db, objects=[locked], owners={locked.id: (owner_type, owner_id)}, actor_id=actor_id
        )

    @staticmethod
    async def _add_references(
        *, db: AsyncSession, objects: Sequence[AIBuddyObject], owners: dict[int, tuple[str, str]], actor_id: int | None
    ) -> None:
        """给已锁定的对象批量登记引用，同一持有者重复登记时不重复审计"""
        if any(obj.state == AIBuddyObjectState.deleted.value for obj in objects):
            raise errors.ConflictError(msg='对象已被物理删除，无法再引用')
        ids = [obj.id for obj in objects]
        added = await ai_buddy_object_ref_dao.add_by_owner(db, owners=owners)
        counts = await ai_buddy_object_ref_dao.get_counts(db, ids)
        audits = []
        for obj in objects:
            obj.ref_count = counts[obj.id]
            if obj.id in added:
                owner_type, owner_id = owners[obj.id]
                audits.append(
                    AIBuddyObjectAudit(
                        object_id=obj.id,
                        action=AIBuddyObjectAuditAction.reference.value,
                        actor_id=actor_id,
                        detail={'owner_type': owner_type, 'owner_id': owner_id},
                    )
                )
            if obj.state == AIBuddyObjectState.tombstoned.value:
                obj.state = AIBuddyObjectState.active.value
                obj.tombstoned_time = None
                obj.delete_after_time = None
                audits.append(
                    AIBuddyObjectAudit(
                        object_id=obj.id,
                        action=AIBuddyObjectAuditAction.revive.value,
                        actor_id=actor_id,
                    )
                )
        await ai_buddy_object_audit_dao.bulk_create(db, audits)

    async def copy_attachment_references(
        self, *, db: AsyncSession, keys: set[tuple[int, str]], conversation_id: str, user_id: int
    ) -> None:
        """复制当前用户的附件引用，跳过旧共享键中属于其他用户的对象"""
        for batch in batched(sorted(keys), _OBJECT_BATCH_SIZE):
            objects = await ai_buddy_object_dao.get_by_keys_for_update(
                db, location=AIBuddyObjectLocation.s3.value, keys=batch, user_id=user_id
            )
            await self._add_references(
                db=db,
                objects=objects,
                owners={obj.id: ('conversation', conversation_id) for obj in objects},
                actor_id=user_id,
            )

    @staticmethod
    def _retention_hours(*, kind: str) -> int:
        """
        按对象类型计算墓碑保留小时数，未单独指定的类型使用默认宽限期

        :param kind: 对象类型
        :return:
        """
        return _RETENTION_HOURS.get(kind, settings.AI_BUDDY_OBJECT_GC_GRACE_HOURS)

    async def track_conversation_attachments(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        conversation_id: str,
        storage_id: int,
        written: list[dict[str, Any]],
    ) -> None:
        """按对象键去重并按固定顺序登记本次写入的附件和对话引用"""
        attachments = {item['object_key']: item for item in written}
        for keys in batched(sorted(attachments), _OBJECT_BATCH_SIZE):
            objects = [
                AIBuddyObject(
                    user_id=user_id,
                    kind=AIBuddyObjectKind.attachment.value,
                    location=AIBuddyObjectLocation.s3.value,
                    object_key=key,
                    storage_id=storage_id,
                    sha256=key.rsplit('/', 1)[-1],
                    size=attachments[key]['size'],
                    mime_type=attachments[key]['mime_type'],
                )
                for key in keys
            ]
            stored = await self._register_objects(db=db, user_id=user_id, storage_id=storage_id, objects=objects)
            await self._add_references(
                db=db,
                objects=stored,
                owners={obj.id: ('conversation', conversation_id) for obj in stored},
                actor_id=user_id,
            )

    async def sync_extraction_references(
        self, *, db: AsyncSession, pages: Sequence[AIBuddyKnowledgePage], user_id: int, released: bool
    ) -> None:
        """版本正文使用独立引用，不改变原件和原始抽取文本的生命周期"""
        grouped = {}
        for page in pages:
            if page.object_key and page.storage_id is not None:
                grouped.setdefault(page.storage_id, {})[page.object_key] = page
        for storage_id, items in grouped.items():
            for keys in batched(sorted(items), _OBJECT_BATCH_SIZE):
                objects = [
                    AIBuddyObject(
                        user_id=user_id,
                        kind=AIBuddyObjectKind.knowledge.value,
                        location=AIBuddyObjectLocation.s3.value,
                        object_key=key,
                        storage_id=storage_id,
                        size=items[key].outline.get('bytes'),
                        mime_type='text/plain',
                    )
                    for key in keys
                ]
                stored = await self._register_objects(db=db, user_id=user_id, storage_id=storage_id, objects=objects)
                owners = {obj.id: ('knowledge_extract', str(items[obj.object_key].id)) for obj in stored}
                if released:
                    await self._release_references(db=db, objects=stored, owners=owners, actor_id=None)
                else:
                    await self._add_references(db=db, objects=stored, owners=owners, actor_id=None)

    async def sync_knowledge_references(
        self, *, db: AsyncSession, documents: Sequence[AIBuddyKnowledge], released: bool
    ) -> None:
        """按用户和存储批量同步知识正文、原始文件及各自的文档引用"""
        groups: dict[tuple[int, int], dict[str, tuple[AIBuddyObject, str, str]]] = {}
        for row in documents:
            size = None if released else len(row.content.encode())
            for owner_type, key, storage_id, length, mime_type in (
                ('knowledge', row.object_key, row.storage_id, size, 'text/plain'),
                (
                    'knowledge_source',
                    row.source_object_key,
                    row.source_storage_id,
                    row.source_size,
                    row.source_mime_type,
                ),
            ):
                if not key or storage_id is None:
                    continue
                obj = AIBuddyObject(
                    user_id=row.user_id,
                    kind=AIBuddyObjectKind.knowledge.value,
                    location=AIBuddyObjectLocation.s3.value,
                    object_key=key,
                    storage_id=storage_id,
                    size=length,
                    mime_type=mime_type,
                )
                groups.setdefault((row.user_id, storage_id), {})[key] = (obj, owner_type, str(row.id))
        for (user_id, storage_id), entries in sorted(groups.items()):
            for keys in batched(sorted(entries), _OBJECT_BATCH_SIZE):
                stored = await self._register_objects(
                    db=db, user_id=user_id, storage_id=storage_id, objects=[entries[key][0] for key in keys]
                )
                owners = {obj.id: entries[obj.object_key][1:] for obj in stored}
                if released:
                    await self._release_references(db=db, objects=stored, owners=owners, actor_id=None)
                else:
                    await self._add_references(db=db, objects=stored, owners=owners, actor_id=None)

    async def remove_reference(
        self, *, db: AsyncSession, obj: AIBuddyObject, owner_type: str, owner_id: str, actor_id: int | None
    ) -> None:
        """锁定并释放单个对象引用"""
        locked = await ai_buddy_object_dao.get_for_update(db, obj.id)
        if locked is not None:
            await self._release_references(
                db=db, objects=[locked], owners={locked.id: (owner_type, owner_id)}, actor_id=actor_id
            )

    async def release_owner(self, *, db: AsyncSession, owner_type: str, owner_id: str, actor_id: int | None) -> int:
        """按对象 ID 顺序分批锁定并释放指定持有者的全部引用"""
        released = 0
        while True:
            objects = await ai_buddy_object_dao.get_by_owner_for_update(
                db, owner_type=owner_type, owner_id=owner_id, limit=_OBJECT_BATCH_SIZE
            )
            if not objects:
                return released
            released += await self._release_references(
                db=db, objects=objects, owners={obj.id: (owner_type, owner_id) for obj in objects}, actor_id=actor_id
            )
            if len(objects) < _OBJECT_BATCH_SIZE:
                return released

    async def _release_references(
        self,
        *,
        db: AsyncSession,
        objects: Sequence[AIBuddyObject],
        owners: dict[int, tuple[str, str]],
        actor_id: int | None,
    ) -> int:
        """释放已锁定对象的引用，计数归零后进入删除宽限期"""
        ids = [obj.id for obj in objects]
        removed = await ai_buddy_object_ref_dao.delete_by_owner(db, owners=owners)
        counts = await ai_buddy_object_ref_dao.get_counts(db, ids)
        audits = []
        now = timezone.now()
        for obj in objects:
            if obj.id in removed:
                owner_type, owner_id = owners[obj.id]
                audits.append(
                    AIBuddyObjectAudit(
                        object_id=obj.id,
                        action=AIBuddyObjectAuditAction.unreference.value,
                        actor_id=actor_id,
                        detail={'owner_type': owner_type, 'owner_id': owner_id},
                    )
                )
            obj.ref_count = counts.get(obj.id, 0)
            if not obj.ref_count and obj.state == AIBuddyObjectState.active.value:
                obj.state = AIBuddyObjectState.tombstoned.value
                obj.tombstoned_time = now
                hours = self._retention_hours(kind=obj.kind)
                obj.delete_after_time = now + timedelta(hours=max(1, hours))
                audits.append(
                    AIBuddyObjectAudit(
                        object_id=obj.id,
                        action=AIBuddyObjectAuditAction.tombstone.value,
                        actor_id=actor_id,
                    )
                )
        await ai_buddy_object_audit_dao.bulk_create(db, audits)
        return len(removed)

    async def echo(self, *, db: AsyncSession, pk: int, user_id: int) -> GetAIBuddyObjectEchoDetail:
        """
        回显对象并校验云端对象是否仍可读，缺失时返回可解释状态

        :param db: 数据库会话
        :param pk: 对象 ID
        :param user_id: 用户 ID
        :return:
        """
        obj = await self.get(db=db, pk=pk, user_id=user_id)
        await self.record(db=db, object_id=obj.id, action=AIBuddyObjectAuditAction.read, actor_id=user_id)
        if obj.state == AIBuddyObjectState.deleted.value:
            availability = AIBuddyObjectAvailability.deleted
        elif obj.state == AIBuddyObjectState.tombstoned.value:
            availability = AIBuddyObjectAvailability.tombstoned
        elif obj.location != AIBuddyObjectLocation.s3.value:
            availability = AIBuddyObjectAvailability.client_side
        else:
            availability = await self._probe_s3(db=db, obj=obj)
        return GetAIBuddyObjectEchoDetail.model_validate({'object': obj, 'availability': availability})

    @staticmethod
    async def _probe_s3(*, db: AsyncSession, obj: AIBuddyObject) -> AIBuddyObjectAvailability:
        """
        探测云端对象是否可读

        :param db: 数据库会话
        :param obj: 云端对象
        :return:
        """
        storage = await s3_storage_dao.get(db, obj.storage_id) if obj.storage_id else None
        if storage is None or storage.status != StatusType.enable.value:
            return AIBuddyObjectAvailability.storage_unavailable
        try:
            await get_operator(storage).stat(obj.object_key)
        except Exception as exc:
            log.warning(f'统一对象探测失败 object_id={obj.id}: {exc!r}')
            return AIBuddyObjectAvailability.missing
        return AIBuddyObjectAvailability.available

    @staticmethod
    async def collect_garbage(
        *, db: AsyncSession, user_id: int | None, obj: AIBuddyObjectGarbageCollectParam
    ) -> GetAIBuddyObjectGarbageCollectDetail:
        """
        预览或物理删除宽限期已过且无引用的墓碑对象，每次删除都留下审计记录

        :param db: 数据库会话
        :param user_id: 限定的用户 ID，为空时扫描全部用户
        :param obj: 回收参数
        :return:
        """
        limit = min(max(1, obj.limit or _OBJECT_BATCH_SIZE), AIBuddyQueryLimit.garbage_collect.value)
        candidates = await ai_buddy_object_dao.get_garbage_candidates(
            db, now=timezone.now(), user_id=user_id, limit=limit
        )
        counts = await ai_buddy_object_ref_dao.get_counts(db, [item.id for item in candidates])
        objects = [item for item in candidates if item.id not in counts]
        result = GetAIBuddyObjectGarbageCollectDetail(candidates=[item.id for item in objects], deleted=[], failed=[])
        if obj.dry_run or not objects:
            return result

        storage_ids = {
            item.storage_id
            for item in objects
            if item.location == AIBuddyObjectLocation.s3.value and item.storage_id is not None
        }
        storages = {}
        if storage_ids:
            rows = await s3_storage_dao.select_models(db, id__in=list(storage_ids), deleted=0)
            storages = {storage.id: storage for storage in rows}
        audits = []
        for item in objects:
            try:
                if item.location == AIBuddyObjectLocation.s3.value:
                    storage = storages.get(item.storage_id) if item.storage_id is not None else None
                    if storage is None:
                        raise errors.NotFoundError(msg='对象存储不存在')
                    if item.object_key.endswith('/'):
                        await remove_prefix(storage, item.object_key)
                    else:
                        await delete_object(storage, item.object_key)
            except Exception as exc:
                log.warning(f'统一对象物理删除失败 object_id={item.id}: {exc!r}')
                audits.append(
                    AIBuddyObjectAudit(
                        object_id=item.id,
                        action=AIBuddyObjectAuditAction.delete_failed.value,
                        actor_id=user_id,
                        detail={'error': type(exc).__name__},
                    )
                )
                result.failed.append(item.id)
                continue
            item.state = AIBuddyObjectState.deleted.value
            item.physically_deleted_time = timezone.now()
            audits.append(
                AIBuddyObjectAudit(
                    object_id=item.id,
                    action=AIBuddyObjectAuditAction.delete.value,
                    actor_id=user_id,
                    detail={'location': item.location, 'object_key': item.object_key},
                )
            )
            result.deleted.append(item.id)
        for batch in batched(audits, _OBJECT_BATCH_SIZE):
            await ai_buddy_object_audit_dao.bulk_create(db, batch)
        return result


ai_buddy_object_service: AIBuddyObjectService = AIBuddyObjectService()
