"""Look up public Russian law without sending text from a question or internal documents."""
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
import os
import re
import subprocess
import threading
import time

from document_processing import extract_document
from retrieval import requested_literal, scoped_quotation

LABOUR_PAGE = 'https://sfr.gov.ru/order/temporary_disability/federal_laws/~12289'
LABOUR_FILE = 'https://sfr.gov.ru/files/id/zakonodatelstvo/Trudovoy_kodeks_Rossiyskoy_Federatsii.docx'
REFERENCE = 'https://www.consultant.ru/document/cons_doc_LAW_'
CODES = {'labour':('ТК РФ',34683),'civil1':('ГК РФ, часть первая',5142),
         'civil2':('ГК РФ, часть вторая',9027),'privacy':('152-ФЗ «О персональных данных»',61801),
         'civil3':('ГК РФ, часть третья',34154),'civil4':('ГК РФ, часть четвёртая',64629),
         'tax1':('НК РФ, часть первая',19671),'tax2':('НК РФ, часть вторая',28165),
         'admin':('КоАП РФ',34661)}
TAX = r'\bнк рф|налогов\w* кодекс|облага\w* (?:ли )?(?:ндс|ндфл|налог)|налогов\w* вычет'
ADMIN = r'\bкоап\b|административн\w* правонарушен'
EMPLOYMENT = r'трудов\w* (?:договор|контракт|кодекс|прав|законодательств)|\bтк\s*(?:рф\b|росси)|трудоустройств|увольнен|ежегодн\w* отпуск|испытательн\w* срок|заработн\w* плат|прием\w* на работ|сверхурочн|декретн\w* отпуск'
PRIVATE = r'персональн\w* данн|152[\s-]*фз'
CIVIL = r'\bгк\s*рф|гражданск\w* кодекс|агентск\w* договор|договор\w* (?:подряда|поставки|аренды)|исков\w* давност|доверенност'
LEGAL = r'по закон\w*\b|по праву|законодател|юридическ(?!\w*\s+(?:департамент|отдел|значим))|правомерн|законно ли|имеет ли право|стать\w* кодекс|\b(?:тк|гк|нк|ск|ук) рф\b|федеральн\w* закон'
INTERNAL = r'по (?:наш\w* )?регламент|внутренн\w* (?:процедур|поряд|регламент|согласован)|(?:в|внутри) (?:нашей )?(?:компании|организации)|внутренн\w* (?:роль|порядок)|наш\w* (?:шаблон|юрист|отдел|бланк)|корпоративн\w* (?:шаблон|юрист|регламент)|\bу нас\b|наша компания|нашей дирекци|в (?:crm|ксуп|исуп)|\b(?:рп|дбрцт|ам|ап)\b'
FOREIGN = r'казахстан|беларус|германи|узбекистан|армени|киргиз|кыргыз|азербайджан|сша\b|украин|франци|кита[йея]|англи|британи|таджикистан|иностранн\w* (?:прав|юрисдикц)|другой стран|\b(?:тк|гк) (?:рк|рб)\b'
LAW_HINTS = {
 'labour':[(r'испытани|испытательн','70'),(r'обязательн\w* услов|содержан|должно быть (?:указано|включено)','57'),
           (r'экземпляр|письменн|устн\w* форм|оформ\w*|подпис\w*|заключить|заключать','67'),
           (r'документ\w* (?:нужны|предъяв)|при приеме.*документ','65'),(r'срочн\w* трудов','59'),
           (r'собственн\w* желан','80'),(r'ежегодн\w*.*отпуск','115'),(r'что такое|определени','56')],
 'civil2':[(r'агентск\w* договор','1005'),(r'договор\w* подряда','702'),(r'договор\w* поставки','506'),(r'договор\w* аренды','606')],
 'civil1':[(r'исков\w* давност','196'),(r'доверенност','185')],
 'privacy':[(r'согласи','9'),(r'что такое|определени','3'),(r'услови\w* обработ','6')],
}
CACHE = {}
LOCK = threading.Lock()
MAX_SIZE = 4*1024*1024


def normalize(text):
    return ' '.join(text.casefold().replace('ё','е').split())


