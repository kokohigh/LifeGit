"""Bounded, stateless MCP 2025-11-25 JSON-response Streamable HTTP.

No bearer value is persisted. Tools use the same Bridge authorization as stdio.
The HTTPServer owns all database work on its existing single request thread.
"""
import hashlib
import json
import secrets
import time
from urllib.parse import urlsplit

import anyio
from mcp import types

from .bridge import AccessDenied, permissions
from .mcp_server import create_mcp

VERSIONS = {'2025-03-26', '2025-06-18', '2025-11-25'}
READ_TOOLS = {'list_topics', 'search_memories', 'get_memory', 'summarize_memories', 'get_timeline', 'get_proposal'}


def start_access(tenant, client):
    remaining = client['remote_expires_at'] - time.time()
    if remaining <= 0 or tenant.store is None:
        raise ValueError('密钥已过期或记忆库已锁定，请重新解锁并创建连接。')
    tenant.bridge.grants = {k:g for k,g in tenant.bridge.grants.items()
                            if not (g.get('remote') and g.get('client_id') == client['client_id'])}
    token = secrets.token_urlsafe(32)
    tenant.bridge.grants[token] = dict(grant_id=secrets.token_hex(12), client_id=client['client_id'],
        label=client['label'], topic_ids=list(client['topic_ids']), **permissions(client),
        history=permissions(client)['read_history'], expires_at=client['remote_expires_at'],
        deadline=time.monotonic()+remaining, remote=True,
        author=f"assistant:{client['client_id']}:{client['label']}")


def issue(tenant, body):
    if set(body) - {'label','topic_ids','passphrase','minutes','read','read_history','create','revise','dispute'}:
        raise ValueError('unknown remote key option')
    if sum(bool(c.get('remote_digest')) for c in tenant.bridge.clients().values()) >= 20:
        raise ValueError('最多保留 20 个远程连接，请先撤销不用的连接。')
    # Explicit owner authorization; all write powers default off.
    options = {**body}
    options.setdefault('minutes', 15)
    for power in ('create','revise','dispute','read_history'):options.setdefault(power,False)
    options.setdefault('read',True)
    paired = tenant.bridge.pair(**options)
    cid = paired['client_id']
    key = tenant.uid + '.' + secrets.token_urlsafe(32)
    clients = dict(tenant.bridge.clients())
    digest, original = next((d,c) for d,c in clients.items() if c['client_id']==cid)
    client = {**original, 'remote_digest':hashlib.sha256(key.encode()).hexdigest(),
              'remote_expires_at':time.time()+options['minutes']*60}
    clients[digest] = client
    try:
        tenant.keychain.save_clients(tenant.path,clients)
        tenant.bridge._clients=clients
        start_access(tenant,client)
    except BaseException:
        tenant.bridge.unpair(cid)
        raise
    return {'client_id':cid,'key':key,'url':tenant.origin+'/mcp',
            'header':'Authorization','scheme':'Bearer','expires_at':client['remote_expires_at']}


def describe(tenant):
    tenant.bridge.active()
    result=[]
    for client in tenant.bridge.clients().values():
        if not client.get('remote_digest'):continue
        expired=client['remote_expires_at']<=time.time()
        active = not expired and any(g.get('remote') and g.get('client_id')==client['client_id']
                     for g in tenant.bridge.grants.values()) and tenant.store is not None
        result.append({'client_id':client['client_id'],'label':client['label'],
                       'topic_ids':client['topic_ids'],**permissions(client),
                       'expires_at':client['remote_expires_at'],'expired':expired,'active':active})
    return result


def enable(tenant, cid):
    client=next((c for c in tenant.bridge.clients().values()
                 if c['client_id']==cid and c.get('remote_digest')),None)
    if client is None:raise ValueError('unknown remote client')
    start_access(tenant,client)


class DirectClient:
    identity_token = None
    def __init__(self,bridge,token):self.bridge,self.token=bridge,token
    async def invoke(self,ctx,tool,arguments):return self.bridge.call(self.token,tool,arguments)


