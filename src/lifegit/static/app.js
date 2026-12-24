'use strict';
const $ = selector => document.querySelector(selector);
const token = $('meta[name="lifegit-token"]').content;
let state = {locked: true, topics: []}, selected = null, rows = [], editing = null, requestId = null;
let organization = {spaces: [], topics: []}, currentSpace = 'general';
let actionTrigger = null;
let stateRequest = 0, topicRequest = 0;
document.addEventListener('click',event=>{actionTrigger=event.target.closest('button,summary,a') || document.activeElement;},true);
const kinds = {event:'事件', observation:'观察', state:'状态'};
const sources = {self_report:'本人自述', document:'文档', inference:'模型推测'};
const statuses = {approved:'已生效', rejected:'已驳回', pending:'异议待审批'};
let messageTimer;
document.addEventListener('close',event=>{
  const notice=$('#notice');
  if(event.target instanceof HTMLDialogElement && notice && event.target.contains(notice)){
    document.body.append(notice);notice.hidden=true;
  }
},true);
function notify(message, error = false) {
  const node = $('#notice');
  const dialog=document.querySelector('dialog[open]');
  const contextual=actionTrigger?.closest('form,section');
  (dialog && contextual && dialog.contains(contextual) ? contextual : dialog?.querySelector('form') || dialog || document.body).append(node);
  node.replaceChildren(element('span',message),button('关闭提示',()=>{node.hidden=true;}));
  node.className = error ? 'error' : ''; node.hidden = false;
  node.setAttribute('role',error ? 'alert' : 'status');
  clearTimeout(messageTimer); if (!error) messageTimer = setTimeout(() => {node.hidden = true;}, 7000);
}
async function api(path, body) {
  let response;
  try { response = await fetch(path, {method:body === undefined ? 'GET':'POST', cache:'no-store',
    headers:{'X-LifeGit-Token':token, 'Content-Type':'application/json'},
    body:body === undefined ? undefined : JSON.stringify(body)}); }
  catch (_) { throw new Error('无法连接记忆库。请检查本地服务或网络后重试，未提交的表单内容仍保留。'); }
  if (!response.headers.get('Content-Type')?.includes('application/json')) throw new Error('记忆库服务暂时不可用，请稍后重试。');
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) await loadState();
    throw new Error(data.error || '请求失败，请重试');
  }
  return data;
}
function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function button(text, action, className) {
  const node = element('button', text, className); node.type = 'button';
  node.addEventListener('click', () => safe(async()=>{
    if(node.closest('#account-menu'))$('#account-menu').open=false;
    const hadFocus=document.activeElement===node;node.disabled=true;
    try{await action();}finally{node.disabled=false;if(hadFocus && node.isConnected && document.activeElement===document.body && node.closest('dialog[open]'))node.focus();}
  })); return node;
}
async function safe(action) {try {await action();} catch (error) {notify(error.message, true);}}
async function formAction(form, action) {
  if(form.getAttribute('aria-busy')==='true')return;
  const controls=[...form.querySelectorAll('button')];
  form.setAttribute('aria-busy','true');controls.forEach(node=>node.disabled=true);
  try{await action();}finally{form.removeAttribute('aria-busy');controls.forEach(node=>node.disabled=false);}
}
function when(row) {
  if (row.precision === 'month') return row.valid_from.slice(0,7) + '（月份）';
  if (row.precision === 'range') return row.valid_from + ' 至 ' + (row.valid_to || '结束未知');
  return row.valid_from;
}
function localTime(value) {return value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '';}
function clearMemory() {
  stateRequest++; topicRequest++; actionTrigger=null;
  rows = []; editing = null; selected = null; requestId = null;
  for (const id of ['#timeline','#pending','#history-list','#topics','#reviewed']) $(id).replaceChildren();
  for (const dialog of document.querySelectorAll('dialog')) dialog.close();
  $('#record-form').reset(); $('#filters').reset(); $('#topic-form').reset();
  $('#account-menu').open=false;
  clearRemoteSecret();$('#remote-keys').replaceChildren();
  $('#memory-search').value = ''; $('#scope-summary').textContent = '';
  $('#mcp-config').value = ''; $('#config-section').hidden = true; $('#grants').replaceChildren(); $('#grant-topics').replaceChildren(); $('#paired-clients').replaceChildren(); $('#pairing-password').value = ''; $('#grant-form').reset(); $('#grant-history').disabled = false;
  $('#topic-name').textContent = '从一个主题开始';
  document.body.append($('#notice')); $('#notice').hidden = true;
}
async function loadState() {
  const request=++stateRequest, nextState=await api('/api/state');
  if(request!==stateRequest)return;
  state = nextState;
  $('#location-label').textContent = state.remote ? '云端加密记忆库' : '仅本机访问';
  document.title = state.remote ? 'LifeGit · 云端记忆库' : 'LifeGit · 本地记忆库';
  if (state.remote) $('#intro-copy').textContent = '记录新的经历，核对每一次纠正。原话、发生日期和确认过程，保存在你的云端加密记忆库。';
  $('#key-storage-hint').textContent = '口令保存在' + state.key_storage + '，并在你于客户端确认后解锁。只与会展示本人确认的可信客户端配对。';
  $('#connect-ai').hidden = state.locked;
  $('#account-menu').hidden = !state.account_mode;
  $('#account-identity').textContent = state.email || '';
  $('#gate').hidden = !state.locked; $('#workspace').hidden = state.locked; $('#lock').hidden = state.locked;
  if (state.locked) {
    clearMemory();
    $('#db-path').textContent = state.path;
    $('#gate-title').textContent = state.exists ? '解锁记忆库' : '创建测试记忆库';
    $('#unlock-submit').textContent = state.exists ? '解锁数据库' : '创建并解锁';
    $('#confirmation-label').hidden = state.exists; $('#confirmation').required = !state.exists;
    $('#gate-hint').textContent = state.exists ? '输入这个数据库的口令继续。15 分钟无操作后自动锁定。' : '此路径还没有数据库。设置口令后创建一个空的加密库，请妥善保管口令。';
    if (state.account_mode && state.managed) {
      $('#gate-hint').textContent='输入账号密码重新解锁，或退出后重新登录。';
      $('#password').closest('label').firstChild.textContent='账号密码';
    } else if (state.account_mode && !state.exists) {
      $('#gate-hint').textContent='此账号尚未建库。可设置独立口令创建空库，再重新写入记忆。';
    }
    return;
  }
  const nextOrganization=await api('/api/spaces');
  if(request!==stateRequest || state.locked)return;
  organization = nextOrganization;
  const spaceFilter = $('#space-filter');
  spaceFilter.replaceChildren(...organization.spaces.map(s => {const o=element('option',s.title+(s.owner_only?'（仅本人）':'')+(s.archived?'（已归档）':''));o.value=s.space_id;return o;}));
  spaceFilter.value = currentSpace;
  const visibleTopics = organization.topics.filter(t => t.space_id === currentSpace);
  if (!visibleTopics.some(t => t.topic_id === selected)) selected = visibleTopics[0]?.topic_id || null;
  $('#topics').replaceChildren(...visibleTopics.map(topic => button(topic.title, async () => {
    selected = topic.topic_id; $('#filters').reset(); $('#memory-search').value = ''; await loadState();
  }, 'topic' + (topic.topic_id === selected ? ' active' : ''))));
  $('#new-record').disabled = !selected;
  $('#topic-name').textContent = state.topics.find(t => t.topic_id === selected)?.title || '从一个主题开始';
  const space = organization.spaces.find(s => s.space_id === currentSpace);
  $('#scope-summary').textContent = space?.owner_only ? '仅本人私密空间 · 无法向任何 Agent 分享' : space?.archived ? '已归档空间 · Agent 不可访问' : '当前空间：' + (space?.title || '') + '。Agent 按对象独立授权；在“分享与权限”中核对实际可见范围。';
  for (const topic of document.querySelectorAll('#topics button')) if (topic.classList.contains('active')) topic.setAttribute('aria-current','page');
  await loadTopic();
}
async function loadTopic() {
  const request=++topicRequest, topic=selected;
  if (!selected) {
    rows = [];
    $('#timeline').replaceChildren(element('div','先在左侧创建主题，再添加第一条记录。','empty'));
    $('#pending').replaceChildren(element('div','有异议的记忆才会在这里等待本人审批。','empty'));
    $('#timeline-count').textContent = '0'; $('#pending-count').textContent = '0'; $('#reviewed').replaceChildren(); return;
  }
  const params = new URLSearchParams({id:selected});
  const filters = new FormData($('#filters'));
  for (const key of ['start','end']) if (filters.get(key)) params.set(key, filters.get(key));
  if (filters.get('as_of')) params.set('as_of', new Date(filters.get('as_of')).toISOString());
  const data = await api('/api/topic?' + params);
  if(request!==topicRequest || selected!==topic || state.locked)return;
  rows = data.timeline;
  $('#timeline-mode').textContent = filters.get('as_of') ? '历史快照：显示当时状态和当前状态' : '仅显示当前可信记忆';
  $('#reviewed').replaceChildren(...data.reviewed.map(row => {
    const node = element('div', undefined, 'reviewed-item');
    node.append(element('p', statuses[row.action] + '：' + row.content), button('查看历史', () => showHistory(row.record_id)));
    return node;
  }));
  renderTimeline();
  $('#pending-count').textContent = String(data.disputed.length);
  $('#pending').replaceChildren(...data.disputed.map(renderDispute));
  if (!data.disputed.length) $('#pending').append(element('div','没有待处理异议。记忆默认直接保存，无需逐条审批。','empty'));
}
function renderTimeline() {
  const query = $('#memory-search').value.trim().toLocaleLowerCase();
  const visible = rows.filter(row => !query || [row.content,row.source_quote,row.source_ref,when(row)].join(' ').toLocaleLowerCase().includes(query));
  $('#timeline-count').textContent = String(visible.length);
  $('#timeline').replaceChildren(...visible.map(renderRecord));
  if (!visible.length) $('#timeline').append(element('div',query ? '没有匹配的记忆。试试其他关键词，或清除搜索后回顾全部记录。' : '这个日期范围内没有可信记忆。添加第一条记录，或调整回顾日期。','empty'));
}
$('#memory-search').addEventListener('input',renderTimeline);
$('#directory-toggle').addEventListener('click',()=>{
  const collapsed = $('.sidebar').classList.toggle('collapsed');
  $('#directory-toggle').setAttribute('aria-expanded',String(!collapsed));
  $('#directory-toggle').textContent = '空间与主题目录 ' + (collapsed ? '▸' : '▾');
});
document.addEventListener('pointerdown',event=>{if(!$('#account-menu').contains(event.target))$('#account-menu').open=false;});
document.addEventListener('keydown',event=>{if(event.key==='Escape' && $('#account-menu').open && !document.querySelector('dialog[open]')){$('#account-menu').open=false;$('#account-menu summary').focus();}});
function renderRecord(row) {
  const historical = Boolean($('#filters').elements.as_of.value);
  const node = element('article',undefined,'record');
  node.dataset.recordId=row.record_id;
  node.append(element('div',when(row),'date'));
  const body = element('div',undefined,'record-body');
  const meta = element('div',undefined,'meta');
  meta.append(element('span',kinds[row.kind],'badge'),element('span',sources[row.source_type]),element('span',row.author === 'local-owner' ? '本人记录' : row.author));
  const visibility = row.visibility;
  const scope = visibility ? [visibility.paired.length ? '配对可读：'+visibility.paired.join('、') : '',visibility.sessions.length ? '当前会话可读：'+visibility.sessions.join('、') : ''].filter(Boolean).join('；') || '当前仅本人可读' : '读取范围待核对';
  const scopeNode = element('p',scope,'record-scope');
  const actions = element('div',undefined,'record-actions');
  actions.append(button('查看历史', () => showHistory(row.record_id)));
  actions.append(button('分享与权限', () => openPermissions('record',row.record_id)), button('移动记忆', () => openMove('record',row.record_id)));
  if (!historical) actions.append(button('纠正记录', () => openEditor(row)), button('提出异议', () => openDispute(row)));
  if (historical) meta.append(element('span', row.trust_status_at_time === 'untrusted' ? '当时不可信' : '当时可信', 'badge'),
    element('span', row.current_trust_status === 'untrusted' ? '当前不可信' : '当前可信', 'badge'));
  body.append(meta,element('p',row.content),element('blockquote',row.source_quote,'quote'),scopeNode,
    element('div','生效于 ' + localTime(row.approved_at),'hint'),actions);
  node.append(body); return node;
}
function openDispute(row) {
  const form = $('#dispute-form'); form.reset();
  form.elements.record_id.value = row.record_id;
  form.elements.revision_id.value = row.revision_id;
  $('#dispute-dialog').showModal();
}
function renderDispute(item) {
  const node = element('article', undefined, 'proposal');
  node.append(element('span','不可信 · 本人审批','badge'), element('h3',item.current.content),
    element('blockquote','异议：' + item.objection.reason,'quote'));
  const approve = async revision => {
    await api('/api/trust',{record_id:item.record_id,revision_id:revision.revision_id,
      expected_head:item.current.revision_id,expected_objection:item.objection.sequence});
    await loadTopic(); notify('已由本人确认，记忆恢复可信。');
  };
  node.append(button('确认当前版本并恢复可信', () => approve(item.current),'primary'),
    button('编辑修订', () => openEditor(item.current)),
    button('查看历史', () => showHistory(item.record_id)));
  for (const candidate of item.candidates) {
    const box = element('div',undefined,'comparison');
    box.append(element('strong','待确认修订 · ' + candidate.author),
      element('p',when(candidate) + ' · ' + candidate.content),
      element('blockquote',candidate.source_quote,'quote'));
    const yes = button('批准此修订并恢复可信', () => approve(candidate),'primary');
    yes.disabled = candidate.stale; box.append(yes);
    if (candidate.stale) box.append(element('p','此修订版本已过期，请基于当前版本重新修改。','hint'));
    node.append(box);
  }
  return node;
}
$('#dispute-form').addEventListener('submit', event => {event.preventDefault(); safe(async () => {
  const form = $('#dispute-form');
  await api('/api/disputes',{record_id:form.elements.record_id.value,
    revision_id:form.elements.revision_id.value,reason:form.elements.reason.value});
  $('#dispute-dialog').close(); form.reset(); await loadTopic();
  notify('已标为不可信，退出正常查询，等待本人审批。');
});});
function updatePrecision() {
  const form = $('#record-form'); const precision = form.elements.precision.value;
  const dateInput = form.elements.valid_from;
  dateInput.type = precision === 'month' ? 'month' : 'date';
  $('#end-label').hidden = precision !== 'range';
  if (precision !== 'range') form.elements.valid_to.value = '';
}
function openEditor(row = null, restoring = null) {
  const form = $('#record-form'); form.reset(); editing = row; requestId = crypto.randomUUID();
  $('#editor-title').textContent = restoring ? '还原历史版本' : row ? '纠正记录':'新记录';
  $('#editing-hint').textContent = row ? (row.trust_status === 'untrusted' ? '此记忆存在异议。修订保存后，仍需你本人审批恢复可信。' : '保存后立即更新时间线，原版本继续保留。') : '每次新的经历单独记录；本人输入保存后直接进入时间线。';
  form.elements.kind.disabled = Boolean(row);
  $('#change-reason').required = Boolean(row);
  const source = restoring || row;
  if (source) {
    for (const field of ['kind','content','precision','source_type','source_quote','source_ref']) form.elements[field].value = source[field];
    updatePrecision();
    form.elements.valid_from.value = source.precision === 'month' ? source.valid_from.slice(0,7):source.valid_from;
    form.elements.valid_to.value = source.precision === 'range' ? source.valid_to || '' : '';
    form.elements.reason.value = restoring ? '还原至历史版本 ' + restoring.revision_id.slice(0,8) : '';
  } else {
    updatePrecision();
    const now = new Date(); form.elements.valid_from.value = new Date(now.getTime()-now.getTimezoneOffset()*60000).toISOString().slice(0,10);
  }
  $('#editor').showModal();
}
async function showHistory(id) {
  const {history, trust_history} = await api('/api/history?id=' + encodeURIComponent(id));
  const current = history.filter(r => r.status === 'approved').sort((a,b) => a.decision_sequence - b.decision_sequence).at(-1);
  $('#history-list').replaceChildren(...history.map((row,index) => {
    const node = element('section',undefined,'history-item');
    node.append(element('h3','版本 ' + (index+1) + ' · ' + statuses[row.status]), element('div',when(row),'date'),
      element('p',row.content), element('blockquote',row.source_quote,'quote'),
      element('p','录入：' + localTime(row.recorded_at) + (row.decided_at ? '\n生效处理：' + localTime(row.decided_at):''),'hint'));
    if (row.reason) node.append(element('p','修订原因：'+row.reason,'hint'));
    if (row.decision_reason) node.append(element('p','处理说明：'+row.decision_reason,'hint'));
    const details = element('details'); details.append(element('summary','来源与版本编号'),element('pre',JSON.stringify({
      record_id:row.record_id, revision_id:row.revision_id,parent_id:row.parent_id,
      source_type:row.source_type,source_ref:row.source_ref,author:row.author,decided_by:row.decided_by
    },null,2))); node.append(details);
    if (current && row.status === 'approved' && row.revision_id !== current.revision_id) {
      node.append(button('用此版本还原记录',() => {
        $('#history-dialog').close();
        openEditor(current,row);
      }));
    }
    return node;
  }));
  if (trust_history.length) {
    const audit = element('section', undefined, 'history-item');
    audit.append(element('h3','异议与可信状态历史'));
    for (const event of trust_history) audit.append(element('p',
      localTime(event.recorded_at) + ' · ' + (event.status === 'untrusted' ? '提出异议 / 不可信' : '本人审批 / 恢复可信') +
      ' · ' + event.actor + (event.reason ? ' · ' + event.reason : '')));
    $('#history-list').prepend(audit);
  }
  $('#history-dialog').showModal();
}
$('#unlock-form').addEventListener('submit',event => {
  event.preventDefault(); safe(async () => {
    const password = $('#password').value;
    if (!state.exists && password !== $('#confirmation').value) throw new Error('两次口令不一致，请重新输入。');
    const submit = $('#unlock-submit'); submit.disabled = true;
    try {
      await api('/api/unlock',{passphrase:password,create:!state.exists});
      $('#password').value = ''; $('#confirmation').value = ''; await loadState();
    } finally {submit.disabled = false;}
  });
});
$('#lock').addEventListener('click',() => safe(async () => {await api('/api/lock',{}); await loadState();}));
$('#topic-form').addEventListener('submit',event => {event.preventDefault(); safe(async () => {
  const result = await api('/api/topics',{title:$('#topic-title').value,space_id:currentSpace}); selected = result.topic_id;
  $('#topic-form').reset(); await loadState();
});});
$('#new-record').addEventListener('click',() => openEditor());
$('#record-form').elements.precision.addEventListener('change',updatePrecision);
$('#record-form').addEventListener('submit',event => {event.preventDefault(); safe(() => formAction($('#record-form'),async () => {
  const form = $('#record-form'); const payload = {topic_id:selected,request_id:requestId};
  for (const name of ['kind','author','content','valid_from','precision','source_type','source_ref','source_quote','reason']) payload[name] = form.elements[name].value;
  payload.valid_to = payload.precision === 'range' ? form.elements.valid_to.value || null : null;
  if (editing) {payload.record_id = editing.record_id; payload.parent_id = editing.revision_id;}
  const result = await api('/api/proposals',payload); $('#editor').close(); form.reset(); editing = null;
  await loadTopic(); $('#new-record').focus(); notify(result.trust_status === 'untrusted' ? '修订已保存，请在异议待审批区确认恢复可信。' : '已保存，记录已更新到时间线。');
}));});
$('#filters').addEventListener('submit',event => {event.preventDefault(); safe(loadTopic);});
$('#reset-filters').addEventListener('click',() => {$('#filters').reset(); $('#memory-search').value=''; safe(loadTopic);});
$('#refresh').addEventListener('click',() => safe(loadState));
for (const node of document.querySelectorAll('[data-close]')) node.addEventListener('click',() => $('#'+node.dataset.close).close());
for (const dialog of document.querySelectorAll('dialog')) {
  const title=dialog.querySelector('h2');if(!title.id)title.id=dialog.id+'-title';dialog.setAttribute('aria-labelledby',title.id);
}
safe(loadState);
// Observe auto-lock without keeping the vault alive merely by polling.
setInterval(async () => {
  if (!state.locked) {
    try {
      const response = await fetch('/api/state', {headers:{'X-LifeGit-Token':token}});
      const result = await response.json(); if (result.locked) await loadState();
    } catch (_) { /* Explicit actions report connection failures. */ }
  }
},30000);

