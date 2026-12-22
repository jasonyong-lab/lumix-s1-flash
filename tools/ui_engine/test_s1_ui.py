"""Engine regression tests and PNG export.

Run directly with --out-dir PATH [--size WIDTHxHEIGHT] to export previews.
"""

import argparse
import ctypes as ct
from enum import IntEnum
from pathlib import Path
import re
import struct
import subprocess
from tempfile import TemporaryDirectory
import zlib

import pytest

HERE = Path(__file__).resolve().parent
C99_FLAGS = ["-std=c99", "-Wall", "-Wextra", "-Werror"]
FREESTANDING_FLAGS = ["-ffreestanding", "-fno-builtin"]


class Mode(IntEnum):
    HIDDEN = 0
    BAR = 1
    PANEL = 2


class Event(IntEnum):
    RIGHT_LONG = 0
    UP = 1
    DOWN = 2
    LEFT = 3
    RIGHT = 4
    DIAL_NEXT = 5
    DIAL_PREV = 6
    SET = 7
    BACK = 8
    SHUTTER_HALF = 9
    FRONT_NEXT = 10
    FRONT_PREV = 11
    WHEEL_NEXT = 12
    WHEEL_PREV = 13
    REAR_NEXT = 14
    REAR_PREV = 15


class TouchPhase(IntEnum):
    TAP = 0
    DOWN = 1
    MOVE = 2
    UP = 3


class Tab(IntEnum):
    LUT = 0
    VIDEO = 1
    SYS = 2


class Action(IntEnum):
    LUT = 0
    STRENGTH = 1
    JPEG = 2
    DITHER = 3
    VIDEO = 4
    UNINSTALL = 5
    PB_BYPASS = 6
    RESCAN_SD = 7
    SAVE_CFG = 8


NO_LAYER = 3
ActionCb = ct.CFUNCTYPE(None, ct.c_void_p, ct.c_int, ct.c_uint, ct.c_uint32)
FillCb = ct.CFUNCTYPE(None, ct.c_void_p, *([ct.c_int] * 4), ct.c_uint32)
BorderCb = ct.CFUNCTYPE(None, ct.c_void_p, *([ct.c_int] * 5), ct.c_uint32)
DrawTextCb = ct.CFUNCTYPE(None, ct.c_void_p, ct.c_int, ct.c_int, ct.c_char_p, ct.c_int, ct.c_uint32)
MeasureTextCb = ct.CFUNCTYPE(ct.c_int, ct.c_void_p, ct.c_char_p, ct.c_int)


class GfxOps(ct.Structure):
    _fields_ = [
        ("fill_rect", FillCb),
        ("draw_rect_border", BorderCb),
        ("draw_text", DrawTextCb),
        ("measure_text", MeasureTextCb),
    ]


class Layer(ct.Structure):
    _fields_ = [("lut_index", ct.c_uint16), ("strength", ct.c_uint8)]


class State(ct.Structure):
    _fields_ = [
        ("lut_names", ct.POINTER(ct.c_char_p)),
        ("action_cb", ActionCb),
        ("action_ctx", ct.c_void_p),
        ("baked_jpegs", ct.c_uint32),
        ("dirty", ct.c_uint32),
        ("lut_count", ct.c_uint16),
        ("layers", Layer * 3),
        ("mode", ct.c_int),
        ("tab", ct.c_int),
        ("focus", ct.c_uint8),
        ("active_layer", ct.c_uint8),
        ("jpeg_enabled", ct.c_uint8),
        ("dither_enabled", ct.c_uint8),
        ("video_unlimited", ct.c_uint8),
        ("uninstall_armed", ct.c_uint8),
        ("pb_bypass", ct.c_uint8),
        ("use_cjk", ct.c_uint8),
        ("panel_level", ct.c_uint8),
        ("generation", ct.c_uint16),
        ("list_scroll", ct.c_uint16),
        ("touch_drag_y", ct.c_int16),
        ("touch_drag", ct.c_uint8),
        ("touch_moved", ct.c_uint8),
    ]


def load_host(build_dir):
    lib_path = build_dir / "s1_ui.so"
    subprocess.run(
        ["cc", *C99_FLAGS, *FREESTANDING_FLAGS, "-O2", "-shared", "-fPIC",
         str(HERE / "s1_ui.c"), str(HERE / "host_fb_preview.c"), "-o", str(lib_path)],
        check=True,
    )
    lib = ct.CDLL(str(lib_path))
    state_ptr = ct.POINTER(State)
    lib.s1_ui_init.argtypes = [
        state_ptr, ct.POINTER(ct.c_char_p), ct.c_uint16, ActionCb, ct.c_void_p,
    ]
    lib.s1_ui_init.restype = None
    lib.s1_ui_handle_event.argtypes = [state_ptr, ct.c_int]
    lib.s1_ui_handle_event.restype = ct.c_int
    lib.s1_ui_handle_touch.argtypes = [state_ptr, *([ct.c_int] * 4)]
    lib.s1_ui_handle_touch.restype = ct.c_int
    lib.s1_ui_handle_touch_phase.argtypes = [state_ptr, ct.c_int, *([ct.c_int] * 4)]
    lib.s1_ui_handle_touch_phase.restype = ct.c_int
    lib.s1_ui_take_dirty.argtypes = [state_ptr]
    lib.s1_ui_take_dirty.restype = ct.c_uint32
    lib.s1_ui_host_render.argtypes = [
        state_ptr, ct.POINTER(ct.c_uint8), ct.c_uint32, ct.c_int, ct.c_int,
    ]
    lib.s1_ui_host_render.restype = ct.c_int
    lib.s1_ui_render.argtypes = [state_ptr, ct.POINTER(GfxOps), ct.c_void_p, ct.c_int, ct.c_int]
    lib.s1_ui_render.restype = None
    lib.s1_ui_draw_text.argtypes = [
        ct.POINTER(GfxOps), ct.c_void_p, ct.c_int, ct.c_int, ct.c_char_p, ct.c_int, ct.c_uint32,
    ]
    lib.s1_ui_draw_text.restype = None
    return lib


class Engine:
    def __init__(self, lib, names=(b"Clean", b"Amber Print", b"Cool Slate"), callback=True):
        self.lib = lib
        self.state = State()
        self.names = (ct.c_char_p * len(names))(*names) if names is not None else None
        self.calls = []
        self.callback = ActionCb(
            lambda ctx, action, layer, value: self.calls.append((ctx, action, layer, value))
        ) if callback else ActionCb()
        lib.s1_ui_init(
            ct.byref(self.state), self.names, 3 if names is None else len(names),
            self.callback, 0x51,
        )

    def dispatch(self, event):
        return self.lib.s1_ui_handle_event(ct.byref(self.state), event)

    def touch(self, x, y, size=(960, 640)):
        return self.lib.s1_ui_handle_touch(ct.byref(self.state), x, y, *size)

    def press(self, *events):
        for event in events:
            if self.dispatch(event) != 1:
                raise AssertionError(f"{event.name} was not consumed in mode {self.state.mode}")

    def take_dirty(self):
        return self.lib.s1_ui_take_dirty(ct.byref(self.state))

    def frame(self, size=(960, 640)):
        width, height = size
        pixels = (ct.c_uint8 * (4 * width * height))()
        if self.lib.s1_ui_host_render(ct.byref(self.state), pixels, len(pixels), width, height) != 1:
            raise RuntimeError(f"Could not render {width}x{height}")
        return bytes(pixels)


