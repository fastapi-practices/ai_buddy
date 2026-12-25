import asyncio
import json

from typing import Any
from urllib.parse import urlsplit

import httpx2

from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_resource_metadata_from_www_auth,
    validate_metadata_issuer,
)
from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
from sqlalchemy.ext.asyncio import AsyncSession

from backend.common.exception import errors
from backend.plugin.ai_buddy.schema.mcp_oauth import GetAIBuddyMcpOauthDiscoveryDetail, UpdateAIBuddyMcpOauthParam
from backend.plugin.ai_buddy.security.ssrf import (
    create_public_http_client,
    mcp_internal_address,
    validate_public_http_url,
)
from backend.plugin.ai_buddy.service.mcp_oauth_service import ai_buddy_mcp_oauth_service
from backend.plugin.ai_buddy.service.mcp_service import ai_buddy_mcp_service


class AIBuddyMcpOauthDiscoveryService:
    """管理员发现授权服务并按需注册独立客户端"""

    @staticmethod
    def _validate_url(url: str) -> str:
        """发现请求只访问无内嵌凭据的 HTTPS 公网端点"""
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.fragment:
            raise errors.RequestError(msg='OAuth 发现仅支持 HTTPS 地址')
        validate_public_http_url(url)
        return url

    async def _request(
        self, client: httpx2.AsyncClient, urls: list[str], body: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """按 SDK 顺序发现元数据，限制返回体且不重试注册操作"""
        for url in dict.fromkeys(urls):
            async with client.stream('POST' if body else 'GET', self._validate_url(url), json=body) as response:
                if not response.is_success:
                    continue
                payload = bytearray()
                async for chunk in response.aiter_bytes():
                    payload.extend(chunk)
                    if len(payload) > 65536:
                        raise errors.RequestError(msg='OAuth 元数据超过 64 KB')
                try:
                    result = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(result, dict):
                    return result
        return None

    async def _discover_resource(self, client: httpx2.AsyncClient, url: str) -> ProtectedResourceMetadata | None:
        """检查远程服务的授权声明，未要求授权且没有元数据时跳过"""
        async with client.stream('GET', url) as response:
            challenge = extract_resource_metadata_from_www_auth(response)
            protected = response.status_code in (401, 403) or bool(challenge)
        urls = build_protected_resource_metadata_discovery_urls(challenge, url)
        document = await self._request(client, urls)
        if not document:
            if not protected:
                return None
            raise errors.RequestError(msg='服务要求授权，但未提供有效的 OAuth 元数据')
        resource = ProtectedResourceMetadata.model_validate(document)
        resource_url = str(resource.resource).rstrip('/')
        if not resource.authorization_servers or not (
            url.rstrip('/') == resource_url or url.startswith(resource_url + '/')
        ):
            raise errors.RequestError(msg='OAuth 资源声明与当前服务不匹配')
        return resource

    async def discover(
        self, *, db: AsyncSession, user_id: int, mcp_id: int, is_superuser: bool
    ) -> GetAIBuddyMcpOauthDiscoveryDetail | None:
        """发现内置服务的 OAuth 元数据，未声明授权的服务返回空结果"""
        if not is_superuser:
            raise errors.ForbiddenError(msg='仅超级管理员可以发现授权服务器')
        server = await ai_buddy_mcp_service.get(db=db, pk=mcp_id, user_id=user_id, is_superuser=True)
        if server.user_id != 0 or not server.url or '?' in server.url:
            raise errors.RequestError(msg='请选择无查询参数的内置 HTTPS MCP')
        if mcp_internal_address(server.url):
            return None
        url = self._validate_url(server.url)
        try:
            async with asyncio.timeout(15), create_public_http_client(follow_redirects=False) as client:
                resource = await self._discover_resource(client, url)
                if resource is None:
                    return None
                issuer = self._validate_url(str(resource.authorization_servers[0]))
                urls = build_oauth_authorization_server_metadata_discovery_urls(issuer, url)
                metadata = OAuthMetadata.model_validate(await self._request(client, urls))
                validate_metadata_issuer(metadata, issuer)
                if 'S256' not in (metadata.code_challenge_methods_supported or []):
                    raise errors.RequestError(msg='授权服务未声明支持 PKCE S256')
                methods = metadata.token_endpoint_auth_methods_supported or ['client_secret_basic']
                method = next((m for m in ('none', 'client_secret_basic', 'client_secret_post') if m in methods), None)
                if not method:
                    raise errors.RequestError(msg='授权服务没有支持的客户端认证方式')
                return GetAIBuddyMcpOauthDiscoveryDetail(
                    issuer=issuer,
                    authorization_url=self._validate_url(str(metadata.authorization_endpoint)),
                    token_url=self._validate_url(str(metadata.token_endpoint)),
                    registration_url=self._validate_url(str(metadata.registration_endpoint))
                    if metadata.registration_endpoint
                    else None,
                    scopes=resource.scopes_supported or metadata.scopes_supported or [],
                    auth_method=method,
                )
        except errors.BaseExceptionError:
            raise
        except Exception as exc:
            raise errors.RequestError(msg='OAuth 发现失败，请核对资源地址或手动配置') from exc

    async def register(
        self,
        *,
        db: AsyncSession,
        user_id: int,
        mcp_id: int,
        is_superuser: bool,
        confirmed: GetAIBuddyMcpOauthDiscoveryDetail,
    ) -> None:
        """重新验证管理员确认的元数据，仅向声明的端点注册一次并在后端保存凭据"""
        metadata = await self.discover(db=db, user_id=user_id, mcp_id=mcp_id, is_superuser=is_superuser)
        if not metadata or metadata != confirmed or not metadata.registration_url:
            raise errors.ConflictError(msg='授权服务信息已变更或不支持动态注册，请重新发现')
        config = await ai_buddy_mcp_oauth_service.get_config(
            db=db, user_id=user_id, mcp_id=mcp_id, is_superuser=is_superuser
        )
        if config.configured:
            raise errors.ConflictError(msg='此服务已有 OAuth 配置，请重新打开配置窗口')
        redirect_uri = config.redirect_uri
        if not redirect_uri:
            raise errors.RequestError(msg='请先配置 MCP OAuth 回调地址')
        registration = {
            'client_name': 'AI Buddy',
            'redirect_uris': [redirect_uri],
            'grant_types': ['authorization_code', 'refresh_token'],
            'response_types': ['code'],
            'token_endpoint_auth_method': metadata.auth_method,
        }
        try:
            async with asyncio.timeout(15), create_public_http_client(follow_redirects=False) as client:
                result = await self._request(client, [metadata.registration_url], registration)
            if (
                not result
                or not isinstance(result.get('client_id'), str)
                or not result['client_id']
                or result.get('redirect_uris', [redirect_uri]) != [redirect_uri]
                or result.get('token_endpoint_auth_method', metadata.auth_method) != metadata.auth_method
            ):
                raise errors.RequestError(msg='OAuth 注册信息与请求不匹配')
            obj = UpdateAIBuddyMcpOauthParam(
                enabled=True,
                authorization_url=metadata.authorization_url,
                token_url=metadata.token_url,
                client_id=result['client_id'],
                client_secret=result.get('client_secret') or '',
                token_endpoint_auth_method=metadata.auth_method,
            )
        except errors.BaseExceptionError:
            raise
        except Exception as exc:
            raise errors.RequestError(msg='OAuth 动态注册失败，请检查注册端点或手动配置') from exc
        await ai_buddy_mcp_oauth_service.update_config(
            db=db, user_id=user_id, mcp_id=mcp_id, is_superuser=is_superuser, obj=obj
        )


ai_buddy_mcp_oauth_discovery_service = AIBuddyMcpOauthDiscoveryService()
