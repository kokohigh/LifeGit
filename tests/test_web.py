import copy
import http.client
import json
import threading
import time

import pytest

from lifegit.web import LocalServer


class MemoryKeychain:
    available = True

    def __init__(self):
        self.metadata = {}
        self.secrets = {}
        self.recalls = 0

    def clients(self, path):
        return copy.deepcopy(self.metadata.get(str(path), {}))

    def save_clients(self, path, clients):
        self.metadata[str(path)] = copy.deepcopy(clients)

    def remember(self, path, passphrase):
        self.secrets[str(path)] = passphrase

    def recall(self, path):
        self.recalls += 1
        from lifegit import StoreError
        if str(path) not in self.secrets:
            raise StoreError("test key unavailable")
        return self.secrets[str(path)]

    def forget(self, path):
        self.metadata.pop(str(path), None)
        self.secrets.pop(str(path), None)


@pytest.fixture
def web(tmp_path):
    server = LocalServer(('127.0.0.1', 0), tmp_path / 'ui.db', keychain=MemoryKeychain())
    def run():
        try:
            server.serve_forever(poll_interval=0.01)
        finally:
            server.server_close()
    thread = threading.Thread(target=run)
    thread.start()
    server._test_thread = thread
    yield server
    server.shutdown()
    thread.join(timeout=10)


def request(server, path, body=None, *, token=True, headers=None, owner=True):
    connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
    actual = {'Content-Type':'application/json'}
    if owner and getattr(server, '_test_cookie', None):
        actual['Cookie'] = server._test_cookie
    if token:
        actual['X-LifeGit-Token'] = server.token
    actual.update(headers or {})
    connection.request('GET' if body is None else 'POST', path,
                       None if body is None else json.dumps(body), actual)
    response = connection.getresponse()
    raw = response.read()
    if response.getheader("Set-Cookie"):
        server._test_cookie = response.getheader("Set-Cookie").split(";", 1)[0]
    result = json.loads(raw) if response.getheader('Content-Type').startswith('application/json') else raw
    connection.close()
    return response.status, result


def unlock(server):
    assert request(server, '/api/unlock', {'passphrase':'fictional-web-key', 'create':True})[0] == 200


def test_web_complete_owner_flow(web):
    assert request(web, '/api/state')[1]['locked']
    assert request(web, '/')[0] == 200
    assert request(web, '/app.js')[0] == 200
    unlock(web)
    topic = request(web, '/api/topics', {'title':'虚构旅行计划'})[1]['topic_id']
    proposal = dict(topic_id=topic,kind='observation',content='虚构路线查询',valid_from='2026-04-07',
                    author='owner',request_id='web-one',source_type='self_report',source_quote='虚构原文')
    revision = request(web, '/api/proposals', proposal)[1]['revision_id']
    data = request(web, '/api/topic?id='+topic)[1]
    assert len(data['timeline']) == 1 and data['pending'] == []
    assert data['timeline'][0]['author'] == 'local-owner'
    assert request(web, '/api/proposals', proposal)[1]['revision_id'] == revision
    current = data['timeline'][0]
    proposal.update(record_id=current['record_id'],parent_id=revision,reason='纠正日期',valid_from='2026-04-06',request_id='correction-0')
    corrected = request(web, '/api/proposals', proposal)[1]['revision_id']
    assert request(web, '/api/proposals', proposal)[1]['revision_id'] == corrected
    proposal['request_id'] = 'stale-correction'
    assert request(web, '/api/proposals', proposal)[0] == 409
    data = request(web, '/api/topic?id='+topic)[1]
    assert data['pending'] == [] and data['timeline'][0]['valid_from'] == '2026-04-06'
    history = request(web, '/api/history?id='+current['record_id'])[1]['history']
    assert len(history) == 2 and all(row['status'] == 'approved' for row in history)
    proposal.update(parent_id=corrected,request_id='restore',valid_from='2026-04-07',reason='还原日期')
    assert request(web, '/api/proposals', proposal)[0] == 200
    assert request(web, '/api/topic?id='+topic)[1]['timeline'][0]['valid_from'] == '2026-04-07'
    assert request(web, '/api/lock', {})[0] == 200
    assert request(web, '/api/topic?id='+topic)[0] == 401
    assert request(web, '/api/unlock', {'passphrase':'wrong'})[0] == 400
    assert request(web, '/api/unlock', {'passphrase':'fictional-web-key'})[0] == 200