def record_render(ui, size=(960, 640), *, draw=True, measure=False):
    fills, labels, widths = [], [], []

    def measure_text(ctx, text, px_size):
        width = sum(px_size * 3 // 8 if char.isascii() else px_size
                    for char in text.decode("utf-8", errors="replace"))
        widths.append((ctx, text, px_size, width))
        return width

    ops = GfxOps(
        FillCb(lambda *args: fills.append(args)),
        BorderCb(),
        DrawTextCb(lambda *args: labels.append(args)) if draw else DrawTextCb(),
        MeasureTextCb(measure_text) if measure else MeasureTextCb(),
    )
    ui.lib.s1_ui_render(ct.byref(ui.state), ct.byref(ops), 0x51, *size)
    return fills, labels, widths


def rendered_labels(ui):
    return [label[3].decode("utf-8") for label in record_render(ui)[1]]


def pixel(frame, width, x, y):
    offset = (y * width + x) * 4
    return tuple(frame[offset:offset + 4])


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    return load_host(tmp_path_factory.mktemp("s1-ui-host"))


@pytest.fixture
def ui(lib):
    return Engine(lib)


def test_cortex_a7_bare_metal_budget(tmp_path):
    obj = tmp_path / "s1_ui.o"
    subprocess.run(
        ["arm-none-eabi-gcc", "-mcpu=cortex-a7", "-mthumb", "-mfloat-abi=soft",
         "-Os", *C99_FLAGS, *FREESTANDING_FLAGS, "-fstack-usage", "-fcallgraph-info=su",
         "-c", str(HERE / "s1_ui.c"), "-o", str(obj)],
        check=True,
    )
    report = subprocess.check_output(["arm-none-eabi-size", "-A", str(obj)], text=True)
    sizes = {
        name: int(size)
        for name, size in re.findall(r"^(\.\S+)\s+(\d+)\s+\d+$", report, re.M)
    }
    assert sizes[".text"] > 0 and sizes[".rodata"] >= 95 * 7
    code_bytes = sum(size for name, size in sizes.items() if name.startswith((".text", ".rodata")))
    assert code_bytes <= 8192, report
    assert all(size == 0 for name, size in sizes.items() if name.startswith((".data", ".bss")))
    assert not subprocess.check_output(["arm-none-eabi-nm", "-u", str(obj)], text=True).strip()

    preview = tmp_path / "host_fb_preview.o"
    subprocess.run(
        ["arm-none-eabi-gcc", "-mcpu=cortex-a7", "-mthumb", "-mfloat-abi=soft",
         "-Os", *C99_FLAGS, *FREESTANDING_FLAGS,
         "-c", str(HERE / "host_fb_preview.c"), "-o", str(preview)],
        check=True,
    )
    imports = subprocess.check_output(["arm-none-eabi-nm", "-u", str(preview)], text=True)
    assert imports.split() == ["U", "s1_ui_render"]

    frames = {}
    for line in obj.with_suffix(".su").read_text().splitlines():
        location, size, usage = line.split("\t")
        assert usage == "static", line
        frames[location.rsplit(":", 1)[1]] = int(size)
    assert frames

    # Sum compiler-reported frames down the longest direct call chain.
    # Indirect callbacks belong to the caller and have their own stack budget.
    graph = obj.with_suffix(".ci").read_text()
    edges = {name: set() for name in frames}
    for caller, callee in re.findall(r'edge: \{ sourcename: "([^"]+)" targetname: "([^"]+)"', graph):
        if callee != "__indirect_call":
            edges[caller.rsplit(":", 1)[-1]].add(callee.rsplit(":", 1)[-1])
    assert all(edges[name] for name in (
        "s1_ui_render", "s1_ui_handle_event", "s1_ui_handle_touch",
    ))

    def chain_bytes(name, ancestors=()):
        assert name not in ancestors, f"Recursive call chain {ancestors + (name,)}"
        return frames[name] + max(
            (chain_bytes(callee, ancestors + (name,)) for callee in edges[name]), default=0,
        )

    stack_bytes = max(chain_bytes(name) for name in frames)
    assert stack_bytes < 512
    print(f"Cortex-A7: .text+.rodata={code_bytes} B, .data=.bss=0 B, "
          f"largest frame={max(frames.values())} B, peak direct chain={stack_bytes} B")


def test_mode_cycle_consumption_and_shutter(ui):
    s = ui.state
    assert s.mode == Mode.HIDDEN
    for event in Event:
        if event != Event.RIGHT_LONG:
            assert ui.dispatch(event) == 0
            assert s.mode == Mode.HIDDEN
    ui.press(Event.RIGHT_LONG)
    assert s.mode == Mode.BAR
    ui.press(Event.RIGHT_LONG)
    assert s.mode == Mode.PANEL
    assert ui.dispatch(Event.SHUTTER_HALF) == 0
    assert s.mode == Mode.HIDDEN
    ui.press(Event.RIGHT_LONG)
    assert ui.dispatch(Event.SHUTTER_HALF) == 0
    assert s.mode == Mode.HIDDEN
    ui.press(Event.RIGHT_LONG, Event.RIGHT_LONG, Event.RIGHT_LONG)
    assert s.mode == Mode.HIDDEN
    ui.press(Event.RIGHT_LONG, Event.BACK)
    assert s.mode == Mode.HIDDEN
    ui.press(Event.RIGHT_LONG, Event.SET)
    assert (s.mode, s.panel_level) == (Mode.PANEL, 1)
    ui.press(Event.BACK, Event.BACK)
    assert s.mode == Mode.HIDDEN
    assert ui.take_dirty() == 0 and not ui.calls


