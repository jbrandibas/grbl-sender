# grbl-sender

A desktop G-code sender for GRBL 1.1 CNC controllers, built in Python with PySide6. Written for a FoxAlien Vasto XXL and the G-code that Fusion 360 and VCarve produce.

**Status:** early development. The app connects, shows machine status, and has a console. Jogging and file streaming are not in the GUI yet.

## Setup (Windows)

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## Run

```
python -m grbl_sender.app               # real machine: pick the COM port and Connect
python -m grbl_sender.app --simulator   # no machine: a simulated GRBL 1.1h
```

## Development

```
pytest                      # run the test suite (no hardware needed)
ruff check . && ruff format .
```

## Layout

- `src/grbl_sender/core/`: pure-Python protocol, parsing, and streaming logic (no Qt)
- `src/grbl_sender/ui/`: PySide6 GUI
- `src/grbl_sender/sim/`: GRBL simulator used by the tests and by `--simulator`
- `docs/`: spec, decision log, and hardware checks still to confirm on the real machine

## Safety

The on-screen Stop and Soft reset are software controls, not an emergency stop. The machine's hardware e-stop remains the primary safety device.
