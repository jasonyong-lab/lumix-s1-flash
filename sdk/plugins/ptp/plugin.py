"""Passive replay of already-recorded, contiguous USB PTP containers."""
import struct

HEADER = struct.Struct("<IHHI")
MAX_CONTAINER = 1 << 20
MAX_FRAMES = 1024
SUCCESS, OPERATION_NOT_SUPPORTED = 0x2001, 0x2005
COMMAND, DATA, RESPONSE = 1, 2, 3
# PTP operations that are read-only, plus vendor session markers (recorded only).
OPERATIONS = {
    0x1001: ("GetDeviceInfo", 0, True),
    0x1014: ("GetDevicePropDesc", 1, True),
    0x1015: ("GetDevicePropValue", 1, True),
    0x9102: ("VendorOpenSession", 1, False),
    0x9103: ("VendorCloseSession", 0, False),
    0x9104: ("VendorDeviceInfo", 0, True),
    0x9801: ("GetObjectPropsSupported", 1, True),
    0x9802: ("GetObjectPropDesc", 2, True),
    0x9803: ("GetObjectPropValue", 2, True),
    0x9805: ("GetObjectPropList", 5, True),
}
PARAM_NAMES = {
    0x1014: ("property",), 0x1015: ("property",), 0x9102: ("session",),
    0x9801: ("object_format",), 0x9802: ("property", "object_format"),
    0x9803: ("handle", "property"), 0x9805: ("handle", "object_format", "property", "group", "depth"),
}
WRITE_OPS = {0x100B, 0x100C, 0x100D, 0x100E, 0x100F, 0x1010, 0x1012, 0x1013,
             0x1016, 0x1017, 0x1018, 0x1019, 0x101A, 0x101C, 0x101D,
             0x9804, 0x9806, 0x9807, 0x9808}


class WriteOpcodeRejected(ValueError):
    pass


class OpcodeNotAllowed(ValueError):
    pass


