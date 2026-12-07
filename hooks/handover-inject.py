#!/usr/bin/env python3
"""UserPromptSubmit: record which session this terminal runs and, on the first prompt after /clear, deliver the
handover parked for this terminal + session. This is the only delivery path.
- If the /clear loader died or timed out, its clear marker tells this hook to build the handover now.
- The handover is marked delivered only after the hook's output is written: a hook killed before that leaves it
  pending, so the next prompt delivers it (a repeat is better than a loss).
- A delayed hook from a session this terminal already left delivers nothing and changes nothing.
- It also applies the name /clear carried over (see claude_pid.title_file), once, unless the session already has it."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from claude_pid import (read, claude_pid, terminal_lock, record_session, load_state, pending_path, clear_marker,
                        proc_start, handover_preamble, title_file, log)
from handover import park, park_title, built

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
        p, tf = pending_path(pid, sid), title_file(pid, sid)
        if not os.path.isfile(p) and os.path.exists(clear_marker(pid, sid)):
            if not built(p) and not os.path.exists(tf): park_title(pid, sid)   # the loader died before parking the name
            if park(pid, sid)[0]: log('inject_rebuilt', sid=sid)
        title = read(tf).strip() if os.path.isfile(tf) else ''
        if title and title == (d.get('session_title') or '').strip():
            os.remove(tf); log('title_already', sid=sid); title = ''
        text = read(p) if os.path.isfile(p) else ''
        if not text and not title: sys.exit(0)
        out = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit"}}
        if text:
            first = next((l.strip('# ').strip() for l in text.splitlines() if l.strip()), 'handover')
            out['systemMessage'] = f"Handover loaded: {first[:120]} ({len(text)} chars)."
            out['hookSpecificOutput']['additionalContext'] = handover_preamble(text) + "\n\n" + text
        if title: out['hookSpecificOutput']['sessionTitle'] = title
        sys.stdout.write(json.dumps(out))
        sys.stdout.flush()
        if text: os.replace(p, p + f'.loaded-{int(time.time())}')
        if title: os.remove(tf); log('title_applied', sid=sid, chars=len(title))
    if text: log('inject_ok', sid=sid, chars=len(text))
except SystemExit: raise
except Exception as e:
    log('inject_error', sid=(locals().get('sid') or ''), err=repr(e)); sys.exit(0)
