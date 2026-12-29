"""Owner-only series with no plaintext artifact path from a client or server."""
from __future__ import annotations

import math
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from tempfile import TemporaryDirectory

from .archives import contained, unpack
from .config import ConfigError, read_json, require, sha256_file, write_json
from .isolation import docker
from .launch_players import TEAM_INTERVAL
from .protocol import monitor_frame
from .records import SEED, match_stats, table
from .runner import (MatchError, next_frame, play_periods, process_environment, process_group,
                     server_arguments, wait_left, wait_roster)
from .sandbox import IMAGE, SIDES, SERVERS, sandboxes, cleanup
from .selection import MODES, ENGINES, REPORTS, make_plan, event_options
from .selective import workdir, trusted
from .simple import PORTS, collect_logs, wait_for_roster
from .verification import LogAudit

# Keep the server monitor in the server namespace. It only forwards show frames.
RELAY = r"""
import socket, time
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
s.bind(('127.0.0.1',0))
s.settimeout(.2)
target=('127.0.0.1',6000)
peer=None
last=0
while True:
    if not peer and time.monotonic()-last>=1:
        s.sendto(b'(dispinit version 3)\0',target)
        last=time.monotonic()
    try:
        data,addr=s.recvfrom(65535)
    except socket.timeout:
        continue
    if addr[0]!='127.0.0.1' or peer and addr!=peer:
        continue
    if data.startswith((b'(server_param ',b'(player_param ',b'(player_type ',b'(show ')):
        peer=addr
        if data.startswith(b'(show '):
            print(data.rstrip(b'\0').decode('ascii','replace'),flush=True)
"""


class Relay:
    def __init__(self,node):
        self.node=node
        self.buf=b''

    def __enter__(self):
        self.p=subprocess.Popen(['docker','exec',self.node,'python3','-I','-u','-c',RELAY],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=process_environment())
        return self

    def __exit__(self,*_):
        self.p.terminate()
        try:
            self.p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self.p.stdout.close()

    def frame(self):
        if b'\n' not in self.buf:
            if not select.select([self.p.stdout],[],[],.2)[0]:
                return None
            chunk=os.read(self.p.stdout.fileno(),65536)
            require(chunk and len(self.buf)<131072,'monitor closed')
            self.buf+=chunk
        if b'\n' in self.buf:
            line,_,self.buf=self.buf.partition(b'\n')
            return monitor_frame(line.decode('ascii','replace'))
        return None


def layout(spec):
    root=spec['workdir']
    if spec['launcher']=='team_client':
        return root,[root+'/lib'],[root+'/bin/sample_player',root+'/bin/sample_coach'],root+'/start.sh'
    return root,spec['libraries'],spec['executables'],spec['start']


def prepare(inputs, teams, root):
    require(set(teams)==set(inputs['ids']),'unexpected team set')
    dirs={}
    for key in inputs['ids']:
        spec=teams[key]
        archive=workdir()/(key+'.tar.gz')
        require(sha256_file(archive)==spec['sha256'],'archive changed')
        dest=root/key
        unpack(archive,dest)
        wd,libs,exes,start=layout(spec)
        require(contained(dest,wd).is_dir() and all(contained(dest,p).is_dir() for p in libs),'layout')
        for f in [start,*exes]:
            path=contained(dest,f)
            require(path.is_file() and os.access(path,os.X_OK),'executable not found')
        # Never pass client files to a host dynamic loader, even during inspection.
        result=docker('run','--rm','--pull=never','--network=none','--read-only',
                      '--cap-drop=ALL','--security-opt=no-new-privileges','--pids-limit=64',
                      '--user',f'{os.getuid()}:{os.getgid()}','--memory=1g',
                      '--mount',f'type=bind,src={dest},dst=/team,readonly',
                      '--workdir','/team/'+wd,
                      '-e','LD_LIBRARY_PATH='+':'.join('/team/'+p for p in libs),
                      IMAGE,'ldd',*['/team/'+p for p in exes])
        require('not found' not in result,'dependency')
        dirs[key]=dest
    return dirs


# Fixed per-slot equivalent of the reviewed team launcher. The supervisor must
# keep foreground processes, and must never invoke a full-team script 12 times.
LAUNCH = r"""
set -eu
umask 077
host=$1
name=$2
slot=$3
set -- -h "$host" -t "$name" --debug_server_host "$host" --debug_server_port 6032
if [ "$slot" = 12 ]; then
    exec ./bin/sample_coach -p 6002 "$@" --use_team_graphic off
fi
if [ "$slot" = 1 ]; then set -- "$@" -g; fi
exec ./bin/sample_player -p 6000 "$@"
"""


