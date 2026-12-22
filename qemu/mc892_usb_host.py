#!/usr/bin/env python3
"""Enumerate the MC892 virtual USB gadget and probe its read-only PTP operations."""

import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import socket
import struct
import time


DWC3 = "/machine/mc892-dwc3"
MAX_TRANSFER = 64 * 1024
SETUP = struct.Struct("<BBHHH")
PTP_HEADER = struct.Struct("<IHHI")
MAX_PTP_CONTAINER = 1024 * 1024
PANASONIC = 0x04DA
PTP_PIDS = frozenset((0x2374, 0x2382))
MNT_PID = 0x2370
OPEN_SESSION, GET_DEVICE_INFO, CLOSE_SESSION = 0x1002, 0x1001, 0x1003
PTP_OK = 0x2001


class QMPError(RuntimeError):
    pass


class USBError(RuntimeError):
    pass


class QMP:
    """Synchronous QMP client over an already connected binary stream."""

    def __init__(self, stream):
        self.stream = stream
        self.sequence = 0
        if "QMP" not in self._read():
            raise QMPError("missing QMP greeting")
        self.command("qmp_capabilities")

    def _read(self):
        line = self.stream.readline()
        if not line:
            raise EOFError("QMP socket closed")
        return json.loads(line)

    def command(self, command, **arguments):
        self.sequence += 1
        request = {"execute": command, "arguments": arguments, "id": self.sequence}
        self.stream.write((json.dumps(request) + "\n").encode())
        self.stream.flush()
        while True:
            reply = self._read()
            if "event" in reply:
                continue
            if reply.get("id") != self.sequence:
                raise QMPError("unexpected QMP reply ID")
            if "error" in reply:
                raise QMPError(f"{command}: {reply['error']['desc']}")
            if "return" in reply:
                return reply["return"]
            raise QMPError("unexpected QMP reply")


@dataclass(frozen=True)
class Transfer:
    status: str
    actual: int
    data: bytes


class USBHost:
    """A single host for the controller, with one outstanding token per physical EP."""

    def __init__(self, command, timeout=5.0, record=None):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        self.command = command
        self.timeout = timeout
        self.record = record

    def state(self):
        return self.command("qom-get", path=DWC3, property="state")

    def _link(self, action):
        self.command("qom-set", path=DWC3, property="host-link", value=action)
        if self.record:
            self.record({"link": action})

    def connect(self, speed="hs"):
        if speed not in ("hs", "ss"):
            raise ValueError("speed must be hs or ss")
        self._link(f"connect-{speed}")

    def disconnect(self):
        self._link("disconnect")

    def reset(self):
        self._link("reset")

    @staticmethod
    def _ep(ep):
        if type(ep) is not int or not 0 <= ep < 16:
            raise ValueError("physical endpoint must be in 0..15")
        return f"host-ep{ep}"

    def submit(self, ep, token, payload):
        prop = self._ep(ep)
        if token == "in" and type(payload) is int and 0 <= payload <= MAX_TRANSFER:
            value = {"token": token, "length": payload}
        elif token in ("setup", "out") and isinstance(payload, bytes) and len(payload) <= MAX_TRANSFER:
            value = {"token": token, "data": payload.hex()}
        else:
            raise ValueError("expected IN length or SETUP/OUT bytes within 64 KiB")
        self.command("qom-set", path=DWC3, property=prop, value=value)

    def poll(self, ep):
        result = self.command("qom-get", path=DWC3, property=self._ep(ep))
        data = bytes.fromhex(result["data"])
        actual = result["actual"]
        if not 0 <= actual <= MAX_TRANSFER or (data and len(data) != actual):
            raise USBError(f"EP{ep} malformed completion")
        return Transfer(result["status"], actual, data)

    def wait_ready(self):
        deadline = time.monotonic() + self.timeout
        while True:
            state = self.state()
            if (state["running"] and state["connected"] and
                    all(ep["enabled"] and ep["allocated"] for ep in state["endpoints"][:2])):
                return state
            if time.monotonic() >= deadline:
                raise USBError(f"gadget not ready (running={state['running']}, "
                               f"attached={state['attached']}, connected={state['connected']})")
            time.sleep(0.01)

    def transfer(self, ep, token, payload, deadline=None):
        if deadline is None:
            deadline = time.monotonic() + self.timeout
        if time.monotonic() >= deadline:
            raise USBError(f"EP{ep} {token} timed out before submission")
        self.submit(ep, token, payload)
        while True:
            done = self.poll(ep)
            if done.status != "pending" or time.monotonic() >= deadline:
                if self.record:
                    self.record({"ep": ep, "token": token, "status": done.status,
                                 "actual": done.actual,
                                 "request": payload if token == "in" else payload.hex(),
                                 "data": done.data.hex()})
                if done.status != "ok":
                    status = "timed out" if done.status == "pending" else done.status
                    raise USBError(f"EP{ep} {token}: {status}")
                if token == "in" and len(done.data) == done.actual <= payload:
                    return done.data
                if token != "in" and done.actual == len(payload) and not done.data:
                    return b""
                raise USBError(f"EP{ep} {token}: invalid completion length")
            time.sleep(0.01)

    def control(self, request_type, request, value=0, index=0, *, length=0, data=b""):
        """Complete SETUP, optional DATA, and the opposite-direction STATUS."""
        deadline = time.monotonic() + self.timeout
        in_direction = bool(request_type & 0x80)
        if in_direction and data or not in_direction and length:
            raise ValueError("control data must match the setup direction")
        size = length if in_direction else len(data)
        self.transfer(0, "setup", SETUP.pack(request_type, request, value, index, size), deadline)
        result = bytearray()
        if in_direction:
            while len(result) < size:
                chunk = self.transfer(1, "in", size - len(result), deadline)
                result.extend(chunk)
                if len(result) < size:
                    max_packet = self.state()["endpoints"][1]["max-packet"]
                    if not chunk or not max_packet or len(chunk) % max_packet:
                        break
        elif data:
            self.transfer(0, "out", data, deadline)
        if in_direction and size:
            self.transfer(0, "out", b"", deadline)
        else:
            self.transfer(1, "in", 0, deadline)
        return bytes(result)


