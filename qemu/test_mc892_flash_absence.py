"""What the MC892 model provably cannot tell you about flash.

The board can run the recorder and the host analyser can read what it wrote.
That is easy to mistake for flash verification, so this module states the
opposite in executable form: the model has no X-sync line, no hot-shoe contact
sense, no recycle timing and no lamp state. A test that "did flash timing" here
would be measuring the test's own arithmetic.

The checks are deliberately about absence. Each one fails if someone later adds
a bridge, which forces the claim to be revisited instead of quietly upgraded.
"""

import re
import unittest

from qemu.test_flash_trace_board import CLOCK, BoardHarness

import flash_trace as ft

# Every hot-shoe / flash related concept the real camera can expose. None of
# them exists as a register or a property in this model.
# Matched as whole identifiers: "ttl" is a substring of LITTLE_ENDIAN and
# "strobe" is already the BIS SPI chip-select, so a bare substring search would
# report phantoms instead of flash support.
ABSENT_CONCEPTS = (
    "x_sync", "hotshoe", "hot_shoe", "flash_fire", "flash_ready",
    "recycle", "ttl_mode", "hss", "lamp_state", "xenon",
)


class FlashCapabilityTests(unittest.TestCase, BoardHarness):
    """The board surface offers no flash signal; assert it stays that way."""

    @classmethod
    def setUpClass(cls):
        BoardHarness.setUpClass.__func__(cls)

    def test_no_flash_concept_appears_in_the_model_sources(self):
        """A grep over the device sources must find none of these names."""
        from pathlib import Path

        root = Path(__file__).resolve().parent
        sources = [p for p in root.glob("mc892_*.c")] + [root / "mc892_sd_input.c"]
        present = []
        for name in ABSENT_CONCEPTS:
            pattern = re.compile(rf"\b{re.escape(name)}\b")
            for path in sources:
                if pattern.search(path.read_text(errors="replace").lower()):
                    present.append(f"{name} in {path.name}")
                    break
        self.assertEqual(present, [],
                         "the model gained a flash concept; every board-derived "
                         "flash claim must be re-derived before it can be used")

    def test_the_recorder_reports_no_flash_related_issue_field(self):
        """`analyze` has no field that could be mistaken for a flash verdict."""
        report = ft.analyze(self.minimal_trace())
        for name in ABSENT_CONCEPTS:
            self.assertNotIn(name, report)
        # The keys that do exist are about software markers only.
        for key in ("frames", "frame_identity", "issues", "caveats"):
            if key in report:
                value = report[key]
                self.assertIsNotNone(value, key)

    def test_a_fresh_board_has_no_flash_state_to_read(self):
        """The only timing word the board exposes is the injected tick."""
        self.start_board()
        self.init_recorder()
        # Before injection the word is whatever the load left: zero.
        self.assertEqual(self.rsp.read(CLOCK, 4), b"\x00" * 4)
        # There is no second word that would carry a flash or shoe state.
        self.assertEqual(self.rsp.read(CLOCK + 4, 4), b"\x00" * 4)
        self.stop_board()

    def minimal_trace(self):
        """One press, one callback: enough for `analyze`, no flash claim."""
        self.start_board()
        self.init_recorder()
        self.assertEqual(self.call("ft_control", 1, 2, 3), 0)
        self.press(1000)
        self.cdu(1112)
        self.press(1200, down=0, up=0x800)
        self.assertEqual(self.call("ft_control", 2, 0, 3), 0)
        address = self.call("ft_control", 0, 0, 3)
        header = self.trace_header(address)
        data = self.export(address, header["count"])
        self.stop_board()
        return data


if __name__ == "__main__":
    unittest.main()
