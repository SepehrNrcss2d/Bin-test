"""Non-sensitive integration check on the public catalog only, without team binaries."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import urllib.request
import uuid

from bintest.config import REPO,ROOT,require
from bintest.isolated import Relay
from bintest.isolation import docker
from bintest.selective import checked,NoRedirect
from bintest.sandbox import sandboxes,SIDES


def check_download():
    # Hosted runners can share a depleted anonymous API quota. This is the
    # job's read-only token for the public repo, never an archive credential.
    token = os.environ.pop('PUBLIC_CHECK_TOKEN', '')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def get(path, media):
        url='https://api.github.com/'+path
        req=urllib.request.Request(url,
            headers={'User-Agent':'Bin-test checks','Accept':'application/vnd.github.'+media})
        if token:
            req.add_unredirected_header('Authorization', 'Bearer '+token)
        with opener.open(req,timeout=25) as response:
            require(response.status==200 and response.geturl()==url, 'unexpected public endpoint')
            return response.read(131072)
    meta=json.loads(get('repositories/1510666926','v3+json'))
    require(meta['full_name']==REPO and not meta['private'],'public repo')
    raw=(ROOT/'teams/catalog.json').read_bytes()
    oid=hashlib.sha1(b'blob %d\0'%len(raw)+raw).hexdigest()
    checked(lambda key,size:get('repos/'+REPO+'/git/blobs/'+key,'raw+json'),
            oid,hashlib.sha256(raw).hexdigest(),len(raw))


def check_monitor():
    with tempfile.TemporaryDirectory() as working:
        p=Path(working)
        for name in (*SIDES,'server'):
            (p/name).mkdir()
        with sandboxes(p/'server',{s:p/s for s in SIDES},'bin-'+uuid.uuid4().hex) as nodes:
            docker('exec','-d',nodes['server'],'python3','-I','-c',"""
import socket
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
s.bind(('127.0.0.1',6000))
msg,addr=s.recvfrom(1024)
assert msg.startswith(b'(dispinit')
s.sendto(b'(show 0 (pm 1) (tm null null 0 0))',addr)
""")
            with Relay(nodes['server']) as relay:
                end=time.monotonic()+7
                while time.monotonic()<end:
                    frame=relay.frame()
                    if frame is not None:
                        require(frame.cycle==0 and frame.names==('null','null'),'unexpected frame')
                        return
                raise RuntimeError('missing synthetic frame')


if __name__=='__main__':
    check_download()
    check_monitor()
    print('Public Git data API and synthetic monitor checks passed')
