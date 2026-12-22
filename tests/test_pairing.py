import hashlib
import json
import sys
import threading
import time

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from lifegit.mcp_server import BridgeClient
from lifegit.web import LocalServer
from test_web import web, request, unlock, bridge


def pair(server, **options):
    unlock(server)
    topic = request(server, '/api/topics', {'title':'电吉他'})[1]['topic_id']
    status, result = request(server, '/api/pairings', dict(label='guitar client', topic_ids=[topic],
        passphrase='fictional-web-key', **{'create':True,'revise':True,'dispute':True,**options}))
    assert status == 200
    config = result['config']['mcpServers']['lifegit']
    return topic, result['client_id'], config


def pair_call(server, token, tool, arguments=None):
    return request(server, '/bridge', {'tool':tool, 'arguments':arguments or {}},
        token=False, owner=False, headers={'Authorization':'Bearer '+token,'X-LifeGit-Pairing':'1'})


def activate(server, token):
    challenge = pair_call(server, token, 'begin_access')[1]['challenge']
    status, result = pair_call(server, token, 'complete_access', {'challenge':challenge})
    assert status == 200
    return result['access_token']


def test_identity_survives_restart_and_cannot_read_without_lease(web):
    topic, client_id, config = pair(web)
    token = config['env']['LIFEGIT_CLIENT_TOKEN']
    assert 'passphrase' not in json.dumps(config)
    metadata = json.dumps(web.keychain.metadata)
    assert token not in metadata and hashlib.sha256(token.encode()).hexdigest() in metadata
    assert bridge(web, token, 'list_topics')[0] == 403
    request(web, '/api/lock', {})
    assert pair_call(web, token, 'list_topics')[0] == 403
    assert web.keychain.recalls == 0 and web.store is None
    old_lease = activate(web, token)
    assert bridge(web, old_lease, 'list_topics')[1]['topics'][0]['topic_id'] == topic
    assert web.keychain.recalls == 1
    backend = web.keychain
    web.shutdown()
    web._test_thread.join(timeout=10)
    restarted = LocalServer(('127.0.0.1', web.server_port), web.path, keychain=backend)
    def run():
        try:
            restarted.serve_forever(poll_interval=0.01)
        finally:
            restarted.server_close()
    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert bridge(restarted, old_lease, 'list_topics')[0] == 403
        assert pair_call(restarted, token, 'access_info')[1]['topic_ids'] == [topic]
        assert restarted.store is None
        lease = activate(restarted, token)
        assert bridge(restarted, lease, 'list_topics')[0] == 200
        # Stable author identity means retrying after a new session stays idempotent.
        payload = dict(topic_id=topic,kind='observation',content='虚构练习',valid_from='2026-12-22',
            source_type='self_report',source_quote='虚构原话',request_id='stable-client-request')
        first = bridge(restarted, lease, 'propose_change', payload)[1]['proposal']
        another = activate(restarted, token)
        repeated = bridge(restarted, another, 'propose_change', payload)[1]['proposal']
        assert first['revision_id'] == repeated['revision_id']
        assert client_id in repeated['author']
    finally:
        restarted.shutdown()
        thread.join(timeout=10)


def test_challenges_scope_expiry_and_revocation(web):
    topic, client_id, config = pair(web, read=True, history=False, minutes=15)
    token = config['env']['LIFEGIT_CLIENT_TOKEN']
    for arguments in ({'topic_ids':['unknown']}, {'history':True}, {'minutes':60}, {'approved':True}):
        assert pair_call(web, token, 'begin_access', arguments)[0] in (400,403)
    challenge = pair_call(web, token, 'begin_access', {'read':False})[1]['challenge']
    assert pair_call(web, token, 'complete_access', {'challenge':challenge,'approved':True})[0] == 400
    lease = pair_call(web, token, 'complete_access', {'challenge':challenge})[1]['access_token']
    assert pair_call(web, token, 'complete_access', {'challenge':challenge})[0] == 403
    assert bridge(web, lease, 'get_timeline', {'topic_id':topic})[0] == 403
    web.bridge.grants[lease]['deadline'] = time.monotonic()-1
    assert bridge(web, lease, 'list_topics')[0] == 403
    assert pair_call(web, token, 'access_info')[0] == 200
    challenge = pair_call(web, token, 'begin_access')[1]['challenge']
    web.bridge.challenges[challenge]['deadline'] = time.monotonic()-1
    assert pair_call(web, token, 'complete_access', {'challenge':challenge})[0] == 403
    active = activate(web, token)
    assert request(web, '/api/unpair', {'client_id':client_id})[0] == 200
    assert pair_call(web, token, 'access_info')[0] == 403
    assert bridge(web, active, 'list_topics')[0] == 403
    assert not web.keychain.secrets


