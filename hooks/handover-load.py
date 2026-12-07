#!/usr/bin/env python3
"""SessionStart(clear): build the handover for the new session in this terminal and park it as
pending-<PID>-<start>-<sid>.md (see handover.py). handover-inject.py delivers it with the first prompt: that is the
only delivery path, so a handover is never delivered twice or raced by a second path.
If this hook dies or times out, the clear marker it writes first makes the first prompt build the handover instead.
It also gives the new session the previous session's name (the /rename name, else its auto title), so /clear keeps it."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from claude_pid import claude_pid, proc_start, terminal_lock, record_session, load_state, pending_path, clear_marker, log
from handover import park, carried_title


def main(d, out):
    sid, pid = d.get('session_id') or 'unknown', claude_pid()
    out['sid'] = sid
    if not pid or not proc_start(pid):
        log('load_no_identity', sid=sid); return
    open(clear_marker(pid, sid), 'w').close()           # first, so a dead or timed-out loader is rebuilt on the first prompt
    with terminal_lock(pid) as got:
        if not got: log('load_lock_timeout', sid=sid); return
        if not record_session(sid, d.get('transcript_path')): return
        try:
            title = carried_title(pid)
            if title:
                out['json']['hookSpecificOutput'] = {"hookEventName": "SessionStart", "sessionTitle": title}
                log('title_carried', sid=sid, chars=len(title))
        except Exception as e: log('title_error', sid=sid, err=repr(e))
        text, src, hw = park(pid, sid)
    if not text:
        log('load_nothing', sid=sid); return
    pv = load_state(pid).get('prev') or {}
    log('load_ok', sid=sid, src=src, chars=len(text), hw_chars=hw, prev=pv.get('sid'), prev_tp=pv.get('tp'))   # read by tagteam-savings.py
    first = next((l.strip('# ').strip() for l in text.splitlines() if l.strip()), 'handover')
    real = 'pid-file' in src or 'orphan-pending' in src
    warn = '' if real else ' (no handover was written; rebuilt from the transcript)'
    auto = False
    if real:                                            # an unplanned /clear with no handover waits for the user
        try:
            from autotype import arm_continue
            auto = arm_continue(pid, pending_path(pid, sid), sid)
        except Exception as e: log('auto_continue_error', sid=sid, err=repr(e))
    how = ("'continue' will be typed here in a moment; or type anything yourself."
           if auto else "It loads with your next message: type 'continue' (or anything).")
    out['json']['systemMessage'] = f"Handover ready{warn}: {first[:120]}. {how}"


if __name__ == '__main__':
    out = {'sid': '', 'json': {}}
    try: main(json.load(sys.stdin), out)
    except Exception as e: log('load_error', sid=out['sid'], err=repr(e))
    if out['json']: print(json.dumps(out['json']))      # the title is still given when building the handover failed
