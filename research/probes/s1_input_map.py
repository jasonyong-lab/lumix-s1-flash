"""MC892 V2.40 input coordinates, Q274 payload fields, and stock table checks."""

import argparse
import json
import struct


ADC_CHANNELS = (range(12), range(20, 27), range(27, 31))
GPIO_PADS = (
    0x7F081C2C, 0x7F081C4C, 0x7F081000, 0x7F081038,
    0x7F08103C, 0x7F08106C, 0x7F08004C, 0x7F082C3C,
    0x7F080004, 0x7F080068, 0x7F08040C, 0x7F08104C,
    0x7F081808, 0x7F082000, 0x7F082050, 0x7F082814,
    0x7F082004,
)
Q274_MESSAGE = 0x124001
Q274_SIZE = 84

# 0x2e1b1a and its 27 pairs at 0x026d7b84.
RAW_KEY_MAP = (
    (0x00000001, 0x00000100), (0x00000002, 0x00000200),
    (0x00000008, 0x00000004), (0x00000010, 0x00000008),
    (0x00000020, 0x00000002), (0x00000040, 0x00000001),
    (0x00000800, 0x00000040), (0x00000080, 0x00000080),
    (0x00001000, 0x00000010), (0x00000100, 0x00000020),
    (0x00004000, 0x00004000), (0x00000200, 0x00002000),
    (0x00000400, 0x00000400), (0x00000004, 0x00010000),
    (0x00002000, 0x00000800), (0x00080000, 0x00080000),
    (0x00800000, 0x00010000), (0x01000000, 0x00020000),
    (0x00400000, 0x00000400), (0x00010000, 0x00800000),
    (0x00008000, 0x01000000), (0x00040000, 0x02000000),
    (0x00020000, 0x00100000), (0x00100000, 0x00200000),
    (0x00200000, 0x00400000), (0x02000000, 0x80000000),
    (0x08000000, 0x00004000),
)
# Firmware's first key-name table, 0xc3aad0..0xc3abc7.
KEY_NAMES = {
    0x00000008: "KEY_UP", 0x00000001: "KEY_DOWN",
    0x00000002: "KEY_LEFT", 0x00000010: "KEY_RIGHT",
    0x00000020: "KEY_CENTER", 0x00000040: "KEY_PLAY",
    0x00000080: "KEY_DISPLAY", 0x00000100: "KEY_DELETE",
    0x00000200: "KEY_SHUTTER_HALF", 0x00000800: "KEY_SHUTTER_FULL",
    0x00000400: "KEY_MOVIE", 0x00002000: "KEY_AF_AE_LOCK",
    0x00004000: "KEY_Q_MENU", 0x00008000: "KEY_LCD_EVF",
    0x00010000: "KEY_FILM", 0x00020000: "KEY_LPSW",
    0x00040000: "KEY_AF_MF", 0x00080000: "KEY_IA",
    0x00100000: "KEY_FUNCTION_1", 0x00200000: "KEY_FUNCTION_2",
    0x00400000: "KEY_FUNCTION_3", 0x80000000: "KEY_FUNCTION_4",
    0x00800000: "KEY_FUNCTION_5", 0x01000000: "KEY_ISO",
    0x02000000: "KEY_WB", 0x00001000: "KEY_EXPOSE",
    0x04000000: "KEY_KURU_PON", 0x08000000: "CONTROL_DIAL_LEFT",
    0x10000000: "CONTROL_DIAL_RIGHT", 0x20000000: "ZOOM_LEVER_WIDE",
    0x40000000: "ZOOM_LEVER_TELE",
}

# QMP values that enter the original ADC and GPIO samplers.
ADC_KEYS = {
    "play": (1, 26, 240, 512),
    "display": (1, 26, 900, 512),
    "center": (1, 20, 387, 700),
    "q-menu": (1, 20, 0, 700),
    "function-3": (1, 20, 184, 700),
    "function-2": (1, 21, 0, 800),
    "up": (2, 27, 387, 900),
    "down": (2, 27, 184, 900),
    "left": (2, 27, 602, 900),
}
PAD_KEYS = {"shutter-half": (3, False), "delete": (4, True), "movie": (10, False)}
SELECTOR_ADC = (0, 9)
DRIVE_ADC = (0, 1)
MODE_ADC = (1, 22, 25)

# 0x2e1b9a probes channel 22 before channel 25. Centers come from the
# firmware's initialization of 0x001c9000, offsets 0x1a0 through 0x1a6.
MODE_PRIMARY = ((0, 0x11), (184, 0x10), (417, 0x0B), (615, 0x16), (805, 0x1A))
MODE_SECONDARY = ((0, 0x12), (184, 0x0D), (417, 0x17), (615, 0x18))
MODE_DIAL_SAMPLES = {
    "a": (0, 1023), "p": (184, 1023), "ia": (417, 1023), "c2": (805, 1023),
    "s": (1023, 0), "m": (1023, 184), "movie": (1023, 417), "c1": (1023, 615),
}
DRIVE_DIAL_SAMPLES = {"single": 490, "post-focus": 0, "self": 156}
NAVIGATION_LADDER = ((0, 0x8), (387, 0x10), (602, 0x20), (184, 0x40))
# ISR tail address, active-low gate, phase pad, and explicit reversal bit.
ROTARY_EDGES = (
    (0x29DC0A, 0x7F083020, 0x7F08281C, True),
    (0x29DC6C, 0x7F080028, 0x7F08002C, False),
    (0x29DD7C, 0x7F080050, 0x7F08203C, False),
    (0x29DEA4, 0x7F081054, 0x7F080030, True),
)


