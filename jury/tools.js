const postJury = (url,data) => request(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
let sample;
request('/jury/example.json').then(data=>{
  if (data.question) {sample=data; $('#try-quality').hidden=false;}
}).catch(()=>{});
$('#try-quality').onclick = () => {
  $('#question').value=sample.question;
  $('#preferred-department').value=sample.department;
  $('#preferred-department').dispatchEvent(new Event('change'));
  $('#question-scope').value='regulations';
  $('#question').focus();
};
function addEditor(id, parent, check, example=false) {
  parent.querySelector('.jury-editor')?.remove();
  const box=element('details','jury-controls jury-editor');
  box.append(element('summary','','Роль службы качества · проверить и утвердить пояснение'));
  box.append(element('p','','Действия в этой роли влияют только на вашу сессию. Отправьте текст письмом, проверьте его получение и подтвердите связь с действующим пунктом.'));
  function field(label,tag) {
    const wrapper=element('label','',label), input=document.createElement(tag);
    wrapper.append(input); box.append(wrapper); return input;
  }
  const text=field('Пояснение службы качества','textarea');
  text.maxLength=4000;
  const doc=field('Регламент','select'),point=field('Номер пункта','input');
  point.placeholder='Например, 23.1';
  const status=element('p',''); status.setAttribute('role','status');
  if(example){text.value=sample.reply;point.value=sample.point;}
  request('/api/documents').then(data=>{
    for(const d of data.documents){
      const o=element('option','',d.title||d.name);o.value=d.id;doc.append(o);
      if(example && d.name===sample.name)doc.value=d.id;
    }
  }).catch(e=>status.textContent=e.message);
  function action(label,run){
    const b=element('button','secondary-button',label);b.type='button';
    b.onclick=async()=>{
      b.disabled=true;
      try{await run();}catch(e){status.textContent=e.message;}finally{b.disabled=false;}
    };
    box.append(b);
  }
  action('1. Отправить пояснение письмом',async()=>{
    await postJury('/jury/ticket/'+id+'/reply',{text:text.value});
    status.textContent='Письмо службы качества отправлено. Проверьте входящую почту.';
  });
  action('2. Получить письмо в чате',async()=>{
    const data=await postJury('/api/quality-requests/'+id+'/sync',{});
    showUnverifiedReplies(preview,data);
    status.textContent=data.approved_answer?'Ответ утверждён.':data.unverified_replies?'Письмо получено. Проверьте текст, регламент и пункт перед утверждением.':'Писем по обращению пока нет.';
  });
  action('3. Утвердить полученное пояснение',async()=>{
    const data=await postJury('/jury/ticket/'+id+'/approve',{document:doc.value,point:point.value.trim()});
    showUnverifiedReplies(preview,data);
    status.textContent='Полученный текст утверждён. Повторите исходный вопрос с тем же подразделением.';
    if(data.chat_mail)status.textContent+=data.chat_mail==='accepted'
      ? ' Копия принята почтовым сервером.' : ' Отправка почтовой копии не подтверждена.';
    check?.click();
  });
  const preview=element('div','mail-replies');
  box.append(status,preview);parent.append(box);
}
document.addEventListener('jury-ticket',({detail:{id,wrapper,check}})=>{
  $('#request-number').value='Q-'+id;
  addEditor(id,wrapper,check,sample && $('#question').value.trim()===sample.question && $('#preferred-department').value===sample.department);
});
$('#check-request').addEventListener('click',async()=>{
  const rid=$('#request-number').value.trim().replace(/^Q-/i,'').toLowerCase();
  const container=$('#request-replies').parentElement;
  container.querySelector('.jury-editor')?.remove();
  if(!/^[0-9a-f]{32}$/.test(rid))return;
  try{await request('/api/quality-requests/'+rid);addEditor(rid,container,null);}
  catch(_){/* The request checker displays the error. */}
});
let lastLetter='';
async function letters(send){
  const target=$('#letter-result');
  const buttons=[$('#letter-send'),$('#letter-refresh')];
  if(send && !$('#letter-text').value.trim()){target.textContent='Введите текст письма.';return;}
  buttons.forEach(b=>b.disabled=true);target.textContent='Проверяю почту…';
  try{
    const result=await postJury('/jury/letter',{text:send?$('#letter-text').value.trim():'',parent:$('#letter-thread').checked?lastLetter:''});
    target.replaceChildren();
    if(send)$('#letter-text').value='';
    lastLetter=result.letters.find(letter=>letter.to==='employee@jury.invalid')?.id||'';
    $('#letter-thread').disabled=!lastLetter;
    if(!lastLetter)$('#letter-thread').checked=false;
    if(!result.letters.length)target.textContent='Входящих писем пока нет.';
    for(const letter of result.letters){
      target.append(element('small','','Кому: '+letter.to),element('blockquote','',letter.text));
    }
  }catch(e){target.textContent=e.message;}
  finally{buttons.forEach(b=>b.disabled=false);}
}
$('#letter-send').onclick=()=>letters(true);
$('#letter-refresh').onclick=()=>letters(false);
