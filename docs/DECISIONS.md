# Decision log

Append-only. One entry per non-obvious choice.

## 2026-11-30: Python + PySide6 for the GUI

**Decision:** Build in Python 3.12 with PySide6 (Qt) and pyserial, Windows target.

**Why:** Joe is actively working in Python. Qt gives a native-feeling desktop app with a mature threading and signals model, which fits serial I/O well. pyserial is stable on Windows.

**Alternatives:** Electron + TypeScript (same family as OpenBuilds CONTROL and gSender, but a second language to maintain); Python backend with a browser UI (more moving parts for a single-machine tool).

## 2026-11-30: Pure-Python core, Qt only in the UI layer

**Decision:** All protocol, parsing, and streaming logic lives in `core/` with no Qt imports.

**Why:** Makes the risky logic fully testable without hardware or a GUI, which lets AI agents build and verify it safely.

## 2026-11-30: Character-counting streaming with configurable buffer

**Decision:** Use GRBL's character-counting protocol, with the RX buffer size in config (default 127).

**Why:** Faster and smoother than send-and-wait for jobs with many short segments, which is common in VCarve output. The buffer size is configurable because the controller firmware has not been confirmed yet.

**Alternatives:** Simple send-response. Simpler, but slower and can stutter on dense toolpaths.

## 2026-12-01: Strip all whitespace from G-code lines

**Decision:** `clean_line` removes every whitespace character, not just leading and trailing.

**Why:** GRBL ignores whitespace, so it carries no meaning. Every byte removed frees RX buffer space for the character-counting streamer, which matters on dense VCarve toolpaths.

**Alternatives:** Collapse runs of whitespace to one space. Easier to read in the console, but costs buffer space on every line.

## 2026-12-01: Max line length 79, configurable

**Decision:** Reject a file if any cleaned line is longer than 79 characters. The limit is a parameter (`DEFAULT_MAX_LINE_LENGTH`), not hard-coded logic. The spec originally said 80.

**Why:** GRBL 1.1's line buffer is 80 bytes, but `protocol.c` flags overflow once the buffer holds `LINE_BUFFER_SIZE - 1` characters, so the longest line that fits is 79. Erring short is safe: a file that passes our check can't trigger `error:11`. Unconfirmed on this machine's firmware (see HARDWARE-CHECKS.md).

**Alternatives:** 80 as originally specced; risks a mid-job `error:11` on a line of exactly 80 characters.

## 2026-12-01: Drop `%` lines; strip UTF-8 BOM

**Decision:** A line that is only `%` after cleaning is dropped. A UTF-8 byte-order mark at the start of the first line is removed.

**Why:** Fusion 360 posts wrap programs in `%` lines, which GRBL does not need. Files saved by some Windows editors start with a BOM, which would otherwise be rejected as non-ASCII.

## 2026-12-01: Non-ASCII code and unbalanced comments reject the file

**Decision:** Non-ASCII characters in code (comments are fine), an unclosed `(`, or a stray `)` reject the whole file before anything is sent.

**Why:** A file should be fully sendable or not sent at all. Finding a bad line partway through a job is worse than refusing the file up front. Parentheses don't nest in GRBL, so the first `)` closes a comment.

## 2026-12-01: Error and alarm text in a separate data module

**Decision:** The code-to-meaning tables live in `core/grbl_codes.py`, not `protocol.py`.

**Why:** Keeps `protocol.py` as logic only. The alarm table includes alarm 10 (dual-axis homing fail), which matters for the Vasto's dual-motor Y axis.

## 2026-12-01: Transport interface defined before SerialTransport

**Decision:** `core/transport.py` holds only the abstract `Transport` and `TransportError` for now. `SerialTransport` comes with the connection slice.

**Why:** `tests/fake_grbl.py` must implement `Transport`, so the interface has to exist first. Shipping the real serial class now would be untested code with no caller.

## 2026-12-01: Real-time byte constants live in protocol.py

**Decision:** `?`, `!`, `~`, `0x18`, `0x85` and `is_realtime_byte()` are defined once in `core/protocol.py`. Any byte >= 0x80 counts as real-time (GRBL 1.1 override commands).

**Why:** The fake, the streamer and the UI all need the same definition, and rule 5 depends on getting it right everywhere.

