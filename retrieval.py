"""Local document extraction and lexical retrieval for the prototype.

This module deliberately does not generate answers or infer whether a document
is current. Returned passages are evidence for a person to inspect.
"""
from __future__ import annotations

from collections import Counter
import math
from pathlib import Path
import re
from glossary import TERMS

MAX_FILE_SIZE = 10 * 1024 * 1024
MAX_DOCX_XML_SIZE = 20 * 1024 * 1024
_WORDS = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_SHORT_ABBREVIATIONS = frozenset(term for term in TERMS if len(term) == 2 and term.isalnum())
_STOPWORDS = frozenset("""а без более бы был была были было быть в вам вас весь во все всего всех вы где да для до его ее ей если есть еще же за из или им их к как какой какая какое какие кем когда кого которая которые который ли мне мы на над наш не него нее них но о об она они оно он от по под при про с со так также такой там то того той том ту у уже у кого чем что чтобы этот эта эти это я кто где зачем почему можно нужно надо должен должна должны необходимо пожалуйста скажите подскажите найти вопрос ответ""".split())


def customer_query_fallback(query):
    """Offer a disclosed search alternative, not an equivalence of legal roles."""
    forms = {'клиент':'заказчик', 'клиента':'заказчика', 'клиенту':'заказчику',
             'клиентом':'заказчиком', 'клиенте':'заказчике'}
    changes = {}
    def replace(match):
        original = match.group()
        replacement = forms[original.casefold()]
        changes[original] = replacement
        return replacement
    rewritten = re.sub(r'(?<![\w-])(?:клиентом|клиента|клиенту|клиенте|клиент)(?![\w-])',
                       replace, query, flags=re.IGNORECASE)
    return rewritten, changes


def extract_text(filename: str, data: bytes) -> str:
    """Compatibility wrapper around the bounded, single-pass document reader."""
    from document_processing import extract_document
    if Path(filename).suffix.lower() not in ('.txt', '.md', '.docx'):
        raise ValueError('Поддерживаются файлы TXT, MD и DOCX.')
    return extract_document(filename, data)['text']


# This small, explicit domain vocabulary is deliberately conservative. It is
# not a general semantic model: in particular approving is not signing.
_CONCEPTS = {
    'action:sign': ('подписыва', 'подписыв', 'подписал', 'подписала', 'подписали', 'подписать', 'подпиш', 'подпись', 'подписи', 'подпишет'),
    'action:conclude': ('заключа', 'заключен', 'заключит', 'заключив', 'заключить'),
    'action:terminate': ('расторг', 'расторж', 'прекращен', 'прекраща'),
    'action:approve': ('согласов', 'согласу', 'одобр', 'визир'),
    'action:check': ('проверк', 'проверя', 'проверит', 'проверил', 'проверить', 'проверен'),
    'action:store': ('хранен', 'хранит', 'хранят', 'хранить', 'хранил'),
    'action:prepare': ('подготов', 'подготавли', 'составлен', 'составля'),
    'action:responsible': ('отвеча', 'ответствен'),
    'action:change': ('изменен', 'изменя', 'изменит', 'корректиров'),
    'action:pay': ('оплат', 'оплачив', 'заплат', 'платеж', 'платит'),
    'action:issue': ('выдач', 'выдае', 'выдать', 'выдал', 'выдан'),
    'action:return': ('возвраща', 'возврат', 'вернут', 'верн'),
    'action:create': ('созда', 'создан', 'создад', 'заводит', 'заводя', 'завест', 'завел', 'завела'),
    'action:delete': ('удаля', 'удалит', 'удален', 'удалить', 'удалил'),
    'action:destroy': ('уничтож',),
    'action:restore': ('восстанов', 'восстанавл'),
    'action:cancel': ('отменя', 'отменит', 'отменен', 'отменить', 'отменил', 'аннулир'),
    'action:reject': ('отклоня', 'отклонит', 'отклонен', 'отклонить', 'отклонил', 'отказыва', 'отказат'),
    'qualifier:temporary': ('времен', 'временн'),
    'qualifier:permanent': ('постоян',),
    'concept:contract': ('договор', 'контракт', 'соглашени'),
    'concept:agent': ('агентск', 'агентом', 'агента', 'агенту', 'посредническ'),
    'concept:employment': ('трудов',),
    'concept:computer': ('ноутбук', 'компьютер', 'лэптоп'),
    'concept:account': ('аккаунт', 'учетка'),
    'concept:employee': ('сотрудник', 'работник'),
}
_SUFFIXES = tuple(sorted((
    'иями', 'яями', 'ами', 'ями', 'ого', 'его', 'ому', 'ему', 'ыми', 'ими',
    'ая', 'яя', 'ое', 'ее', 'ые', 'ие', 'ый', 'ий', 'ой', 'ую', 'юю',
    'ах', 'ях', 'ом', 'ем', 'ам', 'ям', 'ов', 'ев', 'ей', 'ию', 'ия',
    'ии', 'ие', 'иям', 'иях', 'а', 'я', 'у', 'ю', 'ы', 'и', 'е', 'ь',
), key=len, reverse=True))


def _canonical(word: str) -> str:
    # Short passive forms like 'подписан' express the signing action;
    # 'подписанный', 'подписант' and 'подписания' alone need not name a signer.
    if word.startswith('подписан') and not word.startswith(('подписанн', 'подписант', 'подписани')):
        return 'action:sign'
    for concept, prefixes in _CONCEPTS.items():
        if word.startswith(prefixes):
            return concept
    if word.isdigit() or not re.fullmatch(r'[а-я]+', word):
        return word
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[:-len(suffix)]
    return word


def _surface_tokens(text: str) -> list[str]:
    normalized = text.replace('ё', 'е').replace('Ё', 'Е')
    # A commonly used two-word entity; this is a limited synonym rule.
    normalized = re.sub(r'\bучетн[а-я]*\s+запис[а-я]*\b', 'аккаунт', normalized, flags=re.IGNORECASE)
    tokens = []
    for match in _WORDS.finditer(normalized):
        raw = match.group()
        word = raw.lower()
        if raw in _SHORT_ABBREVIATIONS or (len(word) >= 3 and word not in _STOPWORDS):
            tokens.append(word)
    return tokens


def _tokens(text: str) -> list[str]:
    return [_canonical(word) for word in _surface_tokens(text)]


# Limited examples of distinct actions ensure a misspelling of one action is not
# mistaken for an unrelated source merely because its subject matches. These
# are part of the local vocabulary, not an external spelling dictionary.
_ACTION_FORMS = {
    'подписывает': 'action:sign', 'подписать': 'action:sign',
    'расторгает': 'action:terminate', 'расторгнуть': 'action:terminate',
    'согласует': 'action:approve', 'согласовать': 'action:approve',
    'проверяет': 'action:check', 'проверить': 'action:check',
    'создает': 'action:create', 'создать': 'action:create',
    'удаляет': 'action:delete', 'удалить': 'action:delete',
    'уничтожает': 'action:destroy', 'уничтожить': 'action:destroy',
    'восстанавливает': 'action:restore', 'восстановить': 'action:restore',
    'оплачивает': 'action:pay', 'оплатить': 'action:pay',
    'возвращает': 'action:return', 'вернуть': 'action:return',
    'выдает': 'action:issue', 'выдать': 'action:issue',
    'отменяет': 'action:cancel', 'отменить': 'action:cancel',
    'отклоняет': 'action:reject', 'отклонить': 'action:reject',
    'агентский': 'concept:agent', 'трудовой': 'concept:employment',
    'договор': 'concept:contract', 'аккаунт': 'concept:account',
}
_CYRILLIC = 'абвгдежзийклмнопрстуфхцчшщъыьэюя'
_LATIN = 'abcdefghijklmnopqrstuvwxyz'


