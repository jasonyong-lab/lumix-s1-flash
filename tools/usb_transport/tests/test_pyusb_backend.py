"""USB descriptor and endpoint tests with a PyUSB API double."""

import sys
from types import ModuleType, SimpleNamespace

import pytest

from tools.usb_transport.ptp_transport import PTPIOError, PTPTimeoutError, PyUSBBackend


class Endpoint:
    wMaxPacketSize = 64

    def __init__(self, address, kind, calls):
        self.bEndpointAddress = address
        self.bmAttributes = kind
        self.calls = calls
        self.short_write = False

    def read(self, size, timeout):
        self.calls.append(("read", self.bEndpointAddress, size, timeout))
        return b"data"

    def write(self, data, timeout):
        self.calls.append(("write", self.bEndpointAddress, data, timeout))
        return len(data) - self.short_write


class Interface(list):
    def __init__(self, interface_class, alternate, endpoints):
        super().__init__(endpoints)
        self.bInterfaceClass = interface_class
        self.bInterfaceSubClass = self.bInterfaceProtocol = 1
        self.bInterfaceNumber = 2
        self.bAlternateSetting = alternate


class USBError(OSError):
    pass


class USBTimeoutError(USBError):
    pass


@pytest.fixture
def fake_usb(monkeypatch):
    calls = []
    bulk_in, bulk_out, interrupt = (
        Endpoint(address, kind, calls) for address, kind in ((0x85, 2), (0x06, 2), (0x89, 3))
    )
    config = [
        Interface(0xFF, 0, (bulk_in, bulk_out, interrupt)),
        Interface(6, 0, (bulk_in, bulk_out)),
        Interface(6, 1, (interrupt, bulk_out, bulk_in)),
    ]
    device = SimpleNamespace(
        get_active_configuration=lambda: config,
        is_kernel_driver_active=lambda number: calls.append(("kernel", number)) or True,
        detach_kernel_driver=lambda number: calls.append(("detach", number)),
        attach_kernel_driver=lambda number: calls.append(("attach", number)),
        set_interface_altsetting=lambda number, alt: calls.append(("alt", number, alt)),
    )
    usb = ModuleType("usb")
    usb.core = SimpleNamespace(
        find=lambda **kwargs: calls.append(("find", kwargs)) or device,
        USBError=USBError,
        USBTimeoutError=USBTimeoutError,
    )
    usb.util = SimpleNamespace(
        ENDPOINT_TYPE_BULK=2, ENDPOINT_TYPE_INTR=3, ENDPOINT_IN=0x80, ENDPOINT_OUT=0x00,
        endpoint_type=lambda attrs: attrs & 3,
        endpoint_direction=lambda address: address & 0x80,
        claim_interface=lambda dev, number: calls.append(("claim", number)),
        release_interface=lambda dev, number: calls.append(("release", number)),
        dispose_resources=lambda dev: calls.append(("dispose",)),
    )
    driver = object()
    usb.backend = ModuleType("usb.backend")
    usb.backend.libusb1 = SimpleNamespace(get_backend=lambda: driver)
    monkeypatch.setitem(sys.modules, "usb", usb)
    monkeypatch.setitem(sys.modules, "usb.backend", usb.backend)
    return usb, driver, calls, config


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_claim_endpoints_and_release(fake_usb, monkeypatch, platform):
    _, driver, calls, _ = fake_usb
    monkeypatch.setattr(sys, "platform", platform)
    backend = PyUSBBackend(0x1234, 0x5678)
    assert (backend.bulk_in.bEndpointAddress, backend.bulk_out.bEndpointAddress,
            backend.interrupt_in.bEndpointAddress) == (0x85, 0x06, 0x89)
    assert backend.read_bulk(150, 33) == b"data"
    assert backend.read_interrupt(32, 22) == b"data"
    backend.write_bulk(bytes(64), 100)
    backend.write_bulk(b"abc", 100)
    backend.close()
    backend.close()
    kernel_setup = [("kernel", 2), ("detach", 2)] if platform == "linux" else []
    kernel_cleanup = [("release", 2), ("attach", 2)] if platform == "linux" else []
    assert calls == [
        ("find", {"idVendor": 0x1234, "idProduct": 0x5678, "backend": driver}),
        *kernel_setup, ("claim", 2), ("alt", 2, 1),
        ("read", 0x85, 128, 33), ("read", 0x89, 32, 22),
        ("write", 0x06, bytes(64), 100), ("write", 0x06, b"", 100),
        ("write", 0x06, b"abc", 100), *kernel_cleanup, ("dispose",),
    ]


def test_missing_ptp_endpoints_releases_resources(fake_usb):
    _, _, calls, config = fake_usb
    config.pop()
    with pytest.raises(PTPIOError, match="no PTP interface"):
        PyUSBBackend()
    assert calls[-1] == ("dispose",)
    assert not any(call[0] == "claim" for call in calls)


def test_short_write_and_timeout_are_distinct(fake_usb, monkeypatch):
    backend = PyUSBBackend()

    def timed_out(size, timeout):
        raise USBTimeoutError("timed out")

    try:
        backend.bulk_out.short_write = True
        with pytest.raises(PTPIOError, match="short USB bulk write"):
            backend.write_bulk(bytes(64), 10)
        monkeypatch.setattr(backend.bulk_in, "read", timed_out)
        with pytest.raises(PTPTimeoutError, match="timed out"):
            backend.read_bulk(1024, 10)
    finally:
        backend.close()


@pytest.mark.parametrize("state", ["unconfigured", "alternate", "kernel_busy", "ready"])
def test_preserve_usb_settings(fake_usb, monkeypatch, state):
    usb, _, calls, config = fake_usb
    monkeypatch.setattr(sys, "platform", "linux")
    device = usb.core.find()
    if state == "unconfigured":
        def unconfigured():
            raise USBError(0, "Configuration not set")

        device.get_active_configuration = unconfigured
    if state in ("kernel_busy", "ready"):
        config[-1].bAlternateSetting = 0
    if state == "ready":
        device.is_kernel_driver_active = lambda _: False
        PyUSBBackend(preserve_usb_settings=True).close()
        assert ("claim", 2) in calls
    else:
        with pytest.raises(PTPIOError):
            PyUSBBackend(preserve_usb_settings=True)
        assert ("claim", 2) not in calls
    assert calls[-1] == ("dispose",)
    assert not any(call[0] in ("alt", "detach", "attach") for call in calls)
