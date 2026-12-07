# TaGTeam

Hooks for Claude Code that carry your work across `/clear` in the same terminal.

Long sessions get slower and dearer as the context grows. `/clear` resets it, but the new session starts with
no memory of what you were doing. TaGTeam fixes that:

1. Once the context passes 100k tokens (then every +50k), Claude is asked to write a short handover file and tell
   you it is safe to `/clear`.
2. You run `/clear`. The next session gets the handover with your first message, so you type `continue` and it
   carries on. It also gets the tail of the previous transcript and the background shells, agents and crons last
   seen running at `/clear` (rebuilt from the launch and completion records in the transcript, not a live status).
3. Optional: auto-clear waits for your reply to Claude's last answer, adds it to the handover, then types `/clear`
   and `continue` for you, so the new session acts on it (Linux, X11).

Questions you have not answered yet carry over as a hold. The hold is an instruction delivered to Claude with the
handover: the new session should put the questions to you before it does anything. Your first prompt can answer a
pending question or approve the next step.

## Requirements

- Claude Code with hooks
- Python 3.9 or newer, standard library only
- Linux (the hooks read `/proc` to tell terminals apart). Auto-clear also needs X11 and `xdotool` (not Wayland).

## Install

```
git clone https://github.com/bogdanmocanescu-art/taGTeam && cd taGTeam
python3 install.py                 # handover hooks + large-file read guard
python3 install.py --auto-clear    # same, plus automatic /clear + continue
python3 install.py --no-read-guard # leave out the read guard
python3 install.py --uninstall     # remove the hook entries and files; handovers and logs are kept
```

The hooks are copied to `~/.claude/hooks/tagteam/`. `settings.json` is backed up before every change (keeping its
file mode). Only the exact hook commands the installer registers are added or removed, so your other hooks stay as
they are. Re-running is safe; it prints whether auto-clear is on. Start a new Claude Code session (or run `/hooks`)
to pick them up.

[`examples/settings-snippet.json`](examples/settings-snippet.json) shows the entries the installer adds, if you
prefer to wire them by hand.

## What each hook does

| Hook | Event | Job |
|---|---|---|
| `context-nudge.py` | PostToolUse | Past 100k tokens (then every +50k) asks Claude to write the handover to `~/.claude/handovers/pid-<PID>.md` and tell you `/clear` is safe. In subagents it only asks for a progress note near the real window limit. Never blocks. |
| `handover-load.py` | SessionStart (clear) | Builds the handover for the new session: the handover file, the newer transcript tail, and the background work last seen at `/clear`. Parks it until your first message. Gives the new session the old one's name (your `/rename` name, else its auto title). |
| `handover-inject.py` | UserPromptSubmit | Delivers the parked handover with your first message after `/clear`. This is the only delivery path. |
| `auto-clear.py` | Stop, UserPromptSubmit | Optional. If a handover was written this session, waits for your next message, adds it to the handover, then types `/clear` and `continue`, after a best-effort check that this terminal has focus. |
| `read-guard.py` | PreToolUse (Read) | Refuses the first whole-file read of a file over 400 lines or 400 KB in the main session. A second try passes. |
| `safe-to-clear.py` | manual | Lists the background work last seen in this terminal and says whether `/clear` is safe (exit 0 = safe, 3 = cannot tell). |
| `tagteam-savings.py` | manual | Builds a local report of tokens not re-sent thanks to each `/clear`. |
| `claude_pid.py` | library | Shared code: one state file per terminal, locking, secret redaction, clean-up. |
| `handover.py` | library | Builds and parks the handover (used by the load and inject hooks). |
| `autotype.py` | library | The auto-clear typer (used by `auto-clear.py` and the loader). |

## The handover

Claude writes it in this shape ([example](examples/handover.md)):

```
# Handover: <topic> (written <YYYY-MM-DD HH:MM>)
## Questions waiting on the owner
## Owner deferrals (do not re-ask)
## Owner decisions this session
## Open
## Next step          (ends with "owner go: yes" or "owner go: no")
## Key files/paths/commands
```

The handover is delivered with these instructions for Claude, in order:
1. If questions are waiting, or the next step says `owner go: no`, and your prompt does not answer them, the first
   reply only puts those questions to you and runs no tools.
2. Do not re-ask anything listed under deferrals.
3. Carry on without asking only when the next step says `owner go: yes`, or your prompt gives the go.

These are instructions, not a lock: Claude follows them, nothing enforces them.

