"""Build and park the handover for a session started by /clear (used by handover-load.py and handover-inject.py).
Sources, in order: this terminal's pid-<PID>.md (written in the session being cleared, < 24h); a pending file the
previous session never delivered (double /clear); the previous transcript's tail (appended if there was work after
the handover, alone if none was written). Then the background work, always last and never truncated."""
import glob, json, os, time
from claude_pid import (read, load_state, live_jobs, format_job, handover_path, handover_usable, pending_path, proc_start,
                        transcript_tail, log, redact, expire_copies, title_file)
CAP = 16000
TITLE_HOPS = 5          # sessions back to look for a name, so a double /clear (an empty session between) keeps it

def titles_in(tp):
    """(custom title, AI title) last set in a transcript. Custom title: None = never set, '' = cleared by the user."""
    c, a = None, ''
    try:
        with open(tp, 'rb') as f:
            for line in f:
                if b'-title"' not in line: continue
                try: d = json.loads(line)
                except ValueError: continue
                if not isinstance(d, dict): continue
                if d.get('type') == 'custom-title': c = d.get('customTitle') or ''
                elif d.get('type') == 'ai-title': a = d.get('aiTitle') or a
    except (OSError, TypeError): pass
    return c, a

def carried_title(pid):
    """The name for the session /clear just started in this terminal (caller has recorded the session): the newest
    /rename name in the sessions before it, else the previous session's auto title. '' when there is none."""
    s = load_state(pid); prev = s.get('prev') or {}
    if not prev.get('tp'): return ''
    d = os.path.dirname(prev['tp'])
    paths = [prev['tp']] + [os.path.join(d, f'{x}.jsonl') for x in reversed(s.get('past') or []) if x != prev.get('sid')]
    ai = ''
    for p in paths[:TITLE_HOPS]:
        c, a = titles_in(p)
        ai = ai or a
        if c is not None: return (c or ai)[:200]
    return ai[:200]

def park_title(pid, sid):
    """Park the carried name for this session (see claude_pid.title_file). Never raises."""
    try:
        t = carried_title(pid)
        if not t: return
        with open(title_file(pid, sid), 'w') as f: f.write(t)
        log('title_parked', sid=sid, chars=len(t))
    except Exception as e: log('title_error', sid=sid, err=repr(e))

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
        raw = read(p); hw = len(raw)
        parts.append(clip(raw, p + f'.loaded-{stamp}')); written_at = os.path.getmtime(p); src.append('pid-file'); used.append(p)
    orphan = orphan_of(pid, prev.get('sid'))
    if orphan:
        if not parts:
            parts.append(clip(read(orphan), orphan + f'.loaded-{stamp}')); written_at = os.path.getmtime(orphan); src.append('orphan-pending')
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
                     + '\n\nBackground shells, agents and session crons survive /clear; their notices and cron runs '
                       'arrive in this session, so do not re-create them.')
        src.append('jobs')
    elif parts and s.get('book_ok', True):
        parts.append('## Background work last seen at /clear\n\nNone recorded as running.')
    if not s.get('book_ok', True) and parts:
        parts.append('Warning: a previous transcript could not be read or was missing, so the job list may be incomplete '
                     'and must not be read as "nothing running". Check /tasks and CronList.')
    return (redact('\n\n'.join(parts)) if parts else None), src, hw, used

def park(pid, sid):
    """Build this session's handover and park it (caller holds the terminal lock and has recorded the session).
    Returns (text or None, sources, handwritten chars). Sources are archived only after the pending file is safe.
    The handwritten pid-<PID>.md is archived redacted and the original deleted, so its secrets do not stay on disk."""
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
            with open(dst + '.tmp', 'w') as f: f.write(redact(read(u)))
            os.replace(dst + '.tmp', dst); os.remove(u)
        else: os.replace(u, dst)                              # an orphan pending file is already redacted
    expire_copies()
    return text, src, hw
