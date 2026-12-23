'use strict';
let csrf;
const form = document.querySelector('#account-form');
const notice = document.querySelector('#account-notice');
form.setAttribute('aria-describedby','account-notice');
function accountError(error) {
  notice.setAttribute('role','alert');
  notice.textContent=error instanceof TypeError || error instanceof SyntaxError ? '无法连接账号服务，请检查网络后重试。' : error.message;
}
function chooseMode(register) {
  document.querySelector('#account-title').textContent=register?'创建独立记忆库':'登录记忆库';
  document.querySelector('#invite-field').hidden=!register;
  form.elements.invite.required=register;
  let autocomplete='current-password';
  if(register)autocomplete='new-password';
  form.elements.password.autocomplete=autocomplete;
  form.querySelector('button[value="login"]').hidden=register;
  form.querySelector('button[value="register"]').hidden=!register;
  document.querySelector('#mode-login').setAttribute('aria-pressed',String(!register));
  document.querySelector('#mode-register').setAttribute('aria-pressed',String(register));
  notice.textContent='';
}
document.querySelector('#mode-login').addEventListener('click',()=>chooseMode(false));
document.querySelector('#mode-register').addEventListener('click',()=>chooseMode(true));
chooseMode(location.pathname==='/register-access');
async function bootstrap() {
  const response = await fetch('/auth/session', {cache:'no-store'});
  const session = await response.json();
  if (!response.ok) throw new Error(session.error);
  if (session.email) { location.replace('/'); return; }
  csrf = session.csrf;
}
form.addEventListener('submit', async event => {
  event.preventDefault();
  const buttons = form.querySelectorAll('button');
  buttons.forEach(button => {button.disabled=true;});
  try {
    if (!csrf) await bootstrap();
    const action=form.elements.invite.required?'register':'login';
    const response = await fetch('/auth/' + action, {method:'POST',
      headers:{'Content-Type':'application/json','X-LifeGit-Token':csrf},
      body:JSON.stringify({email:form.elements.email.value,password:form.elements.password.value,
        invite:form.elements.invite.value})});
    if (response.status === 429) throw new Error('请求过多，请稍候再试。');
    if (!response.headers.get('Content-Type')?.includes('application/json')) throw new Error('服务暂时不可用，请稍后重试。');
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    form.reset(); location.replace('/');
  } catch (error) { accountError(error); }
  finally {buttons.forEach(button => {button.disabled=false;});}
});
bootstrap().catch(accountError);