def descriptors(blob):
    offset = 0
    while offset < len(blob):
        length = blob[offset]
        end = offset + length
        if length < 2 or end > len(blob):
            raise USBError(f"invalid descriptor length at offset {offset}")
        yield blob[offset + 1], blob[offset:end]
        offset = end


def configuration(blob):
    if (len(blob) < 9 or blob[:2] != b"\x09\x02" or
            int.from_bytes(blob[2:4], "little") != len(blob) or not blob[5]):
        raise USBError("invalid configuration header")
    interfaces = []
    interface = None
    for kind, desc in descriptors(blob[9:]):
        if kind == 4:
            if len(desc) < 9 or any((i["number"], i["alternate"]) == (desc[2], desc[3])
                                    for i in interfaces):
                raise USBError("invalid or duplicate interface descriptor")
            interface = {"number": desc[2], "alternate": desc[3], "endpoint-count": desc[4],
                         "class": list(desc[5:8]), "string-index": desc[8], "endpoints": []}
            interfaces.append(interface)
        elif kind == 5:
            if interface is None or len(desc) < 7:
                raise USBError("endpoint descriptor without a complete interface")
            address, transfer_type = desc[2], desc[3] & 3
            max_packet = int.from_bytes(desc[4:6], "little") & 0x7ff
            if (not 1 <= address & 0x7f <= 7 or not max_packet or
                    any(ep["address"] == address for ep in interface["endpoints"])):
                raise USBError(f"invalid or duplicate endpoint {address:#04x}")
            interface["endpoints"].append({"address": address, "type": transfer_type,
                                           "max-packet": max_packet})
    if (len({i["number"] for i in interfaces}) != blob[4] or
            any(len(i["endpoints"]) != i["endpoint-count"] for i in interfaces)):
        raise USBError("configuration interface or endpoint count mismatch")
    return {"value": blob[5], "string-index": blob[6], "interfaces": interfaces}