def adc_register(bank, channel):
    if not 0 <= bank < len(ADC_CHANNELS) or channel not in ADC_CHANNELS[bank]:
        raise ValueError("channel outside selected ADC bank")
    return 0x7F030014 + bank * 0x1000 + 4 * (channel - ADC_CHANNELS[bank].start)


def cook_key_mask(raw):
    """Apply the stock raw-to-logical table before per-event filtering."""
    mask = 0
    for source, mapped in RAW_KEY_MAP:
        if raw & source:
            mask |= mapped
    if mask & 0x200:
        mask |= 0x100
    return mask


def decode_play_ladder(sample, pad_high=True):
    """Decode ADC1 ch26 and 0x7F08040C in the unmasked scan."""
    if not 0 <= sample <= 1023:
        raise ValueError("invalid play ladder sample")
    mask = 0 if pad_high else 0x400
    if sample <= 340:
        return mask | 0x800
    if sample >= 683:
        return mask | 0x80
    return mask


def decode_center_ladder(sample):
    """Decode ADC1 ch20 outside the firmware's timed center override."""
    if not 0 <= sample <= 1023:
        raise ValueError("invalid center ladder sample")
    if 331 <= sample <= 443:
        return 0x100
    if sample <= 56:
        return 0x4000
    if 128 <= sample <= 240:
        return 0x200000
    return 0


def decode_navigation_ladder(sample, held=0):
    """Decode ADC2 ch27. The latched direction persists until a neutral sample."""
    if not 0 <= sample <= 1023:
        raise ValueError("invalid navigation ladder sample")
    for center, raw in NAVIGATION_LADDER:
        if abs(sample - center) <= 56:
            return held or raw
    return 0


def decode_mode_dial(primary, secondary, previous):
    """Classify the two ADC samples before the mode change filter."""
    if not (0 <= primary <= 1023 and 0 <= secondary <= 1023 and 0 <= previous <= 255):
        raise ValueError("invalid mode dial sample or previous code")
    for sample, positions in ((primary, MODE_PRIMARY), (secondary, MODE_SECONDARY)):
        for center, code in positions:
            if abs(sample - center) <= 56:
                return code
    return previous


def decode_drive_dial(sample):
    """Classify the ADC0 ch1 reading with the V2.40 default EEP center."""
    if not 0 <= sample <= 1023:
        raise ValueError("invalid drive dial sample")
    # The 0x2e1618 EEP halfword at +0x178 defaults to 156.
    for center, code in ((672, 2), (490, 0), (0, 3), (156, 4), (317, 7)):
        if abs(sample - center) <= 56:
            return code
    return 2


def decode_rotary_step(phase_bits):
    """Replay 0x2e1636 given both phase bits and the reversal bit."""
    same_phase = bool(phase_bits & 1) == bool(phase_bits & 2)
    return 1 if same_phase != bool(phase_bits & 0x10) else -1


def decode_q274(payload):
    if len(payload) != Q274_SIZE:
        raise ValueError("0x124001 requires an 84-byte payload")
    held, press, repeat, release = struct.unpack_from("<4I", payload)
    return {
        "held": held, "press": press, "repeat": repeat, "release": release,
        "mode": payload[0x3D], "drive_nibble": payload[0x30] >> 4,
        "selector": payload[0x34] & 7, "pad_1c2c_level": (payload[0x35] >> 3) & 1,
        "dial_deltas": struct.unpack_from("<b", payload, 0x3E) +
                       struct.unpack_from("<4b", payload, 0x40),
    }


def stock_tables(firmware=None):
    """Read verified stock inputs in memory and return the input table evidence."""
    from s1_coproc_re import scatter_source
    from s1_rtos_probe import key_thresholds
    from s1_soc_re import PROGRAM, stock
    from s1_updater_map import program_architecture

    parts, identity = stock({"program", "eep_fix"}, firmware)
    program = parts["program"]
    scatter = program_architecture(program, 0)["scatter"]

    def at(address, size):
        if not PROGRAM <= address < PROGRAM + len(program):
            row = scatter_source(scatter, address, size)
            if row is None or row["source_va"] is None:
                raise ValueError(f"missing copied table at {address:#x}")
            address = row["source_va"]
        data = program[address - PROGRAM:address - PROGRAM + size]
        if len(data) != size:
            raise ValueError(f"truncated table at {address:#x}")
        return data

    names = {}
    for pointer, value in struct.iter_unpack("<II", at(0xC3AAD0, 31 * 8)):
        start = pointer - PROGRAM
        end = program.index(0, start, start + 64)
        names[value] = program[start:end].decode("ascii")
    adc_pointers = struct.unpack("<36I", at(0x026D6E84, 36 * 4))
    pad_ids = {addr: pin for pin, addr in struct.iter_unpack("<II", at(0xC10840, 232 * 8))}
    return {
        "component_sha256": {name: row["sha256"] for name, row in identity.items()},
        "adc_registers": [adc_pointers[12 * bank:12 * bank + count]
                          for bank, count in enumerate(at(0xC737F4, 3))],
        "gpio_pads": {hex(addr): pad_ids[addr] for addr in GPIO_PADS},
        "rotary_edges": ROTARY_EDGES,
        "raw_key_map": tuple(struct.iter_unpack("<II", at(0x026D7B84, 27 * 8))),
        "key_names": names,
        "mode_centers": struct.unpack("<4H", at(0x001C91A0, 8)),
        "navigation_centers": struct.unpack("<4H", at(0x001C91AE, 8)),
        "drive_center": struct.unpack("<H", at(0x001C9178, 2))[0],
        "selector_codes": list(at(0xC74574, 5)),
        "selector_threshold_rows": key_thresholds(parts["eep_fix"]),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firmware", help="S1 V2.40 zip")
    args = parser.parse_args(argv)
    print(json.dumps(stock_tables(args.firmware), indent=2))


if __name__ == "__main__":
    main()
