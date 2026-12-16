"""Conservative answer-shape checks, not query-specific aliases or gold IDs.

An entity match does not answer every question about that entity. Apply only
unambiguous requested attributes; unknown question shapes remain semantic.
"""
import re
import unicodedata
from eimemory.recall.task_queries import (task_recall_mode, supports_task_evidence,
    supports_release_status_evidence, _STATE_FACT, _HISTORY_FACT, _RELEASE_ASSERTION, _RELEASE_NONFACT)

_MONEY_QUESTION = re.compile(
    r'多少钱|(?:金额|总金额|价格|单价|总价|费用|花费|售价|造价|成本|报价).{0,8}(?:多少|几元)|'
    r'how\s+much\b.{0,100}\b(?:cost|pay|paid|spend|spent|price)\b|'
    r'\b(?:price|cost)\s+(?:of|for)\b', re.I)
_NUMBER = r'(?:\d+(?:[,.]\d+)*|[零〇一二两三四五六七八九十百千万亿]+)'
_MONEY_FACT = re.compile(
    rf'(?:[¥￥$€£]|USD\s*|CNY\s*|RMB\s*|EUR\s*){_NUMBER}|'
    rf'{_NUMBER}\s*(?:万|亿)?\s*(?:元|块钱|美元|美金|欧元|英镑|日元|港币|人民币|USD|CNY|RMB|EUR|dollars?)\b|'
    rf'{_NUMBER}\s*(?:万|亿)?\s*(?:元|块钱|美元|美金|欧元|英镑|日元|港币|人民币)|'
    rf'(?:金额|总金额|价格|单价|总价|费用|花费|售价|造价|成本|报价|支付|购入价)\s*(?:为|是|约|大约|大概|[:：=])?\s*{_NUMBER}|'
    r'免费|无需付费|零费用|\bfree\s+of\s+charge\b', re.I)


# Structured identifiers are constraints, unlike ordinary semantic query terms.
_VERSION = re.compile(r'(?<![A-Za-z0-9_.])v?(\d+\.\d+(?:\.\d+)+(?:-[A-Za-z0-9_.-]+)?)(?![A-Za-z0-9_.])', re.I)
_PROJECT = re.compile(r'项目\s*([A-Za-z][A-Za-z0-9_-]*)|(?:项目|project)\s+([\w-]+)|([\w-]+?)项目', re.I)
# Time/deixis before 项目 is grammar, not an explicit project identity.
_NON_PROJECT_PREFIXES = frozenset({
    '现在', '目前', '当前', '这个', '那个', '本', '该', '上述', '有关', '相关',
    '所有', '全部', '任何', '其他', '其它', '某个', '某',
    '新', '旧', '老', '昨天', '前天', '明天', '上次', '本次', '这次', '那次',
    '手上', '手里', '手头', '手边',
})
# Structural rule for the span before 项目:
#   project-identity := GrammarFrame* + ContentName (+ linking 的)?
# GrammarFrame is closed-class specifier material (pronoun, optionally
# pluralised with 们; speaker/group noun; demonstrative; time/deixis;
# quantifier; ordinal/recency), each with optional 的, plus of-marked
# selectors (evaluative adjective or locative-possessive shell + 的).
# Matching is longest-frame, never first-alternation, so 本来/本次 win over 本.
# Leading frames are peeled first; only then is a trailing 的 examined, and it
# is dropped only as a linker between a multi-char name and 项目, never when it
# ends a content word (新的目的项目 -> 目的, 目的, 别的) or when the material
# before it is itself 的-final (目的的).
# A bare single-char demonstrative/determinative (本/该/此/某) is a frame only
# when nothing follows it (本项目); otherwise it may start a longer word or a
# place phrase (本溪, 此刻, 本省, 该市, 某市) and stays. With 的 it is always a
# frame (本的石湾项目). Bare single-char pronouns still frame a following name
# (我石湾项目 -> 石湾).
# Open-class content such as 目的 stays in the name. Frames are grammatical
# classes, not a growing list of full "<phrase>的" strings.
_PRONOUN_STEMS = (
    '我们', '你们', '他们', '她们', '它们', '咱们', '人家',
    '我', '你', '他', '她', '它', '咱', '您', '俺',
)
_FUNCTION_STEMS = _PRONOUN_STEMS + (
    '本人', '自己', '大家', '各位', '诸位',
    '这个', '那个', '这些', '那些', '这边', '那边', '这里', '那里', '这儿', '那儿',
    '此', '该', '本',
    '现在', '目前', '当前', '如今', '眼下', '今天', '昨天', '前天', '明天',
    '最近', '刚才', '之前', '以前', '原来', '本来', '当时',
    '所有', '全部', '任何', '其他', '其它', '每个', '各个', '某个', '某', '一切',
    '上一次', '这一次', '上次', '本次', '这次', '那次',
)
_OF_MARKED_STEMS = ('新', '旧', '老', '手上', '手里', '手头', '手边')
# Single-char demonstratives/determinatives that also begin content words.
_BOUND_SINGLE_STEMS = frozenset({'此', '该', '本', '某'})
_SINGLE_PRONOUNS = frozenset(stem for stem in _PRONOUN_STEMS if len(stem) == 1)


