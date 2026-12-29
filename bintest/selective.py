"""Only this short-lived process receives a read token. Never launch a package here."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import urllib.request

from .config import REPO, SHA256, read_json, require, write_json
from .selection import LOCK, event_options, selected_specs

OWNER_ID = 339648381
ARCHIVE_ID = 1516199953
MAX_BYTES = 100*1024**2
BLOB = re.compile(r'[0-9a-f]{40}')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def github_reader(token):
    require(token and token.startswith('github_pat'+'_') and not any(c.isspace() for c in token), 'credential')
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def get(path,limit,raw=False):
        url = 'https://api.github.com/'+path
        req = urllib.request.Request(url,headers={
            'User-Agent':'Bin-test/isolated', 'Authorization':'Bearer '+token,
            'Accept':'application/vnd.github.raw+json' if raw else 'application/vnd.github+json'})
        with client.open(req,timeout=60) as res:
            require(res.status==200 and res.geturl()==url,'unexpected endpoint')
            data = res.read(limit+1)
        require(0 < len(data) <= limit,'response length')
        return data
    repo = json.loads(get(f'repositories/{ARCHIVE_ID}',131072))
    require(repo['id']==ARCHIVE_ID and repo['private'] is True and repo['visibility']=='private'
            and repo['owner']['id']==OWNER_ID and repo['owner']['login']==REPO.split('/')[0]
            and re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+',repo['full_name']),'repository')
    def reader(oid,size):
        require(BLOB.fullmatch(oid),'blob id')
        return get(f"repos/{repo['full_name']}/git/blobs/{oid}",size,True)
    return reader


def checked(read, oid, digest, size, exact=True):
    require(BLOB.fullmatch(oid) and SHA256.fullmatch(digest)
            and type(size)==int and 0<size<=MAX_BYTES,'invalid pointer')
    data = read(oid,size)
    require(len(data)<=size and (not exact or len(data)==size)
            and hashlib.sha256(data).hexdigest()==digest
            and hashlib.sha1(b'blob %d\0'%len(data)+data).hexdigest()==oid,'invalid object')
    return data


def download(opt,lock,reader,folder):
    raw=checked(reader,lock['index'],lock['digest'],1024**2,False)
    index=json.loads(raw)
    specs=selected_specs(opt,index,lock)
    loaded={}
    folder.mkdir(mode=0o700)
    try:
        for key in opt['ids']:
            row=index['teams'][key]
            size=row['bytes']
            require(type(size)==int and 0<size<=MAX_BYTES and SHA256.fullmatch(row['sha256'])
                    and 1<=len(row['parts'])<=20 and sum(p['bytes'] for p in row['parts'])==size,
                    'bad package')
            target=folder/(key+'.tar.gz')
            if row['sha256'] in loaded:
                prior = loaded[row['sha256']]
                require(prior.stat().st_size==size,'duplicate mismatch')
                os.link(prior,target)
                continue
            total=hashlib.sha256()
            with target.open('xb') as f:
                for p in row['parts']:
                    chunk=checked(reader,p['blob'],p['sha256'],p['bytes'])
                    total.update(chunk)
                    f.write(chunk)
            require(target.stat().st_size==size and total.hexdigest()==row['sha256'],'full package mismatch')
            loaded[row['sha256']]=target
        write_json(folder/'selected.json',specs)
    except BaseException:
        shutil.rmtree(folder)
        raise


def trusted(env, *, major=False, win_rate=False):
    if major and win_rate:
        return False
    workflow = "win-rate-test.yml" if win_rate else "major-test.yml" if major else "isolated.yml"
    owner=REPO.split('/')[0]
    return (env.get('GITHUB_REPOSITORY')==REPO and env.get('GITHUB_REPOSITORY_ID')=='1510666926'
            and env.get('GITHUB_REPOSITORY_OWNER_ID')==str(OWNER_ID)
            and env.get('GITHUB_ACTOR')==env.get('GITHUB_TRIGGERING_ACTOR')==owner
            and env.get('GITHUB_ACTOR_ID')==str(OWNER_ID)
            and env.get('GITHUB_RUN_ATTEMPT')=='1' and env.get('GITHUB_REF')=='refs/heads/main'
            and env.get('GITHUB_EVENT_NAME')=='workflow_dispatch'
            and env.get('GITHUB_WORKFLOW_REF')==REPO+'/.github/workflows/'+workflow+'@refs/heads/main'
            and env.get('RUNNER_DEBUG')!='1')


def workdir():
    return Path(os.environ['RUNNER_TEMP'])/'isolated-input'


if __name__ == '__main__':
    try:
        os.umask(0o077)
        require(trusted(os.environ),'context denied')
        opt=event_options()
        token=os.environ.pop('ARCHIVE_READER')
        download(opt,read_json(LOCK),github_reader(token),workdir())
    except Exception:
        sys.exit('دریافت متوقف شد. هویت، دسترسی فقط‌خواندنی، اندازه و نسخهٔ فهرست را بررسی کنید.')
    print('دو بستهٔ انتخاب‌شده تأیید شد.')
