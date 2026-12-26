/* Shared helpers for the owner panel */
const $ = (s, r=document) => r.querySelector(s);
const $$ = (s, r=document) => [...r.querySelectorAll(s)];

const csrf = () => (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || '';

function esc(v){
  return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function money(v){ return '₹' + Number(v||0).toLocaleString('en-IN'); }

async function api(url, opts = {}){
  const o = {credentials:'same-origin', ...opts, headers:{...(opts.headers||{})}};
  if (o.method && o.method !== 'GET') o.headers['X-CSRFToken'] = csrf();
  if (o.body && !(o.body instanceof FormData)){
    o.headers['Content-Type'] = 'application/json';
    o.body = JSON.stringify(o.body);
  }
  const r = await fetch(url, o);
  if (r.status === 401){ location.href = '/login/'; throw new Error('login'); }
  let data = {};
  try { data = await r.json(); } catch(e) {}
  if (!r.ok) throw new Error(data.error || 'Something went wrong. Try again.');
  return data;
}

function show(el, text, ok){
  el.className = 'msg ' + (ok ? 'ok' : 'err');
  el.textContent = text;
}
function hide(el){ el.className = 'msg'; el.textContent = ''; }
function todayISO(){
  // IST calendar date, independent of the phone's timezone
  return new Intl.DateTimeFormat('en-CA', {timeZone:'Asia/Kolkata'}).format(new Date());
}