def bulk_endpoints(pid, config):
    expected = [6, 1, 1] if pid in PTP_PIDS else [0xff, 0xa0, 0xb0]
    matches = [i for i in config["interfaces"] if i["alternate"] == 0 and i["class"] == expected]
    if len(matches) != 1:
        raise USBError(f"missing unique interface {expected} for PID {pid:#06x}")
    endpoints = matches[0]["endpoints"]
    by_type = {(ep["type"], bool(ep["address"] & 0x80)): ep for ep in endpoints}
    if len(endpoints) != 3 or by_type.keys() != {(2, False), (2, True), (3, True)}:
        raise USBError("expected one bulk OUT, one bulk IN and one interrupt IN")
    return by_type[(2, False)]["address"], by_type[(2, True)]["address"]


def string_descriptor(host, index, language):
    header = host.control(0x80, 6, 0x300 | index, language, length=2)
    if len(header) != 2 or header[1] != 3 or header[0] < 2 or header[0] % 2:
        raise USBError(f"invalid USB string header for index {index}")
    wire = host.control(0x80, 6, 0x300 | index, language, length=header[0])
    if len(wire) != header[0] or wire[:2] != header:
        raise USBError(f"invalid USB string for index {index}")
    return wire[2:]


def enumerate_device(host):
    first = host.control(0x80, 6, 0x100, length=8)
    if len(first) != 8 or first[:2] != b"\x12\x01":
        raise USBError("invalid initial USB device descriptor")
    host.control(0, 5, 1)  # SET_ADDRESS
    device = host.control(0x80, 6, 0x100, length=18)
    if len(device) != 18 or device[:8] != first or not device[17]:
        raise USBError("invalid full USB device descriptor")
    vid, pid = struct.unpack_from("<HH", device, 8)
    if vid != PANASONIC or pid not in PTP_PIDS | {MNT_PID}:
        raise USBError(f"unexpected USB identity {vid:04x}:{pid:04x}")
    header = host.control(0x80, 6, 0x200, length=9)
    if len(header) != 9 or header[:2] != b"\x09\x02":
        raise USBError("invalid short configuration descriptor")
    size = int.from_bytes(header[2:4], "little")
    wire = host.control(0x80, 6, 0x200, length=size)
    if wire[:9] != header:
        raise USBError("configuration header changed between reads")
    config = configuration(wire)
    bulk_endpoints(pid, config)
    indices = set(device[14:17]) | {config["string-index"]}
    indices.update(i["string-index"] for i in config["interfaces"])
    indices.discard(0)
    strings, language = {}, None
    if indices:
        languages = [value for (value,) in struct.iter_unpack("<H", string_descriptor(host, 0, 0))]
        if not languages:
            raise USBError("USB language list is empty")
        language = 0x0409 if 0x0409 in languages else languages[0]
        strings = {str(i): string_descriptor(host, i, language).decode("utf-16le")
                   for i in sorted(indices)}
    host.control(0, 9, config["value"])  # SET_CONFIGURATION
    if host.control(0x80, 8, length=1) != bytes([config["value"]]):
        raise USBError("GET_CONFIGURATION did not confirm SET_CONFIGURATION")
    return {"vid": vid, "pid": pid, "address": 1, "device": device.hex(),
            "configuration": config, "configuration-wire": wire.hex(), "language": language,
            "strings": strings}


def device_info(data):
    if len(data) < 9:
        raise USBError("truncated PTP DeviceInfo header")
    standard, vendor, vendor_version = struct.unpack_from("<HIH", data)
    offset = 8

    def take(length):
        nonlocal offset
        end = offset + length
        if end > len(data):
            raise USBError("truncated PTP DeviceInfo field")
        field = data[offset:end]
        offset = end
        return field

    def string():
        units = take(1)[0]
        if not units:
            return ""
        field = take(2 * units)
        if field[-2:] != b"\0\0":
            raise USBError("unterminated PTP DeviceInfo string")
        return field[:-2].decode("utf-16le")

    extension = string()
    functional_mode = int.from_bytes(take(2), "little")
    info = {"standard-version": standard, "vendor-extension-id": vendor,
            "vendor-extension-version": vendor_version, "vendor-extension": extension,
            "functional-mode": functional_mode}
    for key in ("operations", "events", "device-properties", "capture-formats", "image-formats"):
        count = int.from_bytes(take(4), "little")
        info[key] = [value for (value,) in struct.iter_unpack("<H", take(count * 2))]
    for key in ("manufacturer", "model", "device-version", "serial-number"):
        info[key] = string()
    if offset != len(data):
        raise USBError("unexpected bytes after PTP DeviceInfo")
    return info