def _one_edit_candidate(word: str, vocabulary: dict[str, str]) -> tuple[str, str] | None:
    """Find an unambiguous one-edit vocabulary match using bounded lookups.

    Does not scan all dictionary terms, use network, or guess for ambiguous
    candidates. This is typo assistance, not language understanding.
    """
    if not 5 <= len(word) <= 24 or not word.isalpha():
        return None
    if re.fullmatch('[а-я]+', word):
        alphabet = _CYRILLIC
    elif re.fullmatch('[a-z]+', word):
        alphabet = _LATIN
    else:
        return None
    found = {}
    def consider(candidate):
        if candidate in vocabulary:
            found[candidate] = vocabulary[candidate]
    for i in range(len(word)):
        consider(word[:i] + word[i + 1:])
        if i + 1 < len(word) and word[i] != word[i + 1]:
            consider(word[:i] + word[i + 1] + word[i] + word[i + 2:])
        for char in alphabet:
            if char != word[i]:
                consider(word[:i] + char + word[i + 1:])
    for i in range(len(word) + 1):
        for char in alphabet:
            consider(word[:i] + char + word[i:])
    # Two surface forms with the same canonical concept are compatible; two
    # distinct concepts are ambiguous and must not be silently conflated.
    if len(set(found.values())) != 1:
        return None
    candidate = min(found)
    return candidate, found[candidate]


def _action_polarities(text: str, action: str) -> set[bool]:
    """Return direct action polarities; True means preceded by negation."""
    states = set()
    # Negation in an earlier sentence cannot negate a subsequent action.
    for sentence in re.split(r'[.!?;:\n]+', text.lower().replace('ё', 'е')):
        # A sentence saying information is unavailable is not evidence that the action occurred.
        if (re.search(r'\bне\s+(?:описан|описыв|указан|определен|известен|известно|сообщает|упомина)', sentence)
                or re.search(r'\b(?:отсутствует|отсутствуют|отсутствовали|отсутствовала|отсутствовало)\b', sentence)):
            continue
        words = [m.group() for m in _WORDS.finditer(sentence)]
        for i, word in enumerate(words):
            if _canonical(word) != action:
                continue
            previous = words[max(0, i - 3):i]
            negated = False
            if 'не' in previous:
                suffix = previous[previous.index('не') + 1:]
                # Common constructions negate a modifier, not the action.
                negated = not suffix or suffix[0] not in ('только', 'позднее', 'ранее', 'более', 'менее', 'реже')
            if any(token.startswith('запрещ') or token == 'нельзя' for token in previous):
                negated = 'не' not in previous
            states.add(negated)
    return states


_POINT_START = re.compile(r'^(\d{1,3}(?:\.\d{1,3}){1,4})\.?(?=[ \t]|$)')


def _paragraph_units(text):
    """Keep an immediately attached 'Важно' note with its numbered paragraph."""
    start = 0
    numbered = bool(_POINT_START.match(text.lstrip()))
    for gap in re.finditer(r'\n[\t \r]*\n(?:[\t \r]*\n)*', text):
        following = gap.end()
        if numbered and re.match(r'[ \t]*Важно[!:]', text[following:following + 32], re.I):
            continue
        block = text[start:gap.start()].strip()
        if block:
            yield block
        start = following
        numbered = bool(_POINT_START.match(text[start:start + 64].lstrip()))
    tail = text[start:].strip()
    if tail:
        yield tail


def _chunks(text: str, target: int = 750) -> list[str]:
    """Split into bounded readable passages without losing paragraph text."""
    paragraphs = _paragraph_units(text)
    units = []
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        while len(para) > target:
            cut = para.rfind(' ', 0, target + 1)
            if cut < target // 2:
                cut = target
            units.append(para[:cut].strip())
            para = para[cut:].strip()
        if para:
            units.append(para)
    chunks, current = [], ''
    for unit in units:
        if current and len(current) + len(unit) + 2 > target:
            chunks.append(current)
            current = unit
        else:
            current = f'{current}\n\n{unit}' if current else unit
    if current:
        chunks.append(current)
    return chunks


def contract_subqueries(query: str) -> list[str]:
    """Split only an explicit coordination of two different contract types."""
    match = re.search(r'\b(агентск[а-яё]*|трудов[а-яё]*)\s+и\s+(агентск[а-яё]*|трудов[а-яё]*)\b', query, re.IGNORECASE)
    if not match or match.group(1).lower().startswith(match.group(2)[:6].lower()):
        return [query]
    return [query[:match.start()] + group + query[match.end():] for group in match.groups()]


def strip_polite_intro(query):
    query = re.sub(r'^(?:\s*(?:коллеги,|добрый день!|вопрос от команды:)\s*)+', '', query, count=1, flags=re.I)
    return re.sub(r'^\s*(?:(?:подскажите|скажите|расскажите|напомните|уточните),\s*(?:пожалуйста,\s*)?|(?:хочу уточнить|помогите уточнить|с кем внутри команды свериться):\s*)',
                  '', query, count=1, flags=re.IGNORECASE)


def correct_transpositions(text, vocabulary):
    """Correct an unknown word only for a unique adjacent-letter swap."""
    def repair(match):
        word = match[0].lower()
        if word in vocabulary or len(word) < 5:
            return match[0]
        candidates = {word[:i] + word[i+1] + word[i] + word[i+2:]
                      for i in range(len(word)-1)}
        found = [w for w in candidates if w in vocabulary]
        return found[0] if len(found) == 1 else match[0]
    return re.sub(r'[а-яёА-ЯЁ]+', repair, text)


def missing_condition(query):
    q = strip_polite_intro(query).strip().lower().rstrip('?! .…')
    if re.fullmatch(r'(?:кто (?:должен )?(?:это |его |её )?(?:согласовать|согласует|подписать|подписывает)|'
                    r'кто (?:за это )?(?:отвечает|ответственный)|(?:когда|в какой срок|за сколько дней) (?:это )?(?:делать|сделать))', q):
        return 'О каком документе или этапе проекта вы спрашиваете?'
    if 'если ' not in q and 'в случае ' not in q:
        return ''
    if requested_literal(query):
        return ''
    if q.count('(') > q.count(')') or re.search(r'\b(?:определяет|определил[аи]?|выявляет|выявил[аи]?|обнаруживает|обнаружил[аи]?|выясняет|выяснил[аи]?)(?:,? что)?$|\bв запросе есть темы$|\bусловия выше не выполнены$', q):
        return 'Какое именно условие возникло? Дополните вопрос: что выяснили, какие темы затронуты или какие требования не выполнены?'
    return ''


EMAIL_ADDRESS = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+", re.I)


# Broad indicators of contact information anywhere in a permitted source.
# If one occurs, normal ranking and verification still decide applicability.
_CONTACT_MARKERS = {
    'phone': re.compile(r'телефон|мобил|добавочн|позвон|звонит|доб\.\s*\d|тел\.\s*\d|\+\d|\b\d{3,}\b', re.I),
    'home': re.compile(r'адрес|прожив|жительств|пропис|улиц|проспект|переул|\b(?:ул|д|кв|пр)\.\s*\w', re.I),
    'postcode': re.compile(r'индекс|почтов|\b\d{6}\b', re.I),
    'room': re.compile(r'кабинет|комнат|помещени|при[её]мн|офис|переговорн|\bкаб\.|№\s*\d|\b\d{3,}\b', re.I),
}


def requested_contact_field(question):
    q = strip_polite_intro(question).casefold().strip().rstrip('?.! ')
    if re.match(r'^(?:каков|какой|укажите|назовите) почтовый индекс домашнего адреса\b', q):
        return 'postcode'
    if re.match(r'^(?:(?:какой|назовите|укажите|подскажите) )?личный домашний адрес\b', q):
        return 'home'
    if re.match(r'^(?:(?:какой|каков|назовите|укажите|подскажите) )?(?:(?:личный )?номер (?:личного )?(?:мобильного )?телефона|внутренний телефон)\b', q):
        return 'phone'
    if re.match(r'^в каком кабинете работает\b', q):
        return 'room'
    return None


