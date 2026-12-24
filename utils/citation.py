from collections.abc import Iterable, Sequence
from dataclasses import replace
from urllib.parse import urlsplit

from pydantic_ai.messages import TextPart, ToolReturnPart, WebCitationSource

from backend.plugin.ai_buddy.schema.citation import AIBuddyCitationDetail


def text_part_citations(parts: Sequence[TextPart]) -> list[AIBuddyCitationDetail]:
    """
    保留供应商明确返回的网页引用，不从模型正文推测来源

    :param parts: 模型文本片段
    :return:
    """
    return _web_citations(
        (source.url, source.title)
        for part in parts
        for citation in (part.citations or [])[:100]
        for source in citation.sources
        if isinstance(source, WebCitationSource)
    )


def project_search_result(part: ToolReturnPart) -> ToolReturnPart:
    """
    将 Harness 的结构化来源附到 AG-UI 工具结果，保留模型收到的原始正文

    :param part: 工具返回片段
    :return:
    """
    if part.tool_name not in {'web_search', 'get_page'} or not isinstance(part.metadata, dict):
        return part
    sources = part.metadata.get('sources')
    if not isinstance(sources, list) or not sources:
        return part
    citations = _web_citations(
        (source['url'], source.get('title'))
        for source in sources[:100]
        if isinstance(source, dict) and isinstance(source.get('url'), str)
    )
    if not citations:
        return part
    return replace(part, content={'content': part.content, 'sources': [item.model_dump() for item in citations]})


def _web_citations(entries: Iterable[tuple[str, str | None]]) -> list[AIBuddyCitationDetail]:
    """
    过滤无效链接并按网页地址去重

    :param entries: 来源地址和标题
    :return:
    """
    sources: dict[str, AIBuddyCitationDetail] = {}
    for url, title in entries:
        if len(url) > 4096:
            continue
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in {'https', 'http'} or not parsed.hostname or parsed.username or parsed.password:
                continue
        except ValueError:
            continue
        sources[url] = AIBuddyCitationDetail(
            url=url, title=title[:512] if isinstance(title, str) and title else parsed.hostname
        )
        if len(sources) == 100:
            break
    return list(sources.values())
