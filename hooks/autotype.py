"""Automatic /clear and continue (X11 + xdotool). auto-clear.py is the hook entry point; this module holds the logic.

Stop hook: if this terminal has an unloaded handover written during this session, wait for the user: nothing is
typed while they read the last message.
Prompt hook (UserPromptSubmit): the user's next message after that is added to the handover (with the messages it
answers), held back from the old session, and a detached clear typer is started.
Clear typer (auto-clear.py --type PID TRANSCRIPT [OFFSET] [--wipe]): once Claude has stopped writing, sets a unique
tab title, finds that window, focuses it, empties the input box once with Ctrl+C (--wipe: Claude Code puts a held-back
message back in the box), types /clear + Enter and gives focus back.
Continue typer (auto-clear.py --continue PID PENDING [SID], started by the /clear loader): types "continue" + Enter
so the handover loads by itself; only when a real handover was written (an unplanned /clear with no handover waits
for the user).
Before every key it makes a best-effort focus check: the focused window is the one found for this tab and shows this
tab's title. If focus moves mid-typing it deletes what it typed and retries. It does not watch the keyboard or mouse.
It skips only if a new turn already started, the handover is gone, Claude exited, or it was switched off, and gives
up after 10 minutes.
On: touch ~/.claude/hooks/state/auto-clear-on. Off (wins): auto-clear-off. Log: ~/.claude/hooks/state/handover.log"""
import fcntl, hashlib, json, os, re, subprocess, sys, time
from datetime import datetime
from claude_pid import (H, CARRIED, HARNESS_PROMPT, claude_pid, handover_path, handover_usable, load_state, log,
                        transcript_tail)

OFF, ON = H('hooks', 'state', 'auto-clear-off'), H('hooks', 'state', 'auto-clear-on')
ENTRY = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'auto-clear.py')
CLAUDE_IDLE, WIPE_IDLE, GIVE_UP = 2, 0.5, 600
XDOTOOL = os.environ.get('TAGTEAM_XDOTOOL') or 'xdotool'      # tests point this at a fake X backend
CLEAR_KEYS = ('slash', 'c', 'l', 'e', 'a', 'r')
CONTINUE_KEYS = tuple('continue')


def xdo(*a):
    """stdout ('' on success with no output), or None when the call failed."""
    try:
        r = subprocess.run([XDOTOOL, *a], capture_output=True, text=True, timeout=10, env={**os.environ, 'DISPLAY': os.environ.get('DISPLAY') or ':0'})
    except (OSError, subprocess.TimeoutExpired): return None
    return r.stdout.strip() if r.returncode == 0 else None


def spawn(*args):
    """Start a detached typer: auto-clear.py with these arguments."""
    subprocess.Popen([sys.executable, ENTRY, *args], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def typing_lock():
    """One typer at a time across all terminals, so two typers never fight over focus."""
    f = open(H('hooks', 'state', 'auto-clear-typing.lock'), 'w')
    try: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); return f
    except OSError: f.close(); return None


def handover_fresh(pid, tp):
    """An unloaded handover the /clear loader will accept: the same rule it uses (handover_usable), with this
    session's start as the cut-off, so a clear is never typed for a handover the loader would ignore."""
    since = load_state(pid).get('since')
    if not since:
        try: since = session_start(tp) - 1
        except OSError: return False
    return handover_usable(handover_path(pid), pid, since)


def session_start(tp):
    """Time of the first timestamped entry in the transcript (file ctime changes on every append, so not that)."""
    with open(tp, errors='replace') as f:
        for _, line in zip(range(50), f):
            m = re.search(r'"timestamp":\s*"([0-9T:.\-]+)Z?"', line)
            if m: return datetime.fromisoformat(m.group(1)[:19] + '+00:00').timestamp()
    raise OSError('no timestamp in transcript')


def tty_of(pid):
    try:
        t = os.readlink(f'/proc/{pid}/fd/0')
        return t if t.startswith('/dev/pts/') else None
    except OSError: return None


