'use strict';
let csrf;
const form = document.querySelector('#account-form');
const notice = document.querySelector('#account-notice');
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
    const response = await fetch('/auth/' + event.submitter.value, {method:'POST',
      headers:{'Content-Type':'application/json','X-LifeGit-Token':csrf},
      body:JSON.stringify({email:form.elements.email.value,password:form.elements.password.value})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    form.reset(); location.replace('/');
  } catch (error) { notice.textContent=error.message; }
  finally {buttons.forEach(button => {button.disabled=false;});}
});
bootstrap().catch(error => {notice.textContent=error.message;});
