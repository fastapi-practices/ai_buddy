import base64
import hashlib
import json

from typing import Any

from cryptography.fernet import Fernet
from sqlalchemy import TypeDecorator
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect

from backend.core.conf import settings


class McpEncryptedJSON(TypeDecorator):
    """MCP 连接凭据以加密字符串存入 JSONB，支持升级前的对象和数组"""

    impl = JSONB
    cache_ok = True

    @staticmethod
    def _cipher() -> Fernet:
        """与 OAuth 令牌使用不同用途的密钥"""
        key = hashlib.sha256(('ai-buddy-mcp-connection:' + settings.TOKEN_SECRET_KEY).encode()).digest()
        return Fernet(base64.urlsafe_b64encode(key))

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        """写入时加密完整配置，保留原始 JSON 类型"""
        if value is None:
            return None
        return self._cipher().encrypt(json.dumps(value).encode()).decode()

    def process_result_value(self, value: Any, dialect: Dialect) -> Any:
        """读取时仅解密加密字符串"""
        if not isinstance(value, str):
            return value
        return json.loads(self._cipher().decrypt(value.encode()))
