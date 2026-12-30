"""Non-sensitive tests only. Never fetch a real package or call the simulator."""
from pathlib import Path
import hashlib
import io
import os
import json
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from bintest.config import ConfigError, REPO, read_json, write_json
from bintest.isolated import command, safe_result, run
from bintest.selection import (EMPTY, ENGINES, MODES, GROUPS, LOCK, REPORTS, make_plan,
                               options, selected_specs, team_ids)
from bintest.selective import ARCHIVE_ID, OWNER_ID, NoRedirect, download, github_reader, trusted
from tools.check_selection import check_download
from tools.refresh_selection import WORKFLOW, projection, render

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
                        dict(selection=GROUPS[1]),dict(rival='Oxsy'),dict(swap='x'),
                        dict(mode=MODES[0]),dict(half_time='2'),dict(series=257)):
            with self.assertRaises(ConfigError):
                options(FORM|invalid)

    def test_dispatch_defaults_and_generated_lists(self):
        body = WORKFLOW.read_text(encoding='utf8')
        lock = read_json(LOCK)
        self.assertEqual(render(body, lock), body)
        self.assertEqual(body.count(' # choices-all'), 2)
        for field in ('home_version', 'other_version', 'rival'):
            self.assertNotIn(f'\n      {field}:', body)
        teams = lock['teams']
        expected = [EMPTY] + [v['label'] for group in ('td','official')
                              for v in teams.values() if v['group'] == group]
        for line in body.splitlines():
            if line.endswith(' # choices-all'):
                self.assertEqual(json.loads(line.split('options: ')[1].split(' #')[0]), expected)
        with self.assertRaises(ConfigError):
            render(body.replace('default: '+EMPTY, 'default: MyTD01', 1), lock)
        with self.assertRaises(ConfigError):
            render(body.replace('# choices-all', '', 1), lock)
        fresh = dict(lock, teams=teams | {'sample': dict(label='Example', group='td')})
        added = render(body, fresh)
        self.assertEqual(added.count('"Example"'), 2)
        self.assertLess(added.index('"Example"'), added.index('"YuShan2026"'))
        self.assertEqual(render(added, lock), body)

    def test_dispatch_command_uses_real_defaults_without_raw_input_logging(self):
        body = WORKFLOW.read_text(encoding='utf8').split('\npermissions:')[0]
        defaults = dict(re.findall(r'^      (\w+):\n(?:        [^\n]*\n)*?        default: (.+)$',
                                   body, re.M))
        self.assertEqual(defaults, FORM | dict(first=EMPTY, second=EMPTY, mode=MODES[0], games='1'))
        with tempfile.TemporaryDirectory() as tmp:
            event, output, summary = [Path(tmp)/p for p in ('event.json','output','summary')]
            def dispatch(**updates):
                write_json(event, {'inputs':defaults | updates})
                output.write_text('')
                summary.write_text('')
                return subprocess.run([sys.executable, '-m', 'bintest.selection'],
                    cwd=WORKFLOW.parents[2], env=dict(GITHUB_EVENT_PATH=str(event),
                    GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary)),
                    capture_output=True, text=True, timeout=15)
            for method, first, second, ids in [
                (GROUPS[0], 'MyTD01', 'YuShan2026', 'mytd01 / yushan2026'),
                (GROUPS[1], 'MyTD01', 'YuShan2026', 'mytd01 / yushan2026'),
                (GROUPS[2], 'MyTD01', 'MyTD02S', 'mytd01 / mytd02s'),
                (GROUPS[0], 'Titas da Robotica', 'MyTD01', 'titasdarobotica / mytd01'),
            ]:
                p = dispatch(first=first, second=second, selection=method)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(ids, summary.read_text())
                self.assertIn(MODES[0], summary.read_text())
                self.assertEqual(output.read_text().splitlines(), ['matrix={"series": [1]}', 'parallel=1'])
            p = dispatch(first='MyTD01', second='YuShan2026', mode=MODES[1], engine=ENGINES[1],
                         games='2', series='3', parallel='2', swap='false')
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(output.read_text().splitlines(), ['matrix={"series": [1, 2, 3]}', 'parallel=2'])
            for fields, hint in [({}, 'تیم اول'), (dict(first='MyTD01'), 'تیم دوم'),
                                 (dict(first='MyTD01',second='MyTD01'),'یکسان'),
                                 (dict(first='MyTD01',second='canary\n::warning::test'),'مجاز')]:
                p = dispatch(**fields)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(hint, p.stderr)
                self.assertNotIn('Traceback', p.stderr)
                self.assertNotIn('canary', p.stdout+p.stderr)
                self.assertEqual(output.read_text()+summary.read_text(), '')

    def test_reject_ambiguous_pairs_and_category_mismatches(self):
        mixed = FORM | dict(second='YuShan2026')
        with self.assertRaisesRegex(ConfigError, 'به برنامه نرسید'):
            options({key:value for key,value in mixed.items() if key != 'second'})
        self.assertEqual(options(mixed | dict(home_version=EMPTY,other_version=EMPTY,
                         rival=EMPTY))['ids'], ('mytd01','yushan2026'))
        self.assertEqual(options(mixed | dict(selection=GROUPS[1]))['ids'], ('mytd01','yushan2026'))
        self.assertEqual(options(FORM | dict(selection=GROUPS[2]))['ids'], ('mytd01','mytd02s'))
        for bad in [dict(first=''),dict(second=None),dict(first=[]),dict(second='yushan2026'),
                    dict(first='YuShan2026',second='MyTD01',selection=GROUPS[1]),
                    dict(selection=GROUPS[2]),dict(selection='unknown'),dict(first='Oxsy'),
                    dict(home_version='MyTD01'),dict(rival='YuShan2026'),dict(other_version='MyTD01S'),
                    dict(unknown_field='MyTD01'),dict(mode=''),dict(engine=''),dict(report=''),
                    dict(first=EMPTY,second=EMPTY,home_version='MyTD01',rival='YuShan2026'),
                    dict(first=EMPTY,second=EMPTY,selection=GROUPS[1],home_version='MyTD01',
                         rival='YuShan2026',other_version='MyTD02A')]:
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                options(mixed | bad)

    def test_every_ordered_pair_against_the_category_rules(self):
        teams = read_json(LOCK)['teams']
        allowed = {GROUPS[0]: {('td','td'), ('td','official'), ('official','td')},
                   GROUPS[1]: {('td','official')}, GROUPS[2]: {('td','td')}}
        for group, kinds in allowed.items():
            for a, first in teams.items():
                for b, second in teams.items():
                    values = dict(selection=group, first=first['label'], second=second['label'])
                    if a != b and (first['group'],second['group']) in kinds:
                        self.assertEqual(team_ids(values, teams), (a,b))
                    else:
                        with self.assertRaises(ConfigError):
                            team_ids(values, teams)

    def test_nt_and_cyrus_archive_launch_contract(self):
        from bintest import major, win_rate
        from bintest.isolated import layout

        lock = read_json(LOCK)
        rows = dict.fromkeys(lock['teams'])
        for key in ('mytd02n', 'mytd02t', 'cyrusofficial'):
            row = lock['teams'][key]
            name = row['label'] if key == 'cyrusofficial' else 'TD'
            rows[key] = dict(row, name=name, root=row['label'], sha256='d'*64)
        index = dict(schema=1, teams=rows)
        for engine in ENGINES:
            for first, second in [('MyTD02N', 'MyTD02T'), ('MyTD02N', 'CyrusOfficial'),
                                  ('CyrusOfficial', 'MyTD02T')]:
                opt = options(FORM | dict(first=first, second=second, engine=engine))
                specs = selected_specs(opt, index, lock)
                plan = make_plan(opt, specs)
                self.assertEqual(len(plan['matches']), 2)
                for m in plan['matches']:
                    self.assertNotEqual(m['name_left'], m['name_right'])
                    for side in ('left','right'):
                        key = m[side]
                        s = specs[key]
                        name = m['name_'+side]
                        if key == 'cyrusofficial':
                            self.assertEqual((name, s['launcher']), ('CyrusOfficial','robocup_player'))
                            self.assertEqual(layout(s)[-1], 'CyrusOfficial/start')
                            args = command('node',s,side,m,{})
                            self.assertEqual((args[-3], args[-1]), ('./start','.'))
                        else:
                            self.assertEqual(name, 'TD' if 'cyrusofficial' in specs else s['label'])
                req = major.parse(dict(main_team=first, opponent_1=second, mode=MODES[0],
                                       engine=engine, games='1'))
                self.assertEqual(set(major.preview_specs(req,0)),set(specs))
                for profile, (profile_engine, games) in win_rate.PROFILES.items():
                    if engine != profile_engine:
                        continue
                    req = win_rate.parse(dict(first=first, second=second, mode=MODES[0], profile=profile))
                    plan = win_rate.schedule(req,win_rate.seeds(req),specs)
                    self.assertEqual(len(plan['matches']), games)
        for field in ('root','name','sha256'):
            bad = dict(rows, cyrusofficial=rows['cyrusofficial'] | {field:'unexpected'})
            with self.assertRaises(ConfigError):
                selected_specs(opt, dict(index, teams=bad), lock)

    def test_archive_check_stops_before_server_or_teams(self):
        with tempfile.TemporaryDirectory() as tmp:
            opt = options(FORM | dict(mode=MODES[0], games='1', second='YuShan2026'))
            write_json(Path(tmp)/'isolated-input'/'selected.json', {k:{} for k in opt['ids']})
            with (patch.dict(os.environ, dict(RUNNER_TEMP=tmp), clear=True),
                  patch('bintest.isolated.trusted', return_value=True),
                  patch('bintest.isolated.event_options', return_value=opt),
                  patch('bintest.isolated.prepare', return_value={}) as prepare,
                  patch('bintest.isolated.play') as play, patch('bintest.isolated.publish') as publish,
                  patch('bintest.isolated.make_plan', return_value={}), patch('builtins.print')):
                run()
                prepare.assert_called_once()
                self.assertFalse(prepare.call_args.args[2].exists())
                play.assert_not_called()
                publish.assert_not_called()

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

    def test_reject_wrong_repository_and_redirect(self):
        origin = dict(id=ARCHIVE_ID, private=True, visibility='private',
                      owner=dict(id=OWNER_ID, login=REPO.split('/')[0]),
                      full_name=REPO.split('/')[0]+'/Fixture')
        self.assertIsNone(NoRedirect().redirect_request(None,None,0,None,None,None))
        def fake_open(req,timeout):
            data=io.BytesIO(json.dumps(meta).encode())
            data.status=200
            data.geturl=lambda:req.full_url
            return data
        with patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect=fake_open
            # Dummy non-credential, network transport replaced above.
            sample='github'+'_pat'+'_test'
            for change in (dict(private=False),dict(id=0),dict(visibility='public'),
                           dict(owner={'id':0}),dict(full_name='../other')):
                meta=origin|change
                with self.assertRaises(ConfigError):
                    github_reader(sample)
            meta=origin
            reader=github_reader(sample)
            with self.assertRaises(ConfigError):
                reader('../file',20)

    def test_public_check_scopes_job_header_to_public_repo(self):
        body = (LOCK.parent/'catalog.json').read_bytes()
        oid = hashlib.sha1(b'blob %d\0'%len(body)+body).hexdigest()
        urls = ['https://api.github.com/repositories/1510666926',
                f'https://api.github.com/repos/{REPO}/git/blobs/{oid}']
        seen = []
        def fake_open(req,timeout):
            self.assertNotIn('PUBLIC_CHECK_TOKEN', os.environ)
            self.assertEqual(req.full_url, urls[len(seen)])
            self.assertIn('Authorization', req.unredirected_hdrs)
            self.assertNotIn('Authorization', req.headers)
            data = io.BytesIO(body if seen else json.dumps(dict(full_name=REPO,private=False)).encode())
            data.status = 200
            data.geturl = lambda: req.full_url
            seen.append(req.full_url)
            return data
        with patch.dict(os.environ, {'PUBLIC_CHECK_TOKEN':'fixture'}, clear=True), \
             patch('urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect=fake_open
            check_download()
            self.assertEqual(seen, urls)
            self.assertNotIn('PUBLIC_CHECK_TOKEN', os.environ)

    def test_series_uses_one_tree_per_identity_and_stops_on_failure(self):
        opt=options(FORM|dict(games=3))
        teams={k:dict(name=k,label=k,launcher='team_client',sha256='0'*64) for k in opt['ids']}
        def paths(opt,teams,root):
            folders={k:root/k for k in teams}
            for p in folders.values():
                p.mkdir()
            return folders
        def fake_play(server,match,plan,dirs,logs,label):
            if match['game']==1:
                for k,root in dirs.items():
                    (root/'marker').write_text(k)
                (logs/'raw').write_text('private')
                seen.append((match['left'],logs,dirs))
                return {}
            self.assertEqual(match['game'],2)
            self.assertNotEqual(seen[0][0],match['left'])
            self.assertFalse(seen[0][1].exists())
            for k,root in dirs.items():
                self.assertEqual((root/'marker').read_text(),k)
            raise ConfigError('interrupted sample')
        seen=[]
        with tempfile.TemporaryDirectory() as work:
            folder=Path(work)/'isolated-input'
            write_json(folder/'selected.json',teams)
            server=Path(work)/'runtime/rcssserver/bin/rcssserver'
            server.parent.mkdir(parents=True)
            server.touch()
            with (patch.dict(os.environ,dict(RUNNER_TEMP=work,GITHUB_RUN_ID='1',SERIES='1'),clear=True),
                  patch('bintest.isolated.trusted',return_value=True),
                  patch('bintest.isolated.event_options',return_value=opt),
                  patch('bintest.isolated.prepare',side_effect=paths),
                  patch('bintest.isolated.play',side_effect=fake_play) as play,
                  patch('bintest.isolated.safe_result',return_value={}),
                  patch('bintest.isolated.publish') as publish,
                  patch('os.umask')):
                for _ in range(2):
                    with self.assertRaisesRegex(ConfigError,'interrupted sample'):
                        run()
                    self.assertTrue(all(not p.exists() for p in seen[-1][2].values()))
                self.assertEqual(play.call_count,4)
                self.assertNotEqual(seen[0][2],seen[1][2])
                publish.assert_not_called()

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
