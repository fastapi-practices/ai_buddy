import json

from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, SecretStr, field_validator, model_validator

from backend.common.schema import SchemaBase
from backend.plugin.ai_buddy.security.ssrf import validate_public_http_url

type SearchEngine = Literal['baidu', 'doubao', 'bocha', 'tavily', 'exa', 'keenable', 'duckduckgo']
SEARCH_ENDPOINTS = {
    'baidu': 'https://qianfan.baidubce.com/v2/ai_search/web_search',
    'doubao': 'https://open.feedcoopapi.com/search_api/web_search',
    'bocha': 'https://api.bochaai.com/v1/web-search',
    'tavily': 'https://api.tavily.com/search',
    'exa': 'https://api.exa.ai/search',
    'keenable': 'https://api.keenable.ai',
    'duckduckgo': '',
}


class GetAIBuddyWebSearchAvailabilityDetail(SchemaBase):
    """客户端联网搜索可用性"""

    available: bool = Field(description='当前是否有可用的搜索服务')
    requires_tools: bool = Field(description='是否要求模型支持函数调用')


class AIBuddySearchProvider(SchemaBase):
    """单个搜索引擎的调度设置"""

    model_config = ConfigDict(extra='forbid')
    engine: SearchEngine
    region: Literal['cn', 'global'] = 'cn'
    priority: int | None = Field(ge=1, le=100, description='调用顺序，空值表示不参与调度')
    timeout: int = Field(8, ge=2, le=30)
    limit: int = Field(6, ge=1, le=10)
    endpoint: str = Field('', max_length=512)
    price_per_thousand: float = Field(0, ge=0, le=100000, allow_inf_nan=False)

    @model_validator(mode='after')
    def validate_endpoint(self) -> Self:
        """自定义地址仅允许公开的 HTTPS 接口，禁止在 URL 中放置凭据"""
        if self.endpoint:
            url = urlsplit(self.endpoint)
            if (
                self.engine == 'duckduckgo'
                or url.scheme != 'https'
                or url.username is not None
                or url.query
                or url.fragment
            ):
                raise ValueError('搜索接口必须是无凭据和查询参数的 HTTPS 地址')
            validate_public_http_url(self.endpoint)
        return self


def default_providers() -> list[AIBuddySearchProvider]:
    """优先使用已配置的国内服务，免密钥服务默认不加入调度"""
    return [
        AIBuddySearchProvider(
            engine=engine,
            priority=None if engine in ('duckduckgo', 'keenable') else index,
            region='cn' if engine in ('baidu', 'doubao', 'bocha') else 'global',
        )
        for index, engine in enumerate(SEARCH_ENDPOINTS, 1)
    ]


class AIBuddySearchPolicy(SchemaBase):
    """企业联网搜索策略"""

    model_config = ConfigDict(extra='forbid')
    strategy: Literal['smart', 'deep', 'builtin'] = 'smart'
    allow_global: bool = False
    deep_budget: int = Field(5, ge=2, le=10)
    trusted_domains: list[str] = Field(default_factory=list, max_length=50)
    blocked_domains: list[str] = Field(default_factory=list, max_length=50)
    providers: list[AIBuddySearchProvider] = Field(default_factory=default_providers, max_length=7)

    @classmethod
    def from_storage(cls, *, value: str) -> Self:
        """读取已有策略时保留停用决定，旧版手动搜索权限不代表允许自动调用"""
        data = json.loads(value or '{}')
        if isinstance(data, dict) and 'strategy' not in data:
            enabled = data.pop('enabled', True) is True
            data.pop('native_enabled', None)
            if not enabled and 'providers' not in data:
                data['providers'] = [p.model_dump() for p in default_providers()]
            providers = data.get('providers')
            if isinstance(providers, list):
                for provider in providers:
                    if not isinstance(provider, dict):
                        continue
                    selected = provider.pop('enabled', True) is True
                    if not enabled or not selected or provider.get('engine') == 'duckduckgo':
                        provider['priority'] = None
        return cls.model_validate(data)

    @field_validator('trusted_domains', 'blocked_domains')
    @classmethod
    def validate_sites(cls, values: list[str]) -> list[str]:
        """按域名边界匹配，子域名自动继承"""
        sites = list(dict.fromkeys(value.strip().lower().rstrip('.') for value in values))
        for site in sites:
            if (
                not site
                or len(site) > 253
                or '.' not in site
                or any(
                    not label or len(label) > 63 or not label.replace('-', '').isalnum() for label in site.split('.')
                )
            ):
                raise ValueError('请输入完整域名，不带协议、端口和路径')
        return sites

    @model_validator(mode='after')
    def validate_providers(self) -> Self:
        """拒绝缺失和重复的引擎配置"""
        if {provider.engine for provider in self.providers} != set(SEARCH_ENDPOINTS):
            raise ValueError('请提供完整且不重复的搜索引擎配置')
        if self.strategy == 'builtin' and self.blocked_domains:
            raise ValueError('模型原生搜索无法执行域名屏蔽，请改用智能搜索或深度搜索')
        if set(self.trusted_domains).intersection(self.blocked_domains):
            raise ValueError('可信与屏蔽域名不能重复')
        return self


class UpdateAIBuddyWebSearchParam(SchemaBase):
    """未提交的密钥不修改，空字符串表示清除"""

    model_config = ConfigDict(extra='forbid')
    policy: AIBuddySearchPolicy
    credentials: dict[SearchEngine, SecretStr] = Field(default_factory=dict)


class GetAIBuddySearchUsageDetail(SchemaBase):
    """按引擎聚合的当日运行统计"""

    calls: int = 0
    failures: int = 0
    empty: int = 0
    latency_ms: int = 0
    estimated_cost: float = 0


class GetAIBuddyWebSearchSettingsDetail(SchemaBase):
    """搜索管理数据，不返回密钥原文"""

    active: bool
    policy: AIBuddySearchPolicy
    endpoints: dict[str, str]
    configured: list[str]
    automatic: list[SearchEngine] = Field(description='当前参与自动调度的搜索服务')
    usage: dict[str, GetAIBuddySearchUsageDetail] | None
