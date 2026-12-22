'use strict';
const $ = selector => document.querySelector(selector);
const token = $('meta[name="lifegit-token"]').content;
let state = {locked: true, topics: []}, selected = null, rows = [], editing = null, requestId = null;
const kinds = {event:'事件', observation:'观察', state:'状态'};
const sources = {self_report:'本人自述', document:'文档', inference:'模型推测'};
const statuses = {approved:'已批准', rejected:'已驳回', pending:'待审批'};
let messageTimer;
function notify(message, error = false) {
  const node = $('#notice');
  (document.querySelector('dialog[open]') || document.body).append(node);
  node.textContent = message; node.className = error ? 'error' : ''; node.hidden = false;
  clearTimeout(messageTimer); messageTimer = setTimeout(() => {node.hidden = true;}, 7000);
}
async function api(path, body) {
  const response = await fetch(path, {method:body === undefined ? 'GET':'POST', cache:'no-store',
    headers:{'X-LifeGit-Token':token, 'Content-Type':'application/json'},
    body:body === undefined ? undefined : JSON.stringify(body)});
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
  node.addEventListener('click', () => safe(action)); return node;
}
async function safe(action) {try {await action();} catch (error) {notify(error.message, true);}}
function when(row) {
  if (row.precision === 'month') return row.valid_from.slice(0,7) + '（月份）';
  if (row.precision === 'range') return row.valid_from + ' 至 ' + (row.valid_to || '结束未知');
  return row.valid_from;
}
function localTime(value) {return value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '';}
function clearMemory() {
  rows = []; editing = null; selected = null; requestId = null;
  for (const id of ['#timeline','#pending','#history-list','#topics','#reviewed']) $(id).replaceChildren();
  for (const dialog of document.querySelectorAll('dialog')) dialog.close();
  $('#record-form').reset(); $('#filters').reset(); $('#topic-form').reset();
  $('#mcp-config').value = ''; $('#config-section').hidden = true; $('#grants').replaceChildren(); $('#grant-topics').replaceChildren(); $('#paired-clients').replaceChildren(); $('#pairing-password').value = ''; $('#grant-form').reset(); $('#grant-history').disabled = false;
  $('#topic-name').textContent = '从一个主题开始';
  document.body.append($('#notice')); $('#notice').hidden = true;
}
async function loadState() {
  state = await api('/api/state');
  $('#location-label').textContent = state.remote ? '云端加密记忆库' : '仅本机访问';
  document.title = state.remote ? 'LifeGit · 云端记忆库' : 'LifeGit · 本地记忆库';
  if (state.remote) $('#intro-copy').textContent = '记录新的经历，核对每一次纠正。原话、发生日期和确认过程，保存在你的云端加密记忆库。';
  $('#key-storage-hint').textContent = '口令保存在' + state.key_storage + '，并在你于客户端确认后解锁。只与会展示本人确认的可信客户端配对。';
  $('#connect-ai').hidden = state.locked;
  $('#gate').hidden = !state.locked; $('#workspace').hidden = state.locked; $('#lock').hidden = state.locked;
  if (state.locked) {
    clearMemory();
    $('#db-path').textContent = state.path;
    $('#gate-title').textContent = state.exists ? '解锁记忆库' : '创建测试记忆库';
    $('#unlock-submit').textContent = state.exists ? '解锁数据库' : '创建并解锁';
    $('#confirmation-label').hidden = state.exists; $('#confirmation').required = !state.exists;
    $('#gate-hint').textContent = state.exists ? '输入这个数据库的口令继续。15 分钟无操作后自动锁定。' : '此路径还没有数据库。设置口令后创建一个空的加密库，请妥善保管口令。';
    return;
  }
  if (!state.topics.some(t => t.topic_id === selected)) selected = state.topics[0]?.topic_id || null;
  $('#topics').replaceChildren(...state.topics.map(topic => button(topic.title, async () => {
    selected = topic.topic_id; $('#filters').reset(); await loadState();
  }, 'topic' + (topic.topic_id === selected ? ' active' : ''))));
  $('#new-record').disabled = !selected;
  $('#topic-name').textContent = state.topics.find(t => t.topic_id === selected)?.title || '从一个主题开始';
  await loadTopic();
}
async function loadTopic() {
  if (!selected) {
    $('#timeline').replaceChildren(element('div','先在左侧创建主题，再添加第一条记录。','empty'));
    $('#pending').replaceChildren(element('div','提交记录后，会在这里等待你审批。','empty'));
    $('#timeline-count').textContent = '0'; $('#pending-count').textContent = '0'; $('#reviewed').replaceChildren(); return;
  }
  const params = new URLSearchParams({id:selected});
  const filters = new FormData($('#filters'));
  for (const key of ['start','end']) if (filters.get(key)) params.set(key, filters.get(key));
  if (filters.get('as_of')) params.set('as_of', new Date(filters.get('as_of')).toISOString());
  const data = await api('/api/topic?' + params);
  rows = data.timeline;
  $('#reviewed').replaceChildren(...data.reviewed.map(row => {
    const node = element('div', undefined, 'reviewed-item');
    node.append(element('p', statuses[row.action] + '：' + row.content), button('查看历史', () => showHistory(row.record_id)));
    return node;
  }));
  $('#timeline-count').textContent = String(rows.length);
  $('#pending-count').textContent = String(data.pending.length);
  $('#timeline').replaceChildren(...rows.map(renderRecord));
  if (!rows.length) $('#timeline').append(element('div','这个查询范围内还没有已获批记录。添加记录并批准，或调整查询条件。','empty'));
  $('#pending').replaceChildren(...data.pending.map(renderProposal));
  if (!data.pending.length) $('#pending').append(element('div','暂时没有待审批提案。\n新的记录与纠正都会先来到这里。','empty'));
}
function renderRecord(row) {
  const node = element('article',undefined,'record');
  node.append(element('div',when(row),'date'));
  const body = element('div',undefined,'record-body');
  const meta = element('div',undefined,'meta');
  meta.append(element('span',kinds[row.kind],'badge'),element('span',sources[row.source_type]),element('span',row.author));
  const actions = element('div',undefined,'record-actions');
  actions.append(button('查看历史', () => showHistory(row.record_id)), button('纠正记录', () => openEditor(row)));
  body.append(meta,element('p',row.content),element('blockquote',row.source_quote,'quote'),
    element('div','批准于 ' + localTime(row.approved_at),'hint'),actions);
  node.append(body); return node;
}
function renderProposal(row) {
  const node = element('article',undefined,'proposal');
  node.append(element('span',row.parent_id ? '修订提案':'新记录','badge'),element('h3',row.content),
    element('div',when(row),'date'),element('div',sources[row.source_type] + ' / ' + row.author,'hint'),
    element('blockquote',row.source_quote,'quote'));
  if (row.source_ref) node.append(element('p','来源：' + row.source_ref,'hint'));
  if (row.reason) node.append(element('p','原因：' + row.reason,'hint'));
  if (row.current) {
    const diff = element('div',undefined,'comparison');
    for (const [title, version] of [['当前获批',row.current], ['本次提案',row]]) {
      const box = element('div'); box.append(element('strong',title),element('span',when(version)+'\n'+version.content)); diff.append(box);
    }
    node.append(diff);
  }
  if (row.stale) node.append(element('div','父版本已过期，不能直接批准。请查看历史并基于当前获批版本重新提交。','conflict'));
  const label = element('label','审批说明（可选）'); const input = element('input'); label.append(input); node.append(label);
  const actions = element('div',undefined,'actions');
  const decide = async approve => {
    await api('/api/decisions',{revision_id:row.revision_id, approve, reason:input.value});
    await loadTopic(); notify(approve ? '已批准，记录已进入时间线。':'已驳回，提案保留在版本历史。');
  };
  const yes = button('批准',() => decide(true),'primary'); yes.disabled = row.stale;
  actions.append(button('驳回',() => decide(false)),yes); node.append(actions,
    button('查看完整版本',() => showHistory(row.record_id)));
  return node;
}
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
  $('#editing-hint').textContent = row ? '提交后仍需审批。原版本继续保留，批准前不会改变时间线。' : '每次新的经历单独记录；提交后先进入待审批列表。';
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
  const {history} = await api('/api/history?id=' + encodeURIComponent(id));
  const current = history.filter(r => r.status === 'approved').sort((a,b) => a.decision_sequence - b.decision_sequence).at(-1);
  $('#history-list').replaceChildren(...history.map((row,index) => {
    const node = element('section',undefined,'history-item');
    node.append(element('h3','版本 ' + (index+1) + ' · ' + statuses[row.status]), element('div',when(row),'date'),
      element('p',row.content), element('blockquote',row.source_quote,'quote'),
      element('p','录入：' + localTime(row.recorded_at) + (row.decided_at ? '\n审批：' + localTime(row.decided_at):''),'hint'));
    if (row.reason) node.append(element('p','修订原因：'+row.reason,'hint'));
    if (row.decision_reason) node.append(element('p','审批说明：'+row.decision_reason,'hint'));
    const details = element('details'); details.append(element('summary','来源与版本编号'),element('pre',JSON.stringify({
      record_id:row.record_id, revision_id:row.revision_id,parent_id:row.parent_id,
      source_type:row.source_type,source_ref:row.source_ref,author:row.author,decided_by:row.decided_by
    },null,2))); node.append(details);
    if (current && row.status === 'approved' && row.revision_id !== current.revision_id) {
      node.append(button('用此版本提交还原提案',() => {
        $('#history-dialog').close();
        openEditor(current,row);
      }));
    }
    return node;
  }));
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
  const result = await api('/api/topics',{title:$('#topic-title').value}); selected = result.topic_id;
  $('#topic-form').reset(); await loadState();
});});
$('#new-record').addEventListener('click',() => openEditor());
$('#record-form').elements.precision.addEventListener('change',updatePrecision);
$('#record-form').addEventListener('submit',event => {event.preventDefault(); safe(async () => {
  const form = $('#record-form'); const payload = {topic_id:selected,request_id:requestId};
  for (const name of ['kind','author','content','valid_from','precision','source_type','source_ref','source_quote','reason']) payload[name] = form.elements[name].value;
  payload.valid_to = payload.precision === 'range' ? form.elements.valid_to.value || null : null;
  if (editing) {payload.record_id = editing.record_id; payload.parent_id = editing.revision_id;}
  await api('/api/proposals',payload); $('#editor').close(); form.reset(); editing = null;
  await loadTopic(); notify('已提交，请在待审批区核对并批准。');
});});
$('#filters').addEventListener('submit',event => {event.preventDefault(); safe(loadTopic);});
$('#reset-filters').addEventListener('click',() => {$('#filters').reset(); safe(loadTopic);});
$('#refresh').addEventListener('click',() => safe(loadState));
for (const node of document.querySelectorAll('[data-close]')) node.addEventListener('click',() => $('#'+node.dataset.close).close());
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

