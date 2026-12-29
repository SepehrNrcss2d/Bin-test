"""A server and two client sandboxes. Nothing is attached to a host bridge."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

from .config import ConfigError, require
from .isolation import docker

IMAGE = 'bintest-isolated:1'
SIDES = ('left','right')
SERVERS = {'left':'10.87.0.1','right':'10.87.0.5'}
CLIENTS = {'left':'10.87.0.2','right':'10.87.0.6'}


def cleanup(label):
    require(label.startswith('bin-') and label[4:].isalnum(), 'bad sandbox id')
    ids = docker('ps','-aq','--filter','label=bintest.secure='+label).split()
    if ids:
        docker('rm','-f','--volumes',*ids)


def spawn(image, label, directory, server=False):
    # No host paths other than one private working tree or the server runtime.
    mount = f'type=bind,src={directory},dst=' + ('/opt/rcssserver,readonly' if server else '/team')
    return docker('run','--detach','--init','--pull=never','--network=none',
                  '--read-only','--cap-drop=ALL','--security-opt=no-new-privileges',
                  '--user', f'{os.getuid()}:{os.getgid()}', '--pids-limit=192',
                  '--memory=4g', '--ulimit', 'core=0', '--log-driver=none',
                  '--sysctl=net.ipv4.ip_forward=0','--sysctl=net.ipv6.conf.all.disable_ipv6=1',
                  '--tmpfs','/tmp:rw,nodev,nosuid,noexec,mode=1777,size=768m',
                  '--mount',mount,'--label','bintest.secure='+label,image,'sleep','infinity')


def target(container):
    pid = int(docker('inspect','--format','{{.State.Pid}}',container))
    require(pid > 1, 'inactive sandbox')
    return pid


def net(pid, *args):
    # Only network namespace is entered, with trusted utilities from the runner.
    subprocess.run(['sudo','-n','nsenter','-t',str(pid),'-n','--',*args],
                   check=True, capture_output=True, timeout=15)


def connect(nodes):
    # Create both ends inside isolated network namespaces. Never add a
    # route, a port mapping or a firewall rule on the runner itself.
    pids = {s:target(c) for s,c in nodes.items()}
    require(len(set(pids.values())) == 3, 'shared init')
    server = pids['server']
    for pid in pids.values():
        for chain in ('FORWARD','INPUT','OUTPUT'):
            net(pid,'iptables','-P',chain,'DROP')
        for chain,direction in (('INPUT','-i'),('OUTPUT','-o')):
            net(pid,'iptables','-A',chain,direction,'lo','-j','ACCEPT')
    for s in SIDES:
        client = pids[s]
        net(server,'ip','link','add',s,'type','veth','peer','name','game','netns',str(client))
        for pid,dev,src,peer in ((server,s,SERVERS[s],CLIENTS[s]),
                                 (client,'game',CLIENTS[s],SERVERS[s])):
            net(pid,'ip','addr','add',src+'/30','dev',dev)
            net(pid,'ip','link','set',dev,'up')
            for chain,flag,local,remote in (('INPUT','-i',peer,src),('OUTPUT','-o',src,peer)):
                opts = ['iptables','-A',chain,flag,dev,'-s',local,'-d',remote]
                # Initial player and online coach sockets, then Linux ephemeral
                # per-client ports. No offline trainer or host DNS.
                port_flag = '--dports' if remote == SERVERS[s] else '--sports'
                net(pid,*opts,'-p','udp','-m','multiport',port_flag,
                    '6000,6002,32768:60999','-j','ACCEPT')
                # The official HELIOS launcher pings its server once.
                net(pid,*opts,'-p','icmp','--icmp-type',
                    'echo-request' if remote == SERVERS[s] else 'echo-reply','-j','ACCEPT')


@contextmanager
def sandboxes(server_dir, teams, label):
    require(set(teams)==set(SIDES) and len({p.resolve() for p in teams.values()})==2,'team roots')
    image = docker('image','inspect','--format','{{.Id}}',IMAGE)
    try:
        nodes = {'server':spawn(image,label,server_dir,True)}
        nodes.update({s:spawn(image,label,teams[s]) for s in SIDES})
        connect(nodes)
        yield nodes
    finally:
        cleanup(label)


PROBE = """
import os, socket, sys, pathlib
assert os.geteuid() and not any('TOKEN' in k or 'SECRET' in k for k in os.environ)
assert not os.path.exists('/var/run/docker.sock')
assert '00000000' not in [x.split()[1] for x in open('/proc/net/route') if x.strip()]
assert int(open('/proc/sys/net/ipv4/ip_forward').read()) == 0
assert all(x.split()[1].strip('0') == '' for x in open('/proc/self/status') if x.startswith('CapEff:'))
assert not os.path.exists('/outside')
if sys.argv[1]=='server':
    assert not os.path.exists('/team')
    assert pathlib.Path('/opt/rcssserver/server').is_file()
else:
    assert not os.path.exists('/opt/rcssserver')
    assert os.listdir('/team') == [sys.argv[1]]
    sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
    for addr in [sys.argv[2], '192.0.2.1']:
        try: sock.connect((addr,6000))
        except OSError: pass
        else: raise RuntimeError('unexpected network route')
"""


def smoke():
    label='bin-'+uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as work:
        root=Path(work)
        for tag in (*SIDES,'server'):
            (root/tag).mkdir()
            (root/tag/tag).touch()
        with sandboxes(root/'server',{s:root/s for s in SIDES},label) as nodes:
            for tag,node in nodes.items():
                docker('exec',node,'python3','-I','-c',PROBE,tag,
                       CLIENTS['right' if tag=='left' else 'left'])
            # Receive one synthetic datagram from each sandbox and reply from
            # an ephemeral port as rcssserver does. No client or match is run.
            docker('exec','-d',nodes['server'],'python3','-I','-c',"""
import socket,pathlib
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
s.bind(('',6000))
pathlib.Path('/tmp/ready').touch()
for _ in range(2):
    msg,addr=s.recvfrom(4)
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as t: t.sendto(msg,addr)
""")
            docker('exec',nodes['server'],'sh','-ec','until test -f /tmp/ready; do sleep .05; done')
            for s in SIDES:
                docker('exec',nodes[s],'python3','-I','-c',"""
import socket,sys
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
s.settimeout(3)
s.sendto(b'ping',(sys.argv[1],6000))
msg,addr=s.recvfrom(16)
assert msg==b'ping' and addr[0]==sys.argv[1] and addr[1]!=6000
""",SERVERS[s])
    require(not docker('ps','-aq','--filter','label=bintest.secure='+label),'cleanup')
    print('PASS: isolated mounts, users, networks, UDP replies and cleanup. No team loaded.')


if __name__ == '__main__':
    smoke()