function permissionText(scope) {
  const labels = {read:'读取',read_history:'历史',create:'新增',revise:'修改',dispute:'异议'};
  return Object.entries(labels).filter(([key]) => scope[key]).map(([,label]) => label).join('、') || '仅列出主题';
}
async function loadGrants() {
  const remoteIds=new Set();
  $('#remote-list-section').hidden=!state.account_mode;
  if(state.account_mode){
    const {keys}=await api('/api/remote-keys');
    $('#remote-keys').replaceChildren(...keys.map(key=>{
      remoteIds.add(key.client_id);
      const node=element('section',undefined,'reviewed-item');
      const expired=key.expired;
      node.append(element('h3',key.label),element('p',permissionText(key)),
        element('p',(expired?'已过期':key.active?'访问已启用':'访问已暂停')+'；密钥到期：'+localTime(key.expires_at*1000),'hint'));
      const enable=button('启用剩余有效期内访问',async()=>{await api('/api/remote-enable',{client_id:key.client_id});await loadGrants();notify('已启用，访问将在原密钥到期时结束。');});
      enable.disabled=expired||key.active;
      node.append(enable,button('撤销远程密钥',async()=>{await api('/api/unpair',{client_id:key.client_id});clearRemoteSecret();await loadGrants();notify('远程密钥已撤销，后续请求将被拒绝。');}));
      return node;
    }));
    if(!keys.length)$('#remote-keys').append(element('p','尚无远程连接。为每位 Agent 创建独立连接，先从只读范围开始。','empty'));
  }
  if (state.pairing_available) {
    const {clients} = await api('/api/pairings');
    $('#paired-clients').replaceChildren(...clients.filter(client=>!remoteIds.has(client.client_id)).map(client => {
      const node = element('div', undefined, 'reviewed-item');
      const titles = client.topic_ids.map(id => state.topics.find(t => t.topic_id === id)?.title || id).join('、');
      node.append(element('h3', client.label), element('p', titles + '；权限：' + permissionText(client) + '；每次最长 ' + client.minutes + ' 分钟'),
        button('撤销配对', async () => {
          await api('/api/unpair', {client_id:client.client_id});
          $('#mcp-config').value = ''; $('#config-section').hidden = true; await loadGrants();
        }));
      return node;
    }));
    if (!clients.some(client=>!remoteIds.has(client.client_id))) $('#paired-clients').append(element('p', '尚无 stdio 配对客户端。', 'hint'));
  } else {
    $('#paired-clients').replaceChildren(element('p', '持久配对目前需要 macOS 钥匙串；可使用临时连接。', 'hint'));
  }
  const {grants} = await api('/api/grants');
  $('#grants').replaceChildren(...grants.map(grant => {
    const node = element('div', undefined, 'reviewed-item');
    const titles = grant.topic_ids.map(id => state.topics.find(t => t.topic_id === id)?.title || id).join('、');
    node.append(element('h3', grant.label), element('p', titles + '；' + permissionText(grant) + '；到期：' + new Date(grant.expires_at*1000).toLocaleString('zh-CN')),
      button('撤销授权', async () => {await api('/api/revoke', {grant_id:grant.grant_id}); $('#mcp-config').value = ''; $('#config-section').hidden = true; await loadGrants();}));
    return node;
  }));
  if (!grants.length) $('#grants').append(element('p', '尚无有效授权。', 'hint'));
  if (selected && !state.locked) await loadTopic();
}
$('#connect-ai').addEventListener('click', () => safe(async () => {
  $('#grant-form').reset();clearRemoteSecret();
  $('#mcp-config').value = ''; $('#config-section').hidden = true;
  $('#connection-mode option[value="remote"]').disabled=!state.account_mode;
  $('#connection-mode').value = state.account_mode ? 'remote' : state.pairing_available ? 'paired' : 'temporary'; updateConnectionMode();
  $('#grant-topics').replaceChildren(...state.topics.map(topic => {
    const label = element('label', undefined, 'choice'); const input = element('input');
    input.type = 'checkbox'; input.value = topic.topic_id; input.checked = topic.topic_id === selected;
    label.append(input, element('span', topic.title)); return label;
  }));
  await loadGrants(); $('#ai-dialog').showModal();
}));
$('#grant-read').addEventListener('change', () => {
  $('#grant-history').disabled = !$('#grant-read').checked;
  if (!$('#grant-read').checked) $('#grant-history').checked = false;
});
$('#grant-form').addEventListener('submit', event => {event.preventDefault(); safe(() => formAction($('#grant-form'),async () => {
  clearRemoteSecret();
  const remote=$('#connection-mode').value==='remote';
  const identityOnly = $('#connection-mode').value === 'identity';
  const topic_ids = identityOnly ? [] : [...document.querySelectorAll('#grant-topics input:checked')].map(input => input.value);
  if (!topic_ids.length && !identityOnly && !remote) throw new Error('请至少选择一个主题，或选择仅配对身份。');
  const paired = $('#connection-mode').value !== 'temporary';
  const body = {label:$('#assistant-label').value, topic_ids, read:$('#grant-read').checked,
    read_history:$('#grant-history').checked, create:$('#grant-create').checked,
    revise:$('#grant-revise').checked, dispute:$('#grant-dispute').checked, minutes:Number($('#grant-minutes').value)};
  if (paired) body.passphrase = $('#pairing-password').value;
  const result = await api(remote ? '/api/remote-keys' : paired ? '/api/pairings' : '/api/grants', body);
  $('#pairing-password').value = '';
  if(remote){
    $('#config-section').hidden=true;$('#mcp-config').value='';
    $('#remote-url').value=result.url;$('#remote-key').value=result.key;
    $('#remote-expiry').textContent='此密钥与访问将在 '+localTime(result.expires_at*1000)+' 到期。';
    $('#remote-output').hidden=false;
  }else{$('#mcp-config').value = JSON.stringify(result.config, null, 2); $('#config-section').hidden = false;}
  await loadGrants();
  if(remote)$('#remote-output').scrollIntoView({block:'start'});
  else{$('#mcp-config').focus(); $('#mcp-config').select();}
}));});
$('#ai-dialog').addEventListener('close', () => {clearRemoteSecret();$('#pairing-password').value = ''; $('#mcp-config').value = ''; $('#config-section').hidden = true;});

