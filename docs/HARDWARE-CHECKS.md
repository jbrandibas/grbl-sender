# Hardware checks

This file lists GRBL behaviours that the code and `tests/fake_grbl.py` currently assume but that have **not** been confirmed on the FoxAlien Vasto XXL. Joe confirms them on the real machine. When you check one, record the result and the date. If the machine behaves differently, fix both the code and the fake.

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
| 11 | Hard and soft limit alarms (1 and 2) print `[MSG:Reset to continue]`, then ignore everything except a soft reset. | Fake critical-alarm lock, alarm UI | **Air test, carefully:** if soft limits are on (`$20=1`), jog past the travel limit. | open |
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
