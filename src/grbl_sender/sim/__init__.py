"""GRBL simulator: the in-memory fake used by the tests and by ``--simulator``.

No Qt here, so it can be used from plain pytest as well as from the app.
"""

from grbl_sender.sim.fake_grbl import FakeGrbl
from grbl_sender.sim.threaded_fake import ThreadedFakeGrbl

SIMULATOR_PORT = "SIMULATOR"


def make_simulated_grbl() -> ThreadedFakeGrbl:
    """A fake GRBL paced like a person would notice: it boots into Alarm (homing
    enabled), takes 20 ms per line, half a second to stop after a feed hold, and a
    second after its buffer empties to finish moving. Positions never change."""
    return ThreadedFakeGrbl(
        FakeGrbl(start_in_alarm=True),
        line_time=0.02,
        decel_time=0.5,
        motion_settle_time=1.0,
        tick=0.005,
    )
