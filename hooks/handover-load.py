#!/usr/bin/env python3
"""SessionStart(clear): build the handover for the new session in this terminal and park it as
pending-<PID>-<start>-<sid>.md. handover-inject.py delivers it with the first prompt: that is the only delivery path
(review 11-27b: a second, async wake path raced it and could deliver twice or not at all).
Sources, in order: this terminal's pid-<PID>.md (written in the session being cleared, < 24h); a pending file the
previous session never delivered (double /clear); the previous transcript's tail (appended if there was work after
the handover, alone if none was written). Then the background work, always last and never truncated.
If this hook dies or times out, the clear marker it writes first makes the first prompt build the handover instead."""
import glob, importlib.util, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from claude_pid import (claude_pid, proc_start, terminal_lock, record_session, load_state, live_jobs, format_job,
                        handover_path, handover_usable, pending_path, clear_marker, transcript_tail, log, redact, expire_copies)
CAP = 16000

def clip(t, full, cap=CAP):
    return t if len(t) <= cap else (t[:cap // 2] + f'\n\n[... middle cut; read the full handover: {full} ...]\n\n' + t[-cap // 2:])

def built(pp):
    """Parked, delivered, or found to have nothing, for this session. A leftover .tmp (loader killed mid-write) does
    not count: it is removed so the handover can be rebuilt."""
    for t in glob.glob(pp + '.tmp'):
        try: os.remove(t)
        except OSError: pass
    return os.path.isfile(pp) or os.path.isfile(pp + '.none') or bool(glob.glob(pp + '.loaded-*'))

def orphan_of(pid, prev_sid):
    """The previous session's handover if it never reached the model (a second /clear came before any prompt)."""
    if not prev_sid: return ''
    pp = pending_path(pid, prev_sid)
    return pp if os.path.isfile(pp) else ''

def build(pid, sid, stamp):
    """(text or None, sources, handwritten chars, used files)."""
    s = load_state(pid); prev = s.get('prev') or {}
    parts, src, used, written_at, hw = [], [], [], 0.0, 0
    p = handover_path(pid)
    if handover_usable(p, pid, prev.get('since') or 0):
        raw = open(p, errors='replace').read(); hw = len(raw)
        parts.append(clip(raw, p + f'.loaded-{stamp}')); written_at = os.path.getmtime(p); src.append('pid-file'); used.append(p)
    orphan = orphan_of(pid, prev.get('sid'))
    if orphan:
        if not parts:
            parts.append(clip(open(orphan, errors='replace').read(), orphan + f'.loaded-{stamp}')); written_at = os.path.getmtime(orphan); src.append('orphan-pending')
        used.append(orphan)
    stale_min = 0
    if written_at and prev.get('tp') and os.path.isfile(prev['tp']):
        stale_min = int((os.path.getmtime(prev['tp']) - written_at) // 60)
    if parts and stale_min >= 30:
        parts.append(f'## Warning: handover is stale\n\nIt was written {stale_min} minutes before the session ended '
                     f'({time.strftime("%H:%M", time.localtime(written_at))} vs {time.strftime("%H:%M", time.localtime(os.path.getmtime(prev["tp"])))}). '
                     'The auto-extracted part below is newer: where they differ, trust it, and check open questions and '
                     'decisions in it before acting.')
        src.append('stale')
    try: tail, hwf = transcript_tail(prev.get('tp'), since=written_at, n=25 if stale_min >= 30 or not parts else 10)
    except Exception as e: tail, hwf = [], []; log('tail_error', sid=sid, err=repr(e))
    if tail:
        body = '\n\n'.join(f'[{w}] {t}' for w, t in tail)
        if parts:
            parts.append('## Work after the handover was written (auto-extracted from the transcript; newer than the handover above)\n\n'
                         + f'Only the last {len(tail)} user/assistant messages; tool output and older messages are in the previous transcript: {prev.get("tp")}\n\n' + body)
            src.append('tail-after')
        else:
            parts.append('# No handover was written before /clear (auto-extracted)\n\n'
                         'This /clear came without a handover. It may have been unplanned (a stray key or an early clear). '
                         'Ask the owner before acting on anything below.\n\n'
                         + (f'The full previous conversation comes back with: /resume {prev.get("sid")}\n\n' if prev.get('sid') else '')
                         + (f'The previous session wrote or edited these handover files: {", ".join(hwf)}. Read them first.\n\n' if hwf else '')
                         + f'Previous transcript: {prev.get("tp")}\n\n## Last messages\n\n' + body)
            src.append('tail-only')
    jobs = live_jobs(s.get('book'))
    if jobs:
        parts.append('## Background work last seen at /clear (auto-extracted from launch and completion records)\n\n'
                     'Not a live status: a job whose completion notice was missed still shows here. Each line says when its '
                     'output was last written. Check /tasks and CronList before saying any of it is running.\n\n'
                     + '\n'.join(f'- {format_job(j)}' for j in jobs)
                     + '\n\nTested 2026-11-26: background shells, agents and session crons survive /clear; their notices and '
                       'cron runs arrive in this session, so do not re-create them.')
        src.append('jobs')
    elif parts and s.get('book_ok', True):
        parts.append('## Background work last seen at /clear\n\nNone recorded as running.')
    if not s.get('book_ok', True) and parts:
        parts.append('Warning: a previous transcript could not be read or was missing, so the job list may be incomplete '
                     'and must not be read as "nothing running". Check /tasks and CronList.')
    return (redact('\n\n'.join(parts)) if parts else None), src, hw, used

def park(pid, sid):
    """Build this session's handover and park it (caller holds the terminal lock and has recorded the session).
    Returns (text or None, sources, handwritten chars). Sources are archived only after the pending file is safe,
    and archived REDACTED: the raw handwritten file is deleted (review 11-27b: the archive kept keys verbatim)."""
    pp = pending_path(pid, sid)
    if not proc_start(pid): log('load_no_identity', sid=sid); return None, [], 0
    if built(pp): return None, [], 0
    stamp = int(time.time())
    text, src, hw, used = build(pid, sid, stamp)
    if not text:
        open(pp + '.none', 'w').close(); return None, src, 0
    with open(pp + '.tmp', 'w') as f: f.write(text)
    os.replace(pp + '.tmp', pp)
    for u in used:
        dst = u + f'.loaded-{stamp}'
        if u.endswith('.md') and os.path.basename(u).startswith('pid-'):
            with open(dst + '.tmp', 'w') as f: f.write(redact(open(u, errors='replace').read()))
            os.replace(dst + '.tmp', dst); os.remove(u)
        else: os.replace(u, dst)                              # an orphan pending file is already redacted
    expire_copies()
    return text, src, hw

if __name__ == '__main__':
    sid = ''
    try:
        d = json.load(sys.stdin)
        sid, pid = d.get('session_id') or 'unknown', claude_pid()
        if not pid or not proc_start(pid):
            log('load_no_identity', sid=sid); sys.exit(0)
        open(clear_marker(pid, sid), 'w').close()           # first, so a dead or timed-out loader is rebuilt on the first prompt
        with terminal_lock(pid) as got:
            if not got: log('load_lock_timeout', sid=sid); sys.exit(0)
            if not record_session(sid, d.get('transcript_path')): sys.exit(0)
            text, src, hw = park(pid, sid)
        if not text:
            log('load_nothing', sid=sid); sys.exit(0)
        pv = load_state(pid).get('prev') or {}
        log('load_ok', sid=sid, src=src, chars=len(text), hw_chars=hw, prev=pv.get('sid'), prev_tp=pv.get('tp'))   # read by tagteam-savings.py
        first = next((l.strip('# ').strip() for l in text.splitlines() if l.strip()), 'handover')
        real = 'pid-file' in src or 'orphan-pending' in src
        warn = '' if real else ' (no handover was written; rebuilt from the transcript)'
        auto = False
        if real:
            try:
                spec = importlib.util.spec_from_file_location('auto_clear', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'auto-clear.py'))
                ac = importlib.util.module_from_spec(spec); spec.loader.exec_module(ac); auto = ac.arm_continue(pid, pending_path(pid, sid), sid)
            except Exception as e: log('auto_continue_error', sid=sid, err=repr(e))
        how = ("'continue' will be typed here in a moment if you leave keyboard and mouse alone; or type anything yourself."
               if auto else "It loads with your next message: type 'continue' (or anything).")
        print(json.dumps({"systemMessage": f"Handover ready{warn}: {first[:120]}. {how}"}))
    except SystemExit: raise
    except Exception as e:
        log('load_error', sid=sid, err=repr(e)); sys.exit(0)
