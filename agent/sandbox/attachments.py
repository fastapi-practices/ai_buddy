import hashlib
import mimetypes
import re

from pydantic_ai.messages import BinaryContent

from backend.common.exception import errors
from backend.plugin.ai_buddy.agent.sandbox.workspace import INPUT_ATTACHMENT_MAX_BYTES


def input_attachment_path(attachment: BinaryContent) -> str:
    """
    为用户输入生成内容寻址路径，客户端文件名不能改变写入目录

    :param attachment: 已解码用户附件
    :return:
    """
    if len(attachment.data) > INPUT_ATTACHMENT_MAX_BYTES:
        raise errors.RequestError(msg='附件超过 10 MiB 工作区导入上限')
    digest = hashlib.sha256(attachment.data).hexdigest()
    suffix = mimetypes.guess_extension(attachment.media_type) or '.bin'
    name = re.sub(r'[^a-zA-Z0-9._-]', '_', attachment.identifier or f'input{suffix}')[:120]
    if not name or not name[0].isalnum():
        name = f'input_{name}'[:120]
    return f'inbound/{digest}-{name}'
