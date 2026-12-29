"""Start each server profile with empty sandboxes. No agents or kickoff."""
from pathlib import Path
import sys
import tempfile
import time
import uuid

from bintest.config import RULES, read_json, require
from bintest.isolated import Relay, server_command
from bintest.isolation import docker
from bintest.protocol import BEFORE_KICK_OFF
from bintest.records import SEED, log_lines
from bintest.runner import next_frame, process_environment, process_group
from bintest.sandbox import SIDES, sandboxes
from bintest.simple import RULES as SIMPLE_RULES, TYPE_SEED, collect_logs
from bintest.verification import LogAudit


def check(runtime, profile):
    simple = profile == SIMPLE_RULES
    rules = read_json(profile)
    fixture = dict(name_left='L', name_right='R', seed=TYPE_SEED if simple else None)
    label = 'bin-' + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as work:
        path = Path(work)
        clients = {s:path/s for s in SIDES}
        for folder in clients.values():
            folder.mkdir()
        with sandboxes(runtime, clients, label) as nodes:
            log = path/'server.log'
            node = nodes['server']
            cmd = server_command(node, rules, fixture, simple)
            with process_group(cmd,path,process_environment(),log) as proc, Relay(node) as monitor:
                try:
                    frame = next_frame(monitor,proc,time.monotonic()+10,'empty startup')
                    require(frame.cycle==0 and frame.mode==BEFORE_KICK_OFF
                            and frame.names==('null','null'),'unexpected live session')
                except Exception:
                    # Only this credential-free test uses public test diagnostics.
                    print(log.read_text(errors='replace')[-1000:])
                    raise
                docker('exec',node,'sh','-ec',
                       'for p in /proc/[0-9]*/comm; do '
                       'if [ "$(cat "$p" 2>/dev/null)" = rcssserver ]; then '
                       'pid=${p%/comm}; kill -TERM "${pid##*/}"; exit; fi; done; exit 1')
                proc.wait(timeout=10)
            collect_logs(node,path)
        banner = log.read_text(encoding='utf8',errors='replace')
        require('player (' not in banner and 'online coach (' not in banner
                and 'Kick_off' not in banner,'clients must be absent')
        require(f'rcssserver-{rules["version"]}\n' in banner, 'server version')
        seed = SEED.search(banner)
        require(seed, 'missing seed')
        audit = LogAudit(fixture,rules,simple,(),int(seed[1]),simple=simple)
        lines = iter(log_lines(path/'match.rcg'))
        require(next(lines)=='ULG6','log format')
        for name in ('server_param','player_param'):
            audit.header(name,next(lines))
        require(audit.parameters['player_param']['random_seed']==
                (TYPE_SEED if simple else int(seed[1])),'player seed')
        print('Empty isolated profile OK:', profile.name, 'cycle=0, no agents, no match')


if __name__ == '__main__':
    for profile in (RULES,SIMPLE_RULES):
        check(Path(sys.argv[1]).resolve(strict=True),profile)
