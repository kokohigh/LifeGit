"""Disposable accounts, real SDK client, and fail-closed remote transport checks."""
import http.client
import json
import time
import os
import threading

import anyio
import pytest
import httpx
from mcp import ClientSession
from mcp import StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from test_accounts import saas, recovery_config, Browser


def setup(server,email='remote@example.invalid'):
    browser=Browser(server);browser.register(email);browser.unlock()
    tid=browser.request('/api/topics',{'title':'虚构旅行'})[1]['topic_id']
    browser.request('/api/proposals',dict(topic_id=tid,kind='event',content='虚构海边散步',valid_from='2026-12-24',source_type='self_report',source_quote='虚构来源',request_id='fictional-one'))
    return browser,tid


def issue(browser,tid,**extra):
    status,value=browser.request('/api/remote-keys',{'label':'远程旅行助手','topic_ids':[tid],'passphrase':'separate vault key',**extra})
    assert status==200
    return value


def request(server,key,body=None,method='POST',headers=None,path='/mcp'):
    conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=10)
    actual={'Authorization':'Bearer '+key,'Content-Type':'application/json',
            'Accept':'application/json, text/event-stream','MCP-Protocol-Version':'2025-11-25'}
    actual.update(headers or {})
    conn.request(method,path,json.dumps(body) if body is not None else None,actual)
    response=conn.getresponse();raw=response.read();status=response.status;out=dict(response.getheaders());conn.close()
    return status,json.loads(raw) if raw else None,out


