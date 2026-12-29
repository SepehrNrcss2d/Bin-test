"""Non-sensitive tests only. Never fetch a real package or call the simulator."""
from pathlib import Path
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch

from bintest.config import ConfigError, REPO, read_json
from bintest.isolated import command, safe_result
from bintest.selection import (ENGINES, MODES, GROUPS, LOCK, REPORTS, make_plan,
                               options, selected_specs)
from bintest.selective import download, trusted
from tools.refresh_selection import projection

FORM=dict(mode=MODES[1],engine=ENGINES[0],selection=GROUPS[0],report=REPORTS[0],
          first='MyTD01',second='MyTD02S',games='2',series='1',parallel='4',
          half_time='300',swap='true',knockout='false')


def fake_archive():
    store={}
    rows={}
    for i,name in enumerate(('Test1','Test2','Test3'),1):
        data=('dummy-'+name).encode()
        parts=[]
        for part in (data[:4],data[4:]):
            sha=hashlib.sha1(b'blob %d\0'%len(part)+part).hexdigest()
            store[sha]=part
            parts.append(dict(bytes=len(part),sha256=hashlib.sha256(part).hexdigest(),blob=sha))
        rows['test'+str(i)]=dict(name='TD',label=name,group='td',root=name,bytes=len(data),
                                 sha256=hashlib.sha256(data).hexdigest(),parts=parts)
    raw=json.dumps(dict(schema=1,teams=rows)).encode()
    lock=projection(raw)
    store[lock['index']]=raw
    return lock,store


class SelectiveTests(unittest.TestCase):
    def test_owner_only_no_forks_no_rerun(self):
        env=dict(GITHUB_REPOSITORY=REPO,GITHUB_REPOSITORY_ID='1510666926',
                 GITHUB_REPOSITORY_OWNER_ID='339648381',GITHUB_ACTOR_ID='339648381',
                 GITHUB_ACTOR=REPO.split('/')[0],GITHUB_TRIGGERING_ACTOR=REPO.split('/')[0],
                 GITHUB_REF='refs/heads/main',GITHUB_EVENT_NAME='workflow_dispatch',
                 GITHUB_WORKFLOW_REF=REPO+'/.github/workflows/isolated.yml@refs/heads/main',
                 GITHUB_RUN_ATTEMPT='1')
        self.assertTrue(trusted(env))
        for key in env:
            self.assertFalse(trusted(env|{key:'untrusted'}))
        for event in ('pull_request','pull_request_target','push','workflow_run'):
            self.assertFalse(trusted(env|dict(GITHUB_EVENT_NAME=event)))
        self.assertFalse(trusted(env|dict(GITHUB_RUN_ATTEMPT='2')))
        self.assertFalse(trusted(env|dict(RUNNER_DEBUG='1')))

    def test_lists_and_input_validation(self):
        ids=options(FORM)['ids']
        self.assertEqual(ids,('mytd01','mytd02s'))
        base={k:v for k,v in FORM.items() if k not in ('first','second')}
        self.assertEqual(options(base|dict(selection=GROUPS[2],home_version='MyTD01',
                                          other_version='MyTD02S'))['ids'],ids)
        self.assertEqual(options(base|dict(selection=GROUPS[1],home_version='MyTD01',
                                          rival='YuShan2026'))['ids'],('mytd01','yushan2026'))
        for invalid in (dict(first='../a'),dict(second='$(id)'),dict(second='MyTD01'),
                        dict(first='MyTD01\n'),dict(games=-1),dict(parallel='21'),
                        dict(selection=GROUPS[2]),dict(rival='Oxsy'),dict(swap='x'),
                        dict(mode=MODES[0]),dict(half_time='2'),dict(series=257)):
            with self.assertRaises(ConfigError):
                options(FORM|invalid)

    def test_fake_parts_selected_only_and_hash_failure(self):
        lock,store=fake_archive()
        opt=dict(ids=('test1','test2'))
        seen=[]
        def get(key,size):
            seen.append(key)
            return store[key]
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)/'in'
            download(opt,lock,get,d)
            self.assertEqual(set(x.name for x in d.iterdir()),{'selected.json','test1.tar.gz','test2.tar.gz'})
            self.assertEqual((d/'test1.tar.gz').read_bytes(),b'dummy-Test1')
            self.assertNotIn(list(store)[3],seen)
            self.assertEqual(len(seen),5)
            store[seen[-1]]=b'wrong'
            with self.assertRaises(ConfigError):
                download(opt,lock,get,d.parent/'bad')
            self.assertFalse((d.parent/'bad').exists())
            with self.assertRaises(ConfigError):
                download(opt,lock|{'index':'../foo'},get,d.parent/'escape')

    def test_both_engine_plans_and_no_credentials(self):
        lock,store=fake_archive()
        opt=options(FORM)|dict(ids=('test1','test2'))
        specs=selected_specs(opt,json.loads(store[lock['index']]),lock)
        for engine in ENGINES:
            plan=make_plan(opt|dict(engine=engine),specs)
            a,b=plan['matches']
            self.assertEqual((a['left'],a['right']),(b['right'],b['left']))
            self.assertNotEqual(a['name_left'],a['name_right'])
            self.assertEqual(plan['retries'],0)
            self.assertEqual(plan['memory'],'continuous')
            for match in (a,b):
                args=command('fake',specs[match['left']],'left',match,specs[match['right']])
                self.assertIn('TD_OPPONENT_DIR=/team/history',args)
                self.assertNotIn('ARCHIVE_READER',' '.join(args))
                self.assertEqual(args[-1],match['name_left'])

    def test_public_allowlist(self):
        m=dict(game=1,left='a',right='b')
        teams={'a':dict(label='A'),'b':dict(label='B')}
        stats=dict(private='canary',detail='canary',winner=None,extra_time_played=False,penalties_played=False)
        for side in ('left','right'):
            for key in ('goals','penalty_goals','regulation_goals','yellow_cards','red_cards',
                        'fouls_called','kick_commands','catch_commands'):
                stats[key+'_'+side]=0
            stats['possession_'+side+'_pct']=50.
        for detailed in (False,True):
            self.assertNotIn('canary',json.dumps(safe_result(m,stats,teams,detailed)))
        for key in ('winner','goals_left','possession_right_pct'):
            with self.assertRaises(ConfigError):
                safe_result(m,stats|{key:'canary'},teams,True)


if __name__=='__main__':
    unittest.main()