def _frame_variants(stem: str) -> tuple[str, ...]:
    """A single-char pronoun may be pluralised with 们 (俺们, 您们)."""
    if stem in _SINGLE_PRONOUNS:
        return (stem, stem + '们')
    return (stem,)


def _strip_trailing_linking_de(value: str) -> str:
    """Drop a trailing linker 的 only between a multi-char name and 项目."""
    if not value.endswith('的') or len(value) <= 1:
        return value
    before = value[:-1]
    # 目的/别的: single char + 的 is the content word, not name+linker.
    # 目的的: before is already 的-final content; keep the outer 的 with it.
    if len(before) >= 2 and not before.endswith('的'):
        return before
    return value


def _leading_grammar_frame_len(value: str) -> int:
    """Longest GrammarFrame prefix length, or 0 if none applies."""
    best = 0
    for base in _FUNCTION_STEMS:
        for stem in _frame_variants(base):
            with_de = stem + '的'
            if value.startswith(with_de) and len(with_de) > best:
                best = len(with_de)
            if value.startswith(stem) and len(stem) > best:
                rest = value[len(stem):]
                # Bare 本/该/此/某 only frame an empty remainder; a following
                # character may belong to the same word (本溪, 此刻, 某市).
                if stem in _BOUND_SINGLE_STEMS and rest != '':
                    continue
                best = len(stem)
    for stem in _OF_MARKED_STEMS:
        with_de = stem + '的'
        if value.startswith(with_de) and len(with_de) > best:
            best = len(with_de)
    return best


def _strip_project_grammar_frames(value: str) -> str:
    """Peel GrammarFrame*, then a safe trailing linking 的; keep ContentName."""
    while value:
        frame_len = _leading_grammar_frame_len(value)
        if frame_len <= 0:
            break
        value = value[frame_len:]
    value = _strip_trailing_linking_de(value)
    # A leftover linker fragment (他的的项目) names no project.
    return '' if value == '的' else value
_MODEL_QUESTION = re.compile(r'型号|哪款|什么款|\b(?:model|which device)\b', re.I)
_OBJECTS = (('phone', r'手机|电话|智能机|\b(?:phone|handset|smartphone)\b'),
            ('computer', r'电脑|笔记本|\b(?:laptop|computer)\b'),
            ('router', r'路由器|\brouter\b'))


_SECRET_QUESTION = re.compile(
    r'口令|密码|通行证|凭证|密钥|令牌|'
    r'\b(?:password|passwd|secret|credential|api[_\s-]?key|access[_\s-]?token)\b',
    re.I)
# Require an asserted secret value — procedure text about the same entity is not enough.
_SECRET_FACT = re.compile(
    r'(?:口令|密码|通行证|凭证|密钥|令牌|password|passwd|secret|credential|token|api[_\s-]?key)\s*'
    r'(?:为|是|is|[:：=])\s*\S+',
    re.I)


