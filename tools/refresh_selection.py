"""Generate the public names and index pin only, never copy the private index."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from bintest.config import ROOT, read_json, require, write_json
from bintest.selection import EMPTY, LOCK, PAIR, validate_lock

WORKFLOW=ROOT/'.github/workflows/isolated.yml'


def projection(raw):
    obj=json.loads(raw)
    require(obj['schema']==1,'schema')
    lock = dict(index=hashlib.sha1(b'blob %d\0'%len(raw)+raw).hexdigest(),
                digest=hashlib.sha256(raw).hexdigest(),
                teams={k:{'group':v['group'],'label':v['label']} for k,v in obj['teams'].items()})
    validate_lock(lock)
    return lock


def render(template,lock):
    validate_lock(lock)
    labels = [EMPTY] + [v['label'] for group in ('td', 'official')
                        for v in lock['teams'].values() if v['group'] == group]
    block = '        options: ' + json.dumps(labels, ensure_ascii=False) + ' # choices-all'
    # Keep both fields in sync and reject a misplaced marker or a real team
    # as a default. Only these two lists may be rewritten.
    require(template.count('# choices-') == len(PAIR), 'workflow selection markers')
    for field in PAIR:
        pattern = (rf'^      {field}:\n(?:        [^\n]*\n)*?'
                   rf'        default: {EMPTY}\n(        options: .* # choices-all)$')
        matches = list(re.finditer(pattern, template, flags=re.M))
        require(len(matches) == 1, 'missing team list or unsafe default')
        start, end = matches[0].span(1)
        template = template[:start] + block + template[end:]
    return template


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--reviewed-index',type=Path)
    args=p.parse_args()
    lock=projection(args.reviewed_index.read_bytes()) if args.reviewed_index else read_json(LOCK)
    content=WORKFLOW.read_text(encoding='utf8')
    new=render(content,lock)
    if args.reviewed_index:
        write_json(LOCK,lock)
        WORKFLOW.write_text(new,encoding='utf8')
    else:
        require(content==new,'selection and workflow differ')
