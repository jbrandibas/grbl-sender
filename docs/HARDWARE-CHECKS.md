# Hardware checks

This file lists GRBL behaviours that the code and `src/grbl_sender/sim/fake_grbl.py` currently assume but that have **not** been confirmed on the FoxAlien Vasto XXL. Joe confirms them on the real machine. When you check one, record the result and the date. If the machine behaves differently, fix both the code and the fake.

Status key: **open** (unverified), **confirmed**, **differs** (code needs changing).

Anything that involves motion is an **air test**: spindle off, Z raised, a hand on the hardware e-stop.

| # | Assumption | Relied on by | How to check | Status |
|---|---|---|---|---|
| 1 | Firmware is GRBL 1.1 (welcome line `Grbl 1.1x ['$' for help]`). | Whole protocol layer, error/alarm tables | Connect with any serial terminal at 115200. Read the welcome line and the `$I` output. | **confirmed** 2026-12-01: `$I` returned `[VER:1.1h.20190825:]` |
| 2 | The longest line GRBL accepts is 79 characters; an 80-character line gives `error:11`. | `gcode.DEFAULT_MAX_LINE_LENGTH`, fake `max_line_length` | Send `G4P` + 76 zeros (79 chars, a 0-second dwell) and expect `ok`. Then send `G4P` + 77 zeros (80 chars) and expect `error:11`. | open |
| 3 | The serial RX buffer is 128 bytes, so filling it to 127 is safe. | Streamer default, fake `rx_buffer_size` | In the `$I` output, `[OPT:...,15,128]`: the last number is the RX buffer size. | **confirmed** 2026-12-01: `[OPT:V,15,128]`. Default stays 127 |
| 4 | Errors and alarms arrive as numbers (`error:N`, `ALARM:N`), not text. | `protocol.parse_line` (text forms are a fallback) | Send `G99`. Expect `error:20`. | open |
| 5 | Both `\r` and `\n` end a line, so `\r\n` produces two `ok`s. | Fake line splitting. The streamer must send `\n` only | Send `G21` with a `\r\n` ending from a terminal and count the `ok`s. | open |
| 6 | Homing is enabled (`$22=1`), so the board boots into Alarm and prints `[MSG:'$H'\|'$X' to unlock]`. | Fake `start_in_alarm`, connection UI | Power-cycle, connect, and read the lines after the welcome. Check `$22` in the `$$` output. | open |
| 7 | A soft reset during motion prints `ALARM:3`, then the welcome line, then the unlock message, and leaves the machine in Alarm. | Fake `_soft_reset`, Stop handling | **Air test:** start a slow, long move, send `0x18`, and record the output in order. | open |
| 8 | A soft reset after a completed feed hold (`Hold:0`) does **not** cause an alarm, and the position is kept. | The spec's Stop sequence (hold, wait, reset) | **Air test:** start a move, send `!`, wait for `Hold:0`, then send `0x18`. Expect only the welcome line, state Idle, position unchanged. | open |
| 9 | A feed hold (`!`) during a jog cancels the jog and returns to Idle. | Fake real-time handling | **Air test:** jog a long distance slowly, send `!`, and check the state. | open |
| 10 | Jog cancel (`0x85`) does not flush non-jog lines from the RX buffer. | Fake real-time handling, jog UI | Hard to observe directly. Revisit during the jog UI work. | open |
| 11 | Hard and soft limit alarms (1 and 2) print `[MSG:Reset to continue]`, then ignore everything except a soft reset. | Fake critical-alarm lock, alarm UI | **Air test, carefully.** Hard limit (alarm 1): with hard limits on (`$21=1`) and the machine Idle, press a limit switch by hand. Soft limit (alarm 2): with soft limits on (`$20=1`), send a G-code move past travel, e.g. `G53 G1 X<past the limit> F300`. A `$J=` jog past the limit is rejected with `error:15` instead and raises no alarm. | open |
| 12 | `?` status queries are still answered while GRBL is locked after a critical alarm. | Fake (answers `?` while locked) | Same session as #11: send `?` before resetting. | open |
| 13 | With `$10=1`, status reports include `MPos` and `FS`, and include `WCO` only some of the time. | Fake status format, machine model (next slice) | Send `?` several times and compare the fields. Check `$10` in the `$$` output. | open |
| 14 | Alarm 10 means a dual-axis homing failure on this build. | `grbl_codes.ALARM_MESSAGES` | Appears only if Y squaring fails during homing. Note it if it ever shows up. | open |
| 15 | A feed hold reports `Hold:1` while slowing down, then `Hold:0` once stopped. | Fake feed hold; the Stop sequence must wait for `Hold:0` | **Air test:** start a fast, long move, send `!`, then poll `?` quickly and record the substates. | open |
| 16 | Alarms other than hard/soft limit reset the controller at once: `ALARM:N`, then the welcome line, then the unlock message. Lines already sent get **no** reply. | Fake `trigger_alarm`; streamer alarm handling must not wait for replies | **Air test:** start `$H`, then send `0x18` mid-homing. Expect `ALARM:6`, the welcome line, then `[MSG:'$H'\|'$X' to unlock]`. | open |
| 17 | Setting writes (`$n=val`, `$Nn=line`) are accepted in Alarm as well as Idle. | Fake system commands | While in Alarm, send `$N1=` (clears startup line 1, harmless if it's already empty). Expect `ok`. Check `$N` first so you can restore it. | open |
| 18 | A lone `%` line typed in the console: what GRBL 1.1h replies. File streaming is unaffected, because the cleaner drops `%` lines. | Console input (future slice) | Send `%` from a terminal and note the reply (`ok`, or some `error:N`). | open |
| 19 | A feed hold (`!`) while Idle goes straight to `Hold:0`. Lines sent while held don't start motion until `~`. | Fake feed hold; how quickly Stop finishes when the machine is Idle | No motion needed: with the machine Idle, send `!`, then `?`. Expect `<Hold:0\|...>`. Send `~` to release. | open |
| 20 | From the fastest feed you cut at, a feed hold reaches `Hold:0` well inside 5 s (the streamer's `hold_timeout`). If it doesn't, Stop forces a reset during motion. | Stop sequence, forced-reset timeout | **Air test:** start a long move at your fastest cutting feed, send `!`, and time how long until `?` reports `Hold:0`. | open |
| 21 | A cycle start (`~`) sent while a feed hold is still decelerating (`Hold:1`) is ignored. A `~` after `Hold:0` resumes. | `Streamer.resume` refuses until `Hold:0`; fake drops `~` during `Hold:1` | **Air test:** start a long, fast move. Send `!` and then `~` straight away. Expect the machine to stop and stay in `Hold` (poll `?`). Then send `~` again and expect it to resume. | open |
| 22 | A `?` sent in the same burst as `!` (one write of `!?`) is answered with the state from **before** the hold (for example `Run`). Later reports show `Hold:1`, then `Hold:0`. A `~` in the same burst as `!` is ignored. | Fake real-time passes; why Stop and resume skip the first report after `!` | **Air test:** start a long move. Send `!?` as a single write (most terminals can send a hex sequence `21 3F`) and record the reply, then poll `?` a few times. | open |
| 23 | The control box **Pause** button behaves like `!`: the machine goes `Hold:1`, then `Hold:0`, and GRBL prints nothing else. | Streamer machine-hold detection (`MachineHold`) | **Air test:** start a long move from the sender or a terminal, poll `?` about every 100 ms, press Pause, and record every line GRBL sends. | open |
| 24 | The control box **Resume** button behaves like `~`: from `Hold:0` the machine goes back to `Run`. During `Hold:1` it is ignored. After an `M0`, the `ok` for the `M0` line arrives only when Resume is pressed. `M1` is ignored. | Streamer auto-resume (`MachineResume`), fake `M0` handling | **Air test:** (a) pause with the button, wait for `Hold:0`, press Resume, and record the reports. (b) Press Pause then Resume quickly, during `Hold:1`. (c) Send `G4P0`, `M0`, `G4P0` one line at a time and note when each `ok` arrives relative to pressing Resume. (d) Send `M1` and confirm it just returns `ok`. | open |
| 25 | The control box **Reset** button behaves like `0x18`: during motion it prints `ALARM:3`, then the welcome line, then `[MSG:'$H'\|'$X' to unlock]`. While Idle or at `Hold:0` it prints only the welcome line. | Streamer: welcome we didn't send faults the stream; alarm during a stream aborts it | **Air test:** (a) while Idle, press Reset and record the output. (b) During a slow move, press Reset and record the output. Re-home afterwards. | open |
| 26 | Unplugging the USB cable mid-session makes pyserial raise on the next read or write (Windows: `SerialException`, e.g. "ClearCommError failed"), and the app shows "Connection lost" without hanging. | `SerialTransport`, `Session` lost-link handling | Connect in the app, machine Idle. Pull the USB cable. Expect "Connection lost: …" within a second, controls disabled, no freeze. Plug back in, Refresh, Connect. | open |
| 27 | Opening the port resets the board (DTR), so the welcome line arrives well inside the 5 s connect timeout. | `Session` welcome wait | Connect in the app and note the time between "Connecting" and "connected" in the log. If it times out, the board doesn't reset on open (tell Claude: the fix is sending `0x18` on connect). | open |
| 28 | Disconnecting (closing the port) doesn't disturb the machine: no reset, no alarm, position kept. | Disconnect button, app close | Connect, `$X` or home, note the position, Disconnect, Connect again. Expect a welcome line (the reset from #27), then the same machine position if homing isn't forced on boot. Do not disconnect during motion. | open |

## Running the air tests from the app

`python -m grbl_sender.app`, pick the port, Connect. Everything below uses the console and the Real-time buttons. Set **Status reports** to **All** when a check asks you to record every report, and **Status poll** to **100 ms** for #15, #20 and #23. Use **Save log…** afterwards. Every line has a millisecond timestamp, taken when the sender reads the line, so expect a few milliseconds of slack.

**Test moves.** Start from Idle after homing. Move **away from the homing corner**: if X homes to its maximum, use `X-200` instead of `X200` below.
- **Slow move:** `G91 G1 X200 F300` (relative: it moves 200 mm from wherever it is, so check there's room).
- **Fast move** (#15, #20, #21): the same move with `F` raised to your fastest cutting feed.
- **Afterwards:** send `G90` to go back to absolute mode.

**Re-home** after anything that ends in `ALARM:3` or `ALARM:6` (#7, #16, #25b): position is lost.

| # | In the app |
|---|---|
| 7 | Start the slow move, then **Soft reset**. Expect `ALARM:3`, the welcome line, then the unlock message, in that order. Re-home. |
| 8 | Start the slow move, **Feed hold**, wait for `Hold:0` in the log, then **Soft reset**. |
| 9 | Send `$J=G91 X200 F300` from the console (away from the homing corner), then **Feed hold**. |
| 11, 12 | See #11's "How to check" for the safe ways to cause each alarm. Before resetting, press **Status ?** and check that a report comes back (#12). Then **Soft reset**. |
| 15, 20 | Poll 100 ms, status reports **All**. Start the fast move, **Feed hold**, then read the `Hold:1` → `Hold:0` timestamps. |
| 16 | `$H`, then **Soft reset** while it homes. Re-home. |
| 19 | Machine Idle: **Feed hold**, **Status ?**, then **Cycle start**. |
| 21 | Start the fast move. Press **Feed hold** then **Cycle start** straight away. **Check:** the `>> ~` line must be timestamped **before** the first `Hold:0` report; if it isn't, the clicks were too slow, so try again. Expect the log to stay in `Hold`. Then press **Cycle start** again and expect `Run`. |
| 22 | Status reports **All**. Start the slow move, type `!?` in the **Burst** field and press Send burst. The first report after the `>> ! ? (feed hold, status query)` line answers it. **Repeat 5 times.** The app's own 200 ms poll can occasionally land just before the burst and print a pre-hold report of its own, so trust the result only if it's the same every time. |
| 23, 24, 25 | Poll 100 ms, status reports **All**. Press the control box buttons, then save the log. For #24c, type `G4P0`, `M0`, `G4P0` one at a time in the console: each `ok` shows `[the line]` it answers. |
| 27 | The log shows `== connecting` when the port opens and `== connected` at the welcome line. The gap between them is the answer. |

Not from the app: #5 (`\r\n` line endings) still needs a plain serial terminal, because the app always sends `\n`.