def command(node,spec,side,match,opp):
    wd,libs,_,entry=layout(spec)
    host=SERVERS[side]
    args=['docker','exec','--workdir','/team/'+wd,'-e','ip='+host,'-e','num',
          '-e','RCSS_PORT=6000','-e','RCSS_COACH_PORT=6002',
          '-e','LD_LIBRARY_PATH='+':'.join('/team/'+p for p in libs)]
    if spec['launcher']=='robocup_player':
        return [*args,node,'./'+str(Path(entry).relative_to(wd)),host,'.']
    require(spec['launcher']=='team_client','unknown client')
    settings={'TD_DATA_DIR':'/team/records','TD_OPPONENT_DIR':'/team/history',
              'TD_MATCH_ID':match['id'],'TD_LAUNCH_ID':match['id']+'-'+side,
              'TD_OPPONENT_REVISION':opp['sha256'],'TD_EXPECTED_PLAYERS':'11',
              'TD_LOG_OPPONENT':'1','TD_LOG_PASS':'0','TD_LOG_UNMARK':'0'}
    for key,value in settings.items():
        args.extend(('-e',key+'='+value))
    return [*args,node,'sh','-ec',LAUNCH,'team',host,match['name_'+side]]


def launch(stack,node,match,side,plan,logs,simple):
    spec=plan['teams'][match[side]]
    other='right' if side=='left' else 'left'
    cmd=command(node,spec,side,match,plan['teams'][match[other]])
    if spec['launcher']=='team_client':
        docker('exec',node,'mkdir','-p','/team/records/'+match['id'],'/team/history')
    if simple:
        for i in range(1,13):
            proc=stack.enter_context(process_group([*cmd,str(i)],logs,process_environment()|{'num':str(i)},
                                                   logs/f'{side}-{i}.log'))
            time.sleep(.5)
            if proc.poll() is not None:
                raise MatchError('team_exit','client stopped')
        time.sleep(.3)
        return
    supervisor=[sys.executable,str(Path(__file__).with_name('launch_players.py')),str(logs/('.'+side+'-exits'))]
    return stack.enter_context(process_group(supervisor+cmd,logs,process_environment(),logs/(side+'.log')))


def server_command(node, rules, match, sync):
    params=server_arguments(Path('/opt/rcssserver/bin/rcssserver'),rules,match,sync,PORTS,Path('/tmp'))
    return ['docker','exec','-e','RCSS_CONF_DIR=/tmp/rcss','--workdir','/tmp',
            node,'stdbuf','-oL','-eL',*params]


def play(server,match,plan,dirs,logs,label):
    simple=plan.get('engine')=='simple'
    sync=match.get('sync',plan['sync'])
    names=(match['name_left'],match['name_right'])
    rules=plan['rules']
    banner=logs/'server.log'
    with sandboxes(server,{s:dirs[match[s]] for s in SIDES},label) as nodes, ExitStack() as stack:
        start=time.monotonic()
        server_cmd=server_command(nodes['server'],rules,match,sync)
        game=stack.enter_context(process_group(server_cmd,logs,process_environment(),banner))
        if simple:
            time.sleep(1)
            require(game.poll() is None,'server start')
            for side in SIDES:
                launch(stack,nodes[side],match,side,plan,logs,True)
            wait_for_roster(game,banner,names,names,rules['startup_timeout'])
            require(game.wait(timeout=rules['match_timeout'])==0,'server exit')
        else:
            mon=stack.enter_context(Relay(nodes['server']))
            deadline=start+rules['startup_timeout']
            next_frame(mon,game,deadline,'server startup')
            time.sleep(max(3.,start+4-time.monotonic()))
            after=time.monotonic()+TEAM_INTERVAL
            left=launch(stack,nodes['left'],match,'left',plan,logs,False)
            wait_left(mon,game,left,names[0],deadline,after)
            right=launch(stack,nodes['right'],match,'right',plan,logs,False)
            wait_roster(mon,game,(left,right),names,11,deadline,names,banner)
            try:
                play_periods(mon,game,(left,right),names,rules,
                             [(s[0],logs/('.'+s+'-exits')) for s in SIDES])
            except MatchError as error:
                if error.status!='server_exit' or game.returncode!=0:
                    raise
            require(game.wait(timeout=rules['timing']['game_over_wait']*.1+15)==0,'server exit')
        # Let the coach finish writing its book before terminating the sandbox.
        deadline=time.monotonic()+4
        for side in SIDES:
            while time.monotonic()<deadline:
                if not docker('exec',nodes[side],'sh','-ec',
                              'for f in /proc/[0-9]*/comm; do cat "$f" 2>/dev/null || :; done').count('sample_coach'):
                    break
                time.sleep(.2)
        collect_logs(nodes['server'],logs)
    text=banner.read_text(encoding='utf8',errors='replace')
    require('Waiting too long for clients!' not in text and 'Game Over. Exiting...' in text,'server timing')
    require(f'rcssserver-{rules["version"]}\n' in text,'server version')
    seed=SEED.search(text)
    require(seed,'missing seed')
    scores=re.findall(r'(?m)^[ \t]*Score: (\d+) - (\d+)[ \t]*$',text)
    identities=re.findall(r"(?m)^[ \t]*'([^']+)' vs '([^']+)'[ \t]*$",text)
    require(scores and identities and identities[-1]==names,'scoreboard')
    audit=LogAudit(match,rules,sync,names,int(seed[1]),simple=simple)
    stats=match_stats(logs/'match.rcg',logs/'match.rcl',match,rules,audit=audit)
    require((stats['goals_left'],stats['goals_right'])==tuple(map(int,scores[-1])),'score mismatch')
    require(stats['registered_players']==22 and stats['coach_count']==2,'incomplete')
    return stats | {'physics_seed': int(seed[1])}


