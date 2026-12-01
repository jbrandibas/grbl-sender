# grbl-sender

A desktop G-code sender for GRBL 1.1 CNC controllers, built in Python with PySide6. Written for a FoxAlien Vasto XXL and the G-code that Fusion 360 and VCarve produce.

**Status:** early development. The core protocol layer is under construction and there is no GUI yet.

## Setup (Windows)

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## Development

```
pytest                      # run the test suite (no hardware needed)
ruff check . && ruff format .
```

## Layout

- `src/grbl_sender/core/`: pure-Python protocol, parsing, and streaming logic (no Qt)
- `src/grbl_sender/ui/`: PySide6 GUI
- `src/grbl_sender/sim/fake_grbl.py`: in-memory GRBL simulator used by the tests
- `docs/`: spec, decision log, and hardware checks still to confirm on the real machine

## Safety

The on-screen Stop is a software stop. The machine's hardware e-stop remains the primary safety device.
