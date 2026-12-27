import json
import operator
import re
import unicodedata

from dataclasses import dataclass
from datetime import date
from html import unescape
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx2

from pydantic_ai.common_tools.duckduckgo import duckduckgo_search_tool
from pydantic_ai_harness.keenable import HttpKeenableClient

from backend.common.exception import errors
from backend.plugin.ai_buddy.schema.web_search import SEARCH_ENDPOINTS, AIBuddySearchPolicy, AIBuddySearchProvider
from backend.plugin.ai_buddy.security.output_redaction import redact_output_text
from backend.plugin.ai_buddy.security.ssrf import validate_public_http_url

_PRIVATE_QUERY = re.compile(
    r'我司|本公司|我们公司|公司内部|内部资料|内部制度|内部文档|内部知识库|薪资明细|客户名[单称]|合同[编号金]|客户[电话地址]|'
    r'身份证|开户行|银行卡|手机号|工号|财务报表明细|工资条|未公开|保密|机密|密钥|密码|口令|'
    r'预算.{0,8}\d|\d[\d,.]*\s*[万亿千百]?元?\s*(?:的)?(?:营销|推广|项目)?预算|'
    r'@|://|\b(?:localhost|\d{1,3}(?:\.\d{1,3}){3})\b|[a-z0-9_-]{32,}|\d{10,}|'
    r'\b(?:confidential|password|api[ _-]?key|access[ _-]?token|bearer|internal only)\b',
    re.IGNORECASE,
)
_TRACKING = {'spm', 'gclid', 'fbclid', 'utm_source', 'utm_campaign', 'utm_content', 'utm_term', 'utm_medium'}
_TAGS = re.compile(r'<[^>]{1,256}>')


@dataclass(frozen=True, slots=True)
class SearchHit:
    """跨供应商统一后的公开网页记录"""

    url: str
    title: str
    snippet: str
    published: str
    domain: str
    engine: str
    position: int


def public_query(query: str) -> str | None:
    """外部工具只接收精简的公开检索词，禁止透传内部标识和原始材料"""
    text = ' '.join(unicodedata.normalize('NFKC', query).split())
    if not text or len(text) > 100 or _PRIVATE_QUERY.search(text) or redact_output_text(text) != text:
        return None
    return text


def _search_request(engine: str, query: str, limit: int, days: int) -> dict[str, Any]:
    """按搜索服务原生协议构造请求，避免发送对话或内部上下文"""
    if engine == 'baidu':
        payload = {
            'messages': [{'role': 'user', 'content': query}],
            'search_source': 'baidu_search_v2',
            'edition': 'standard',
            'resource_type_filter': [{'type': 'web', 'top_k': limit}],
        }
        if days:
            payload['search_recency_filter'] = 'week' if days <= 7 else 'month' if days <= 30 else 'year'
        return payload
    if engine == 'doubao':
        return {'Query': query, 'SearchType': 'web', 'Count': limit, 'Filter': {'NeedUrl': True}}
    if engine == 'bocha':
        return {
            'query': query,
            'summary': True,
            'count': limit,
            'freshness': {1: 'oneDay', 7: 'oneWeek', 30: 'oneMonth', 365: 'oneYear'}.get(days, 'noLimit'),
        }
    if engine == 'tavily':
        payload = {'query': query, 'max_results': limit, 'search_depth': 'basic'}
        if days:
            payload['time_range'] = {1: 'day', 7: 'week', 30: 'month', 365: 'year'}[days]
        return payload
    return {'query': query, 'numResults': limit, 'contents': {'highlights': True}}


_RESULT_PATHS = {
    'baidu': ('references',),
    'doubao': ('Result', 'WebResults'),
    'bocha': ('data', 'webPages', 'value'),
    'tavily': ('results',),
    'exa': ('results',),
}


async def search_provider(
    *, client: httpx2.AsyncClient, provider: AIBuddySearchProvider, credential: str, query: str, days: int
) -> list[dict[str, Any]]:
    """每次只请求一个搜索商，限制响应体大小且不跟随携带密钥的重定向"""
    name = provider.engine
    endpoint = provider.endpoint or SEARCH_ENDPOINTS[name]
    if name == 'duckduckgo':
        tool = duckduckgo_search_tool(max_results=provider.limit)
        return list(await tool.function(query))
    if name == 'keenable':
        sdk = HttpKeenableClient(api_key=credential, base_url=endpoint, http_client=client)
        return await sdk.search(query, max_results=provider.limit)
    headers = {'x-api-key': credential} if name == 'exa' else {'Authorization': f'Bearer {credential}'}
    payload = _search_request(name, query, provider.limit, days)
    async with client.stream(
        'POST', endpoint, json=payload, headers=headers, timeout=provider.timeout, follow_redirects=False
    ) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > 3_000_000:
                raise ValueError('搜索结果超过大小限制')
    data = json.loads(body)
    for key in _RESULT_PATHS[name]:
        if not isinstance(data, dict) or key not in data:
            raise ValueError('搜索响应缺少结果字段')
        data = data[key]
    if not isinstance(data, list):
        raise TypeError('搜索结果格式错误')
    return [row for row in data[: provider.limit] if isinstance(row, dict)]