def test_local_origin_and_token_required(web):
    assert request(web, '/api/unlock', {'passphrase':'key','create':True}, token=False)[0] == 403
    assert request(web, '/api/state', headers={'Host':'attacker.invalid'})[0] == 403
    assert request(web, '/api/unlock', {}, headers={'Origin':'https://attacker.invalid'})[0] == 403
    assert request(web, '/api/topics', {'title':'locked'})[0] == 401
    assert not web.path.exists()


def test_auto_lock_and_invalid_input(web):
    unlock(web)
    before = web.last_used
    request(web, '/api/state')
    assert web.last_used == before  # UI polling does not prevent automatic lock.
    web.last_used = time.monotonic() - 901
    assert request(web, '/api/state')[1]['locked']
    assert request(web, '/api/unlock', {'passphrase':'fictional-web-key'})[0] == 200
    assert request(web, '/api/proposals', {})[0] == 400
    assert request(web, '/api/decisions', {'revision_id':'none','approve':'false'})[0] == 400


def grant(server, topics, **kwargs):
    status, data = request(server, '/api/grants', dict(label='guitar assistant', topic_ids=topics, **{'create':True,'revise':True,'dispute':True,**kwargs}))
    assert status == 200
    token = data['config']['mcpServers']['lifegit']['env']['LIFEGIT_TOKEN']
    return data, token


def bridge(server, token, tool, arguments=None):
    return request(server, '/bridge', {'tool':tool,'arguments':arguments or {}}, token=False,
                   headers={'Authorization':'Bearer '+token})


def test_assistant_scope_identity_history_and_revocation(web):
    unlock(web)
    topic = request(web, '/api/topics', {'title':'guitar'})[1]['topic_id']
    hidden = request(web, '/api/topics', {'title':'private'})[1]['topic_id']
    data, token = grant(web, [topic])
    assert 'LIFEGIT_TOKEN' not in json.dumps(request(web, '/api/grants')[1])
    assert bridge(web, token, 'list_topics')[1] == {'topics':[{'topic_id':topic, 'title':'guitar'}]}
    assert bridge(web, token, 'get_timeline', {'topic_id':hidden}) == bridge(web, token, 'get_timeline', {'topic_id':'unknown'})
    proposal = dict(topic_id=topic,kind='observation',content='80 BPM 爬格子',valid_from='2026-12-22',
        request_id='assistant-one',needs_confirmation=True,source_type='self_report',source_quote='今天练到 80 BPM')
    status, result = bridge(web, token, 'propose_change', proposal)
    assert status == 200 and result['proposal']['status'] == 'approved'
    first = result['proposal']
    assert first['author'].startswith('assistant:')
    assert 'request_payload' not in first
    assert bridge(web, token, 'propose_change', proposal)[1] == result
    assert bridge(web, token, 'propose_change', dict(proposal, author='owner'))[0] == 400
    assert bridge(web, token, 'approve', {'revision_id':first['revision_id']})[0] == 403
    assert request(web, '/api/decisions', {'revision_id':first['revision_id'],'approve':True},
                   token=False, headers={'Authorization':'Bearer '+token})[0] == 403
    assert len(bridge(web, token, 'get_timeline', {'topic_id':topic})[1]['records']) == 1
    current = bridge(web, token, 'get_timeline', {'topic_id':topic})[1]['records'][0]
    assert current['record_id'] == first['record_id']
    assert bridge(web, token, 'get_history', {'record_id':first['record_id']})[0] == 403
    proposal.update(record_id=first['record_id'],parent_id=first['revision_id'],content='70 BPM 爬格子',reason='记错速度',request_id='correction')
    corrected = bridge(web, token, 'propose_change', proposal)[1]['proposal']
    assert corrected['record_id'] == first['record_id'] and corrected['status'] == 'approved'
    assert bridge(web, token, 'get_timeline', {'topic_id':topic})[1]['records'][0]['content'] == '70 BPM 爬格子'
    assert bridge(web, token, 'get_proposal', {'revision_id':corrected['revision_id']})[1]['proposal']['status'] == 'approved'
    _, other = grant(web, [topic], history=True)
    assert len(bridge(web, other, 'get_history', {'record_id':first['record_id']})[1]['history']) == 2
    assert bridge(web, other, 'get_proposal', {'revision_id':first['revision_id']})[0] == 403
    request(web, '/api/revoke', {'grant_id':data['grant_id']})
    assert bridge(web, token, 'list_topics')[0] == 403
    assert bridge(web, other, 'list_topics')[0] == 200
    request(web, '/api/lock', {})
    assert bridge(web, other, 'list_topics')[0] == 403
    request(web, '/api/unlock', {'passphrase':'fictional-web-key'})
    assert bridge(web, other, 'list_topics')[0] == 403