class Cursor:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def take(self, size):
        end = self.pos + size
        if end > len(self.data):
            raise ValueError("truncated PTP dataset")
        value = self.data[self.pos:end]
        self.pos = end
        return value

    def number(self, size, signed=False):
        return int.from_bytes(self.take(size), "little", signed=signed)

    def string(self):
        length = self.number(1)
        if length == 0:
            return ""
        data = self.take(length * 2)
        if data[-2:] != b"\0\0":
            raise ValueError("unterminated PTP string")
        return bytes(data[:-2]).decode("utf-16-le")

    def value(self, code):
        if code == 0xFFFF:
            return self.string()
        kind = code & ~0x4000
        if not 1 <= kind <= 10:
            raise ValueError("unsupported PTP datatype")
        width = 1 << ((kind - 1) // 2)
        signed = kind % 2 == 1
        if code & 0x4000:
            count = self.number(4)
            if count > 4096:
                raise ValueError("PTP array exceeds entry limit")
            return [self.number(width, signed) for _ in range(count)]
        return self.number(width, signed)

    def end(self):
        if self.pos != len(self.data):
            raise ValueError("trailing bytes in PTP dataset")


def parse_containers(wire):
    if not wire:
        raise ValueError("empty PTP capture")
    view = memoryview(wire)
    offset, frames = 0, 0
    while offset < len(view):
        frames += 1
        if frames > MAX_FRAMES or len(view) - offset < HEADER.size:
            raise ValueError("PTP frame count limit or truncated header")
        size, kind, code, txid = HEADER.unpack_from(view, offset)
        if not HEADER.size <= size <= MAX_CONTAINER or offset + size > len(view):
            raise ValueError("invalid PTP length or truncated body")
        if kind not in (COMMAND, DATA, RESPONSE):
            raise ValueError("unsupported PTP container type")
        payload = view[offset + HEADER.size:offset + size]
        if kind != DATA and (len(payload) > 20 or len(payload) % 4):
            raise ValueError("invalid PTP parameter length")
        yield kind, code, txid, payload
        offset += size


def device_info(cur):
    info = {"standard_version": cur.number(2), "vendor_extension_id": cur.number(4),
            "vendor_extension_version": cur.number(2), "vendor_extension_description": cur.string(),
            "functional_mode": cur.number(2)}
    for key in ("operations", "events", "device_properties", "capture_formats", "image_formats"):
        info[key] = cur.value(0x4004)
    for key in ("manufacturer", "model", "device_version", "serial_number"):
        info[key] = cur.string()
    return info


def property_desc(cur, object_property):
    code, data_type, access = cur.number(2), cur.number(2), cur.number(1)
    desc = dict(code=code, data_type=data_type, access=access, default=cur.value(data_type))
    if object_property:
        desc["group"] = cur.number(4)
    else:
        desc["current"] = cur.value(data_type)
    form = desc["form"] = cur.number(1)
    if form == 1:
        desc["range"] = [cur.value(data_type) for _ in range(3)]
    elif form == 2:
        count = cur.number(2)
        if count > 4096:
            raise ValueError("PTP enumeration exceeds entry limit")
        desc["values"] = [cur.value(data_type) for _ in range(count)]
    elif form != 0:
        desc["form_details"] = "UNKNOWN"
        desc["form_bytes"] = len(cur.take(len(cur.data) - cur.pos))
    return desc


def dataset(opcode, params, payload, types):
    cur = Cursor(payload)
    if opcode == 0x1001:
        result = device_info(cur)
    elif opcode == 0x9104:
        if len(payload) != 32:
            raise ValueError("9104 dataset must contain 32 bytes")
        result = {"words_le32": [cur.number(4) for _ in range(8)], "field_meanings": "UNKNOWN"}
        if result["words_le32"][2] + 12 != len(payload):
            raise ValueError("9104 internal length mismatch")
    elif opcode == 0x9801:
        result = {"object_format": params[0], "properties": cur.value(0x4004)}
    elif opcode in (0x1014, 0x9802):
        result = property_desc(cur, object_property=opcode == 0x9802)
        if result["code"] != params[0]:
            raise ValueError("PTP property code mismatch")
        types.setdefault((opcode, params[0]), set()).add(result["data_type"])
    elif opcode in (0x1015, 0x9803):
        if opcode == 0x1015:
            observed = types.get((0x1014, params[0]), ())
        else:
            observed = types.get((0x9802, params[1]), ())
        if len(observed) != 1:
            return {"data_type": "UNKNOWN", "bytes": len(payload), "hex_prefix": payload[:32].hex()}
        data_type, = observed
        result = {"data_type": data_type, "type_basis": "capture_property_descriptor",
                  "value": cur.value(data_type)}
    else:  # 9805
        count = cur.number(4)
        if count > 4096:
            raise ValueError("PTP property list exceeds entry limit")
        rows = []
        for _ in range(count):
            handle, code, data_type = cur.number(4), cur.number(2), cur.number(2)
            rows.append(dict(handle=handle, code=code, data_type=data_type, value=cur.value(data_type)))
        result = {"properties": rows}
    cur.end()
    return result


def finish(opcode, txid, params, response, payload, types):
    code, response_params = response
    if (code & 0xF000) not in (0x2000, 0xA000):
        raise ValueError("invalid PTP response code")
    record = dict(opcode=opcode, txid=txid, params=params, response=code, response_params=response_params)
    if opcode == 0x9804:
        if payload is not None or code != OPERATION_NOT_SUPPORTED:
            raise WriteOpcodeRejected("write opcode 9804 rejected; replay only accepts the recorded default response")
        return dict(record, status="REJECTED_WRITE_OPCODE", dispatch="DEFAULT")
    name, _, needs_data = OPERATIONS[opcode]
    if (payload is not None and not needs_data) or (code == SUCCESS and needs_data and payload is None):
        raise ValueError("PTP data phase does not match operation")
    body = dataset(opcode, params, payload, types) if code == SUCCESS and payload is not None else None
    arguments = dict(zip(PARAM_NAMES.get(opcode, ()), params))
    if opcode == 0x9805:
        arguments["object_format"] &= 0xFFFF
    return dict(record, name=name, status="REPLAYED", data=body, arguments=arguments)


def replay(wire):
    records, types = [], {}
    pending, payload = None, None
    for kind, code, txid, data in parse_containers(wire):
        if kind == COMMAND:
            if pending is not None:
                raise ValueError("PTP command before prior response")
            if code not in OPERATIONS and code != 0x9804:
                if code in WRITE_OPS:
                    raise WriteOpcodeRejected("write opcode rejected")
                raise OpcodeNotAllowed("PTP opcode outside replay allowlist")
            _, count, _ = OPERATIONS.get(code, (None, 2, False))
            if len(data) != count * 4:
                raise ValueError("unexpected PTP command parameter count")
            params = tuple(word for (word,) in struct.iter_unpack("<I", data))
            pending = code, txid, params
            payload = None
            continue
        if pending is None or txid != pending[1]:
            raise ValueError("PTP transaction ID mismatch or missing command")
        if kind == DATA:
            if pending[0] == 0x9804:
                raise WriteOpcodeRejected("write opcode 9804 data rejected")
            if payload is not None or code != pending[0]:
                raise ValueError("duplicate PTP data phase or opcode mismatch")
            payload = data
            continue
        response = code, tuple(word for (word,) in struct.iter_unpack("<I", data))
        records.append(finish(*pending, response, payload, types))
        pending = None
    if pending is not None:
        raise ValueError("truncated PTP transaction")
    return records


def init(wire_hex):
    return {"wire": bytes.fromhex(wire_hex)}


def tick(state, _):
    state["report"] = {"transactions": replay(state["wire"]), "transport": "USB_CONTAINER_REPLAY",
                       "camera_execution": "NOT_RUN"}


def render(state):
    return state["report"]


def deinit(state):
    state.clear()