# The knowledge layer already distinguishes constraint units from facts/persona.
# Recognize the requested property, independent of project names or releases.
_CONSTRAINT_FACT = re.compile(
    r'(?:必须|不得|禁止|需要|须)(?!什么|哪些|吗)\S+|'
    r'(?:要求|规则|约束|标准|条件)\s*[:：]\s*\S+|'
    r'\b(?:must|shall|required|requires?)\s+\S+', re.I)

# Mentioning a standard, production rule or conditional model is not a request
# for constraints. Unlike task-intent suppression, admission needs a question
# about the property (or a noun-phrase lookup ending in that property).
_CONSTRAINT_REQUEST = re.compile(
    r'(?:什么|哪些|何种)[^。！？!?\n，,；;]{0,16}(?:要求|规则|约束|标准|条件)|'
    r'(?:要求|规则|约束|标准|条件)\s*(?:是什么|有哪些|是哪些|有哪|如何|怎么|怎样|吗|[？?]|$)|'
    r'\b(?:what|which|list|show)\b[^.!?\n]{0,64}\b(?:requirements?|rules?|constraints?|criteria|conditions?)\b|'
    r'\b(?:requirements?|rules?|constraints?|criteria|conditions?)\s*\??$', re.I)

_PROCEDURE_REQUEST = re.compile(
    r'(?:如何|怎样|怎么(?!样|了))\s*(?=[\u4e00-\u9fffA-Za-z])|'
    r'(?:步骤|流程|顺序)\s*(?:是什么|有哪些|如何|怎么|怎样|[？?]|$)|'
    r'\bhow\s+(?:to|should|do\s+(?:i|we))\b|'
    r'\b(?:what|which|show|list)\b[^.!?\n]{0,48}\b(?:steps?|procedures?|workflow|checklist)\b|'
    r'\b(?:steps?|procedures?|workflow|checklist)\s*\??$', re.I)
_RELEASE_TOPIC = re.compile(r'部署|发布|上线|回滚|\b(?:deploy\w*|release|rollout|rollback)\b', re.I)
# An outcome word alone is a topic lookup (e.g. "deployment rollback").
# Unversioned state requests need a state property or an actual question form.
_RELEASE_STATE_REQUEST = re.compile(
    r'状态|结果|进展|进度|情况|是否|'
    r'(?:部署|发布|上线|成功|失败|回滚|阻塞|完成)(?:了)?(?:吗|么|了没|了没有)\s*[？?]?$|'
    r'\b(?:status|result|progress)\b|'
    r'^\s*(?:is|are|was|were|has|have|had|did)\b[^.!?\n]{0,128}'
    r'\b(?:deployed|deploying|succeed(?:ed)?|fail(?:ed)?|blocked|complete(?:d)?|rolled\s+back)\b', re.I)
_CAUSAL_REQUEST = re.compile(r'为什么|为何|原因|怎么会|\b(?:why|root cause|what caused)\b', re.I)
_ABSOLUTE_DATE = re.compile(r'(?<!\d)(\d{4})(?:-|年)(\d{1,2})(?:-|月)(\d{1,2})(?:日)?(?!\d)')


def is_procedure_request(query: str) -> bool:
    """Require a request for guidance, not merely a deployment-related noun."""
    text = str(query or '')[:16000]
    return not _CAUSAL_REQUEST.search(text) and bool(_CONSTRAINT_REQUEST.search(text) or _PROCEDURE_REQUEST.search(text)
                or (re.search(r'(?:先|首先)[^。！？!?\n]{0,40}(?:再|然后)', text)
                    and not _RELEASE_STATE_REQUEST.search(text)))


def _absolute_dates(text: str) -> set[tuple[int, int, int]]:
    return {tuple(int(part) for part in match.groups()) for match in _ABSOLUTE_DATE.finditer(text)}


