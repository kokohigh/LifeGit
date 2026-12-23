"""HTTP and pairing boundary tests use fictional data and isolated vaults."""
import json
from urllib.parse import urlencode

import pytest

from lifegit import spaces
from lifegit.store import Store
from test_web import web, request, unlock, bridge
from test_pairing import activate, pair_call
from test_accounts import saas, recovery_config, Browser


def topic(server, title, space='general'):
    status, result = request(server,'/api/topics',dict(title=title,space_id=space))
    assert status == 200
    return result['topic_id']


def memory(server, tid, text):
    payload = dict(topic_id=tid,kind='observation',content=text,valid_from='2026-12-23',
                   source_type='self_report',source_quote=text,request_id=text)
    revision = request(server,'/api/proposals',payload)[1]['revision_id']
    return next(r for r in request(server,'/api/topic?id='+tid)[1]['timeline'] if r['revision_id'] == revision)


def agent(server, tid, label='work', **powers):
    status,result=request(server,'/api/pairings',dict(label=label,topic_ids=[tid],
        passphrase='fictional-web-key',**powers))
    assert status == 200
    return result['client_id'],result['config']['mcpServers']['lifegit']['env']['LIFEGIT_CLIENT_TOKEN']


def rule(server, cid, kind, target, mode):
    status,_=request(server,'/api/permissions',dict(client_id=cid,kind=kind,target=target,mode=mode))
    assert status == 200


def test_owner_timeline_visibility_matches_read_rules_and_live_sessions(web):
    """The UI must never describe a denied or expired Agent as a reader."""
    import time
    unlock(web)
    tid = topic(web, '虚构旅行')
    row = memory(web, tid, '虚构海边散步')
    cid, token = agent(web, tid, '旅行助手')
    def visibility():
        return request(web, '/api/topic?id=' + tid)[1]['timeline'][0]['visibility']
    assert visibility() == {'paired': ['旅行助手'], 'sessions': []}
    lease = activate(web, token)
    assert visibility() == {'paired': ['旅行助手'], 'sessions': ['旅行助手']}
    assert bridge(web, lease, 'get_memory', {'record_id': row['record_id']})[0] == 200
    # This metadata is strictly an owner view and is never sent to an Agent.
    assert 'visibility' not in bridge(web, lease, 'get_memory', {'record_id': row['record_id']})[1]['record']
    rule(web, cid, 'record', row['record_id'], 'hidden')
    assert visibility() == {'paired': [], 'sessions': []}
    assert bridge(web, lease, 'get_memory', {'record_id': row['record_id']})[0] == 403
    temporary = request(web, '/api/grants', {'label': '临时回顾', 'topic_ids': [tid], 'read': True})[1]
    assert visibility() == {'paired': [], 'sessions': ['临时回顾']}
    grant_id = temporary['grant_id']
    grant = next(g for g in web.bridge.grants.values() if g['grant_id'] == grant_id)
    grant['deadline'] = time.monotonic() - 1
    assert visibility() == {'paired': [], 'sessions': []}
    private = topic(web, '虚构私密', 'owner')
    assert memory(web, private, '仅本人虚构内容')['visibility'] == {'paired': [], 'sessions': []}
    assert request(web, '/api/topic?id=' + tid, owner=False)[0] == 401


def test_work_personal_agents_default_deny_single_share_and_immediate_revoke(web):
    unlock(web)
    work=topic(web,'Secret project','work')
    personal=topic(web,'Secret personal topic','personal')
    a=memory(web,work,'work-only secret')
    b=memory(web,personal,'share exactly this')
    c=memory(web,personal,'hidden sibling secret')
    work_id,work_token=agent(web,work,'work')
    _,personal_token=agent(web,personal,'personal')
    lease=activate(web,work_token)
    assert bridge(web,lease,'get_memory',dict(record_id=b['record_id']))[0] == 403
    assert bridge(web,lease,'search_memories',dict(query='hidden'))[1] == {'records':[],'count':0}
    assert bridge(web,activate(web,personal_token),'get_memory',dict(record_id=a['record_id']))[0] == 403
    rule(web,work_id,'record',b['record_id'],'read')
    assert bridge(web,lease,'search_memories')[0] == 403  # old lease invalidated
    lease=activate(web,work_token)
    result=bridge(web,lease,'search_memories')[1]
    assert {r['record_id'] for r in result['records']} == {a['record_id'],b['record_id']}
    assert result['count'] == 2
    assert 'hidden sibling' not in json.dumps(result)
    assert bridge(web,lease,'list_topics')[1]['topics'] == [{'topic_id':work,'title':'Secret project'}]
    assert 'Secret personal topic' not in json.dumps(pair_call(web,work_token,'access_info')[1])
    assert bridge(web,lease,'get_timeline',dict(topic_id=personal))[1]['records'][0]['record_id'] == b['record_id']
    assert len(bridge(web,lease,'get_timeline',dict(topic_id=personal))[1]['records']) == 1
    assert bridge(web,lease,'get_history',dict(record_id=b['record_id']))[0] == 403
    assert bridge(web,lease,'get_memory',dict(record_id=c['record_id']))[0] == 403
    summary=bridge(web,lease,'summarize_memories')[1]
    assert summary['count'] == 2 and 'hidden sibling' not in summary['summary']
    rule(web,work_id,'record',b['record_id'],'hidden')
    assert bridge(web,lease,'get_memory',dict(record_id=b['record_id']))[0] == 403
    lease=activate(web,work_token)
    assert bridge(web,lease,'search_memories',dict(query='share exactly'))[1]['count'] == 0


