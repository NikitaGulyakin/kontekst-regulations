const $ = (selector) => document.querySelector(selector);
const documentList = $('#document-list');
const documentCount = $('#document-count');
const uploadDialog = $('#upload-dialog');
const uploadForm = $('#upload-form');
const toast = $('#toast');
let toastTimer;
let isUploading = false;
let editingDocument = null;
let selectedDepartment = 'all';
let previousQuestion = '';
let clarificationContext = '';
let modelPreferenceInitialized = false;

function updateApprovalCopy() {
  const enabled = $('#approval-copy').checked;
  $('#approval-address').hidden = !enabled;
  $('#approval-email').disabled = !enabled;
  $('#approval-email').required = enabled;
}
$('#approval-copy').addEventListener('change', updateApprovalCopy);
if (document.documentElement.dataset.jury) {
  $('#approval-help').textContent = 'На стенде используйте тестовый адрес. Копия появится в разделе «Почта сотрудника на стенде» с указанным получателем. Внешней доставки со стенда нет.';
  $('#approval-email').placeholder = 'employee@jury.invalid';
}
updateApprovalCopy();

function restoreSettings() {
  try {
    const saved = JSON.parse(localStorage.getItem('context-search-settings-v1') || '{}');
    if (['all', 'dbrct', 'security', 'technical'].includes(saved.department)) $('#preferred-department').value = saved.department;
    if (['3', '5', '10'].includes(saved.limit)) $('#result-limit').value = saved.limit;
    if (['all', 'current'].includes(saved.status)) $('#search-status').value = saved.status;
    if (typeof saved.excerpt === 'boolean') $('#generate-answer').checked = saved.excerpt;
  } catch (_) { /* Search still works when local storage is unavailable. */ }
}
function saveSettings() {
  try {
    localStorage.setItem('context-search-settings-v1', JSON.stringify({department: $('#preferred-department').value,
      limit: $('#result-limit').value, status: $('#search-status').value, excerpt: $('#generate-answer').checked}));
  } catch (_) { /* No questions, source text or credentials are stored. */ }
}
restoreSettings();
for (const selector of ['#preferred-department', '#result-limit', '#search-status', '#generate-answer']) {
  $(selector).addEventListener('change', () => {
    if (selector === '#preferred-department') {
      selectedDepartment = $('#preferred-department').value;
      clarificationContext = '';
    }
    saveSettings();
  });
}
$('#question').addEventListener('input', () => {
  if ($('#question').value.trim() !== previousQuestion) clarificationContext = '';
});

async function loadIntegrationStatus() {
  const target = $('#integration-status');
  try {
    const data = await request('/api/integration-status');
    const corpus = data.corpus || {};
    const messages = {
      configuration_required: 'База: не настроен список четырёх регламентов.',
      incomplete: `База: загружено и проверено оригиналов ${corpus.loaded || 0} из 4.`,
      ready: 'База: все четыре оригинала найдены и проверены.',
      development: `Режим разработки: документов ${corpus.loaded || 0}; ограничение четырьмя файлами выключено.`,
    };
    const mail = data.mail?.state === 'configured' ? 'Почта: параметры заданы, соединение не проверено.' : 'Почта: не настроена.';
    const inbox = data.incoming_mail?.state === 'configured' ? 'Входящая почта: параметры заданы, соединение не проверено.' : 'Входящая почта: не настроена.';
    const model = data.local_model?.enabled === true;
    $('#generate-model').disabled = !model;
    if (!modelPreferenceInitialized) { $('#generate-model').checked = model; modelPreferenceInitialized = true; }
    $('#incoming-enabled').checked = data.incoming_mail?.enabled === true;
    $('#incoming-enabled').disabled = false;
    $('#employee-enabled').disabled = false;
    $('#employee-enabled').checked = data.employee_mail?.enabled === true;
    $('#employee-address').textContent = data.employee_mail?.address ? 'Адрес для вопросов: ' + data.employee_mail.address : 'Адрес ящика ассистента ещё не указан.';
    target.replaceChildren();
    for (const line of [messages[corpus.state] || 'Состояние базы неизвестно.', mail, inbox,
      model ? 'Локальная модель включена; соединение не проверено.' : 'Локальная модель не включена.',
      'Confluence: подключение ещё не реализовано.', 'Разъяснение службы качества публикует уполномоченный сотрудник после проверки.']) {
      target.append(element('span', 'integration-line', line));
    }
  } catch (_) { target.textContent = 'Не удалось проверить состояние. Попробуйте обновить.'; }
}
$('#refresh-integrations').addEventListener('click', loadIntegrationStatus);
async function loadUsage() {
  const target = $('#usage-summary');
  try {
    const data = await request('/api/model-usage');
    if (!data.enabled) { target.textContent = 'Учёт токенов выключен в настройках запуска.'; return; }
    if (!Array.isArray(data.items) || !data.items.length) { target.textContent = 'Учёт включён, данных пока нет.'; return; }
    const totals = new Map();
    for (const row of data.items) {
      if (typeof row.model !== 'string') continue;
      const item = totals.get(row.model) || {requests:0,calls:0,input_tokens:0,output_tokens:0,incomplete_requests:0};
      for (const key of Object.keys(item)) if (Number.isSafeInteger(row[key]) && row[key] >= 0) item[key] += row[key];
      totals.set(row.model, item);
    }
    target.replaceChildren();
    for (const [model, item] of totals) {
      target.append(element('span', 'integration-line', `${model}: запросов ${item.requests}, вызовов модели ${item.calls}, входных токенов ${item.input_tokens}, выходных ${item.output_tokens}, неполных измерений ${item.incomplete_requests}.`));
    }
    if (data.truncated) target.append(element('span', 'integration-line', 'Показана только часть истории.'));
  } catch (_) { target.textContent = 'Не удалось загрузить показатели.'; }
}
$('#usage-panel').addEventListener('toggle', event => { if (event.currentTarget.open) loadUsage(); });
$('#refresh-usage').addEventListener('click', loadUsage);
for (const [selector, setting] of [['#incoming-enabled','incoming-mail'], ['#employee-enabled','employee-mail']]) {
$(selector).addEventListener('change', async (event) => {
  const control = event.currentTarget;
  const enabled = control.checked;
  control.disabled = true;
  try {
    await request('/api/settings/'+setting, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({enabled})});
    notify(enabled ? 'Канал включён.' : 'Канал выключен.');
  } catch (error) { control.checked = !enabled; notify(error.message, true); }
  finally { control.disabled = false; }
});
}

