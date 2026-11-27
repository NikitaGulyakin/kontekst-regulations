"""Extract a department's explicit assignment for a subcontract, with its source."""
import re
from retrieval import strip_polite_intro

_PARTY = r'(?:договор(?:а|ов|ы)? с субподрядчик(?:ом|ами))'
_ACTION = r'(?:заключение|подготовку|согласование|подписание)'
_STEPS = rf'{_ACTION}(?:(?:, | и ){_ACTION})*'
_QUESTION = re.compile(
    rf'(?:кто (?:отвечает|ответственен)|кто ответственный|на ком ответственность) за '
    rf'(?:(?P<steps>{_STEPS}) )?{_PARTY}\??')
_ASSIGNMENT = re.compile(
    rf'За (?P<steps>{_STEPS}) {_PARTY} отвечает [^.!?\n]{{2,160}}\.'
    r'(?: Для этого [^.!?\n]{3,180}\.)?', re.I)
_LOCATION = {'Дирекция ИБ':'в дирекции иб', 'Техническая дирекция':'в технической дирекции'}


def scoped_role_wording(question, department):
    location = _LOCATION.get(department)
    if not location:
        return None
    wording = ' '.join(strip_polite_intro(question).casefold().split())
    wording = ' '.join(re.sub(rf'\b{location}\b', '', wording).split())
    assigned = re.fullmatch(rf'мне поручили ({_PARTY})\. кто отвечает за его ({_STEPS})\??', wording)
    if assigned:
        obj = assigned[1].replace('договор с субподрядчиком', 'договоров с субподрядчиками')
        wording = 'кто отвечает за ' + assigned[2] + ' ' + obj + '?'
    contextual = re.fullmatch(
        rf'({_PARTY}) (?:уже )?на подготовке\. чья ответственность за ({_STEPS})\??', wording)
    if contextual:
        obj = contextual[1].replace('договор с ', 'договора с ', 1)
        wording = 'кто отвечает за ' + contextual[2] + ' ' + obj + '?'
    wording = re.sub(r'^(?:подскажите|скажите),\s*(?:пожалуйста,\s*)?', '', wording)
    wording = ' '.join(wording.replace(' ?', '?').split())
    return wording if _QUESTION.fullmatch(wording) else None


def subcontract_responsibility(question, evidence, department):
    wording = scoped_role_wording(question, department)
    if not wording:
        return None
    intent = _QUESTION.fullmatch(wording)
    requested = set(re.findall(_ACTION, intent['steps'] or ''))
    candidates = []
    for ref in evidence:
        body = re.sub(r'^\d+(?:\.\d+)+\.?\s+', '', ref['quote'])
        if not re.search(_PARTY, body, re.I) or not re.search(r'ответствен|отвеча', body, re.I):
            continue
        # A preceding unconditional CRM action in the same point belongs to a
        # different actor. It remains visible in the citation.
        sentence = re.sub(r'^[А-ЯЁA-Z]{2,8} созда[её]т [^.?!;]{2,100} в CRM\. ', '', body)
        assignment = _ASSIGNMENT.fullmatch(sentence)
        if not assignment:
            return None
        if requested.issubset(re.findall(_ACTION, assignment['steps'].casefold())):
            candidates.append((sentence, ref))
    if len(candidates) != 1:
        return None
    sentence, ref = candidates[0]
    return {'status':'draft', 'method':'rule', 'claims':[{'text':sentence, 'references':[ref]}],
            'message':'Ответственный и его задача указаны в приведённом пункте. Проверьте актуальность источника.'}