def safe_result(match,stats,teams,detailed):
    # Only reviewed identities and bounded numbers. No path, arbitrary log
    # string, configuration, client state, package or error text can be returned.
    row={'game':match['game']}
    for side in SIDES:
        row[side]=teams[match[side]]['label']
        for field in ('goals','penalty_goals','regulation_goals'):
            key=field+'_'+side
            val=stats[key]
            require(type(val)==int and 0<=val<10000,'score range')
            row[key]=val
        if detailed:
            key='possession_'+side+'_pct'
            val=stats[key]
            require(val is None or type(val) in (float,int) and math.isfinite(val) and 0<=val<=100,'percent')
            row[key]=val
            for field in ('yellow_cards','red_cards','fouls_called','kick_commands','catch_commands'):
                key=field+'_'+side
                val=stats[key]
                require(type(val)==int and 0<=val<1000000,'stat range')
                row[key]=val
    for key in ('penalties_played','extra_time_played'):
        require(type(stats[key]) is bool,'flags')
        row[key]=stats[key]
    winner=stats['winner']
    require(winner in (None,match['left'],match['right']),'winner')
    row['winner']=teams[winner]['label'] if winner else 'مساوی'
    return row


def publish(rows,opt):
    require(len(rows)==opt['games'],'partial series')
    headers=['بازی','چپ','گل','گل','راست','پنالتی','برنده']
    detailed=opt['report']==REPORTS[0]
    if detailed:
        headers+=['مالکیت چپ ٪','مالکیت راست ٪']
    body=[]
    for r in rows:
        kicks = f"{r['penalty_goals_left']}–{r['penalty_goals_right']}" if r['penalties_played'] else '—'
        line=[r['game'],r['left'],r['goals_left'],r['goals_right'],r['right'],kicks,r['winner']]
        if detailed:
            line.extend(r['possession_'+s+'_pct'] for s in SIDES)
        body.append(line)
    summary = ['## نتایج تأییدشده · '+opt['engine'],'',
               f'{len(rows)} بازی معتبر با ۲۲ بازیکن و ۲ مربی در هر بازی','',*table(headers,body)]
    with Path(os.environ['GITHUB_STEP_SUMMARY']).open('a',encoding='utf8') as out:
        out.write('\n'.join(summary)+'\n')
    write_json(Path(os.environ['RUNNER_TEMP'])/'approved-results'/'statistics.json',
               dict(engine=opt['engine'],games=rows))


def job_label():
    number=os.environ['GITHUB_RUN_ID']
    series=os.environ['SERIES']
    require(number.isdecimal() and series.isdecimal(),'job')
    return 'bin-'+number+'x'+series


def run():
    require('ARCHIVE_READER' not in os.environ and trusted(os.environ),'invalid job')
    opt=event_options()
    teams=read_json(workdir()/'selected.json')
    plan=make_plan(opt,teams)
    with TemporaryDirectory(dir=workdir()) as tmp:
        root=Path(tmp)
        dirs=prepare(opt,teams,root)
        if opt['mode']==MODES[0]:
            print('کنترل انتخاب، استخراج و وابستگی‌ها موفق بود. مسابقه‌ای اجرا نشد.')
            return
        server=Path(os.environ['RUNNER_TEMP'])/'runtime'/'rcssserver'
        require((server/'bin'/'rcssserver').is_file(),'runtime')
        rows=[]
        for match in plan['matches']:
            # One working tree per identity, never per side. A failed match
            # stops the series so partially updated state is never consumed.
            with TemporaryDirectory(dir=root) as logs:
                stats=play(server,match,plan,dirs,Path(logs),job_label())
                rows.append(safe_result(match,stats,teams,opt['report']==REPORTS[0]))
        publish(rows,opt)


if __name__=='__main__':
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    try:
        os.umask(0o077)
        if sys.argv[1:]==['cleanup']:
            cleanup(job_label())
        else:
            run()
    except (Exception,KeyboardInterrupt) as exc:
        # Never echo exception payloads, subprocess output, match names from clients or files.
        code=exc.status if isinstance(exc,MatchError) and exc.status in {
            'invalid','startup_timeout','team_exit','server_exit','stalled','match_timeout'} else 'validation'
        sys.exit('خطا در اجرای محافظت‌شده · '+code)
