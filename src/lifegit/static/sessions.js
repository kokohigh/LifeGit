
const sessionsDialog = element('dialog');
const sessionsHeading = element('h2','账号会话');
sessionsHeading.id='sessions-title';sessionsDialog.setAttribute('aria-labelledby',sessionsHeading.id);
const sessionsList = element('div');
sessionsDialog.append(sessionsHeading,element('p','撤销会话会同时锁定此账号的记忆库并结束当前 AI 访问。长期配对请在“连接 AI”中单独撤销。','hint'),sessionsList,
  button('关闭',()=>sessionsDialog.close()));
document.body.append(sessionsDialog);
async function showSessions() {
  const result = await api('/auth/sessions');
  sessionsList.replaceChildren(...result.sessions.map(session=>{
    const row=element('div',undefined,'reviewed-item');
    row.append(element('span',(session.current?'当前会话':'其他会话')+' · 最迟到期 '+new Date(session.expires*1000).toLocaleString('zh-CN')+' '),
      button('撤销',async()=>{
        const result=await api('/auth/revoke',{session_id:session.id});
        if(result.current) {location.href='/account';return;}
        await loadState(); await showSessions();
      }));
    return row;
  }));
  if(!sessionsDialog.open) sessionsDialog.showModal();
}
document.querySelector('#account-menu .account-menu-items').append(button('管理会话',showSessions));