def matches_domain(domain: str, sites: list[str]) -> bool:
    """匹配站点本身或其子域名"""
    return any(domain == site or domain.endswith(f'.{site}') for site in sites)


def _field(row: dict[str, Any], *names: str) -> str:
    for key in names:
        value = row.get(key)
        if isinstance(value, list):
            value = ' '.join(item for item in value[:5] if isinstance(item, str))
        if isinstance(value, str) and value.strip():
            return ' '.join(unescape(_TAGS.sub(' ', value[:2048])).split())
    return ''


def collect_hits(*, rows: list[dict[str, Any]], engine: str, policy: AIBuddySearchPolicy) -> list[SearchHit]:
    """过滤无效链接和屏蔽站点，只保留原始结果中的公开来源"""
    hits = []
    for index, row in enumerate(rows):
        url = row.get('url') or row.get('Url') or row.get('href') or row.get('URL')
        if not isinstance(url, str) or len(url) > 4096:
            continue
        try:
            validate_public_http_url(url)
            parsed = urlsplit(url)
            host = (parsed.hostname or '').lower().rstrip('.')
            if parsed.username is not None or not host or matches_domain(host, policy.blocked_domains):
                continue
            args = parse_qsl(parsed.query, keep_blank_values=True)
            clean = [(k, v) for k, v in args if k.lower() not in _TRACKING]
            query = urlencode(clean) if len(clean) != len(args) else parsed.query
            normalized = urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path or '/', query, ''))
        except (ValueError, errors.RequestError):
            continue
        title = _field(row, 'title', 'name', 'Title')
        snippet = _field(
            row, 'summary', 'snippet', 'Snippet', 'Summary', 'content', 'body', 'highlights', 'text', 'description'
        )
        if not title and not snippet:
            continue
        hits.append(
            SearchHit(
                url=normalized,
                title=title[:250] or host,
                snippet=snippet[:800],
                published=_field(
                    row,
                    'date',
                    'page_time',
                    'datePublished',
                    'PublishTime',
                    'Time',
                    'publishedDate',
                    'published_date',
                )[:32],
                domain=host,
                engine=engine,
                position=index,
            )
        )
    return hits


def query_terms(text: str) -> set[str]:
    """中文按相邻两字计分，英文、日期和型号保留完整词项"""
    chinese = re.findall(r'(?=([\u4e00-\u9fff]{2}))', text)
    return set(chinese).union(re.findall(r'[a-z0-9][a-z0-9.-]*', text.lower()))


def rank_hits(
    *, hits: list[SearchHit], keywords: list[str], policy: AIBuddySearchPolicy, today: date, days: int, official: bool
) -> list[SearchHit]:
    """结合各引擎原始排序、可信站点与日期，剔除重复转载及超期结果"""
    terms = [query_terms(keyword) for keyword in keywords]
    ranked = []
    for hit in hits:
        content = f'{hit.title} {hit.snippet}'.lower()
        overlap = max((sum(word in content for word in group) / len(group) for group in terms if group), default=0)
        score = 1 / (hit.position + 1) + 1.5 * overlap
        if matches_domain(hit.domain, policy.trusted_domains):
            score += 1.5
        if official and matches_domain(hit.domain, ['gov.cn', 'gov', 'edu.cn']):
            score += 2
        try:
            age = (today - date.fromisoformat(hit.published[:10])).days
        except ValueError:
            score -= 0.5 if days else 0
        else:
            if age < -1 or (days and age > days):
                continue
            score += 0.4 / (1 + max(0, age) / 30)
        score += 0.15 if hit.snippet else 0
        ranked.append((score, hit))
    seen_urls = set()
    seen_titles = set()
    results = []
    for _, hit in sorted(ranked, key=operator.itemgetter(0), reverse=True):
        title = re.sub(r'\W', '', hit.title.lower())
        if hit.url in seen_urls or (len(title) >= 10 and title in seen_titles):
            continue
        seen_urls.add(hit.url)
        seen_titles.add(title)
        results.append(hit)
    return results