def wire(handler,value,status=200,extra=None):
    data=b'' if value is None else json.dumps(value,ensure_ascii=False).encode()
    handler.send_response(status)
    for k,v in {'Content-Type':'application/json','Content-Length':str(len(data)),
                'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                'Referrer-Policy':'no-referrer',**(extra or {})}.items():handler.send_header(k,v)
    handler.end_headers()
    if data and handler.command!='HEAD':handler.wfile.write(data)


def rpc_error(handler,code,message,status=200,id=None):
    return wire(handler,{'jsonrpc':'2.0','id':id,'error':{'code':code,'message':message}},status)


def unauthorized(handler):
    return wire(handler,{'error':'远程密钥无效或已过期'},401,
                {'WWW-Authenticate':'Bearer realm="LifeGit", error="invalid_token"'})


def handle(handler):
    parent=handler.server
    headers=handler.headers
    if len(headers.get_all('Host',[]))!=1 or len(headers.get_all('Origin',[]))>1 or headers.get('Host')!=urlsplit(parent.origin).netloc or (headers.get('Origin') is not None and headers['Origin']!=parent.origin):
        return wire(handler,{'error':'不允许的地址或 Origin'},403)
    if urlsplit(handler.path).query:return wire(handler,{'error':'密钥只能放在认证头中'},400)
    now=time.monotonic()
    recent=[t for t in getattr(parent,'mcp_requests',[]) if t>now-60]
    parent.mcp_requests=recent
    if len(recent)>=120:return wire(handler,{'error':'请求过多，请稍后重试'},429,{'Retry-After':'60'})
    recent.append(now)
    # Alternative static header is explicit; ambiguous / duplicate credentials fail closed.
    auth=headers.get_all('Authorization',[]); api_keys=headers.get_all('X-API-Key',[])
    key=''
    if len(auth)==1 and not api_keys and auth[0][:7].lower()=='bearer ':key=auth[0][7:]
    elif len(api_keys)==1 and not auth:key=api_keys[0]
    if not key or len(key)>512 or key.strip()!=key:
        return unauthorized(handler)
    uid,sep,_=key.partition('.')
    if not sep or not parent.accounts.db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone():
        return unauthorized(handler)
    parent.service_actions()
    tenant=parent.tenant(uid)
    digest=hashlib.sha256(key.encode()).hexdigest()
    client=next((c for c in tenant.bridge.clients().values()
                 if c.get('remote_digest') and secrets.compare_digest(c['remote_digest'],digest)),None)
    if client is None or client['remote_expires_at']<=time.time():
        return unauthorized(handler)
    lease=next((token for token,g in tenant.bridge.grants.items()
                if g.get('remote') and g.get('client_id')==client['client_id'] and g['deadline']>time.monotonic()),None)
    if tenant.store is None or lease is None:
        return wire(handler,{'error':'访问已暂停，请本人解锁并在连接 AI 中启用剩余有效期内访问'},403)
    if headers.get('Mcp-Session-Id') is not None:
        return wire(handler,{'error':'此端点不使用会话编号'},400)
    if handler.command!='POST':
        return wire(handler,{'error':'此端点只接受 JSON POST，不提供服务器推送'},405,{'Allow':'POST'})
    if headers.get('MCP-Protocol-Version','2025-03-26') not in VERSIONS:
        return wire(handler,{'error':'不支持该 MCP 协议版本'},400)
    if headers.get_content_type()!='application/json':return wire(handler,{'error':'需要 application/json'},415)
    if not all(t in headers.get('Accept','') for t in ('application/json','text/event-stream')):
        return wire(handler,{'error':'Accept 须包含 JSON 与事件流'},406)
    try:length=int(headers.get('Content-Length','0'))
    except ValueError:length=0
    if len(headers.get_all('Content-Length',[]))!=1 or not headers.get('Content-Length','').isdecimal() or not 1<=length<=65536 or headers.get('Transfer-Encoding'):
        handler.close_connection=True
        return wire(handler,{'error':'请求大小须为 1–65536 字节'},413)
    try:body=json.loads(handler.rfile.read(length).decode('utf-8'))
    except (ValueError,UnicodeError):return rpc_error(handler,-32700,'JSON 解析失败',400)
    try:message=types.JSONRPCMessage.model_validate(body).root
    except ValueError:return rpc_error(handler,-32600,'JSON-RPC 请求无效',400)
    if not isinstance(message,types.JSONRPCRequest):return wire(handler,None,202)
    id=message.id
    if message.method=='initialize':
        try:params=types.InitializeRequest.model_validate(body).params
        except ValueError:return rpc_error(handler,-32602,'初始化参数无效',id=id)
        version=params.protocolVersion if params.protocolVersion in VERSIONS else '2025-11-25'
        return wire(handler,{'jsonrpc':'2.0','id':id,'result':{'protocolVersion':version,
            'capabilities':{'tools':{'listChanged':False}},'serverInfo':{'name':'LifeGit','version':'0.1.0'}}})
    if message.method=='ping':return wire(handler,{'jsonrpc':'2.0','id':id,'result':{}})
    async def execute():
        mcp=create_mcp(DirectClient(tenant.bridge,lease))
        powers=tenant.bridge.grants[lease]
        allowed=set(READ_TOOLS)
        if powers.get('read_history'):allowed.add('get_history')
        if powers.get('create') or powers.get('revise'):allowed.add('propose_change')
        if powers.get('dispute'):allowed.add('flag_untrusted')
        if message.method=='tools/list':
            tools=[]
            for tool in await mcp.list_tools():
                if tool.name not in allowed:continue
                readonly=tool.name in READ_TOOLS or tool.name=='get_history'
                tool.annotations=types.ToolAnnotations(readOnlyHint=readonly,
                    destructiveHint=not readonly,idempotentHint=readonly,openWorldHint=False)
                tools.append(tool.model_dump(mode='json',exclude_none=True))
            return {'tools':tools}
        if message.method=='tools/call':
            try:
                params=types.CallToolRequest.model_validate(body).params
                if params.name not in allowed:raise AccessDenied('outside scope')
                content=await mcp.call_tool(params.name,params.arguments or {})
                return {'content':[c.model_dump(mode='json',exclude_none=True) for c in content],'isError':False}
            except Exception:
                # No credential, source quote, tool argument or internal exception is echoed/logged.
                return {'content':[{'type':'text','text':'操作被拒绝或参数无效，请核对当前授权与必填字段。'}],'isError':True}
        return None
    result=anyio.run(execute)
    if result is None:return rpc_error(handler,-32601,'不支持该方法',id=id)
    return wire(handler,{'jsonrpc':'2.0','id':id,'result':result})