def classify(question, clarification='', requested='ask'):
    if requested == 'ask' and (scoped_quotation(question) or requested_literal(question)):
        return 'internal'
    text=normalize(question+' '+clarification)
    internal=re.search(INTERNAL,text)
    explicit=re.search(LEGAL,text)
    labour=re.search(EMPLOYMENT,text)
    private=re.search(PRIVATE,text)
    civil=re.search(CIVIL,text)
    if not explicit and requested=='ask' and not internal and labour and re.search(r'кто (?:должен )?подпис',text):
        if re.search(r'агентск\w* и трудов|трудов\w* и агентск',text):
            return 'internal'
        return 'scope_clarification'
    if requested=='regulations' or (internal and not explicit and requested!='legal'):
        return 'internal'
    if re.search(TAX+'|'+ADMIN,text) or private or labour or explicit or requested=='legal' or (civil and
            re.search(r'что такое|определен|обязательн\w* услов|срок исков|по закону',text)):
        return 'mixed' if internal else 'legal'
    return 'manager' if requested=='other' else 'internal'


def corporate_part(question):
    parts=re.split(r'[?;!]+|,?\s+(?:а |и )(?=кто|как|в как|что|како|каки)',question,flags=re.I)
    part = ' '.join(p.strip() for p in parts if re.search(INTERNAL,normalize(p))) or question
    # Carry the object of "его" across clauses, without applying a legal rule to the internal role.
    if (re.search(r'трудов\w* договор',question,re.I) and not re.search(r'трудов\w* договор',part,re.I)
            and re.search(r'\bего\b|подпис\w* (?:этот )?договор',part,re.I)):
        part = re.sub(r'\bего\b|(?:этот )?договор\b','трудовой договор',part,count=1,flags=re.I)
    return part


def fetch(url):
    # The HTTP client only accepts a known public document URL. Never take a URL from a user.
    if url!=LABOUR_FILE and not any(re.fullmatch(re.escape(REFERENCE+str(i)+'/')+r'(?:[a-f0-9]{40}/)?',url) for _,i in CODES.values()):
        raise ValueError('Неизвестный источник права.')
    # --disable ignores user curlrc, including any setting that disables TLS.
    result=subprocess.run(['/usr/bin/curl','--disable','--fail','--silent','--proto','=https',
                           '--max-time','7','--max-filesize',str(MAX_SIZE),url],
                          capture_output=True,timeout=8,check=True)
    if not result.stdout or len(result.stdout)>MAX_SIZE:
        raise ValueError('Неверный размер ответа.')
    return result.stdout


def cached(url, parser):
    with LOCK:
        item=CACHE.get(url)
        if item and item[0]>time.monotonic():
            return item[1:]
    value=parser(fetch(url))
    checked=datetime.now(timezone.utc).isoformat(timespec='seconds')
    with LOCK:
        if len(CACHE)>=64:
            del CACHE[min(CACHE,key=lambda u:CACHE[u][0])]
        CACHE[url]=(time.monotonic()+3600,value,checked)
    return value,checked


ARTICLE = re.compile(r'^Статья\s+(\d+(?:\.\d+)*)\.\s+(.+)$',re.I)


def labour_book(raw):
    text=extract_document('tk.docx',raw)['text'].replace('\xa0',' ')
    if 'ТРУДОВОЙ КОДЕКС РОССИЙСКОЙ ФЕДЕРАЦИИ' not in text[:3000].upper() or '197-ФЗ' not in text[:3000]:
        raise ValueError('Неверный документ.')
    book={}
    entry=None
    for line in text.splitlines():
        line=line.strip()
        header=ARTICLE.match(line)
        if header:
            entry=(line,[])
            book[header[1]]=entry
        elif re.match(r'^(?:Раздел|Глава|Часть (?:первая|вторая|третья))\s',line,re.I):
            entry=None
        elif entry and line and not line.startswith(('(в ред.', '(часть ', '(абзац ', '(введен','(введён','КонсультантПлюс')):
            entry[1].append(line)
    if len(book)<300:
        raise ValueError('Не удалось проверить структуру ТК РФ.')
    return book


