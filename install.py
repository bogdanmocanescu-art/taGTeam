#!/usr/bin/env python3
"""Install / uninstall TaGTeam into Claude Code.

  python3 install.py                 install hooks, register them in ~/.claude/settings.json
  python3 install.py --auto-clear    also switch on automatic /clear + continue (Linux X11 + xdotool)
  python3 install.py --no-read-guard leave out the large-file Read guard
  python3 install.py --uninstall     remove TaGTeam's hook entries and files (handovers and logs are kept)

The hooks are copied to ~/.claude/hooks/tagteam/. settings.json is backed up before any change, and only the
entries this installer registers are added or removed: your other hooks are left as they are. Re-running is safe."""
import json, os, shlex, shutil, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.expanduser('~/.claude')
DEST = os.path.join(CLAUDE, 'hooks', 'tagteam')
STATE = os.path.join(CLAUDE, 'hooks', 'state')
SETTINGS = os.path.join(CLAUDE, 'settings.json')
ON, OFF = os.path.join(STATE, 'auto-clear-on'), os.path.join(STATE, 'auto-clear-off')
HOOKS = [('SessionStart', 'clear', 'handover-load.py', 60),
         ('UserPromptSubmit', None, 'handover-inject.py', 30),
         ('PostToolUse', '*', 'context-nudge.py', 10),
         ('Stop', None, 'auto-clear.py', 10),
         ('UserPromptSubmit', None, 'auto-clear.py', 10),
         ('PreToolUse', 'Read', 'read-guard.py', 10)]
OURS = {os.path.join(DEST, f) for _, _, f, _ in HOOKS}


def entries(read_guard):
    """(event, matcher, command, timeout) to register. The path is quoted so a home folder with spaces works."""
    return [(ev, m, shlex.quote(os.path.join(DEST, f)), t) for ev, m, f, t in HOOKS if read_guard or f != 'read-guard.py']


def is_ours(command):
    """True only for a command that is exactly one of our hook scripts, as registered or spelled with ~."""
    try: parts = shlex.split(str(command))
    except ValueError: return False
    return len(parts) == 1 and os.path.normpath(os.path.expanduser(parts[0])) in OURS


def load_settings():
    if not os.path.exists(SETTINGS): return {}
    with open(SETTINGS) as f: return json.load(f)


def save_settings(s):
    """Back up, then replace settings.json atomically, keeping its file mode."""
    d = os.path.dirname(SETTINGS)
    os.makedirs(d, exist_ok=True)
    mode = None
    if os.path.exists(SETTINGS):
        mode = os.stat(SETTINGS).st_mode & 0o777
        fd, bak = tempfile.mkstemp(prefix=f'settings.json.bak-tagteam-{time.strftime("%Y%m%d-%H%M%S")}-', dir=d)
        os.close(fd); shutil.copy2(SETTINGS, bak); print(f'backup: {bak}')
    fd, tmp = tempfile.mkstemp(prefix='.settings.json.', dir=d)       # unique, in the same folder, 0600
    try:
        with os.fdopen(fd, 'w') as f: json.dump(s, f, indent=2); f.write('\n')
        if mode is not None: os.chmod(tmp, mode)
        os.replace(tmp, SETTINGS)
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise


def strip(s):
    """Remove the hook commands this installer registers (and groups left empty). Anything else is kept."""
    hooks = s.get('hooks') or {}
    for ev in list(hooks):
        groups = []
        for g in hooks[ev]:
            g = dict(g); g['hooks'] = [h for h in g.get('hooks', []) if not is_ours(h.get('command', ''))]
            if g['hooks']: groups.append(g)
        if groups: hooks[ev] = groups
        else: del hooks[ev]
    if hooks: s['hooks'] = hooks
    else: s.pop('hooks', None)
    return s


def auto_clear_state():
    """The effective auto-clear setting: on needs the on marker and no off marker (off wins)."""
    if os.path.exists(OFF):
        return f'auto-clear: off ({OFF} exists and wins; to turn on, delete it or run python3 install.py --auto-clear)'
    if os.path.exists(ON): return f'auto-clear: ON  (to turn off: touch {OFF})'
    return f'auto-clear: off (to turn on: python3 install.py --auto-clear, or touch {ON})'


def install(read_guard, auto):
    if sys.version_info < (3, 9): sys.exit('TaGTeam needs Python 3.9 or newer.')
    os.makedirs(DEST, exist_ok=True)
    for f in os.listdir(os.path.join(HERE, 'hooks')):
        src = os.path.join(HERE, 'hooks', f)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(DEST, f))
            if f.endswith('.py'): os.chmod(os.path.join(DEST, f), 0o755)
    print(f'hooks copied to {DEST}')
    s = strip(load_settings()); hooks = s.setdefault('hooks', {})
    for ev, matcher, command, timeout in entries(read_guard):
        g = {'hooks': [{'type': 'command', 'command': command, 'timeout': timeout}]}
        if matcher is not None: g = {'matcher': matcher, **g}
        hooks.setdefault(ev, []).append(g)
    save_settings(s); print(f'hooks registered in {SETTINGS}')
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    if auto:
        if not shutil.which('xdotool'): print('warning: xdotool not found; install it (e.g. sudo apt install xdotool) for auto-clear')
        open(ON, 'w').close()
        if os.path.exists(OFF): os.remove(OFF)
    print(auto_clear_state())
    print('\nDone. Start a new Claude Code session (or run /hooks) to pick the hooks up.')
    print(f'Savings monitor: python3 {shlex.quote(os.path.join(DEST, "tagteam-savings.py"))} --serve   ->  http://127.0.0.1:8765/')


def uninstall():
    save_settings(strip(load_settings())); print(f'TaGTeam hook entries removed from {SETTINGS}')
    if os.path.isdir(DEST): shutil.rmtree(DEST); print(f'removed {DEST}')
    try: os.remove(ON)
    except OSError: pass
    print(f'Kept: handovers in {os.path.join(CLAUDE, "handovers")} and the log in {STATE} (delete by hand if you like).')


if __name__ == '__main__':
    a = sys.argv[1:]
    if '-h' in a or '--help' in a: print(__doc__); sys.exit(0)
    if '--uninstall' in a: uninstall()
    else: install(read_guard='--no-read-guard' not in a, auto='--auto-clear' in a)