def process_subjects(question):
    """Terms that distinguish surveying the customer from contract approval or tendering."""
    wording = question.casefold()
    subjects = [term for term in ('анкетирован', 'конкурс') if term in wording]
    if 'конкурс' in subjects and 'результат' in wording:
        subjects.append('результат')
    return tuple(subjects)


def requests_email_address(question):
    text = strip_polite_intro(question).casefold().replace('ё', 'е')
    text = re.sub(r'^точн\w*\s+', '', text)
    field = r'(?:e[‐‑–-]?mail|имейл\w*|электронн\w*\s+(?:почт\w*|адрес\w*)|почтов\w*\s+ящик\w*|почт[ау])'
    return bool(re.search(r'(?:^|\b(?:как(?:о|у|а)\w*|где|дайте|назовите|нуж\w*|подскажите|укажите|пришлите)\s+(?:найти\s+|узнать\s+)?(?:(?:точн|личн|рабоч|корпоративн)\w*\s+){0,2}|\bадрес\s+)'+field+r'\b', text))


def assignment_subject(question):
    text = strip_polite_intro(question).casefold().replace('ё', 'е')
    text = ' '.join(re.sub(r'\b(?:у нас|в итоге)\b', '', text).strip(' ?!.,').split())
    closing = re.fullmatch(r'(?:кто|какой сотрудник|какая роль) (?:закрывает|(?:должен|должна) закрыть) проект (.+)', text)
    if closing:
        subject = 'закрытие проекта '+closing[1]
    else:
        direct = re.fullmatch(r'(?:кто (?:отвечает|ответственен|ответственный)|кто несет ответственность) за (.+)', text)
        inverted = re.fullmatch(r'за (.+?)\s*,?\s*кто (?:отвечает|ответственен|ответственный)', text)
        match = direct or inverted
        if not match:
            return ''
        subject = match[1].strip(' ,')
    return re.sub(r'\b(?:в систем(?:е|ах) учета|в учетной системе)\b', 'в учетных системах', subject)


def asks_calendar_intake(question):
    text = question.casefold().replace('ё','е')
    # Stay on the standard intake rule. Other actors, objects, exceptions or
    # calendar dates require reading the complete question through normal search.
    vocabulary = set("""в на по у из ли через с со спустя после за до от дней день дня два две двое трое три
        одни одних одну один часов часа уже еще ее его эту она он работу работы взять брать принять
        принимается обязан должен может можно сможет разрешено допускается успеет успеть успевает
        па иб просто потому что так удобнее хочет сколько какой срок задает регламент нужно
        течение момента как когда какой к моменту чтобы это или рабочих рабочий днях""".split())
    stems = ('пресейл','архитектор','дирекци','заявк','назнач','календарн','сут','информационн','безопасност')
    words = re.findall(r'\w+', strip_polite_intro(text))
    if any(w not in vocabulary and not w.isdigit() and not w.startswith(stems) for w in words):
        return False
    return bool(re.search(r'\b(?:па|пресейл[- ]архитектор\w*)\b', text)
                and re.search(r'\bзаявк\w*', text)
                and re.search(r'\b(?:принять|взять|брать)\b', text)
                and re.search(r'календарн\w*\s+(?:дн\w*|день)|\bсут(?:ок|ки)\b', text))



def deadline_subject(query):
    match = re.fullmatch(r'(?:до какого (?:момента|срока)|к какому сроку|когда) (?:следует |нужно |необходимо )?оформить ([\w -]{3,70})\??',
                         strip_polite_intro(query).strip(), re.I)
    return match[1].strip() if match else ''


def formalization_deadline(quote, subject):
    body = re.sub(r'^\d+(?:\.\d+)+\.\s+', '', quote)
    pattern = (re.escape(subject) + r' долж(?:ен|на|но|ны) оформляться (?:строго )?(?:до |не позднее )')
    return body if re.match(pattern, body, re.I) and body.endswith(('.', '!')) else ''


def requested_point(query):
    """Recognize requests to read a numbered point, optionally in a named regulation."""
    point = r'(?:пункт(?:а|е)?|п\.)\s*(?P<number>\d{1,3}(?:\.\d{1,3}){1,4})'
    title = r'(?: (?:регламента|в регламенте) «(?P<title>[^«»]{1,200})»)?'
    read = (r'(?:откройте|покажите|процитируйте|нужен текст|'
            r'(?:можно (?:посмотреть|прочитать)|покажите) текст|'
            r'что (?:написано|сказано|говорится) в|о ч[её]м (?:говорится|сказано|написано) в|'
            r'какое (?:правило|требование) (?:установлено|содержится|описано) в)')
    locate = (r'(?:в каком (?:регламенте|документе) (?:искать|смотреть)|'
              r'какой (?:регламент|документ) (?:содержит|применить к вопросу о))')
    text = strip_polite_intro(query).strip()
    for prefix, suffix in ((read, title), (locate, r'(?:\?\s*покажите (?:сам пункт|его текст))?')):
        match = re.fullmatch(prefix + ' ' + point + suffix + r'[?!.]?', text, re.I)
        if match:
            return match['number'], match.groupdict().get('title') or ''
    return None


def scoped_quotation(query):
    """Return the title, optional point, and literal text of an explicit quotation check."""
    if '«' not in query or 'регламент' not in query.casefold():
        return None
    title = r'«(?P<title>[^«»\n]{1,200})»'
    quote = r'«(?P<quote>[^«»\n]+)»'
    point = r'(?P<point>\d{1,3}(?:\.\d{1,3}){1,4})'
    question = strip_polite_intro(query).strip()
    patterns = (
        rf'(?:есть ли|встречается ли) в регламенте {title} (?:точная цитата|фраза|формулировка) {quote}',
        rf'в (?:пункте |п\.\s*){point} регламента {title} (?:дословно (?:написано|сказано)|есть фраза) {quote}',
        rf'(?:проверьте|найдите) (?:дословную цитату|точную цитату|фразу) {quote} в регламенте {title}',
    )
    for pattern in patterns:
        match = re.fullmatch(pattern + r'[?!.]?', question, re.I)
        if match:
            return match['title'], match.groupdict().get('point'), match['quote']
    return None


def requested_literal(query):
    """Distinguish a request for exact words from a question mentioning a quote."""
    # Repair the command only. Preserve every character inside the quotation.
    parts = re.split(r'(?=[«"])', strip_polite_intro(query).strip(), maxsplit=1)
    if len(parts) != 2:
        return ''
    prefix = correct_transpositions(parts[0], {'пункте','продолжается','положение','написано','сказано','цитату','пункт'})
    command = prefix + parts[1]
    match = re.fullmatch(
        r'(?:где (?:встречается фраза|написано)|(?:покажите|найдите) (?:точную цитату|пункт со словами)|мне нужен пункт со словами|'
        r'в каком пункте (?:написано|сказано)|нужен номер пункта со словами|'
        r'(?:не могу найти в регламенте, )?как продолжается(?: положение)?)\s+'
        r'(?:«([^«»]+)»|"([^"]+)")\s*[?!.]?',
        command, re.I)
    return (match[1] or match[2]).strip() if match else ''


def strip_query_wrapper(query: str) -> str:
    """Remove bounded discourse wrappers while preserving the question itself."""
    query = strip_polite_intro(query)
    question = re.sub(r'^\s*(?:покажите|найдите)\s+информацию\s+по\s+вопросу\s*:\s*', '', query, count=1, flags=re.IGNORECASE)
    question = re.sub(r'^\s*(?:(?:подскажите|уточните|объясните|пожалуйста)\s*,|(?:помогите\s+узнать|найдите\s+ответ|интересует|вопрос|хотелось\s+бы\s+узнать)\s*:)\s*', '', question, count=1, flags=re.IGNORECASE)
    question = re.sub(r'\bи\s+какую\s+роль\s+играет\s+', ' ', question, count=1, flags=re.IGNORECASE)
    return re.sub(r'\s+(?:в\s+регламенте|по\s+процессу)\s*([?!.]?)\s*$', r'\1', question, count=1, flags=re.IGNORECASE)