def index_html(raw):
    html=raw.decode('utf-8')
    entries={}
    for path,text in re.findall(r'<a\b[^>]*?href="([^"]+)"[^>]*>([^<>]+)</a>',html,re.I):
        m=ARTICLE.match(unescape(text).strip())
        if m:
            entries[m[1]]=(unescape(text).strip(),path)
    if not entries:
        raise ValueError('Не удалось прочитать оглавление.')
    return entries


class ArticleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth=0
        self.paragraph=None
        self.anchored=False
        self.lines=[]
    def handle_starttag(self,tag,attrs):
        if tag=='div':
            if self.depth:
                self.depth+=1
            elif 'document-page__content' in dict(attrs).get('class','').split():
                self.depth=1
        if tag=='p' and self.depth:
            self.paragraph=[]
            self.anchored=False
        if tag=='a' and self.paragraph is not None and re.fullmatch(r'dst[0-9]+',dict(attrs).get('id','')):
            self.anchored=True
    def handle_data(self,data):
        if self.paragraph is not None:
            self.paragraph.append(data)
    def handle_endtag(self,tag):
        if tag=='p' and self.paragraph is not None:
            line=' '.join(''.join(self.paragraph).split())
            if line and self.anchored:
                self.lines.append(line)
            self.paragraph=None
        if tag=='div' and self.depth:
            self.depth-=1


def matched_article(query, entries, code):
    exact=re.search(r'\bст(?:ать[ьяеию]|\.)\s*(\d+(?:\.\d+)*)',query)
    if exact:
        return exact[1] if exact[1] in entries else None
    for pattern,number in LAW_HINTS.get(code,[]):
        if re.search(pattern,query) and number in entries:
            return number
    ignore={'какие','какой','договор','договору','трудовой','можно','закону','такое','работник','статья'}
    terms={w[:6] for w in re.findall(r'[а-я]{4,}',query) if w not in ignore}
    scored=sorted(((len(terms & {w[:6] for w in re.findall(r'[а-я]{4,}',normalize(v[0])) if w not in ignore}),k)
                   for k,v in entries.items()),reverse=True)
    if scored and scored[0][0]>=2 and (len(scored)<2 or scored[0][0]>scored[1][0]):
        return scored[0][1]
    return None