function clearRemoteSecret(){
  $('#remote-key').value='';$('#remote-key').type='password';$('#remote-url').value='';
  $('#remote-output').hidden=true;$('#show-remote-key').textContent='显示密钥';
}
$('#hide-remote-key').addEventListener('click',clearRemoteSecret);
$('#refresh-remote-keys').addEventListener('click',()=>safe(loadGrants));
$('#show-remote-key').addEventListener('click',()=>{
  const hidden=$('#remote-key').type==='password';$('#remote-key').type=hidden?'text':'password';
  $('#show-remote-key').textContent=hidden?'遮住密钥':'显示密钥';
});
$('#copy-remote-key').addEventListener('click',()=>safe(async()=>{
  if(!$('#remote-key').value)throw new Error('密钥已隐藏，请新建连接后再复制。');
  try{await navigator.clipboard.writeText($('#remote-key').value);notify('已复制密钥，请只保存到客户端的安全凭据表单。');}
  catch(_){$('#remote-key').focus();$('#remote-key').select();throw new Error('浏览器不允许自动复制，请在本机手动复制选中内容。');}
}));

function updateConnectionMode() {
  clearRemoteSecret();$('#mcp-config').value='';$('#config-section').hidden=true;
  const remote=$('#connection-mode').value==='remote';
  const paired = $('#connection-mode').value !== 'temporary';
  const identityOnly = $('#connection-mode').value === 'identity';
  $('#grant-topics').closest('fieldset').hidden = identityOnly;
  for (const id of ['grant-read','grant-history','grant-create','grant-revise','grant-dispute']) $('#'+id).closest('.form-row').hidden = identityOnly;
  $('#pairing-password-label').hidden = !paired; $('#pairing-password').required = paired;
  $('#duration-label').textContent = remote ? '密钥与访问有效期' : paired ? '每次访问最长' : '授权有效期';
  $('#grant-form button.primary').textContent=remote?'创建远程密钥':'生成 MCP 配置';
  if(remote){$('#grant-minutes').value='15';$('#grant-read').checked=true;for(const id of ['grant-history','grant-create','grant-revise','grant-dispute'])$('#'+id).checked=false;}
  $('#grant-history').disabled=!$('#grant-read').checked;
  $('#connection-intro').textContent=remote ? '远程密钥在明确的范围和有效期内直接授权，不弹出 LifeGit 逐次确认。只发给可信 Agent；默认只读，锁库或重启会暂停访问。可不选主题，稍后通过单条记忆的分享与权限授权。' : paired ? '首次配对确定权限上限，以后在支持表单确认的 Agent 客户端确认本次访问。' : '临时凭据直接授权至本次到期，锁库或重启后失效；不保存数据库口令。';
  $('#key-storage-hint').textContent=remote ? '此密码仅用于本人验证，不是 API Key。远程连接不会弹出逐次确认；锁库或重启后访问暂停。' : '口令保存在' + state.key_storage + '，并在你于客户端确认后解锁。只与会展示本人确认的可信客户端配对。';
  if (!paired) $('#pairing-password').value = '';
}
$('#connection-mode').addEventListener('change', updateConnectionMode);