function showUnverifiedReplies(container, data) {
  container.replaceChildren();
  if (data.approved_answer) {
    const a = data.approved_answer;
    const message = element('article', 'mail-reply');
    message.append(element('strong', '', 'Утверждённое разъяснение службы качества'), element('p', '', a.text));
    const source = element('a', 'answer-citation', a.title + ', п. ' + a.point);
    source.href = approvedPointURL(a) || '/api/documents/' + a.document_id + '/file';
    message.append(source);
    container.append(message);
    return;
  }
  for (const reply of data.replies || []) {
    if (typeof reply.body !== 'string') continue;
    const message = element('article', 'mail-reply');
    message.append(element('strong', '', 'Письмо по обращению · не подтверждено'));
    message.append(element('p', '', reply.body));
    container.append(message);
  }
  if (data.unverified_replies > (data.replies || []).length) {
    container.append(element('p', '', 'Показаны последние 20 писем.'));
  }
}
$('#check-request').addEventListener('click', async () => {
  const number = $('#request-number').value.trim();
  const output = $('#request-check-status');
  if (!/^Q-[0-9a-f]{32}$/i.test(number)) {
    output.textContent = 'Введите номер обращения в формате Q- и 32 символа.';
    return;
  }
  const button = $('#check-request');
  $('#request-replies').replaceChildren();
  button.disabled = true;
  output.textContent = 'Проверяю входящую почту…';
  try {
    const data = await request('/api/quality-requests/' + number.slice(2).toLowerCase() + '/sync', {method: 'POST'});
    output.textContent = data.approved_answer ? 'Служба качества утвердила разъяснение.' : data.unverified_replies
      ? `Найдено писем: ${data.unverified_replies}. Они ещё не подтверждены и не добавлены в базу знаний.`
      : 'Подходящий ответ пока не найден. Проверьте позже.';
    if (data.scan_truncated) output.textContent += ' Проверены только последние письма по этому обращению.';
    showUnverifiedReplies($('#request-replies'), data);
  } catch (error) { output.textContent = error.message; }
  finally { button.disabled = false; }
});

function notify(message, error = false) {
  toast.textContent = message;
  toast.classList.toggle('error', error);
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 5000);
}

async function request(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || 'Не удалось выполнить запрос. Попробуйте ещё раз.');
    error.status = response.status;
    error.code = data.code;
    error.existingDocument = data.existing_document;
    throw error;
  }
  return data;
}

async function searchStream(body, onStatus) {
  if (document.documentElement.dataset.jury) {
    const id = crypto.randomUUID().replaceAll('-', '');
    const controller = new AbortController();
    let timer;
    async function progress() {
      try {
        const res = await fetch('/jury/progress/'+id, {signal:controller.signal});
        if (res.ok) {
          const state=await res.json();
          if (state.message && !controller.signal.aborted) onStatus(state.message);
        }
      } catch (_) { /* The search request independently reports the final result. */ }
      if (!controller.signal.aborted) timer=setTimeout(progress,800);
    }
    timer=setTimeout(progress,800);
    try {
      return await request('/api/search', {method:'POST', headers:{'Content-Type':'application/json','X-Search-Id':id}, body:JSON.stringify(body)});
    } finally {
      clearTimeout(timer);
      controller.abort();
    }
  }
  const response = await fetch('/api/search-stream', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
  });
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    throw new Error(problem.error || 'Не удалось выполнить поиск.');
  }
  if (!response.body) throw new Error('Браузер не поддерживает потоковый ответ.');
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '', result = null;
  const consume = (block) => {
    const lines = block.split('\n').filter(line => line.startsWith('data:'));
    if (!lines.length) return;
    const event = JSON.parse(lines.map(line => line.slice(5).trimStart()).join('\n'));
    if (event.type === 'status') onStatus(event.message || 'Обрабатываю запрос…');
    if (event.type === 'error') throw new Error(event.message || 'Не удалось выполнить поиск.');
    if (event.type === 'final') result = event.result;
  };
  try {
    while (true) {
      const {value, done} = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), {stream: !done});
      if (buffer.length > 10 * 1024 * 1024) throw new Error('Слишком большой ответ сервера.');
      let pos;
      while ((pos = buffer.indexOf('\n\n')) !== -1) {
        consume(buffer.slice(0, pos));
        buffer = buffer.slice(pos + 2);
      }
      if (done) break;
    }
  } finally { reader.releaseLock(); }
  if (!result) throw new Error('Поиск прервался до получения результата.');
  return result;
}

