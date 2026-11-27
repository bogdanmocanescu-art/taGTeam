#!/usr/bin/env python3
"""PostToolUse(*). Main session: past 100k tokens (then every +50k) write a handover, suggest /clear to the user.
Subagent: no budget stop (study 2026-11-26: a 100k stop cut 8 of 13 agents short, one reported it as the model
limit). Only near its real window (80%) it is told to save a progress note and carry on. Never blocks."""
import fcntl, json, os, sys, hashlib
os.umask(0o077)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from claude_pid import handover_path, terminal_jobs, clear_verdict, format_job
FIRST, STEP = 100_000, 50_000
SAFE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'safe-to-clear.py')
BIG_WINDOW = ('opus-5', 'fable-5', 'mythos-5', 'sonnet-5', 'haiku-5', 'opus-4-6', 'opus-4-7', 'opus-4-8', 'sonnet-4-6')

def window(model, ctx=0):
    """1M for families known to have it, or once context has passed 200k (proof). Unknown -> 200k: the subagent
    note is a checkpoint, not a stop, so guessing low costs nothing; guessing high would skip it."""
    m = (model or '').lower()
    return 1_000_000 if ctx > 200_000 or any(k in m for k in BIG_WINDOW) else 200_000

try:
    d = json.load(sys.stdin)
    tp, sid, aid = d.get('transcript_path') or '', d.get('session_id') or '', d.get('agent_id')
    path = d.get('agent_transcript_path') or (
        os.path.join(os.path.dirname(tp), sid, 'subagents', f'agent-{aid}.jsonl') if aid else tp)
    if not path or not os.path.isfile(path): sys.exit(0)
    with open(path, 'rb') as f:
        f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 8_000_000)); tail = f.read().split(b'\n')
    ctx, model = 0, ''
    for line in reversed(tail):
        if b'"usage"' not in line or b'"assistant"' not in line: continue
        try: mm = json.loads(line)['message']; u = mm['usage']
        except Exception: continue
        c = u.get('input_tokens',0) + u.get('cache_creation_input_tokens',0) + u.get('cache_read_input_tokens',0)
        if not c or mm.get('model') == '<synthetic>': continue    # synthetic/zero-usage entries: keep looking back (review 11-27 #15)
        ctx, model = c, mm.get('model') or ''; break
    first, step = (int(window(model, ctx) * 0.8), 50_000) if aid else (FIRST, STEP)
    if ctx < first: sys.exit(0)
    bucket = (ctx - first) // step
    st = os.path.expanduser('~/.claude/hooks/state/ctx-' + hashlib.sha1(f'{sid}:{aid}'.encode()).hexdigest()[:16])
    os.makedirs(os.path.dirname(st), exist_ok=True)
    with open(st, 'a+') as f:                       # locked read-compare-write: parallel tool hooks nudge once (review 11-27b)
        fcntl.flock(f, fcntl.LOCK_EX); f.seek(0)
        try: last = int(f.read().strip() or -1)
        except ValueError: last = -1
        if bucket <= last: sys.exit(0)
        f.seek(0); f.truncate(); f.write(str(bucket))
    k = ctx // 1000
    msg = (f"Progress checkpoint, not a stop: context is at {k}k of this model's ~{window(model, ctx)//1000}k window. "
           f"Keep working on your brief. Before your next large step, write a short progress note into your working "
           f"notes (done, open, next step) so nothing is lost if the window fills. Do not report this as a context "
           f"limit and do not return early because of it. If you do return before the brief is finished, end with "
           f"'NOT DONE:' listing each unfinished part and its exact next step." if aid else
           f"Context is at {k}k tokens. At the next natural break, write a handover to {handover_path()} "
           f"(overwrite it; this exact file is the only one /clear loads, so write it even if you also keep a project handover). "
           f"First line: '# Handover: <topic> (written <YYYY-MM-DD HH:MM>)'. Sections, in this order: "
           f"'## Questions waiting on the owner' (every question you asked that has no answer yet, word for word, or 'none'); "
           f"'## Owner deferrals (do not re-ask)' (anything the owner said to leave for now, e.g. 'not ready yet', or 'none'); "
           f"'## Owner decisions this session'; '## Open'; '## Next step' (exact; end it with 'owner go: yes' only if the owner approved this step, else 'owner go: no'); '## Key files/paths/commands'. "
           f"Leave out work that is finished and needs nothing further, beyond one line naming it. "
           f"Then tell the user it is saved and they can run /clear: "
           f"after /clear it loads with their next message (they type 'continue' or anything). Prefer handing new work to a fresh subagent over continuing here.")
    if not aid:
        try:
            jobs, ok = terminal_jobs(current_tp=tp); safe = clear_verdict(jobs, ok)
            if jobs: msg += (" In the handover, list this live background work with its IDs (it survives /clear and "
                             "reports in the new session): " + "; ".join(format_job(j) for j in jobs) + ".")
            if safe is None: msg += (f" Background work could not be checked: run {SAFE} before "
                                       "telling the user /clear is safe.")
        except Exception:
            msg += f" Background work could not be checked: run {SAFE} before telling the user /clear is safe."
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}))
except Exception:
    sys.exit(0)
