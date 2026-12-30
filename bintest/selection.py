"""Public selection surface. No manifest paths, package digests or credentials here."""
from __future__ import annotations

import json
import os
import re
import sys
from .config import ConfigError, ROOT, ID, RULES, bounded_int, read_json, require, load_catalog
from .planning import MAX_CONTINUOUS, as_boolean, build_plan
from .simple import simple_plan

LOCK = ROOT / 'teams/selection.json'
MODES = ('کنترل بدون مسابقه', 'اجرای مسابقه')
ENGINES = ('استاندارد ۲۰۲۶','تست ساده')
REPORTS = ('نتیجه و آمار','فقط نتیجه')
GROUPS = ('فهرست مشترک','نسخه و حریف','دو نسخه')
EMPTY = 'انتخاب نشده'
LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9 _+-]{0,62}')
PAIR = ('first', 'second')
LEGACY_PAIRS = {GROUPS[1]: ('home_version', 'rival'),
                GROUPS[2]: ('home_version', 'other_version')}
LEGACY_FIELDS = frozenset(k for pair in LEGACY_PAIRS.values() for k in pair)
FIELDS = {'mode', 'engine', 'report', 'selection', 'games', 'series', 'parallel',
          'swap', 'knockout', 'half_time', *PAIR, *LEGACY_FIELDS}


class FormError(ConfigError):
    """Public messages must use fixed text, never raw event data."""


def check_input(ok, message):
    if not ok:
        raise FormError(message)


def validate_lock(lock):
    require(re.fullmatch('[a-f0-9]{40}',lock['index']) and
            re.fullmatch('[a-f0-9]{64}',lock['digest']), 'bad index pin')
    teams = lock['teams']
    require(teams and len({row['label'] for row in teams.values()})==len(teams),'duplicate name')
    for key,row in teams.items():
        require(ID.fullmatch(key) and set(row)=={'label','group'} and LABEL.fullmatch(row['label'])
                and row['group'] in ('td','official'), 'bad public selection')


def team_ids(values, teams):
    group = values.get('selection')
    check_input(group in GROUPS, 'محدودیت ترکیب تیم‌ها را از فهرست فرم انتخاب کنید.')
    # All three modes now use the same two fields. Archived grouped events
    # remain readable, but a second source of team choices is never ignored.
    def filled(key):
        return values.get(key, EMPTY) not in ('', EMPTY)

    pair = PAIR
    if any(filled(key) for key in LEGACY_FIELDS):
        check_input(not any(filled(key) for key in PAIR),
                    'فیلدهای فرم قدیمی و جدید با هم ارسال شده‌اند. فرم را دوباره باز کنید و فقط دو تیم را انتخاب کنید.')
        pair = LEGACY_PAIRS.get(group)
        check_input(pair and not any(filled(k) for k in LEGACY_FIELDS.difference(pair)),
                    'فیلدهای دسته‌بندی با روش انتخاب سازگار نیستند. در فرم جدید فقط تیم اول و دوم را تعیین کنید.')
    by_label = {row['label']: key for key, row in teams.items()}

    def resolve(field, title):
        check_input(field in values, f'فیلد «{title}» به برنامه نرسید. از Run workflow روی main فرم تازه باز کنید.')
        check_input(filled(field), f'«{title}» انتخاب نشده است. نام تیم را از فهرست انتخاب کنید.')
        label = values[field]
        check_input(isinstance(label, str) and label in by_label,
                    f'نام «{title}» در فهرست مجاز نیست. فرم را تازه کنید و نام را از فهرست انتخاب کنید.')
        return by_label[label]

    a = resolve(pair[0], 'تیم اول')
    b = resolve(pair[1], 'تیم دوم')
    check_input(a != b, 'دو تیم یکسان هستند. برای تیم دوم نام دیگری را انتخاب کنید.')
    kinds = (teams[a]['group'], teams[b]['group'])
    check_input('td' in kinds, 'برای دو حریف رسمی از «اجرای دستی» یا «تست ساده» استفاده کنید. این فرم حداقل یک MyTD می‌خواهد.')
    if group == GROUPS[1]:
        check_input(kinds == ('td', 'official'),
                    'در «نسخه و حریف»، تیم اول باید MyTD و تیم دوم حریف رسمی باشد. برای ترتیب معکوس «فهرست مشترک» را انتخاب کنید.')
    if group == GROUPS[2]:
        check_input(kinds == ('td', 'td'), 'در «دو نسخه» باید دو MyTD متفاوت انتخاب کنید.')
    return a, b


