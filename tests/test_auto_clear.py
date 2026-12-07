#!/usr/bin/env python3
"""Auto-clear gating and the typers, against a fake X backend: no X display, no real keystrokes.
Run: python3 tests/test_auto_clear.py"""
import io, json, os, sys, tempfile, time, unittest
from unittest import mock

_HOME = tempfile.TemporaryDirectory()                     # never touch the real ~/.claude
os.environ['HOME'] = _HOME.name
os.environ['CLAUDE_PID_START_OVERRIDE'] = '1'
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'hooks'))
import autotype as ac

TITLE = 'tagteam-clear-1'
KEYS = [('key', k) for k in ('slash', 'c', 'l', 'e', 'a', 'r', 'Return')]
CKEYS = [('key', k) for k in 'continue'] + [('key', 'Return')]
iso = lambda t: time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))


class FakeX:
    """Stands in for xdotool. One terminal window 'W'; 'PREV' has focus at the start.
    fail: keys whose first press fails. lose_focus_after: after this key, focus moves to another window once.
    retitle_after: after this key, the window shows another tab once."""
    def __init__(self, fail=(), lose_focus_after=None, retitle_after=None, title=TITLE):
        self.active, self.calls, self.fail = 'PREV', [], list(fail)
        self.lose, self.retitle = lose_focus_after, retitle_after
        self.title = self.our_title = title

    def __call__(self, *a):
        self.calls.append(a)
        if a[0] == 'key' and a[1] in self.fail:
            self.fail.remove(a[1])
            return None
        if a[0] == 'search': return 'W'
        if a[:2] == ('getactivewindow', 'getwindowname'): return self.title if self.active == 'W' else 'other'
        if a[0] == 'getactivewindow': return self.active
        if a[0] == 'windowactivate':
            self.active = a[-1]
            if a[-1] == 'W': self.title = self.our_title     # our tab title is set again on every attempt
        if a[0] == 'key':
            if a[1] == self.lose:
                self.lose, self.active = None, 'OTHER'
            if a[1] == self.retitle:
                self.retitle, self.title = None, 'another tab'
        return ''

    def keys(self):
        return [c for c in self.calls if c[0] == 'key']


class AutoClearTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.d = d = tmp.name
        self.ho = os.path.join(d, 'pid-1.md')
        self.launched = []
        for name, value in {'OFF': os.path.join(d, 'off'), 'ON': os.path.join(d, 'on'),
                            'H': lambda *p: os.path.join(d, p[-1]), 'handover_path': lambda pid=None: self.ho,
                            'claude_pid': lambda: 1, 'log': lambda *a, **k: None, 'load_state': lambda pid=None: {},
                            'spawn': lambda *a: self.launched.append(a)}.items():
            p = mock.patch.object(ac, name, value); p.start(); self.addCleanup(p.stop)

    def write(self, path, text):
        with open(path, 'w') as f: f.write(text)

    def run_hook(self, d):
        with mock.patch('sys.stdin', io.StringIO(json.dumps(d))), mock.patch('sys.stdout', new_callable=io.StringIO) as out:
            ac.hook()
        return out.getvalue()

    def stop(self, tp, sid='S1'):
        """Run the Stop hook; returns what it printed."""
        return self.run_hook({"hook_event_name": "Stop", "transcript_path": tp, "session_id": sid})

    def prompt(self, tp, text, sid='S1'):
        """Run the UserPromptSubmit hook; returns what it printed."""
        return self.run_hook({"hook_event_name": "UserPromptSubmit", "transcript_path": tp, "session_id": sid, "prompt": text})

    def transcript(self):
        tp = os.path.join(self.d, 't.jsonl'); self.write(tp, json.dumps({'timestamp': iso(time.time())}) + '\n')
        return tp

    # ---- Stop hook gating ----
    def test_stop_hook_waits_only_when_on_with_a_fresh_handover_and_types_nothing(self):
        tp = self.transcript()
        time.sleep(0.05); self.write(self.ho, 'x')
        self.assertEqual(self.stop(tp), '', 'off by default: not armed even with a fresh handover')
        os.remove(self.ho); self.write(ac.ON, '')
        self.assertEqual(self.stop(tp), '', 'no handover: not armed')
        time.sleep(0.05); self.write(self.ho, 'x')
        self.assertIn('next message', self.stop(tp), 'fresh handover: waits for the user')
        self.assertEqual(self.launched, [], 'nothing is typed while the user reads')
        self.assertEqual(ac.read_marker(1), {'sid': 'S1', 'state': 'waiting'})
        self.assertEqual(self.stop(tp), '', 'second Stop in the same session: already waiting')
        self.assertIn('next message', self.stop(tp, sid='S2'), 'a marker from another session is replaced')
        os.remove(os.path.join(self.d, 'auto-clear-1')); self.write(ac.OFF, '')
        self.assertEqual(self.stop(tp), '', 'off switch: not armed')
        self.assertEqual(self.launched, [])

    def waiting(self):
        """A session that wrote its handover, then showed a long answer after it; the Stop hook is waiting."""
        tp = os.path.join(self.d, 'w.jsonl'); now = time.time()
        self.write(self.ho, '# Handover: x\n'); os.utime(self.ho, (now - 100,) * 2)
        self.write(tp, json.dumps({'timestamp': iso(now - 400)}) + '\n'
                   + json.dumps({"type": "assistant", "timestamp": iso(now - 200), "message": {"content": [{"type": "text", "text": "before"}]}}) + '\n'
                   + json.dumps({"type": "assistant", "timestamp": iso(now - 50), "message": {"content": [{"type": "text", "text": "LONG EXPLANATION"}]}}) + '\n')
        self.write(ac.ON, '')
        self.assertIn('next message', self.stop(tp))
        return tp

    def test_reply_is_carried_held_back_and_the_clear_typer_started(self):
        tp = self.waiting()
        out = json.loads(self.prompt(tp, '  go with option 2  '))
        self.assertEqual(out['decision'], 'block', 'held back from the old session')
        text = open(self.ho).read()
        self.assertTrue(text.startswith('# Handover: x'), 'appended, not overwritten')
        self.assertIn('[CLAUDE] LONG EXPLANATION', text, 'the answer the user read is carried')
        self.assertNotIn('[CLAUDE] before', text, 'only messages after the handover was written')
        self.assertTrue(text.endswith(ac.CARRIED + '\n\ngo with option 2\n'))
        self.assertEqual(len(self.launched), 1)
        self.assertEqual(self.launched[0][:3], ('--type', '1', tp))
        self.assertEqual(self.launched[0][-1], '--wipe')
        self.assertEqual(ac.read_marker(1)['state'], 'typing')
        self.assertEqual(json.loads(self.prompt(tp, 'go with option 2'))['decision'], 'block', 'sent again: held too')
        self.assertEqual(open(self.ho).read(), text, 'not carried twice')
        self.assertEqual(json.loads(self.prompt(tp, 'and option 3'))['decision'], 'block')
        self.assertTrue(open(self.ho).read().endswith('go with option 2\n\nand option 3\n'), 'a new one is added')
        self.assertEqual(len(self.launched), 1, 'one typer')
        os.remove(os.path.join(self.d, 'auto-clear-1'))                       # typer done or gave up
        self.assertEqual(self.prompt(tp, 'later'), '', 'after the typer: messages pass through')

    def test_commands_harness_messages_and_other_sessions_pass_through(self):
        tp = self.waiting(); before = open(self.ho).read()
        for text, sid in (('/rename x', 'S1'), ('<task-notification>done</task-notification>', 'S1'), ('', 'S1'), ('hi', 'S2')):
            self.assertEqual(self.prompt(tp, text, sid), '', (text, sid))
        self.assertEqual(open(self.ho).read(), before)
        self.assertEqual(self.launched, [])
        self.assertEqual(ac.read_marker(1)['state'], 'waiting', 'still waiting for a real message')
        self.write(ac.OFF, '')
        self.assertEqual(self.prompt(tp, 'hi'), '', 'off switch: passes through')

    def test_reply_after_the_handover_was_loaded_passes_through(self):
        tp = self.waiting(); os.remove(self.ho)
        self.assertEqual(self.prompt(tp, 'hi'), '')
        self.assertEqual(ac.read_marker(1), {}, 'marker dropped')

    def test_stale_typing_marker_lets_the_next_stop_wait_again(self):
        tp = self.waiting(); self.prompt(tp, 'hi')
        m = os.path.join(self.d, 'auto-clear-1'); os.utime(m, (time.time() - ac.GIVE_UP - 120,) * 2)
        self.assertEqual(ac.read_marker(1), {})
        self.write(self.ho, 'y')
        self.assertIn('next message', self.stop(tp))

    def test_preamble_treats_the_carried_message_as_the_owner_prompt(self):
        from claude_pid import handover_preamble
        self.assertNotIn('own words', handover_preamble('# Handover: x'))
        self.assertIn('own words', handover_preamble('# Handover: x\n\n' + ac.CARRIED + '\n\nhi'))

    def test_handover_older_than_the_transcript_does_not_arm(self):
        tp = self.transcript(); self.write(ac.ON, '')
        self.write(self.ho, 'x'); os.utime(self.ho, (time.time() - 3600,) * 2)
        self.assertEqual(self.stop(tp), '')
        self.assertEqual(self.launched, [])

    def test_transcript_append_does_not_make_the_handover_stale(self):
        tp = self.transcript()
        self.write(self.ho, 'x')
        time.sleep(1.1)
        with open(tp, 'a') as f: f.write('{}\n')
        self.assertTrue(ac.handover_fresh(1, tp))

    def test_handover_25h_old_is_not_fresh(self):
        tp = os.path.join(self.d, 'old.jsonl'); self.write(tp, json.dumps({'timestamp': iso(time.time() - 2 * 86400)}) + '\n')
        self.write(self.ho, 'x'); os.utime(self.ho, (time.time() - 25 * 3600,) * 2)
        self.assertFalse(ac.handover_fresh(1, tp), 'the loader would reject it too')

    # ---- clear typer ----
    def test_clear_typer_gives_up_on_a_new_turn_or_a_gone_handover(self):
        tp = self.transcript(); self.write(ac.ON, ''); self.write(self.ho, 'x')
        size = os.path.getsize(tp)
        with open(tp, 'a') as f: f.write(json.dumps({"type": "user", "message": {"content": "new prompt"}}) + "\n")
        self.assertTrue(ac.new_turn_since(tp, size))
        with mock.patch('time.sleep'):
            self.assertEqual(ac.type_clear(1, tp, size), 1, 'a new turn started after Claude stopped')
            os.remove(self.ho)
            self.assertEqual(ac.type_clear(1, tp), 1, 'handover gone')

    def attempt(self, fx, wipe=False, logged=True):
        """Run the real clear typer against fx for a session that stopped a minute ago."""
        tp, tty = os.path.join(self.d, 'idle.jsonl'), os.path.join(self.d, 'tty')
        self.write(tty, '')
        now = time.time()
        self.write(tp, json.dumps({'timestamp': iso(now - 400)}) + '\n'
                   + json.dumps({"type": "user", "timestamp": iso(now - 300), "message": {"content": "do it"}}) + '\n')
        offset = os.path.getsize(tp)
        if wipe and logged:                                                    # Claude Code logs the held message
            with open(tp, 'a') as f: f.write(json.dumps({"type": "system", "subtype": "informational", "content": "blocked"}) + '\n')
        os.utime(tp, (now - 60,) * 2)
        self.write(self.ho, 'x'); self.write(ac.ON, '')
        with mock.patch.object(ac, 'tty_of', lambda pid: tty), mock.patch.object(ac, 'xdo', fx), mock.patch('time.sleep'):
            return ac.type_clear(1, tp, offset, wipe)

    def test_wipe_sends_ctrl_c_once_before_clear(self):
        fx = FakeX()
        self.assertEqual(self.attempt(fx, wipe=True), 0)
        self.assertEqual(fx.keys(), [('key', 'ctrl+c')] + KEYS)

    def test_wipe_waits_until_claude_code_has_logged_the_hold(self):
        fx = FakeX(); t = [0.0]
        def clock(): t[0] += 1; return t[0]
        seen = []
        with mock.patch('time.time', clock), mock.patch.object(ac, 'log', lambda e, **k: seen.append(k.get('why'))), \
                mock.patch.object(ac, 'handover_fresh', lambda pid, tp: True):
            self.assertEqual(self.attempt(fx, wipe=True, logged=False), 1, 'the box may not be refilled yet: no key')
        self.assertEqual(seen, ['timed out after 10 min'])
        self.assertEqual(fx.keys(), [])

    def test_wipe_retry_never_sends_a_second_ctrl_c(self):
        fx = FakeX(lose_focus_after='ctrl+c')
        self.assertEqual(self.attempt(fx, wipe=True), 0)
        self.assertEqual(fx.keys().count(('key', 'ctrl+c')), 1, 'a second Ctrl+C on an empty box would exit Claude Code')
        self.assertEqual(fx.keys()[-7:], KEYS)

    def test_clear_happy_path(self):
        fx = FakeX()
        self.assertEqual(self.attempt(fx), 0)
        self.assertEqual(fx.keys(), KEYS, '/clear key by key, then Return')
        self.assertEqual(fx.active, 'PREV', 'focus handed back')

    def test_clear_focus_lost_mid_typing_deletes_its_keys_and_retries(self):
        fx = FakeX(lose_focus_after='c')
        self.assertEqual(self.attempt(fx), 0)
        self.assertEqual(fx.keys()[:2], [('key', 'slash'), ('key', 'c')])
        self.assertEqual(fx.keys()[-9:], [('key', 'BackSpace')] * 2 + KEYS)
        self.assertEqual(fx.calls.count(('key', 'Return')), 1)

    def test_clear_tab_changed_mid_typing_no_return_into_the_other_tab(self):
        fx = FakeX(retitle_after='e')
        self.assertEqual(self.attempt(fx), 0)
        self.assertEqual(fx.calls.count(('key', 'Return')), 1)

    def test_clear_failed_key_is_retried_with_one_return(self):
        fx = FakeX(fail=['a'])
        self.assertEqual(self.attempt(fx), 0)
        self.assertEqual(fx.calls.count(('key', 'Return')), 1)

    def test_clear_failed_backspace_stops_the_attempt_before_typing_again(self):
        fx = FakeX(lose_focus_after='c', fail=['BackSpace'])
        self.assertEqual(self.attempt(fx), 0)
        self.assertEqual(fx.calls.count(('key', 'BackSpace')), 3, 'one failed, then both leftovers deleted on the next attempt')
        self.assertEqual(fx.keys()[-9:], [('key', 'BackSpace')] * 2 + KEYS)
        self.assertEqual(fx.calls.count(('key', 'Return')), 1)

    def test_type_now_returns_retry_with_the_remaining_count_when_backspace_fails(self):
        tty = os.path.join(self.d, 'tty'); self.write(tty, '')
        fx = FakeX(fail=['BackSpace'])
        with mock.patch.object(ac, 'xdo', fx), mock.patch('time.sleep'):
            self.assertEqual(ac.type_now(TITLE, tty, ac.CLEAR_KEYS, lambda: True, left=3), ('retry', 3))
        self.assertEqual(fx.keys(), [('key', 'BackSpace')])

    def test_clear_waits_while_another_terminal_types(self):
        lk = ac.typing_lock(); self.addCleanup(lk.close)
        fx = FakeX()
        with mock.patch.object(ac, 'GIVE_UP', 0.5):
            self.assertEqual(self.attempt(fx), 1)
        self.assertEqual(fx.keys(), [])

    # ---- continue typer ----
    def cont(self, fx, pending=True):
        tty, pp = os.path.join(self.d, 'tty'), os.path.join(self.d, 'pending-1-1-S.md')
        self.write(tty, '')
        if pending: self.write(pp, 'h')
        self.write(ac.ON, '')
        fx.title = fx.our_title = 'tagteam-continue-1'
        with mock.patch.object(ac, 'tty_of', lambda pid: tty), mock.patch.object(ac, 'xdo', fx), mock.patch('time.sleep'):
            return ac.type_continue(1, pp)

    def test_continue_typed_right_away_then_return(self):
        fx = FakeX()
        self.assertEqual(self.cont(fx), 0)
        self.assertEqual(fx.keys(), CKEYS)
        self.assertEqual(fx.active, 'PREV')

    def test_continue_does_nothing_once_the_handover_was_delivered(self):
        fx = FakeX()
        self.assertEqual(self.cont(fx, pending=False), 0, 'the user typed first')
        self.assertEqual(fx.keys(), [])

    def test_continue_focus_lost_mid_word_deletes_and_retries(self):
        fx = FakeX(lose_focus_after='n')
        self.assertEqual(self.cont(fx), 0)
        self.assertEqual(fx.calls.count(('key', 'Return')), 1)
        self.assertIn(('key', 'BackSpace'), fx.calls)

    def test_continue_off_switch_types_nothing(self):
        fx = FakeX(); self.write(ac.OFF, '')
        self.assertEqual(self.cont(fx), 1)
        self.assertEqual(fx.keys(), [])

    def test_arm_continue_starts_one_typer_only_when_on(self):
        pp = os.path.join(self.d, 'pending-x.md'); self.write(pp, 'h'); self.write(ac.ON, '')
        self.assertTrue(ac.arm_continue(1, pp, 'S'))
        self.assertEqual(self.launched, [('--continue', '1', pp, 'S')])
        os.remove(ac.ON)
        self.assertFalse(ac.arm_continue(1, pp))
        self.assertEqual(len(self.launched), 1)

    def test_blank_screen_is_woken_then_typed(self):
        fx = FakeX(); fx.active = None
        real = fx.__call__
        def x(*a):
            if a[0] == 'mousemove_relative': fx.active = 'PREV'
            return real(*a) if fx.active is not None or a[0] != 'getactivewindow' else None
        tty = os.path.join(self.d, 'tty'); self.write(tty, '')
        logged = []; ac._woke.clear()
        with mock.patch.object(ac, 'xdo', x), mock.patch.object(ac.time, 'sleep', lambda s: None), \
                mock.patch.object(ac, 'log', lambda e, **k: logged.append((e, k))):
            self.assertEqual(ac.type_now(TITLE, tty, ac.CLEAR_KEYS, lambda: True), ('retry', 0), 'asleep: wake, type nothing')
            self.assertEqual([e for e, _ in logged], ['wake_nudged'], 'the wake is logged')
            self.assertTrue(logged[0][1]['woke'])
            self.assertEqual(fx.keys(), [])
            self.assertIn(('mousemove_relative', '--', '1', '0'), fx.calls)
            self.assertEqual(ac.type_now(TITLE, tty, ac.CLEAR_KEYS, lambda: True), ('typed', 0), 'awake: typed')
        self.assertEqual(fx.keys(), KEYS)

    def test_dark_screen_logs_once_until_it_wakes(self):
        fx = FakeX(); fx.active = None; logged = []; ac._woke.clear()
        def x(*a):
            return None if a[0] == 'getactivewindow' and fx.active is None else fx(*a)
        tty = os.path.join(self.d, 'tty'); self.write(tty, '')
        with mock.patch.object(ac, 'xdo', x), mock.patch.object(ac.time, 'sleep', lambda s: None), \
                mock.patch.object(ac, 'log', lambda e, **k: logged.append(k)):
            for _ in range(5): ac.type_now(TITLE, tty, ac.CLEAR_KEYS, lambda: True)
            self.assertEqual([k['woke'] for k in logged], [False], 'stays dark: one line, not one per second')
            fx.active = 'PREV'; ac.wake(TITLE)
            self.assertEqual([k['woke'] for k in logged], [False, True], 'then the wake that worked')
        self.assertEqual(fx.keys(), [])

    def test_cli_branches(self):
        with mock.patch.object(ac, 'type_continue', lambda *a: ('continue',) + a), \
                mock.patch.object(ac, 'type_clear', lambda *a: ('clear',) + a), mock.patch.object(ac, 'hook', lambda: 'stop'):
            self.assertEqual(ac.main(['--continue', '5', '/p', 'S']), ('continue', 5, '/p', 'S'))
            self.assertEqual(ac.main(['--type', '5', '/t', '42']), ('clear', 5, '/t', 42, False))
            self.assertEqual(ac.main(['--type', '5', '/t', '42', '--wipe']), ('clear', 5, '/t', 42, True))
            self.assertEqual(ac.main(['--type', '5', '/t']), ('clear', 5, '/t', None, False))
            self.assertEqual(ac.main([]), 'stop')


if __name__ == '__main__':
    r = unittest.main(exit=False, verbosity=2).result
    print(f'{r.testsRun - len(r.failures) - len(r.errors)} / {r.testsRun} passed')
    sys.exit(0 if r.wasSuccessful() else 1)
