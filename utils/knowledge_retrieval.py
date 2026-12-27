import re
import unicodedata

from collections.abc import Sequence

from backend.plugin.ai_buddy.dataclasses import KnowledgeHit

# 补充企业资料常用书面用语，保留员工原问和原始编号
_ALIASES = (
    (('打车', '出租车', '网约车', '打的'), '出租车 网约车 市内交通费'),
    (('出差', '差旅'), '差旅 报销'),
    (('报账', '报帐', '报销'), '费用报销 报销标准'),
    (('请假', '休假', '调休', '补休'), '假期 考勤 休假'),
    (('打卡', '漏签', '补签'), '考勤 补卡'),
    (('盖章', '盖公章', '用印'), '印章 用印申请'),
    (('会议室', '订个屋', '订一个屋', '开会场地'), '会议室 预订'),
    (('登不上', '登录不了', '无法登陆'), '登录失败 账号'),
    (('投放', '广告', '推广'), '市场营销 广告投放'),
    (('报错', '错误提示'), '错误码 故障排查'),
)
_CLAUSE = re.compile(r'[？?；;。\n]|以及|同时还|另外还')
_EXACT_CODE = re.compile(r'(?<![a-z0-9])[a-z]{1,12}(?:[-_/]?\d){3,}(?:[-_/][a-z0-9]+)*(?![a-z0-9])')
_DEPARTMENT = re.compile(r'本部门|我(?:们)?(?:所在|这个|的)?部门|我部(?:门)?(?:的|能|可|应)')


def refers_to_department(query: str) -> bool:
    """仅在员工明确指代自己的部门时采用服务端部门信息"""
    return bool(_DEPARTMENT.search(query))


def rerank_query(query: str) -> str:
    """仅为本地重排补入尚未出现在原问题中的书面用语"""
    terms = [
        terms
        for keys, terms in _ALIASES
        if any(key in query for key in keys) and not any(term in query for term in terms.split())
    ]
    return ' '.join([query, *terms[:2]])


def query_variants(query: str, rewrites: Sequence[str] = ()) -> tuple[str, ...]:
    """多意图拆分与同义词扩展仅用于稀疏补查，不向外部模型追加请求"""
    original = unicodedata.normalize('NFKC', query).strip()
    variants = [text.strip()[:300] for text in rewrites[:2] if text.strip()]
    clauses = [item.strip() for item in _CLAUSE.split(original) if len(item.strip()) >= 4]
    if len(clauses) > 1:
        variants.extend(clauses[:2])
    terms = [terms for triggers, terms in _ALIASES if any(key in original for key in triggers)]
    if terms:
        variants.append(' '.join(terms[:3]))
    return tuple(dict.fromkeys(text for text in variants if text != original))[:3]


def evidence_codes(text: str) -> set[str]:
    """保留完整错误码和业务单号，避免把近似编号当作依据"""
    return set(_EXACT_CODE.findall(unicodedata.normalize('NFKC', text).lower()))


def conflicting_conditions(
    hits: Sequence[KnowledgeHit], conditions: dict[str, str] | None = None
) -> dict[str, list[str]]:
    """只比较可见的高位资料，区分适用条件冲突与不同主题的无关字段"""
    if not hits:
        return {}
    choices = {key: {value} for key, value in hits[0].conditions if not conditions or key not in conditions}
    for hit in hits[1:3]:
        for key, value in hit.conditions:
            if key in choices:
                choices[key].add(value)
    return {key: sorted(values) for key, values in choices.items() if len(values) > 1}
