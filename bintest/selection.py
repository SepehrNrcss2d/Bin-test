"""Public selection surface. No manifest paths, package digests or credentials here."""
from __future__ import annotations

import json
import re
from .config import ROOT, ID, RULES, bounded_int, read_json, require, load_catalog
from .planning import as_boolean, build_plan
from .simple import simple_plan

LOCK = ROOT / 'teams/selection.json'
MODES = ('کنترل بدون مسابقه', 'اجرای مسابقه')
ENGINES = ('استاندارد ۲۰۲۶','تست ساده')
REPORTS = ('نتیجه و آمار','فقط نتیجه')
GROUPS = ('فهرست مشترک','نسخه و حریف','دو نسخه')
EMPTY = 'انتخاب نشده'
LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9 _+-]{0,62}')


def validate_lock(lock):
    require(re.fullmatch('[a-f0-9]{40}',lock['index']) and
            re.fullmatch('[a-f0-9]{64}',lock['digest']), 'bad index pin')
    teams = lock['teams']
    require(teams and len({row['label'] for row in teams.values()})==len(teams),'duplicate name')
    for key,row in teams.items():
        require(ID.fullmatch(key) and set(row)=={'label','group'} and LABEL.fullmatch(row['label'])
                and row['group'] in ('td','official'), 'bad public selection')


def options(values):
    lock = read_json(LOCK)
    validate_lock(lock)
    teams = lock['teams']
    slots = {'first':None, 'second':None, 'home_version':'td', 'other_version':'td','rival':'official'}
    choice = {}
    for slot,group in slots.items():
        label = values.get(slot,EMPTY)
        if label == EMPTY:
            continue
        keys = [k for k,t in teams.items() if t['label']==label and (not group or group==t['group'])]
        require(len(keys)==1,'choose from approved list')
        choice[slot]=keys[0]
    group = values['selection']
    require(group in GROUPS,'selection type')
    pair = (('first','second'),('home_version','rival'),('home_version','other_version'))[GROUPS.index(group)]
    require(set(choice)==set(pair) and len(set(choice.values()))==2,'choose exactly two distinct teams')
    ids = tuple(choice[k] for k in pair)
    require(any(teams[k]['group']=='td' for k in ids), 'use the public forms for two official teams')
    require(values['mode'] in MODES and values['engine'] in ENGINES and values['report'] in REPORTS,'bad choice')
    result = dict(ids=ids, mode=values['mode'], engine=values['engine'], report=values['report'],
                  games=bounded_int(values['games'],'games',1,1024),
                  series=bounded_int(values['series'],'series',1,256),
                  parallel=bounded_int(values['parallel'],'parallel',1,20),
                  swap=as_boolean(values['swap'],'swap'),
                  knockout=as_boolean(values['knockout'],'knockout'),
                  half=bounded_int(values['half_time'],'half',1,32767))
    simple = result['engine']==ENGINES[1]
    require(not (simple and result['knockout']), 'knockout requires standard engine')
    require(simple or result['half']==300,'standard engine uses 300 s')
    if result['mode']==MODES[0]:
        require(result['series']==result['games']==1, 'one access check only')
    # Budget one job per independent series. Reuse the stock planner with no retries.
    preview = {k:{'label':teams[k]['label'],'name':teams[k]['label'] if teams[k]['group']=='td'
                  else 'Official','sha256':'0'*64} for k in ids}
    make_plan(result,preview)
    return result


def make_plan(opt, teams):
    a,b = opt['ids']
    if opt['engine']==ENGINES[1]:
        plan = simple_plan(dict(team_a=a,team_b=b,mode='pair',rounds=opt['games'],
                                half_time=opt['half']),teams)
        if not opt['swap']:
            for m in plan['matches']:
                m.update(left=a,right=b,name_left=teams[a]['name'],name_right=teams[b]['name'])
        plan.update(swap=opt['swap'],memory='continuous')
    else:
        plan = build_plan(dict(team_a=a,team_b=b,games=opt['games'],parallel=1,
                               retries=0,swap=opt['swap'],memory='continuous',
                               extra_time=opt['knockout'],penalties=opt['knockout']),
                          teams,read_json(RULES))
    rules = plan['rules']
    require(opt['games']*(rules['startup_timeout']+rules['match_timeout']+45) <= 330*60,
            'series exceeds runner time budget')
    plan.update(retention=14,logs='summary')
    return plan


def selected_specs(opt,index,lock):
    require(index['schema']==1 and set(index['teams'])==set(lock['teams']),'catalog drift')
    official = load_catalog(ROOT/'teams/catalog.json')
    specs = {}
    for key in opt['ids']:
        row = index['teams'][key]
        label = lock['teams'][key]['label']
        group = lock['teams'][key]['group']
        require(row['label']==label and row['group']==group,'inconsistent identity')
        if group=='td':
            require(re.fullmatch('[a-zA-Z0-9_-]{1,48}',row['root']) and
                    re.fullmatch('[a-zA-Z0-9_+-]{1,15}',label) and row['name']=='TD','unsupported adapter')
            specs[key] = dict(label=label,name='TD',workdir=row['root'],launcher='team_client',
                              sha256=row['sha256'])
        else:
            spec=official[key]
            require(spec['sha256']==row['sha256'] and spec['name']==row['name']
                    and spec['label']==label and spec['launcher']=='robocup_player','official pin')
            specs[key]=spec
    if all(s['launcher']=='team_client' for s in specs.values()):
        for spec in specs.values():
            spec['name']=spec['label']
    return specs


def event_options():
    import os
    return options(read_json(os.environ['GITHUB_EVENT_PATH'])['inputs'])


if __name__ == '__main__':
    import os
    opt=event_options()
    with open(os.environ['GITHUB_OUTPUT'],'a') as out:
        print('matrix='+json.dumps({'series':list(range(1,opt['series']+1))}),file=out)
        print('parallel='+str(min(opt['series'],opt['parallel'])),file=out)
