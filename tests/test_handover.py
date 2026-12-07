#!/usr/bin/env python3
"""End-to-end tests of the handover hooks, each in a throwaway HOME. Run: python3 tests/test_handover.py"""
import glob, json, os, re, subprocess, sys, tempfile, time, unittest

_HOME = tempfile.TemporaryDirectory()                     # in-process calls never touch the real ~/.claude
os.environ['HOME'] = _HOME.name
HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'hooks'); sys.path.insert(0, HOOKS)
import claude_pid as cp


def write(path, text):
    with open(path, 'w') as f: f.write(text)


def read(path):
    with open(path, errors='replace') as f: return f.read()


def run(hook, payload, home, pid, start=None):
    env = dict(os.environ, HOME=home, CLAUDE_PID_OVERRIDE=str(pid))
    env['CLAUDE_PID_START_OVERRIDE'] = str(start or 1000)   # hooks require a verified process start
    r = subprocess.run([os.path.join(HOOKS, hook)], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=20)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None
def ts(off): return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() + off))
def transcript(home, name, msgs):
    p = os.path.join(home, name)
    with open(p, 'w') as f:
        for kind, text, off, *extra in msgs:
            if kind == 'user': d = {"type": "user", "timestamp": ts(off), "message": {"content": text}}
            else: d = {"type": "assistant", "timestamp": ts(off), "message": {"content": [{"type": "text", "text": text}]}}
            if extra: d.update(extra[0])
            f.write(json.dumps(d) + '\n')
        f.write('not json\n')
    return p
def ctx(out): return out['hookSpecificOutput']['additionalContext'] if out else ''
def handover(home, pid, text, age=0):
    p = os.path.join(home, f'.claude/handovers/pid-{pid}.md'); write(p, text)
    if age:
        os.utime(p, (time.time() - age,) * 2)
        backdate(home, pid, age + 60)          # the session being cleared began before its handover was written
def backdate(home, pid, sec):
    sp = os.path.join(home, f'.claude/hooks/state/session-pid-{pid}.json')
    if os.path.exists(sp):
        st = json.loads(read(sp)); st['since'] = st.get('since', time.time()) - sec; write(sp, json.dumps(st))
def marker(home, pid, sid, start=1000):
    write(os.path.join(home, f'.claude/hooks/state/clear-{pid}-{start}-{sid}'), '')


def tu(off, tid, name, inp): return ('assistant', 'x', off, {"message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}})
def tr(off, tid, text, err=False): return ('user', 'x', off, {"message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": text, "is_error": err}]}})
def notif(off, task, status='completed'): return ('user', f'<task-notification>\n<task-id>{task}</task-id>\n<status>{status}</status>\n</task-notification>', off)
def safe(h, pid):
    env = dict(os.environ, HOME=h, CLAUDE_PID_OVERRIDE=str(pid), CLAUDE_PID_START_OVERRIDE='1000')
    r = subprocess.run([os.path.join(HOOKS, 'safe-to-clear.py'), '--json'], capture_output=True, text=True, env=env, timeout=20)
    return r.returncode, json.loads(r.stdout)