function element(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

function renderAnswer(text, reference) {
  const container = $('#answer-text');
  container.replaceChildren();
  // Only our final marker is a link. Bracketed numbers inside the original
  // document are part of the quotation and must remain unchanged.
  const source = Number.isInteger(reference?.source) && reference.source > 0 ? reference.source : 1;
  const marker = `[${source}]`;
  if (!text.endsWith(' ' + marker)) {
    container.textContent = text;
    return;
  }
  container.append(document.createTextNode(text.slice(0, -marker.length)));
  const point = reference?.source === source && Number.isInteger(reference.citation_index) && reference.citation_index > 0 && /^\d+(?:\.\d+)+$/.test(reference.point);
  const link = element('a', 'answer-citation', point ? `[${source}, п. ${reference.point}]` : marker);
  link.href = point ? `#citation-${source}-${reference.citation_index}` : `#result-${source}`;
  link.setAttribute('aria-label', point ? `Перейти к пункту ${reference.point}` : `Перейти к источнику ${source}`);
  container.append(link);
}

function renderModelAnswer(answer) {
  const section = $('#model-section');
  const body = $('#model-answer');
  body.replaceChildren();
  section.hidden = !answer;
  if (!answer) return;
  if (answer.status === 'approved') {
    $('#model-heading').textContent = 'Утверждённое дополнение службы качества';
    body.append(element('p', '', answer.text));
    const source = element('a', 'answer-citation', answer.title + ', п. ' + answer.point);
    source.href = approvedPointURL(answer) || '/api/documents/' + answer.document_id + '/file';
    body.append(source);
    $('#model-notice').textContent = 'Согласовал(а) ' + answer.reviewer + ' · ' + answer.approved_at.slice(0, 10);
    return;
  }
  if (answer.status === 'support' || answer.status === 'manager') {
    $('#model-heading').textContent = answer.status === 'manager' ? 'К кому обратиться' : 'СЛУЖБА ПОДДЕРЖКИ';
    body.append(element('p', '', answer.message));
    $('#model-notice').textContent = '';
    return;
  }
  $('#model-heading').textContent = answer.method === 'rule' && answer.status === 'clarify' ? 'УТОЧНЕНИЕ ПО ПУНКТУ' : answer.method === 'rule' ? 'ПРЕДВАРИТЕЛЬНЫЙ ОТВЕТ ПО ПУНКТУ' : 'ПРЕДВАРИТЕЛЬНЫЙ ОТВЕТ МОДЕЛИ';
  if (answer.status === 'draft' && Array.isArray(answer.claims)) {
    for (const claim of answer.claims) {
      if (typeof claim.text !== 'string') continue;
      const line = element('p', '', claim.text + ' ');
      for (const ref of claim.references || []) {
        if (!Number.isInteger(ref.source) || !Number.isInteger(ref.citation_index) || typeof ref.point !== 'string') continue;
        const link = element('a', 'answer-citation', `[${ref.source}, п. ${ref.point}]`);
        link.href = `#citation-${ref.source}-${ref.citation_index}`;
        line.append(link, document.createTextNode(' '));
      }
      body.append(line);
    }
    $('#model-notice').textContent = answer.message || 'Проверьте ответ и источники.';
  } else {
    const line = element('p', '', answer.status === 'clarify' ? (answer.question || 'Уточните вопрос.') : (answer.message || 'Не удалось подготовить ответ.'));
    for (const ref of answer.references || []) {
      if (!Number.isInteger(ref.source) || !Number.isInteger(ref.citation_index) || typeof ref.point !== 'string') continue;
      const link = element('a', 'answer-citation', ` [${ref.source}, п. ${ref.point}]`);
      link.href = `#citation-${ref.source}-${ref.citation_index}`;
      line.append(link);
    }
    body.append(line);
    $('#model-notice').textContent = answer.status === 'clarify' && answer.message ? answer.message : 'Ответ модели не подтверждён. Проверьте источники или обратитесь в службу качества.';
    if (answer.status === 'clarify') {
      const followup = element('div', 'scope-check');
      const label = element('label', '', 'Ваше уточнение');
      const input = document.createElement('input');
      input.type = 'text';
      input.maxLength = 500;
      input.setAttribute('aria-label', 'Ваше уточнение');
      const actions = element('div', 'scope-actions');
      const send = element('button', 'secondary-button', 'Продолжить');
      const unknown = element('button', 'secondary-button', answer.route === 'legal' ? 'Не знаю — нужна помощь юриста' : 'Не знаю — обратиться в службу качества');
      send.type = unknown.type = 'button';
      send.addEventListener('click', () => {
        const value = input.value.trim();
        if (!value) { notify('Введите уточнение.', true); return; }
        if ($('#question').value.trim() !== previousQuestion) { notify('Вопрос изменён. Сначала выполните новый поиск.', true); return; }
        const combined = clarificationContext ? clarificationContext + '; ' + value : value;
        if (combined.length > 1000) { notify('Уточнения слишком длинные. Задайте вопрос заново короче.', true); return; }
        clarificationContext = combined;
        $('#search-form').requestSubmit();
      });
      unknown.addEventListener('click', () => {
        if ($('#question').value.trim() !== previousQuestion) { notify('Вопрос изменён. Сначала выполните новый поиск.', true); return; }
        unknown.disabled = true;
        if (answer.route === 'legal') {
          followup.append(element('p','','За уточнением правовой ситуации обратитесь в юридическую службу.'));
          return;
        }
        noResultsActions(previousQuestion, followup, selectedDepartment, true, clarificationContext);
      });
      label.append(input);
      actions.append(send, unknown);
      followup.append(label, actions);
      body.append(followup);
    }
  }
}

function statusElement(doc) {
  const states = {
    current: ['Действует · указано вручную', 'current'],
    outdated: ['Устарел · указано вручную', 'outdated'],
    unknown: ['Статус не указан', 'unknown'],
  };
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  let [label, css] = states[doc.status] || states.unknown;
  if (doc.status === 'current' && doc.effective_until && doc.effective_until < today) {
    [label, css] = ['Срок истёк · даты указаны вручную', 'outdated'];
  } else if (doc.status === 'current' && doc.effective_from && doc.effective_from > today) {
    [label, css] = ['Ещё не действует · даты указаны вручную', 'unknown'];
  }
  return element('span', `doc-status ${css}`, label);
}

function approvedPointURL(answer) {
  return document.documentElement.dataset.jury
    ? '/jury/source/' + encodeURIComponent(answer.approval_id)
    : safeOriginalURL(answer.source_url);
}

function safeOriginalURL(value) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url.href : null;
  } catch (_) { return null; }
}