## 2026-12-01: Fake GRBL is deterministic and test-driven

**Decision:** `FakeGrbl` has no threads or timers. Written bytes sit in a simulated RX buffer until the test calls `step()` or `process_all()`. `read_line` never waits. Overflow raises `BufferOverflowError` by default; a `DROP` mode copies real GRBL's silent data loss.

**Why:** Character-counting tests need exact control over when buffer space frees up. Sleeps and threads would make them slow and flaky. Raising on overflow turns any streamer accounting bug into an immediate, obvious test failure.

**Alternatives:** A threaded fake that processes lines on a timer. More realistic for UI integration tests later; can be added as a wrapper around this one when needed.

## 2026-12-01: Python 3.13 venv, code targets 3.12

**Decision:** The dev venv was built with Python 3.13.2 because 3.12 is not installed. `requires-python = ">=3.12"` and ruff's `target-version = "py312"` keep the code 3.12-compatible.

**Why:** Unblocks work without installing another interpreter. Revisit if Joe installs 3.12 or decides to move the project target to 3.13.

## 2026-12-01: Firmware confirmed as GRBL 1.1h; RX buffer default stays 127

**Decision:** Treat the controller as GRBL 1.1h. Keep the streamer's RX buffer default at 127 bytes. It stays configurable.

**Evidence:** Joe ran `$I` on the Vasto XXL and got `[VER:1.1h.20190825:]` and `[OPT:V,15,128]`. That means:
- **Version** 1.1h, build 2019-08-25.
- **V**: variable spindle enabled.
- **15**: planner blocks.
- **128**: serial RX buffer size, in bytes.

**Why 127, not 128:** GRBL's serial RX buffer is a ring buffer, and it keeps one slot empty so it can tell a full buffer from an empty one. That leaves 127 usable bytes. Filling it to 127 is the standard practice for character-counting senders.

**Effect:** The GRBL 1.1 error and alarm tables are the right ones for this machine. The text-only error/alarm fallback in `protocol.py` stays as harmless defensive parsing. Checks #1 and #3 in HARDWARE-CHECKS.md are resolved. The other checks are behavioural, and the version alone doesn't confirm them.

## 2026-12-01: Move the project to Python 3.13

**Decision:** The project targets Python 3.13. `requires-python = ">=3.13"` and ruff `target-version = "py313"`. This supersedes the 3.12 target in the first entry and the "Python 3.13 venv, code targets 3.12" entry above.

**Why:** 3.13 is what's installed and what the venv already runs. Keeping a 3.12 target meant maintaining compatibility with an interpreter nobody was testing against.

**Alternatives:** Install 3.12 and keep the original target. No feature in this project needs 3.12 specifically.

## 2026-12-01: Reject real-time and control characters in G-code

**Decision:** `clean_line` rejects the file if code (outside comments) contains `?`, `!`, `~`, `0x18`, any byte >= 0x80, or any other control character. The non-ASCII check now runs before whitespace removal and uppercasing.

**Why:** GRBL acts on real-time characters the moment they arrive, even in the middle of a line. A stray `!` would pause the job, and a `0x18` would soft-reset it mid-cut. The streamer's byte count would also be off by one. The ASCII check moved because `split()` and `upper()` are Unicode-aware and quietly turned some characters into ASCII (`ß` became `SS`, a no-break space disappeared) instead of rejecting them. Found in the slice 1 review.

**Alternatives:** Silently remove the characters. Rejected: a file containing them is suspect, and the operator should see it.

## 2026-12-01: `%` only allowed alone on a line

**Decision:** A line that is only `%` (allowing for whitespace or a comment around it) is dropped. A `%` anywhere else (`G0X1%`, `%O1000`) rejects the file.

