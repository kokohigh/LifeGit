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
    topic = request(web, '/api/topics', {'title':'虚构恢复期'})[1]['topic_id']
    proposal = dict(topic_id=topic,kind='observation',content='虚构疼痛',valid_from='2026-04-07',
                    author='owner',request_id='web-one',source_type='self_report',source_quote='虚构原文')
    revision = request(web, '/api/proposals', proposal)[1]['revision_id']
    data = request(web, '/api/topic?id='+topic)[1]
    assert data['timeline'] == [] and len(data['pending']) == 1
    assert not data['pending'][0]['stale']
    assert request(web, '/api/decisions', {'revision_id':revision,'approve':True})[0] == 200
    current = request(web, '/api/topic?id='+topic)[1]['timeline'][0]
    proposal.update(record_id=current['record_id'],parent_id=revision,reason='纠正日期',valid_from='2026-04-06')
    revisions = []
    for n in range(2):
        proposal['request_id'] = f'correction-{n}'
        revisions.append(request(web, '/api/proposals', proposal)[1]['revision_id'])
    assert request(web, '/api/decisions', {'revision_id':revisions[0],'approve':True})[0] == 200
    assert request(web, '/api/topic?id='+topic)[1]['pending'][0]['stale']
    assert request(web, '/api/decisions', {'revision_id':revisions[1],'approve':True})[0] == 409
    history = request(web, '/api/history?id='+current['record_id'])[1]['history']
    assert len(history) == 3 and history[0]['kind'] == 'observation'
    assert request(web, '/api/decisions', {'revision_id':revisions[1],'approve':False})[0] == 200
    reviewed = request(web, '/api/topic?id='+topic)[1]['reviewed']
    assert reviewed[0]['action'] == 'rejected'
    assert reviewed[0]['record_id'] == current['record_id']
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
    status, data = request(server, '/api/grants', dict(label='guitar assistant', topic_ids=topics, **kwargs))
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
        request_id='assistant-one',source_type='self_report',source_quote='今天练到 80 BPM')
    status, result = bridge(web, token, 'propose_change', proposal)
    assert status == 200 and result['proposal']['status'] == 'pending'
    first = result['proposal']
    assert first['author'].startswith('assistant:')
    assert 'request_payload' not in first
    assert bridge(web, token, 'propose_change', proposal)[1] == result
    assert bridge(web, token, 'propose_change', dict(proposal, author='owner'))[0] == 400
    assert bridge(web, token, 'approve', {'revision_id':first['revision_id']})[0] == 403
    assert request(web, '/api/decisions', {'revision_id':first['revision_id'],'approve':True},
                   token=False, headers={'Authorization':'Bearer '+token})[0] == 403
    assert bridge(web, token, 'get_timeline', {'topic_id':topic})[1]['records'] == []
    request(web, '/api/decisions', {'revision_id':first['revision_id'],'approve':True})
    current = bridge(web, token, 'get_timeline', {'topic_id':topic})[1]['records'][0]
    assert current['record_id'] == first['record_id']
    assert bridge(web, token, 'get_history', {'record_id':first['record_id']})[0] == 403
    proposal.update(record_id=first['record_id'],parent_id=first['revision_id'],content='70 BPM 爬格子',reason='记错速度',request_id='correction')
    corrected = bridge(web, token, 'propose_change', proposal)[1]['proposal']
    assert corrected['record_id'] == first['record_id'] and corrected['status'] == 'pending'
    assert bridge(web, token, 'get_timeline', {'topic_id':topic})[1]['records'][0]['content'] == '80 BPM 爬格子'
    request(web, '/api/decisions', {'revision_id':corrected['revision_id'],'approve':True})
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
    hidden_record = request(web, '/api/topic?id='+other_topic)[1]['pending'][0]['record_id']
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
                    'list_topics','get_timeline','get_history','get_proposal','propose_change'}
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
                assert proposal['status'] == 'pending'
                timeline = await session.call_tool('get_timeline', {'topic_id':topic})
                assert json.loads(timeline.content[0].text)['records'] == []
                # The owner, not the assistant tool, performs approval.
                assert request(web, '/api/decisions', {'revision_id':proposal['revision_id'],'approve':True})[0] == 200
                result = await session.call_tool('get_timeline', {'topic_id':topic})
                current = json.loads(result.content[0].text)['records'][0]
                revised = await session.call_tool('propose_change', dict(topic_id=topic,kind='observation',
                    content='虚构练习到 70 BPM',valid_from='2026-12-22',request_id='stdio-correction',
                    source_type='self_report',source_quote='刚才记错了，是 70 BPM',reason='更正速度',
                    record_id=current['record_id'],parent_id=current['revision_id']))
                assert not revised.isError
                assert json.loads(revised.content[0].text)['proposal']['status'] == 'pending'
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