function copyablePassage(result) {
  const info = ['Источник: ' + (result.title || result.name || 'Без названия')];
  if (result.version) info.push('Версия: ' + result.version);
  if (result.page != null) info.push('Страница: ' + result.page);
  if (result.chunk != null) info.push('Фрагмент: ' + result.chunk);
  const citationNumbers = (result.citations || []).filter(c => typeof c.number === 'string' && typeof c.quote === 'string' && result.text.includes(c.quote)).map(c => c.number);
  if (citationNumbers.length) info.push('Номера в тексте: ' + citationNumbers.join(', '));
  info.push(statusElement(result).textContent);
  if (result.effective_from) info.push('Начало действия: ' + result.effective_from);
  if (result.effective_until) info.push('Окончание действия: ' + result.effective_until);
  const url = safeOriginalURL(result.source_url);
  if (url) info.push('Ссылка: ' + url);
  return info.join('\n') + '\n\nФрагмент документа:\n' + result.text + '\n\nПроверьте актуальность и контекст в оригинале.';
}

function renderCitedPassage(result, resultNumber) {
  const paragraph = element('p', 'result-text');
  const references = [];
  const text = result.text || '';
  let cursor = 0;
  for (const citation of result.citations || []) {
    if (typeof citation.number !== 'string' || typeof citation.quote !== 'string' || !citation.quote) continue;
    const start = text.indexOf(citation.quote, cursor);
    if (start < 0) continue;
    paragraph.append(document.createTextNode(text.slice(cursor, start)));
    const passage = element('span', 'citation-target', citation.quote);
    passage.id = `citation-${resultNumber}-${references.length + 1}`;
    paragraph.append(passage);
    references.push({number: citation.number, id: passage.id});
    cursor = start + citation.quote.length;
  }
  paragraph.append(document.createTextNode(text.slice(cursor)));
  return {paragraph, references};
}

function downloadLink(doc) {
  if (!doc.original_available || !/^[0-9a-f]{32}$/.test(doc.document_id || doc.id || '')) return null;
  const link = element('a', 'result-link', 'Скачать оригинал');
  link.href = `/api/documents/${doc.document_id || doc.id}/file`;
  link.setAttribute('download', '');
  return link;
}

async function loadDocuments() {
  try {
    const data = await request('/api/documents');
    const documents = data.documents || [];
    documentCount.textContent = documents.length;
    documentList.replaceChildren();
    if (!documents.length) {
      documentList.append(element('p', 'document-empty', 'Пока здесь пусто. Добавьте первый документ, чтобы начать поиск.'));
      return;
    }
    for (const doc of documents) {
      const row = element('div', 'document');
      const icon = element('span', 'document-icon', '▤');
      icon.setAttribute('aria-hidden', 'true');
      const details = element('div', 'document-details');
      details.append(element('div', 'document-name', doc.title || doc.name));
      if (doc.title && doc.title !== doc.name) details.append(element('div', 'document-date', doc.name));
      if (doc.same_name_count > 0) details.append(element('span', 'same-name', 'Есть другие файлы с таким именем; проверьте версии.'));
      details.append(statusElement(doc));
      const info = [];
      if (doc.version) info.push('Версия: ' + doc.version);
      if (doc.created_at) {
        const date = new Date(doc.created_at);
        if (!Number.isNaN(date.valueOf())) info.push('Добавлен ' + date.toLocaleDateString('ru-RU'));
      }
      if (info.length) details.append(element('div', 'document-date', info.join(' · ')));
      const edit = element('button', 'edit-button', 'Изменить');
      edit.type = 'button';
      edit.setAttribute('aria-label', `Изменить сведения о документе ${doc.title || doc.name}`);
      edit.title = 'Изменить сведения';
      edit.addEventListener('click', () => openDocumentDialog(doc));
      const remove = element('button', 'delete-button', '×');
      remove.type = 'button';
      remove.setAttribute('aria-label', `Удалить документ ${doc.title || doc.name}`);
      remove.title = 'Удалить документ';
      remove.addEventListener('click', async () => {
        if (!window.confirm(`Удалить документ «${doc.title || doc.name}» из базы?`)) return;
        remove.disabled = true;
        try {
          await request('/api/documents/' + encodeURIComponent(doc.id), {method: 'DELETE'});
          await loadDocuments();
          $('#results-section').hidden = true;
          notify('Документ удалён из базы');
        } catch (error) { notify(error.message, true); remove.disabled = false; }
      });
      const actions = element('div', 'document-actions');
      actions.append(edit, remove);
      row.append(icon, details, actions);
      documentList.append(row);
    }
  } catch (error) {
    documentList.replaceChildren(element('p', 'document-empty', 'Не удалось загрузить список документов.'));
    notify(error.message, true);
  } finally { loadIntegrationStatus(); }
}