def _release_identity_matches(query: str, sentence: str, aliases=()) -> bool:
    """Keep project, release and explicit date on the actual status assertion."""
    requested_dates = _absolute_dates(query)
    if (not supports_query_identity(query, sentence, aliases)
            or not requested_dates.issubset(_absolute_dates(sentence))):
        return False
    requested_versions = {value.casefold() for value in _VERSION.findall(query)}
    project = explicit_project(query).casefold()
    versions = list(_VERSION.finditer(sentence))
    dates = list(_ABSOLUTE_DATE.finditer(sentence))
    for assertion in _RELEASE_ASSERTION.finditer(sentence):
        preceding = [match for match in versions if match.end() <= assertion.start()]
        following = [match for match in versions if match.start() >= assertion.end()]
        if preceding or following:
            # The first post-verb version is the deployment target; later
            # comparison/rollback versions must not answer for that target.
            version = preceding[-1] if preceding else following[0]
            if requested_versions and version.group(1).casefold() not in requested_versions:
                continue
            subject = re.search(r'([A-Za-z][A-Za-z0-9_-]*)\s*(?:(?:version|release|build)\s+)?$',
                                sentence[:version.start()], re.I) if preceding else None
            if (project and subject and subject.group(1).casefold() != project
                    and subject.group(1).casefold() not in {'version', 'release', 'build', 'for', 'to', 'from', 'at', 'on'}):
                continue
        if requested_dates and dates:
            before = [match for match in dates if match.end() <= assertion.start()]
            date = before[-1] if before else dates[0]
            if tuple(int(part) for part in date.groups()) not in requested_dates:
                continue
        return True
    return False


_CONTEXT_ENTITIES_SUFFIX = re.compile(
    r"(?:\r?\n|\s+)Context entities:\s*.*\Z",
    re.IGNORECASE | re.DOTALL,
)


def admission_query(query: str) -> str:
    """Host wording used for attribute / identity / lexical admission.

    Proactive retrieval may append ``Context entities: …`` so elliptical
    follow-ups resolve. That suffix is retrieval context only: scoring it
    as part of the admission query dilutes lexical rates and can impose
    version identity constraints the user never asked.
    """
    text = str(query or "").strip()
    if not text:
        return ""
    return _CONTEXT_ENTITIES_SUFFIX.sub("", text).strip()


def requested_attribute(query: str) -> str:
    query = str(query or '')[:16000]
    if _MONEY_QUESTION.search(query):
        return 'money'
    if _SECRET_QUESTION.search(query):
        return 'secret'
    if _CONSTRAINT_REQUEST.search(query.strip()):
        return 'constraint'
    if ((_RELEASE_TOPIC.search(query)
         or _VERSION.search(query) and re.search(r'验收|\bacceptance\b', query, re.I))
            and (_VERSION.search(query) or _RELEASE_STATE_REQUEST.search(query))
            and not is_procedure_request(query) and not _CAUSAL_REQUEST.search(query)):
        return 'release_status'
    if _MODEL_QUESTION.search(query):
        for name, pattern in _OBJECTS:
            if re.search(pattern, query, re.I):
                return 'model_' + name
    mode = task_recall_mode(query)
    return f'task_{mode}' if mode else ''


def supports_requested_attribute(attribute: str, evidence: str) -> bool:
    if attribute == 'constraint':
        return bool(_CONSTRAINT_FACT.search(evidence)) and not re.search(r'[？?]|未知|未记录|未确定', evidence)
    if attribute == 'secret':
        return bool(_SECRET_FACT.search(evidence))
    if attribute == 'release_status':
        # Negative/current/rolling outcomes answer a status request too. Keep
        # the original assertion; admission does not turn it into a success.
        return supports_release_status_evidence(evidence)
    if attribute in {'task_status', 'task_history'}:
        return supports_task_evidence(attribute.removeprefix('task_'), evidence)
    if attribute.startswith('model_'):
        pattern = dict(_OBJECTS).get(attribute[6:], r'(?!)')
        return any(re.search(pattern, sentence, re.I)
                   and re.search(r'(?:型号|\bmodel)(?:\s*(?:为|是|is|[:：]))?\s*[A-Za-z0-9\u4e00-\u9fff][\w -]+|(?:手机|电话|电脑|笔记本|路由器)(?:为|是|[:：])[^，。？?]+|\b(?:phone|handset|laptop|computer|router)\s+is\s+[A-Z][\w-]+(?:\s+[A-Z0-9][\w-]+)+', sentence)
                   and not re.search(r'未知|未记录|不清楚|不知道|什么|哪款|是坏的|没电|丢失|\b(?:unknown|not recorded|broken|lost)\b|[？?]', sentence)
                   for sentence in re.split(r'[。\n]', evidence))
    return not attribute or (attribute == 'money' and bool(_MONEY_FACT.search(evidence)))



