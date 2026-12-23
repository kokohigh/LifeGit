
const securityDialog=element('dialog');
const securityForm=element('form');
securityForm.append(element('h2','账号安全'),element('p','邮箱尚未验证，暂不提供邮件找回。改密将退出所有设备。','hint'));
securityForm.querySelector('h2').id='security-title';securityDialog.setAttribute('aria-labelledby','security-title');
function securityField(label) {
  const row=element('label',label), input=element('input'); input.type='password'; row.append(input); securityForm.append(row); return input;
}
const currentPassword=securityField('当前账号密码');
const nextPassword=securityField('新账号密码（至少 12 字符）');
const nextConfirmation=securityField('确认新密码');
currentPassword.autocomplete='current-password';
nextPassword.autocomplete=nextConfirmation.autocomplete='new-password';
for(const input of [currentPassword,nextPassword,nextConfirmation]){input.required=true;input.maxLength=1024;}
nextPassword.minLength=nextConfirmation.minLength=12;
async function changePassword(){
  if(!securityForm.reportValidity())return;
  if(nextPassword.value!==nextConfirmation.value) throw new Error('两次密码不一致');
  await api('/auth/change-password',{current_password:currentPassword.value,password:nextPassword.value});
  location.replace('/account');
}
const changePasswordSubmit=element('button','修改密码','primary');changePasswordSubmit.type='submit';
securityForm.addEventListener('submit',event=>{event.preventDefault();safe(()=>formAction(securityForm,changePassword));});
securityForm.append(changePasswordSubmit,button('关闭',()=>securityDialog.close()));
securityDialog.append(securityForm); document.body.append(securityDialog);
document.querySelector('#account-menu .account-menu-items').append(button('账号安全',()=>securityDialog.showModal()));
securityDialog.addEventListener('close',()=>securityForm.reset());