def test_parent_deny_readonly_and_owner_only_cannot_be_bypassed(web):
    unlock(web)
    work=topic(web,'work','work')
    owner=topic(web,'owner secrets','owner')
    row=memory(web,work,'fictional memory')
    cid,token=agent(web,work)
    rule(web,cid,'space','work','hidden')
    rule(web,cid,'record',row['record_id'],'write')
    assert pair_call(web,token,'access_info')[1]['topic_ids'] == []
    assert pair_call(web,token,'begin_access')[0] == 403
    rule(web,cid,'space','work','read')
    lease=activate(web,token)
    assert bridge(web,lease,'get_memory',dict(record_id=row['record_id']))[0] == 200
    assert bridge(web,lease,'propose_change',dict(topic_id=work,record_id=row['record_id']))[0] == 403
    rule(web,cid,'space','work','write')
    lease=activate(web,token)
    assert bridge(web,lease,'get_history',dict(record_id=row['record_id']))[0] == 403
    assert bridge(web,lease,'approve',dict(revision_id=row['revision_id']))[0] == 403
    for kind,target in [('space','owner'),('topic',owner)]:
        assert request(web,'/api/permissions',dict(client_id=cid,kind=kind,target=target,mode='write'))[0] == 400
    assert request(web,'/api/pairings',dict(label='bad',topic_ids=[owner],passphrase='fictional-web-key'))[0] == 400


def test_move_invalidates_clients_and_prevents_cross_space_agent_writes(web):
    unlock(web)
    work=topic(web,'work','work')
    personal=topic(web,'personal','personal')
    row=memory(web,work,'moving memory')
    cid,token=agent(web,work,create=True,revise=True)
    other,other_token=agent(web,personal)
    lease=activate(web,token)
    payload=dict(topic_id=personal,record_id=row['record_id'],parent_id=row['revision_id'],kind='observation',
        content='attempt move',valid_from='2026-12-23',source_type='self_report',source_quote='attempt',reason='move',request_id='move')
    assert bridge(web,lease,'propose_change',payload)[0] == 403
    assert request(web,'/api/topic?id='+work)[1]['timeline'][0]['record_id'] == row['record_id']
    assert request(web,'/api/move',dict(kind='record',target=row['record_id'],destination=personal))[0] == 200
    assert bridge(web,lease,'get_memory',dict(record_id=row['record_id']))[0] == 403
    assert bridge(web,activate(web,other_token),'search_memories')[1]['records'] == []
    rule(web,other,'record',row['record_id'],'read')
    assert bridge(web,activate(web,other_token),'get_memory',dict(record_id=row['record_id']))[0] == 200
    assert request(web,'/api/move',dict(kind='topic',target=personal,destination='owner'))[0] == 200
    assert pair_call(web,other_token,'access_info')[1]['topic_ids'] == []


def test_legacy_scope_does_not_expand_on_policy_updates_and_reopen(web):
    unlock(web)
    original=topic(web,'original')
    hidden=topic(web,'hidden','personal')
    row=memory(web,hidden,'single read')
    cid,token=agent(web,original,create=False,revise=False,dispute=False,history=True)
    before=pair_call(web,token,'access_info')[1]
    rule(web,cid,'record',row['record_id'],'read')
    after=pair_call(web,token,'access_info')[1]
    for key in ('read','read_history','create','revise','dispute'):
        assert before[key] == after[key]
    assert request(web,'/api/permissions?'+urlencode(dict(client_id=cid,kind='topic',target=original)))[1]['effective']['read_history'][0]
    assert not request(web,'/api/permissions?'+urlencode(dict(client_id=cid,kind='record',target=row['record_id'])))[1]['effective']['read_history'][0]
    request(web,'/api/lock',{})
    web.bridge._clients=None
    lease=activate(web,token)
    assert bridge(web,lease,'get_memory',dict(record_id=row['record_id']))[0] == 200
    assert bridge(web,lease,'get_history',dict(record_id=row['record_id']))[0] == 403
    assert request(web,'/api/unlock',dict(passphrase='fictional-web-key'))[0] == 200
    rule(web,cid,'record',row['record_id'],'inherit')
    assert hidden not in pair_call(web,token,'access_info')[1]['topic_ids']