def test_write_only_expiry_and_no_private_record_disclosure(web):
    unlock(web)
    topic = request(web, '/api/topics', {'title':'guitar'})[1]['topic_id']
    other_topic = request(web, '/api/topics', {'title':'secret'})[1]['topic_id']
    _, token = grant(web, [topic], read=False)
    assert bridge(web, token, 'get_timeline', {'topic_id':topic})[0] == 403
    assert bridge(web, token, 'get_history', {'record_id':'unknown'})[0] == 403
    _, history_token = grant(web, [topic], history=True)
    hidden = request(web, '/api/proposals', dict(topic_id=other_topic,kind='event',content='secret',
        valid_from='2026-04-01',author='owner',request_id='hidden',source_type='self_report',source_quote='secret'))[1]['revision_id']
    hidden_record = request(web, '/api/topic?id='+other_topic)[1]['timeline'][0]['record_id']
    assert bridge(web, history_token, 'get_history', {'record_id':hidden_record}) == bridge(web, history_token, 'get_history', {'record_id':'unknown'})
    web.bridge.grants[token]['deadline'] = time.monotonic()-1
    assert bridge(web, token, 'list_topics')[0] == 403
    assert bridge(web, 'invalid-token', 'list_topics')[0] == 403
    assert request(web, '/api/grants', {'label':'bad','topic_ids':[topic],'history':True,'read':False})[0] == 400