def new_turn_since(tp, offset):
    """True if anything that starts or feeds a turn was written after `offset` (a prompt, a queued message,
    a tool call: a dialog only appears inside a turn)."""
    try:
        with open(tp, 'rb') as f: f.seek(offset); new = f.read()
    except OSError: return True
    return any(k in new for k in (b'"type":"user"', b'"type": "user"', b'queue-operation', b'queued_command', b'"tool_use"'))


_woke = {}


def wake(title):
    """A blanked screen (screensaver on, monitor off) has no active window, so nothing can be typed. A one-pixel
    mouse nudge wakes it, as the user would. On a locked screen it only shows the lock prompt: the window checks in
    type_now() then keep every key out of it, and the typer waits.
    Logs wake_nudged with whether a window came back: the first nudge per typer and the first one that woke it,
    so a screen that stays dark does not log every second for 10 minutes."""
    xdo('mousemove_relative', '--', '1', '0'); xdo('mousemove_relative', '--', '-1', '0')
    time.sleep(1)
    woke = xdo('getactivewindow') is not None
    if woke not in _woke.setdefault(title, set()) and (woke or not _woke[title]):
        _woke[title].add(woke)
        tail = title.rsplit('-', 1)[-1]
        log('wake_nudged', target=int(tail) if tail.isdigit() else title, woke=woke)


def type_now(title, tty, seq, quiet, left=0, pre=None):
    """One attempt under the typing lock: ('typed' | 'retry', characters of ours left in the input box).
    Before each key: the active window is still ours and still shows this terminal's tab (title), and quiet() holds.
    xdotool cannot bind keys to a window, so these checks are what keeps keys out of other windows; they are separate
    calls, so this is a best-effort check, not a guarantee. A retry first deletes what an interrupted attempt left
    (BackSpace x left); if that fails, it stops and retries later rather than type on top of the leftovers.
    pre: keys sent first, each removed from the list once sent, so a retry never sends one twice (a second Ctrl+C
    on an empty input box would exit Claude Code)."""
    def ours(w):
        return xdo('getactivewindow') == w and xdo('getactivewindow', 'getwindowname') == title and quiet()
    if xdo('getactivewindow') is None:                                          # screen blanked: no active window
        wake(title); return 'retry', left
    with open(tty, 'w') as t: t.write(f'\033]0;{title}\007'); t.flush()        # invisible: tab title only
    time.sleep(0.3)
    wins = (xdo('search', '--name', f'^{title}$') or '').split()
    if len(wins) != 1: return 'retry', left                                    # tab not showing yet
    w, prev = wins[0], xdo('getactivewindow')
    def back():
        if prev and prev != w: xdo('windowactivate', prev)
        with open(tty, 'w') as t: t.write('\033]0;\007'); t.flush()           # drop the temporary tab title
    if xdo('windowactivate', '--sync', w) is None: back(); return 'retry', left
    time.sleep(0.1)
    while pre:
        if not ours(w) or xdo('key', pre[0]) is None: back(); return 'retry', left
        pre.pop(0); time.sleep(0.3)
    while left:
        if not ours(w) or xdo('key', 'BackSpace') is None: back(); return 'retry', left
        left -= 1
    for k in seq:
        if not ours(w): back(); return 'retry', left
        if xdo('key', k) is None: back(); return 'retry', left
        left += 1
        time.sleep(0.01)
    if not ours(w): back(); return 'retry', left
    if xdo('key', 'Return') is None: back(); return 'retry', left
    time.sleep(0.2); back()
    return 'typed', 0