def explicit_project(query: str) -> str:
    match = _PROJECT.search(query)
    # A suffix match starting inside a release token is not a project name
    # (e.g. the "29的" in "Alpha v1.14.29的项目"). Use the named-release
    # fallback below instead of letting one identifier consume another.
    if match and not any(v.start() <= match.start() < v.end() for v in _VERSION.finditer(query)):
        value = next(v for v in match.groups() if v)
        # In coordinated generic nouns (项目预算与项目进度), the lazy
        # suffix matcher spans from the first 项目 to the second. That span is
        # grammar, not an explicit project identity; leave it to semantic review.
        coordinated_generic = bool(re.fullmatch(r'项目.+(?:和|与|及|以及)', value))
        # Peel GrammarFrame* and a trailing linking 的 (石湾的项目 / 我们现在的石湾项目).
        # Open-class content such as 目的 stays. If nothing real remains, no project.
        value = _strip_project_grammar_frames(value)
        if (value
                and value not in {'这个', '当前', '所有', '全部'}
                and value not in _NON_PROJECT_PREFIXES
                and not coordinated_generic):
            return value
    # Named software followed by a requested release is also an explicit entity.
    match = re.search(r'([A-Za-z][\w-]*)\s+v?\d+\.\d+', query)
    return match.group(1) if match else ''


def supports_query_identity(query: str, evidence: str, aliases=()) -> bool:
    text = unicodedata.normalize('NFKC', evidence).casefold()
    if any(version.casefold() not in {v.casefold() for v in _VERSION.findall(text)}
           for version in _VERSION.findall(query)):
        return False
    project = explicit_project(query).casefold()
    if project:
        # Explicit record aliases are authority-owned, never inferred from similarity.
        if project not in {str(a).casefold() for a in aliases}:
            pattern = (r'(?<![A-Za-z0-9_-])' + re.escape(project) + r'(?![A-Za-z0-9_-])'
                       if project.isascii() else re.escape(project))
            if not re.search(pattern, text):
                return False
    return True


# Bind each amount to its own monetary role, rather than any nearby number.
_MONEY_ROLES = {
    'contract_total': r'(?:合同|合约)(?:总金额|金额|总价|价款)|合同价值',
    'prepayment': r'预付款|首付款|定金',
    'budget': r'预算',
    'installment': r'分期付款|本期款|尾款',
    'unit_price': r'单价',
}
_CURRENCY_AMOUNT = rf'(?:(?:人民币|USD|CNY|RMB|EUR|[¥￥$€£])\s*{_NUMBER}(?:万|亿)?(?:元)?|{_NUMBER}\s*(?:万|亿)?\s*(?:元|美元|人民币|USD|CNY|RMB|EUR))'
# States and changes require the same factual context across commas. Numeric
# grouping must not remove either the owner or a condition on the assertion.
_MONEY_CHANGE_NONFACT = re.compile(
    r'(?P<state>未知|不详|不确定|不清楚|未|没有|没|不是|并非|不为|不曾|不予|不再|'
    r'不(?:改|调整|变更|实施|执行|生效|落实|落地)|\b(?:unknown|unconfirmed|not|never)\b)|'
    r'(?P<context>[？?]|是否|能否|可否|吗(?:$|[，,；;！!])|'
    r'如果|假如|假设|倘若|一旦|若|除非|只有|否则|前提|条件是|条件为|'
    r'(?:获批|批准|通过|确认)(?:后|时)|建议|提议|推荐|要求|请|希望|考虑|申请|'
    r'计划|提案|草案|打算|准备|拟|预计|预期|将|应该|应当|可能|或许|待|'
    r'需(?:要)?(?:获批|批准|审批|确认|实施|执行|生效|落实)|'
    r'\b(?:if|unless|once|will|would|could|should|must|may|might|whether|'
    r'plan(?:ned)?|intend(?:ed)?|recommend(?:ed)?)\b)', re.I)


