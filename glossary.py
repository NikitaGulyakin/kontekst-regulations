"""User-supplied terminology, separate from regulations and model evidence."""
import re

TERMS = {
    'АМ':'Аккаунт-менеджер', 'АП':'Администратор проекта',
    'БПМ':'Бизнес-процессы (Директор по БПМ)', 'БИФ':'Бюджет внутреннего финансирования',
    'BDM':'Business Development Manager', 'ЦК':'Центр компетенций',
    'ДРП':'Департамент работы с подрядчиками', 'ДС':'Дополнительное соглашение',
    'ДЭБ':'Департамент экономической безопасности', 'ДИБ':'Дирекция информационной безопасности',
    'ЗИП':'Запасные части, инструменты и принадлежности', 'ЗНП':'Заявка на пресейл',
    'ЗНИ':'Запрос на изменение', 'ЗП':'Заказ покупателя', 'ГИП':'Главный инженер проекта',
    'КСУП':'Корпоративная система управления проектами', 'ИСУП':'Корпоративная система управления проектами',
    'КП':'Коммерческое предложение', 'КИ':'Кредитная история',
    'КС-2':'Акты о завершении работ (форма)', 'КС-3':'Акты о завершении работ (форма)',
    'НМЦК':'Начальная максимальная цена контракта',
    'ОПЭ':'Окончательная приёмка/эксплуатация (Протокол ОПЭ)', 'ПА':'Пресейл-архитектор',
    'ПГ':'План-график', 'ПМИ':'Программа и методика испытаний', 'ПСИ':'Приёмосдаточные испытания',
    'РП':'Руководитель проекта', 'РСП':'Руководитель сервисного проекта', 'РМ':'Ресурс-менеджер',
    'РТЗ':'Расчёт трудозатрат', 'СБ':'Служба безопасности', 'СРО':'Саморегулируемая организация',
    'SS':'Solution Sales', 'SLA':'Service Level Agreement', 'TSS':'Technical Solution Sales',
    'ТЗ':'Техническое задание', 'ТКП':'Технико-коммерческое предложение',
    'ТМЦ':'Товарно-материальные ценности', 'ТП':'Техническая поддержка',
    'УИБ':'Управление информационной безопасности', 'УПД':'Универсальный передаточный документ',
    'ФТТ':'Функционально-технические требования', 'ФОТ':'Фонд оплаты труда', 'ФГ':'Функциональная группа',
    'HW':'Hardware (оборудование)', 'ПО':'Программное обеспечение',
    'NDA':'Non-Disclosure Agreement (соглашение о неразглашении)', 'RFI':'Request for Information',
    'FTE':'Full-Time Equivalent (полная занятость)',
}


_TERM_PATTERN = re.compile(r'(?<![\w-])(?:' + '|'.join(map(re.escape, TERMS)) + r')(?![\w-])')


def find_terms(*texts):
    text = ' '.join(value for value in texts if isinstance(value, str))
    # Case-sensitive matching avoids mistaking the common preposition «по»
    # for the abbreviation «ПО». No model inference or external lookup.
    matches = set(_TERM_PATTERN.findall(text))
    found = []
    for term, meaning in TERMS.items():
        if term in matches:
            found.append({'term':term, 'meaning':meaning, 'source':'Предоставленный пользователем глоссарий'})
    return found[:15]


def rewrite_query(query):
    """Fallback abbreviations for a few unambiguous user-provided roles.

    Only rewrites whole phrases, retaining the rest of the user's question.
    Search callers must disclose the substitution and keep the original query.
    """
    patterns = (
        (r'руководител(?:ь|я|ю|ем|е|и|ей)\s+сервисн(?:ого|ый|ому|ым)\s+проект(?:а|у|ом|е)?', 'РСП'),
        (r'руководител(?:ь|я|ю|ем|е|и|ей)\s+проект(?:а|у|ом|е)?', 'РП'),
        (r'администратор(?:а|у|ом|е)?\s+проект(?:а|у|ом|е)?', 'АП'),
        (r'аккаунт[-\s]+менеджер(?:а|у|ом|е)?', 'АМ'),
        (r'пресейл[-\s]+архитектор(?:а|у|ом|е)?', 'ПА'),
        (r'ресурс[-\s]+менеджер(?:а|у|ом|е)?', 'РМ'),
    )
    result = query
    corrections = {}
    for pattern, abbreviation in patterns:
        def replace(match):
            corrections[match.group()] = abbreviation
            return abbreviation
        result = re.sub(r'(?<![\w-])' + pattern + r'(?![\w-])', replace, result, flags=re.IGNORECASE)
    return result, corrections