If the handover was written 30 minutes or more before the session ended, it gets a stale warning, and the newer
transcript tail is appended. If you `/clear` without a handover, the new session gets the transcript tail plus a warning that the
clear was unplanned, and waits for you.

## Auto-clear

Turn it on with `--auto-clear` or `touch ~/.claude/hooks/state/auto-clear-on`. To turn it off, run
`touch ~/.claude/hooks/state/auto-clear-off`. Off always wins: to turn it back on after that, delete
`auto-clear-off` or run `python3 install.py --auto-clear` again.

When Claude stops after writing a handover, nothing is typed: you read the last answer at your own pace. Your next
message is the trigger. It is added to the end of the handover, together with the answers Claude gave after writing
it (what you just read), and held back from the old session, which shows it as blocked by a hook. Claude Code puts a
held-back message back in the input box, so the typer first presses Ctrl+C once to empty the box (never twice: a
second Ctrl+C on an empty box exits Claude Code). Then it types `/clear` and Enter, and after the clear `continue`, so
the handover loads. The new session is told that the carried message is your own words, so it can answer the
handover's open questions and give the go. Slash commands do not trigger it; they run in the old session and the wait
goes on.

The typer sets a unique tab title for this terminal and, before every key, checks that the focused window is that
terminal and shows that title. If focus moves away while it is typing, it deletes what it typed and tries again. It
starts about half a second after your message is held back. Anything you send in that moment (the same message
again, or another) is held back too, and a different message is added to the carried one. It skips the clear if the
handover is gone or Claude has exited. It gives up after 10 minutes; your message then stays in the input box and in
the handover, and later messages go to the old session as usual.

The terminal must send Ctrl+C to the program (GNOME Terminal and most Linux terminals do; copy is Ctrl+Shift+C).

Limits: the focus check is best effort. Focus and title are read in separate calls just before each key, so a
window switch in between can still catch a key. `xdotool` cannot send keys to a window that is not focused, so
auto-clear briefly takes focus and gives it back, and keys you type during that second can mix with its keys. It
does not watch your keyboard or mouse.

Away from the keyboard: when the screen has blanked, there is no window to type into, so auto-clear moves the
mouse by one pixel to wake it, then types. On a locked screen this only brings up the lock prompt; no key is sent
there, and auto-clear keeps waiting until you unlock or it gives up.

## Savings report

```
python3 ~/.claude/hooks/tagteam/tagteam-savings.py           # writes ~/.claude/hooks/state/tagteam-savings.html
python3 ~/.claude/hooks/tagteam/tagteam-savings.py --serve   # http://127.0.0.1:8765/, rebuilt on every load
```

The written file is a snapshot: rerun the command to refresh it. The served page is rebuilt each time you reload it.

For every logged `/clear`, the report compares the context before the clear with each later turn's context and
counts the tokens not re-sent. This is an estimate: it holds the old context flat, but a session you did not clear
might have grown (more saved) or been compacted (less saved). The overhead (re-caching the new prefix and writing
the handover) is subtracted. Dollar figures use `tagteam-prices.json` next to the script (or `--prices FILE`).
Edit it if your prices differ. The report
reads only local files and uses no network and no LLM.

## Privacy and disk

- Handovers, state and the report are owner-only (0600 files, 0700 folders). Only TaGTeam's own files are
  tightened; other files in the shared `~/.claude/hooks/state/` folder are left alone.
- Redaction matches known credential patterns: `KEY=value` and `"key": "value"` for credential-like names, bearer
  tokens, passwords in URLs, private key blocks and common API key formats. Anything else is not caught.
- What TaGTeam writes (the parked handover, delivered copies, the job list and the log) is redacted. The handover
  file `pid-<PID>.md` is written by Claude itself, so it holds whatever Claude put in it until the next `/clear`
  in that terminal loads it: the loader then keeps a redacted copy and deletes the original. If no `/clear`
  follows, the original stays; once that terminal has closed, a later clean-up sweep removes it after 7 days.
- Clean-up runs as a sweep after the loader parks a handover, not on a schedule. On that sweep, delivered copies
  and the files of closed terminals older than 7 days are removed, and `handover.log` is rotated once it is over
  5 MB.

## Tests

```
python3 tests/test_handover.py
python3 tests/test_tagteam_savings.py
python3 tests/test_auto_clear.py
```

They run in temporary folders and never send real keystrokes.

## License

MIT, see [LICENSE](LICENSE).