def type_clear(pid, tp, offset=None, wipe=False):
    """Types /clear as soon as Claude has stopped writing. Keyboard and mouse use do not stop it (a stray key costs
    a retype at most). Skips when a new turn already started (clearing would cut it off), the handover is gone,
    Claude exited, or auto-clear was switched off. A focus change mid-typing is retried."""
    start, why = time.time(), ''
    tick = 0.25 if wipe else 1
    if offset is None:
        try: offset = os.path.getsize(tp)
        except OSError: offset = 0
    title, left, pre = f'tagteam-clear-{pid}', 0, (['ctrl+c'] if wipe else [])
    while time.time() - start < GIVE_UP:
        time.sleep(tick)
        if os.path.exists(OFF): why = 'switched off'; break
        if not os.path.exists(f'/proc/{pid}'): why = 'claude exited'; break
        if not os.path.exists(ON): why = 'auto-clear is off'; break
        if not handover_fresh(pid, tp): why = 'handover gone (cleared or loaded already)'; break
        if new_turn_since(tp, offset): why = 'a new turn started after Claude stopped'; break
        try:
            if wipe:     # nothing runs after a held-back message: wait only until Claude Code has logged the hold
                if os.path.getsize(tp) <= offset or time.time() - os.path.getmtime(tp) < WIPE_IDLE: continue
            elif time.time() - os.path.getmtime(tp) < CLAUDE_IDLE: continue    # Claude still writing
        except OSError: why = 'transcript gone'; break
        tty = tty_of(pid)
        if not tty: why = 'no terminal for claude'; break
        lk = typing_lock()
        if not lk: continue                                                        # another terminal is typing: wait
        try: r, left = type_now(title, tty, CLEAR_KEYS, lambda: not new_turn_since(tp, offset), left, pre)
        finally: lk.close()
        if r != 'typed': continue                                                  # tab not showing / focus moved: retry
        log('auto_clear_typed', target=pid)
        try: os.remove(H('hooks', 'state', f'auto-clear-{pid}'))                  # allow the next handover to arm
        except OSError: pass
        return 0
    log('auto_clear_gave_up', target=pid, why=why or 'timed out after 10 min')
    try: os.remove(H('hooks', 'state', f'auto-clear-{pid}'))   # let the next Stop arm again
    except OSError: pass
    return 1


def type_continue(pid, pending, sid=''):
    """After /clear: type "continue" right away so the parked handover loads. Stops only when it was delivered some
    other way (the user typed first: pending renamed to .loaded) or auto-clear was switched off."""
    start, why, left = time.time(), '', 0
    title = f'tagteam-continue-{pid}'
    while time.time() - start < GIVE_UP:
        time.sleep(0.5)
        if os.path.exists(OFF): why = 'switched off'; break
        if not os.path.exists(ON): why = 'auto-clear is off'; break
        if not os.path.exists(f'/proc/{pid}'): why = 'claude exited'; break
        if not os.path.isfile(pending): return 0                                   # delivered already: nothing to do
        tty = tty_of(pid)
        if not tty: why = 'no terminal for claude'; break
        lk = typing_lock()
        if not lk: continue
        try: r, left = type_now(title, tty, CONTINUE_KEYS, lambda: os.path.isfile(pending), left)
        finally: lk.close()
        if r != 'typed': continue
        log('auto_continue_typed', target=pid, sid=sid); return 0
    log('auto_continue_gave_up', target=pid, sid=sid, why=why or 'timed out after 10 min')
    return 1


def arm_continue(pid, pending, sid=''):
    """Called by the /clear loader after it parked a real handover. True when a typer was started."""
    if os.path.exists(OFF) or not os.path.exists(ON) or not os.path.isfile(pending): return False
    spawn('--continue', str(pid), pending, sid)
    log('auto_continue_armed', target=pid, sid=sid); return True


HELD = ("TaGTeam: your message is saved in the handover. No need to send it again: this window clears itself in a "
        "second and the new session acts on it.")


def marker(pid): return H('hooks', 'state', f'auto-clear-{pid}')


def read_marker(pid):
    """{'sid', 'state': 'waiting' | 'typing'} for this terminal, {} when none. A 'typing' marker older than a typer
    can live (its typer died) counts as none."""
    try:
        with open(marker(pid)) as f: m = json.load(f)
        if not isinstance(m, dict): return {}
        if m.get('state') == 'typing' and time.time() - os.path.getmtime(marker(pid)) >= GIVE_UP + 60: return {}
        return m
    except (OSError, ValueError): return {}


def digest(text): return hashlib.sha1(text.encode()).hexdigest()[:16]


def write_marker(pid, sid, state, last=''):
    tmp = marker(pid) + '.tmp'
    with open(tmp, 'w') as f: json.dump({'sid': sid, 'state': state, **({'last': last} if last else {})}, f)
    os.replace(tmp, marker(pid))


