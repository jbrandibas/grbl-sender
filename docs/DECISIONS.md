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