def call(server,key,name,args=None):
    return request(server,key,{'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args or {}}})


def test_real_sdk_client_and_scope_revoke(saas,capsys):
    browser,tid=setup(saas);result=issue(browser,tid);key=result['key']
    assert len(key.split('.')[1])>=40
    assert key not in json.dumps(saas.keychain.metadata)
    assert key not in json.dumps(browser.request('/api/remote-keys')[1])
    async def exercise():
        async with httpx.AsyncClient(headers={'Authorization':'Bearer '+key},trust_env=False) as http:
          async with streamable_http_client(result['url'],http_client=http) as (reader,writer,_):
            async with ClientSession(reader,writer) as session:
                initialized=await session.initialize()
                assert initialized.protocolVersion=='2025-11-25'
                tools=(await session.list_tools()).tools
                names={t.name for t in tools}
                assert {'search_memories','get_memory','summarize_memories'}<=names
                assert 'propose_change' not in names and 'get_history' not in names
                response=await session.call_tool('search_memories',{})
                assert not response.isError and json.loads(response.content[0].text)['count']==1
                assert (await session.call_tool('propose_change',{})).isError
                assert browser.request('/api/unpair',{'client_id':result['client_id']})[0]==200
                assert call(saas,key,'list_topics')[0]==401
    anyio.run(exercise)
    assert key not in capsys.readouterr().err


def test_auth_origin_protocol_and_isolation(saas):
    a,tid=setup(saas);key=issue(a,tid)['key']
    b,other=setup(saas,'other@example.invalid');other_key=issue(b,other)['key']
    assert request(saas,'wrong',{})[0]==401
    assert request(saas,key,{},headers={'Origin':'https://evil.invalid'})[0]==403
    assert request(saas,key,{},headers={'Host':'evil.invalid'})[0]==403
    assert request(saas,key,{},path='/mcp?key=not-allowed')[0]==400
    assert request(saas,key,{},headers={'Mcp-Session-Id':'forged'})[0]==400
    assert request(saas,key,{},headers={'MCP-Protocol-Version':'unknown'})[0]==400
    assert request(saas,key,{},headers={'Accept':'application/json'})[0]==406
    assert request(saas,key,{},headers={'Content-Type':'text/plain'})[0]==415
    assert request(saas,key,method='GET')[0]==405
    assert request(saas,key,method='DELETE')[0]==405
    assert request(saas,key,method='OPTIONS',headers={'Origin':'null'})[0]==403
    assert a.request('/mcp',{'jsonrpc':'2.0','id':1,'method':'ping'},headers={'Accept':'application/json, text/event-stream'})[0]==401
    assert request(saas,key,{'jsonrpc':'2.0','method':'notifications/initialized'})[:2]==(202,None)
    assert request(saas,key,{'jsonrpc':'2.0','id':1,'method':'unknown'})[1]['error']['code']==-32601
    assert request(saas,key,{'jsonrpc':'2.0','id':1,'method':'initialize','params':{}})[1]['error']['code']==-32602
    assert request(saas,key,[{'jsonrpc':'2.0','id':1,'method':'ping'}])[0]==400
    assert request(saas,key,{},headers={'X-API-Key':key})[0]==401
    assert request(saas,key,{'jsonrpc':'2.0','id':1,'method':'ping'},headers={'Authorization':'','X-API-Key':key})[0]==401
    # A separately specified API-key header is supported, but not a query or cookie.
    conn=http.client.HTTPConnection('127.0.0.1',saas.server_port)
    conn.request('GET','/mcp',headers={'X-API-Key':key});r=conn.getresponse();assert r.status==405;r.read();conn.close()
    assert request(saas,key,{'tool':'list_topics','arguments':{}},path='/bridge')[0]==403
    conn=http.client.HTTPConnection('127.0.0.1',saas.server_port)
    body=json.dumps({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'search_memories','arguments':{}}})
    conn.request('POST','/mcp',body,headers={'X-API-Key':key,'Content-Type':'application/json','Accept':'application/json, text/event-stream'})
    r=conn.getresponse();assert r.status==200 and not json.loads(r.read())['result']['isError'];conn.close()
    forged=other_key.split('.')[0]+'.'+key.split('.')[1]
    assert call(saas,forged,'list_topics')[0]==401
    assert call(saas,other_key,'get_timeline',{'topic_id':tid})[1]['result']['isError']
    assert b.request('/api/remote-enable',{'client_id':a.request('/api/remote-keys')[1]['keys'][0]['client_id']})[0]==400
    assert a.request('/api/remote-keys',dict(label='bad',topic_ids=[tid],passphrase='wrong'))[0]==400


def test_write_lock_expiry_policy_pause_and_limit(saas):
    browser,tid=setup(saas);value=issue(browser,tid,create=True);key=value['key'];cid=value['client_id']
    payload=dict(topic_id=tid,kind='event',content='虚构成长',valid_from='2026-12-24',request_id='fictional-create',source_type='self_report',source_quote='虚构测试')
    assert not call(saas,key,'propose_change',payload)[1]['result']['isError']
    assert call(saas,key,'get_history',{'record_id':'unknown'})[1]['result']['isError']
    browser.request('/api/permissions',dict(client_id=cid,kind='topic',target=tid,mode='hidden'))
    assert call(saas,key,'list_topics')[0]==403
    assert browser.request('/api/remote-enable',{'client_id':cid})[0]==200
    assert json.loads(call(saas,key,'search_memories')[1]['result']['content'][0]['text'])['count']==0
    browser.request('/api/lock',{})
    assert call(saas,key,'list_topics')[0]==403
    browser.unlock(create=False)
    assert call(saas,key,'list_topics')[0]==403
    browser.request('/api/remote-enable',{'client_id':cid})
    assert call(saas,key,'list_topics')[0]==200
    uid=key.split('.')[0];tenant=saas.tenant(uid)
    client=next(c for c in tenant.bridge.clients().values() if c['client_id']==cid)
    client['remote_expires_at']=time.time()-1
    assert call(saas,key,'list_topics')[0]==401
    assert browser.request('/api/topic?id='+tid)[1]['timeline'][0]['visibility']=={'paired':[],'sessions':[]}
    assert browser.request('/api/remote-enable',{'client_id':cid})[0]==400
    saas.mcp_requests=[time.monotonic()]*120
    status,_,headers=request(saas,'wrong',{})
    assert status==429 and headers['Retry-After']=='60'


def test_two_agent_keys_are_independently_revocable(saas):
    browser,tid=setup(saas)
    first=issue(browser,tid);second=issue(browser,tid,label='second agent')
    assert first['key']!=second['key']
    browser.request('/api/unpair',{'client_id':first['client_id']})
    assert call(saas,first['key'],'search_memories')[0]==401
    assert not call(saas,second['key'],'search_memories')[1]['result']['isError']


def test_stdio_config_is_pinned(saas):
    browser,tid=setup(saas)
    paired=browser.request('/api/pairings',dict(label='stdio',topic_ids=[tid],passphrase='separate vault key'))[1]
    saas.remote=True
    tenant=saas.tenant(paired['config']['mcpServers']['lifegit']['env']['LIFEGIT_CLIENT_TOKEN'].split('.')[0])
    tenant.remote=True
    config=tenant.bridge.config({'LIFEGIT_CLIENT_TOKEN':'synthetic-value'})
    assert '@df26e0087aa7bbc98c468812e2d35cc27258d715' in config['mcpServers']['lifegit']['args'][1]


def test_restart_keeps_digest_but_requires_owner_reenable(saas):
    from lifegit.saas import AccountServer
    browser,tid=setup(saas);value=issue(browser,tid);key=value['key']
    root=saas.accounts.root;backend=saas.keychain
    saas.shutdown()
    # The fixture closes the first server in its serving thread.
    for _ in range(100):
        try:restarted=AccountServer(('127.0.0.1',0),root,keychain=backend);break
        except ValueError:time.sleep(.01)
    else:raise AssertionError('server did not release data lock')
    def run():
        try:restarted.serve_forever()
        finally:restarted.server_close()
    thread=threading.Thread(target=run);thread.start()
    try:
        assert call(restarted,key,'list_topics')[0]==403
        b=Browser(restarted);b.request('/auth/session');b.request('/auth/login',{'email':'remote@example.invalid','password':'account secret 12345'});b.request('/auth/session');b.unlock(create=False)
        assert call(restarted,key,'list_topics')[0]==403
        assert b.request('/api/remote-enable',{'client_id':value['client_id']})[0]==200
        assert call(restarted,key,'list_topics')[0]==200
        assert b.request('/api/unpair',{'client_id':value['client_id']})[0]==200
        assert call(restarted,key,'list_topics')[0]==401
    finally:restarted.shutdown();thread.join()


@pytest.mark.skipif(not os.environ.get('LIFEGIT_VERIFY_PUBLISHED_ADAPTER'),reason='explicit network install verification')
def test_published_pinned_stdio_v3_adapter(saas):
    browser,tid=setup(saas)
    result=browser.request('/api/grants',{'label':'published adapter','topic_ids':[tid],'read':True})[1]
    token=result['config']['mcpServers']['lifegit']['env']['LIFEGIT_TOKEN']
    async def exercise():
        params=StdioServerParameters(command='uvx',args=['--from','git+https://github.com/kokohigh/LifeGit.git@df26e0087aa7bbc98c468812e2d35cc27258d715','lifegit-mcp'],
            env={'LIFEGIT_URL':saas.origin,'LIFEGIT_TOKEN':token})
        async with stdio_client(params) as (reader,writer):
            async with ClientSession(reader,writer) as session:
                await session.initialize()
                assert {'search_memories','get_memory','summarize_memories'}<={t.name for t in (await session.list_tools()).tools}
                result=await session.call_tool('search_memories',{})
                assert not result.isError and json.loads(result.content[0].text)['count']==1
    anyio.run(exercise)
