import re

from collections.abc import Sequence
from typing import Any


def split_chunks(text: str, *, chunk_chars: int, overlap: int) -> list[str]:
    """
    按字符窗口切分文本

    :param text: 原始文本
    :param chunk_chars: 切片长度
    :param overlap: 相邻切片重叠长度
    :return:
    """
    normalized = text.strip()
    if not normalized:
        return []
    if chunk_chars <= 0 or len(normalized) <= chunk_chars:
        return [normalized]
    step = max(chunk_chars - max(overlap, 0), 1)
    chunks: list[str] = []
    start = 0
    while start < len(normalized):
        piece = normalized[start : start + chunk_chars].strip()
        if piece:
            chunks.append(piece)
        if start + chunk_chars >= len(normalized):
            break
        start += step
    return chunks


_HEADING = re.compile(
    r'^(?:#{1,6}\s+|第[一二三四五六七八九十百零〇\d]+[章节条编]|'
    r'\d+(?:\.\d+)*[、. ]\s*|[一二三四五六七八九十]+[、.]|【(?:第|工作表))'
)
_SECTIONS = {
    'policy': re.compile(r'^(?:附则|附件|适用范围|例外情形|生效日期|废止日期|实施细则)'),
    'manual': re.compile(r'^(?:步骤\s*[\d一二三四五六七八九十]+|操作说明|常见问题|错误码|故障排查|注意事项|Q[:：])'),
    'finance': re.compile(r'^(?:报销标准|费用类别|额度说明|会计科目|预算明细|发票要求|审批权限)'),
    'marketing': re.compile(r'^(?:投放渠道|适用渠道|宣传口径|品牌规范|授权范围|禁用场景|客户案例|目标受众)'),
    'project': re.compile(r'^(?:阶段|里程碑|项目背景|负责人|交付物|风险清单|执行计划|验收标准)'),
}
_TOPICS = {
    '财务报销': ('报销', '差旅', '发票', '住宿', '预算', '财务'),
    '考勤休假': ('打卡', '假期', '调休', '年假', '考勤', '请假', '加班'),
    '市场营销': ('投放', '客户案例', '广告', '品牌', '营销', '公众号', '海报'),
    '项目策划': ('立项', '策划', '项目', '活动', '路演'),
    '操作手册': ('手册', '登录', '系统', '客户端', '错误码', '导出', '安装'),
    '行政制度': ('合同', '印章', '审批', '制度', '规章'),
}


def knowledge_outline(title: str, content: str) -> dict[str, Any]:
    """直接摘录来源中的说明和小节标题，按主题自动组织目录"""
    headings = []
    summary = []
    for line in content[:60000].splitlines():
        text = line.strip()
        if not text:
            continue
        if _HEADING.match(text):
            headings.append(text[:100])
        elif len(summary) < 3:
            summary.append(text[:240])
        if len(headings) >= 20:
            break
    initial = f'{title} {content[:1200]}'
    topics = [topic for topic, terms in _TOPICS.items() if any(term in initial for term in terms)]
    return {
        'topic': topics[0] if topics else '其他资料',
        'topics': topics,
        'headings': headings,
        'summary': (' '.join(summary) or content)[:300],
    }


def structured_chunks(title: str, content: str, *, scenario: str, chunk_chars: int, overlap: int) -> list[str]:
    """保留条款、工作表、演示页与小节边界，长段落退回滑动窗口"""
    raw = f'{title}\n\n{content}'.strip()
    if scenario not in _SECTIONS or len(raw) <= chunk_chars or chunk_chars < 16:
        return split_chunks(raw, chunk_chars=chunk_chars, overlap=overlap)
    prefix = title[: min(80, chunk_chars // 5)]
    header = ''
    body = []
    size = 0
    pieces = []
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        heading = _HEADING.match(stripped) or ('\t' not in stripped and _SECTIONS[scenario].match(stripped))
        if heading or (body and size + len(stripped) > chunk_chars - len(header) - len(prefix) - 2):
            if body or header:
                pieces.append((header, '\n'.join(body)))
                body = []
                size = 0
            if heading:
                header = stripped if len(stripped) <= min(100, chunk_chars // 4) else ''
                if header:
                    continue
        body.append(stripped)
        size += len(stripped) + 1
    if body or header:
        pieces.append((header, '\n'.join(body)))
    chunks = []
    for heading, text in pieces:
        label = '\n'.join(filter(None, [prefix, heading]))
        available = max(1, chunk_chars - len(label) - 1)
        parts = split_chunks(text, chunk_chars=available, overlap=min(available // 3, overlap))
        chunks.extend(f'{label}\n{part}'.strip() for part in parts or [''])
    return chunks or [raw[:chunk_chars]]


def input_units(texts: Sequence[str], unit: str) -> int:
    """按管理员选择的计费单位逐条计数，保留请求边界"""
    if unit == 'characters':
        return sum(map(len, texts))
    import tiktoken

    encoding = tiktoken.get_encoding(unit)
    return sum(len(encoding.encode_ordinary(text)) for text in texts)
