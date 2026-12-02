# MVP spec: connect, jog, stream

Status: draft for review
Target: GRBL 1.1 on a FoxAlien Vasto XXL, Windows 11

## Goal

Replace the sender for a basic real job: connect, home, jog to the stock, zero, load a Fusion 360 or VCarve G-code file, run it, and be able to pause or stop at any time.

## Out of scope for MVP

3D toolpath view, probing, macros, tool changes, overrides UI, settings editor, multiple machine profiles. These come in later milestones.

## Features

### 1. Connection

- [x] List available COM ports with a refresh button
- [x] Connect / disconnect at 115200 baud
- [x] Detect GRBL from the welcome line and show the version
- [x] Handle the board resetting on connect (wait for the welcome line, timeout after 5 s with a clear error)
- [x] Clean handling of USB unplug mid-session: mark disconnected, stop any stream, no crash *(no stream UI yet; real unplug behaviour is HARDWARE-CHECKS #26)*

### 2. Status

- [x] Poll with `?` every 200 ms while connected (100 ms selectable for air tests)
- [x] Display machine state (Idle, Run, Hold, Jog, Alarm, Door, Home, Check, Sleep)
- [x] Display work and machine positions for X, Y, Z
- [x] Display current feed and spindle speed
- [x] Console panel showing sent lines and responses, with a manual command input

### 3. Machine control

- [ ] Home (`$H`)
- [ ] Unlock (`$X`), with a confirmation dialog
- [ ] Zero X, Y, Z individually and all at once (`G10 L20 P1 ...`)
- [ ] Jog buttons for X+, X-, Y+, Y-, Z+, Z- using `$J=G91 G21 ...`
- [ ] Selectable step size (0.1, 1, 10, 100 mm) and jog feed rate
- [ ] Jog cancel (`0x85`) when a jog button is released or Escape is pressed

### 4. File streaming

- [ ] Open a `.nc`, `.gcode`, `.tap`, or `.txt` file
- [x] Clean each line: strip `(...)` and `;` comments, all whitespace, blank lines; uppercase
- [x] Reject the file with a clear message if any cleaned line exceeds the max line length (configurable, default 79 characters; see DECISIONS.md)
- [x] Stream with character counting against a configurable RX buffer (default 127)
- [ ] Show progress: lines sent, lines acknowledged, percent, elapsed time *(core done in slice 2; needs UI)*
- [ ] Pause (`!`), resume (`~`), stop (feed hold, then soft reset `0x18` once motion stops) *(core done in slice 2; needs UI)*
- [ ] On `error:N`, pause the stream and show the line number, the line, and the error meaning *(core done in slice 2; needs UI)*
- [ ] On `ALARM:N`, abort the stream and show the alarm meaning *(core done in slice 2; needs UI)*

## Safety rules

- Jog, home, zero, and stream controls are disabled unless connected.
- Starting a stream requires state Idle.
- Jogging is allowed only in Idle or Jog.
- In Alarm, only Unlock, Home, Soft reset, and the console are enabled.
- The on-screen Stop is a software stop. The UI must not label it "E-stop". The machine's hardware e-stop remains the primary safety device.

## Testing

- `src/grbl_sender/sim/fake_grbl.py` simulates: welcome line, `ok`/`error` responses, status reports with state changes, a finite RX buffer that drops or errors on overflow, alarms, and real-time commands.
- Required test coverage in `core/`: line cleaning, every response type in the parser, status parsing with missing or extra fields, streamer buffer accounting (never exceeds the buffer), pause/resume/stop sequences, error and alarm handling mid-stream.
- Hardware acceptance (Joe only): air-cut a known file with the spindle off and the Z raised, then a real cut on scrap.

## Done when

All checkboxes above are ticked, the test suite is green, ruff is clean, and Joe has completed the hardware acceptance run.