def lookup(question, clarification=''):
    q=normalize(question+' '+clarification)
    result={'status':'no_match','jurisdiction':'РФ'}
    if re.search(FOREIGN,q) or re.search(r'(?:по праву|законодательству|по законам)\s+(?!росси|рф\b)[а-я]{3,}',q):
        return dict(result,status='jurisdiction',message='По указанной юрисдикции источник не подключён. Уточните применимую страну у юридической службы.')
    if os.environ.get('ASSISTANT_LEGAL_WEB','1')=='0':
        return dict(result,status='offline',message='Внешний правовой поиск отключён. Правовой ответ подтвердить не удалось.')
    if re.search(r'(?:на дату|по состоянию на|действовал\w* в|редакци\w* (?:от|за))\s*\d',q):
        return dict(result,status='no_match',message='Для ответа нужна редакция закона на указанную дату. Историческая редакция не подтверждена.')
    article=re.search(r'ст(?:ать[ьяеию]|\.)\s*(\d+)',q)
    number=int(article[1]) if article else 0
    # A named act has precedence over a related topic (e.g. labour violations under the administrative code).
    acts=(('labour',r'\bтк рф\b|трудов\w* кодекс'),('civil',r'\bгк рф\b|гражданск\w* кодекс'),
          ('tax',r'\bнк рф\b|налогов\w* кодекс'),('admin',r'\bкоап\b'),('privacy',r'152[\s-]*фз'))
    named={code for code,pattern in acts if re.search(pattern,q)}
    if len(named)>1:
        followup=normalize(clarification.rsplit(';',1)[-1])
        confirmed={code for code,pattern in acts if re.search(pattern,followup)}
        if len(confirmed)!=1:
            return dict(result,status='clarify',message='Какой из названных актов нужно проверить в первую очередь? Укажите один кодекс и статью.')
        named=confirmed
        if re.search(r'ст(?:ать[ьяеию]|\.)\s*\d',followup):
            q=followup
            number=int(re.search(r'ст(?:ать[ьяеию]|\.)\s*(\d+)',q)[1])
        elif len(set(re.findall(r'ст(?:ать[ьяеию]|\.)\s*(\d+(?:\.\d+)*)',q)))>1:
            return dict(result,status='clarify',message='Укажите вместе название кодекса и номер одной статьи.')
    def matches(code, pattern):
        return code in named if named else re.search(pattern,q)
    if matches('labour',EMPLOYMENT):
        code='labour'
    elif matches('privacy',PRIVATE):
        code='privacy'
    elif matches('civil',CIVIL):
        code=('civil4' if number>=1225 else 'civil3' if number>=1110 else
              'civil2' if number>=454 or re.search(r'агентск|подряда|поставки|аренды',q) else 'civil1')
    elif matches('tax',TAX):
        code='tax2' if number>=143 or re.search(r'ндс|ндфл|вычет',q) else 'tax1'
    elif matches('admin',ADMIN):
        code='admin'
    else:
        return dict(result,status='clarify',message='К какой области относится вопрос и какой закон имеется в виду? Можно указать вид договора или статью кодекса.')
    title,index=CODES[code]
    root=REFERENCE+str(index)+'/'
    source=LABOUR_PAGE if code=='labour' else root
    result.update(source=source,act=title)
    errors=(OSError,ValueError,subprocess.SubprocessError)
    try:
        use_book=False
        if code=='labour':
            try:
                entries,checked=cached(LABOUR_FILE,labour_book)
                use_book=True
            except errors:
                entries,checked=cached(root,index_html)
        else:
            entries,checked=cached(root,index_html)
        number=matched_article(q,entries,code)
        if not number:
            status='no_match' if re.search(r'ст(?:ать[ьяеию]|\.)\s*\d',q) else 'clarify'
            return dict(result,status=status,checked=checked,message='Не удалось однозначно определить применимую статью. Уточните, что нужно проверить по закону.')
        heading,item=entries[number]
        if use_book:
            lines=item
        else:
            if not re.fullmatch('/document/cons_doc_LAW_'+str(index)+r'/[a-f0-9]{40}/',item):
                raise ValueError('Некорректная ссылка в оглавлении.')
            source='https://www.consultant.ru'+item
            def parse(raw):
                doc=ArticleText()
                doc.feed(raw.decode('utf-8'))
                if not doc.lines or normalize(heading) not in normalize(doc.lines[0]):
                    raise ValueError('Заголовок не подтверждён.')
                return [l for l in doc.lines[1:] if not l.startswith(('(в ред.','(см.','(часть','(п.','(абзац','Путеводител','Перспективы'))]
            lines,checked=cached(source,parse)
        if not lines or re.search(r'утратил[аи]? силу',heading,re.I):
            raise ValueError('Текст статьи не подтверждён.')
        # Quotes are source material, not a conclusion about an employee's individual case.
        tokens={w[:6] for w in re.findall(r'[а-я]{4,}',q)}
        usable=[l for l in lines if not l.startswith(('(', 'См. ', 'О выявлении', 'Подготовлена ')) and l.strip()]
        usable=[l for l in usable if not re.match(r'^С \d\d\.\d\d\.\d{4} в (?:абз|ч|ст|п)',l)]
        if not usable:
            raise ValueError('Статья не содержит доступного текста.')
        selected=max(usable,key=lambda l:len(tokens & {w[:6] for w in re.findall(r'[а-я]{4,}',normalize(l))}))
        if re.search(r'что (?:такое|означает)|определение',q):
            selected=usable[0]
        if selected.endswith(':'):
            # Include the items governed by the introductory clause, through the closing period.
            start=usable.index(selected)
            items=[selected]
            for line in usable[start+1:]:
                items.append(line)
                if line.endswith('.'):
                    break
            selected='\n'.join(items)
        return dict(result,status='source',source=source,article=number,title=heading,quote=selected,checked=checked,article_text='\n\n'.join(usable) if sum(map(len,usable))<=80000 else '',
                    message='Материал к вопросу из опубликованного текста. Для решения по конкретной ситуации проверьте полную статью и редакцию на нужную дату.')
    except errors:
        return dict(result,status='unavailable',message='Не удалось получить и проверить текст статьи. За правовым разъяснением обратитесь в юридическую службу.')