def department_scopes(text):
    """Recognize business units explicitly named in the input, including mixed projects."""
    text = text.casefold().replace('ё', 'е')
    result = set()
    if re.search(r'\bдбрцт\b|департамент[а-я]* бизнес-решений', text):
        result.add('dbrct')
    if re.search(r'\bиб\b|информационной безопасности', text):
        result.add('security')
    if re.search(r'\bтд\b|техдирекц|техническ[а-я]* (?:дирекц|направлен)', text):
        result.add('technical')
    return result


def joint_departments(question):
    scopes = department_scopes(question)
    if len(scopes) > 1 and re.search(
            r'совместн|комплексн|по каждому|отдельно|обоих|обеих|сравни|одновременно', question, re.I):
        return scopes
    return set()


def numbered_citations(text: str) -> list[dict]:
    """Expose literal numbered paragraphs, never inferred headings or citations.

    A number is reported only when it begins a paragraph and has at least two
    numeric levels. The visible block remains an exact substring of the
    passage; a long paragraph may have been split between passages. This
    intentionally excludes automatic DOCX numbering and guessed dates.
    """
    citations = []
    for paragraph in _paragraph_units(text):
        match = _POINT_START.match(paragraph)
        if match and len(citations) < 20:
            citations.append({'number': match.group(1), 'quote': paragraph})
    return citations


def _point_terms(text):
    return {term[:5] if len(term) >= 6 and term.isalpha() else term
            for term in _tokens(text) if not term.isdigit()}