@pytest.mark.parametrize('action,allow', [('accept',True),('accept',False),('decline',None),('cancel',None)])
def test_real_client_confirmation_controls_access(web, action, allow):
    topic, _, config = pair(web)
    request(web, '/api/lock', {})
    prompts = []

    async def callback(context, params):
        assert '电吉他' in params.message and '读取获批记录' in params.message
        assert 'password' not in json.dumps(params.requestedSchema).lower()
        prompts.append(params.message)
        return types.ElicitResult(action=action, content={'allow':allow} if action == 'accept' else None)

    async def run():
        async with stdio_client(StdioServerParameters(command=sys.executable,
            args=['-m','lifegit.mcp_server'], env={k:v for k,v in config['env'].items()
                                                if k != 'LIFEGIT_START_SERVICE'})) as (reader,writer):
            async with ClientSession(reader, writer, elicitation_callback=callback) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert {'request_access','end_access'} <= {t.name for t in tools}
                for tool in tools:
                    assert 'ctx' not in tool.inputSchema['properties']
                    assert 'approved' not in tool.inputSchema['properties']
                result = await session.call_tool('list_topics', {})
                if action == 'accept' and allow:
                    assert not result.isError
                    assert json.loads(result.content[0].text)['topics'][0]['topic_id'] == topic
                    assert web.keychain.recalls == 1
                    assert not (await session.call_tool('list_topics', {})).isError
                    assert len(prompts) == 1
                    assert not (await session.call_tool('end_access', {})).isError
                else:
                    assert result.isError
                    assert web.store is None and web.keychain.recalls == 0
                    assert not web.bridge.grants and not web.bridge.challenges
    anyio.run(run)
    assert len(prompts) == 1


def test_unsupported_client_fails_closed_and_pairing_never_uses_model_boolean(web):
    _, _, config = pair(web)
    request(web, '/api/lock', {})
    async def run():
        async with stdio_client(StdioServerParameters(command=sys.executable,
            args=['-m','lifegit.mcp_server'], env={k:v for k,v in config['env'].items()
                                                if k != 'LIFEGIT_START_SERVICE'})) as (reader,writer):
            async with ClientSession(reader,writer) as session:
                await session.initialize()
                result = await session.call_tool('list_topics', {})
                assert result.isError and 'elicitation' in result.content[0].text
                assert web.store is None and web.keychain.recalls == 0
    anyio.run(run)


def test_wrong_pairing_password_does_not_save_key_or_identity(web):
    unlock(web)
    topic = request(web, '/api/topics', {'title':'guitar'})[1]['topic_id']
    assert request(web, '/api/pairings', dict(label='client',topic_ids=[topic],passphrase='wrong'))[0] == 400
    assert web.bridge.grants == {} and not web.keychain.metadata and not web.keychain.secrets


def test_autostart_command_never_exposes_client_credential(tmp_path, monkeypatch):
    path = tmp_path/'vault.db'
    path.touch()
    spawned = []
    monkeypatch.setattr('subprocess.Popen', lambda args, **kwargs: spawned.append((args,kwargs)))
    monkeypatch.setenv('LIFEGIT_CLIENT_TOKEN', 'do-not-inherit')
    client = BridgeClient('http://127.0.0.1:8973','client-identity',paired=True,
                          db_path=str(path),auto_start=True)
    client._start_service()
    command, options = spawned[0]
    assert command == [sys.executable,'-m','lifegit.web','--db',str(path),'--port','8973']
    assert 'LIFEGIT_CLIENT_TOKEN' not in options['env']
    assert options['start_new_session']


def test_lock_and_idle_end_sessions_but_keep_client_identity(web):
    topic, _, config = pair(web)
    token = config['env']['LIFEGIT_CLIENT_TOKEN']
    lease = activate(web, token)
    request(web, '/api/lock', {})
    assert bridge(web, lease, 'list_topics')[0] == 403
    assert pair_call(web, token, 'access_info')[0] == 200
    lease = activate(web, token)
    web.last_used = time.monotonic()-901
    assert request(web, '/api/state')[1]['locked']
    assert bridge(web, lease, 'list_topics')[0] == 200
    assert bridge(web, lease, 'end_access')[0] == 200
    request(web, '/api/state')
    assert web.store is None
    assert pair_call(web, token, 'access_info')[0] == 200


def test_missing_key_does_not_grant_access_or_create_an_empty_database(web):
    _, _, config = pair(web)
    token = config['env']['LIFEGIT_CLIENT_TOKEN']
    request(web, '/api/lock', {})
    web.keychain.secrets.clear()
    challenge = pair_call(web, token, 'begin_access')[1]['challenge']
    assert pair_call(web, token, 'complete_access', {'challenge':challenge})[0] == 400
    assert web.store is None and not web.bridge.grants


def test_other_client_cannot_consume_confirmation_challenge(web):
    topic, _, config = pair(web)
    first = config['env']['LIFEGIT_CLIENT_TOKEN']
    _, paired = request(web, '/api/pairings', dict(label='other', topic_ids=[topic],passphrase='fictional-web-key'))
    second = paired['config']['mcpServers']['lifegit']['env']['LIFEGIT_CLIENT_TOKEN']
    challenge = pair_call(web, first, 'begin_access')[1]['challenge']
    assert pair_call(web, second, 'complete_access', {'challenge':challenge})[0] == 403
    assert pair_call(web, first, 'complete_access', {'challenge':challenge})[0] == 200


