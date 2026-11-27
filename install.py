#!/usr/bin/env python3
"""Install / uninstall TaGTeam into Claude Code.

  python3 install.py                 install hooks, register them in ~/.claude/settings.json
  python3 install.py --auto-clear    also switch on automatic /clear + continue (Linux X11 + xdotool)
  python3 install.py --no-read-guard leave out the large-file Read guard
  python3 install.py --uninstall     remove TaGTeam's hook entries and files (handovers and logs are kept)

The hooks are copied to ~/.claude/hooks/tagteam/. settings.json is backed up before any change, and only entries
pointing at that folder are added or removed: your other hooks are left as they are. Re-running is safe."""
import json, os, shutil, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.expanduser('~/.claude')
DEST = os.path.join(CLAUDE, 'hooks', 'tagteam')
STATE = os.path.join(CLAUDE, 'hooks', 'state')
SETTINGS = os.path.join(CLAUDE, 'settings.json')
TAG = '/hooks/tagteam/'


def entries(read_guard):
    cmd = lambda f: os.path.join(DEST, f)
    e = [('SessionStart', 'clear', cmd('handover-load.py'), 60),
         ('UserPromptSubmit', None, cmd('handover-inject.py'), 30),
         ('PostToolUse', '*', cmd('context-nudge.py'), 10),
         ('Stop', None, cmd('auto-clear.py'), 10)]
    if read_guard: e.append(('PreToolUse', 'Read', cmd('read-guard.py'), 10))
    return e


def load_settings():
    if not os.path.exists(SETTINGS): return {}
    with open(SETTINGS) as f: return json.load(f)


def save_settings(s):
    if os.path.exists(SETTINGS):
        bak = f'{SETTINGS}.bak-tagteam-{time.strftime("%Y%m%d-%H%M%S")}'
        shutil.copy2(SETTINGS, bak); print(f'backup: {bak}')
    tmp = SETTINGS + '.tmp'
    with open(tmp, 'w') as f: json.dump(s, f, indent=2); f.write('\n')
    os.replace(tmp, SETTINGS)


def strip(s):
    """Remove every hook command that points into ~/.claude/hooks/tagteam/ (and groups left empty)."""
    hooks = s.get('hooks') or {}
    for ev in list(hooks):
        groups = []
        for g in hooks[ev]:
            g = dict(g); g['hooks'] = [h for h in g.get('hooks', []) if TAG not in str(h.get('command', ''))]
            if g['hooks']: groups.append(g)
        if groups: hooks[ev] = groups
        else: del hooks[ev]
    if hooks: s['hooks'] = hooks
    else: s.pop('hooks', None)
    return s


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
    on, off = os.path.join(STATE, 'auto-clear-on'), os.path.join(STATE, 'auto-clear-off')
    if auto:
        if not shutil.which('xdotool'): print('warning: xdotool not found; install it (e.g. sudo apt install xdotool) for auto-clear')
        open(on, 'w').close()
        if os.path.exists(off): os.remove(off)
        print('auto-clear: ON  (off: touch ' + off + ')')
    else:
        print('auto-clear: off (on: python3 install.py --auto-clear, or touch ' + on + ')')
    print('\nDone. Start a new Claude Code session (or run /hooks) to pick the hooks up.')
    print(f'Savings monitor: python3 {os.path.join(DEST, "tagteam-savings.py")} --serve   ->  http://127.0.0.1:8765/')


def uninstall():
    save_settings(strip(load_settings())); print(f'TaGTeam hook entries removed from {SETTINGS}')
    if os.path.isdir(DEST): shutil.rmtree(DEST); print(f'removed {DEST}')
    for f in ('auto-clear-on',):
        try: os.remove(os.path.join(STATE, f))
        except OSError: pass
    print(f'Kept: handovers in {os.path.join(CLAUDE, "handovers")} and the log in {STATE} (delete by hand if you like).')


if __name__ == '__main__':
    a = sys.argv[1:]
    if '-h' in a or '--help' in a: print(__doc__); sys.exit(0)
    if '--uninstall' in a: uninstall()
    else: install(read_guard='--no-read-guard' not in a, auto='--auto-clear' in a)