function makeDialog(title) {
  const opener=actionTrigger?.isConnected ? actionTrigger : document.activeElement;
  const recordId=opener.closest('.record')?.dataset.recordId, actionLabel=opener.textContent;
  const d=element('dialog',undefined,'management-dialog'); const heading=element('div',undefined,'dialog-heading');
  const titleNode=element('h2',title);titleNode.id='dialog-'+crypto.randomUUID();d.setAttribute('aria-labelledby',titleNode.id);
  heading.append(titleNode,button('关闭',()=>d.close())); d.append(heading);
  d.addEventListener('close',()=>{
    d.remove();
    const replacement=recordId ? [...document.querySelectorAll('.record[data-record-id="'+CSS.escape(recordId)+'"] button')].find(b=>b.textContent===actionLabel) : null;
    if(!state.locked)(opener.isConnected?opener:replacement || $('#new-record')).focus();
  }); document.body.append(d); return d;
}
function selectField(label, entries) {
  const l=element('label',label), s=element('select');
  for(const [value,text] of entries){const o=element('option',text);o.value=value;s.append(o);}
  l.append(s);return [l,s];
}
$('#space-filter').addEventListener('change',()=>safe(async()=>{currentSpace=$('#space-filter').value;selected=null;$('#memory-search').value='';$('#filters').reset();await loadState();}));
$('#manage-spaces').addEventListener('click',()=>safe(async()=>{
  const d=makeDialog('空间与权限');
  d.append(element('p','空间用于分类。每个 Agent 独立授权；未授权内容不可见。仅本人私密空间无法分享。','hint'));
  for(const space of organization.spaces){
    const form=element('form'), label=element('label','空间名称'), title=element('input');title.value=space.title;title.required=true;title.maxLength=100;label.append(title);
    const save=async()=>{if(!title.reportValidity())return;await api('/api/spaces',{space_id:space.space_id,title:title.value,archived:Boolean(space.archived)});d.close();await loadState();};
    form.addEventListener('submit',event=>{event.preventDefault();safe(()=>formAction(form,save));});
    form.append(label,button(space.archived?'取消归档':'归档空间',async()=>{await api('/api/spaces',{space_id:space.space_id,title:title.value,archived:!space.archived});d.close();await loadState();}),
      button('保存名称',save),
      button('配置空间权限',()=>{d.close();return openPermissions('space',space.space_id);}));
    d.append(form,element('hr'));
  }
  const label=element('label','自定义空间名称'), title=element('input');title.maxLength=100;label.append(title);
  const privateLabel=element('label',undefined,'choice'), privateInput=element('input');privateInput.type='checkbox';privateLabel.append(privateInput,element('span','仅本人私密（不可向 Agent 授权）'));
  d.append(label,privateLabel,button('创建空间',async()=>{if(!title.value.trim())throw new Error('请填写空间名称');const r=await api('/api/spaces',{title:title.value,owner_only:privateInput.checked});currentSpace=r.space_id;d.close();await loadState();},'primary'),
    button('配置当前主题权限',()=>{if(!selected)throw new Error('请先选择主题');d.close();return openPermissions('topic',selected);}));
  d.showModal();
}));
async function openMove(kind,target) {
  const d=makeDialog(kind==='topic'?'移动主题':'移动记忆');
  const options=kind==='topic'?organization.spaces.filter(s=>!s.archived).map(s=>[s.space_id,s.title]):organization.topics.filter(t=>!organization.spaces.find(s=>s.space_id===t.space_id)?.archived).map(t=>[t.topic_id,organization.spaces.find(s=>s.space_id===t.space_id)?.title+' / '+t.title]);
  const [label,destination]=selectField('移动到',options);
  d.append(element('p','移动后，已配对 Agent 对此对象将变为不可见。请检查新位置后重新授权。','hint'),label,button('确认移动',async()=>{await api('/api/move',{kind,target,destination:destination.value});d.close();await loadState();},'primary'));d.showModal();
}
$('#move-topic').addEventListener('click',()=>safe(async()=>{if(!selected)throw new Error('请先选择主题');await openMove('topic',selected);}));
async function openPermissions(kind,target) {
  const {clients}=await api('/api/pairings');
  const d=makeDialog(kind==='record'?'仅分享这一条记忆':'访问权限');
  const scope = kind==='record' ? rows.find(r=>r.record_id===target)?.content : kind==='topic' ? organization.topics.find(t=>t.topic_id===target)?.title : organization.spaces.find(s=>s.space_id===target)?.title;
  const excerpt=scope ? Array.from(scope).slice(0,80).join('')+(Array.from(scope).length>80?'…':'') : '所选对象';
  d.append(element('p',(kind==='record'?'单条记忆':kind==='topic'?'主题':'空间')+'：'+excerpt,'permission-context'));
  if(!clients.length){d.append(element('p','请先在“连接 AI”中为 Agent 创建独立配对身份。'));d.showModal();return;}
  const [cl,client]=selectField('Agent 配对身份',clients.map(c=>[c.client_id,c.label]));
  const [ml,mode]=selectField('访问方式',[['inherit','继承上级 / 原有授权'],['hidden','不可见（拒绝优先）'],['read','只读'],['write','读写']]);
  const actual=element('div',undefined,'permission-result');
  const refresh=async()=>{
    const result=await api('/api/permissions?'+new URLSearchParams({client_id:client.value,kind,target}));mode.value=result.mode;
    actual.replaceChildren(element('h3','已保存的实际权限与来源'));
    const labels={read:'读取',read_history:'历史',create:'新增',revise:'修改',dispute:'异议'};
    const render=(values)=>{for(const [power,value] of Object.entries(values))actual.append(element('p',labels[power]+'：'+(value[0]?'允许':'拒绝')+'；来源：'+value[1]));};
    if(kind==='space'){for(const [tid,values] of Object.entries(result.effective)){actual.append(element('h3',state.topics.find(t=>t.topic_id===tid)?.title||'主题'));render(values);}if(!Object.keys(result.effective).length)actual.append(element('p','空间暂无主题；规则将用于以后新建的主题。'));}
    else render(result.effective);
  };
  client.addEventListener('change',()=>safe(refresh));
  const save=async(value)=>{await api('/api/permissions',{client_id:client.value,kind,target,mode:value});await refresh();await loadTopic();notify('权限已更新，既有访问会话已结束。');};
  const rules=element('details',undefined,'permission-rules');
  rules.append(element('summary','授权规则与撤销说明'),element('p','显式不可见优先；下级读写不能突破上级只读。读写包含新增、修改与异议，不授予审批或历史。单条分享不会列出同级记忆或上级主题名称。修改权限会结束既有访问会话。撤权无法收回已经交付的副本。','hint'));
  d.append(cl,ml,actual,rules,button('保存权限',()=>save(mode.value),'primary'),button('立即撤销访问',()=>save('hidden')));
  await refresh();d.showModal();
}
