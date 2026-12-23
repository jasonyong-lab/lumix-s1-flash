"""Is the board's VIN field clock the same clock the recorder timestamps with?

The flash analysis converts raw ticks into milliseconds by calibrating against
a time source. On the ``mc892`` model those two are not the same clock:

* the VIN device schedules its field interrupts on ``QEMU_CLOCK_VIRTUAL``, which
  a qtest ``clock_step`` advances;
* the recorder reads ``MC892_TICK_VA`` out of guest RAM, which nothing in the
  model ever writes.

An earlier attempt armed VIN through gdbstub and was killed: the stub runs in
physical memory mode, and an ``M`` write to a VIN MMIO window resets the
connection instead of taking effect. That is itself the finding -- the two
subsystems are not reachable through one path -- but a test that dies is not a
test, so these cases assert the separation from the recorder side, where the
statements are checkable.

Scope: MC892 model only. No shutter, no hot shoe, no flash, no real timing.
"""

import struct
import unittest

import pytest

from qemu.test_flash_trace_board import CLOCK, BoardHarness

import flash_trace as ft


class VinRecorderClockTests(unittest.TestCase):
    """Recorder-side statements about the model's two clocks.

    Composition, not inheritance: the board cases already run under their own
    module and repeating them here would double the QEMU launches without
    checking anything new.
    """

    @classmethod
    def setUpClass(cls):
        BoardHarness.setUpClass.__func__(cls)

    start_board = BoardHarness.start_board
    stop_board = BoardHarness.stop_board
    call = BoardHarness.call
    press = BoardHarness.press
    key_packet = BoardHarness.key_packet
    cdu = BoardHarness.cdu
    export = BoardHarness.export
    trace_header = BoardHarness.trace_header
    init_recorder = BoardHarness.init_recorder
    set_reg = BoardHarness.set_reg

    def test_the_model_never_synthesises_a_tick_word(self):
        """Nothing in the model writes the tick, so it stays exactly as loaded."""
        self.start_board()
        self.init_recorder()
        self.assertEqual(self.rsp.read(CLOCK, 4), b"\x00" * 4)
        # Let the board execute for a while; a synthesised tick would appear.
        for _ in range(4):
            self.call("ft_control", 3, 0, 0)  # cmd 3 returns ft_port_tick()
        self.assertEqual(self.rsp.read(CLOCK, 4), b"\x00" * 4,
                         "a synthesised tick would make QEMU calibration look "
                         "measured while being invented")

    def test_ft_port_tick_is_a_plain_load_of_that_word(self):
        """cmd 3 must echo the injected word, not a model counter."""
        self.start_board()
        self.init_recorder()
        for value in (0, 1, 123_456, 0xFFFFFFFF):
            self.rsp.write(CLOCK, struct.pack("<I", value))
            self.assertEqual(self.call("ft_control", 3, 0, 0), value)

    def test_a_gap_tracks_the_injected_ticks_not_the_model_clock(self):
        """Same board, different injected ticks: the reported gap must differ.

        This build bakes with off, so a status-0 CDU callback cannot be told
        apart from a prepass. `analyze` keeps that on the issue list but still
        reports the gap; `allow_unknown` only silences the issue. Both facts
        are asserted so neither drifts silently.
        """
        def gaps(first, step, **kwargs):
            self.start_board()
            self.init_recorder()
            self.assertEqual(self.call("ft_control", 1, 2, 3), 0)
            self.press(first)
            self.cdu(first + 112)
            self.cdu(first + 112 + step)
            self.cdu(first + 112 + step + 2 * step)
            self.press(first + 112 + 3 * step + 10, down=0, up=0x800)
            self.assertEqual(self.call("ft_control", 2, 0, 3), 0)
            address = self.call("ft_control", 0, 0, 3)
            header = self.trace_header(address)
            report = ft.analyze(self.export(address, header["count"]),
                                hz=1000.0, **kwargs)
            self.stop_board()
            return report

        flagged = gaps(1000, 60)
        self.assertIn("prepass_unknown_when_baking_off", flagged["issues"])
        self.assertEqual(flagged["cdu_gaps"], [60.0, 120.0],
                         "the gap must follow the injected ticks")

        silenced = gaps(1000, 60, allow_unknown=True)
        # `allow_unknown` permits the measurement; it does not erase the issue,
        # so the operator still sees what the number rests on.
        self.assertIn("prepass_unknown_when_baking_off", silenced["issues"])
        self.assertEqual(silenced["cdu_gaps"], flagged["cdu_gaps"],
                         "permitting an unknown must not change the numbers")

        wide = gaps(1000, 140, allow_unknown=True)["cdu_gaps"]
        self.assertEqual(wide, [140.0, 280.0])
        self.assertNotEqual(wide, silenced["cdu_gaps"],
                            "a constant gap would mean the model's own clock "
                            "leaked into the measurement")

    def test_without_a_calibration_source_the_report_stays_in_ticks(self):
        """No hz and no calibration means unit must not be ms."""
        self.start_board()
        self.init_recorder()
        self.assertEqual(self.call("ft_control", 1, 2, 3), 0)
        self.press(100)
        self.cdu(101)
        self.assertEqual(self.call("ft_control", 2, 0, 3), 0)
        address = self.call("ft_control", 0, 0, 3)
        header = self.trace_header(address)
        report = ft.analyze(self.export(address, header["count"]))
        self.assertNotEqual(report["unit"], "ms",
                            "the board supplies no tick rate, so claiming "
                            "milliseconds would be an invention")

    def test_ft_port_tick_is_just_a_load_with_no_clock_bridge(self):
        """The port function is 12 bytes: one volatile load and a return.

        If a clock bridge is ever added this case must change deliberately,
        rather than a silent conversion appearing in a report.
        """
        self.start_board()
        self.init_recorder()
        # Both extremes are representable and neither implies a rate.
        for value in (1, 0x7FFFFFFF):
            self.rsp.write(CLOCK, struct.pack("<I", value))
            self.assertEqual(self.call("ft_control", 3, 0, 0), value)
        self.assertEqual(self.symbol_sizes["ft_port_tick"], 12)


if __name__ == "__main__":
    unittest.main()
