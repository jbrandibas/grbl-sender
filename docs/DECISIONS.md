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