function openDocumentDialog(doc = null) {
  uploadForm.reset();
  $('#duplicate-choice').hidden = true;
  $('#upload-error').hidden = true;
  editingDocument = doc;
  const isEditing = Boolean(doc);
  $('#upload-title').textContent = isEditing ? 'Изменить сведения' : 'Добавить документ';
  $('#dialog-intro').textContent = isEditing
    ? `Сведения о документе «${doc.title || doc.name}». Они не проверяются автоматически.`
    : 'Данные помогают найти источник и оценить его актуальность. Они не проверяются автоматически.';
  $('#file-field').hidden = isEditing;
  $('#file-input').required = !isEditing;
  $('#upload-submit').textContent = isEditing ? 'Сохранить' : 'Добавить документ';
  if (isEditing) {
    for (const name of ['title', 'version', 'status', 'effective_from', 'effective_until', 'owner', 'source_url']) {
      const field = uploadForm.elements.namedItem(name);
      field.value = doc[name] || (name === 'status' ? 'unknown' : '');
    }
  }
  uploadDialog.showModal();
}
$('#choose-file').addEventListener('click', () => openDocumentDialog());
$('#file-input').addEventListener('change', () => {
  // A decision to keep a duplicate applies only to the previously selected file.
  $('#allow-duplicate').checked = false;
  $('#duplicate-choice').hidden = true;
  $('#upload-error').hidden = true;
});
function closeDialog() { if (!isUploading) uploadDialog.close(); }
$('#close-dialog').addEventListener('click', closeDialog);
$('#cancel-upload').addEventListener('click', closeDialog);
uploadDialog.addEventListener('cancel', (event) => { if (isUploading) event.preventDefault(); });
uploadDialog.addEventListener('close', () => { uploadForm.reset(); editingDocument = null; });
uploadForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const doc = editingDocument;
  const file = $('#file-input').files[0];
  if (!doc && !file) return;
  if (file && file.size > 10 * 1024 * 1024) return notify('Максимальный размер файла — 10 МБ.', true);
  const form = new FormData(uploadForm);
  $('#upload-error').hidden = true;
  const button = $('#upload-submit');
  isUploading = true;
  button.disabled = true;
  button.textContent = doc ? 'Сохраняем…' : 'Загружаем…';
  try {
    let uploadResult;
    if (doc) {
      const metadata = {};
      for (const name of ['title', 'version', 'status', 'effective_from', 'effective_until', 'owner', 'source_url']) metadata[name] = form.get(name) || '';
      await request('/api/documents/' + encodeURIComponent(doc.id), {
        method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(metadata),
      });
    } else {
      uploadResult = await request('/api/documents', {method: 'POST', body: form});
    }
    isUploading = false;
    uploadDialog.close();
    await loadDocuments();
    $('#results-section').hidden = true;
    notify(doc ? 'Сведения о документе сохранены' : (uploadResult?.document?.same_name_count > 0 ? 'Документ добавлен. Уже есть файл с таким именем — проверьте версии.' : 'Документ добавлен в базу'));
  } catch (error) {
    if (!doc && error.status === 409 && error.code === 'duplicate') {
      $('#duplicate-choice').hidden = false;
      const existingName = error.existingDocument?.title || error.existingDocument?.name || 'другой документ';
      $('#duplicate-description').textContent = 'Этот файл уже загружен: ' + existingName + '. Можно сохранить отдельную копию.';
    } else {
      $('#upload-error').textContent = error.message;
      $('#upload-error').hidden = false;
    }
  }
  finally { isUploading = false; button.disabled = false; button.textContent = doc ? 'Сохранить' : 'Добавить документ'; }
});

// Batch imports are intentionally sequential and bounded; the same duplicate
// checks and local file-size limits apply as in the single-document dialog.
const batchFiles = $('#batch-files');
const batchButton = $('#choose-batch');
const batchReport = $('#batch-report');
batchButton.addEventListener('click', () => batchFiles.click());
batchFiles.addEventListener('change', async () => {
  const files = Array.from(batchFiles.files || []);
  if (!files.length) return;
  batchReport.hidden = false;
  batchReport.replaceChildren();
  if (files.length > 100) {
    batchReport.textContent = 'За один раз можно добавить не более 100 файлов.';
    batchFiles.value = '';
    return;
  }
  batchButton.disabled = true;
  $('#choose-file').disabled = true;
  let added = 0, duplicates = 0;
  const failures = [];
  try {
    for (let i = 0; i < files.length; i++) {
      const file = files[i];
      batchReport.textContent = `Обработка ${i + 1} из ${files.length}…`;
      if (file.size > 10 * 1024 * 1024) {
        failures.push(`${file.name}: файл больше 10 МБ`);
        continue;
      }
      const body = new FormData();
      body.append('file', file);
      body.append('status', 'unknown');
      try {
        await request('/api/documents', {method: 'POST', body});
        added++;
      } catch (error) {
        if (error.status === 409 && error.code === 'duplicate') duplicates++;
        else failures.push(`${file.name}: ${error.message}`);
      }
    }
    await loadDocuments();
    $('#results-section').hidden = true;
    batchReport.replaceChildren(element('p', '', `Добавлено: ${added}. Уже были в базе: ${duplicates}. Не удалось добавить: ${failures.length}.`));
    if (failures.length) {
      const details = element('details');
      details.append(element('summary', '', 'Показать ошибки'));
      const list = element('ul');
      for (const failure of failures) list.append(element('li', '', failure));
      details.append(list);
      batchReport.append(details);
    }
    if (added) batchReport.append(element('p', '', 'У добавленных файлов статус неизвестен. Укажите сведения через «Изменить».'));
  } finally {
    batchFiles.value = '';
    batchButton.disabled = false;
    $('#choose-file').disabled = false;
  }
});