def test_real_stdio_mcp_session(web):
    import anyio
    import sys
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    unlock(web)
    topic = request(web, '/api/topics', {'title':'电吉他'})[1]['topic_id']
    _, token = grant(web, [topic])

    async def session_flow():
        params = StdioServerParameters(command=sys.executable,
            args=['-m','lifegit.mcp_server'],
            env={'LIFEGIT_URL':web.origin,'LIFEGIT_TOKEN':token})
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert {tool.name for tool in tools} == {
                    'list_topics','get_timeline','get_history','get_proposal','propose_change','flag_untrusted',
                    'search_memories','get_memory','summarize_memories'}
                proposal_tool = next(tool for tool in tools if tool.name == 'propose_change')
                assert 'author' not in proposal_tool.inputSchema['properties']
                topics = await session.call_tool('list_topics', {})
                assert not topics.isError
                assert json.loads(topics.content[0].text)['topics'][0]['title'] == '电吉他'
                result = await session.call_tool('propose_change', dict(topic_id=topic,kind='observation',
                    content='虚构练习到 80 BPM',valid_from='2026-12-22',request_id='stdio-test',
                    source_type='self_report',source_quote='今天练习到 80 BPM',source_ref='虚构对话'))
                assert not result.isError
                proposal = json.loads(result.content[0].text)['proposal']
                assert proposal['status'] == 'approved'
                searched = await session.call_tool('search_memories', {'query':'80 BPM'})
                assert json.loads(searched.content[0].text)['count'] == 1
                detail = await session.call_tool('get_memory', {'record_id':proposal['record_id']})
                assert json.loads(detail.content[0].text)['record']['revision_id'] == proposal['revision_id']
                summary = await session.call_tool('summarize_memories', {})
                assert '80 BPM' in json.loads(summary.content[0].text)['summary']
                timeline = await session.call_tool('get_timeline', {'topic_id':topic})
                assert len(json.loads(timeline.content[0].text)['records']) == 1
                result = await session.call_tool('get_timeline', {'topic_id':topic})
                current = json.loads(result.content[0].text)['records'][0]
                revised = await session.call_tool('propose_change', dict(topic_id=topic,kind='observation',
                    content='虚构练习到 70 BPM',valid_from='2026-12-22',request_id='stdio-correction',
                    source_type='self_report',source_quote='刚才记错了，是 70 BPM',reason='更正速度',
                    record_id=current['record_id'],parent_id=current['revision_id']))
                assert not revised.isError
                assert json.loads(revised.content[0].text)['proposal']['status'] == 'approved'
                live = json.loads(revised.content[0].text)['proposal']
                flagged = await session.call_tool('flag_untrusted', dict(record_id=live['record_id'],
                    revision_id=live['revision_id'],reason='用户提出异议：速度记错了'))
                assert not flagged.isError
                hidden = await session.call_tool('get_timeline', {'topic_id':topic})
                assert json.loads(hidden.content[0].text)['records'] == []
                state = request(web, '/api/topic?id='+topic)[1]['disputed'][0]
                assert request(web, '/api/trust', dict(record_id=live['record_id'],
                    revision_id=live['revision_id'],expected_head=live['revision_id'],
                    expected_objection=state['objection']['sequence']))[0] == 200
                visible = await session.call_tool('get_timeline', {'topic_id':topic})
                assert len(json.loads(visible.content[0].text)['records']) == 1
                denied = await session.call_tool('get_history', {'record_id':current['record_id']})
                assert denied.isError
                assert (await session.call_tool('approve', {})).isError
    anyio.run(session_flow)


def test_bridge_client_rejects_external_targets():
    from lifegit.mcp_server import BridgeClient
    for url in ['http://example.com','http://localhost:8765','http://127.0.0.1:8765/private',
                'http://user:pass@127.0.0.1:8765','http://127.0.0.1:8765?x=1']:
        with pytest.raises(ValueError):
            BridgeClient(url, 'token')


def test_assistant_cannot_gain_owner_access_by_fetching_homepage(web):
    unlock(web)
    request(web, '/api/topics', {'title':'private'})
    # The bootstrap token in HTML is only CSRF protection, not owner authentication.
    assert request(web, '/', owner=False)[0] == 200
    state = request(web, '/api/state', owner=False)[1]
    assert state['locked'] and state['topics'] == []
    assert request(web, '/api/grants', owner=False)[0] == 401
    assert request(web, '/api/decisions', {'approve':True,'revision_id':'any'}, owner=False)[0] == 401
    assert request(web, '/api/lock', {}, owner=False)[0] == 401
    assert not request(web, '/api/state')[1]['locked']


def test_assistant_all_sources_save_without_approval(web):
    unlock(web)
    topic = request(web, '/api/topics', {'title':'事实记录'})[1]['topic_id']
    _, token = grant(web, [topic])
    fact = dict(topic_id=topic,kind='observation',content='跑了五公里',valid_from='2026-12-22',
        request_id='fact',source_type='self_report',source_quote='今天跑了五公里')
    status, result = bridge(web, token, 'propose_change', fact)
    assert status == 200 and result['proposal']['status'] == 'approved'
    assert bridge(web, token, 'propose_change', fact)[1] == result
    first = result['proposal']
    correction = dict(fact, record_id=first['record_id'],parent_id=first['revision_id'],
        request_id='correct',content='跑了四公里',source_quote='说错了，是四公里',reason='用户纠正')
    assert bridge(web, token, 'propose_change', correction)[1]['proposal']['status'] == 'approved'
    assert bridge(web, token, 'propose_change', dict(correction,request_id='stale'))[0] == 409
    for source in ['inference', 'document']:
        memory = dict(fact, source_type=source,request_id=source)
        assert bridge(web, token, 'propose_change', memory)[1]['proposal']['status'] == 'approved'
    legacy_flag = dict(fact,needs_confirmation=True,request_id='legacy-flag')
    assert bridge(web, token, 'propose_change', legacy_flag)[1]['proposal']['status'] == 'approved'
    assert bridge(web, token, 'propose_change', dict(legacy_flag,needs_confirmation=False))[0] == 200
    assert bridge(web, token, 'propose_change', dict(fact,needs_confirmation='false'))[0] == 400
    data = request(web, '/api/topic?id='+topic)[1]
    assert len(data['timeline']) == 4 and data['pending'] == [] and data['disputed'] == []