def options(values):
    check_input(isinstance(values, dict) and not set(values).difference(FIELDS),
                'ساختار ورودی ناشناخته است. فرم جدید را روی main باز کنید.')
    lock = read_json(LOCK)
    validate_lock(lock)
    teams = lock['teams']
    ids = team_ids(values, teams)
    check_input(values.get('mode') in MODES, 'نوع اجرا را از فهرست انتخاب کنید.')
    check_input(values.get('engine') in ENGINES, 'موتور را از فهرست انتخاب کنید.')
    check_input(values.get('report') in REPORTS, 'نوع خروجی را از فهرست انتخاب کنید.')
    result = dict(ids=ids, mode=values['mode'], engine=values['engine'], report=values['report'])
    for field, title, maximum in [('games', 'تعداد بازی', 1024), ('series', 'تعداد سری', 256),
                                  ('parallel', 'سقف اجرای هم‌زمان', 20), ('half_time', 'طول نیمه', 32767)]:
        try:
            result['half' if field == 'half_time' else field] = bounded_int(values.get(field), field, 1, maximum)
        except ConfigError:
            raise FormError(f'{title} باید عدد صحیح بین 1 و {maximum} باشد.') from None
    for field, title in [('swap', 'تعویض سمت'), ('knockout', 'وقت اضافه و پنالتی')]:
        try:
            result[field] = as_boolean(values.get(field), field)
        except ConfigError:
            raise FormError(f'گزینهٔ «{title}» را روشن یا خاموش کنید.') from None
    simple = result['engine']==ENGINES[1]
    check_input(not (simple and result['knockout']), 'برای تست ساده، وقت اضافه و پنالتی را خاموش کنید.')
    check_input(simple or result['half']==300, 'در حالت استاندارد، طول نیمه را روی ۳۰۰ ثانیه بگذارید.')
    if result['mode']==MODES[0]:
        check_input(result['series']==result['games']==1, 'برای کنترل بدون مسابقه، تعداد سری و بازی در هر سری را هر دو ۱ بگذارید.')
    check_input(simple or result['games'] <= MAX_CONTINUOUS,
                f'در موتور استاندارد حداکثر {MAX_CONTINUOUS} بازی متوالی در هر سری مجاز است.')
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
    check_input(opt['games']*(rules['startup_timeout']+rules['match_timeout']+45) <= 330*60,
                'زمان سری از ظرفیت اجرا بیشتر است. تعداد بازی یا طول نیمهٔ تست ساده را کاهش دهید.')
    plan.update(retention=14,logs='summary')
    return plan


def official_spec(key, label, catalog, row=None):
    """Use the same identity and launch contract for planning and preparation."""
    if key == 'cyrusofficial':
        # Source build kept in the archive, outside the public competition release.
        # The digest comes from the authenticated index, never from dispatch.
        root = 'CyrusOfficial'
        require(label == root and key not in catalog, 'archive identity')
        if row is not None:
            require(row['name'] == root and row['root'] == root
                    and re.fullmatch('[a-f0-9]{64}', row['sha256']), 'archive pin')
        return dict(label=root, name=root, workdir=root, start=root+'/start',
                    launcher='robocup_player', args=[], libraries=[root+'/lib'],
                    executables=[root+'/sample_player', root+'/sample_coach'],
                    sha256=row['sha256'] if row is not None else '0'*64)

    require(key in catalog, 'unknown official team')
    spec = catalog[key]
    require(spec['label'] == label and spec['launcher'] == 'robocup_player', 'catalog drift')
    if row is not None:
        require(spec['sha256'] == row['sha256'] and spec['name'] == row['name'], 'official pin')
    return spec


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
            specs[key] = official_spec(key, label, official, row)
    if all(s['launcher']=='team_client' for s in specs.values()):
        for spec in specs.values():
            spec['name']=spec['label']
    return specs


def event_options():
    event = read_json(os.environ['GITHUB_EVENT_PATH'])
    check_input(isinstance(event, dict) and 'inputs' in event, 'ورودی اجرای دستی دریافت نشد. فرم را از روی main اجرا کنید.')
    return options(event['inputs'])


def main():
    try:
        opt = event_options()
    except FormError as exc:
        print(f'::error title=ورودی فرم::{exc}', file=sys.stderr)
        return 1
    except (OSError, KeyError, TypeError, ValueError):
        print('::error title=بررسی فرم::رویداد، فهرست تیم‌ها یا برنامهٔ اجرا معتبر نیست. نسخهٔ فرم و فهرست را بررسی کنید.', file=sys.stderr)
        return 1
    # Only public, validated IDs, fixed choices and bounded integers are shown
    # before the owner reviews the deployment. Never dump the dispatch payload.
    a, b = opt['ids']
    parallel = min(opt['series'], opt['parallel'])
    detail = ('هیچ بازی آغاز نمی‌شود.' if opt['mode'] == MODES[0] else
              f"{opt['series']} سری × {opt['games']} بازی، سقف هم‌زمانی {parallel}")
    preview = f"{opt['mode']} · {a} / {b} · {opt['engine']} · {detail}"
    print(preview)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf8') as summary:
            print(preview, file=summary)
    with open(os.environ['GITHUB_OUTPUT'],'a') as out:
        print('matrix='+json.dumps({'series':list(range(1,opt['series']+1))}),file=out)
        print('parallel='+str(parallel),file=out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
