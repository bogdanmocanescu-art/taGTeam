#!/usr/bin/env python3
"""auto-clear.py gating (no X, no typing). Run: python3 tests/test_auto_clear.py"""
import importlib.util, io, json, os, sys, tempfile, time
os.environ['CLAUDE_PID_START_OVERRIDE'] = '1'
HERE = os.path.dirname(os.path.abspath(__file__))
sp = importlib.util.spec_from_file_location('ac', os.path.join(HERE, '..', 'hooks', 'auto-clear.py')); ac = importlib.util.module_from_spec(sp); sp.loader.exec_module(ac)
res = []
def check(n, c): res.append(c); print(('PASS ' if c else 'FAIL ') + n)
d = tempfile.mkdtemp(); tp = os.path.join(d, 't.jsonl'); ho = os.path.join(d, 'pid-1.md'); open(tp, 'w').write(json.dumps({'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime())}) + '\n')
launched = []
ac.OFF = os.path.join(d, 'off'); ac.ON = os.path.join(d, 'on'); ac.H = lambda *p: os.path.join(d, p[-1])
ac.handover_path = lambda pid=None: ho; ac.proc_start = lambda pid: 0; ac.claude_pid = lambda: 1
ac.log = lambda *a, **k: None; ac.load_state = lambda pid=None: {}
ac.subprocess.Popen = lambda *a, **k: launched.append(a)
def run():
    sys.stdin = io.StringIO(json.dumps({"transcript_path": tp})); sys.stdout = io.StringIO()
    ac.stop_hook(); out = sys.stdout.getvalue(); sys.stdout = sys.__stdout__; return out
time.sleep(0.05); open(ho, 'w').write('x')
check('off by default -> not armed even with a fresh handover', run() == '' and not launched)
os.remove(ho); open(ac.ON, 'w').close()
check('no handover -> not armed', run() == '' and not launched)
time.sleep(0.05); open(ho, 'w').write('x')
check('fresh handover -> armed once', 'TaGTeam' in run() and len(launched) == 1)
check('second Stop while typer waits -> not armed again', run() == '' and len(launched) == 1)
os.remove(os.path.join(d, 'auto-clear-1')); open(ac.OFF, 'w').close()
check('off switch -> not armed', run() == '' and len(launched) == 1)
os.remove(ac.OFF); os.remove(ho)
old = os.path.join(d, 'pid-1.md'); open(old, 'w').write('x'); os.utime(old, (time.time() - 3600,) * 2)
check('handover older than this transcript -> not armed', run() == '' and len(launched) == 1)
check('transcript append does not make the handover stale', (open(ho2:=os.path.join(d,'pid-1.md'),'w').write('x'), time.sleep(1.1), open(tp,'a').write('{}\n'), ac.handover_fresh(1, tp))[3]); os.remove(ho2)
open(ho, 'w').write('x'); sz = os.path.getsize(tp)
open(tp, 'a').write(json.dumps({"type": "user", "message": {"content": "new prompt"}}) + "\n")
check('new turn after Claude stopped -> typer gives up', ac.new_turn_since(tp, sz) and (setattr(ac.time, 'sleep', lambda s: None), ac.type_clear(1, tp, sz, time.time()))[1] == 1)
os.remove(ho)
check('typer gives up when handover gone', (setattr(ac.time, 'sleep', lambda s: None), ac.type_clear(1, tp))[1] == 1)

# 11-27f never stand down for the owner: fake X backend, real type_clear / type_continue
_real_now = time.time
TITLE = 'tagteam-clear-1'
class FakeX:
    def __init__(self, fail=(), lose_focus_after=None, retitle_after=None):
        self.active, self.calls, self.fail = 'PREV', [], set(fail)
        self.lose, self.retitle, self.title = lose_focus_after, retitle_after, TITLE; self._t = TITLE
    def __call__(self, *a):
        self.calls.append(a)
        if a[0] == 'key' and a[1] in self.fail: self.fail.discard(a[1]); return None   # fails once
        if a[0] == 'search': return 'W'
        if a[:2] == ('getactivewindow', 'getwindowname'): return self.title if self.active == 'W' else 'other'
        if a[0] == 'getactivewindow': return self.active
        if a[0] == 'windowactivate':
            self.active = a[-1]
            if a[-1] == 'W': self.title = self._t     # our tty title is set again on every attempt
        if a[0] == 'key':
            if a[1] == self.lose: self.lose = None; self.active = 'OTHER'          # owner clicks away once
            if a[1] == self.retitle: self.retitle = None; self.title = 'another tab'
        return ''
    def idle(self): return 0.0                                                    # owner always busy
def attempt(fx):
    global tp
    d2 = tempfile.mkdtemp(); tp = os.path.join(d2, 't.jsonl'); tty = os.path.join(d2, 'tty'); open(tty, 'w').close()
    now = time.time(); iso = lambda t: time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))
    open(tp, 'w').write(json.dumps({'timestamp': iso(now - 400)}) + '\n' + json.dumps({"type": "user", "timestamp": iso(now - 300), "message": {"content": "do it"}}) + '\n')
    os.utime(tp, (now - 60,) * 2)
    open(ho, 'w').write('x'); open(ac.ON, 'w').close()
    ac.tty_of = lambda pid: tty; ac.xdo = fx
    return ac.type_clear(1, tp, os.path.getsize(tp), now - 30)
KEYS = [('key', k) for k in ('slash', 'c', 'l', 'e', 'a', 'r', 'Return')]
sent = lambda fx: [c for c in fx.calls if c[0] == 'key']
fx = FakeX(); r = attempt(fx)
check('happy path: /clear key by key, then Return, focus handed back', r == 0 and sent(fx) == KEYS and fx.active == 'PREV')
check('11-27f owner typing / mouse busy does not stop it', r == 0)
fx = FakeX(lose_focus_after='c'); r = attempt(fx)
check('11-27f focus lost mid-typing -> retries: deletes its 2 keys, then types /clear', r == 0 and sent(fx)[-9:] == [('key', 'BackSpace')] * 2 + KEYS
      and sent(fx)[:2] == [('key', 'slash'), ('key', 'c')] and fx.calls.count(('key', 'Return')) == 1)
fx = FakeX(retitle_after='e'); r = attempt(fx)
check('11-27f tab changed mid-typing -> no Return into the other tab; retried', r == 0 and fx.calls.count(('key', 'Return')) == 1)
fx = FakeX(fail={'a'}); r = attempt(fx)
check('11-27f failed key -> retried, one Return', r == 0 and fx.calls.count(('key', 'Return')) == 1)
lk = ac.typing_lock(); fx = FakeX()
ac.GIVE_UP = 0.5; r = attempt(fx); ac.GIVE_UP = 600; lk.close()
check('another terminal typing (global lock held) -> waits, types nothing', r == 1 and not sent(fx))
d3 = tempfile.mkdtemp(); tp3 = os.path.join(d3, 't.jsonl')
open(tp3, 'w').write(json.dumps({'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - 2 * 86400))}) + '\n')
open(ho, 'w').write('x'); os.utime(ho, (time.time() - 25 * 3600,) * 2)
check('11-27b handover 25h old -> not fresh (the loader would reject it too)', not ac.handover_fresh(1, tp3))

CKEYS = [('key', k) for k in 'continue'] + [('key', 'Return')]
def cont(fx, pending=True):
    d4 = tempfile.mkdtemp(); tty = os.path.join(d4, 'tty'); open(tty, 'w').close(); pp = os.path.join(d4, 'pending-1-1-S.md')
    if pending: open(pp, 'w').write('h')
    open(ac.ON, 'w').close(); fx.title = fx._t = 'tagteam-continue-1'
    ac.tty_of = lambda pid: tty; ac.xdo = fx
    return ac.type_continue(1, pp, time.time())
fx = FakeX(); r = cont(fx)
check('11-27c continue: typed right away with the owner busy, then Return', r == 0 and sent(fx) == CKEYS and fx.active == 'PREV')
fx = FakeX(); r = cont(fx, pending=False)
check('11-27c continue: handover already delivered (owner typed first) -> types nothing', r == 0 and not sent(fx))
fx = FakeX(lose_focus_after='n'); r = cont(fx)
check('11-27f continue: focus lost mid-word -> deletes its keys, retries', r == 0 and fx.calls.count(('key', 'Return')) == 1 and ('key', 'BackSpace') in fx.calls)
fx = FakeX(); open(ac.OFF, 'w').close(); r = cont(fx); os.remove(ac.OFF)
check('11-27c continue: off switch -> types nothing', r == 1 and not sent(fx))
launched.clear(); pp = os.path.join(d, 'pending-x.md'); open(pp, 'w').write('h'); open(ac.ON, 'w').close()
check('11-27c arm_continue starts one typer when on', ac.arm_continue(1, pp) and len(launched) == 1 and '--continue' in launched[0][0])
os.remove(ac.ON)
check('11-27c arm_continue does nothing when auto-clear is off', not ac.arm_continue(1, pp) and len(launched) == 1)
print(f'{sum(res)} / {len(res)} passed'); sys.exit(0 if all(res) else 1)