def test_objection_requires_owner_review_and_blocks_assistant_bypass(web):
    unlock(web)
    topic = request(web, '/api/topics', {'title':'异议'})[1]['topic_id']
    other = request(web, '/api/topics', {'title':'其他'})[1]['topic_id']
    _, token = grant(web, [topic], history=True)
    fact = dict(topic_id=topic,kind='observation',content='推断内容',valid_from='2026-12-22',
        request_id='first',source_type='inference',source_quote='原始描述')
    first = bridge(web, token, 'propose_change', fact)[1]['proposal']
    dispute = dict(record_id=first['record_id'],revision_id=first['revision_id'],reason='我没这么说')
    assert request(web, '/api/disputes', dispute, owner=False)[0] == 401
    assert request(web, '/api/disputes', dispute)[0] == 200
    assert request(web, '/api/disputes', dispute)[0] == 200
    assert bridge(web, token, 'get_timeline', {'topic_id':topic})[1]['records'] == []
    assert bridge(web, token, 'get_history', {'record_id':first['record_id']})[1]['history'][0]['trust_status'] == 'untrusted'
    correction = dict(fact,record_id=first['record_id'],parent_id=first['revision_id'],reason='纠正',request_id='fix',content='修订内容')
    fixed = bridge(web, token, 'propose_change', correction)[1]['proposal']
    assert fixed['status'] == 'pending' and fixed['trust_status'] == 'untrusted'
    assert bridge(web, token, 'propose_change', correction)[1]['proposal'] == fixed
    data = request(web, '/api/topic?id='+topic)[1]
    assert len(data['disputed']) == 1 and len(data['disputed'][0]['candidates']) == 1
    review = dict(record_id=first['record_id'],revision_id=fixed['revision_id'],expected_head=first['revision_id'],expected_objection=data['disputed'][0]['objection']['sequence'])
    assert request(web, '/api/trust', review, owner=False)[0] == 401
    assert bridge(web, token, 'review_trust', review)[0] == 403
    assert request(web, '/api/trust', dict(review,expected_head='stale'))[0] == 409
    assert request(web, '/api/trust', review)[0] == 200
    assert request(web, '/api/trust', review)[0] == 409
    assert request(web, '/api/topic?id='+topic)[1]['disputed'] == []
    assert bridge(web, token, 'get_timeline', {'topic_id':topic})[1]['records'][0]['content'] == '修订内容'
    assert len(request(web, '/api/history?id='+first['record_id'])[1]['trust_history']) == 2
    _, limited = grant(web, [other])
    assert bridge(web, limited, 'flag_untrusted', dict(dispute,revision_id=fixed['revision_id']))[0] == 403
    assert bridge(web, token, 'flag_untrusted', dict(dispute,revision_id=fixed['revision_id']))[0] == 200
    assert bridge(web, token, 'flag_untrusted', dict(dispute,revision_id=fixed['revision_id']))[0] == 200
    assert request(web, '/api/topic?id='+topic)[1]['timeline'] == []
    # Even the owner's edit stays pending until a separate explicit review.
    owner_fix = dict(correction,request_id='owner-fix',parent_id=fixed['revision_id'],author='owner')
    own = request(web, '/api/proposals', owner_fix)[1]
    assert own['trust_status'] == 'untrusted'
    assert request(web, '/api/topic?id='+topic)[1]['timeline'] == []
    newer_objection = request(web, '/api/topic?id='+topic)[1]['disputed'][0]['objection']['sequence']
    assert request(web, '/api/trust', dict(review,revision_id=fixed['revision_id'],expected_head=fixed['revision_id']))[0] == 409
    assert request(web, '/api/trust', dict(review,revision_id=fixed['revision_id'],expected_head=fixed['revision_id'],expected_objection=newer_objection))[0] == 200
    assert request(web, '/api/topic?id='+topic)[1]['pending'] == []


