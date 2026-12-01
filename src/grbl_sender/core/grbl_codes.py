"""Human-readable meanings for GRBL 1.1 error and alarm codes.

Source: the GRBL 1.1 interface docs (error_codes_en_US.csv, alarm_codes_en_US.csv).
Target machine firmware confirmed as GRBL 1.1h (see docs/DECISIONS.md, 2026-12-01).
"""

ERROR_MESSAGES: dict[int, str] = {
    1: "Expected command letter: G-code words consist of a letter and a value.",
    2: "Bad number format: missing or invalid numeric value.",
    3: "Invalid statement: '$' system command not recognized or supported.",
    4: "Value < 0: negative value received for an expected positive value.",
    5: "Setting disabled: homing is not enabled in settings.",
    6: "Value < 3 usec: minimum step pulse time must be greater than 3 usec.",
    7: "EEPROM read fail: auto-restoring affected settings to defaults.",
    8: "Not idle: '$' command cannot be used unless GRBL is Idle.",
    9: "G-code lock: G-code is locked out during alarm or jog state.",
    10: "Homing not enabled: soft limits require homing to be enabled.",
    11: "Line overflow: max characters per line exceeded. Line was not executed.",
    12: "Step rate > 30kHz: setting would exceed the maximum step rate.",
    13: "Check door: safety door detected as opened.",
    14: "Line length exceeded: build info or startup line too long for EEPROM.",
    15: "Travel exceeded: jog target exceeds machine travel. Jog ignored.",
    16: "Invalid jog command: missing '=' or contains prohibited G-code.",
    17: "Setting disabled: laser mode requires PWM output.",
    20: "Unsupported command: unsupported or invalid G-code command in block.",
    21: "Modal group violation: more than one command from the same modal group.",
    22: "Undefined feed rate: feed rate has not been set.",
    23: "G-code command in block requires an integer value.",
    24: "More than one G-code command that requires axis words found in block.",
    25: "Repeated G-code word found in block.",
    26: "No axis words found in block for a command that requires them.",
    27: "Line number value is invalid.",
    28: "G-code command is missing a required value word.",
    29: "G59.x work coordinate systems are not supported.",
    30: "G53 only allowed with G0 and G1 motion modes.",
    31: "Axis words found in block when no command uses them.",
    32: "G2 and G3 arcs require at least one in-plane axis word.",
    33: "Motion command target is invalid.",
    34: "Arc radius value is invalid.",
    35: "G2 and G3 arcs require at least one in-plane offset word.",
    36: "Unused value words found in block.",
    37: "G43.1 tool length offset is not assigned to the configured tool length axis.",
    38: "Tool number greater than max supported value.",
}

ALARM_MESSAGES: dict[int, str] = {
    1: "Hard limit triggered. Position is likely lost. Re-homing is highly recommended.",
    2: "Soft limit: motion target exceeds machine travel. Position retained; safe to unlock.",
    3: "Reset while in motion. Position is likely lost. Re-homing is highly recommended.",
    4: "Probe fail: probe was not in the expected initial state.",
    5: "Probe fail: probe did not make contact within the programmed travel.",
    6: "Homing fail: the active homing cycle was reset.",
    7: "Homing fail: safety door was opened during homing.",
    8: "Homing fail: pull-off failed to clear the limit switch.",
    9: "Homing fail: could not find the limit switch within search distance.",
    10: "Homing fail: dual-axis machine could not find the second limit switch.",
}

# Hard and soft limit alarms. GRBL prints [MSG:Reset to continue] and ignores everything
# except a soft reset. Every other alarm resets the controller straight away.
CRITICAL_ALARMS: frozenset[int] = frozenset({1, 2})


def error_message(code: int | None) -> str:
    if code is None:
        return "Unknown error."
    return ERROR_MESSAGES.get(code, f"Unknown error code {code}.")


def alarm_message(code: int | None) -> str:
    if code is None:
        return "Unknown alarm."
    return ALARM_MESSAGES.get(code, f"Unknown alarm code {code}.")