def test_same_mcp_configuration_renews_after_lock_and_respects_narrow_scope(web):
    topic, _, config = pair(web)
    prompts = []
    async def callback(context, params):
        prompts.append(params.message)
        return types.ElicitResult(action='accept', content={'allow':True})
    async def run():
        async with stdio_client(StdioServerParameters(command=sys.executable,
            args=['-m','lifegit.mcp_server'], env={k:v for k,v in config['env'].items()
                                                if k != 'LIFEGIT_START_SERVICE'})) as (reader,writer):
            async with ClientSession(reader,writer,elicitation_callback=callback) as session:
                await session.initialize()
                assert not (await session.call_tool('list_topics',{})).isError
                assert len(prompts) == 1
                request(web,'/api/lock',{})
                assert not (await session.call_tool('list_topics',{})).isError
                assert len(prompts) == 2
                assert not (await session.call_tool('request_access',{'read':False,'minutes':5})).isError
                assert len(prompts) == 3
                result = await session.call_tool('get_timeline',{'topic_id':topic})
                assert result.isError
                assert len(prompts) == 3  # No automatic expansion after narrower user consent.
                assert not (await session.call_tool('request_access',{'read':True})).isError
                assert len(prompts) == 4
                assert not (await session.call_tool('get_timeline',{'topic_id':topic})).isError
    anyio.run(run)


def test_failed_key_cleanup_does_not_resurrect_revoked_client(web, monkeypatch):
    from lifegit import StoreError
    _, client_id, config = pair(web)
    token = config['env']['LIFEGIT_CLIENT_TOKEN']
    lease = activate(web,token)
    def denied(path):
        raise StoreError('synthetic credential deletion denied')
    monkeypatch.setattr(web.keychain,'forget',denied)
    assert request(web,'/api/unpair',{'client_id':client_id})[0] == 400
    assert pair_call(web,token,'access_info')[0] == 403
    assert bridge(web,lease,'list_topics')[0] == 403
    web.bridge._clients = None  # Re-read persisted metadata, as on service restart.
    assert pair_call(web,token,'access_info')[0] == 403


def test_keychain_delete_failure_is_not_silently_ignored(tmp_path, monkeypatch):
    from keyring.errors import PasswordDeleteError
    from lifegit.keychain import MacKeychain
    from lifegit import StoreError
    class Backend:
        def get_password(self,*args):
            return 'synthetic'
        def delete_password(self,*args):
            raise PasswordDeleteError('synthetic denied')
    keychain = MacKeychain()
    monkeypatch.setattr(keychain,'_backend',lambda:Backend())
    with pytest.raises(StoreError):
        keychain.forget(tmp_path/'vault.db')


def test_paired_permissions_narrow_and_never_expand(web):
    topic, _, config = pair(web,create=True,revise=False,dispute=False,read_history=True)
    token = config['env']['LIFEGIT_CLIENT_TOKEN']
    for scope in [dict(revise=True),dict(dispute=True),dict(history=True,read_history=False)]:
        assert pair_call(web,token,'begin_access',scope)[0] in (400,403)
    status, challenge = pair_call(web,token,'begin_access',dict(create=False,read_history=False))
    assert status == 200
    assert '新增记忆' not in challenge['message'] and '修改记忆' not in challenge['message']
    lease = pair_call(web,token,'complete_access',dict(challenge=challenge['challenge']))[1]
    assert not lease['scope']['create'] and not lease['scope']['read_history']
    assert bridge(web,lease['access_token'],'propose_change',dict(topic_id=topic))[0] == 403
    assert bridge(web,lease['access_token'],'get_timeline',dict(topic_id=topic,as_of='2026-01-01T00:00:00Z'))[0] == 403
    full = activate(web,token)
    assert bridge(web,full,'access_status')[1]['create']
    assert bridge(web,full,'access_status')[1]['read_history']
    info = pair_call(web,token,'access_info')[1]
    assert not info['revise'] and not info['dispute']


def test_old_pairing_preserves_reads_without_implicit_write_powers(web):
    topic, _, config = pair(web,history=True)
    token = config['env']['LIFEGIT_CLIENT_TOKEN']
    fingerprint = hashlib.sha256(token.encode()).hexdigest()
    clients = web.keychain.clients(web.path)
    for key in ['read_history','create','revise','dispute']:
        clients[fingerprint].pop(key)
    web.keychain.save_clients(web.path,clients)
    web.bridge._clients = None
    info = pair_call(web,token,'access_info')[1]
    assert info['read'] and info['read_history']
    assert not any(info[key] for key in ['create','revise','dispute'])
    for key in ['create','revise','dispute']:
        assert pair_call(web,token,'begin_access',{key:True})[0] == 403
    lease = activate(web,token)
    assert bridge(web,lease,'get_timeline',dict(topic_id=topic,as_of='2026-01-01T00:00:00Z'))[0] == 200
    assert bridge(web,lease,'propose_change',dict(topic_id=topic))[0] == 403
    assert bridge(web,lease,'access_status')[1]['history']