@pytest.mark.parametrize('capability', ['read','read_history','create','revise','dispute'])
def test_operation_permissions_are_independent(web, capability):
    unlock(web)
    topic = request(web, '/api/topics', {'title':'权限矩阵'})[1]['topic_id']
    memory = dict(topic_id=topic,kind='observation',content='权限测试',valid_from='2026-01-01',
        author='owner',request_id='owner',source_type='self_report',source_quote='虚构原话')
    first_id = request(web, '/api/proposals', memory)[1]['revision_id']
    first = request(web, '/api/topic?id='+topic)[1]['timeline'][0]
    powers = dict(read=False,read_history=False,create=False,revise=False,dispute=False)
    powers[capability] = True
    if capability == 'read_history':
        powers['read'] = True
    _, token = grant(web, [topic], **powers)
    assert bridge(web, token, 'get_timeline', {'topic_id':topic})[0] == (200 if powers['read'] else 403)
    assert bridge(web, token, 'get_timeline', {'topic_id':topic,'as_of':'2027-01-01T00:00:00Z'})[0] == (200 if powers['read_history'] else 403)
    assert bridge(web, token, 'get_history', {'record_id':first['record_id']})[0] == (200 if powers['read_history'] else 403)
    payload = {key:value for key,value in memory.items() if key != 'author'}
    payload['request_id'] = 'assistant-new'
    assert bridge(web, token, 'propose_change', payload)[0] == (200 if powers['create'] else 403)
    payload.update(record_id=first['record_id'],parent_id=first_id,request_id='assistant-revise',reason='修改')
    result = bridge(web, token, 'propose_change', payload)
    assert result[0] == (200 if powers['revise'] else 403)
    head = result[1]['proposal']['revision_id'] if powers['revise'] else first_id
    assert bridge(web, token, 'flag_untrusted', dict(record_id=first['record_id'],revision_id=head,reason='用户异议'))[0] == (200 if powers['dispute'] else 403)
    for tool in ['approve','review_trust','export','delete']:
        assert bridge(web, token, tool)[0] == 403


def test_omitted_write_permissions_deny_and_history_alias_is_validated(web):
    unlock(web)
    topic = request(web, '/api/topics', {'title':'只读默认'})[1]['topic_id']
    status, data = request(web, '/api/grants', dict(label='只读',topic_ids=[topic],history=True))
    assert status == 200 and data['read_history']
    assert not any(data[key] for key in ['create','revise','dispute'])
    token = data['config']['mcpServers']['lifegit']['env']['LIFEGIT_TOKEN']
    assert bridge(web, token, 'propose_change', dict(topic_id=topic))[0] == 403
    for invalid in [dict(history=True,read_history=False),dict(read=False,read_history=True),
                    dict(create=1),dict(revise='true'),dict(dispute=None),dict(history=1)]:
        assert request(web, '/api/grants', dict(label='invalid',topic_ids=[topic],**invalid))[0] == 400


def test_history_snapshot_requires_current_authorization(web):
    unlock(web)
    topic = request(web, '/api/topics', {'title':'历史范围'})[1]['topic_id']
    _, token = grant(web, [topic], read_history=True,create=False,revise=False,dispute=False)
    query = dict(topic_id=topic,as_of='2026-01-01T00:00:00Z')
    assert bridge(web, token, 'get_timeline', query)[0] == 200
    web.bridge.grants[token]['deadline'] = time.monotonic()-1
    assert bridge(web, token, 'get_timeline', query)[0] == 403
