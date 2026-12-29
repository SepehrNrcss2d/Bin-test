"""Generate the public names and index pin only, never copy the private index."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from bintest.config import ROOT, read_json, require, write_json
from bintest.selection import EMPTY, LOCK, PAIR, validate_lock
from bintest.major import MANUAL, TEAM_FIELDS, presets

WORKFLOW=ROOT/'.github/workflows/isolated.yml'
MAJOR=WORKFLOW.with_name('major-test.yml')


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


def render_major(template, lock):
    body = render(template, lock, TEAM_FIELDS)
    labels = [MANUAL, *presets(lock["teams"])]
    pattern = (rf"^      preset:\n(?:        [^\n]*\n)*?        default: {MANUAL}\n"
               r"(        options: .* # major-presets)$")
    fields = list(re.finditer(pattern, body, flags=re.M))
    require(len(fields) == 1 and body.count("# major-presets") == 1, "preset marker")
    start, end = fields[0].span(1)
    block = "        options: " + json.dumps(labels, ensure_ascii=False) + " # major-presets"
    return body[:start] + block + body[end:]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group()
    source.add_argument("--reviewed-index", type=Path)
    source.add_argument("--refresh-presets", action="store_true")
    args = p.parse_args()
    lock = projection(args.reviewed_index.read_bytes()) if args.reviewed_index else read_json(LOCK)
    pair, major = WORKFLOW.read_text(encoding="utf8"), MAJOR.read_text(encoding="utf8")
    new_pair, new_major = render(pair, lock), render_major(major, lock)
    if args.reviewed_index:
        write_json(LOCK, lock)
        WORKFLOW.write_text(new_pair, encoding="utf8")
    else:
        require(pair == new_pair, "selection and workflow differ")
    if args.reviewed_index or args.refresh_presets:
        MAJOR.write_text(new_major, encoding="utf8")
    else:
        require(major == new_major, "Major Test and selections differ")
