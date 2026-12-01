import pytest

from grbl_sender.core.machine import Action, MachineModel, MachineState, allowed_actions
from grbl_sender.core.protocol import parse_line
from grbl_sender.sim.fake_grbl import FakeGrbl


def feed(model, *lines):
    state = model.state
    for line in lines:
        state = model.apply(parse_line(line))
    return state


@pytest.fixture
def model():
    return MachineModel()


class TestStatus:
    def test_starts_unknown(self, model):
        assert model.state.state is None
        assert model.state.status_seq == 0

    def test_basic_report(self, model):
        s = feed(model, "<Idle|MPos:1.000,2.000,3.000|FS:500,12000|WCO:0.500,0.500,1.000>")
        assert s.state == "Idle"
        assert s.mpos == (1.0, 2.0, 3.0)
        assert s.wco == (0.5, 0.5, 1.0)
        assert s.wpos == (0.5, 1.5, 2.0)
        assert (s.feed, s.spindle) == (500.0, 12000.0)
        assert s.status_seq == 1

    def test_wco_kept_between_reports(self, model):
        feed(model, "<Idle|MPos:0.000,0.000,0.000|FS:0,0|WCO:10.000,20.000,-5.000>")
        s = feed(model, "<Run|MPos:15.000,25.000,0.000|FS:800,0>")
        assert s.wco == (10.0, 20.0, -5.0)
        assert s.wpos == (5.0, 5.0, 5.0)

    def test_wpos_only_report_derives_mpos(self, model):
        feed(model, "<Idle|MPos:0.000,0.000,0.000|WCO:1.000,1.000,1.000>")
        s = feed(model, "<Idle|WPos:2.000,3.000,4.000>")
        assert s.wpos == (2.0, 3.0, 4.0)
        assert s.mpos == (3.0, 4.0, 5.0)

    def test_wpos_without_known_wco(self, model):
        s = feed(model, "<Idle|WPos:2.000,3.000,4.000>")
        assert s.wpos == (2.0, 3.0, 4.0)
        assert s.mpos is None

    def test_mpos_without_known_wco_leaves_wpos_unknown(self, model):
        s = feed(model, "<Idle|MPos:1.000,2.000,3.000>")
        assert s.wpos is None

    def test_missing_fields_keep_previous_values(self, model):
        feed(model, "<Run|MPos:1.000,1.000,1.000|FS:500,9000|WCO:0.000,0.000,0.000>")
        s = feed(model, "<Hold:0>")
        assert (s.state, s.substate) == ("Hold", 0)
        assert s.mpos == (1.0, 1.0, 1.0)
        assert (s.feed, s.spindle) == (500.0, 9000.0)

    def test_extra_and_malformed_fields_ignored(self, model):
        s = feed(model, "<Idle|MPos:1.000,2.000,3.000|Bf:15,127|Zz:9|FS:bad|Pn:XYZ>")
        assert s.state == "Idle"
        assert s.mpos == (1.0, 2.0, 3.0)
        assert s.feed is None

    def test_status_seq_counts_reports_only(self, model):
        s = feed(model, "<Idle>", "ok", "[MSG:hello]", "<Idle>")
        assert s.status_seq == 2


class TestAlarmsAndResets:
    def test_alarm_sets_state_and_code(self, model):
        feed(model, "<Run|MPos:0.000,0.000,0.000>")
        s = feed(model, "ALARM:3")
        assert (s.state, s.last_alarm_code, s.needs_reset) == ("Alarm", 3, False)

    @pytest.mark.parametrize("code", [1, 2])
    def test_critical_alarm_needs_reset(self, model, code):
        s = feed(model, f"ALARM:{code}", "[MSG:Reset to continue]")
        assert s.needs_reset

    def test_reset_to_continue_message_alone_sets_needs_reset(self, model):
        assert feed(model, "[MSG:Reset to continue]").needs_reset

    def test_welcome_clears_lock_and_state(self, model):
        feed(model, "<Idle|MPos:1.000,2.000,3.000>", "ALARM:1", "[MSG:Reset to continue]")
        s = feed(model, "Grbl 1.1h ['$' for help]")
        assert s.state is None
        assert not s.needs_reset
        assert s.version == "1.1h"
        assert s.mpos == (1.0, 2.0, 3.0)  # kept for display until the next report

    def test_unlock_message_means_alarm(self, model):
        s = feed(model, "Grbl 1.1h ['$' for help]", "[MSG:'$H'|'$X' to unlock]")
        assert s.state == "Alarm"

    def test_other_messages_ignored(self, model):
        feed(model, "<Idle>")
        assert feed(model, "[MSG:Caution: Unlocked]", "[GC:G0 G54]").state == "Idle"

    def test_follows_the_fake_through_a_critical_alarm(self, model):
        fake = FakeGrbl()
        fake.open()
        fake.trigger_alarm(1)
        s = feed(model, *fake.read_all())
        assert (s.state, s.needs_reset) == ("Alarm", True)
        assert allowed_actions(s) == {Action.SOFT_RESET}


class TestAllowedActions:
    ALL_MOTION = {Action.STREAM, Action.JOG, Action.HOME, Action.UNLOCK, Action.ZERO}

    @pytest.mark.parametrize(
        ("state", "expected"),
        [
            ("Idle", ALL_MOTION | {Action.SOFT_RESET}),
            ("Jog", {Action.JOG, Action.SOFT_RESET}),
            ("Alarm", {Action.HOME, Action.UNLOCK, Action.SOFT_RESET}),
            ("Run", {Action.SOFT_RESET}),
            ("Hold", {Action.SOFT_RESET}),
            ("Home", {Action.SOFT_RESET}),
            ("Door", {Action.SOFT_RESET}),
            ("Check", {Action.SOFT_RESET}),
            ("Sleep", {Action.SOFT_RESET}),
            (None, {Action.SOFT_RESET}),
        ],
    )
    def test_table(self, state, expected):
        assert allowed_actions(MachineState(state=state)) == expected

    def test_locked_alarm_allows_only_reset(self):
        assert allowed_actions(MachineState(state="Alarm", needs_reset=True)) == {Action.SOFT_RESET}


class TestPositionEdgeCases:
    def test_mpos_change_without_wco_clears_stale_wpos(self, model):
        feed(model, "<Idle|WPos:1.000,1.000,1.000>")
        s = feed(model, "<Idle|MPos:5.000,5.000,5.000>")
        assert s.wpos is None

    def test_mismatched_axis_count_is_not_combined(self, model):
        feed(model, "<Idle|MPos:0.000,0.000,0.000|WCO:1.000,1.000,1.000>")
        s = feed(model, "<Idle|MPos:1.000,2.000,3.000,4.000>")
        assert s.mpos == (1.0, 2.0, 3.0, 4.0)
        assert s.wpos is None

    def test_last_alarm_code_survives_recovery(self, model):
        s = feed(model, "ALARM:9", "Grbl 1.1h ['$' for help]", "<Idle>")
        assert (s.state, s.last_alarm_code) == ("Idle", 9)
