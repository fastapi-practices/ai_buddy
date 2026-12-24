from collections.abc import Sequence
from typing import Any


def orm_values(obj: object) -> dict[str, Any]:
    """
    将 ORM 数据对象转换为批量插入字典

    :param obj: ORM 数据对象
    :return:
    """
    return {key: value for key, value in vars(obj).items() if key != '_sa_instance_state'}


def created_model[T](rows: Sequence[T] | None) -> T:
    """校验单条写入的 PostgreSQL RETURNING 结果"""
    if not rows or len(rows) != 1:
        raise RuntimeError('单条写入未返回预期记录')
    return rows[0]
