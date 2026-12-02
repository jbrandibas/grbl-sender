# CLAUDE.md

Context for Claude Code working in this repo. Read this first, every session.

## What this is

A desktop GRBL sender for Joe's FoxAlien Vasto XXL CNC router, built from scratch in Python. It connects to the controller over USB serial, shows machine state, jogs and zeroes the machine, and streams G-code files produced by Fusion 360 and VCarve.

This is a personal tool and a portfolio piece. Code quality, tests, and clear docs matter as much as features.

## Stack

- Python 3.13, Windows 11 is the target OS
- PySide6 (Qt) for the GUI
- pyserial for serial I/O
- pytest for tests, ruff for lint and format
- Dependencies managed with a venv and `requirements.txt` (pin versions)

## Layout

```
src/grbl_sender/
  core/            # pure Python, NO Qt imports allowed here
    gcode.py       # line cleaning: strip comments, whitespace, uppercase
    protocol.py    # parse ok / error:N / ALARM:N / <status> / [msg] / welcome
    grbl_codes.py  # error and alarm code meanings (GRBL 1.1)
    streamer.py    # character-counting streamer, buffer accounting
    transport.py   # Transport interface + SerialTransport
    machine.py     # machine state model (state, positions, WCO, feed/speed)
    session.py     # connection session: welcome, polling, console byte counting
  sim/             # GRBL simulator (tests and --simulator); no Qt
    fake_grbl.py   # in-memory GRBL simulator implementing Transport
    threaded_fake.py  # background-thread wrapper that behaves like a live link
  ui/              # PySide6 widgets, signals, main window
  app.py           # entry point (--simulator runs against the fake)
tests/             # pytest; UI tests use pytest-qt, offscreen
docs/
  SPEC-mvp.md      # current milestone spec
  DECISIONS.md     # decision log, append-only
  HARDWARE-CHECKS.md  # GRBL behaviours awaiting confirmation on the real machine
  MACHINE-SETTINGS.md # Joe's backup of the Vasto's $$ / $# / $N output; Joe edits it
```

## Commands

```
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
pytest                # run all tests
ruff check . && ruff format .
python -m grbl_sender.app
```

## Rules

1. `core/` never imports Qt. All protocol, parsing, and streaming logic must be testable with plain pytest.
2. Serial I/O runs on a worker thread. The UI thread never blocks on serial reads or writes. Cross-thread communication goes through Qt signals only.
3. Every change to `core/` ships with tests that run against `src/grbl_sender/sim/fake_grbl.py`. No test may require real hardware.
4. Never run code that opens a real serial port. Hardware testing is done by Joe only. If a task needs hardware verification, say so in the summary and stop.
5. Real-time commands (`?`, `!`, `~`, `0x18`, `0x85`) are sent immediately and are never counted against the planner buffer.
6. Motion commands are only allowed in safe states (see the safety section of the spec). When in doubt, refuse the command and surface a message.
7. Keep functions small and typed. Use type hints everywhere in `core/`.
8. Edit docs (`docs/*.md`, `README.md`, `CLAUDE.md`) with the Edit tool, or Write for a new file. Never use Python, sed or other patch scripts on docs. A script once hit a Windows encoding error mid-write and wiped `HARDWARE-CHECKS.md` to 0 bytes.

## How we work

- Plan before code. For any task bigger than a one-line fix, write a short plan (files touched, tests to add, risks) and wait for approval.
- Work in small steps that each leave the test suite green.
- A task is done when: tests pass, ruff is clean, and the spec checklist item is ticked.
- Record any non-obvious choice in `docs/DECISIONS.md` (date, decision, why, alternatives).
- After a feature is built, a separate review pass (fresh subagent, no access to the build reasoning) reads the diff against the spec and lists problems before Joe reviews.

## GRBL reference notes

- Baud rate 115200. On connect, GRBL prints a welcome line like `Grbl 1.1h ['$' for help]`. Read the version from it and from `$I`.
- Firmware on this machine is GRBL 1.1h, confirmed via `$I` on 2026-12-01 (`[VER:1.1h.20190825:]`, `[OPT:V,15,128]`). Do not hard-code buffer sizes; read them from config (default RX buffer 127 bytes). Other unconfirmed GRBL behaviours are tracked in `docs/HARDWARE-CHECKS.md`.
- Status reports look like `<Idle|MPos:0.000,0.000,0.000|FS:0,0|WCO:0.000,0.000,0.000>`. Fields vary with `$10`; parse defensively and ignore unknown fields.
- Work position = MPos - WCO (or WPos directly if reported).