def nudge_out(h, ctx_tokens, model, aid=None):
    sid = 'S'
    d = os.path.join(h, 'proj'); os.makedirs(os.path.join(d, sid, 'subagents'), exist_ok=True)
    tp = os.path.join(d, sid + '.jsonl')
    path = os.path.join(d, sid, 'subagents', f'agent-{aid}.jsonl') if aid else tp
    line = {"type": "assistant", "message": {"model": model, "usage": {"input_tokens": ctx_tokens, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}
    write(path, json.dumps(line) + '\n')
    if aid and not os.path.exists(tp): write(tp, '')
    return run('context-nudge.py', {"session_id": sid, "transcript_path": tp, **({"agent_id": aid} if aid else {})}, h, 148)

def readguard(h, path, sid='S', **ti):
    env = dict(os.environ, HOME=h)
    r = subprocess.run([os.path.join(HOOKS, 'read-guard.py')], input=json.dumps({"session_id": sid, "tool_input": {"file_path": path, **ti}}),
                       capture_output=True, text=True, env=env, timeout=20)
    return json.loads(r.stdout) if r.stdout.strip() else None

GUARD_SPY = """
import builtins, runpy, sys, os
target = os.environ['SPY']; real = builtins.open
def spy(p, *a, **k):
    if os.fspath(p) == target if isinstance(p, (str, bytes, os.PathLike)) else False: sys.stderr.write('OPENED\\n')
    return real(p, *a, **k)
builtins.open = spy
sys.argv = [os.environ['GUARD']]; runpy.run_path(os.environ['GUARD'], run_name='__main__')
"""
def spied(h, path, **extra):
    env = dict(os.environ, HOME=h, SPY=path, GUARD=os.path.join(HOOKS, 'read-guard.py'))
    r = subprocess.run([sys.executable, '-c', GUARD_SPY], input=json.dumps({"session_id": "S", "tool_input": {"file_path": path}, **extra}),
                       capture_output=True, text=True, env=env, timeout=20)
    return (json.loads(r.stdout) if r.stdout.strip() else None), 'OPENED' in r.stderr


class HandoverTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.h = tmp.name; os.makedirs(os.path.join(self.h, '.claude/handovers'))

    def test_01_normal_handover_delivered_once(self):
        """Normal: handover written, clear, first prompt injects it."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'build X', -100), ('assistant', 'built X', -90)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 111)
        handover(h, 111, '# Handover: X\n## Next step\nship X')
        m = run('handover-load.py', {"session_id": "B", "transcript_path": "b"}, h, 111)
        assert 'Handover ready: Handover: X' in m['systemMessage'], m
        o = run('handover-inject.py', {"session_id": "B", "transcript_path": "b"}, h, 111); c = ctx(o)
        assert 'ship X' in c and 'Work after' not in c, c
        assert 'Handover loaded: Handover: X' in o.get('systemMessage', ''), o.get('systemMessage')
        o2 = run('handover-inject.py', {"session_id": "B", "transcript_path": "b"}, h, 111)
        assert ctx(o2) == '' and not (o2 or {}).get('systemMessage'), 'injected twice'

    def test_02_no_handover_rebuilt_from_transcript(self):
        """No handover written: rebuilt from transcript, names project handover file, warns."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'fix login page', -100), ('assistant', 'login page live', -90),
            ('assistant', 'x', -80, {"message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": "/s/HANDOVER.md"}}]}})])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 112)
        m = run('handover-load.py', {"session_id": "B"}, h, 112)
        assert 'no handover was written' in m['systemMessage'], m
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 112))
        assert 'login page live' in c and 'fix login page' in c and '/s/HANDOVER.md' in c and 'ask for their go' in c and 'Run no tools' in c, c

    def test_03_stale_handover_gets_later_work(self):
        """Stale handover: work after it is appended."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'old', -500), ('user', 'now do Y', 50), ('assistant', 'Y done', 60)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 113)
        handover(h, 113, '# Handover: old state', age=0)
        run('handover-load.py', {"session_id": "B"}, h, 113)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 113))
        assert 'old state' in c and 'Work after the handover' in c and 'Y done' in c and '] old' not in c, c

    def test_04_double_clear_keeps_the_handover(self):
        """Double /clear before any prompt: second session still gets it."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 114)
        handover(h, 114, '# Handover: keep me')
        run('handover-load.py', {"session_id": "B", "transcript_path": os.path.join(h, 'b.jsonl')}, h, 114)
        run('handover-load.py', {"session_id": "C", "transcript_path": os.path.join(h, 'c.jsonl')}, h, 114)
        c = ctx(run('handover-inject.py', {"session_id": "C"}, h, 114))
        assert 'keep me' in c, c

    def test_05_other_terminal_never_gets_it(self):
        """Other terminal never picks up this terminal handover."""
        h = self.h
        handover(h, 115, '# Handover: terminal 115 only')
        m = run('handover-load.py', {"session_id": "B"}, h, 999)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 999))
        assert m is None and c == '', (m, c)
        assert os.path.exists(os.path.join(h, '.claude/handovers/pid-115.md')), 'touched other terminal file'

    def test_06_handover_older_than_24h_ignored(self):
        """Handover older than 24h ignored, transcript fallback used."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('assistant', 'recent work', -10)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 116)
        handover(h, 116, '# Handover: ancient', age=25 * 3600)
        run('handover-load.py', {"session_id": "B"}, h, 116)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 116))
        assert 'ancient' not in c and 'recent work' in c, c

    def test_07_sidechain_tool_output_and_caveats_excluded(self):
        """Subagent lines, tool output and command caveats excluded."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('assistant', 'SIDECHAIN', -10, {"isSidechain": True}), ('user', '<local-command-caveat>x', -9),
                                      ('assistant', 'main text', -8)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 117)
        run('handover-load.py', {"session_id": "B"}, h, 117)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 117))
        assert 'main text' in c and 'SIDECHAIN' not in c and 'caveat' not in c, c

    def test_08_broken_input_exits_cleanly(self):
        """Broken input and missing transcript: exit 0, error logged, nothing injected."""
        h = self.h
        env = dict(os.environ, HOME=h, CLAUDE_PID_OVERRIDE='118', CLAUDE_PID_START_OVERRIDE='1000')
        for hook in ('handover-load.py', 'handover-inject.py'):
            r = subprocess.run([os.path.join(HOOKS, hook)], input='garbage', capture_output=True, text=True, env=env)
            assert r.returncode == 0 and r.stdout == '', (hook, r.stdout, r.stderr)
        log = read(os.path.join(h, '.claude/hooks/state/handover.log'))
        assert 'load_error' in log and 'inject_error' in log, log
        run('handover-inject.py', {"session_id": "A", "transcript_path": "/nope.jsonl"}, h, 118)
        assert run('handover-load.py', {"session_id": "B"}, h, 118) is None

    def test_09_huge_transcript_is_fast(self):
        """Huge transcript (100MB): under 2s, uses the end."""
        h = self.h
        p = os.path.join(h, 'big.jsonl')
        with open(p, 'w') as f:
            pad = json.dumps({"type": "user", "timestamp": ts(-999), "message": {"content": [{"type": "tool_result", "content": "x" * 5000}]}}) + '\n'
            for _ in range(20000): f.write(pad)
            f.write(json.dumps({"type": "assistant", "timestamp": ts(-1), "message": {"content": [{"type": "text", "text": "LAST WORDS"}]}}) + '\n')
        run('handover-inject.py', {"session_id": "A", "transcript_path": p}, h, 119)
        t = time.time(); run('handover-load.py', {"session_id": "B"}, h, 119); dt = time.time() - t
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 119))
        assert dt < 2 and 'LAST WORDS' in c, (dt, c[:200])

    def test_10_new_terminal_is_silent(self):
        """Brand-new terminal, no previous session: silent."""
        h = self.h
        assert run('handover-load.py', {"session_id": "B"}, h, 120) is None
        assert ctx(run('handover-inject.py', {"session_id": "B"}, h, 120)) == ''

    def test_11_code_mode_writes_and_virtual_jobs(self):
        """Code Mode: handover written inside REPL code is named; virtual cron + agent entries listed with IDs."""
        h = self.h
        code = "await $`echo x >> /work/notes/handover.md`; CronCreate({cron:'*/15 * * * *', prompt:'Read inbox.md', recurring:true})"
        tp = transcript(h, 'a.jsonl', [('user', 'project work', -100),
            ('assistant', 'x', -95, {"message": {"content": [{"type": "tool_use", "id": "r1", "name": "REPL", "input": {"code": code}}]}}),
            ('user', 'x', -94.9, {"message": {"content": [{"type": "tool_result", "tool_use_id": "r1", "content": "(dispatched #2)"}]}}),
            # Code Mode logs each inner call as its own (virtual) entry with a structured toolUseResult
            tu(-94.8, 'repl_c', 'CronCreate', {"cron": "*/15 * * * *", "prompt": "Read inbox.md", "recurring": True}),
            ('user', 'x', -94.7, {"isVirtual": True, "toolUseResult": {"id": "cafe0015", "recurring": True}, "message": {"content": [{"type": "tool_result", "tool_use_id": "repl_c", "content": ""}]}}),
            tu(-94.6, 'repl_a', 'Agent', {"description": "Checking open items", "subagent_type": "general-purpose"}),
            ('user', 'x', -94.5, {"isVirtual": True, "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": "an1", "outputFile": "/tmp/x/tasks/an1.output"}, "message": {"content": [{"type": "tool_result", "tool_use_id": "repl_a", "content": ""}]}}),
            tu(-94.4, 'repl_b', 'SendMessage', {"to": "an1", "message": "x"}),
            ('user', 'x', -94.3, {"toolUseResult": "Error: blocked by a hook", "message": {"content": [{"type": "tool_result", "tool_use_id": "repl_b", "content": ""}]}}),
            ('assistant', 'loop set', -90)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 121)
        run('handover-load.py', {"session_id": "B"}, h, 121)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 121))
        assert '/work/notes/handover.md' in c and 'cafe0015' in c and 'an1' in c and '/tmp/x/tasks/an1.output' in c and 'survive /clear' in c, c

    def test_12_jobs_section_after_the_handover(self):
        """Handover present + loop: handover first, jobs section after, src logged."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [tu(-95, 'c1', 'CronCreate', {"cron": "*/15 * * * *", "prompt": "tick"}), tr(-94, 'c1', 'Scheduled recurring job c1c1 (Every 15 minutes).')])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 122)
        handover(h, 122, '# Handover: nightly loop')
        run('handover-load.py', {"session_id": "B"}, h, 122)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 122))
        assert c.index('nightly loop') < c.index('Background work last seen') and 'tick' in c, c
        assert '"jobs"' in read(os.path.join(h, '.claude/hooks/state/handover.log'))

    def test_13_finished_shell_and_deleted_cron_dropped(self):
        """Finished shell and deleted cron dropped; live cron listed with its ID."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [
            tu(-100, 't1', 'Bash', {"command": "sleep 120", "run_in_background": True}), tr(-99, 't1', 'Command running in background with ID: bsh1. Output is being written to: /tmp/x/tasks/bsh1.output.'),
            tu(-98, 't2', 'CronCreate', {"cron": "* * * * *", "prompt": "tick"}), tr(-97, 't2', 'Scheduled recurring job c0ffee11 (Every minute).'),
            tu(-96, 't3', 'CronCreate', {"cron": "5 * * * *", "prompt": "gone"}), tr(-95, 't3', 'Scheduled recurring job dead0001 (Hourly).'),
            tu(-94, 't4', 'CronDelete', {"id": "dead0001"}), tr(-93, 't4', 'Cancelled job dead0001.'), notif(-90, 'bsh1'), ('assistant', 'ok', -80)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 131)
        run('handover-load.py', {"session_id": "B"}, h, 131)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 131))
        assert 'c0ffee11' in c and 'tick' in c and 'bsh1' not in c and 'gone' not in c and 'survive /clear' in c, c

    def test_14_safe_to_clear_lists_running_agents(self):
        """Safe-to-clear: blocked agent ignored, running agent listed, its notice removes it."""
        h = self.h
        msgs = [tu(-100, 'a1', 'Agent', {"description": "blocked one", "run_in_background": "true"}), tr(-99, 'a1', 'Blocked by a hook'),
                tu(-98, 'a2', 'Agent', {"description": "real work", "subagent_type": "Explore", "run_in_background": True}),
                tr(-97, 'a2', [{"type": "text", "text": "Async agent launched successfully.\nagentId: ag77 (internal)"}]),
                tu(-96, 'a3', 'Agent', {"description": "foreground"}), tr(-95, 'a3', [{"type": "text", "text": "done\nagentId: fg1"}])]
        tp = transcript(h, 'a.jsonl', msgs)
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 132)
        rc, o = safe(h, 132)
        assert rc == 0 and [j['id'] for j in o['jobs']] == ['ag77'], o
        tp = transcript(h, 'a.jsonl', msgs + [notif(-50, 'ag77')])
        rc, o = safe(h, 132); assert rc == 0 and o['jobs'] == [], o
        tp = transcript(h, 'a.jsonl', msgs + [notif(-50, 'ag77'), tu(-40, 's1', 'SendMessage', {"to": "ag77", "message": "more"}), tr(-39, 's1', 'sent')])
        rc, o = safe(h, 132); assert [j['id'] for j in o['jobs']] == ['ag77'], ('resumed agent should be live again', o)
        assert safe(h, 999)[0] == 3

    def test_15_job_from_two_clears_ago(self):
        """Job from two /clears ago still listed; its notice in a later session clears it."""
        h = self.h
        a = transcript(h, 'a.jsonl', [tu(-300, 't1', 'Bash', {"command": "make long", "run_in_background": True}), tr(-299, 't1', 'Command running in background with ID: blong.')])
        run('handover-inject.py', {"session_id": "A", "transcript_path": a}, h, 133)
        b = transcript(h, 'b.jsonl', [('user', 'other', -200)])
        run('handover-load.py', {"session_id": "B", "transcript_path": b}, h, 133)
        run('handover-inject.py', {"session_id": "B", "transcript_path": b}, h, 133)
        run('handover-load.py', {"session_id": "C", "transcript_path": os.path.join(h, 'c.jsonl')}, h, 133)
        c = ctx(run('handover-inject.py', {"session_id": "C"}, h, 133))
        assert 'blong' in c, c
        transcript(h, 'c.jsonl', [notif(-10, 'blong')])
        assert safe(h, 133)[1]['jobs'] == [], 'notice in later session should clear it'

    def test_16_quoted_notification_does_not_end_a_job(self):
        """Quoted notification (assistant text / tool output) does not end a live agent."""
        h = self.h
        q = '<task-notification>\n<task-id>ag9</task-id>\n<status>completed</status>\n</task-notification>'
        tp = transcript(h, 'a.jsonl', [tu(-100, 'a', 'Agent', {"description": "w", "run_in_background": True}), tr(-99, 'a', 'Async agent launched successfully.\nagentId: ag9'),
            ('assistant', 'example: ' + q, -90), tu(-89, 'b', 'Bash', {"command": "cat x"}), tr(-88, 'b', 'line ' + q)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 136)
        assert [j['kind'] for j in safe(h, 136)[1]['jobs']] == ['agent']

    def test_17_failed_stop_and_delete_change_nothing(self):
        """Failed TaskStop / CronDelete change nothing; successful ones do."""
        h = self.h
        base = [tu(-100, 'a', 'Agent', {"description": "w", "run_in_background": True, "name": "worker"}), tr(-99, 'a', 'Async agent launched successfully.\nagentId: ag1'),
                tu(-98, 'c', 'CronCreate', {"cron": "* * * * *", "prompt": "p"}), tr(-97, 'c', 'Scheduled recurring job cc1 (Every minute).'),
                tu(-90, 's', 'TaskStop', {"task_id": "worker"}), tr(-89, 's', 'no such task', True),
                tu(-88, 'd', 'CronDelete', {"id": "cc1"}), tr(-87, 'd', 'failed', True)]
        tp = transcript(h, 'a.jsonl', base)
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 137)
        rc, o = safe(h, 137); assert rc == 0 and len(o['jobs']) == 2, o
        transcript(h, 'a.jsonl', base + [tu(-80, 's2', 'TaskStop', {"task_id": "worker"}), tr(-79, 's2', 'stopped'),
                                         tu(-78, 'd2', 'CronDelete', {"id": "cc1"}), tr(-77, 'd2', 'deleted')])
        rc, o = safe(h, 137); assert rc == 0 and o['jobs'] == [], o

    def test_18_agent_survives_many_clears(self):
        """Agent survives 8 /clears in the record; interrupted launch (no result) is not a job."""
        h = self.h
        a = transcript(h, 'a.jsonl', [tu(-500, 'a', 'Agent', {"description": "long", "run_in_background": True}), tr(-499, 'a', 'Async agent launched successfully.\nagentId: agL'),
                                      tu(-498, 'b', 'Agent', {"description": "never ran", "run_in_background": True})])
        run('handover-inject.py', {"session_id": "S0", "transcript_path": a}, h, 138)
        for i in range(1, 9):
            t = transcript(h, f's{i}.jsonl', [('user', f'p{i}', -400 + i)])
            run('handover-load.py', {"session_id": f"S{i}", "transcript_path": t}, h, 138)
            run('handover-inject.py', {"session_id": f"S{i}", "transcript_path": t}, h, 138)
        rc, o = safe(h, 138); assert rc == 0 and [j['id'] for j in o['jobs']] == ['agL'], o

    def test_19_reused_pid_ignored(self):
        """Reused PID: old terminal state and handover ignored."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('assistant', 'old terminal work', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 139, start=1000)
        handover(h, 139, '# Handover: old terminal')
        assert run('handover-load.py', {"session_id": "B"}, h, 139, start=time.time() + 5) is None
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 139, start=time.time() + 5))
        assert c == '', c

    def test_20_first_prompt_before_the_loader(self):
        """First prompt arrives before the /clear loader: still gets the handover."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('assistant', 'race work', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 140)
        env = dict(os.environ, HOME=h, CLAUDE_PID_OVERRIDE='140', CLAUDE_PID_START_OVERRIDE='1000')
        inj = subprocess.Popen([os.path.join(HOOKS, 'handover-inject.py')], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
        inj.stdin.write(json.dumps({"session_id": "B"})); inj.stdin.close()
        time.sleep(0.5); run('handover-load.py', {"session_id": "B"}, h, 140)
        out = inj.stdout.read(); inj.stdout.close(); inj.wait(10)
        assert 'race work' in out, out

    def test_21_printed_launch_text_is_not_a_job(self):
        """Foreground output that prints launch text is not a job; Read of a handover is not a write."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [tu(-100, 'b', 'Bash', {"command": "grep x t.jsonl"}), tr(-99, 'b', 'user [{"content": "Command running in background with ID: fake1"}]'),
            tu(-98, 'f', 'Agent', {"description": "fg"}), tr(-97, 'f', 'Result text\nAsync agent launched mentioned\nagentId: fg1'),
            tu(-96, 'r', 'Read', {"file_path": "/x/handovers/pid-222.md"}), ('assistant', 'done', -90)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 141)
        rc, o = safe(h, 141); assert rc == 0 and o['jobs'] == [], o
        run('handover-load.py', {"session_id": "B"}, h, 141)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 141))
        assert 'pid-222' not in c and 'done' in c, c

    def test_22_launch_and_stop_edge_cases(self):
        """One-line agent launch, refused TaskStop text, foreground Bash with launch text, resume by name, early completion."""
        h = self.h
        msgs = [tu(-100, 'a', 'Agent', {"description": "w", "run_in_background": True, "name": "worker"}),
                tr(-99, 'a', 'Async agent launched successfully. agentId: one1 (internal ID)'),
                tu(-98, 's', 'TaskStop', {"task_id": "worker"}), tr(-97, 's', 'Blocked by a hook'),
                tu(-96, 'b', 'Bash', {"command": "cat saved.txt"}), tr(-95, 'b', 'Command running in background with ID: fake9'),
                notif(-94, 'early1'), tu(-93, 'e', 'Bash', {"command": "true", "run_in_background": True}), tr(-92, 'e', 'Command running in background with ID: early1')]
        tp = transcript(h, 'a.jsonl', msgs)
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 142)
        rc, o = safe(h, 142); assert rc == 0 and [j['id'] for j in o['jobs']] == ['one1'], o
        transcript(h, 'a.jsonl', msgs + [notif(-50, 'one1'), tu(-40, 'm', 'SendMessage', {"to": "worker", "message": "more"}), tr(-39, 'm', 'Message sent')])
        rc, o = safe(h, 142); assert rc == 0 and [j['id'] for j in o['jobs']] == ['one1'], ('resume by name', o)

    def test_23_state_from_older_versions(self):
        """State from the old code (chain, no book) still finds an agent from an earlier transcript."""
        h = self.h
        a = transcript(h, 'a.jsonl', [tu(-100, 'a', 'Agent', {"description": "w", "run_in_background": True}), tr(-99, 'a', 'Async agent launched successfully.\nagentId: old1')])
        b = transcript(h, 'b.jsonl', [('user', 'x', -50)])
        st = os.path.join(h, '.claude/hooks/state'); os.makedirs(st, exist_ok=True)
        write(os.path.join(st, 'session-pid-143.json'), json.dumps({"sid": "B", "tp": b, "ts": 0, "start": 1000, "chain": [a]}))
        assert [j['kind'] for j in safe(h, 143)[1]['jobs']] == ['agent']
        run('handover-load.py', {"session_id": "C", "transcript_path": os.path.join(h, 'c.jsonl')}, h, 143)
        c = ctx(run('handover-inject.py', {"session_id": "C"}, h, 143))
        assert 'old1' in c, c
        write(os.path.join(st, 'session-pid-144.json'), 'null')
        assert safe(h, 144)[0] == 3

    def test_24_paused_agent_is_not_done(self):
        """Agent launched without the flag counts; "waiting on its own background work" notice does not end it."""
        h = self.h
        w = '<task-notification>\n<task-id>ag5</task-id>\n<status>completed</status>\n<summary>Agent "x" is waiting on its own background work</summary>\n</task-notification>'
        msgs = [tu(-100, 'a', 'Agent', {"description": "Sleep 120 then reply"}), tr(-99, 'a', 'Async agent launched successfully. (meta)\nagentId: ag5 (internal)'), ('user', w, -90)]
        tp = transcript(h, 'a.jsonl', msgs)
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 145)
        rc, o = safe(h, 145); assert rc == 0 and [j['id'] for j in o['jobs']] == ['ag5'], o
        transcript(h, 'a.jsonl', msgs + [notif(-50, 'ag5')])
        rc, o = safe(h, 145); assert rc == 0 and [j['id'] for j in o['jobs']] == [], o

    def test_25_stale_warning_and_hold_rules(self):
        """Stale handover (40 min before end): warning added, newer tail kept, owner-questions rule injected."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'old', -3000), ('user', 'now do Y', -60), ('assistant', 'Y done', -50)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 146)
        handover(h, 146, '# Handover: old state', age=2400)
        run('handover-load.py', {"session_id": "B"}, h, 146)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 146))
        assert 'handover is stale' in c and 'Y done' in c and 'questions waiting on the owner' in c and 'owner deferral' in c, c

    def test_26_fresh_handover_no_stale_warning(self):
        """Fresh handover: no stale warning."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 147)
        handover(h, 147, '# Handover: fresh')
        run('handover-load.py', {"session_id": "B"}, h, 147)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 147))
        assert 'fresh' in c and 'handover is stale' not in c, c

    def test_27_subagent_checkpoint_on_1m_model(self):
        """Subagent: silent at 150k and 700k on a 1M model, checkpoint (not stop) at 810k."""
        h = self.h
        assert nudge_out(h, 150_000, 'claude-opus-5-5', 'ag1') is None
        assert nudge_out(h, 700_000, 'claude-opus-5-5', 'ag1') is None
        c = ctx(nudge_out(h, 810_000, 'claude-opus-5-5', 'ag1'))
        assert 'Progress checkpoint, not a stop' in c and '1000k window' in c and 'Do not report this as a context limit' in c, c

    def test_28_subagent_checkpoint_on_200k_model(self):
        """Subagent on a 200k model: checkpoint at 165k."""
        h = self.h
        c = ctx(nudge_out(h, 165_000, 'claude-haiku-4-5', 'ag2'))
        assert 'Progress checkpoint' in c and '200k window' in c, c

    def test_29_main_session_nudge_asks_for_the_sections(self):
        """Main session: still nudged at 100k, handover asks for questions/deferrals/written time."""
        h = self.h
        c = ctx(nudge_out(h, 101_000, 'claude-opus-5-5'))
        assert 'Questions waiting on the owner' in c and 'Owner deferrals (do not re-ask)' in c and '(written <YYYY-MM-DD HH:MM>)' in c, c

    def test_30_job_ended_mid_turn_not_listed(self):
        """Job finished mid-turn (only a queued_command notice) is not listed live."""
        h = self.h
        q = {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "task-notification",
             "prompt": "<task-notification>\n<task-id>ag9</task-id>\n<status>completed</status>\n</task-notification>"}}
        fake = {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt",
             "prompt": "<task-notification>\n<task-id>ag8</task-id>\n<status>completed</status>\n</task-notification>"}}
        msgs = [tu(-100, 'a', 'Agent', {"description": "job nine"}), tr(-99, 'a', 'Async agent launched successfully.\nagentId: ag9'),
                tu(-98, 'b', 'Agent', {"description": "job eight"}), tr(-97, 'b', 'Async agent launched successfully.\nagentId: ag8'),
                ('user', 'x', -90, q), ('user', 'x', -89, fake),
                tu(-88, 'c', 'Bash', {"command": "sleep 99", "run_in_background": True}), tr(-87, 'c', 'Command running in background with ID: bsh7. Output is being written to: /tmp/x/tasks/bsh7.output.'),
                ('user', 'x', -80, {"type": "queue-operation", "operation": "enqueue", "content": "<task-notification>\n<task-id>bsh7</task-id>\n<status>killed</status>\n</task-notification>"})]
        tp = transcript(h, 'a.jsonl', msgs)
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 150)
        rc, o = safe(h, 150); ids = [j['id'] for j in o['jobs']]
        assert 'ag9' not in ids and 'bsh7' not in ids and 'ag8' in ids, o

    def test_31_lost_hook_output_delivers_next_prompt(self):
        """Hook output lost (stdout closed): handover stays pending, next prompt delivers it."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 151)
        handover(h, 151, '# Handover: R\n## Questions waiting on the owner\n- q1')
        run('handover-load.py', {"session_id": "B"}, h, 151)
        rd, wr = os.pipe(); os.close(rd)                     # nobody reads the hook's answer
        env = dict(os.environ, HOME=h, CLAUDE_PID_OVERRIDE='151', CLAUDE_PID_START_OVERRIDE='1000')
        subprocess.run([os.path.join(HOOKS, 'handover-inject.py')], input=json.dumps({"session_id": "B"}).encode(), stdout=wr, stderr=subprocess.DEVNULL, env=env, timeout=20)
        os.close(wr)
        assert glob.glob(os.path.join(h, '.claude/handovers/pending-151-1000-B.md')), 'marked delivered although the output never left'
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 151))
        assert '# Handover: R' in c and 'questions waiting on the owner' in c, c[:300]

    def test_32_delayed_hook_from_left_session_does_nothing(self):
        """Delayed hook from a session already left: changes nothing, delivers nothing."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 152)
        handover(h, 152, '# Handover: once')
        run('handover-load.py', {"session_id": "B", "transcript_path": "b"}, h, 152)
        run('handover-load.py', {"session_id": "C", "transcript_path": "c"}, h, 152)
        assert run('handover-inject.py', {"session_id": "B", "transcript_path": "b"}, h, 152) is None
        st = json.loads(read(os.path.join(h, '.claude/hooks/state/session-pid-152.json')))
        assert st['sid'] == 'C' and st['prev']['sid'] == 'B', st
        assert 'once' in ctx(run('handover-inject.py', {"session_id": "C", "transcript_path": "c"}, h, 152))

    def test_33_killed_loader_rebuilt_on_first_prompt(self):
        """/clear loader killed before parking: first prompt rebuilds the handover."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 153)
        handover(h, 153, '# Handover: rescued', age=30)
        tb = transcript(h, 'b.jsonl', [('user', 'hi', 0)])
        marker(h, 153, 'B')                                  # the loader wrote its marker, then died
        c = ctx(run('handover-inject.py', {"session_id": "B", "transcript_path": tb}, h, 153))
        assert 'rescued' in c, c[:300]
        assert run('handover-inject.py', {"session_id": "B", "transcript_path": tb}, h, 153) is None

    def test_34_handover_not_injected_into_the_same_session(self):
        """Handover written mid-session is not injected into the same session."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 154)
        handover(h, 154, '# Handover: mine')
        assert run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 154) is None

    def test_35_long_handover_middle_cut(self):
        """Long handover: middle cut names the full file; tail names the previous transcript."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100), ('user', 'later work', 50)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 155)
        handover(h, 155, '# Handover: big\n' + 'x' * 20000 + '\n## Next step\nZ')
        run('handover-load.py', {"session_id": "B"}, h, 155)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 155))
        m = re.search(r'read the full handover: (\S+) \.\.\.', c)
        assert m and os.path.isfile(m.group(1)) and 'previous transcript: ' + tp in c, c[-600:]

    def test_36_subagent_on_unknown_model(self):
        """Subagent on an unknown model: checkpoint at 160k; proven 1M once past 200k."""
        h = self.h
        c = ctx(nudge_out(h, 165_000, 'some-new-model', 'ag3'))
        assert 'Progress checkpoint' in c and '200k window' in c, c
        assert nudge_out(h, 210_000, 'some-new-model', 'ag3') is None

    def test_37_resume_then_clear_does_not_hand_on_other_session(self):
        """/resume of another session, then /clear: the handover written in the first session is not handed on."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 160)
        handover(h, 160, '# Handover: belongs to A')
        time.sleep(0.05)
        tb = transcript(h, 'b.jsonl', [('user', 'unrelated work in B', -10), ('assistant', 'B reply', -5)])
        assert run('handover-inject.py', {"session_id": "B", "transcript_path": tb}, h, 160) is None   # resume: no clear marker
        run('handover-load.py', {"session_id": "C"}, h, 160)
        c = ctx(run('handover-inject.py', {"session_id": "C"}, h, 160))
        assert 'belongs to A' not in c and 'unrelated work in B' in c, c[:400]

    def test_38_preamble_hold_rules(self):
        """Preamble: a hold overrides earlier decisions; no tools before the user replies."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 161)
        handover(h, 161, '# Handover: H\n## Owner decisions this session\n- go on X\n## Next step\nwait for owner sudo. owner go: no')
        run('handover-load.py', {"session_id": "B"}, h, 161)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 161))
        assert 'Run no tools before the user replies' in c and 'A hold overrides any earlier owner decision' in c and 'not approval' in c, c[:600]

    def test_39_job_list_last_seen_and_pruned(self):
        """Job list says last seen; agent whose output ended long ago is pruned; recent one shows evidence."""
        h = self.h
        os.makedirs(os.path.join(h, 'tasks'))
        out_old, out_new = os.path.join(h, 'tasks', 'agold.output'), os.path.join(h, 'tasks', 'agnew.output')
        end = json.dumps({"type": "assistant", "message": {"stop_reason": "end_turn", "content": []}}) + '\n'
        write(out_old, end); os.utime(out_old, (time.time() - 7 * 3600,) * 2); write(out_new, end)
        msgs = [tu(-100, 'a', 'Agent', {"description": "old", "run_in_background": True}), tr(-99, 'a', f'Async agent launched successfully.\nagentId: agold\noutput_file: {out_old}'),
                tu(-98, 'b', 'Agent', {"description": "new", "run_in_background": True}), tr(-97, 'b', f'Async agent launched successfully.\nagentId: agnew\noutput_file: {out_new}')]
        tp = transcript(h, 'a.jsonl', msgs)
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 162)
        handover(h, 162, '# Handover: jobs')
        run('handover-load.py', {"session_id": "B"}, h, 162)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 162))
        assert 'last seen at /clear' in c and 'Not a live status' in c and 'agnew' in c and 'probably finished' in c and 'agold' not in c, c[-900:]
        assert 'overrides any job list' not in c

    def test_40_secrets_redacted_and_files_private(self):
        """Secrets redacted; Bash job keeps description only; files owner-only."""
        h = self.h
        secret = 'sk-ant-api03-' + 'A' * 40
        msgs = [('user', f'use API_KEY={secret} please', -100), ('assistant', f'Bearer {"b" * 30} and https://u:pw123456@host/x', -95),
                tu(-90, 's', 'Bash', {"command": f"curl -H 'x: {secret}' https://x", "description": "Fetch thing", "run_in_background": True}),
                tr(-89, 's', 'Command running in background with ID: bsec1')]
        tp = transcript(h, 'a.jsonl', msgs)
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 163)
        run('handover-load.py', {"session_id": "B"}, h, 163)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 163))
        allfiles = ''.join(read(os.path.join(dp, f)) for dp, _, fs in os.walk(os.path.join(h, '.claude')) for f in fs)
        assert secret not in c and secret not in allfiles and 'pw123456' not in c and 'b' * 30 not in c and '[REDACTED]' in c, c[-800:]
        assert 'Fetch thing' in c and 'curl' not in c, c[-500:]
        for dp, ds, fs in os.walk(os.path.join(h, '.claude')):
            for x in ds: assert not os.stat(os.path.join(dp, x)).st_mode & 0o077, (dp, x)
            for x in fs: assert not os.stat(os.path.join(dp, x)).st_mode & 0o077, (dp, x)

    def test_41_long_message_never_cut_inside_code(self):
        """Long message: never cut inside a code block, cut is marked with where the full text is."""
        h = self.h
        long = 'intro ' * 660 + '\n```\n' + 'echo step\n' * 20 + 'sudo install -m644 a b && sudo apparmor_parser -r b\n```\n' + 'more ' * 400
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100), ('assistant', long, -90)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 164)
        handover(h, 164, '# Handover: cut', age=0)
        os.utime(os.path.join(h, '.claude/handovers/pid-164.md'), (time.time() - 200,) * 2)
        run('handover-load.py', {"session_id": "B"}, h, 164)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 164))
        assert 'sudo apparmor_parser -r b\n```' in c and 'more chars cut; full text: ' + tp in c, c[-700:]

    def test_42_lock_held_loader_backs_off(self):
        """Lock held by another hook: loader does not touch state; first prompt still delivers later."""
        h = self.h
        import fcntl
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 165)
        handover(h, 165, '# Handover: locked', age=30)
        f = open(os.path.join(h, '.claude/hooks/state/lock-165'), 'w'); fcntl.flock(f, fcntl.LOCK_EX)
        env = dict(os.environ, HOME=h, CLAUDE_PID_OVERRIDE='165', CLAUDE_PID_START_OVERRIDE='1000')
        t0 = time.time()
        r = subprocess.run([os.path.join(HOOKS, 'handover-load.py')], input=json.dumps({"session_id": "B"}), capture_output=True, text=True, env=env, timeout=40)
        assert r.stdout == '' and not glob.glob(os.path.join(h, '.claude/handovers/pending-*')), r.stdout
        f.close()
        tb = transcript(h, 'b.jsonl', [('user', 'hi', 0)])
        c = ctx(run('handover-inject.py', {"session_id": "B", "transcript_path": tb}, h, 165))
        assert 'locked' in c, c[:300]

    def test_43_no_verifiable_process_start(self):
        """No verifiable process start: nothing delivered (no PID-only match)."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 999999)
        handover(h, 999999, '# Handover: not mine')
        marker(h, 999999, 'B')
        env = dict(os.environ, HOME=h, CLAUDE_PID_OVERRIDE='999999')   # same terminal, but its start is now unreadable
        for hook in ('handover-load.py', 'handover-inject.py'):
            r = subprocess.run([os.path.join(HOOKS, hook)], input=json.dumps({"session_id": "B"}), capture_output=True, text=True, env=env, timeout=40)
            assert r.returncode == 0 and r.stdout == '', (hook, r.stdout)

    def test_44_loader_killed_mid_write(self):
        """Loader killed mid-write (.tmp left): rebuilt, not stranded."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 167)
        handover(h, 167, '# Handover: after crash', age=30)
        pend = glob.glob(os.path.join(h, '.claude/handovers')) and os.path.join(h, '.claude/handovers', 'pending-167-1000-B.md')
        write(pend + '.tmp', 'half')
        run('handover-load.py', {"session_id": "B"}, h, 167)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 167))
        assert 'after crash' in c and not os.path.exists(pend + '.tmp'), c[:300]

    def test_45_loader_timed_out_without_handover(self):
        """Loader timed out and no handover was written: first prompt still rebuilds from the transcript."""
        h = self.h
        import fcntl
        tp = transcript(h, 'a.jsonl', [('user', 'please do the thing', -100), ('assistant', 'doing it', -90)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 168)
        f = open(os.path.join(h, '.claude/hooks/state/lock-168'), 'w'); fcntl.flock(f, fcntl.LOCK_EX)
        env = dict(os.environ, HOME=h, CLAUDE_PID_OVERRIDE='168', CLAUDE_PID_START_OVERRIDE='1000')
        subprocess.run([os.path.join(HOOKS, 'handover-load.py')], input=json.dumps({"session_id": "B"}), capture_output=True, text=True, env=env, timeout=40)
        f.close()
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 168))
        assert 'please do the thing' in c and 'No handover was written' in c, c[:300]

    def test_46_nudge_skips_zero_usage_record(self):
        """Nudge skips a trailing zero-usage record."""
        h = self.h
        d = os.path.join(h, 'proj'); os.makedirs(d, exist_ok=True); tp = os.path.join(d, 'Z.jsonl')
        real = {"type": "assistant", "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 150_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}
        synth = {"type": "assistant", "message": {"model": "<synthetic>", "usage": {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}
        write(tp, json.dumps(real) + '\n' + json.dumps(synth) + '\n')
        c = ctx(run('context-nudge.py', {"session_id": "Z", "transcript_path": tp}, h, 169))
        assert 'Context is at 150k' in c, c

    def test_47_read_guard(self):
        """Read-guard: refuses once, retry passes without opening the file; huge line, unterminated last line, subagents."""
        h = self.h
        big = os.path.join(h, 'big.txt'); write(big, 'x\n' * 500)
        out, opened = spied(h, big)
        assert out['hookSpecificOutput']['permissionDecision'] == 'deny' and opened
        out, opened = spied(h, big)
        assert out is None and not opened, 'retry opened the file again'
        one = os.path.join(h, 'one.txt'); write(one, 'y' * 500_000)
        assert 'bytes' in readguard(h, one)['hookSpecificOutput']['permissionDecisionReason']
        small = os.path.join(h, 'small.txt'); write(small, 'z\n' * 10)
        assert readguard(h, small) is None and readguard(h, big, limit=50) is None
        edge = os.path.join(h, 'edge.txt'); write(edge, 'w\n' * 400 + 'last line, no newline')
        assert readguard(h, edge, sid='S2') is not None, '401 lines (400 newlines) passed'
        fresh = os.path.join(h, 'fresh.txt'); write(fresh, 'q\n' * 900)
        out, opened = spied(h, fresh, agent_id='ag')
        assert out is None and not opened                     # subagents bypass, on a path never seen before
        st = os.path.join(h, '.claude/hooks/state')
        assert all(os.stat(os.path.join(st, x)).st_mode & 0o077 == 0 for x in os.listdir(st) if x.startswith('read-guard-'))

    def test_48_handwritten_handover_archived_redacted(self):
        """Handwritten handover with a key: archive is redacted, raw file gone, clipped pointer leads to the redacted copy."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', 'u', -100)])
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 170)
        key = 'sk-ant-' + 'Q' * 30
        handover(h, 170, '# Handover: K\nkey ' + key + '\nPASSWORD="two words"\n' + 'x' * 20000)
        run('handover-load.py', {"session_id": "B"}, h, 170)
        c = ctx(run('handover-inject.py', {"session_id": "B"}, h, 170))
        m = re.search(r'read the full handover: (\S+) \.\.\.', c)
        assert m and os.path.isfile(m.group(1)), c[:300]
        for f in glob.glob(os.path.join(h, '.claude/handovers/*')):
            body = read(f); assert key not in body and 'two words' not in body, f
        assert not os.path.exists(os.path.join(h, '.claude/handovers/pid-170.md'))

    def test_49_redaction_patterns(self):
        """Redaction: quoted, spaced and numeric credential values; ordinary counters untouched."""
        h = self.h
        for t in ('{"password": "sample dummy pass"}', 'PASSWORD="sample dummy pass"', 'PASSWORD=123456789', "db_passwd: 'a b c d'", 'API_KEY=abcdef12'):
            assert 'REDACTED' in cp.redact(t) and 'sample' not in cp.redact(t) and '123456789' not in cp.redact(t), cp.redact(t)
        for t in ('max_tokens: 4096', 'input_tokens=123456', 'tests pass: 47/47', 'token_count=99999', 'author: someone'):
            assert cp.redact(t) == t, cp.redact(t)

    def test_50_private_tightens_own_files_only(self):
        """private(): TaGTeam's own loose files in an already-private dir are tightened; other files are left alone."""
        h = self.h
        d = os.path.join(h, 'priv'); os.makedirs(d, mode=0o700)
        f, other = os.path.join(d, 'pid-1.md'), os.path.join(d, 'other-hook-helper')
        for x, mode in ((f, 0o664), (other, 0o755)): write(x, ''); os.chmod(x, mode)
        cp.private(d)
        assert os.stat(f).st_mode & 0o777 == 0o600, oct(os.stat(f).st_mode)
        assert os.stat(other).st_mode & 0o777 == 0o755, 'a file of another hook was changed'
        os.chmod(f, 0o664); cp.private(d, files=False)
        assert os.stat(f).st_mode & 0o777 == 0o664, 'files=False must not scan the folder'
        st = os.path.join(h, '.claude/hooks/state'); os.makedirs(st)
        helper = os.path.join(st, 'helper.sh'); write(helper, ''); os.chmod(helper, 0o755)
        run('handover-inject.py', {"session_id": "A", "transcript_path": "a"}, h, 173)
        run('handover-load.py', {"session_id": "B"}, h, 173)
        assert os.stat(helper).st_mode & 0o777 == 0o755, 'the hooks changed a shared state file they do not own'

    def test_51_transcript_tail(self):
        """Transcript tail: a typed prompt starting with < is kept; a short last reply does not hide the instruction before 5 MB of tool output."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [('user', '<task>keep this request</task>', -100)])
        assert any('keep this request' in t for _, t in cp.transcript_tail(tp)[0])
        tp2 = transcript(h, 'b.jsonl', [('user', 'the real instruction', -100), ('user', 'x', -90, {"message": {"content": [{"type": "tool_result", "tool_use_id": "t", "content": "o" * 5_000_000}]}}),
                                        ('assistant', 'ok', -80)])
        out = [t for _, t in cp.transcript_tail(tp2)[0]]
        assert 'the real instruction' in out and 'ok' in out, out

    def test_52_cut_never_leaves_partial_code_block(self):
        """Cut: a code block too long to keep is left out, never shown as a closed partial block."""
        h = self.h
        s = 'intro\n```\nrm -rf /tmp/x && ' + 'y' * 5000 + '\n```\nend'
        c = cp.cut(s, 100, 'F')
        assert '```' not in c and 'left out, not shortened' in c and 'full text: F' in c, c

    def test_53_job_book_edge_cases(self):
        """Jobs: failed structured SendMessage does not revive an agent; paused agent survives 6h quiet; missing transcript stays flagged."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [tu(-100, 'a', 'Agent', {"description": "w"}), tr(-99, 'a', 'done. agentId: fg1'),
            tu(-50, 's', 'SendMessage', {"to": "fg1", "message": "more"}), ('user', 'x', -49, {"message": {"content": [{"type": "tool_result", "tool_use_id": "s", "content": "no"}]}, "toolUseResult": {"success": False, "message": "agent not running"}})])
        book, ok = cp.running_jobs([tp])
        assert 'fg1' not in book['live'] and 'fg1' in book['done'], book
        out = os.path.join(h, 'ag.output'); write(out, json.dumps({"type": "assistant", "message": {"stop_reason": "end_turn"}}) + '\n')
        os.utime(out, (time.time() - 7 * 3600,) * 2)
        b = {'live': {'p1': {"kind": "agent", "id": "p1", "ts": 1, "desc": "d", "output": out, "paused": True}}, 'done': {}}
        assert 'p1' in cp.prune_finished(b)['live']
        os.utime(out, (time.time() - 49 * 3600,) * 2); assert 'p1' not in cp.prune_finished(b)['live']
        run('handover-inject.py', {"session_id": "A", "transcript_path": os.path.join(h, 'gone.jsonl')}, h, 171)
        run('handover-load.py', {"session_id": "B"}, h, 171)
        tb = transcript(h, 'b.jsonl', [('user', 'fine', -10)])
        run('handover-inject.py', {"session_id": "B", "transcript_path": tb}, h, 171)
        run('handover-load.py', {"session_id": "C"}, h, 171)
        c = ctx(run('handover-inject.py', {"session_id": "C"}, h, 171))
        assert 'may be incomplete' in c and 'None recorded as running' not in c, c[-400:]

    def test_54_parallel_nudges_once(self):
        """Nudge: parallel tool hooks in one bucket nudge once."""
        h = self.h
        d = os.path.join(h, 'proj'); os.makedirs(d, exist_ok=True); tp = os.path.join(d, 'N.jsonl')
        write(tp, json.dumps({"type": "assistant", "message": {"model": "claude-opus-5-5", "usage": {"input_tokens": 120_000}}}) + '\n')
        env = dict(os.environ, HOME=h, CLAUDE_PID_OVERRIDE='172', CLAUDE_PID_START_OVERRIDE='1000')
        ps = [subprocess.Popen([os.path.join(HOOKS, 'context-nudge.py')], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env) for _ in range(6)]
        outs = [p.communicate(json.dumps({"session_id": "N", "transcript_path": tp}))[0] for p in ps]
        assert sum(1 for o in outs if o.strip()) == 1, outs

    def test_55_quoted_paused_words_in_result_still_end_agent(self):
        """Completion notice whose result quotes "waiting on its own background work" still ends the agent."""
        h = self.h
        tp = transcript(h, 'a.jsonl', [tu(-100, 'a', 'Agent', {"description": "w", "run_in_background": True}), tr(-99, 'a', 'Async agent launched successfully.\nagentId: q1'),
            ('user', '<task-notification>\n<task-id>q1</task-id>\n<status>completed</status>\n<summary>finished</summary>\n<result>finding: an agent waiting on its own background work is pruned</result>\n</task-notification>', -50)])
        book, ok = cp.running_jobs([tp])
        assert 'q1' not in book['live'], book

    def test_56_sweep_and_log_roll(self):
        """Sweep: closed terminals and old sessions go after 7 days; live, fresh and unrelated files stay; log rolls."""
        h = self.h
        st, hd = os.path.join(h, '.claude/hooks/state'), os.path.join(h, '.claude/handovers'); os.makedirs(st, exist_ok=True)
        dead, live, old = 999999999, os.getpid(), time.time() - 8 * 86400
        files = {f'{st}/lock-{dead}': 0, f'{st}/session-pid-{dead}.json': 0, f'{st}/auto-clear-{dead}': 0, f'{hd}/pid-{dead}.md': 0,
                 f'{hd}/pending-{dead}-1000-S.md': 0, f'{st}/ctx-abc': 0, f'{st}/read-guard-abc': 0,
                 f'{st}/lock-{live}': 1, f'{st}/ctx-new': 1, f'{hd}/pid-{dead + 1}.md': 1, f'{st}/auto-clear-on': 1, f'{hd}/notes.md': 1}
        for f, keep in files.items():
            write(f, 'x')
            if f.endswith(('ctx-new', f'pid-{dead + 1}.md', f'lock-{live}')): continue   # fresh ones
            os.utime(f, (old, old))
        write(f'{st}/handover.log', '{"event":"old"}\n' * 10)
        env = dict(os.environ, HOME=h)
        code = 'import claude_pid as c; c.LOG_MAX = 50; c.expire_copies()'
        r = subprocess.run([sys.executable, '-c', code], cwd=HOOKS, env=env, capture_output=True, text=True); assert r.returncode == 0, r.stderr
        for f, keep in files.items(): assert os.path.exists(f) == bool(keep), (f, keep)
        assert os.path.exists(f'{st}/handover.log.1') and not os.path.exists(f'{st}/handover.log')
        sys.path.insert(0, HOOKS); import importlib.util as iu
        spec = iu.spec_from_file_location('ts_', os.path.join(HOOKS, 'tagteam-savings.py')); m = iu.module_from_spec(spec); spec.loader.exec_module(m)
        write(f'{st}/handover.log', '{"event":"new"}\n')
        ev = [json.loads(l)['event'] for l in m.log_lines(os.path.join(h, '.claude'))]
        assert ev == ['old'] * 10 + ['new'], ev

    def test_57_early_clear_waits_for_the_user(self):
        """Early clear (no handover): says it may be unplanned, gives /resume, 25 messages, never arms auto-continue."""
        h = self.h
        msgs = [('user' if i % 2 == 0 else 'assistant', f'm{i}', -600 + i) for i in range(40)]
        tp = transcript(h, 'a.jsonl', msgs)
        run('handover-inject.py', {"session_id": "A", "transcript_path": tp}, h, 111)
        os.makedirs(os.path.join(h, '.claude/hooks/state'), exist_ok=True); write(os.path.join(h, '.claude/hooks/state/auto-clear-on'), '')
        m = run('handover-load.py', {"session_id": "B", "transcript_path": "b"}, h, 111)
        assert 'no handover was written' in m['systemMessage'] and "type 'continue'" in m['systemMessage'], m
        c = ctx(run('handover-inject.py', {"session_id": "B", "transcript_path": "b"}, h, 111))
        assert 'may have been unplanned' in c and '/resume A' in c and 'm15' in c and 'm14' not in c, c
        log = read(os.path.join(h, '.claude/hooks/state/handover.log'))
        assert 'auto_continue_armed' not in log, log

    def test_59_clear_keeps_the_session_name(self):
        """/clear keeps the session name: the /rename name, else the auto title; a double /clear keeps it too. The loader
        only parks it (Claude Code does not save a SessionStart title); the first prompt applies it, once."""
        h = self.h
        def title(out): return ((out or {}).get('hookSpecificOutput') or {}).get('sessionTitle')
        def named(name, msgs, *titles):
            tp = transcript(h, name, msgs)
            with open(tp, 'a') as f:
                for kind, t in titles:
                    key = 'customTitle' if kind == 'custom-title' else 'aiTitle'
                    f.write(json.dumps({"type": kind, key: t, "sessionId": name[:-6]}) + '\n')
            return tp
        def first(sid, pid, **kw): return run('handover-inject.py', dict({"session_id": sid}, **kw), h, pid)
        tp = named('A.jsonl', [('user', 'u', -100), ('assistant', 'the -title" text is not a title', -90)],
                   ('ai-title', 'Auto name'), ('custom-title', 'old name'), ('custom-title', 'billing fix continue here'))
        first('A', 131, transcript_path=tp)
        handover(h, 131, '# Handover: X')
        m = run('handover-load.py', {"session_id": "B", "transcript_path": os.path.join(h, 'B.jsonl')}, h, 131)
        assert title(m) is None and 'Handover ready' in m['systemMessage'], m        # SessionStart: parked, not sent
        run('handover-load.py', {"session_id": "C", "transcript_path": os.path.join(h, 'C.jsonl')}, h, 131)
        m = first('C', 131)
        assert title(m) == 'billing fix continue here', m                 # B never wrote a transcript: the name comes from A
        assert m['hookSpecificOutput']['hookEventName'] == 'UserPromptSubmit' and 'Handover: X' in ctx(m), m
        assert first('C', 131) is None                                    # applied once
        # no /rename: the auto title; nothing to hand over: still named, with no handover
        tp = named('D.jsonl', [], ('ai-title', 'Dashboard review'))
        first('D', 132, transcript_path=tp)
        assert run('handover-load.py', {"session_id": "E"}, h, 132) is None
        m = first('E', 132)
        assert title(m) == 'Dashboard review' and 'systemMessage' not in m and 'additionalContext' not in m['hookSpecificOutput'], m
        # a name the user cleared is not brought back from an older session
        tp = named('F.jsonl', [('user', 'u', -100)], ('custom-title', 'older'))
        first('F', 133, transcript_path=tp)
        run('handover-load.py', {"session_id": "G", "transcript_path": named('G.jsonl', [('user', 'u', -50)],
            ('custom-title', ''), ('ai-title', 'Fresh topic'))}, h, 133)
        first('G', 133, transcript_path=os.path.join(h, 'G.jsonl'))
        run('handover-load.py', {"session_id": "H", "transcript_path": os.path.join(h, 'H.jsonl')}, h, 133)
        assert title(first('H', 133)) == 'Fresh topic'
        # the session already has the name: not sent again
        run('handover-load.py', {"session_id": "K", "transcript_path": os.path.join(h, 'K.jsonl')}, h, 133)
        assert first('K', 133, session_title='Fresh topic') is None
        # the loader died after its marker: the first prompt finds the name itself
        marker(h, 133, 'L')
        assert title(first('L', 133)) == 'Fresh topic'
        # no name anywhere: nothing set
        tp = transcript(h, 'I.jsonl', [('user', 'u', -100)])
        first('I', 134, transcript_path=tp)
        run('handover-load.py', {"session_id": "J"}, h, 134)
        assert title(first('J', 134)) is None
        lg = read(os.path.join(h, '.claude/hooks/state/handover.log'))
        assert 'title_parked' in lg and 'title_applied' in lg and 'title_already' in lg and 'title_error' not in lg, [l for l in lg.splitlines() if 'title' in l]
        left = [os.path.basename(f) for f in glob.glob(os.path.join(h, '.claude/hooks/state/title-*'))]
        assert left == ['title-131-1000-B'], left           # only the session cleared before its first prompt (expires in 7 days)

    def test_58_state_not_saved_leaves_the_handover_for_a_retry(self):
        """The terminal state cannot be saved: nothing is built from stale state and the handwritten source stays."""
        h = self.h
        st = os.path.join(h, '.claude/hooks/state'); os.makedirs(os.path.join(st, 'session-pid-174.json'))   # blocks the save
        handover(h, 174, '# Handover: keep for retry')
        assert run('handover-load.py', {"session_id": "B"}, h, 174) is None
        assert run('handover-inject.py', {"session_id": "B"}, h, 174) is None
        assert os.path.exists(os.path.join(h, '.claude/handovers/pid-174.md')), 'source archived although nothing was recorded'
        assert not glob.glob(os.path.join(h, '.claude/handovers/pending-174-*')), 'built from stale state'
        assert 'record_error' in read(os.path.join(st, 'handover.log'))


if __name__ == '__main__':
    r = unittest.main(exit=False, verbosity=2).result
    print(f'{r.testsRun - len(r.failures) - len(r.errors)} / {r.testsRun} passed')
    sys.exit(0 if r.wasSuccessful() else 1)