def test_render_generation_tracks_changes(ui):
    s = ui.state
    assert ui.dispatch(Event.SHUTTER_HALF) == s.generation == 0
    ui.press(Event.RIGHT_LONG, Event.DOWN, Event.REAR_PREV)
    assert s.generation == 3

    ui.press(Event.REAR_NEXT)  # Strength returns to 100%.
    assert s.generation == 4 and s.layers[0].strength == 100
    ui.press(Event.REAR_NEXT)  # Already at 100% -> no change.
    assert s.generation == 4
    fills, _, _ = record_render(ui)
    _, x, y, width, _, _ = next(rect for rect in fills if rect[-1] == 0x2A3040B0)
    assert ui.touch(x + width - 1, y) == 1
    assert s.generation == 4 and s.layers[0].strength == 100
    assert ui.touch(x + width // 2, y) == 1
    assert s.generation == 5 and s.layers[0].strength == 50
    assert ui.calls[-1] == (0x51, Action.STRENGTH, 0, 50)
    assert ui.take_dirty() == (1 << 0) | (1 << 3)

    ui.press(Event.SET, Event.LEFT, Event.DOWN, Event.RIGHT)
    assert (s.mode, s.tab, s.panel_level, s.generation) == (Mode.PANEL, Tab.VIDEO, 1, 9)
    ui.press(Event.DOWN)  # The video list has only one row.
    assert s.generation == 9
    ui.press(Event.SET)
    assert s.generation == 10 and s.video_unlimited
    s.generation = 0xFFFF
    assert ui.dispatch(Event.SHUTTER_HALF) == 0
    assert s.generation == 0 and s.mode == Mode.HIDDEN


def test_bar_layer_selection_lut_and_strength(ui):
    s = ui.state
    ui.press(Event.RIGHT_LONG)
    assert s.focus == 1
    # LUT list: Up/Down and Control Wheel (WHEEL_NEXT/PREV) cycle LUT on L1
    ui.press(Event.DOWN, Event.WHEEL_NEXT, Event.UP, Event.WHEEL_PREV)
    assert s.focus == 1 and s.layers[0].lut_index == 0
    # Strength bar: Rear dial (REAR_PREV/NEXT) adjusts strength 5% on L1
    ui.press(Event.REAR_PREV, Event.DIAL_PREV, Event.REAR_NEXT, Event.DIAL_NEXT, Event.REAR_NEXT)
    assert s.focus == 2 and s.layers[0].strength == 100
    ui.press(Event.REAR_PREV)
    assert s.layers[0].strength == 95
    # Row 1 (LUT1/LUT2/LUT3): Left/Right and Front dial switch layer L1 -> L2 -> L3
    ui.press(Event.RIGHT, Event.FRONT_NEXT)
    assert s.focus == 0 and s.active_layer == 2
    ui.press(Event.FRONT_PREV, Event.LEFT)
    assert s.active_layer == 0
    ui.press(Event.FRONT_PREV)  # Wrap L1 -> L3
    assert s.active_layer == 2
    # Adjust L3 strength to 5% via Rear dial
    ui.press(Event.REAR_NEXT)
    assert s.layers[2].strength == 5
    assert ui.calls == [
        (0x51, Action.LUT, 0, 1),
        (0x51, Action.LUT, 0, 2),
        (0x51, Action.LUT, 0, 1),
        (0x51, Action.LUT, 0, 0),
        (0x51, Action.STRENGTH, 0, 95),
        (0x51, Action.STRENGTH, 0, 90),
        (0x51, Action.STRENGTH, 0, 95),
        (0x51, Action.STRENGTH, 0, 100),
        (0x51, Action.STRENGTH, 0, 95),
        (0x51, Action.STRENGTH, 2, 5),
    ]
    assert ui.take_dirty() == (1 << 0) | (1 << 3) | (1 << 5)
    assert ui.take_dirty() == 0


def test_panel_lut_all_rows_and_clamping(ui):
    s = ui.state
    assert s.pb_bypass == 1 and s.use_cjk == s.panel_level == 0
    ui.press(Event.RIGHT_LONG, Event.SET)
    assert (s.tab, s.focus) == (Tab.LUT, 0)
    ui.press(Event.UP)
    assert s.focus == 10
    ui.press(Event.DOWN)
    assert s.focus == 0
    # Row 0 (LUT1) & Row 1 (LUT1 STRENGTH)
    ui.press(Event.DOWN, Event.DIAL_PREV)
    assert (s.focus, s.active_layer, s.layers[0].strength) == (1, 0, 95)
    # Row 2 (LUT2) & Row 3 (LUT2 STRENGTH)
    ui.press(Event.DOWN, Event.DIAL_PREV)
    assert (s.focus, s.active_layer) == (2, 1)
    assert [layer.lut_index for layer in s.layers] == [0, 2, 0]
    ui.press(Event.SET, Event.RIGHT)
    assert s.layers[1].lut_index == 1
    ui.press(Event.DOWN, Event.SET, Event.RIGHT, Event.DIAL_PREV)
    assert s.layers[1].strength == 5
    ui.press(*([Event.DIAL_NEXT] * 21))
    assert [layer.strength for layer in s.layers] == [95, 100, 0]
    ui.press(*([Event.DIAL_PREV] * 21))
    assert s.layers[1].strength == 0
    # Row 4 (LUT3) & Row 5 (LUT3 STRENGTH) -> Page 2 Row 6 (JPEG BAKE), 7 (PB BYPASS), 8 (DITHER)
    ui.press(Event.DOWN, Event.DOWN, Event.DOWN)
    assert s.focus == 6
    ui.press(Event.SET, Event.DIAL_PREV)
    assert s.jpeg_enabled == 0 and s.focus == 6
    ui.press(Event.DIAL_NEXT, Event.RIGHT)
    assert not s.jpeg_enabled
    ui.press(Event.DOWN, Event.DIAL_NEXT, Event.DIAL_PREV, Event.SET)
    assert not s.pb_bypass
    ui.press(Event.RIGHT, Event.DOWN, Event.SET)
    assert s.pb_bypass and s.dither_enabled
    ui.press(Event.DIAL_PREV, Event.DIAL_NEXT, Event.RIGHT)
    assert not s.dither_enabled
    assert ui.calls[:4] == [
        (0x51, Action.STRENGTH, 0, 95),
        (0x51, Action.LUT, 1, 2),
        (0x51, Action.LUT, 1, 0),
        (0x51, Action.LUT, 1, 1),
    ]
    assert ui.calls[-12:] == [
        (0x51, Action.JPEG, NO_LAYER, 1), (0x51, Action.JPEG, NO_LAYER, 0),
        (0x51, Action.JPEG, NO_LAYER, 1), (0x51, Action.JPEG, NO_LAYER, 0),
        (0x51, Action.PB_BYPASS, NO_LAYER, 0), (0x51, Action.PB_BYPASS, NO_LAYER, 1),
        (0x51, Action.PB_BYPASS, NO_LAYER, 0), (0x51, Action.PB_BYPASS, NO_LAYER, 1),
        (0x51, Action.DITHER, NO_LAYER, 1), (0x51, Action.DITHER, NO_LAYER, 0),
        (0x51, Action.DITHER, NO_LAYER, 1), (0x51, Action.DITHER, NO_LAYER, 0),
    ]
    assert [value for _, action, layer, value in ui.calls
            if action == Action.STRENGTH and layer == 1] == (
        [5, 10, 5] + list(range(10, 101, 5)) + list(range(95, -1, -5))
    )
    assert ui.take_dirty() == sum(1 << bit for bit in (1, 3, 4, 6, 7, 10))


def test_bar_and_panel_3layer_bidirectional_sync(ui):
    """Adjusting LUT1=20% and LUT2=80% in right-key LUT bar syncs 1-to-1 to Big Panel and back."""
    s = ui.state
    # 1. Press RIGHT -> open LUT bar; set LUT1 to index 1 @ 20%, LUT2 to index 2 @ 80%
    ui.press(Event.RIGHT_LONG)
    ui.press(Event.DOWN)  # LUT1 = Amber Print (index 1)
    ui.press(*([Event.REAR_PREV] * 16))  # 100% -> 20%
    ui.press(Event.RIGHT)  # switch to LUT2
    ui.press(Event.DOWN, Event.DOWN)  # LUT2 = Cool Slate (index 2)
    ui.press(*([Event.REAR_NEXT] * 16))  # 0% -> 80%
    assert (s.layers[0].lut_index, s.layers[0].strength) == (1, 20)
    assert (s.layers[1].lut_index, s.layers[1].strength) == (2, 80)
    assert (s.layers[2].lut_index, s.layers[2].strength) == (0, 0)

    # 2. Open Big Panel -> focus lands on active layer (LUT2), all 3 layers & strengths visible together!
    ui.press(Event.SET)
    assert (s.mode, s.tab, s.focus) == (Mode.PANEL, Tab.LUT, 2)
    labels = rendered_labels(ui)
    assert labels == [
        "Lumix S1 Mod", "1/2", "LUT", "VIDEO", "SYS",
        "LUT1", "2/3 Amber Print >",
        "LUT1 STRENGTH", "20% >",
        "LUT2", "3/3 Cool Slate >",
        "LUT2 STRENGTH", "80% >",
        "LUT3", "1/3 Clean >",
        "LUT3 STRENGTH", "0% >",
    ]

    # 3. Adjust LUT1 strength to 35% and LUT3 strength to 50% in Big Panel -> syncs back to LUT bar!
    ui.press(Event.UP, Event.DIAL_NEXT, Event.DIAL_NEXT, Event.DIAL_NEXT)  # focus=1 (LUT1 STRENGTH) -> 35%
    assert (s.active_layer, s.layers[0].strength) == (0, 35)
    ui.press(*([Event.DOWN] * 4), *([Event.DIAL_NEXT] * 10))  # focus=5 (LUT3 STRENGTH) -> 50%
    assert (s.active_layer, s.layers[2].strength) == (2, 50)
    assert [layer.strength for layer in s.layers] == [35, 80, 50]

    # 4. Return to LUT bar -> active layer is LUT3 @ 50%, switching back to LUT1/LUT2 shows 35%/80%!
    ui.press(Event.RIGHT_LONG, Event.RIGHT_LONG)  # PANEL -> HIDDEN -> BAR
    assert (s.mode, s.active_layer) == (Mode.BAR, 2)
    assert "50%" in rendered_labels(ui)
    ui.press(Event.RIGHT)  # LUT3 -> LUT1
    assert s.active_layer == 0 and "35%" in rendered_labels(ui)
    ui.press(Event.RIGHT)  # LUT1 -> LUT2
    assert s.active_layer == 1 and "80%" in rendered_labels(ui)


def test_panel_pagination_and_action_rows(ui):
    s = ui.state
    ui.press(Event.RIGHT_LONG, Event.SET)
    page_one = rendered_labels(ui)
    assert page_one == [
        "Lumix S1 Mod", "1/2", "LUT", "VIDEO", "SYS",
        "LUT1", "1/3 Clean >", "LUT1 STRENGTH", "100% >",
        "LUT2", "1/3 Clean >", "LUT2 STRENGTH", "0% >",
        "LUT3", "1/3 Clean >", "LUT3 STRENGTH", "0% >",
    ]
    ui.press(*([Event.DOWN] * 5))
    assert rendered_labels(ui) == page_one and s.focus == 5
    ui.press(Event.DOWN)
    page_two = rendered_labels(ui)
    assert page_two == [
        "Lumix S1 Mod", "2/2", "LUT", "VIDEO", "SYS",
        "JPEG BAKE", "OFF >", "PB BYPASS", "ON >", "DITHER", "OFF >",
        "RESCAN SD", "  >", "SAVE CONFIG", "  >",
    ]
    ui.press(*([Event.DOWN] * 3))
    assert s.focus == 9
    ui.press(Event.DIAL_NEXT)
    assert s.focus == 10
    ui.press(Event.DIAL_PREV)
    assert s.focus == 9
    assert not ui.calls and ui.take_dirty() == 0
    ui.press(Event.RIGHT, Event.DIAL_NEXT, Event.SET, Event.RIGHT)
    assert rendered_labels(ui) == page_two and s.focus == 10
    assert ui.calls == [
        (0x51, Action.RESCAN_SD, NO_LAYER, 1),
        (0x51, Action.SAVE_CFG, NO_LAYER, 1),
        (0x51, Action.SAVE_CFG, NO_LAYER, 1),
    ]
    assert ui.take_dirty() == (1 << 11) | (1 << 12)
    ui.press(Event.DOWN)
    assert rendered_labels(ui) == page_one and s.focus == 0
    ui.press(Event.UP)
    assert rendered_labels(ui) == page_two and s.focus == 10
    ui.press(*([Event.UP] * 5))
    assert rendered_labels(ui) == page_one and s.focus == 5
    ui.press(Event.DOWN, Event.LEFT, Event.DOWN, Event.RIGHT)
    assert "1/1" in rendered_labels(ui) and (s.tab, s.focus) == (Tab.VIDEO, 0)
    ui.press(Event.BACK, Event.UP)
    assert rendered_labels(ui) == page_one and (s.tab, s.focus) == (Tab.LUT, 0)


def test_panel_rail_navigation_wraps_and_remembers_selected_item(ui):
    s = ui.state
    ui.press(Event.RIGHT_LONG, Event.SET, Event.UP, Event.LEFT)
    assert (s.mode, s.panel_level, s.tab, s.focus) == (Mode.PANEL, 0, Tab.LUT, 10)
    ui.press(Event.RIGHT)
    assert (s.panel_level, s.focus) == (1, 10)
    ui.press(Event.BACK, Event.DIAL_PREV)
    assert (s.panel_level, s.tab, s.focus) == (0, Tab.SYS, 0)
    ui.press(Event.DOWN)
    assert (s.tab, s.focus) == (Tab.LUT, 0)
    ui.press(Event.UP)
    assert (s.tab, s.focus) == (Tab.SYS, 0)
    ui.press(Event.DIAL_NEXT)
    assert (s.tab, s.focus) == (Tab.LUT, 0)
    ui.press(Event.SET)
    assert (s.panel_level, s.focus, s.jpeg_enabled) == (1, 0, 0)
    ui.press(Event.LEFT, Event.LEFT)
    assert (s.mode, s.panel_level) == (Mode.HIDDEN, 0)
    assert not ui.calls and ui.take_dirty() == 0


def test_full_64_lut_catalog_scrolls_in_both_modes(lib):
    ui = Engine(lib, tuple(f"Look {i:02}".encode() for i in range(1, 65)))
    s = ui.state
    ui.press(Event.RIGHT_LONG)
    assert "01 Look 01" in rendered_labels(ui)
    ui.press(Event.UP)
    assert s.layers[0].lut_index == 63 and s.list_scroll == 58 and "64 Look 64" in rendered_labels(ui)
    ui.press(Event.DOWN)
    assert s.layers[0].lut_index == 0 and s.list_scroll == 0
    ui.press(Event.SET, Event.DOWN, Event.DOWN)  # focus = 2 (LUT2)
    assert s.focus == 2 and "1/64 Look 01 >" in rendered_labels(ui)
    for i in range(1, 65):
        ui.press(Event.DIAL_NEXT)
        assert s.layers[1].lut_index == i % 64
    ui.press(Event.DIAL_PREV)
    assert s.active_layer == 1 and s.layers[1].lut_index == 63 and "64/64 Look 64 >" in rendered_labels(ui)
    assert s.layers[0].lut_index == s.layers[2].lut_index == 0
    assert ui.calls[-1] == (0x51, Action.LUT, 1, 63)
    assert ui.take_dirty() == 3


def test_video_and_system_switch(ui):
    s = ui.state
    ui.press(Event.RIGHT_LONG, Event.SET, Event.LEFT, Event.DOWN, Event.RIGHT)
    assert (s.tab, s.focus) == (Tab.VIDEO, 0)
    limited = ui.frame()
    ui.press(Event.UP, Event.DOWN, Event.DIAL_NEXT)
    assert (s.focus, s.video_unlimited) == (0, 1)
    assert ui.frame() != limited
    ui.press(Event.DIAL_PREV, Event.SET)
    assert s.video_unlimited == 1
    ui.press(Event.LEFT, Event.DOWN, Event.SET)
    assert (s.tab, s.focus) == (Tab.SYS, 0)
    sys_frame = ui.frame()
    s.baked_jpegs = 2**32 - 1
    assert ui.frame() != sys_frame
    ui.press(Event.RIGHT)
    assert (s.tab, s.focus) == (Tab.SYS, 0)
    assert "4294967295 >" in rendered_labels(ui)
    ui.press(Event.SET, Event.DIAL_NEXT, Event.DIAL_PREV)
    assert (s.mode, s.tab, s.focus) == (Mode.PANEL, Tab.SYS, 0)
    assert s.baked_jpegs == 2**32 - 1
    assert ui.calls == [(0x51, Action.VIDEO, NO_LAYER, value) for value in (1, 0, 1)]
    assert ui.take_dirty() == 1 << 8


@pytest.mark.parametrize("cancel", [
    Event.UP, Event.DOWN, Event.LEFT, Event.DIAL_PREV,
    Event.DIAL_NEXT, Event.BACK, Event.RIGHT_LONG, Event.SHUTTER_HALF,
])
def test_uninstall_cancel_and_double_set(ui, cancel):
    s = ui.state
    ui.press(Event.RIGHT_LONG, Event.RIGHT_LONG, Event.LEFT, Event.UP, Event.SET, Event.DOWN)
    assert (s.tab, s.focus) == (Tab.SYS, 1)
    unarmed = ui.frame()
    ui.press(Event.SET)
    assert s.uninstall_armed and s.mode == Mode.PANEL
    assert not ui.calls and ui.take_dirty() == 0
    assert ui.frame() != unarmed
    assert ui.dispatch(cancel) == (0 if cancel == Event.SHUTTER_HALF else 1)
    assert not s.uninstall_armed and not ui.calls
    if s.mode == Mode.HIDDEN:
        ui.press(Event.RIGHT_LONG, Event.RIGHT_LONG)
    if not s.panel_level:
        ui.press(Event.RIGHT)
    if s.focus == 0:
        ui.press(Event.DOWN)
    ui.press(Event.SET)
    assert s.uninstall_armed and not ui.calls
    ui.press(Event.SET)
    assert not s.uninstall_armed and s.mode == Mode.HIDDEN
    assert ui.calls == [(0x51, Action.UNINSTALL, NO_LAYER, 1)]
    assert ui.take_dirty() == 1 << 9
    assert ui.dispatch(Event.SET) == 0


@pytest.mark.parametrize("names", [None, (), (b"One LUT",)])
def test_small_catalog_and_optional_callback(lib, names):
    ui = Engine(lib, names, callback=False)
    other = Engine(lib)
    ui.press(Event.RIGHT_LONG, Event.WHEEL_PREV, Event.WHEEL_NEXT, Event.REAR_PREV)
    assert ui.state.layers[0].lut_index == 0
    assert ui.state.layers[0].strength == 95
    assert ui.take_dirty() == 1 << 3
    assert any(ui.frame()[3::4])
    assert other.state.mode == Mode.HIDDEN and other.state.layers[0].strength == 100


def test_touch_rejects_missing_state_hidden_invalid_canvas_and_coordinates(ui):
    assert ui.lib.s1_ui_handle_touch(None, 100, 100, 960, 640) == 0
    assert ui.touch(100, 100) == 0
    ui.press(Event.RIGHT_LONG)
    before = bytes(ui.state)
    for size in ((0, 640), (479, 640), (960, -1), (960, 359), (32768, 640), (960, 32768)):
        assert ui.touch(100, 100, size) == 0
    for x, y in ((-1, 480), (960, 480), (100, -1), (100, 640)):
        assert ui.touch(x, y) == 0
    assert bytes(ui.state) == before
    assert not ui.calls


@pytest.mark.parametrize("size", [(480, 360), (960, 640), (1024, 682), (1664, 1200)])
def test_touch_bar_pills_lut_strength_and_dismiss(ui, size):
    w, h = size
    s = ui.state
    ui.press(Event.RIGHT_LONG)
    fills, labels, _ = record_render(ui, size, measure=True)
    # Row 1 pills are the top three LUT1/LUT2/LUT3 labels inside the left card
    top_pills = {label[3]: label for label in labels if label[2] < h // 2}
    assert b"[MENU]" not in {l[3] for l in labels}
    assert b"[\xe8\x8f\x9c\xe5\x8d\x95]" not in {l[3] for l in labels}
    for layer in (2, 0, 1):
        _, x, y, _, px, _ = top_pills[f"LUT{layer + 1}".encode()]
        assert ui.touch(x, y + px // 2, size) == 1
        assert (s.mode, s.focus, s.active_layer) == (Mode.BAR, 0, layer)
    # Tap row 2 ("03 Cool Slate") then row 0 ("01 Clean") in the left LUT list
    row2 = next(label for label in labels if label[3] == b"03 Cool Slate")
    row0 = next(label for label in labels if label[3] == b"01 Clean")
    assert ui.touch(row2[1], row2[2] + row2[4] // 2, size) == 1
    assert (s.focus, s.layers[1].lut_index) == (1, 2)
    assert ui.touch(row0[1], row0[2] + row0[4] // 2, size) == 1
    assert s.layers[1].lut_index == 0
    # Continuous 1% touch drag on the bottom percentage slider track
    _, x, y, width, height, _ = next(rect for rect in fills if rect[-1] == 0x2A3040B0)
    span = width - 1
    assert ui.lib.s1_ui_handle_touch_phase(ct.byref(s), TouchPhase.DOWN, x, y + height // 2, w, h) == 1
    assert s.focus == 2 and s.layers[1].strength == 0
    # Drag to exact 1% increments (e.g. 37%, 63%, 100%)
    for pct in (37, 63, 100):
        px_x = x + (pct * span + 50) // 100
        assert ui.lib.s1_ui_handle_touch_phase(ct.byref(s), TouchPhase.MOVE, px_x, y - 20, w, h) == 1
        assert s.layers[1].strength == pct
    assert ui.lib.s1_ui_handle_touch_phase(ct.byref(s), TouchPhase.UP, x + span, y, w, h) == 1
    assert s.layers[0].strength == 100 and s.layers[2].strength == 0
    assert ui.calls == [
        (0x51, Action.LUT, 1, 2), (0x51, Action.LUT, 1, 0),
        *[(0x51, Action.STRENGTH, 1, value) for value in (37, 63, 100)],
    ]
    assert ui.take_dirty() == (1 << 1) | (1 << 4)
    # Tapping the open live-view area on the right dismisses overlay
    assert ui.touch(w - 10, h // 3, size) == 1
    assert s.mode == Mode.HIDDEN


def test_bar_touch_drag_scrolls_long_lut_list(lib):
    names = tuple(f"Look {i:02}".encode() for i in range(1, 13))
    ui = Engine(lib, names)
    s = ui.state
    w, h = 1024, 682
    ui.press(Event.RIGHT_LONG)
    fills, labels, _ = record_render(ui, (w, h), measure=True)
    row0 = next(label for label in labels if label[3] == b"01 Look 01")
    row4 = next(label for label in labels if label[3] == b"05 Look 05")
    assert s.list_scroll == 0 and s.layers[0].lut_index == 0
    # Finger drag up inside the LUT list scrolls the list without selecting a LUT on UP
    x = row4[1] + 20
    y_start = row4[2] + row4[4] // 2
    y_end = row0[2] + row0[4] // 2
    assert ui.lib.s1_ui_handle_touch_phase(ct.byref(s), TouchPhase.DOWN, x, y_start, w, h) == 1
    assert ui.lib.s1_ui_handle_touch_phase(ct.byref(s), TouchPhase.MOVE, x, y_end, w, h) == 1
    assert s.list_scroll > 0
    scroll_after = s.list_scroll
    assert ui.lib.s1_ui_handle_touch_phase(ct.byref(s), TouchPhase.UP, x, y_end, w, h) == 1
    assert s.layers[0].lut_index == 0 and not ui.calls
    # Tapping the top visible row now selects item at index == scroll_after
    assert ui.lib.s1_ui_handle_touch_phase(ct.byref(s), TouchPhase.DOWN, x, y_end, w, h) == 1
    assert ui.lib.s1_ui_handle_touch_phase(ct.byref(s), TouchPhase.UP, x, y_end, w, h) == 1
    assert s.layers[0].lut_index == scroll_after
    assert ui.calls == [(0x51, Action.LUT, 0, scroll_after)]


@pytest.mark.parametrize("size", [(480, 360), (960, 640)])
def test_touch_panel_tabs_value_zones_actions_and_pages(ui, size):
    w, h = size
    s = ui.state
    rail = w * 22 // 100
    row_h = (h - 56) // 6
    header_x = w - 36
    list_w = w - 8 - rail

    def tap_row(row, x):
        return ui.touch(x, 56 + row * row_h + row_h // 2, size)

    ui.press(Event.RIGHT_LONG, Event.SET, Event.LEFT)
    assert tap_row(Tab.VIDEO, rail - 1) == 1
    assert (s.tab, s.focus, s.panel_level) == (Tab.VIDEO, 0, 1)
    assert tap_row(0, rail) == 1 and s.video_unlimited
    assert tap_row(1, rail) == 0
    assert ui.touch(header_x, 28, size) == 0
    assert tap_row(Tab.LUT, rail - 1) == 1
    assert (s.tab, s.focus, s.panel_level) == (Tab.LUT, 0, 1)
    assert tap_row(3, rail - 1) == 0

    # Row 2 = LUT2, Row 3 = LUT2 STRENGTH
    assert tap_row(2, rail + (60 * list_w + 99) // 100 - 1) == 1
    assert s.focus == 2 and s.active_layer == 1 and s.layers[1].lut_index == 0
    assert tap_row(2, rail + list_w * 35 // 100 - 1) == 1
    assert s.layers[1].lut_index == 2
    assert tap_row(2, rail + (35 * list_w + 99) // 100) == 1
    assert s.layers[1].lut_index == 0
    assert tap_row(3, rail + (60 * list_w + 99) // 100) == 1
    assert s.focus == 3 and s.layers[1].strength == 5
    assert tap_row(3, rail) == 1 and s.layers[1].strength == 0
    # Switch to Page 2: row 0=JPEG, 1=PB BYPASS, 2=DITHER, 3=RESCAN, 4=SAVE
    assert ui.touch(header_x, 28, size) == 1
    assert s.focus == 6 and "2/2" in rendered_labels(ui)
    assert tap_row(5, rail) == tap_row(4, w - 1) == 0
    assert tap_row(2, rail + list_w // 2) == 1 and s.dither_enabled and s.focus == 8
    assert tap_row(4, rail) == 1 and s.focus == 10
    assert tap_row(3, rail) == 1 and s.focus == 9
    assert ui.touch(header_x, 28, size) == 1
    assert s.focus == 0 and "1/2" in rendered_labels(ui)
    ui.press(Event.DOWN, Event.DOWN)
    assert tap_row(Tab.LUT, rail - 1) == 1 and s.focus == 0
    assert ui.touch(48, 28, size) == 1 and s.mode == Mode.HIDDEN
    assert ui.calls == [
        (0x51, Action.VIDEO, NO_LAYER, 1),
        (0x51, Action.LUT, 1, 2), (0x51, Action.LUT, 1, 0),
        (0x51, Action.STRENGTH, 1, 5), (0x51, Action.STRENGTH, 1, 0),
        (0x51, Action.DITHER, NO_LAYER, 1),
        (0x51, Action.SAVE_CFG, NO_LAYER, 1), (0x51, Action.RESCAN_SD, NO_LAYER, 1),
    ]
    assert ui.take_dirty() == sum(1 << bit for bit in (1, 4, 7, 8, 11, 12))


def test_touch_uninstall_requires_two_taps_and_tab_tap_cancels(ui):
    s = ui.state
    ui.press(Event.RIGHT_LONG, Event.SET)
    assert ui.touch(100, 300) == 1 and s.tab == Tab.SYS
    assert ui.touch(500, 200) == 1
    assert s.uninstall_armed and not ui.calls and ui.take_dirty() == 0
    assert ui.touch(100, 300) == 1
    assert (s.focus, s.uninstall_armed) == (0, 0)
    assert ui.touch(500, 200) == 1 and s.uninstall_armed
    assert ui.touch(500, 200) == 1 and s.mode == Mode.HIDDEN
    assert ui.calls == [(0x51, Action.UNINSTALL, NO_LAYER, 1)]
    assert ui.take_dirty() == 1 << 9


def assert_render_budget(ui, size, text_calls, color_switches):
    fills, labels, _ = record_render(ui, size, measure=True)
    colors = [rect[-1] for rect in fills]
    switches = sum(left != right for left, right in zip(colors, colors[1:]))
    assert len(labels) == text_calls
    assert switches == len(set(colors)) - 1 <= color_switches


@pytest.mark.parametrize("size", [(480, 360), (1024, 682)])
@pytest.mark.parametrize("cjk", [0, 1])
def test_panel_draw_call_and_color_switch_budget(ui, size, cjk):
    ui.state.use_cjk = cjk
    ui.press(Event.RIGHT_LONG, Event.SET)
    for focus in range(11):
        assert ui.state.focus == focus
        text_calls = 17 if focus < 6 else 15
        assert_render_budget(ui, size, text_calls, 4)
        ui.press(Event.LEFT)
        assert_render_budget(ui, size, text_calls, 4)
        ui.press(Event.RIGHT, Event.DOWN)
    ui.press(Event.LEFT, Event.DOWN, Event.RIGHT)
    assert_render_budget(ui, size, 7, 3)
    ui.press(Event.LEFT)
    assert_render_budget(ui, size, 7, 3)
    ui.press(Event.DOWN, Event.RIGHT, Event.DOWN)
    assert_render_budget(ui, size, 9, 4)
    ui.press(Event.SET)
    assert_render_budget(ui, size, 9, 4)


@pytest.mark.parametrize("size", [(480, 360), (1024, 682)])
@pytest.mark.parametrize("cjk", [0, 1])
def test_bar_draw_call_and_color_switch_budget(ui, size, cjk):
    ui.state.use_cjk = cjk
    ui.state.layers[1].strength = 35
    ui.press(Event.RIGHT_LONG)
    for layer in range(3):
        assert ui.state.active_layer == layer
        assert_render_budget(ui, size, 8, 8)
        ui.press(Event.FRONT_NEXT)


@pytest.mark.parametrize("size", [(960, 640), (1024, 682), (1664, 1200), (480, 360)])
def test_rgba_overlay_bounds_and_panel_colors(ui, size):
    w, h = size
    assert not any(ui.frame(size))
    ui.press(Event.RIGHT_LONG)
    bar = ui.frame(size)
    # Right side of live view stays completely transparent (alpha == 0)
    assert pixel(bar, w, w - 4, h // 3) == (0, 0, 0, 0)
    assert pixel(bar, w, w * 3 // 4, h // 3) == (0, 0, 0, 0)
    # Left card and bottom bar both draw translucent overlays
    assert pixel(bar, w, w * 3 // 100 + 20, h // 4)[3] > 0
    assert pixel(bar, w, w // 2, h - h * 4 // 100 - 10)[3] > 0
    ui.press(Event.DOWN)
    assert ui.frame(size) != bar
    ui.press(Event.RIGHT_LONG)
    panel = ui.frame(size)
    rail, row_h = w * 22 // 100, (h - 56) // 6
    amber = (240, 173, 20, 255)
    black = (0, 0, 0, 255)
    assert panel[3::4] == b"\xff" * (w * h)
    assert pixel(panel, w, 0, 0) == pixel(panel, w, w - 1, h - 1) == black
    assert pixel(panel, w, 0, 55) == (42, 46, 54, 255)
    assert pixel(panel, w, 0, 56) == amber
    assert pixel(panel, w, 4, 56) == (38, 42, 52, 255)
    assert pixel(panel, w, rail, 56) == amber
    assert pixel(panel, w, rail, 56 + row_h) == black
    assert pixel(panel, w, rail, 56 + 2 * row_h - 1) == (30, 34, 40, 255)
    assert pixel(panel, w, w - 4, 60) == amber
    ui.press(Event.LEFT)
    rail_focused = ui.frame(size)
    assert pixel(rail_focused, w, 4, 56) == amber
    assert pixel(rail_focused, w, rail, 56) == (30, 34, 44, 255)
    _, labels, _ = record_render(ui, size)
    colors = {text: color for _, _, _, text, _, color in reversed(labels)}
    assert colors[b"LUT"] == 0x111111FF
    assert colors[b"LUT1"] == colors[b"2/3 Amber Print >"] == 0xFFFFFFFF
    ui.press(Event.SET)
    ui.press(Event.UP)
    page_two = ui.frame(size)
    assert pixel(page_two, w, rail, 56) == black
    assert pixel(page_two, w, rail, 56 + 4 * row_h) == amber
    assert pixel(page_two, w, rail, 56 + 5 * row_h) == black
    assert pixel(page_two, w, w - 4, 60) == (42, 46, 54, 255)
    assert pixel(page_two, w, w - 4, 56 + 6 * row_h - 5) == amber
    for _ in range(2):
        ui.press(Event.LEFT, Event.DOWN, Event.RIGHT)
        single_page = ui.frame(size)
        assert single_page[3::4] == b"\xff" * (w * h)
        assert pixel(single_page, w, w - 4, 56) == amber
        assert pixel(single_page, w, w - 4, h - 5) == black


@pytest.mark.parametrize("size", [(960, 640), (1024, 682), (480, 360)])
def test_bar_styles_and_value_alignment(ui, size):
    w, h = size
    ui.press(Event.RIGHT_LONG, Event.RIGHT)
    fills, labels, widths = record_render(ui, size, measure=True)
    texts = [label[3] for label in labels]
    assert set(texts) == {
        b"LUT1", b"LUT2", b"LUT3",
        b"01 Clean", b"02 Amber Print", b"03 Cool Slate", b"0%",
    }
    card_bg, bar_bg = fills[0], fills[1]
    assert card_bg[-1] == bar_bg[-1] == 0x0A0C10B0
    assert card_bg[1] + card_bg[3] <= w * 55 // 100
    assert bar_bg[2] > card_bg[2] + card_bg[4]
    top_pills = {label[3]: label for label in labels if label[2] < h // 2}
    assert top_pills[b"LUT2"][-1] == 0x111111FF
    assert top_pills[b"LUT1"][-1] == top_pills[b"LUT3"][-1] == 0xFFFFFFFF
    track = next(fill for fill in fills if fill[-1] == 0x2A3040B0)
    thumb = next(fill for fill in fills if fill[-1] == 0xFFFFFFFF)
    assert thumb[1] == track[1] and thumb[4] > track[4]
    ui.press(*([Event.REAR_NEXT] * 20))
    full_fills, full_labels, _ = record_render(ui, size)
    assert b"100%" in {label[3] for label in full_labels}
    assert (*track[:-1], 0xF0AD14E8) in full_fills
    thumb = next(fill for fill in full_fills if fill[-1] == 0xFFFFFFFF)
    assert thumb[1] + thumb[3] == track[1] + track[3]


def test_host_composites_translucent_controls_without_overlapping_pill_strips(ui):
    ui.press(Event.RIGHT_LONG, Event.RIGHT)
    w, h = 960, 640
    fills, labels, _ = record_render(ui, (w, h))
    frame = ui.frame((w, h))
    _, x, y, width, _, _ = next(rect for rect in fills if rect[-1] == 0x2A3040B0)
    assert pixel(frame, w, x + width // 2, y)[3] > 176
    top_pills = {label[3]: label for label in labels if label[2] < h // 2}
    for name, color in ((b"LUT1", 0x1A1E28A8), (b"LUT2", 0xF0AD14E8)):
        _, text_x, text_y, _, _, _ = top_pills[name]
        strips = [
            rect for rect in fills
            if rect[-1] == color
            and rect[1] <= text_x < rect[1] + rect[3]
            and rect[2] < h // 2
            and rect[3] < w // 4
        ]
        assert len(strips) >= 3
        top_y = min(r[2] for r in strips)
        alphas = {pixel(frame, w, text_x, top_y + offset)[3] for offset in (0, 4, 12)}
        assert len(alphas) == 1


@pytest.mark.parametrize("draw, measure", [(True, True), (True, False), (False, True)])
def test_optional_text_callbacks_and_alignment(ui, draw, measure):
    ui.press(Event.RIGHT_LONG, Event.SET)
    w, h = 480, 360
    fills, labels, widths = record_render(ui, (w, h), draw=draw, measure=measure)
    assert fills[0] == (0x51, 0, 0, w, h, 0x000000FF)
    assert bool(widths) == measure and bool(labels) == draw
    if not draw:
        assert len(fills) > 100
        return
    assert all(ctx == 0x51 and px in (16, 32) for ctx, _, _, _, px, _ in labels)
    by_text = {text: (x, y, px, color) for _, x, y, text, px, color in labels}
    advance = 6 if measure else 8
    w_right = w - 8 - 16
    assert by_text[b"1/2"][0] + 3 * advance == w - 16
    for name, value in zip(labels[5::2], labels[6::2]):
        assert name[2] == value[2] and value[3].endswith(b" >")
        assert name[1] + len(name[3]) * advance + 12 <= value[1]
        assert value[1] + len(value[3]) * advance == w_right
    assert by_text[b"LUT1"][-1] == 0x111111FF
    assert labels[6][-1] == 0x111111FF  # LUT1 value is focused.
    assert by_text[b"LUT2"][-1] == 0xE8ECF0FF
    assert by_text[b"100% >"][-1] == 0xC8D0D8FF
    assert by_text[b"LUT"][-1] == 0xFFFFFFFF
    assert by_text[b"VIDEO"][-1] == 0x8A909AFF
    ui.state.use_cjk = 1
    ui.press(Event.UP)  # Page 2 has JPEG BAKE = 关闭 >
    _, labels, _ = record_render(ui, (w, h), measure=measure)
    closed = next(label for label in labels if label[3].decode() == "关闭 >")
    assert closed[1] + 32 + 2 * advance == w_right


@pytest.mark.parametrize("measure", [False, True])
def test_cjk_labels_and_utf8_lut_name_clipping(lib, measure):
    name = "暖色🎞" * 60
    ui = Engine(lib, (name.encode(),))
    ui.state.use_cjk = 1
    ui.press(Event.RIGHT_LONG)
    labels = rendered_labels(ui)
    assert {"LUT1", "LUT2", "LUT3", "100%"} <= set(labels)
    assert not {"[MENU]", "[菜单]"} & set(labels)
    _, bar_labels, _ = record_render(ui, (480, 360), measure=measure)
    bar_val = next(label for label in bar_labels if label[3].startswith(b"01 "))
    bar_text = bar_val[3].decode("utf-8")
    assert bar_text[3:] and name.startswith(bar_text[3:]) and bar_text[3:] != name
    ui.press(Event.SET)
    assert ui.state.mode == Mode.PANEL
    _, panel_labels, _ = record_render(ui, (480, 360), measure=measure)
    value = next(label for label in panel_labels if label[3].startswith(b"1/1 "))
    text = value[3].decode("utf-8")
    assert text.endswith(" >")
    prefix = text[4:-2]
    assert prefix and name.startswith(prefix) and prefix != name
    advance = 6 if measure else 8
    text_width = sum(advance if char.isascii() else 16 for char in text)
    name_label = next(label for label in panel_labels if label[3].decode() == "LUT1 滤镜")
    room = 480 - 8 - 16 - (name_label[1] + 32 + 5 * advance + 12)
    assert text_width <= room < text_width + 16
    assert value[1] + text_width == 480 - 8 - 16
    assert {"LUT1 滤镜", "LUT1 强度", "LUT2 滤镜", "LUT2 强度", "LUT3 滤镜", "LUT3 强度",
            "100% >", "0% >", "视频", "系统"} <= set(rendered_labels(ui))
    ui.press(Event.UP)
    assert {"启用直出LUT", "回放自动旁路", "抖动降噪", "开启 >", "关闭 >",
            "扫描SD卡LUT", "保存配置"} <= set(rendered_labels(ui))
    ui.press(Event.LEFT, Event.DOWN, Event.RIGHT)
    assert {"录制不限时", "关闭 >"} <= set(rendered_labels(ui))
    ui.press(Event.LEFT, Event.DOWN, Event.RIGHT, Event.DOWN, Event.SET)
    assert {"已烧录张数", "安全卸载", "再次按SET确认 >"} <= set(rendered_labels(ui))
    ui.state.use_cjk = 0
    assert "CONFIRM? >" in rendered_labels(ui)
    assert "再次按SET确认 >" not in rendered_labels(ui)


def test_hidden_emits_no_draws_and_font_covers_ascii(ui):
    rects = []
    fill = FillCb(lambda ctx, *args: rects.append((ctx, *args)))
    border = BorderCb(lambda ctx, *args: rects.append((ctx, *args)))
    ops = GfxOps(fill, border)
    ui.lib.s1_ui_render(ct.byref(ui.state), ct.byref(ops), 0x51, 960, 640)
    assert not rects
    for c in range(0x20, 0x7F):
        start_x, start_y = 3, 6
        color = 0xE1B426A0
        ui.lib.s1_ui_draw_text(ct.byref(ops), 0x51, start_x, start_y, bytes([c]), 1, color)
        original = rects[:]
        rects.clear()
        ui.lib.s1_ui_draw_text(ct.byref(ops), 0x51, start_x, start_y, bytes([c]), 2, color)
        assert bool(original) == (c != 0x20)
        assert rects == [
            (0x51, 2 * x - start_x, 2 * y - start_y, 2 * w, 2 * h, color)
            for ctx, x, y, w, h, rgba in original
        ]
        assert all(
            ctx == 0x51 and rgba == color and start_x <= x < x + w <= start_x + 8
            and start_y <= y < y + h <= start_y + 16
            for ctx, x, y, w, h, rgba in original
        )
        rects.clear()
    ui.lib.s1_ui_draw_text(ct.byref(ops), None, 0, 0, b"-", 1, 0xFFFFFFFF)
    assert rects == [(None, 1, 7, 5, 2, 0xFFFFFFFF)]
    rects.clear()
    ui.lib.s1_ui_draw_text(ct.byref(ops), None, 0, 0, b"?", 1, 0xFFFFFFFF)
    replacement = rects[:]
    rects.clear()
    ui.lib.s1_ui_draw_text(ct.byref(ops), None, 0, 0, b"\x1f\x7f\xff", 1, 0xFFFFFFFF)
    assert rects == [
        (None, x + 8 * i, y, w, h, color) for i in range(3)
        for ctx, x, y, w, h, color in replacement
    ]
    rects.clear()
    ui.lib.s1_ui_draw_text(ct.byref(ops), None, 0, 0, "光🎞".encode(), 1, 0xFFFFFFFF)
    assert rects == replacement + [
        (None, x + 8, y, w, h, color) for ctx, x, y, w, h, color in replacement
    ]


@pytest.mark.parametrize("width, height", [(960, 640), (481, 361)])
def test_host_rejects_short_buffer_and_clears_reused_frame(ui, width, height):
    pixel_count = width * height * 4
    storage = (ct.c_uint8 * (pixel_count + 2))()
    pixels = (ct.c_uint8 * (pixel_count + 1)).from_buffer(storage, 1)
    ct.memset(storage, 0xA5, len(storage))
    state = ct.byref(ui.state)
    render = ui.lib.s1_ui_host_render
    assert render(state, pixels, pixel_count - 1, width, height) == 0
    assert render(state, pixels, pixel_count, -width, height) == 0
    assert bytes(pixels) == b"\xA5" * len(pixels)
    ui.press(Event.RIGHT_LONG)
    assert render(state, pixels, len(pixels), width, height) == 1
    assert pixels[pixel_count - 1] == 0x00  # Bottom-right corner stays transparent live view
    assert any(pixels[3:pixel_count:4])
    bar = bytes(pixels)
    assert render(state, pixels, len(pixels), width, height) == 1
    assert bytes(pixels) == bar
    ui.press(Event.SET)
    ct.memset(pixels, 0xA5, len(pixels))
    assert render(state, pixels, len(pixels), width, height) == 1
    assert bytes(pixels[:pixel_count]) == ui.frame((width, height))
    assert bytes(pixels[3:pixel_count:4]) == b"\xff" * (width * height)
    assert pixels[pixel_count] == 0xA5
    assert ui.dispatch(Event.SHUTTER_HALF) == 0
    assert render(state, pixels, len(pixels), width, height) == 1
    assert bytes(pixels) == bytes(pixel_count) + b"\xA5"
    assert storage[0] == 0xA5


def save_rgba_png(path, size, rgba):
    width, height = size

    def chunk(kind, payload):
        data = kind + payload
        return struct.pack(">I", len(payload)) + data + struct.pack(">I", zlib.crc32(data))

    stride = width * 4
    scanlines = b"".join(b"\0" + rgba[i:i + stride] for i in range(0, len(rgba), stride))
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(scanlines))
        + chunk(b"IEND", b"")
    )


def export_previews(output_dir, size):
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="s1-ui-") as path:
        names = tuple(f"Look {i:02}".encode() for i in range(1, 65))
        ui = Engine(load_host(Path(path)), names)
        ui.state.baked_jpegs = 42

        def save(view):
            path = output_dir / f"{view}-{size[0]}x{size[1]}.png"
            save_rgba_png(path, size, ui.frame(size))
            print(path.resolve())

        ui.press(Event.RIGHT_LONG, Event.UP, Event.RIGHT, Event.DOWN, Event.DIAL_PREV,
                 Event.DOWN, *([Event.DIAL_NEXT] * 15), Event.UP)
        save("bar")
        ui.press(Event.SET, Event.SET, Event.DOWN, Event.DOWN)
        save("panel-lut")
        ui.press(*([Event.DOWN] * 4))
        save("panel-lut-page-2")
        ui.press(Event.SET, Event.DOWN, Event.SET)
        ui.press(Event.LEFT, Event.DOWN, Event.RIGHT)
        save("panel-video")
        ui.press(Event.LEFT, Event.DOWN, Event.RIGHT, Event.DOWN, Event.SET)
        save("panel-sys")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--size", choices=("960x640", "1024x682", "1664x1200"), default="960x640")
    args = parser.parse_args()
    export_previews(args.out_dir, tuple(map(int, args.size.split("x"))))