def test_spaces_owner_session_and_validation(web):
    unlock(web)
    assert len(request(web,'/api/spaces')[1]['spaces']) == 4
    sid=request(web,'/api/spaces',dict(title='Custom'))[1]['space_id']
    tid=topic(web,'new',sid)
    row=memory(web,tid,'private by default')
    cid,token=agent(web,tid)
    lease=activate(web,token)
    assert request(web,'/api/spaces',dict(title='Renamed',space_id=sid,archived=True))[0] == 200
    assert bridge(web,lease,'list_topics')[0] == 403
    assert request(web,'/api/spaces',dict(title='Restored',space_id=sid,archived=False))[0] == 200
    assert bridge(web,activate(web,token),'get_memory',dict(record_id=row['record_id']))[0] == 200
    assert request(web,'/api/permissions?'+urlencode(dict(client_id=cid,kind='record',target=row['record_id'])))[1]['effective']['read'][0]
    assert request(web,'/api/permissions',dict(client_id='other-account',kind='topic',target=tid,mode='write'))[0] == 400
    assert request(web,'/api/spaces',dict(title='',space_id=sid))[0] == 400
    assert request(web,'/api/spaces',dict(title='Bad',space_id='missing'))[0] == 400
    assert request(web,'/api/move',dict(kind='record',target=row['record_id'],destination='missing'))[0] == 400
    assert request(web,'/api/topic?id='+tid)[1]['timeline'][0]['record_id'] == row['record_id']
    assert request(web,'/api/permissions',dict(client_id=cid,kind='topic',target=tid,mode='write'),owner=False)[0] == 401


def test_write_conflict_dispute_history_and_narrowed_lease(web):
    unlock(web)
    tid=topic(web,'work','work')
    row=memory(web,tid,'original memory')
    cid,token=agent(web,tid)
    rule(web,cid,'space','work','write')
    lease=activate(web,token)
    payload=dict(topic_id=tid,record_id=row['record_id'],parent_id=row['revision_id'],kind='observation',
        content='corrected memory',valid_from='2026-12-23',source_type='self_report',source_quote='corrected',reason='correction',request_id='correction')
    status,result=bridge(web,lease,'propose_change',payload)
    assert status == 200
    assert bridge(web,lease,'propose_change',payload)[1] == result
    assert bridge(web,lease,'propose_change',{**payload,'request_id':'conflicting-write'})[0] == 409
    assert bridge(web,lease,'get_history',dict(record_id=row['record_id']))[0] == 403
    assert bridge(web,lease,'get_timeline',dict(topic_id=tid,as_of='2026-12-23T00:00:00Z'))[0] == 403
    assert bridge(web,lease,'flag_untrusted',dict(record_id=row['record_id'],revision_id=result['proposal']['revision_id'],reason='user objection'))[0] == 200
    assert bridge(web,lease,'search_memories')[1]['count'] == 0
    for tool in ('review_trust','decide','set_rule','move'):
        assert bridge(web,lease,tool,{})[0] == 403
    challenge=pair_call(web,token,'begin_access',dict(topic_ids=[tid],read=False,create=False,revise=False,dispute=False))[1]['challenge']
    narrow=pair_call(web,token,'complete_access',dict(challenge=challenge))[1]['access_token']
    assert bridge(web,narrow,'search_memories')[1]['count'] == 0


def test_cross_account_space_and_rule_ids_never_select_another_vault(saas):
    first,second=Browser(saas),Browser(saas)
    first.register('spaces-a@example.invalid');first.unlock()
    second.register('spaces-b@example.invalid');second.unlock()
    sid=first.request('/api/spaces',dict(title='First private custom'))[1]['space_id']
    tid=first.request('/api/topics',dict(title='First secret topic',space_id=sid))[1]['topic_id']
    cid=first.request('/api/pairings',dict(label='First agent',topic_ids=[tid],passphrase='separate vault key'))[1]['client_id']
    assert second.request('/api/permissions',dict(client_id=cid,kind='space',target=sid,mode='write'))[0] == 400
    assert second.request('/api/spaces',dict(space_id=sid,title='Take over'))[0] == 400
    assert second.request('/api/move',dict(kind='topic',target=tid,destination='work'))[0] == 400
    assert 'First secret' not in json.dumps(second.request('/api/spaces')[1])


