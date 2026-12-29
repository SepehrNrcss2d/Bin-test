"""Generate the public names and index pin only, never copy the private index."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from bintest.config import ROOT, read_json, require, write_json
from bintest.selection import EMPTY, LOCK, PAIR, validate_lock
from bintest.major import MANUAL, SLOTS, TEAM_FIELDS, presets

WORKFLOW=ROOT/'.github/workflows/isolated.yml'
MAJOR=WORKFLOW.with_name('major-test.yml')
WIN_RATE=WORKFLOW.with_name('win-rate-test.yml')


def projection(raw):
    obj=json.loads(raw)
    require(obj['schema']==1,'schema')
    lock = dict(index=hashlib.sha1(b'blob %d\0'%len(raw)+raw).hexdigest(),
                digest=hashlib.sha256(raw).hexdigest(),
                teams={k:{'group':v['group'],'label':v['label']} for k,v in obj['teams'].items()})
    validate_lock(lock)
    return lock


def render(template,lock,fields=PAIR):
    validate_lock(lock)
    labels = [EMPTY] + [v['label'] for group in ('td', 'official')
                        for v in lock['teams'].values() if v['group'] == group]
    block = '        options: ' + json.dumps(labels, ensure_ascii=False) + ' # choices-all'
    # Keep both fields in sync and reject a misplaced marker or a real team
    # as a default. Only the marked lists may be rewritten.
    require(template.count('# choices-') == len(fields), 'workflow selection markers')
    for field in fields:
        pattern = (rf'^      {field}:\n(?:        [^\n]*\n)*?'
                   rf'        default: {EMPTY}\n(        options: .* # choices-all)$')
        matches = list(re.finditer(pattern, template, flags=re.M))
        require(len(matches) == 1, 'missing team list or unsafe default')
        start, end = matches[0].span(1)
        template = template[:start] + block + template[end:]
    return template


def major_title(teams):
    # run-name is resolved before any job. Materialize reviewed presets here.
    # Team labels and preset names are allowlisted before interpolation.
    groups = presets(teams)
    require(len({s.casefold() for s in groups}) == len(groups), "ambiguous preset")
    saved = []
    for name, ids in groups.items():
        labels = ", ".join(teams[k]["label"] for k in ids)
        saved.append(f"inputs.preset == '{name}' && '{labels}'")
    filled, slots = [], []
    for slot in SLOTS:
        value = f"inputs.{slot}"
        present = f"({value} && {value} != '{EMPTY}')"
        # A leading comma only when another nonempty slot precedes this one.
        item = value if not filled else (
            f"(({ ' || '.join(filled) }) && format(', {{0}}', {value}) || {value})")
        slots.append(f"({present} && {item} || '')")
        filled.append(present)
    manual = "format('{0}{1}{2}{3}{4}', " + ", ".join(slots) + ")"
    opponents = " || ".join([*saved, manual])
    require(len(opponents) < 20000, "preset titles too long")
    return ("run-name: Major Test · ${{ inputs.main_team }} vs ${{ " + opponents
            + " }} · ${{ inputs.engine == 'استاندارد ۲۰۲۶' && 'Standard 2026' || 'Simple' }}"
            + "${{ inputs.mode == 'کنترل بدون مسابقه' && ' · کنترل بدون مسابقه' || '' }}")


def render_major(template, lock):
    body = render(template, lock, TEAM_FIELDS)
    labels = [MANUAL, *presets(lock["teams"])]
    pattern = (rf"^      preset:\n(?:        [^\n]*\n)*?        default: {MANUAL}\n"
               r"(        options: .* # major-presets)$")
    fields = list(re.finditer(pattern, body, flags=re.M))
    require(len(fields) == 1 and body.count("# major-presets") == 1, "preset marker")
    start, end = fields[0].span(1)
    block = "        options: " + json.dumps(labels, ensure_ascii=False) + " # major-presets"
    body = body[:start] + block + body[end:]
    require(body.count("run-name:") == 1, "Major Test title")
    return re.sub(r"^run-name: .*$", lambda _: major_title(lock["teams"]), body, flags=re.M)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group()
    source.add_argument("--reviewed-index", type=Path)
    source.add_argument("--refresh-presets", action="store_true")
    args = p.parse_args()
    lock = projection(args.reviewed_index.read_bytes()) if args.reviewed_index else read_json(LOCK)
    pair, major = WORKFLOW.read_text(encoding="utf8"), MAJOR.read_text(encoding="utf8")
    new_pair, new_major = render(pair, lock), render_major(major, lock)
    win = WIN_RATE.read_text(encoding="utf8")
    new_win = render(win, lock)
    if args.reviewed_index:
        write_json(LOCK, lock)
        WORKFLOW.write_text(new_pair, encoding="utf8")
        WIN_RATE.write_text(new_win, encoding="utf8")
    else:
        require(pair == new_pair, "selection and workflow differ")
        require(win == new_win, "Win Rate Test and selection differ")
    if args.reviewed_index or args.refresh_presets:
        MAJOR.write_text(new_major, encoding="utf8")
    else:
        require(major == new_major, "Major Test and selections differ")