function noResultsActions(question, list, department = 'all', autoQuality = false, extraContext = '', qualityOnly = false) {
  const wrapper = element('div', 'scope-check');
  wrapper.append(element('p', '', autoQuality ? 'Вопрос отмечен как относящийся к регламенту. Найденного фрагмента нет, направляем обращение в службу качества.' : 'Этот вопрос касается внутренних регламентов?'));
  const buttons = element('div', 'scope-actions');
  const yes = element('button', 'secondary-button', 'Да, отправить в службу качества');
  const no = element('button', 'secondary-button', 'Нет, вопрос по другой теме');
  const unsure = element('button', 'secondary-button', 'Не уверен');
  for (const button of [yes, no, unsure]) button.type = 'button';
  const outcome = element('p', 'scope-outcome');
  outcome.setAttribute('role', 'status');
  if (qualityOnly) {
    wrapper.firstChild.textContent = 'Адрес можно уточнить в службе качества.';
    yes.textContent = 'Направить вопрос в службу качества';
    no.hidden = unsure.hidden = true;
  }
  no.addEventListener('click', () => {
    buttons.hidden = true;
    outcome.textContent = 'По вопросам вне регламентов обратитесь к своему руководителю.';
  });
  unsure.addEventListener('click', () => {
    outcome.textContent = 'Если трудно сформулировать вопрос, обратитесь в службу поддержки компании. Если в регламенте не хватает сведений, вопрос можно направить в службу качества.';
  });
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const id = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  yes.addEventListener('click', async () => {
    yes.disabled = no.disabled = unsure.disabled = true;
    const notifyByEmail = $('#approval-copy').checked;
    const address = $('#approval-email');
    if (notifyByEmail && !address.reportValidity()) {
      yes.disabled = no.disabled = unsure.disabled = false;
      buttons.hidden = false;
      return;
    }
    const recipient = notifyByEmail ? address.value.trim() : '';
    outcome.textContent = 'Направляю обращение в службу качества…';
    try {
      const data = await request('/api/quality-requests', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({id, question, notify_by_email:notifyByEmail, notification_email:recipient, context: [department === 'all' ? '' : 'Подразделение: ' + ({dbrct:'ДБРЦТ', security:'Дирекция ИБ', technical:'Техническая дирекция'}[department] || ''), extraContext ? 'Уточнение пользователя: ' + extraContext : ''].filter(Boolean).join('\n')}),
      });
      const item = data.request || {};
      const number = 'Q-' + id;
      const messages = {
        accepted: `Письмо по обращению ${number} принято почтовым сервером. Доставка и ответ службы качества пока не подтверждены.`,
        rejected: `Не удалось отправить письмо по обращению ${number}. Обратитесь в службу качества другим способом.`,
        uncertain: `Не удалось подтвердить отправку обращения ${number}. Проверьте почту перед повторной отправкой.`,
        sending: `Отправка обращения ${number} ещё выполняется или её результат неизвестен. Проверьте почту перед повторной отправкой.`,
      };
      outcome.textContent = messages[item.status] || 'Не удалось определить статус письма. Проверьте почту перед повторной отправкой.';
      if (['accepted', 'uncertain', 'sending'].includes(item.status)) {
        outcome.textContent += recipient ? ' Утверждённый ответ будет доступен в чате. Вы запросили копию на ' + recipient + '.' : ' Утверждённый ответ будет доступен в чате.';
        if (notifyByEmail && address.value.trim() === recipient) {
          $('#approval-copy').checked = false;
          address.value = '';
          updateApprovalCopy();
        }
        const check = element('button', 'secondary-button', 'Проверить ответ по почте');
        const replyMessages = element('div', 'mail-replies');
        check.type = 'button';
        check.addEventListener('click', async () => {
          check.disabled = true;
          replyMessages.replaceChildren();
          outcome.textContent = 'Проверяю входящую почту…';
          try {
            const reply = await request('/api/quality-requests/' + id + '/sync', {method: 'POST'});
            outcome.textContent = reply.approved_answer ? 'Служба качества утвердила разъяснение.' : reply.unverified_replies
              ? `Найдено писем: ${reply.unverified_replies}. Ответы ещё не подтверждены и не добавлены в базу знаний.`
              : 'Подходящий ответ пока не найден. Проверьте позже.';
            if (reply.scan_truncated) outcome.textContent += ' Проверены только последние письма по этому обращению.';
            showUnverifiedReplies(replyMessages, reply);
          } catch (error) { outcome.textContent = error.message; }
          finally { check.disabled = false; }
        });
        wrapper.append(check, replyMessages);
        if (document.documentElement.dataset.jury) {
          document.dispatchEvent(new CustomEvent('jury-ticket', {detail:{id, wrapper, check}}));
        }
      }
    } catch (error) {
      if (error.status === 400 || error.status === 503) {
        buttons.hidden = false;
        yes.disabled = no.disabled = unsure.disabled = false;
      }
      outcome.textContent = [400,503].includes(error.status) ? error.message : `Не удалось подтвердить состояние обращения Q-${id}. Проверьте почту перед повторной отправкой.`;
    }
  });
  buttons.append(yes, no, unsure);
  wrapper.append(buttons, outcome);
  list.append(wrapper);
  if (autoQuality) {
    buttons.hidden = true;
    yes.click();
  }
}