**Why:** Fusion 360 posts wrap programs in lone `%` lines, which must not cause a valid file to be rejected. `%` has no motion meaning, so dropping it is safe. GRBL 1.1 has no use for a `%` mixed into code and would likely answer with an error partway through the job. What GRBL replies to a lone `%` from the console is still unconfirmed (HARDWARE-CHECKS #18).

## 2026-12-01: Fake models feed-hold deceleration and alarm resets

**Decision:**
- In `FakeGrbl`, a feed hold goes to `Hold:1` (decelerating) and reaches `Hold:0` only through `complete_motion()`. A soft reset during `Hold:1` counts as a reset during motion (`ALARM:3`).
- Non-critical alarms reset the controller at once. That flushes the RX buffer and prints the welcome and unlock lines, so lines already sent never get a reply.
- Hard and soft limit alarms still lock GRBL until a soft reset.
- Setting writes are allowed in Alarm as well as Idle.

**Why:** In the first version of the fake, a Stop that resets without waiting for `Hold:0`, or alarm handling that waits for replies that never come, would both have passed their tests and then failed on the machine. In GRBL 1.1, `mc_reset()` runs alongside every alarm. Found in the slice 1 review. Unconfirmed details are HARDWARE-CHECKS #15–17.

## 2026-12-01: Install the project in editable mode; dependencies declared in pyproject

**Decision:** `pyproject.toml` declares the runtime dependencies (PySide6, pyserial) with minimum versions, plus a `dev` extra (pytest, ruff). `requirements.txt` keeps exact pins for all four and adds `-e .`.

**Why:** Before this, `grbl_sender` could only be imported inside pytest, so `python -m grbl_sender.app` would have failed. `requirements.txt` stays the single command for a reproducible dev setup (as CLAUDE.md says), and the package metadata is correct if it's ever installed elsewhere.

**Alternatives:** Pins only in pyproject with `pip install -e .[dev]`. Cleaner, but changes the setup command in CLAUDE.md and README.

## 2026-12-01: Machine model and one table of allowed actions

**Decision:** `core/machine.py` turns parsed responses into an immutable `MachineState` snapshot. `allowed_actions(state)` is the only place the spec's safety rules are encoded. An unknown state (no status report since the last boot) allows nothing except a soft reset. In Alarm after a hard or soft limit (`needs_reset`), only a soft reset is allowed, because a locked GRBL ignores `$X` and `$H`. `CRITICAL_ALARMS` moved to `grbl_codes.py` so the model and the fake share it.

**Why:** The UI and the worker must refuse the same things. Immutable snapshots can be passed to the UI thread without locks.

## 2026-12-01: Streamer is single-threaded, returns events, takes a clock

**Decision:** `Streamer` never sleeps, never starts threads, and never blocks. The worker calls `handle()` for each response, `tick()` for timeouts, and `start/pause/resume/stop()` for commands. Each call returns a list of event objects. Time comes from an injected `clock`.

**Why:** All the risky logic (buffer accounting, the stop sequence, error and alarm handling) can then be tested step by step, with no timing involved. The Qt worker only has to turn the events into signals.

**Alternatives:** A streamer that owns its own thread. Harder to test, and the threading would be split between `core/` and `ui/`.

## 2026-12-01: The worker loop is a test helper for now

**Decision:** `tests/stream_worker.py` runs the read → parse → model → streamer loop on a thread, with a command queue and an event queue. The real worker (QThread, 200 ms status poll, 5 s welcome timeout) comes with the connection slice. Joe's call.

**Alternatives:** A Qt-free `core/session.py` now. It would avoid writing the loop twice, but it belongs with the connection work.

## 2026-12-01: `error:N` mid-stream holds the machine

**Decision:** On `error:N` the streamer sends `!` and stops sending lines. It reports the source line number, the line, and the meaning. Later lines already in GRBL's buffer may also fail, and those errors are collected too. Resume (`~`) continues, skipping the bad line. Stop aborts. Joe's call.

**Why:** GRBL carries on after an error. The lines after a bad line may depend on it (for example, a missing modal word), so up to 127 bytes of moves would run blind.

**Alternatives:** Stop sending lines only. Simpler, but the machine keeps cutting through the buffered lines.

## 2026-12-01: Stop sequence details

**Decision:**
1. `stop()` sends `!` then `?`, and stops sending lines.
2. The **first** status report after that is ignored. Only later reports can trigger the reset.
3. Reset (`0x18`) on `Hold:0`, or on `Idle` with no lines left in GRBL's buffer. `Idle` with lines still buffered does not trigger the reset.
4. If neither arrives within `hold_timeout` (5 s), the reset is sent anyway. The `Stopped` event is marked `forced` and tells the operator to re-home. This was Joe's call: a held machine still has its spindle running, and a reset stops everything.
5. The welcome line confirms the reset. No welcome within `reset_timeout` (5 s) faults the stream.

**Why the first report is ignored:** a report GRBL sent before it got the `!` can still be on the wire. Acting on a stale `Idle` while lines are buffered could reset at the moment motion starts (`ALARM:3`). GRBL merges back-to-back `?`s into one report, so sending two doesn't help. This costs at most one poll interval (200 ms).

**Why `Idle` needs an empty buffer:** with nothing left in GRBL's buffer, nothing can start moving, even if the report is stale.

## 2026-12-01: A job is done after two Idle reports

**Decision:** After the last `ok`, the stream is `FINISHING` (the machine is still running its planner). It becomes `DONE` after two Idle status reports in a row.

**Why:** Same stale-report problem as the Stop sequence. An `ok` can be followed by a report sent just before motion started.

## 2026-12-01: A reply with no line waiting faults the stream, except during Stop

**Decision:** An `ok` or `error` with no line waiting means the byte count is out of sync. The streamer sends `!` and faults. During the stop sequence, such a reply is ignored instead.

**Why:** A wrong byte count risks overflowing GRBL's buffer. During Stop, finishing the reset matters more than reporting the mismatch, and the reset clears the buffer anyway.

## 2026-12-01: No automatic reset after a limit alarm

**Decision:** On any `ALARM:N` the stream aborts and stops counting the lines it sent; it doesn't wait for replies to them. It never sends a reset itself. After alarm 1 or 2, the operator resets.

**Why:** A hard limit means something hit the end of travel. The operator should look at the machine before anything clears the lock.

## 2026-12-01: Fake goes to `Hold:0` on a feed hold while Idle

**Decision:** In `FakeGrbl`, `!` while Idle now goes straight to `Hold:0`, and lines queued during that hold don't start motion. Before this change, the fake ignored it.

**Why:** In GRBL 1.1's `protocol.c`, a feed hold while Idle sets `SUSPEND_HOLD_COMPLETE` and the state becomes `STATE_HOLD`. This is from reading the source, not from the machine (HARDWARE-CHECKS #19). The Stop sequence is safe either way. Only how fast it finishes changes.

## 2026-12-01: Threaded wrapper for the fake

**Decision:** `tests/threaded_fake.py` wraps `FakeGrbl` with a lock and a background thread that processes lines, slows down holds, and lets motion settle on timers. It processes **every line that is due** on each wake-up.

**Why:** On Windows, a thread wait lasts about 15 ms however short the timeout. Processing one line per wake-up made 300 lines take 4 s, and `line_time` meant nothing. The deterministic tests in `test_streamer.py` stay the main check; the threaded tests only prove the pieces work together under real concurrency.

## 2026-12-01: Slice 2 review fixes (supersede parts of the entries above)

A fresh review of slice 2 found the problems below. The entries above stay as they were written; where they conflict with these, these win.

### Two consecutive fresh reports before acting on machine state

**Decision:** Every status-driven decision (reset during Stop, `DONE`, and the new machine-hold detection) uses the same rule:
- Count only reports received after the streamer's latest `!` or `~`. Reports from before Stop's feed hold never count.
- Skip the first of those.
- Then require **two consecutive** reports that agree.

Stop resets on two consecutive `Hold:0` reports, or two consecutive `Idle` reports with nothing left in GRBL's RX buffer. This supersedes "Stop sequence details", which acted on a single report. Joe's call.

**Why:** The earlier claim that "Idle with nothing in GRBL's buffer is safe" was wrong. An empty RX buffer only means GRBL has acknowledged every line. Acknowledged moves can still be waiting in its planner. An old Idle report could therefore trigger a reset just as motion starts, giving `ALARM:3`. A pause–resume–stop done quickly could do the same with an old `Hold:0` report.

**Remaining limit:** This is not airtight. If the worker falls far enough behind that three or more reports from before the hold are waiting to be read, the reset could still come too early. With a 200 ms poll, that means a backlog of about 400 ms or more. A complete fix would match each report to the `?` that asked for it, and GRBL merges back-to-back `?`s into one report, so that can't be done reliably. The 5 s forced reset still applies if reports stop arriving.

### Resume only once the hold is complete

**Decision:** `resume(machine)` refuses unless the machine reports `Hold:0` (or Idle). `FakeGrbl` now drops `~` during `Hold:1`. It resumes to Run if a hold interrupted motion, or to Idle if nothing was moving. The slice 1 test `test_resume_while_still_decelerating` was changed to match.

**Why:** In GRBL 1.1's `protocol.c`, a cycle start only acts when the machine is Idle or the hold is complete. Before this change, a resume pressed too soon was silently lost while the stream reported "running". The old fake hid this. This is from the source, not the machine (HARDWARE-CHECKS #21).

### Holds started by the machine pause the stream

**Decision:** While running or finishing, two consecutive fresh `Hold` reports move the stream to `PAUSED` and emit `MachineHold`. Resume then works as normal. The fake models `M0`/`M1` as an immediate `Hold:0`.

**Why:** `M0` in a Fusion or VCarve file, or a feed-hold button on the machine, otherwise left the stream stuck in "running" with no way to resume.

### Losing the connection, and other writers during a stream

**Decision:**
- `Streamer.connection_lost(reason)` faults the stream without writing anything. The worker must call it whenever its own read or poll fails.
- `Streamer.is_active` is True from start until a final state. While it is True, the worker must refuse every non-real-time line (console commands, jogs, zeroing). Real-time bytes stay allowed. This is enforced in the worker in the connection/UI slice.

**Why:** A stream could stay "running" forever after an unplug. And any `ok` from a line the streamer didn't send frees room for a stream line that is still in GRBL's buffer, which can overflow it.

### No `$` commands in streamed files

**Decision:** `clean_program` rejects any line that starts with `$` after cleaning. The error names the line number and the raw line. `Streamer` also refuses any line that `clean_line` would change or reject, so a hand-built program can't bypass the cleaner. Joe's call.

**Why:** Fusion and VCarve posts don't output `$` commands. Some of them reset or lock the controller (`$RST`, `$SLP`, `$C`, `$H`), and some never reply in a way the byte count expects.

### Smaller model fixes

**Decision:**
- `MachineState.alarm_code` is renamed `last_alarm_code`, because it is deliberately kept after recovery.
- Positions are only derived when WCO is known and has the same axis count. Otherwise the derived position is cleared, never left showing an old value.
- The threaded fake's line timer starts at `open()`.

### Deferred from the review

- **`start()` trusts the snapshot it is given.** A snapshot taken just after a jog was sent can still say Idle. Ordering commands against status reports belongs to the real worker (connection slice).
- **No detection of a stalled stream** (a lost or garbled `ok`). It fails safe, since the machine just stops being fed, but nothing tells the operator yet. A later slice adds a stall warning.
- **Safety door:** `_motion_stopped` doesn't treat `Door` as stopped, so a Stop during a door event always ends in the forced reset. Door handling is outside the MVP.
- **The threaded fake can report Idle mid-stream** when its RX buffer is briefly empty. It's only a test tool, and the two-report rule covers that case.

## 2026-12-01: Second review of Stop, resume and machine holds

A second fresh review, limited to Stop, resume and pause, found the problems below. Joe confirmed his control box has physical Reset, Resume and Pause buttons, so all three are treated as real inputs. Where these conflict with earlier entries, these win.

### Any welcome line we didn't cause faults the stream

**Decision:** A welcome line only confirms a stop when it follows the reset the streamer sent (`STOPPING_RESET`). A welcome at any other point in a stream, including while waiting for `Hold:0` during Stop, faults the stream with "controller was reset; re-home before continuing". Joe's call.

**Why:** Before, a welcome during the hold wait was reported as a clean stop with "position is kept", even though the streamer never sent a reset. The Reset button, a power blip or a USB glitch can all cause one. A reset during motion loses position, and after a power-up the machine may boot into Alarm.

### Resume is judged on the streamer's own fresh report, not the worker's snapshot

**Decision:**
- `resume()` no longer takes the machine state. It refuses until a fresh report has arrived since the streamer's latest `!` (with the first one skipped, as everywhere else) and that report shows `Hold:0` or Idle.
- `can_resume` tells the UI when to enable Resume.
- Refusal messages say why: no report yet, still stopping (`Hold:1`), or already moving because the control box resumed it.

**Why:** The snapshot could predate the latest pause. With a quick pause–resume–pause, a `Hold:0` from the first pause let a `~` go out during `Hold:1`, where GRBL drops it. This supersedes `resume(machine)` from "Resume only once the hold is complete". The cost is up to two poll intervals (about 400 ms) before Resume is allowed.

### The control box's Resume button resumes the stream

**Decision:** While the stream is paused (`PAUSED` or `PAUSED_ON_ERROR`), it goes back to sending lines and emits `MachineResume` when either of these happens:
- two fresh `Run` reports arrive; or
- the `ok` for an `M0` line arrives. GRBL only sends that `ok` once the hold is released, and this catches a resume even when the remaining moves finish before a `Run` report is seen.

Joe's call.

**Why:** Otherwise, after the Resume button GRBL runs out its buffer and stops mid-job with the spindle on, while the stream waits.

**Not done:** Idle while paused is **not** treated as a resume. If HARDWARE-CHECKS #19 turned out wrong (a hold while Idle stays Idle), that rule would restart a job the operator had just paused. After a Pause button and then a Resume button, if the moves finish before two `Run` reports, the stream stays paused with the machine Idle. Resume on screen is allowed in that state and continues the job.

### Fake: real-time passes, M0 holds inside the line, M1 ignored

**Decision:**
- Real-time bytes in one `write` form one pass of GRBL's real-time loop. In that pass the status report is printed **before** a hold or resume is applied, and a `~` is dropped if a `!` or jog cancel is in the same pass. A soft reset acts at once and drops the rest.
- `M0` holds inside its own line's processing. Its `ok`, and every later line, wait until a cycle start.
- `M1` (optional stop) is ignored. Only `M0` pauses. The machine-hold message now names `M0` only.
- `press_pause()`, `press_resume()` and `press_reset()` act like the control box buttons and are not recorded as bytes the sender sent.

**Why:** All of this comes from reading GRBL 1.1's `protocol.c` and `gcode.c`, not from the machine (HARDWARE-CHECKS #22–#25). The earlier fake answered a `!?` with the hold already applied, and it acknowledged `M0` straight away. So the tests never saw reports in the order they really arrive, and a Resume-button test exposed the missing `M0`-`ok` signal.

## 2026-12-01: Slice 3, the connection window and console

### The simulator moves into the package

**Decision:** `FakeGrbl` and `ThreadedFakeGrbl` move from `tests/` to `src/grbl_sender/sim/`. `python -m grbl_sender.app --simulator` connects to `make_simulated_grbl()` instead of a serial port. It's paced so a person can follow it: it boots into Alarm, takes 20 ms per line, and takes 0.5 s to stop after a feed hold. Joe's call. This supersedes the paths in the slice 1 and slice 2 entries above.

**Why:** `--simulator` has to work from an installed package, not only from a checkout. It also lets the GUI be run and checked without the machine.

### The connection loop is a Qt-free `core/session.py`

**Decision:** `Session` covers opening the port, the 5 s welcome wait, `$I` after every welcome line, `?` polling, console lines and the lost-link handling. It's built the same way as `Streamer`: single-threaded, non-blocking, an injected clock, and every call returns events. `ui/worker.py` only runs it on a `QThread` and turns its events into signals. The streamer will be plugged into it in the streaming slice. `tests/stream_worker.py` stays until then.

**Why:** CLAUDE.md rule 1. The welcome timeout, the polling, the gating and the byte counting are all tested with plain pytest against `FakeGrbl`. Qt only adds the thread.

**Alternatives:** A `QThread` worker holding all of this. Its tests would need real threads and timing.

### Console lines are byte-counted like the streamer

**Decision:** A console line goes out only when it fits in GRBL's 127-byte RX buffer alongside every console line still waiting for a reply. Otherwise it waits in a local queue. Each `ok`/`error` is matched to the oldest line waiting, and the log shows which line it answers. A welcome line, any `ALARM:N`, or our own soft reset clears the count and the queue, with a note in the log.

**Why:** Typing quickly, or pasting several lines, could otherwise overflow GRBL's buffer. Matching each reply to its line is what makes #24c readable. GRBL flushes its RX buffer on every reset, so the lines in it will never be answered.

**After our soft reset:** console lines are refused until the welcome line arrives (or 5 s passes). A line written just after `0x18` could land before or after GRBL flushes its buffer, which would put the count out of step.

### What the console allows

**Decision:**
- **Refused when:** not connected, the state is unknown (no status report since the last boot), or after a limit alarm (`needs_reset`).
- **`$H`, `$X`, `$J=`** follow `allowed_actions`, like their future buttons. `$X` from the console asks for confirmation, like the Unlock button. Joe's call.
- **Other `$` commands** pass through. GRBL answers `error:8` itself when it needs Idle, and settings writes work in Alarm (#17).
- **G-code** is allowed in Idle, Run, Hold and Check. Hold is included because #24c sends lines while held after an `M0`. Jog is excluded: GRBL locks G-code out during a jog (`error:9`). The plan listed Jog as allowed; that was wrong.
- **A lone `?`, `!` or `~`** is sent as the real-time command. Any other line containing a real-time or control character is refused.
- **A lone `%`** is sent as-is, for #18. Everything else goes through `clean_line`.
- **Line length:** a line may be up to 126 characters, which is what fits in the RX buffer with its newline. It is not held to the 79-character file limit, so #2 can send its 80-character line and see `error:11`.

### Real-time burst field

**Decision:** The console has a **Burst** field that sends several real-time bytes in one write: `!?`, `0x85 ?`. Every byte must be a real-time command, so nothing in a burst can reach GRBL's RX buffer or upset the count.

**Why:** #22 needs `!?` as a single write. Raw non-real-time bytes (for #5's `\r\n`) are not supported, because they would break the byte count. #5 stays a plain-terminal check.

### Status reports in the log, and the poll rate

**Decision:**
- The console's status-report filter has three settings: Off, Changes only (the default) and All. "Changes only" logs a report when the state or substate changes.
- Every log line has a millisecond timestamp, taken on the worker thread as soon as the line is read.
- The poll rate can be 200 ms (the spec default) or 100 ms. Joe's call, with only those two options.

**Why:** At 5 reports a second, logging every report would bury everything else. The air tests need the substate changes (#15, #23), every report (#13, #22), and timings (#20).

### UI tests use pytest-qt, offscreen

**Decision:** `pytest-qt` is a dev dependency. `tests/conftest.py` sets `QT_QPA_PLATFORM=offscreen`. The UI tests run the real worker thread and window against `ThreadedFakeGrbl`. Joe's call.

### An unexpected exception in the worker closes the connection

**Decision:** If a session call raises anything other than a lost link (which means a bug), the worker logs the traceback, closes the port, and reports "internal error; connection closed". The thread stays up for the next connect.

**Why:** The spec says no crash. A session in a state nobody understands should not stay connected to a machine.

## 2026-12-01: Slice 3 review fixes

A fresh review of slice 3 found no blockers. It found the problems below, which are now fixed. Where these conflict with the slice 3 entries above, these win.

### Queued console lines are checked again before they are written

**Decision:** Just before a queued line is written, it goes through the same checks as when it was typed. If the machine has moved to a state where the line isn't allowed (Door, Jog, a limit lock, a reset), that line is refused and **every** line queued behind it is dropped, with a note in the log. The session's own `$I` is exempt: it is sent while the state is still unknown, by design.

**Why:** Before this, a line queued while Idle was sent later even if the machine had gone to Door in the meantime. The whole queue is dropped because later lines may depend on the refused one (modal G-code), so sending them alone could do something different from what was typed.

### Only five real-time commands can be sent

**Decision:** The console, the burst field and the session send only `?`, `!`, `~`, `0x18` and `0x85`. A `?`, `!` or `~` is only treated as a real-time command when it is the whole input (after trimming spaces). `~é` is refused, not sent as `~`. Non-ASCII in the burst field is refused, not turned into `?`.

**Why:** GRBL also acts on other bytes ≥ 0x80: feed and spindle overrides, coolant toggles, and `0x84` (safety door), which leads to a state the app doesn't handle yet. Nothing in this slice needs them. Before this, a typo could send a cycle start and resume a held move.

### After an alarm that resets GRBL, lines wait for the welcome line

**Decision:** Every alarm except 1 and 2 resets GRBL at once (HARDWARE-CHECKS #16). After one of those alarms, console lines are refused until the welcome line arrives, or for 5 s, the same as after our own soft reset. Limit alarms (1, 2) lock GRBL instead, and `needs_reset` already refuses lines then.

**Remaining limit:** a reset we didn't cause and saw no sign of (the control box Reset button, a power blip) can't be guarded. A line written just after it can be answered after its welcome line. The reply would then be matched to the next line, and the count is briefly too low. When an unexpected welcome arrives with lines in flight, the log now says "replies just after this may be matched to the wrong line".

### Status reports that stop arriving make the state untrusted

**Decision:** If no status report arrives for 2 s while connected (10 polls at 200 ms), the session emits `StatusStale`, console lines are refused, and the status panel greys out the state and adds "(no reports)". Real-time commands, Soft reset included, still work. When reports come back, everything returns to normal and the next report is always logged. The 2 s count restarts at every welcome line.

**Why:** Before this, a hung controller, or a USB driver that keeps accepting writes after an unplug (HARDWARE-CHECKS #26), would leave a green "Idle" on screen indefinitely, with the console still trusting it.

**Still deferred:** the slice 2 review deferred "ordering commands against status reports" to this slice. It is not done here. A console line is checked against the latest snapshot, which can be up to one poll old. The streaming slice must handle this before `start()` trusts a snapshot (see "Deferred from the review", slice 2).

### Smaller fixes

- `Session.connect()` emits `Connecting`, so the log has a timestamped `== connecting` line. #27 measures the gap from it to `== connected`.
- **Correction:** "Every log line has a millisecond timestamp, taken on the worker thread as soon as the line is read" was too strong. Every event from one session call gets one timestamp, taken just after the call returns. That is normally within about 10 ms of the line arriving. HARDWARE-CHECKS says to expect a few milliseconds of slack.
- **HARDWARE-CHECKS fixes:**
  - #11: a `$J=` jog past the limit is rejected with `error:15` and raises no alarm. The check now uses a G-code move past travel, or a limit switch pressed by hand.
  - The test moves now say to move away from the homing corner.
  - #7 and #16 now say to re-home afterwards.
  - #21 now says to check that the `~` was sent before `Hold:0`.
  - #22 now says to repeat the check 5 times, because the background poll can land just before the burst.

### Not changed

- **No "poll off" setting for #22.** Joe chose 200 ms and 100 ms only, so repeating the check is the mitigation.
- **`$RST=*` / `$RST=$` / `$RST=#` pass through with no confirmation.** They restore defaults in GRBL's settings, which would wipe the Vasto's steps/mm and limits. This is left for Joe to decide. (Decided: see the next entry.)

## 2026-12-01: `$RST` from the console needs a stronger confirmation

**Decision:** `$RST=$`, `$RST=#` and `$RST=*` typed in the console open a confirmation dialog before anything is sent. Spacing and case don't matter. Joe's call. The dialog:
- Lists exactly what that command erases, using GRBL 1.1's documentation:
  - `$RST=$`: every `$$` setting, replaced by the firmware's compiled-in defaults.
  - `$RST=#`: the G54–G59 work offsets and the G28/G30 positions.
  - `$RST=*`: both of those, plus the `$N` startup lines and the `$I` build info.
- Is worded more strongly than the `$X` one: a critical icon, "PERMANENTLY ERASES", "cannot be undone", and what wrong settings do to the machine.
- Points to `docs/MACHINE-SETTINGS.md`, the backup of `$$` and `$#` that Joe keeps.
- Has a confirm button named "Erase ($RST=…)", not "Yes". Cancel is both the default and the Escape button, so pressing Enter by reflex cancels.

Cancelling logs "settings reset cancelled", and nothing reaches GRBL. The list of what each command erases lives in `core/session.py` (`SETTINGS_RESETS`), so it can be tested without Qt.

**Why:** The firmware's defaults are generic GRBL values, or whatever FoxAlien compiled in. They may not match the Vasto's steps/mm, travel or homing. After a `$RST=$`, a move can travel the wrong distance or past the limits.

**Not covered:** single setting writes (`$100=…`) and startup-line writes (`$N0=…`) still go through without a dialog. They change one value the operator typed on purpose, and the backup file covers getting it back.

**Fake:** `FakeGrbl` answers `$RST` with `[MSG:Restoring defaults]` and `ok` in Idle or Alarm, and `error:8` otherwise. That comes from GRBL 1.1's `system.c`. It isn't worth confirming on the machine, since that would mean wiping its settings.