class PTP:
    def __init__(self, host, bulk_out, bulk_in):
        self.host = host
        self.out_ep = 2 * (bulk_out & 15)
        self.in_ep = 2 * (bulk_in & 15) + 1
        self.buffer = bytearray()

    def _read(self, deadline):
        while True:
            if len(self.buffer) >= PTP_HEADER.size:
                length, kind, code, transaction = PTP_HEADER.unpack_from(self.buffer)
                if not PTP_HEADER.size <= length <= MAX_PTP_CONTAINER:
                    raise USBError(f"invalid PTP container length {length}")
                if len(self.buffer) >= length:
                    payload = bytes(self.buffer[PTP_HEADER.size:length])
                    del self.buffer[:length]
                    return kind, code, transaction, payload
            self.buffer.extend(self.host.transfer(self.in_ep, "in", 16384, deadline))

    def _operation(self, code, transaction, parameters=b""):
        deadline = time.monotonic() + self.host.timeout
        request = PTP_HEADER.pack(PTP_HEADER.size + len(parameters), 1, code, transaction)
        self.host.transfer(self.out_ep, "out", request + parameters, deadline)
        kind, response, tid, payload = self._read(deadline)
        data = None
        if kind == 2 and code == GET_DEVICE_INFO and (response, tid) == (code, transaction):
            data = payload
            kind, response, tid, payload = self._read(deadline)
        if kind != 3 or tid != transaction or len(payload) % 4 or len(payload) > 20:
            raise USBError(f"invalid PTP response for {code:#06x}, transaction {transaction}")
        if response != PTP_OK:
            raise USBError(f"PTP operation {code:#06x} returned {response:#06x}")
        if code == GET_DEVICE_INFO and data is None:
            raise USBError("missing GetDeviceInfo data container")
        return data

    def session(self):
        self._operation(OPEN_SESSION, 0, struct.pack("<I", 1))
        data = self._operation(GET_DEVICE_INFO, 1)
        self._operation(CLOSE_SESSION, 2)
        return {"session-id": 1, "open-session": PTP_OK, "get-device-info": PTP_OK,
                "close-session": PTP_OK, "device-info-wire": data.hex(), "device-info": device_info(data)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qmp", required=True, type=Path, help="QEMU QMP Unix socket")
    parser.add_argument("--speed", choices=("hs", "ss"), default="hs")
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--trace", type=Path, help="write transfer records to a new JSONL file")
    parser.add_argument("--enumerate-only", action="store_true", help="skip the PTP session")
    parser.add_argument("action", nargs="?", default="enumerate",
                        choices=("enumerate", "state", "connect", "reset", "disconnect"))
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")
    report = {}
    try:
        with ExitStack() as stack:
            peer = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            peer.settimeout(args.timeout)
            peer.connect(os.fspath(args.qmp))
            qmp = QMP(stack.enter_context(peer.makefile("rwb")))
            trace = (stack.enter_context(args.trace.open("x", encoding="utf-8", buffering=1))
                     if args.trace else None)

            def record(event):
                print(json.dumps(event), file=trace)

            host = USBHost(qmp.command, args.timeout, record if trace else None)
            if args.action == "enumerate":
                already_connected = host.state()["connected"]
                host.connect(args.speed)
                if already_connected:
                    host.reset()
                host.wait_ready()
                report["usb"] = enumerate_device(host)
                pid = report["usb"]["pid"]
                if pid in PTP_PIDS and not args.enumerate_only:
                    report["ptp"] = PTP(host, *bulk_endpoints(pid, report["usb"]["configuration"])).session()
            elif args.action == "connect":
                host.connect(args.speed)
            elif args.action == "reset":
                host.reset()
            elif args.action == "disconnect":
                host.disconnect()
            report["state"] = host.state()
    except (OSError, EOFError, ValueError, QMPError, USBError) as error:
        print(json.dumps({**report, "error": str(error)}, indent=2))
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