function departmentClarification(question, clarification, list) {
  const wrap = element('div', 'scope-check');
  wrap.append(element('p', '', clarification.question));
  const actions = element('div', 'scope-actions');
  for (const option of clarification.options || []) {
    if (!['dbrct', 'security', 'technical'].includes(option.id)) continue;
    const button = element('button', 'secondary-button', option.label);
    button.type = 'button';
    button.addEventListener('click', () => {
      if (selectedDepartment !== option.id) clarificationContext = '';
      selectedDepartment = option.id;
      $('#search-form').requestSubmit();
    });
    actions.append(button);
  }
  const unknown = element('button', 'secondary-button', 'Не знаю');
  unknown.type = 'button';
  unknown.addEventListener('click', () => {
    if (clarification.approved_for_unknown) {
      wrap.remove();
      $('#results-title').textContent = 'Ответ службы качества';
      renderModelAnswer(clarification.approved_for_unknown);
      return;
    }
    actions.hidden = true;
    wrap.append(element('p', '', 'Ниже приведены найденные варианты с источниками. Если выбрать подразделение не получается, вопрос можно направить в службу качества.'));
    noResultsActions(question, wrap, 'all', false, clarificationContext);
  });
  actions.append(unknown);
  wrap.append(actions);
  list.append(wrap);
}

