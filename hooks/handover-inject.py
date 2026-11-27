#!/usr/bin/env python3
"""UserPromptSubmit: record which session this terminal runs and, on the first prompt after /clear, deliver the
handover parked for this terminal + session. This is the only delivery path (review 11-27b).
- If the /clear loader died or timed out, its clear marker tells this hook to build the handover now.
- The handover is marked delivered only after the hook's output is written: a hook killed before that leaves it
  pending, so the next prompt delivers it (a repeat is better than a loss).
- A delayed hook from a session this terminal already left delivers nothing and changes nothing."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from claude_pid import (claude_pid, terminal_lock, record_session, load_state, pending_path, clear_marker,
                        proc_start, handover_preamble, log)

def park(pid, sid):
    import importlib.util
    sp = importlib.util.spec_from_file_location('hl', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'handover-load.py'))
    m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)
    return m.park(pid, sid)

try:
    d = json.load(sys.stdin)
    sid, pid = d.get('session_id'), claude_pid()
    if not sid or not pid or not proc_start(pid): sys.exit(0)
    t = time.time()                                   # a just-started /clear loader: let it write its marker first
    while (time.time() - t < 2 and load_state(pid).get('sid') not in (None, sid)
           and not os.path.exists(clear_marker(pid, sid))): time.sleep(0.1)
    with terminal_lock(pid, wait=20) as got:          # waits while the loader builds
        if not got: log('inject_lock_timeout', sid=sid); sys.exit(0)   # left in place: the next prompt delivers it
        if not record_session(sid, d.get('transcript_path')): sys.exit(0)
        p = pending_path(pid, sid)
        if not os.path.isfile(p) and os.path.exists(clear_marker(pid, sid)):
            if park(pid, sid)[0]: log('inject_rebuilt', sid=sid)
        if not os.path.isfile(p): sys.exit(0)
        text = open(p, errors='replace').read()
        first = next((l.strip('# ').strip() for l in text.splitlines() if l.strip()), 'handover')
        sys.stdout.write(json.dumps({"systemMessage": f"Handover loaded: {first[:120]} ({len(text)} chars).",
                                     "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                            "additionalContext": handover_preamble(text) + "\n\n" + text}}))
        sys.stdout.flush()
        os.replace(p, p + f'.loaded-{int(time.time())}')
    log('inject_ok', sid=sid, chars=len(text))
except SystemExit: raise
except Exception as e:
    log('inject_error', sid=(locals().get('sid') or ''), err=repr(e)); sys.exit(0)