def test_policy_schema_reopens_without_expansion_and_old_binary_fails_closed(tmp_path):
    path=tmp_path/'spaces.db'
    client=dict(client_id='work-agent',topic_ids=[],read=True)
    with Store(path,'fictional',create=True) as store:
        tid=store.create_topic('Persisted',policy_id='owner')
        spaces.set_rule(store,client_id=client['client_id'],kind='space',target='general',mode='read')
        assert spaces.effective(store,client,tid,'read')[0]
        spaces.set_rule(store,client_id=client['client_id'],kind='topic',target=tid,mode='hidden')
    with Store(path,'fictional') as store:
        assert store.db.execute('PRAGMA user_version').fetchone()[0] == 3
        assert not spaces.effective(store,client,tid,'read')[0]
        assert not spaces.effective(store,client,tid,'revise')[0]
        spaces.set_rule(store,client_id=client['client_id'],kind='topic',target=tid,mode='write')
        assert not spaces.effective(store,client,tid,'revise')[0]  # parent read ceiling


def test_record_read_rule_cannot_leak_history_through_snapshot_or_old_proposal(web):
    unlock(web)
    tid=topic(web,'history topic')
    cid,token=agent(web,tid,history=True,create=True,revise=True)
    lease=activate(web,token)
    payload=dict(topic_id=tid,kind='observation',content='old authored content',valid_from='2026-12-23',
        source_type='self_report',source_quote='old quote',request_id='first')
    old=bridge(web,lease,'propose_change',payload)[1]['proposal']
    new=bridge(web,lease,'propose_change',{**payload,'record_id':old['record_id'],'parent_id':old['revision_id'],
        'content':'new content','reason':'correction','request_id':'second'})[1]['proposal']
    rule(web,cid,'record',old['record_id'],'read')
    lease=activate(web,token)
    assert bridge(web,lease,'get_proposal',dict(revision_id=old['revision_id']))[0] == 403
    assert bridge(web,lease,'get_proposal',dict(revision_id=new['revision_id']))[0] == 200
    assert bridge(web,lease,'get_timeline',dict(topic_id=tid,as_of=new['approved_at']))[1]['records'] == []


def test_new_topics_inherit_space_grant_without_granting_siblings_to_record_share(web):
    unlock(web)
    tid=topic(web,'initial','work')
    cid,token=agent(web,tid)
    rule(web,cid,'space','work','read')
    second=topic(web,'future topic','work')
    assert second in pair_call(web,token,'access_info')[1]['topic_ids']
    private=topic(web,'no read','personal')
    row=memory(web,private,'shared row')
    rule(web,cid,'record',row['record_id'],'write')
    lease=activate(web,token)
    assert bridge(web,lease,'propose_change',dict(topic_id=private))[0] == 403
    assert not request(web,'/api/permissions?'+urlencode(dict(client_id=cid,kind='record',target=row['record_id'])))[1]['effective']['create'][0]


def test_identity_only_pairing_shares_exactly_one_without_bootstrap_topic_access(web):
    unlock(web)
    status,result=request(web,'/api/pairings',dict(label='single-share agent',topic_ids=[],passphrase='fictional-web-key'))
    assert status==200
    cid=result['client_id']
    token=result['config']['mcpServers']['lifegit']['env']['LIFEGIT_CLIENT_TOKEN']
    assert pair_call(web,token,'access_info')[1]['topic_ids']==[]
    assert pair_call(web,token,'begin_access')[0]==403
    tid=topic(web,'hidden parent','personal')
    one=memory(web,tid,'exactly one')
    memory(web,tid,'never shared sibling')
    rule(web,cid,'record',one['record_id'],'read')
    lease=activate(web,token)
    assert bridge(web,lease,'list_topics')[1]['topics']==[]
    shared=bridge(web,lease,'list_topics')[1]['shared_records']
    assert len(shared)==1 and shared[0]['record_id']==one['record_id']
    assert 'hidden parent' not in json.dumps(shared) and 'never shared sibling' not in json.dumps(shared)
    result=bridge(web,lease,'search_memories')[1]
    assert result['count']==1 and result['records'][0]['record_id']==one['record_id']
    assert bridge(web,lease,'propose_change',dict(topic_id=tid))[0]==403
    assert bridge(web,lease,'get_history',dict(record_id=one['record_id']))[0]==403