$('#search-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const question = $('#question').value.trim();
  if (!question) return;
  const scope = $('#question-scope').value;
  // Never apply a previous question's classification to a new question.
  $('#question-scope').value = 'ask';
  if (question !== previousQuestion) {
    selectedDepartment = $('#preferred-department').value;
    clarificationContext = '';
  }
  previousQuestion = question;
  const button = $('#search-button');
  button.disabled = true;
  button.textContent = 'Ищем…';
  $('#results-section').hidden = true;
  const progress = $('#search-progress');
  progress.hidden = false;
  progress.textContent = 'Запрос принят…';
  try {
    const data = await searchStream(
      {question, scope, clarification: clarificationContext, status: $('#search-status').value, generate_answer: $('#generate-answer').checked, department: selectedDepartment,
        generate_model: $('#generate-model').checked && !$('#generate-model').disabled, limit: Number($('#result-limit').value)},
      message => { progress.textContent = message; }
    );
    const law = $('#legal-section');
    law.replaceChildren();
    law.hidden = !data.legal;
    if (data.legal) {
      const item = data.legal;
      law.append(element('strong', '', 'Правовая справка · ' + item.jurisdiction));
      if (item.title) law.append(element('p', '', item.title));
      if (item.quote) law.append(element('blockquote', '', item.quote));
      law.append(element('p', '', item.message));
      if (item.article_text && item.article_text !== item.quote) {
        const article = element('details', 'scope-check');
        article.append(element('summary', '', 'Читать остальные положения статьи'));
        for (const paragraph of item.article_text.split('\n\n')) article.append(element('p', '', paragraph));
        law.append(article);
      }
      if (safeOriginalURL(item.source)) {
        const link = element('a', 'answer-citation', item.act + ' · открыть публикацию');
        link.href = item.source;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        law.append(link);
      }
      if (item.checked) law.append(element('small', '', 'Источник проверен ' + new Date(item.checked).toLocaleString('ru-RU')));
    }
    const results = data.results || [];
    const glossary = Array.isArray(data.glossary) ? data.glossary : [];
    const definition = question.match(/^\s*(?:что\s+(?:означает|такое|значит)|как\s+расшифровывается|расшифруйте)\s+([A-Za-zА-Яа-яЁё0-9-]+)[?.!\s]*$/i);
    const glossaryOnly = Boolean(definition && glossary.some(item => item.term === definition[1]));
    const list = $('#results-list');
    list.replaceChildren();
    $('#results-count').textContent = results.length ? `Найдено: ${results.length}` : '';
    $('#results-title').textContent = results.length ? 'Подходящие фрагменты' : data.model_answer?.status === 'approved' ? 'Ответ службы качества' : glossaryOnly ? 'Найдена расшифровка' : data.model_answer?.status === 'support' ? 'Нужно описать вопрос' : 'Ничего не найдено';
    if (data.legal && !data.corporate_question) $('#results-title').textContent = 'Поиск по законодательству';
    if (data.model_answer?.status === 'manager') $('#results-title').textContent = 'Вопрос вне регламентов';
    $('#results-query').textContent = 'Запрос: ' + question + (clarificationContext ? ' · Уточнение: ' + clarificationContext : '');
    const filters = data.filters || {};
    const departmentNames = {all: 'все подразделения', dbrct: 'ДБРЦТ', security: 'Дирекция ИБ', technical: 'Техническая дирекция'};
    $('#results-filters').textContent = 'Фильтры: ' + (filters.status === 'current' ? 'отмеченные действующими' : 'все статусы') +
      ' · ' + (departmentNames[filters.department] || 'все подразделения') + ' · до ' + (filters.limit || 5) + ' фрагментов';
    $('#results-note').textContent = data.message || 'Проверьте документ и его актуальность перед использованием информации.';
    const corrections = Object.assign({}, ...results.map(result => result.corrections || {}));
    const entries = Object.entries(corrections).filter(([from, to]) => typeof from === 'string' && typeof to === 'string');
    $('#results-corrections').hidden = entries.length === 0;
    $('#results-corrections').textContent = entries.length ? 'Для поиска использованы замены: ' + entries.map(([from, to]) => `${from} → ${to}`).join(', ') + '. Проверьте исправления.' : '';
    $('#answer-section').hidden = !data.answer;
    renderModelAnswer(glossaryOnly ? null : data.model_answer);
    const glossaryBody = $('#glossary-terms');
    glossaryBody.replaceChildren();
    for (const item of glossary) {
      if (typeof item.term === 'string' && typeof item.meaning === 'string')
        glossaryBody.append(element('p', '', `${item.term} — ${item.meaning}`));
    }
    $('#glossary-section').hidden = glossaryBody.childElementCount === 0;
    renderAnswer(data.answer || '', data.answer_reference);
    $('#answer-warning').hidden = !data.answer_warning;
    $('#answer-warning').textContent = data.answer_warning || '';
    if (data.clarification) departmentClarification(question, data.clarification, list);
    if ((!data.legal || data.corporate_question) && !results.length && !glossaryOnly && !data.clarification && !['clarify', 'support', 'approved','manager'].includes(data.model_answer?.status)) {
      list.append(element('div', 'result-empty', 'По выбранным фильтрам подходящий фрагмент не найден. Проверьте подразделение и статус документов.'));
      const coverage = data.coverage || {};
      const completeSearch = coverage.available_documents > 0 && coverage.searched_documents === coverage.available_documents;
      if (scope === 'regulations' && !completeSearch) {
        list.append(element('p', 'results-note', 'Автоматически письмо не отправлено: поиск охватил не все загруженные документы. Измените фильтры или отправьте вопрос вручную.'));
      }
      noResultsActions(data.corporate_question || question, list, selectedDepartment, scope === 'regulations' && completeSearch, clarificationContext, data.model_answer?.route === 'quality');
    }
    results.forEach((result, index) => {
      const card = element('article', 'result-card');
      card.id = 'result-' + String(index + 1);
      const heading = element('div', 'result-card-header');
      const number = element('span', 'result-number', String(index + 1).padStart(2, '0'));
      const info = element('div');
      info.append(element('div', 'result-source', result.title || result.name));
      if (result.title && result.title !== result.name) info.append(element('div', 'result-filename', result.name));
      const meta = [];
      if (result.page !== undefined && result.page !== null) meta.push('Страница ' + result.page);
      if (result.chunk !== undefined) meta.push('Фрагмент ' + result.chunk);
      if (result.version) meta.push('Версия: ' + result.version);
      if (result.effective_from) meta.push('Действует с: ' + result.effective_from);
      if (result.effective_until) meta.push('Действует до: ' + result.effective_until);
      if (result.owner) meta.push('Ответственный: ' + result.owner);
      if (meta.length) info.append(element('div', 'result-meta', meta.join(' · ')));
      const facts = element('div', 'result-facts');
      facts.append(statusElement(result));
      info.append(facts);
      heading.append(number, info);
      const cited = renderCitedPassage(result, index + 1);
      card.append(heading);
      if (cited.references.length) {
        const refs = element('div', 'citation-links');
        refs.append(element('span', '', 'Номера в тексте: '));
        cited.references.forEach((ref, i) => {
          if (i) refs.append(document.createTextNode(', '));
          const link = element('a', '', 'п. ' + ref.number);
          link.href = '#' + ref.id;
          refs.append(link);
        });
        card.append(refs);
      }
      card.append(cited.paragraph);
      const context = result.context;
      if (context && (context.before || context.after)) {
        const details = element('details', 'result-context');
        details.append(element('summary', '', 'Показать соседний текст'));
        if (context.before) {
          details.append(element('div', 'result-context-label', 'Перед найденным фрагментом'));
          details.append(element('p', 'result-context-text', context.before));
        }
        if (context.after) {
          details.append(element('div', 'result-context-label', 'После найденного фрагмента'));
          details.append(element('p', 'result-context-text', context.after));
        }
        card.append(details);
      }
      const links = element('div', 'result-links');
      const copy = element('button', 'copy-passage', 'Скопировать с источником');
      copy.type = 'button';
      copy.addEventListener('click', async () => {
        try {
          if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error('clipboard unavailable');
          await navigator.clipboard.writeText(copyablePassage(result));
          notify('Фрагмент и сведения об источнике скопированы.');
        } catch (_) { notify('Не удалось скопировать. Выделите и скопируйте фрагмент вручную.', true); }
      });
      links.append(copy);
      const download = downloadLink(result);
      if (download) links.append(download);
      const url = safeOriginalURL(result.source_url);
      if (url) {
        const original = element('a', 'result-link', 'Открыть источник ↗');
        original.href = url;
        original.target = '_blank';
        original.rel = 'noopener noreferrer';
        links.append(original);
      }
      if (links.childNodes.length) card.append(links);
      list.append(card);
    });
    if (results.length && data.model_answer?.route === 'quality') {
      noResultsActions(data.corporate_question || question, list, selectedDepartment, false, clarificationContext, true);
    } else if (results.length && !data.clarification) {
      const help = element('details', 'scope-check');
      help.append(element('summary', '', 'Не нашли ответ среди фрагментов?'));
      noResultsActions(data.corporate_question || question, help, selectedDepartment, false, clarificationContext);
      list.append(help);
    }
    $('#results-section').hidden = false;
    $('#results-section').scrollIntoView({behavior: 'smooth', block: 'start'});
  } catch (error) { notify(error.message, true); }
  finally {
    progress.hidden = true;
    button.disabled = false;
    button.replaceChildren(document.createTextNode('Найти '), element('span', '', '↗'));
    button.lastChild.setAttribute('aria-hidden', 'true');
  }
});

for (const button of document.querySelectorAll('[data-question]')) {
  button.addEventListener('click', () => { $('#question').value = button.dataset.question; $('#question').focus(); });
}
loadDocuments();