def _supports_money_role(query: str, evidence: str, aliases=()) -> bool:
    role = next((name for name, pattern in _MONEY_ROLES.items()
                 if re.search(pattern, query, re.I)), '')
    if not role:
        return supports_requested_attribute('money', evidence)
    assertion = re.compile('(?:' + _MONEY_ROLES[role] + r')\s*(?:为|是|约为|约|共计|合计|[:：=])?\s*'
                           + _CURRENCY_AMOUNT, re.I)
    change_assertion = re.compile('(?:' + _MONEY_ROLES[role]
                                  + r')\s*(?:已(?:经)?\s*)?(?:改为|调整为|变更为)\s*'
                                  + _CURRENCY_AMOUNT, re.I)
    project = explicit_project(query).casefold()
    allowed_projects = {project, *(str(alias).casefold() for alias in aliases)}

    def owned(sentence):
        projects = {next(v for v in match.groups() if v).casefold()
                    for match in _PROJECT.finditer(sentence)}
        return not (project and projects - allowed_projects)

    def factual(sentence):
        # Recognized identity spans are names, not modal assertions. Keep the
        # original sentence for ownership and role/amount matching.
        context = _PROJECT.sub(lambda match: ' ' * len(match[0]), sentence)
        # Explicit record aliases authorize ownership, never erasure of prose.
        # A bare name equal to "if" can still introduce a condition even when
        # immediately followed by a monetary role.
        other_roles = '|'.join(pattern for name, pattern in _MONEY_ROLES.items() if name != role)
        for clause in re.split(r'[，；;]|(?<!\d),|,(?!\d)', context):
            # A standalone other-role clause owns its local unknown/negative
            # state. Conditions, plans and questions still constrain the whole
            # sentence, including when they occur beside another role.
            independent = (re.match(r'\s*(?:' + other_roles + r')', clause, re.I)
                           and not re.search(_MONEY_ROLES[role], clause, re.I))
            if any(not (independent and match.lastgroup == 'state')
                   for match in _MONEY_CHANGE_NONFACT.finditer(clause)):
                return False
        return True

    previous = ''
    for sentence in re.split(r'[。\n]', evidence):
        sentence = sentence.strip()
        identity = supports_query_identity(query, sentence, aliases)
        # Explicit anaphora may inherit the immediately preceding contract's
        # project. Do not transfer identity to another project's amount.
        if (not identity and re.match(r'^(?:该|此|这份)合同', sentence)
                and '合同' in previous and owned(previous)
                and factual(previous)
                and supports_query_identity(query, previous, aliases)):
            identity = True
        if identity and owned(sentence) and factual(sentence):
            # _NUMBER already accepts digit-comma-digit amounts. Keep their
            # grouping inside this monetary clause without joining prose.
            for clause in re.split(r'[，；;]|(?<!\d),|,(?!\d)', sentence):
                if assertion.search(clause) or change_assertion.search(clause):
                    return True
        previous = sentence
    return False


