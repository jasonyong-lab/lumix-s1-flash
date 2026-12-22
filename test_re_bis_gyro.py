import unittest

from s1_bis_gyro import EpsonGyroSPI, GyroAxis


def transaction(peer, *mosi):
    peer.select(True)
    try:
        return tuple(peer.transfer(byte) for byte in mosi)
    finally:
        peer.select(False)


class EpsonGyroTests(unittest.TestCase):
    def setUp(self):
        self.first = GyroAxis(rate=0x123480, temperature=-0x124)
        self.second = GyroAxis(rate=-0x123480)
        self.peer = EpsonGyroSPI(self.first, self.second)

    def test_stock_configuration_broadcast_and_independent_readback(self):
        for address, value in ((1, 0x21), (2, 0x0D), (3, 0), (0x0B, 5), (0x1C, 0x4B)):
            self.assertEqual(transaction(self.peer, address, value), (None, None))
            self.assertEqual(transaction(self.peer, 0xA0 | address, 0xFF), (None, value))
            self.assertEqual(transaction(self.peer, 0xC0 | address, 0xFF), (None, value))

        transaction(self.peer, 0x22, 0x0A)
        self.assertEqual(transaction(self.peer, 0xA2, 0), (None, 0x0A))
        self.assertEqual(transaction(self.peer, 0xC2, 0), (None, 0x0D))
        self.assertEqual(transaction(self.peer, 0x82, 0), (None, None))
        self.assertIsNone(self.peer.transfer(0x8A))

    def test_global_rate_and_signed_byte_order(self):
        self.assertEqual(
            transaction(self.peer, 0x8A, *([0xFF] * 4)),
            (None, 0x12, 0x34, 0xED, 0xCB),
        )
        transaction(self.peer, 0x0B, 0x05)
        self.assertEqual(
            transaction(self.peer, 0x8A, *([0xFF] * 6)),
            (None, 0x12, 0x34, 0x80, 0xED, 0xCB, 0x80),
        )
        self.assertEqual(transaction(self.peer, 0xCA, 0, 0, 0), (None, 0xED, 0xCB, 0x80))

    def test_absent_axis_leaves_bus_undriven(self):
        peer = EpsonGyroSPI(None, self.second)
        transaction(peer, 0x0B, 5)
        self.assertEqual(transaction(peer, 0xA1, 0), (None, None))
        self.assertEqual(transaction(peer, 0xE1, 0), (None, None))
        self.assertEqual(
            transaction(peer, 0x8A, *([0xFF] * 6)),
            (None, None, None, None, 0xED, 0xCB, 0x80),
        )

    def test_temperature_status_and_left_aligned_data(self):
        self.assertEqual(transaction(self.peer, 0xA4, 0), (None, 0x0C))
        self.assertEqual(transaction(self.peer, 0xC4, 0), (None, 0x04))
        self.assertEqual(transaction(self.peer, 0xA8, 0, 0), (None, 0xED, 0xC0))
        self.assertEqual(transaction(self.peer, 0xC8, 0, 0), (None, None, None))


if __name__ == "__main__":
    unittest.main()