class SearchIndex:
    """In-memory, reusable BM25 passage index, without network access.

    Only keep an index while its source documents remain valid. Rebuild it on
    addition, removal, edits or permission changes; discard old references.
    Scores and term coverage are retrieval signals, not answer confidence.
    """
    def __init__(self, documents: list[dict]):
        self.passages = []
        self.contexts = []
        self.folded_passages = []
        self.contact_fields = {field for field, pattern in _CONTACT_MARKERS.items()
                               if any(pattern.search(d.get('text','')) for d in documents)}
        self.has_email_address = any(EMAIL_ADDRESS.search(d.get('text', '')) for d in documents)
        self.points = {}
        self.action_states = []
        self.sentence_actions = []
        self.postings = {}
        self.doc_frequency = Counter()
        self.surface_vocabulary = dict(_ACTION_FORMS)
        total_length = 0
        for document in documents:
            # Keep the original numbered paragraph even when ordinary search splits it.
            originals = {}
            for paragraph in _paragraph_units(document.get('text', '')):
                for citation in numbered_citations(paragraph):
                    originals.setdefault(citation['number'], []).append(citation['quote'])
            chunks = _chunks(document.get('text', ''))
            for number, chunk in enumerate(chunks, 1):
                tokens = _tokens(chunk)
                if not tokens:
                    continue
                frequencies = Counter(tokens)
                actions_in_chunk = {term for term in frequencies if term.startswith('action:')}
                self.action_states.append({action: _action_polarities(chunk, action) for action in actions_in_chunk})
                sentence_actions = []
                if actions_in_chunk and {'concept:agent', 'concept:employment'} & frequencies.keys():
                    for sentence in re.split(r'(?<=[.!?;])\s+|\n+', chunk):
                        terms = set(_tokens(sentence))
                        actions = terms & actions_in_chunk
                        if actions:
                            states = {action: _action_polarities(sentence, action) for action in actions}
                            sentence_actions.append((actions, terms & {'concept:agent', 'concept:employment'}, states))
                self.sentence_actions.append(sentence_actions)
                for word in _surface_tokens(chunk):
                    if 5 <= len(word) <= 24 and word.isalpha():
                        self.surface_vocabulary[word] = _canonical(word)
                position = len(self.passages)
                self.folded_passages.append(chunk.casefold())
                self.passages.append((document['id'], document['name'], number, chunk, frequencies, len(tokens)))
                # Neighbors come only from this input document/section. In the
                # application each PDF page is indexed as a separate section.
                self.contexts.append({'before': chunks[number - 2] if number > 1 else '',
                                      'after': chunks[number] if number < len(chunks) else ''})
                for ref in numbered_citations(chunk):
                    matches = [q for q in originals.get(ref['number'], []) if q.startswith(ref['quote'])]
                    if len(matches) == 1:
                        self.points.setdefault(ref['number'], []).append((position, matches[0]))
                total_length += len(tokens)
                for term in frequencies:
                    self.doc_frequency[term] += 1
                    self.postings.setdefault(term, set()).add(position)
        self.avg_length = total_length / len(self.passages) if self.passages else 0

        # Numbered provisions and their vocabulary change only when the index is rebuilt.
        self.numbered_rows = []
        self.point_postings = {}
        for number, entries in self.points.items():
            for pos, quote in entries:
                if quote.endswith(('.', '!', '?')):
                    words = _point_terms(quote)
                    row = len(self.numbered_rows)
                    self.numbered_rows.append((number, pos, quote, words))
                    for word in words:
                        self.point_postings.setdefault(word, []).append(row)

    def point_hits(self, number, document_ids, phrase=None):
        hits = []
        numbers = (number,) if number else self.points
        needle = phrase.casefold() if phrase else ''
        for current in numbers:
            for pos, quote in self.points.get(current, []):
                doc, name, chunk_no, chunk, _, _ = self.passages[pos]
                if doc not in document_ids or (needle and needle not in quote.casefold()):
                    continue
                hits.append({'document_id':doc, 'name':name, 'text':chunk if quote in chunk else quote,
                             'chunk':chunk_no, 'context':self.contexts[pos].copy(), 'corrections':{},
                             'score':1.0, 'coverage':1.0, 'literal_excerpt':quote,
                             'citations':[{'number':current,'quote':quote}]})
        return hits

    def _literal_hits(self, phrase, limit):
        needle = phrase.casefold()
        groups = {}
        for pos, (doc, name, number, chunk, _, _) in enumerate(self.passages):
            if needle not in self.folded_passages[pos]:
                continue
            citations = numbered_citations(chunk)
            block = next((b for b in chunk.split('\n\n') if needle in b.casefold()), chunk)
            groups.setdefault(doc, []).append({
                'document_id':doc, 'name':name, 'text':chunk, 'score':1.0, 'coverage':1.0,
                'chunk':number, 'context':self.contexts[pos].copy(), 'corrections':{},
                'citations':citations, 'literal_excerpt':block})
        # Give every matching document a place before its second occurrence.
        from itertools import zip_longest
        return [hit for items in zip_longest(*groups.values()) for hit in items if hit][:limit]

    def assigned_actor_hits(self, query, limit, department=None):
        """For a scoped who-question, require the entire requested job in one sentence."""
        q = strip_polite_intro(query).strip().rstrip('?').casefold()
        q = correct_transpositions(q, self.surface_vocabulary)
        if department == 'security':
            q = re.sub(r'^(?:у нас )?в проекте иб[, ]+(?=кто )', '', q)
        q = re.sub(r'^кто у нас ', 'кто ', q)
        location = {'security':'в иб', 'technical':'в технической дирекции', 'dbrct':'в дбрцт'}.get(department)
        if location:
            q = re.sub(r'^кто ' + location + r' ', 'кто ', q)
        q = q.replace('кто ответственный за ', 'кто отвечает за ', 1)
        if not q.startswith('кто ') or len(q.split()) < 4:
            return []
        task = q[4:]
        # Preserve the data, recipient system and entity while normalizing
        # word order. The actor is read from the matching source sentence.
        crm = re.fullmatch(r'(?:заносит|вносит) (первичные данные) (?:от )?(заказчика) '
                           r'в (возможную сделку) (?:в )?crm', task)
        if not crm:
            reordered = re.fullmatch(r'вносит полученные от (заказчика) (первичные данные) '
                                     r'в (возможную сделку) в crm', task)
            if reordered:
                owner, data, entity = reordered.groups()
                task = f'вносит в {entity} в crm {data}, полученные от {owner}'
        priority = re.fullmatch(r'(присваивает заявке приоритет) и где его указывает', task)
        if priority:
            task = priority[1] + ', указывая его в заявке'
        if crm:
            data, owner, entity = crm.groups()
            task = f'вносит в {entity} в crm {data}, полученные от {owner}'
        # Normalize the job and its instruction together. Access permissions
        # on the same site are a different task.
        if re.fullmatch(r'(?:вед[её]т|осуществляет) работ[уы] на сайте проекта '
                        r'(?:по инструкции|согласно инструкции) (?:к работе в )?(?:ксуп|исуп)', task):
            task = 'осуществляет работу на сайте проекта согласно инструкции по работе с системой управления проектами'
        if task.startswith('отвечает за '):
            phrase = 'за ' + task[len('отвечает за '):] + ' отвечает '
            pattern = re.escape(phrase) + r'[^.!?;]{2,130}[.!]'
        else:
            phrase = task
            # Only recognize a role occupying the grammatical subject position.
            role = r'(?:рп|ап|ss|tss|рм|па|ам|архитектор|логист|сотрудник \d+ линии|аккаунт-менеджер \(ам\))'
            pattern = role + ' ' + re.escape(task) + r'[.!]'
        hits = []
        for hit in self._literal_hits(phrase, len(self.passages)):
            match_in_chunk = False
            for ref in hit['citations']:
                body = re.sub(r'^\d+(?:\.\d+)+\.\s+', '', ref['quote'])
                if body.endswith(('.', '!')) and re.match(pattern, body, re.I):
                    hit['literal_excerpt'] = ref['quote']
                    if match_in_chunk:
                        return []
                    hit['explicit_assignment'] = True
                    match_in_chunk = True
            if match_in_chunk:
                hits.append(hit)
        return hits[:limit]


    def start_without_estimate(self, query, limit):
        """Locate department-specific start permissions in the numbered rules."""
        q = strip_polite_intro(query).lower()
        if not (re.search(r'\bсмет[ауые]\b', q)
                and re.search(r'не согласова|без согласован', q)
                and re.search(r'\b(?:начина(?:ть|ем|ете|ют|ет)|начать|запуска(?:ть|ем|ете|ют|ет)|запустить|приступать к|приступить к) работ', q)):
            return []
        hits = []
        for hit in self._literal_hits('согласованной сметы', len(self.passages)):
            for ref in hit['citations']:
                quote = ref['quote'].casefold()
                if ('согласованной сметы' in quote and 'работ' in quote
                        and re.search(r'запрещ|не могут|не допуска|разреш', quote)):
                    hits.append(dict(hit, literal_excerpt=ref['quote']))
                    break
        return hits[:limit]

    def scoped_employee_rule(self, query):
        """Resolve bounded process questions only against a unique complete numbered rule."""
        q = strip_polite_intro(query).strip().casefold().replace('ё','е').rstrip('?')
        wait = re.fullmatch(r'([а-я-]+) (?:не отвечает|молчит) (?:уже )?(?:(один|1) )?рабочий день\. '
                            r'кого (?:вправе|может) подключить ([а-яa-z]+)', q)
        contest = re.fullmatch(r'для конкурса допускается (бюджетная оценка)\? а если речь об? ([а-яa-z0-9-]+)', q)
        start = re.fullmatch(r'(?:в отсутствие|при отсутствии) согласованной сметы '
                             r'(рп|ап) (?:может|вправе) (?:начать|начинать) работы '
                             r'(своими силами|собственными силами|субподрядчиком)', q)
        if wait:
            needle = 'не ответил в течение'
            rule = (r'если ' + re.escape(wait[1]) + r' не ответил в течение (?:1|одного) рабочего дня, '
                    + re.escape(wait[3]) + r' может подключить\b')
        elif start:
            needle = 'согласованной сметы'
            role = re.escape(start[1])
            scope = 'собственными силами' if start[2] == 'своими силами' else re.escape(start[2])
            rule = (r'при отсутствии согласованной сметы (?=[а-я/]*\b' + role
                    + r'\b)[а-я]+(?:/[а-я]+)* запрещается начинать выполнение работ '
                    + r'\((?:[^()]+ или )?' + scope + r'(?: или [^()]+)?\)[.!]$')
        elif contest:
            needle = contest[1]
            rule = (re.escape(needle) + r' (?:не )?может использоваться для подачи в конкурс '
                    + r'\(за исключением ' + re.escape(contest[2]) + r'\)')
        elif re.fullmatch(r'разрешен ли старт работ без согласования сметы,? и кто может дать исключение', q):
            needle = 'согласованной сметы'
            rule = r'без согласованной сметы работы [^.]+\. исключением явля[ею]тся\b'
        else:
            return []
        found = []
        for hit in self._literal_hits(needle, len(self.passages)):
            for ref in hit['citations']:
                body = re.sub(r'^\d+(?:\.\d+)+\.?\s+', '', ref['quote']).casefold().replace('ё','е')
                if (start and needle in body and 'работ' in body and not re.match(rule, body)
                        and re.search(r'исключени|разреш|допуска|запрещ|могут|вправе', body)):
                    return []
                if re.match(rule, body) and body.endswith(('.', '!')):
                    found.append(dict(hit, literal_excerpt=ref['quote'], exact_scoped_point=True))
        return found if len(found) == 1 else []

    def intake_deadline(self):
        # Only one complete, unconditional source provision may use this shortcut.
        hits = self._literal_hits('принять заявку в работу', len(self.passages))
        candidates = []
        for hit in hits:
            for ref in hit['citations']:
                text = ref['quote'].casefold().replace('ё', 'е')
                if 'па' not in text.split() or 'принять заявку в работу' not in text:
                    continue
                if not re.fullmatch(r'\d+(?:\.\d+)+\. па обязан принять заявку в работу в течение '
                                    r'(?:\d+|одного) рабоч\w* (?:дня|дней) с момента назначения\.', text):
                    return []
                candidates.append(dict(hit, citations=[ref], text=ref['quote'], literal_excerpt=ref['quote'],
                                       intake_workday=True))
        return candidates if len(candidates)==1 else []

    def shared_assignment(self, query):
        """Require the same complete assignment for an explicitly named task across documents."""
        target = assignment_subject(query)
        if not target:
            return []
        found, actors = [], set()
        for number, entries in self.points.items():
            for pos, quote in entries:
                body = re.sub(r'^\d+(?:\.\d+)+\.\s*', '', quote.casefold().replace('ё','е'))
                match = re.fullmatch(r'за (.+?) отвечает (.+?)\.', body)
                if not match or match[1] != target:
                    continue
                actor = match[2]
                actors.add('руководитель проекта' if actor == 'рп' else actor)
                doc, name, chunk_no, _, _, _ = self.passages[pos]
                found.append({'document_id':doc,'name':name,'chunk':chunk_no,'text':quote,
                              'citations':[{'number':number,'quote':quote}], 'context':self.contexts[pos].copy(),
                              'corrections':{},'score':1.,'coverage':1.,'literal_excerpt':quote,'shared_assignment':True,
                              'candidate_only':True})
        if len(actors) == 1 and len({hit['document_id'] for hit in found}) > 1:
            return found
        return []

    def qualified_assignment(self, query, hits):
        """Narrow single-document results only for an unambiguous exact duty."""
        docs = {hit['document_id'] for hit in hits}
        if len(docs) != 1 or (len(hits) == 1 and hits[0].get('explicit_assignment')):
            return []
        target = assignment_subject(query)
        if len(target.split()) < 3:
            return []
        match = None
        for number, rows in self.points.items():
            for pos, original in rows:
                text = original.casefold().replace('ё','е')
                if target not in text:
                    continue
                doc = self.passages[pos][0]
                if doc not in docs:
                    return []
                body = re.sub(r'^\d+(?:\.\d+)+\.\s*','',text)
                if re.fullmatch('за ' + re.escape(target) + r' отвечает [^.!?;:,()]+\.', body):
                    if match is not None:
                        return []
                    match = (number, original)
                elif re.search(r'ответств|отвеча|исключ|кроме|вместо|замещ|поруч|возлага|должен|обязан', body):
                    return []
        if not match:
            return []
        number, original = match
        for hit in hits:
            if original in hit['text'] and any(ref['quote']==original and ref['number']==number for ref in hit['citations']):
                candidate = dict(hit, text=original, literal_excerpt=original,
                                 citations=[{'number':number,'quote':original}], qualified_duty=True, candidate_only=True)
                candidate.pop('explicit_assignment', None)
                candidate.pop('scoped_hint', None)
                return [candidate]
        return []

    @staticmethod
    def _paraphrased_provision(text):
        # Map the question to the wording of a duty, preserving the spending purpose.
        # An approval, amount, source of financing or different budget is a separate question.
        budget = re.fullmatch(
            r'(?:кто (?:контролирует|ведет|управляет|отвечает за)|'
            r'чья ответственность\s*[—–:-]\s*управление) '
            r'бюджет(?:ом)?(?:,? (?:выделенн(?:ый|ым)|заложенн(?:ый|ым)))? '
            r'на (?:проектные )?риски(?: (?:в проекте(?: иб)?|проекта))?', text)
        if budget:
            return r'за (?:управление бюджетом|контроль бюджета) на (?:проектные )?риски отвечает (?P<answer>[^.]+)\.'

        # Binding the negative to the author (not the action or the recipient) is
        # essential. Require the responding actor on the consequence side as well.
        negative_creator = re.fullmatch(
            r'(?:если )?(?:заявку(?: на пресейл)? (?:создал|оформил) (?:сотрудник, который )?'
            r'|автор заявки |заявка (?:была )?(?:создана|оформлена) )'
            r'не (?:является )?(?P<role>[a-z]{2,5})(?P<scope> дирекции иб)?[.,]\s*'
            r'(?:что (?:делает|должна сделать)|как (?:поступает|действует)) '
            r'(?:первая линия|сотрудник (?:первой|1(?:-й)?) линии)', text)
        if negative_creator:
            role = re.escape(negative_creator['role'])
            scope = ' дирекции иб' if negative_creator['scope'] else r'(?: дирекции иб)?'
            return (r'если заявка (?:была )?(?:создана|оформлена) не ' + role + scope
                    + r', (?:то )?(?P<answer>сотрудник (?:1(?:-й)?|первой) линии [^.]+)\.')
        return ''

    def matching_provision(self, question, document_ids):
        """Find a unique full provision by its condition, assigned duty, or actor's action."""
        text = ' '.join(strip_polite_intro(question).casefold().replace('ё', 'е').split()).strip(' ?!')
        text = re.sub(r'^(?:в технической дирекции|в дирекции иб|в дбрцт|в проекте (?:дирекции )?иб|на пресейле иб)[.:,]? ', '', text)
        text = re.sub(r'^хочу сверить роли[.:] ', '', text)
        duty = re.fullmatch(r'(?:кому поручена задача [«"](.+?)[»"]|'
                            r'кто отвечает (?:именно )?за (.+?)(?: и как называется его роль)?|'
                            r'нужно определить ответственного за (.+?)\. на ком эта обязанность)', text)
        trigger = re.fullmatch(r'(?:возникла ситуация: (.+)\. какое действие предусмотрено дальше|'
                               r'если (.+), какой следующий шаг предписывает наш регламент)', text)
        action = re.fullmatch(r'кто (?:из участников )?(.+?)(?: по нашему процессу)?', text)
        waiting = re.fullmatch(r'([а-яa-z-]+) (?:уже )?(?:один |1 )?рабочий день ждет ответа ([а-я-]+)\. '
                               r'кого (?:можно|может) (?:привлечь|подключить)', text)
        paraphrase = self._paraphrased_provision(text)
        if paraphrase:
            pattern = paraphrase
        elif duty:
            subject = next(value for value in duty.groups() if value)
            pattern = 'за ' + re.escape(subject) + r' отвечает (?P<answer>.+?)\.'
        elif trigger:
            subject = next(value for value in trigger.groups() if value)
            pattern = 'если ' + re.escape(subject) + r', (?:то )?(?P<answer>.+)'
        elif waiting:
            person = waiting[2].removesuffix('а')
            pattern = 'если ' + re.escape(person) + r' не ответил в течение (?:1|одного) рабочего дня, ' + re.escape(waiting[1]) + r' может подключить (?P<answer>.+)'
        elif re.fullmatch(r'кто (?:со стороны команды )?(?:следит|проверяет), поступила ли оплата (?:от )?заказчика', text):
            pattern = r'за контроль получения оплат от заказчика отвечает (?P<answer>.+?)\.'
        elif action and len(action[1].split()) >= 4:
            pattern = r'(?P<answer>[а-яa-z][а-яa-z /-]{0,65}?) ' + re.escape(action[1]) + r'(?=[.!?, ]|$)'
        else:
            return []
        rule = re.compile(pattern)
        matches = {}
        for number, pos, quote, _ in self.numbered_rows:
            doc, name, chunk, _, _, _ = self.passages[pos]
            if doc not in document_ids:
                continue
            body = re.sub(r'^\d+(?:\.\d+)+\.\s*', '', quote.casefold().replace('ё','е'))
            found = rule.match(body)
            if not found:
                continue
            if action and not duty and re.search(r'\b(?:не|если|без|должен|может|вправе)\b',found['answer']):
                continue
            span = found['answer']
            extra_condition = ''
            if trigger and re.match(r'(?:и|или|либо|но|а также)\b',span):
                extra_condition, separator, consequence = span.partition(', то ')
                if not separator:
                    continue
                span = consequence
            if (doc, number, quote) not in matches:
                matches[doc, number, quote] = dict(document_id=doc, name=name, chunk=chunk, text=quote,
                    context=self.contexts[pos].copy(), corrections={}, score=1., coverage=1., candidate_only=True,
                    literal_excerpt=quote, matched_provision=True, additional_condition=extra_condition,
                    matched_answer=span.split('. ')[0].strip('. '), citations=[{'number':number,'quote':quote}])
        return list(matches.values()) if len(matches)==1 else []

    def duty_candidates(self, query):
        """For an explicit duty, rank complete provisions assigning that same activity."""
        q = query.casefold().replace('ё','е')
        intent = re.search(r'(?:кто (?:именно )?(?:отвечает|ответственен) (?:именно )?за |'
                           r'чья (?:это )?(?:обязанность|ответственность)\s*[—–:-]\s*)([^?!.]+)[?!. ]*$', q)
        if not intent:
            return []
        def core(text):
            return {w[:5] for w in re.findall(r'[а-яa-z0-9]+',text.casefold().replace('ё','е'))
                    if w not in ('по','в','на','за','из','и','у','с','именно','для','ли','это')}
        terms=core(intent[1])
        if len(terms)<2:
            return []
        hits=self.numbered_candidates(intent[1]+' отвечает',limit=5)
        matched=[]
        for hit in hits:
            body=hit['literal_excerpt']
            assigned=re.search(r'\bза (.+?) отвеча(?:ет|ют)\b',body,re.I)
            if assigned and terms<=core(assigned[1]):
                matched.append(hit)
        return matched

    def numbered_candidates(self, query, limit=3, *, subjects=()):
        """Rank full points for model verification when a scoped search found no passages."""
        target = _point_terms(query)
        if len(target) < 3:
            return []
        overlap_counts = Counter()
        weights = {}
        for term in target:
            rows = self.point_postings.get(term, ())
            weights[term] = math.log1p(len(self.numbered_rows) / (1 + len(rows)))
            overlap_counts.update(rows)
        ranked = []
        for row, overlap_count in overlap_counts.items():
            if overlap_count < 2:
                continue
            number, pos, quote, words = self.numbered_rows[row]
            if any(subject not in quote.casefold() for subject in subjects):
                continue
            overlap = words & target
            weight = sum(weights[word] for word in sorted(overlap))
            score = weight / (1 + .018 * len(words))
            ranked.append((score, number, pos, quote, overlap_count))
        found = []
        for score, number, pos, quote, overlap_count in sorted(ranked, reverse=True):
            if found and score < found[0]['score'] * .70:
                break
            doc, name, chunk_no, _, _, _ = self.passages[pos]
            found.append({'document_id':doc, 'name':name, 'text':quote, 'chunk':chunk_no,
                          'context':self.contexts[pos].copy(), 'corrections':{}, 'score':score,
                          'coverage':overlap_count/len(target), 'candidate_only':True,
                          'literal_excerpt':quote,'citations':[{'number':number,'quote':quote}]})
            if len(found) >= limit:
                break
        return found

    def relative_application_deadline(self, query):
        match = re.fullmatch(r'когда относительно ([а-яё -]{5,80}) нужно инициировать '
                             r'заявку на ([а-яё-]{3,30})[?!.]?',
                             strip_polite_intro(query).strip(), re.I)
        if not match:
            return []
        event, subject = (value.casefold() for value in match.groups())
        prefix = r'^\d+(?:\.\d+)+\. заявка должна быть инициирована '
        timing = r'(?:не менее чем |не более чем )?за \d+ [а-яё -]{2,36} до '
        hits = []
        for hit in self._literal_hits('до ' + event, len(self.passages)):
            for ref in hit['citations']:
                if not re.match(prefix + timing + re.escape(event) + r'[.!]', ref['quote'].casefold()):
                    continue
                # Resolve "заявка" from the immediately preceding numbered point in the same document.
                parent, sep, suffix = ref['number'].rpartition('.')
                previous = parent + sep + str(int(suffix) - 1)
                relevant = any(self.passages[pos][0] == hit['document_id']
                               and re.search(r'заявк[ауеи] на ' + re.escape(subject) + r'\b', quote, re.I)
                               for pos, quote in self.points.get(previous, []))
                if relevant and ref['quote'].endswith(('.', '!')):
                    hits.append(dict(hit, literal_excerpt=ref['quote'], exact_scoped_point=True))
        return hits if len(hits) == 1 else []

    def submission_candidates(self, query, limit):
        """Recover competition rules for conversational wording. These are candidates for verification."""
        query = query.casefold()
        if re.search(r'бюджетн\w* оценк', query) and re.search(r'конкурс|\brfi\b', query):
            concepts = (r'бюджетн\w* оценк', r'подач\w* в конкурс')
        elif ('иници' in query and 'подач' in query
                and re.search(r'срок|сколько|когда|поздн', query)):
            concepts = (r'инициир', r'до подачи', r'(?:дн\w*|недел\w*|час\w*)\s+до подачи')
        else:
            return []
        found = []
        for number, entries in self.points.items():
            for position, quote in entries:
                if all(re.search(pattern, quote.casefold()) for pattern in concepts):
                    doc, name, chunk_no, _, _, _ = self.passages[position]
                    found.append({'document_id':doc, 'name':name, 'text':quote, 'chunk':chunk_no,
                                  'context':self.contexts[position].copy(), 'corrections':{},
                                  'score':1.0, 'coverage':1.0, 'candidate_only':True,
                                  'literal_excerpt':quote, 'citations':[{'number':number,'quote':quote}]})
        return found[:limit]


    def participant_list_hit(self, query):
        """Recover a cutoff list of actors only after matching the complete situation."""
        if '(' not in query:
            return None
        q = strip_polite_intro(query).strip().rstrip('?!.… ').casefold()
        command, sep, clause = q.partition(' в случае ')
        if not sep or correct_transpositions(command, {'что', 'предусмотрено'}) != 'что предусмотрено':
            return None
        match = re.fullmatch(r'([^(),?]{12,150}?) (команда управления проектом|рабочая группа) '
                             r'\((руководитель проекта|главный инженер проекта|архитектор проекта|рп|гип)', clause)
        if not match:
            return None
        condition = 'в случае ' + match[1]
        prefix = condition + ' ' + match[2] + ' (' + match[3]
        candidates = []
        for hit in self._literal_hits(condition, len(self.passages)):
            for ref in hit['citations']:
                body = re.sub(r'^\d+(?:\.\d+)+\.\s+', '', ref['quote']).casefold()
                if body.startswith(condition) and body[len(condition):len(condition)+1] in (' ', ','):
                    candidates.append((hit, ref, body))
        if len(candidates) != 1:
            return None
        hit, ref, body = candidates[0]
        if not re.match(re.escape(prefix) + r'(?:, [^()]{1,100})?\) [^()]+', body) or not body.endswith(('.', '!')):
            return None
        return dict(hit, literal_excerpt=ref['quote'], complete_condition=True)

    def exact_condition_hits(self, query, limit):
        match = re.fullmatch(r'(?:что (?:происходит|делать)|как поступить|каков порядок действий), если ([^?.,…]{12,200})\??',
                             strip_polite_intro(query).strip(), re.I)
        if not match or missing_condition(query):
            return []
        start = 'если ' + match[1].casefold() + ','
        hits = []
        for hit in self._literal_hits(start, len(self.passages)):
            refs = [r for r in hit['citations'] if re.sub(r'^\d+(?:\.\d+)+\.\s+', '', r['quote']).casefold().startswith(start)
                    and r['quote'].endswith(('.', '!'))]
            if len(refs) > 1:
                return []
            if refs:
                hits.append(dict(hit, literal_excerpt=refs[0]['quote'], explicit_assignment=True))
        return hits[:limit]


    def conversational_candidates(self, query, limit):
        """Recover a paragraph for a paraphrased who-question in a selected department."""
        if not re.search(r'\bкто\b', query, re.I) or re.search(r'\b(?:не|без|кроме)\b', query, re.I):
            return []
        canonical = {'выставляет':'присваивает', 'записывает':'указыв',
                     'заносит':'вносит', 'проводит':'провод', 'проводитс':'провод',
                     'сервисных':'сервисн', 'ведет':'осуществляет'}
        def concepts(text):
            # Expand the PMS term for retrieval. The original question still goes to verification.
            text = re.sub(r'\b(?:КСУП|ИСУП)\b', 'система управления проектами', text)
            return {canonical.get(t,t) for t in _tokens(text)}
        terms = concepts(strip_polite_intro(query)) - {'нас','куда','часто'}
        frequency = bool(re.search(r'как часто', query, re.I))
        if frequency:
            terms.discard('провод')
        if len(terms) < 2:
            return []
        candidates = []
        for pos, (doc, name, number, chunk, _, _) in enumerate(self.passages):
            refs = numbered_citations(chunk)
            for ref in refs:
                quote = ref['quote']
                if not terms.issubset(concepts(quote)):
                    continue
                if frequency and not re.search(r'еженедел|ежегод|ежемесяч|ежеквартал|раз.{0,12} в ',quote,re.I):
                    continue
                candidates.append({'document_id':doc,'name':name,'chunk':number,'text':chunk,
                    'context':self.contexts[pos].copy(),'citations':refs,'score':1.0,
                    'coverage':1.0,'corrections':{},'literal_excerpt':quote})
                break
        return candidates[:limit]


    def count_and_frequency_hits(self, query, limit):
        """Locate both quantities in the same assignment, preserving the original sentence."""
        match = re.fullmatch(
            r'сколько ([а-яё -]{4,80}) должен запросить ([а-яёa-z]{2,20}) и как часто '
            r'(актуализировать|обновлять) ([а-яё -]{3,50})\??', strip_polite_intro(query).strip(), re.I)
        if not match:
            return []
        objects, role, action, target = match.groups()
        verb = 'актуализирует' if action.casefold() == 'актуализировать' else 'обновляет'
        sentence = re.compile(
            re.escape(role) + r' запрашивает [^.;:!?]{0,180}?' + re.escape(objects)
            + r'[^.;:!?]{0,100}?\((?:не менее |не более )?\d+(?:-[а-яё]+)?\) и '
            + verb + ' ' + re.escape(target) + r' (?:не реже |не чаще )?[^.;:!?]{1,60} в '
            + r'(?:день|неделю|месяц|квартал|год)\.', re.I)
        matches = []
        for hit in self._literal_hits(objects, len(self.passages)):
            for idx, ref in enumerate(hit['citations'], 1):
                body = re.sub(r'^\d+(?:\.\d+)+\.\s+', '', ref['quote'])
                supported = sentence.match(body)
                if supported and (supported.end() == len(body) or re.fullmatch(
                        r' В запросе [^.;:!?]{2,65} предоставляет следующую информацию:', body[supported.end():])):
                    matches.append(dict(hit, count_sentence=supported[0], count_citation=idx,
                                        literal_excerpt=ref['quote']))
        return matches[:limit]

    def search(self, query: str, limit: int = 5) -> list[dict]:
        literal = requested_literal(query)
        if literal:
            return self._literal_hits(literal, max(0, min(limit, 20)))
        if re.search(r" и как часто ", query, re.I):
            pair = self.count_and_frequency_hits(query, limit)
            if pair:
                return pair
        subject = deadline_subject(query)
        if subject:
            hits = self._literal_hits(subject, len(self.passages))
            exact = [h for h in hits if any(formalization_deadline(c['quote'], subject) for c in h['citations'])]
            if exact:
                for hit in exact:
                    hit.pop('literal_excerpt', None)
                return exact[:limit]
        queries = contract_subqueries(query)
        if len(queries) == 1 or limit <= 0:
            return self._search_one(query, limit)
        # Give each explicit subquestion a chance to contribute.  Results are
        # only evidence; the caller must not treat one hit as a complete answer.
        groups = [self._search_one(part, limit) for part in queries]
        results, seen = [], set()
        for i in range(max(map(len, groups), default=0)):
            for group in groups:
                if i >= len(group):
                    continue
                hit = group[i]
                key = (hit['document_id'], hit['chunk'])
                if key not in seen:
                    seen.add(key)
                    results.append(hit)
                    if len(results) >= min(limit, 20):
                        return results
        return results

    def _search_one(self, query: str, limit: int = 5) -> list[dict]:
        query = strip_query_wrapper(query)
        query_words = _surface_tokens(query)
        corrections = {}
        corrected_terms = []
        correction_attempts = 0
        for word in query_words:
            canonical = _canonical(word)
            # Never override an already known concept or existing exact match.
            # Bound typo work for unexpectedly long queries.
            if (word not in self.surface_vocabulary and not canonical.startswith(('action:', 'concept:', 'qualifier:'))
                    and canonical not in self.postings and correction_attempts < 8):
                correction_attempts += 1
                candidate = _one_edit_candidate(word, self.surface_vocabulary)
                if candidate:
                    replacement, canonical = candidate
                    corrections[word] = replacement
            corrected_terms.append(canonical)
        terms = list(dict.fromkeys(corrected_terms))
        if not terms or not self.passages or limit <= 0:
            return []
        # Known user-requested actions and explicit years must be present in a
        # candidate passage: topic overlap alone is not evidence of an answer.
        required_actions = {term for term in terms if term.startswith('action:')}
        if len(required_actions) > 1:
            required_actions.discard('action:responsible')
        corrected_query = _WORDS.sub(lambda match: corrections.get(match.group().lower().replace('ё', 'е'), match.group()), query)
        action_polarities = {action: _action_polarities(corrected_query, action) for action in required_actions}
        required_concepts = {term for term in terms if term.startswith(('concept:', 'qualifier:'))}
        required_abbreviations = {_canonical(match.group().lower()) for match in _WORDS.finditer(query)
                                  if match.group() in _SHORT_ABBREVIATIONS}
        required_years = {term for term in terms if term.isdigit() and len(term) == 4}
        if len(terms) == 1:
            minimum_matches = 1
        elif len(terms) <= 3:
            minimum_matches = 2
        else:
            minimum_matches = math.ceil(len(terms) * 0.6)
        # Every required term must occur in any eligible passage. Intersect
        # their postings before scoring; broad common words need not cause a
        # scan of every matching passage. With no required terms retain the
        # original union, including partial matches.
        required_terms = required_actions | required_concepts | required_years | required_abbreviations
        if required_terms:
            postings = [self.postings.get(term, set()) for term in required_terms]
            positions = set(min(postings, key=len))
            for posting in postings:
                positions.intersection_update(posting)
                if not positions:
                    break
        else:
            positions = set()
            for term in terms:
                positions.update(self.postings.get(term, ()))
        results = []
        size = len(self.passages)
        inverse_frequencies = {term: math.log(1 + (size - self.doc_frequency[term] + 0.5) /
                                             (self.doc_frequency[term] + 0.5)) for term in terms}
        for pos in positions:
            document_id, name, number, chunk, frequencies, length = self.passages[pos]
            present = {term for term in terms if term in frequencies}
            # If an action is preceded by 'не', an opposite-polarity statement
            # is not evidence of the action. This is intentionally conservative.
            if any(not (self.action_states[pos].get(action, set()) & polarities)
                   for action, polarities in action_polarities.items() if polarities):
                continue
            # Avoid combining a contract action in one sentence with the type
            # of a different contract mentioned elsewhere, especially a negation.
            contract_types = {'concept:agent', 'concept:employment'}
            requested_types = required_concepts & contract_types
            if required_actions and requested_types:
                matching_action_sentence = any(
                    actions & required_actions and
                    (not mentioned_types or requested_types.issubset(mentioned_types)) and
                    any(states.get(action, set()) & action_polarities.get(action, set())
                        for action in actions & required_actions)
                    for actions, mentioned_types, states in self.sentence_actions[pos]
                )
                if not matching_action_sentence:
                    continue
            if (len(present) < minimum_matches or not required_actions.issubset(present)
                    or not required_concepts.issubset(present) or not required_years.issubset(present)):
                continue
            score = 0.0
            for term in present:
                frequency = frequencies[term]
                inverse_frequency = inverse_frequencies[term]
                score += inverse_frequency * frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * length / self.avg_length))
            coverage = len(present) / len(terms)
            score *= coverage
            results.append({'document_id': document_id, 'name': name, 'text': chunk,
                            'score': round(score, 4), 'chunk': number,
                            'coverage': round(coverage, 3), 'context': self.contexts[pos].copy(),
                            'corrections': corrections.copy(), 'citations': numbered_citations(chunk)})
        results.sort(key=lambda result: (-result['score'], result['name'], result['chunk']))
        return results[:min(limit, 20)]


def search(query: str, documents: list[dict], limit: int = 5) -> list[dict]:
    """Search a snapshot; use SearchIndex for repeated queries on the same data."""
    return SearchIndex(documents).search(query, limit)