def stop_hook(d):
    """A fresh handover: wait for the user's next message instead of clearing, so they can read the last answer."""
    pid, tp, sid = claude_pid(), d.get('transcript_path') or '', d.get('session_id') or ''
    if not pid or not tp or not handover_fresh(pid, tp): return 0
    if read_marker(pid).get('sid') == sid: return 0                                # already waiting (or typing)
    write_marker(pid, sid, 'waiting')
    log('auto_clear_waiting', target=pid, sid=sid)
    print(json.dumps({"systemMessage": "TaGTeam: handover saved. Read at your pace: your next message goes into the "
                                       "handover, then /clear and continue are typed here and the new session acts on it. "
                                       "Stop it: touch " + OFF}))
    return 0


def carry(pid, tp, prompt):
    """Append the user's message, and the messages since the handover was written (what they read), to the handover."""
    p = handover_path(pid)
    try: tail, _ = transcript_tail(tp, since=os.path.getmtime(p), n=10)
    except Exception: tail = []
    add = '\n\n'
    if tail:
        add += ('## Messages after this handover was written (auto-extracted; the owner read these before replying)\n\n'
                + '\n\n'.join(f'[{w}] {t}' for w, t in tail) + '\n\n')
    with open(p, 'a') as f: f.write(add + CARRIED + '\n\n' + prompt + '\n')


def prompt_hook(d):
    """The first typed message after the Stop hook started waiting: carry it in the handover, hold it back from this
    session (Claude Code puts it back in the input box) and start the clear typer, which empties the box first.
    A message sent again while the typer works (the held one comes back in the input box, and Enter sends it again)
    is held back too; a different one is added to the carried message. Slash commands and harness messages pass
    through and the wait goes on."""
    pid, tp, sid = claude_pid(), d.get('transcript_path') or '', d.get('session_id') or ''
    prompt = (d.get('prompt') or '').strip()
    if not pid or not tp or not prompt: return 0
    m = read_marker(pid)
    if m.get('sid') != sid or m.get('state') not in ('waiting', 'typing'): return 0
    if prompt.startswith('/') or HARNESS_PROMPT.match(prompt): return 0
    if m['state'] == 'typing':
        if digest(prompt) != m.get('last'):
            with open(handover_path(pid), 'a') as f: f.write('\n' + prompt + '\n')
            write_marker(pid, sid, 'typing', digest(prompt))
        log('auto_clear_held_again', target=pid, sid=sid, chars=len(prompt))
        print(json.dumps({"decision": "block", "reason": HELD}))
        return 0
    if not handover_fresh(pid, tp):                                                # loaded or gone: nothing to carry
        try: os.remove(marker(pid))
        except OSError: pass
        return 0
    carry(pid, tp, prompt)
    write_marker(pid, sid, 'typing', digest(prompt))
    try: off = os.path.getsize(tp)
    except OSError: off = 0
    spawn('--type', str(pid), tp, str(off), '--wipe')
    log('auto_clear_carried', target=pid, sid=sid, chars=len(prompt))
    print(json.dumps({"decision": "block", "reason": HELD}))
    return 0


def hook():
    if os.path.exists(OFF) or not os.path.exists(ON): return 0
    try: d = json.load(sys.stdin)
    except ValueError: return 0
    if not isinstance(d, dict): return 0
    return prompt_hook(d) if d.get('hook_event_name') == 'UserPromptSubmit' else stop_hook(d)


def main(argv):
    if argv[:1] == ['--continue']:                       # --continue PID PENDING [SID]
        return type_continue(int(argv[1]), argv[2], argv[3] if len(argv) > 3 else '')
    if argv[:1] == ['--type']:                           # --type PID TRANSCRIPT [OFFSET] [--wipe]
        wipe = '--wipe' in argv; argv = [a for a in argv if a != '--wipe']
        return type_clear(int(argv[1]), argv[2], int(argv[3]) if len(argv) > 3 else None, wipe)
    return hook()                                        # no arguments: the Stop or UserPromptSubmit hook
