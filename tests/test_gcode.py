import pytest

from grbl_sender.core.gcode import (
    DEFAULT_MAX_LINE_LENGTH,
    CleanLine,
    GCodeError,
    clean_line,
    clean_program,
    strip_comments,
)


class TestCleanLine:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("G0 X10 Y20", "G0X10Y20"),
            ("g1 x1.5 f300", "G1X1.5F300"),
            ("  G1\tX1  \r\n", "G1X1"),
            ("G0 X1 (rapid to start)", "G0X1"),
            ("G0 (mid) X1", "G0X1"),
            ("(only a comment)", ""),
            ("G1 X1 ; trailing comment", "G1X1"),
            ("; whole line comment", ""),
            ("G1 X1 (a; b) Y2", "G1X1Y2"),  # ';' inside parens does not end the line
            ("G1 X1 (a) (b) Y2", "G1X1Y2"),
            ("", ""),
            ("   ", ""),
            ("%", ""),
            (" % ", ""),
            ("$J=G91 G21 X10 F1000", "$J=G91G21X10F1000"),
        ],
    )
    def test_cleans(self, raw, expected):
        assert clean_line(raw) == expected

    def test_non_ascii_in_comment_is_fine(self):
        assert clean_line("G0 X1 (Ø6mm endmill)") == "G0X1"

    def test_non_ascii_in_code_is_rejected(self):
        with pytest.raises(GCodeError, match="non-ASCII"):
            clean_line("G0 X1µ")

    @pytest.mark.parametrize("ch", ["?", "!", "~", "\x18"])
    def test_realtime_characters_rejected(self, ch):
        # GRBL would act on these immediately: pause, resume, status, or reset mid-job.
        with pytest.raises(GCodeError, match="real-time"):
            clean_line(f"G1X10{ch}Y5")

    def test_realtime_characters_inside_comments_are_fine(self):
        # Comments are stripped before sending, so these never reach GRBL.
        assert clean_line("G1 X10 (pause? no! ~)") == "G1X10"
        assert clean_line("G1 X10 ; what?") == "G1X10"

    @pytest.mark.parametrize("ch", ["\x00", "\x07", "\x1b", "\x7f"])
    def test_control_characters_rejected(self, ch):
        with pytest.raises(GCodeError, match="control character"):
            clean_line(f"G1X1{ch}")

    @pytest.mark.parametrize("raw", ["G1Xß", "G1Xﬁ", "G1 X1", "G1X1 "])
    def test_unicode_that_would_become_ascii_is_rejected(self, raw):
        with pytest.raises(GCodeError, match="non-ASCII"):
            clean_line(raw)

    @pytest.mark.parametrize("raw", ["%(program start)", "  %  ", "% ; end", "%\r\n"])
    def test_lone_percent_variants_are_dropped(self, raw):
        assert clean_line(raw) == ""

    @pytest.mark.parametrize("raw", ["G0X1%", "%G0X1", "%%", "%O1000"])
    def test_percent_with_other_code_is_rejected(self, raw):
        with pytest.raises(GCodeError, match="'%'"):
            clean_line(raw)

    def test_unclosed_paren_rejected(self):
        with pytest.raises(GCodeError, match="unclosed"):
            clean_line("G0 X1 (oops")

    def test_stray_close_paren_rejected(self):
        with pytest.raises(GCodeError, match="unmatched"):
            clean_line("G0 X1 )")

    def test_nested_parens_close_at_first_paren(self):
        # GRBL does not nest comments, so the trailing ')' is stray.
        with pytest.raises(GCodeError, match="unmatched"):
            strip_comments("G0 (a (b) c)")


class TestCleanProgram:
    def test_drops_blanks_and_keeps_source_line_numbers(self):
        lines = ["%", "(header)", "G21", "", "G0 X1 ; go", "%"]
        assert clean_program(lines) == [CleanLine(3, "G21"), CleanLine(5, "G0X1")]

    def test_fusion_style_program_is_accepted(self):
        program = [
            "%",
            "(1001)",
            "(T1  D=6.35 CR=0. - ZMIN=-3. - flat end mill)",
            "G90 G94",
            "G17",
            "G21",
            "",
            "(2D Contour1)",
            "S18000 M3",
            "G0 X10. Y5.",
            "G1 Z-1. F500.",
            "M5",
            "M30",
            "%",
        ]
        assert [c.text for c in clean_program(program)] == [
            "G90G94",
            "G17",
            "G21",
            "S18000M3",
            "G0X10.Y5.",
            "G1Z-1.F500.",
            "M5",
            "M30",
        ]

    def test_bom_then_percent_on_first_line(self):
        assert clean_program(["﻿%", "G21", "%"]) == [CleanLine(2, "G21")]

    def test_strips_utf8_bom_on_first_line(self):
        assert clean_program(["﻿G21"]) == [CleanLine(1, "G21")]

    def test_error_reports_source_line_number(self):
        with pytest.raises(GCodeError) as info:
            clean_program(["G21", "", "G0 X1 (oops"])
        assert info.value.line_no == 3
        assert info.value.raw == "G0 X1 (oops"
        assert "line 3" in str(info.value)

    def test_default_max_is_79(self):
        assert DEFAULT_MAX_LINE_LENGTH == 79

    def test_line_at_limit_is_accepted(self):
        line = "G1X" + "1" * (DEFAULT_MAX_LINE_LENGTH - 3)
        assert clean_program([line])[0].text == line

    def test_line_over_limit_is_rejected(self):
        line = "G1X" + "1" * (DEFAULT_MAX_LINE_LENGTH - 2)
        with pytest.raises(GCodeError, match="80 characters") as info:
            clean_program(["G21", line])
        assert info.value.line_no == 2

    def test_limit_is_measured_after_cleaning(self):
        # Long raw line, short once comments and spaces are gone.
        raw = "G0 X1 " + "(" + "x" * 200 + ")"
        assert clean_program([raw]) == [CleanLine(1, "G0X1")]

    def test_limit_is_configurable(self):
        with pytest.raises(GCodeError):
            clean_program(["G0X10"], max_line_length=4)
        assert clean_program(["G0X10"], max_line_length=5) == [CleanLine(1, "G0X10")]

    @pytest.mark.parametrize("raw", ["$H", "$x", " $RST=* ", "$SLP", "$C", "$J=G91X1F100", "$$"])
    def test_system_commands_rejected_with_line_number(self, raw):
        with pytest.raises(GCodeError, match="system command") as info:
            clean_program(["G21", "(setup)", raw, "G0X1"])
        assert info.value.line_no == 3
        assert info.value.raw == raw
        assert "line 3" in str(info.value)

    def test_dollar_inside_comment_is_fine(self):
        assert clean_program(["G21 ($H later)"]) == [CleanLine(1, "G21")]