async function loadGrants() {
  if (state.pairing_available) {
    const {clients} = await api('/api/pairings');
    $('#paired-clients').replaceChildren(...clients.map(client => {
      const node = element('div', undefined, 'reviewed-item');
      const titles = client.topic_ids.map(id => state.topics.find(t => t.topic_id === id)?.title || id).join('、');
      node.append(element('h3', client.label), element('p', titles + '；每次最长 ' + client.minutes + ' 分钟'),
        button('撤销配对', async () => {
          await api('/api/unpair', {client_id:client.client_id});
          $('#mcp-config').value = ''; $('#config-section').hidden = true; await loadGrants();
        }));
      return node;
    }));
    if (!clients.length) $('#paired-clients').append(element('p', '尚无已配对客户端。', 'hint'));
  } else {
    $('#paired-clients').replaceChildren(element('p', '持久配对目前需要 macOS 钥匙串；可使用临时连接。', 'hint'));
  }
  const {grants} = await api('/api/grants');
  $('#grants').replaceChildren(...grants.map(grant => {
    const node = element('div', undefined, 'reviewed-item');
    const titles = grant.topic_ids.map(id => state.topics.find(t => t.topic_id === id)?.title || id).join('、');
    node.append(element('h3', grant.label), element('p', titles + '；' + (grant.read ? '可读记录' : '仅提交') + (grant.history ? '，可读历史' : '') + '；到期：' + new Date(grant.expires_at*1000).toLocaleString('zh-CN')),
      button('撤销授权', async () => {await api('/api/revoke', {grant_id:grant.grant_id}); $('#mcp-config').value = ''; $('#config-section').hidden = true; await loadGrants();}));
    return node;
  }));
  if (!grants.length) $('#grants').append(element('p', '尚无有效授权。', 'hint'));
}
$('#connect-ai').addEventListener('click', () => safe(async () => {
  $('#mcp-config').value = ''; $('#config-section').hidden = true;
  $('#connection-mode').value = state.pairing_available ? 'paired' : 'temporary'; updateConnectionMode();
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
$('#grant-form').addEventListener('submit', event => {event.preventDefault(); safe(async () => {
  const topic_ids = [...document.querySelectorAll('#grant-topics input:checked')].map(input => input.value);
  if (!topic_ids.length) throw new Error('请至少选择一个主题。');
  const paired = $('#connection-mode').value === 'paired';
  const body = {label:$('#assistant-label').value, topic_ids, read:$('#grant-read').checked,
    history:$('#grant-history').checked, minutes:Number($('#grant-minutes').value)};
  if (paired) body.passphrase = $('#pairing-password').value;
  const result = await api(paired ? '/api/pairings' : '/api/grants', body);
  $('#pairing-password').value = '';

  $('#mcp-config').value = JSON.stringify(result.config, null, 2); $('#config-section').hidden = false;
  await loadGrants(); $('#mcp-config').focus(); $('#mcp-config').select();
});});
$('#ai-dialog').addEventListener('close', () => {$('#pairing-password').value = ''; $('#mcp-config').value = ''; $('#config-section').hidden = true;});

function updateConnectionMode() {
  const paired = $('#connection-mode').value === 'paired';
  $('#pairing-password-label').hidden = !paired; $('#pairing-password').required = paired;
  $('#duration-label').textContent = paired ? '每次访问最长' : '授权有效期';
  if (!paired) $('#pairing-password').value = '';
}
$('#connection-mode').addEventListener('change', updateConnectionMode);