def _supports_bound_attribute(query: str, evidence: str, attribute: str, aliases) -> bool:
    project = explicit_project(query).casefold()
    previous = ''
    # ponytail: only a standalone heading and its next bounded line inherit
    # identity; general discourse/coreference needs grounded source structure.
    bounded = evidence[:4096]
    if attribute == 'release_status':
        # Preserve the whole sentence's modality before separating identity
        # clauses. "If approved, X is deployed" and "X succeeded, or failed?"
        # cannot become factual by dropping their other half at a comma.
        statements = re.split(r'([。!?！？\n]|(?<=\.)\s+)', bounded)
        for index in range(0, len(statements), 2):
            ending = statements[index + 1] if index + 1 < len(statements) else ''
            if _RELEASE_NONFACT.search(statements[index]) or ending in {'?', '？'}:
                statements[index] = ''
        bounded = ''.join(statements)
    separators = r'([。!?！？\n；;，,]|(?<=\.)\s+)' if attribute == 'release_status' else r'([。!?！？\n])'
    parts = re.split(separators, bounded)
    for index, part in enumerate(parts):
        if part == '\n' or attribute == 'release_status' and part in {'，', ','}:
            continue
        sentence = part.strip()
        projects = {next(v for v in m.groups() if v).casefold()
                    for m in _PROJECT.finditer(sentence)}
        conflicting = bool(project and projects - {project})
        question = (attribute == 'constraint' and index + 1 < len(parts) and parts[index + 1] in '?!？！')
        if not conflicting and not question and supports_requested_attribute(attribute, sentence):
            identity = (_release_identity_matches(query, sentence, aliases) if attribute == 'release_status'
                        else supports_query_identity(query, sentence, aliases))
            if identity:
                return True
            heading = re.sub(r'^#{1,6}\s+', '', previous).rstrip(':：').strip()
            heading_project = _VERSION.sub('', heading).strip()
            if attribute == 'release_status':
                heading_project = _ABSOLUTE_DATE.sub('', heading_project).strip()
            versions = {v.casefold() for v in _VERSION.findall(heading)}
            # Full-match syntax prevents notifications or other prose becoming
            # an implicit identity grant. Versions belong to this heading only;
            # an explicit different version in the assertion overrides it.
            if (len(previous) + len(sentence) <= 512
                    and (_PROJECT.fullmatch(heading_project)
                         or versions and heading_project.casefold() == project)
                    and supports_query_identity(query, heading)
                    and not {v.casefold() for v in _VERSION.findall(sentence)} - versions
                    and not projects
                    and (attribute != 'release_status'
                         or (_absolute_dates(query).issubset(_absolute_dates(heading + ' ' + sentence))
                             and (not _absolute_dates(sentence)
                                  or _absolute_dates(query).issubset(_absolute_dates(sentence)))))
                    and (_STATE_FACT.match(sentence)
                         or attribute == 'release_status' and _RELEASE_ASSERTION.match(sentence)
                         or attribute == 'task_history' and _HISTORY_FACT.match(sentence)
                         or attribute == 'constraint' and _CONSTRAINT_FACT.match(sentence))):
                return True
        previous = sentence
    return False


def supports_answer_requirements(query: str, evidence: str, aliases=()) -> bool:
    # Project/version identity always comes from the full query. A real project
    # named in a preamble (石湾项目，能有啥副业可以做) must still constrain
    # evidence. Time/deixis before 项目 (现在/目前/当前) is already rejected by
    # explicit_project, so the false「现在项目」identity does not return.
    attribute = requested_attribute(query)
    if not supports_query_identity(query, evidence, aliases):
        return False
    if attribute in {'task_status', 'task_history'} and not supports_requested_attribute(attribute, evidence):
        return False
    if attribute in {'release_status', 'task_status', 'task_history', 'constraint'}:
        return _supports_bound_attribute(query, evidence, attribute, aliases)
    subject = ''
    if attribute.startswith('model_'):
        match = re.match(r'^(?:请问)?(.+?)(?:(?:现在|目前)?(?:使用|用)(?:的|的是)?|的)(?:哪款|什么款)?(?:手机|电话|电脑|笔记本|路由器)', query)
        if match and match.group(1) not in {'我', '用户', '自己', '这台', '这个'}:
            subject = match.group(1)
    if subject and subject.casefold() not in evidence.casefold() and subject.casefold() not in aliases:
        return False
    if attribute == 'money' and any(re.search(p, query, re.I) for p in _MONEY_ROLES.values()):
        return _supports_money_role(query, evidence, aliases)
    if attribute == 'money' and explicit_project(query):
        # A number belonging to a second project cannot fill the first one's
        # missing property. Require identity and amount in the same sentence.
        return any(supports_query_identity(query, sentence, aliases)
                   and supports_requested_attribute(attribute, sentence)
                   for sentence in re.split(r'[。\n]', evidence))
    return supports_requested_attribute(attribute, evidence)
