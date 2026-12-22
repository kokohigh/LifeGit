import http.client
import json
import threading

import pytest
from cryptography.fernet import Fernet

from lifegit import Store, StoreError
from lifegit.mcp_server import BridgeClient
from lifegit.server_secrets import ServerSecrets
from lifegit.web import LocalServer
from test_web import request


def test_server_secrets_encrypted_roundtrip_and_revocation(tmp_path):
    master = tmp_path/'master'
    master.write_bytes(Fernet.generate_key())
    path = tmp_path/'credentials.enc'
    vault = tmp_path/'memory.db'
    backend = ServerSecrets(path,master)
    backend.remember(vault,'synthetic-secret')
    backend.save_clients(vault,{'digest':{'client_id':'synthetic-client'}})
    assert b'synthetic-secret' not in path.read_bytes()
    assert b'synthetic-client' not in path.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600
    reopened = ServerSecrets(path,master)
    assert reopened.recall(vault) == 'synthetic-secret'
    assert reopened.clients(vault)['digest']['client_id'] == 'synthetic-client'
    other = tmp_path/'other-master'
    other.write_bytes(Fernet.generate_key())
    with pytest.raises(StoreError):
        ServerSecrets(path,other).clients(vault)
    backend.forget(vault)
    assert backend.clients(vault) == {}
    with pytest.raises(StoreError):
        backend.recall(vault)


def test_https_proxy_origin_secure_cookie_and_disabled_registration(tmp_path):
    path = tmp_path/'cloud.db'
    with Store(path,'synthetic-cloud-password',create=True):
        pass
    master = tmp_path/'master'
    master.write_bytes(Fernet.generate_key())
    backend = ServerSecrets(tmp_path/'credentials.enc',master)
    server = LocalServer(('127.0.0.1',0),path,keychain=backend,origin='https://lifegit.nextspark.online')
    def run():
        try:
            server.serve_forever(poll_interval=0.01)
        finally:
            server.server_close()
    thread = threading.Thread(target=run)
    thread.start()
    headers={'Host':'lifegit.nextspark.online'}
    try:
        assert request(server,'/healthz',headers=headers,token=False)[0] == 200
        assert request(server,'/healthz',token=False)[0] == 403
        assert request(server,'/api/unlock',{'passphrase':'claim','create':True},headers=headers)[0] == 400
        connection = http.client.HTTPConnection('127.0.0.1',server.server_port)
        connection.request('POST','/api/unlock',json.dumps({'passphrase':'synthetic-cloud-password'}),
            {**headers,'X-LifeGit-Token':server.token,'Content-Type':'application/json'})
        response = connection.getresponse()
        assert response.status == 200
        cookie = response.getheader('Set-Cookie')
        assert '; Secure' in cookie and 'HttpOnly' in cookie
        response.read()
        connection.close()
        server._test_cookie = cookie.split(';',1)[0]
        status,data = request(server,'/api/state',headers=headers)
        assert status == 200 and data['remote'] and not data['locked']
        assert str(path) not in json.dumps(data)
        config = server.bridge.config({'LIFEGIT_CLIENT_TOKEN':'synthetic'})['mcpServers']['lifegit']
        assert config['command'] == 'uvx'
        assert 'LIFEGIT_DB' not in config['env'] and 'LIFEGIT_START_SERVICE' not in config['env']
        assert request(server,'/api/state',headers={**headers,'Origin':'https://attacker.invalid'})[0] == 403
    finally:
        server.shutdown()
        thread.join(timeout=10)


def test_remote_adapter_uses_https_and_cannot_autostart(tmp_path):
    client = BridgeClient('https://lifegit.nextspark.online','synthetic',paired=True,
                          db_path=str(tmp_path/'db'),auto_start=True)
    assert not client.auto_start
    assert client.url == 'https://lifegit.nextspark.online/bridge'
    for url in ['http://lifegit.nextspark.online','https://user:pass@example.com','https://example.com/path']:
        with pytest.raises(ValueError):
            BridgeClient(url,'synthetic')
