const $ = (selector) => document.querySelector(selector);
const documentList = $('#document-list');
const documentCount = $('#document-count');
const fileInput = $('#file-input');
const toast = $('#toast');
let toastTimer;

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
  if (!response.ok) throw new Error(data.error || 'Не удалось выполнить запрос. Попробуйте ещё раз.');
  return data;
}

function element(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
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
      details.append(element('div', 'document-name', doc.name));
      if (doc.created_at) {
        const date = new Date(doc.created_at);
        if (!Number.isNaN(date.valueOf())) details.append(element('div', 'document-date', 'Добавлен ' + date.toLocaleDateString('ru-RU')));
      }
      const remove = element('button', 'delete-button', '×');
      remove.type = 'button';
      remove.setAttribute('aria-label', `Удалить документ ${doc.name}`);
      remove.title = 'Удалить документ';
      remove.addEventListener('click', async () => {
        if (!window.confirm(`Удалить документ «${doc.name}» из базы?`)) return;
        remove.disabled = true;
        try {
          await request('/api/documents/' + encodeURIComponent(doc.id), {method: 'DELETE'});
          await loadDocuments();
          $('#results-section').hidden = true;
          notify('Документ удалён');
        } catch (error) { notify(error.message, true); remove.disabled = false; }
      });
      row.append(icon, details, remove);
      documentList.append(row);
    }
  } catch (error) {
    documentList.replaceChildren(element('p', 'document-empty', 'Не удалось загрузить список документов.'));
    notify(error.message, true);
  }
}

$('#choose-file').addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', async () => {
  const file = fileInput.files[0];
  if (!file) return;
  const form = new FormData();
  form.append('file', file);
  const button = $('#choose-file');
  button.disabled = true;
  button.textContent = 'Загружаем…';
  try {
    await request('/api/documents', {method: 'POST', body: form});
    await loadDocuments();
    notify('Документ добавлен в базу');
  } catch (error) { notify(error.message, true); }
  finally { fileInput.value = ''; button.disabled = false; button.textContent = '＋ Добавить документ'; }
});

$('#search-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const question = $('#question').value.trim();
  if (!question) return;
  const button = $('#search-button');
  button.disabled = true;
  button.textContent = 'Ищем…';
  try {
    const data = await request('/api/search', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({question})});
    const results = data.results || [];
    const list = $('#results-list');
    list.replaceChildren();
    $('#results-count').textContent = results.length ? `Найдено: ${results.length}` : '';
    $('#results-title').textContent = results.length ? 'Подходящие фрагменты' : 'Ничего не найдено';
    if (!results.length) list.append(element('div', 'result-empty', 'Попробуйте изменить формулировку или добавить документы, в которых может содержаться ответ.'));
    results.forEach((result, index) => {
      const card = element('article', 'result-card');
      const heading = element('div', 'result-card-header');
      const number = element('span', 'result-number', String(index + 1).padStart(2, '0'));
      const info = element('div');
      info.append(element('div', 'result-source', result.name));
      if (result.chunk !== undefined) info.append(element('div', 'result-meta', 'Фрагмент ' + result.chunk));
      heading.append(number, info);
      card.append(heading, element('p', 'result-text', result.text));
      list.append(card);
    });
    $('#results-section').hidden = false;
    $('#results-section').scrollIntoView({behavior: 'smooth', block: 'start'});
  } catch (error) { notify(error.message, true); }
  finally { button.disabled = false; button.innerHTML = 'Найти <span aria-hidden="true">↗</span>'; }
});

for (const button of document.querySelectorAll('[data-question]')) {
  button.addEventListener('click', () => { $('#question').value = button.dataset.question; $('#question').focus(); });
}
loadDocuments();
