#!/usr/bin/env python3
"""PreToolUse(Read): refuse the FIRST whole-file read of a large text file.
Second attempt on the same file in the same session passes, so nothing is ever blocked for good.
Main session only (owner 2026-11-26): in subagents every refusal was edit bookkeeping and 10 of 13 read the whole file anyway.
Cheap (review 11-27 #16): the seen-state is checked before the file is touched; counting stops at the limit; a file
over BYTE_LIMIT counts as large whatever its line count (one huge line costs as much as many)."""
import json, os, sys, hashlib
os.umask(0o077)   # the seen-list holds file paths: owner-only
LIMIT, BYTE_LIMIT = 400, 400_000
SKIP_EXT = {'.png','.jpg','.jpeg','.gif','.webp','.bmp','.pdf','.ipynb','.svg','.ico'}

def size_check(p):
    """(is_large, description)."""
    sz = os.path.getsize(p)
    if sz > BYTE_LIMIT: return True, f'{sz:,} bytes'
    n, last = 0, b'\n'
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 16), b''):
            n += chunk.count(b'\n'); last = chunk[-1:]
            if n > LIMIT: return True, f'more than {LIMIT} lines'
    if last != b'\n': n += 1                          # a final line without a newline is still a line
    return (True, f'more than {LIMIT} lines') if n > LIMIT else (False, '')

try:
    d = json.load(sys.stdin)
    if d.get('agent_id'): sys.exit(0)
    ti = d.get('tool_input') or {}
    p = ti.get('file_path') or ''
    if not p or ti.get('offset') or ti.get('limit') or ti.get('pages'): sys.exit(0)
    if os.path.splitext(p)[1].lower() in SKIP_EXT: sys.exit(0)
    key = f"{d.get('session_id','')}:main"
    st = os.path.expanduser('~/.claude/hooks/state/read-guard-' + hashlib.sha1(key.encode()).hexdigest()[:16])
    seen = set(open(st).read().split('\n')) if os.path.exists(st) else set()
    if p in seen: sys.exit(0)                       # retry of a refused read: pass without touching the file again
    if not os.path.isfile(p): sys.exit(0)
    big, what = size_check(p)
    if not big: sys.exit(0)
    os.makedirs(os.path.dirname(st), mode=0o700, exist_ok=True)
    with open(st, 'a') as f: f.write(p + '\n')
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"{p} has {what}. Grep for what you need first, then Read with offset/limit. "
        f"If you genuinely need the whole file, repeat the same Read and it will go through."}}))
except Exception:
    sys.exit(0)
