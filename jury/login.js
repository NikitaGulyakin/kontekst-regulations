const field = document.querySelector('#code');
async function enter(event) {
  event?.preventDefault();
  const button = document.querySelector('button');
  button.disabled = true;
  try {
    const res = await fetch('/access', {method:'POST',headers:{Authorization:'Bearer '+field.value.trim()}});
    if (!res.ok) throw Error((await res.json()).error);
    sessionStorage.removeItem('jury');
    location.replace('/');
  } catch (error) {
    document.querySelector('#error').textContent = error.message;
    button.disabled = false;
  }
}
document.querySelector('form').addEventListener('submit',enter);
field.value = location.hash.slice(1) || sessionStorage.getItem('jury') || '';
if (location.hash) history.replaceState(null,'','/');
if (field.value) enter();
