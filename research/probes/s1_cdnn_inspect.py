"""Read-only coefficient, Proposal geometry and HM host ABI audit for DC-S1 V2.40."""

import argparse
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
import struct
from typing import NamedTuple
from zipfile import BadZipFile

import numpy as np

import inspect_container as upd
import s1_coproc_re as arm
import s1_xm4_cdnn_re as cdnn
from s1_updater_map import thumb_literal, word


MODELS = ("hm_d_nw", "hm_d_nw_sng")
FIRMWARE = Path(__file__).resolve().parents[2] / "firmware" / cdnn.FIRMWARE.name
CONV_OPS = {"Conv", "TransposedConv"}
HOST_ROWS = 60
HOST_ROW_BYTES = 16
RESULT_LAYOUTS = {"source": struct.Struct("<H2x4HI"), "host": struct.Struct("<5H2xI")}
F32 = struct.Struct("<f")
U32 = struct.Struct("<I")


class Detection(NamedTuple):
    field_00: int
    x_a: int
    y_a: int
    x_b: int
    y_b: int
    score: float
    score_bits: int


def decode_host_results(data, *, layout="source"):
    """Decode exactly 60 rows, preserving unsigned coordinates and FP32 bits.

    'source' is the HM request buffer. 'host' is the published buffer, whose
    coordinates may already have been transformed. field_00 is UNKNOWN.
    """
    if layout not in RESULT_LAYOUTS:
        raise ValueError("layout must be source or host")
    view = memoryview(data)
    if not view.c_contiguous or view.nbytes != HOST_ROWS * HOST_ROW_BYTES:
        raise ValueError("host result buffer must be contiguous and exactly 960 bytes")
    return tuple(
        Detection(field, xa, ya, xb, yb, F32.unpack(U32.pack(bits))[0], bits)
        for field, xa, ya, xb, yb, bits in RESULT_LAYOUTS[layout].iter_unpack(view)
    )


def parameter_view(data, arena, span):
    start, size = span["offset"], span["bytes"]
    end = arena["offset"] + arena["bytes"]
    cdnn.require(size > 0 and 0 <= arena["offset"] <= start <= start+size <= end <= len(data),
                 "coefficient span outside parameter arena")
    return memoryview(data)[start:start+size]


def numeric_stats(values):
    zeros = values.size - np.count_nonzero(values)
    return {"count": int(values.size), "min": float(values.min()), "max": float(values.max()),
            "mean": float(values.mean()), "std": float(values.std()),
            "zero_count": int(zeros), "zero_fraction": zeros / values.size}


def coefficient_audit(data, graph):
    """Return per-layer fingerprints and verify binary32 accumulator scales."""
    arena = graph["parameter_arena"]
    cursor = arena["offset"]
    layers = []
    for layer in graph["layers"]:
        params = {}
        for kind, span in layer.get("parameters", {}).items():
            payload = parameter_view(data, arena, span)
            cdnn.require(span["offset"] == cursor and upd.sha256(payload) == span["sha256"],
                         f"{layer['name']}: coefficient boundary or digest mismatch")
            cursor += len(payload)
            if kind == "weight":
                words = np.frombuffer(payload, dtype="<i2")
                values = np.frombuffer(payload, dtype="i1")
                stats = {"stored_i8": numeric_stats(values), "le_i16": numeric_stats(words),
                         "le_i16_times_scale": numeric_stats(words * span["scale_f32"]),
                         "i8_by_byte_phase": [numeric_stats(values[i::2]) for i in range(2)]}
            elif kind == "bias":
                words = np.frombuffer(payload, dtype="<i4").reshape(-1, 2)
                channels = layer["outputs_nchw"][0][1]
                cdnn.require(np.array_equal(words[:, 0], words[:, 1]) and not words[channels:].any(),
                             f"{layer['name']}: nonduplicate or nonzero padded layout-25 bias")
                values = words[:channels, 0]
                stats = {"stored_le_i32": numeric_stats(words), "logical_le_i32": numeric_stats(values),
                         "logical_le_i32_times_scale": numeric_stats(values * span["scale_f32"]),
                         "duplicate_pairs": len(words), "pad_channels": len(words)-channels}
            else:
                continue
            params[kind] = {**span, "descriptor_partition_offset": layer["body_offset"]+span["descriptor_offset"],
                            "scale_bits_le_hex": F32.pack(span["scale_f32"]).hex(), "statistics": stats}
        if layer["op"] not in CONV_OPS:
            continue
        producer = graph["layers"][layer["input_edges"][0][0]]
        input_scale = producer["quantization"]["scales_f32"][0]
        product = F32.pack(params["weight"]["scale_f32"] * input_scale)
        cdnn.require(product.hex() == params["bias"]["scale_bits_le_hex"],
                     f"{layer['name']}: bias scale differs from binary32 weight scale * input scale")
        layers.append({"index": layer["index"], "name": layer["name"], "op": layer["op"],
                       "source_index": producer["index"], "input_scale_f32": input_scale,
                       "bias_scale_product_exact": True, **params})
    cdnn.require(cursor == arena["offset"]+arena["bytes"], "parameter arena not fully covered")
    return layers


def compare_parameters(a, a_graph, a_span, b, b_graph, b_span):
    """Compare stored bytes and scale-applied integers at the same packed positions."""
    lhs = parameter_view(a, a_graph["parameter_arena"], a_span)
    rhs = parameter_view(b, b_graph["parameter_arena"], b_span)
    cdnn.require(len(lhs) == len(rhs), "incompatible comparison spans")
    differing = int(np.count_nonzero(np.frombuffer(lhs, dtype="u1") != np.frombuffer(rhs, dtype="u1")))
    result = {"bytes": len(lhs), "differing_bytes": differing, "byte_identical": differing == 0,
              "differing_fraction": differing / len(lhs)}
    if "scale_f32" in a_span:
        layout = ("layout_code", "precision_bits", "packed_dims")
        cdnn.require(all(a_span[k] == b_span[k] for k in layout), "incompatible coefficient layouts")
        left_scale, right_scale = (span["scale_f32"] for span in (a_span, b_span))
        dtype = "<i2" if a_span["layout_code"] == 24 else "<i4"
        left_values, right_values = (np.frombuffer(view, dtype=dtype) for view in (lhs, rhs))
        if dtype == "<i4":
            channels = a_span["packed_dims"][0]
            left_values, right_values = left_values[:2*channels:2], right_values[:2*channels:2]
        error = left_values * left_scale - right_values * right_scale
        result.update(scale_equal=F32.pack(left_scale) == F32.pack(right_scale),
                      right_over_left_scale=right_scale / left_scale,
                      scaled_values=int(error.size), scaled_rmse=float(np.sqrt(np.mean(np.square(error)))),
                      outside_combined_half_lsb=int(np.count_nonzero(
                          np.abs(error) > (left_scale + right_scale)/2)))
    return result


def detection_heads(graph):
    """Follow each Proposal's two internal inputs back to its coefficient producers."""
    layers = graph["layers"]
    heads = {}
    for proposal, label in zip(
        (layer for layer in layers if layer["op"] == "Proposal"),
        graph["class_slots"][1:graph["foreground_count"]+1], strict=True,
    ):
        left, right, _ = proposal["input_edges"]
        score = layers[left[0]]
        for expected in ("Reshape", "Softmax", "Reshape"):
            cdnn.require(score["op"] == expected, "unexpected Proposal classification chain")
            score = layers[score["input_edges"][0][0]]
        box = layers[right[0]]
        cdnn.require(score["op"] == box["op"] == "Conv", "unexpected detection head producers")
        heads[label] = (score, box)
    return heads


def compare_models(parts, graphs, heads):
    left, right = (graphs[model] for model in MODELS)
    a, b = (parts[model] for model in MODELS)
    left_head, right_head = (heads[model] for model in MODELS)
    first_head = min(score["index"] for score, _ in right_head.values())
    pairs = []
    for lhs, rhs in zip(left["layers"][:first_head], right["layers"][:first_head], strict=True):
        for attr in ("op", "input_edges", "inputs_nchw", "outputs_nchw", "params"):
            cdnn.require(lhs.get(attr) == rhs.get(attr), "cross-model backbone geometry mismatch")
        if rhs["op"] in CONV_OPS:
            pairs.append(("backbone", lhs, rhs))
    pairs.extend((label, left_head[label][0], score) for label, (score, _) in right_head.items())
    pairs.append(("box_regression", left_head["person"][1], right_head["person"][1]))
    rows = []
    for role, lhs, rhs in pairs:
        rows.append({"role": role, "left": [lhs["index"], lhs["name"]], "right": [rhs["index"], rhs["name"]],
                     **{kind: compare_parameters(a, left, lhs["parameters"][kind],
                                                 b, right, rhs["parameters"][kind])
                        for kind in ("weight", "bias")}})
    return rows


def upsample_audit(data, graph):
    """Check the stored polyphase bilinear pattern without exporting coefficients."""
    layer, = (layer for layer in graph["layers"] if layer["op"] == "TransposedConv")
    weight, bias = (layer["parameters"][kind] for kind in ("weight", "bias"))
    weights = parameter_view(data, graph["parameter_arena"], weight)
    biases = parameter_view(data, graph["parameter_arena"], bias)
    cdnn.require(len(weights) == 32768 and len(biases) == 2048 and
                 layer["inputs_nchw"][0][1] == layer["outputs_nchw"][0][1] == 256 and
                 layer["params"]["kernel_hw"] == [4, 4] and layer["params"]["stride_hw"] == [2, 2] and
                 layer["params"]["symmetric_pad_hw"] == [1, 1], "unexpected upsample geometry")
    # A tile holds four output phases, four lanes and four input taps in that order.
    tiles = np.frombuffer(weights, dtype="<i2").reshape(256, 4, 4, 4)
    active = tiles[:128, :, :2, :]
    zero_bytes = len(weights) - np.count_nonzero(np.frombuffer(weights, "u1"))
    bias_zero_bytes = len(biases) - np.count_nonzero(np.frombuffer(biases, "u1"))
    cdnn.require(np.all(active != 0) and np.all(active == active[0, :, :1, :]) and
                 not tiles[:128, :, 2:, :].any() and not tiles[128:].any() and
                 zero_bytes == 24576 and bias_zero_bytes == len(biases), "unexpected upsample lane or bias pattern")

    # Polyphase decomposition of the ideal 4x4 stride-2 bilinear kernel.
    axis = np.array([1, 3, 3, 1]) / 4
    kernel = np.outer(axis, axis)
    phase_order = [(0, 0), (0, 1), (1, 0), (1, 1)]
    expected = np.array([kernel[y::2, x::2].reshape(4) for y, x in phase_order])
    error = np.abs(active * weight["scale_f32"] - expected[:, None, :])
    max_error = float(error.max())
    cdnn.require(max_error <= weight["scale_f32"]/2, "upsample coefficients outside bilinear half-LSB")
    return {"evidence": "OFFLINE_VERIFIED", "zero_bytes": int(zero_bytes),
            "nonzero_bytes": int(len(weights)-zero_bytes), "bias_zero_bytes": int(bias_zero_bytes),
            "tile_shape": list(tiles.shape), "active_tiles": [0, 128], "active_lanes": [0, 1],
            "logical_kernels": 256, "phase_order_yx": phase_order, "max_abs_error": max_error,
            "half_lsb": weight["scale_f32"]/2, "bilinear_within_half_lsb": True,
            "physical_channel_map_evidence": "UNKNOWN"}


def generate_proposal_anchors(graph):
    """Generate inclusive xyxy boxes in row, column, ratio, scale order."""
    proposal = next(layer for layer in graph["layers"] if layer["op"] == "Proposal")
    h, w = proposal["inputs_nchw"][0][2:]
    p = proposal["params"]
    base = p["base_size"]
    stride_y, stride_x = p["stride_hw"]
    ratios, scales = np.asarray(p["ratios"]), np.asarray(p["scales"])
    ratio_widths = np.rint(np.sqrt(base * base / ratios))
    ratio_heights = np.rint(ratio_widths * ratios)
    widths = ratio_widths[:, None] * scales
    heights = ratio_heights[:, None] * scales
    dx, dy = (widths-1)/2, (heights-1)/2
    center = (base-1)/2
    templates = np.stack((center-dx, center-dy, center+dx, center+dy), axis=-1)
    y, x = np.indices((h, w))
    shifts = np.stack((x*stride_x, y*stride_y, x*stride_x, y*stride_y), axis=-1)
    anchors = (shifts[:, :, None, None, :] + templates).reshape(-1, 4)
    cdnn.require(len(anchors) == p["anchor_count"], "Proposal anchor count disagrees with graph")
    return anchors


def export_topology(graph, model, format):
    """Collapse only the per-class Reshape/Softmax/Reshape paths."""
    layers = graph["layers"]
    hidden = {"Reshape", "Softmax"}
    mermaid = format == "mermaid"
    if not mermaid and format != "dot":
        raise ValueError("topology format must be mermaid or dot")
    lines = ["flowchart LR"] if mermaid else [f"digraph {json.dumps(model)} {{", "  rankdir=LR;"]
    for layer in layers:
        if layer["op"] in hidden:
            continue
        node = f"n{layer['index']}"
        label = json.dumps(f"{layer['name']} ({layer['op']})")
        lines.append(f"  {node}[{label}]" if mermaid else f"  {node} [label={label}];")
    for source, out, dest, inp in graph["edges"]:
        if layers[dest]["op"] in hidden:
            continue
        via = []
        while layers[source]["op"] in hidden:
            via.append(layers[source]["op"])
            (source, out), = layers[source]["input_edges"]
        label = f"{out}:{inp}"
        if via:
            label += " via " + "/".join(reversed(via))
        if mermaid:
            lines.append(f'  n{source} -->|"{label}"| n{dest}')
        else:
            lines.append(f"  n{source} -> n{dest} [label={json.dumps(label)}];")
    if not mermaid:
        lines.append("}")
    return "\n".join(lines) + "\n"


def audit_host(parts):
    """Check the stock Thumb sites linking request, adapter and two consumers."""
    data, base = parts["program"], cdnn.HOST_BASES["program"]
    rows = {}
    for start, end in (
        (0xE3BA6, 0xE3BDE), (0x215D94, 0x215DD6), (0x4801BA, 0x480222), (0x4802B6, 0x480314),
        (0xED7B2, 0xED7DA), (0xED9A6, 0xED9BE), (0xEDCB6, 0xEDD0C),
        (0xEDA50, 0xEDAE6), (0xEDB00, 0xEDC28), (0x4DF78C, 0x4DF796),
        (0x4DF81A, 0x4DF828), (0x4DF950, 0x4DF992), (0x215A72, 0x215ADA),
        (0x215B08, 0x215B34), (0x49FE30, 0x49FE9A), (0x49FEC4, 0x49FF2A), (0x49FF96, 0x49FFD8),
    ):
        span, _ = arm.checked_host_span(data, base, start, end)
        rows.update(span)

    upstream = [
        (0x215D96, "strd", "r0, r8, [sp, #84]"), (0x215DAE, "add", "r1, sp, #84"),
        (0x215DD2, "bl", "0x5b01ba"), (0x4801DA, "ldrd", "r0, r1, [r5]"),
        (0x4801E0, "strd", "r0, r1, [sp, #44]"), (0x48021A, "bl", "0x5b02b6"),
        (0x4802C8, "movs", "r2, #52"), (0x4802DC, "blx", "0x4cb624"),
        (0x480308, "bl", "0x5a7a1c"), (0xED7D0, "movs", "r2, #52"),
        (0xED7D6, "blx", "0x4cb624"), (0xED9B0, "ldrd", "r0, r1, [sp, #376]"),
        (0xED9B4, "strd", "r0, r1, [sp, #532]"), (0xED9BA, "bl", "0x21dcb6"),
        (0xEDCC8, "movs", "r2, #72"), (0xEDCD8, "blx", "0x4cb624"),
        (0xEDD00, "bl", "0x5a7a1c"), (0xE3BCA, "strd", "r4, r0, [sp, #4]"),
        (0xE3BD8, "movs", "r0, #124"), (0xE3BDA, "bl", "0x21f5b0"),
        (0xEDA56, "bl", "0x5635d0"), (0xEDA60, "movs", "r2, #72"),
        (0xEDA64, "blx", "0x4cb624"),
        (0xEDA90, "bl", "0x60f78c"), (0x4DF78E, "ldr", "r0, [r0, #32]"),
        (0x4DF790, "adds", "r0, #64"), (0xEDAD4, "movw", "r1, #960"),
        (0xEDAD8, "str", "r6, [r4, #48]"), (0xEDADA, "bl", "0x4cba68"),
        (0xEDB0E, "mov", "r0, r4"), (0xEDB10, "bl", "0x60f950"),
        (0x4DF986, "bl", "0x60f796"), (0x4DF81C, "movs", "r1, #255"),
        (0x4DF824, "bl", "0x5d631a"),
    ]
    adapter = [
        (0xEDB18, "ldr", "r0, [r4, #48]"), (0xEDB1A, "add.w", "r1, r3, r2, lsl #4"),
        (0xEDB36, "vldr", "s0, [r0, #12]"), (0xEDB3A, "adds", "r0, #16"),
        (0xEDB3C, "cmp", "r2, #60"), (0xEDB3E, "vstr", "s0, [r1, #12]"),
        (0xEDB42, "bcc.n", "0x21db1a"),
    ]
    fields = [
        (0, 0, "field_00", "UNKNOWN"),
        (4, 2, "x_a", "DISASM_VERIFIED"), (6, 4, "y_a", "DISASM_VERIFIED"),
        (8, 6, "x_b", "DISASM_VERIFIED"), (10, 8, "y_b", "DISASM_VERIFIED"),
    ]
    for index, (source, host, _, _) in enumerate(fields):
        pc = 0xEDB22 + index*4
        adapter.extend(((pc, "ldrh", f"r4, [r0, #{source}]"), (pc+2, "strh", f"r4, [r1, #{host}]")))
    downstream = [
        (0xEDB44, "ldr", "r0, [sp, #36]"), (0xEDB46, "cbz", "r0, 0x21dbc4"),
        (0xEDB48, "ldr", "r0, [sp, #40]"), (0xEDB4C, "uxth.w", "r9, r0"),
        (0xEDB50, "ldr", "r0, [sp, #44]"), (0xEDB52, "uxth.w", "r8, r0"),
        (0xEDB56, "ldr", "r0, [sp, #48]"), (0xEDB58, "uxth", "r7, r0"),
        (0xEDB5A, "ldr", "r0, [sp, #52]"), (0xEDB5C, "uxth", "r6, r0"),
        (0xEDB5E, "ldr", "r0, [sp, #28]"), (0xEDB60, "uxth", "r2, r0"),
        (0xEDB62, "ldr", "r0, [sp, #32]"), (0xEDB64, "uxth", "r1, r0"),
        (0xEDB66, "ldr", "r0, [sp, #56]"), (0xEDB68, "uxth", "r5, r0"),
        (0xEDB6A, "ldr", "r0, [sp, #60]"), (0xEDB6C, "uxth", "r4, r0"),
        (0xEDB74, "add.w", "r0, r0, r3, lsl #4"), (0xEDB78, "vldr", "s0, [r0, #12]"),
        (0xEDB7C, "vcmpe.f32", "s0, #0.0"), (0xEDB84, "ble.n", "0x21dbf2"),
        (0xEDBF4, "cmp", "r3, #60"), (0xEDC0E, "str", "r0, [sp, #88]"),
        (0xEDBFE, "add", "r1, sp, #72"), (0xEDC10, "ldrd", "r2, r0, [sp, #64]"),
        (0xEDC14, "blx", "r2"), (0x215A88, "ldr", "r1, [r4, #16]"),
        (0x215A92, "ldrb", "r3, [r1, #0]"), (0x215A98, "strb", "r3, [r1, #0]"),
        (0x215B0C, "cmp", "r0, #40"), (0x215B0E, "vstr", "s0, [r1, #12]"),
        (0x215B2E, "str", "r2, [sp, #680]"), (0x215B30, "bl", "0x5cfe30"),
        (0x49FE42, "vldr", "s1, [pc, #124]"),
        (0x49FE5E, "ldr", "r2, [r0, #12]"), (0x49FE68, "ldrb.w", "ip, [r2]"),
        (0x49FE74, "strb.w", "ip, [r2, #12]"), (0x49FEEE, "vmul.f32", "s0, s0, s1"),
        (0x49FF0C, "mov.w", "ip, #100"), (0x49FF12, "vcvt.u32.f32", "s0, s0"),
        (0x49FF24, "cmp", "r1, #40"), (0x49FFA0, "ldrb", "r0, [r4, #22]"),
        (0x49FFA2, "cbz", "r0, 0x5d0020"), (0x49FFA4, "ldrh.w", "lr, [r4, #14]"),
        (0x49FFA8, "ldrh.w", "ip, [r4, #18]"), (0x49FFAC, "ldrh", "r2, [r4, #16]"),
        (0x49FFAE, "add.w", "r0, lr, ip"), (0x49FFB2, "ldrh", "r3, [r4, #20]"),
        (0x49FFB4, "sub.w", "ip, ip, lr"), (0x49FFBA, "adds", "r0, r2, r3"),
        (0x49FFBC, "subs", "r2, r3, r2"),
    ]
    for start, offset, regs in (
        (0xEDB86, 2, (7, 2, 5, 9)), (0xEDBA0, 4, (6, 1, 4, 8)),
        (0xEDBBA, 6, (7, 2, 5, 9)), (0xEDBD8, 8, (6, 1, 4, 8)),
    ):
        multiplier, divisor, crop, output_divisor = regs
        middle = start+8 + (4 if offset == 6 else 0)
        downstream.extend((
            (start, "ldrh.w", f"ip, [r0, #{offset}]"), (start+4, "mul.w", f"ip, ip, r{multiplier}"),
            (middle, "sdiv", f"ip, ip, r{divisor}"), (middle+4, "add", f"ip, r{crop}"),
            (middle+6, "mul.w", f"ip, ip, r{divisor}"),
            (middle+10, "sdiv", f"ip, ip, r{output_divisor}"),
            (middle+14, "strh.w", f"ip, [r0, #{offset}]"),
        ))
    result_va = thumb_literal(data, 0xEDB14)
    cdnn.require(result_va == thumb_literal(data, 0xEDB72) == thumb_literal(data, 0xEDC04),
                 "host result buffer aliases disagree")
    cdnn.require(thumb_literal(data, 0xE3BC4) == ((base+0xEDA4E) | 1) and
                 thumb_literal(data, 0xE3BA6) == ((base+0xED79C) | 1) and
                 thumb_literal(data, 0xEDCFA) == thumb_literal(data, 0xEDA50) and
                 thumb_literal(data, 0x480302) == thumb_literal(data, 0xED7B4) and
                 thumb_literal(data, 0x215D94) == ((base+0x215A06) | 1) and
                 F32.unpack_from(data, 0x49FEC0)[0] == F32.unpack_from(data, 0x4A033C)[0] == 100.0,
                 "HM task, queue, callback or score-scale anchors disagree")
    # The aligned worker entry literal is installed through task registration.
    cdnn.require(word(data, 0xE3E54) == ((base+0xEDA4E) | 1), "unexpected HM worker pointer")

    fields.append((12, 12, "score", "DISASM_VERIFIED"))
    return {
        "evidence": "DISASM_VERIFIED", "rows": HOST_ROWS, "row_bytes": HOST_ROW_BYTES,
        "program_base": base, "worker_entry_offset": 0xEDA4E,
        "request_queue_va": thumb_literal(data, 0xEDA50), "result_va": result_va,
        "callback_offset": 0x215A06, "callback_forwarded_rows": 40,
        "fields": [{"source": a, "host": b, "name": name, "evidence": evidence}
                   for a, b, name, evidence in fields],
        "source_0x02_meaning": "UNKNOWN", "row_to_proposal_head_mapping": "UNKNOWN",
        "field_00_low_byte": "copied by callback and repacked by its consumer",
        "field_00_high_byte": "copied by adapter, dropped by the verified callback",
        "upstream": arm.verify_arm_operands(rows, upstream),
        "adapter": arm.verify_arm_operands(rows, sorted(adapter)),
        "downstream": arm.verify_arm_operands(rows, sorted(downstream)),
    }


def audit(parts, identity, graphs):
    heads = {name: detection_heads(graphs[name]) for name in MODELS}
    models = {}
    for name in MODELS:
        graph, data = graphs[name], parts[name]
        head_records = heads[name]
        box_indices = {box["index"] for _, box in head_records.values()}
        cdnn.require(len(box_indices) == 1, "expected one shared regression producer per model")
        layers = coefficient_audit(data, graph)
        pairs = []
        for (left, (lhs, _)), (right, (rhs, _)) in combinations(head_records.items(), 2):
            pairs.append({"classes": [left, right],
                          **{kind: compare_parameters(data, graph, lhs["parameters"][kind],
                                                     data, graph, rhs["parameters"][kind])
                             for kind in ("weight", "bias")}})
        anchors = generate_proposal_anchors(graph)
        proposal = next(layer for layer in graph["layers"] if layer["op"] == "Proposal")
        models[name] = {
            "parameter_arena": graph["parameter_arena"], "layers": layers,
            "format_counts": {kind: dict(Counter(
                f'{layer[kind]["layout_code"]}/{layer[kind]["precision_bits"]}' for layer in layers))
                              for kind in ("weight", "bias")},
            "upsample": upsample_audit(data, graph),
            "classification_pairs": pairs,
            "proposal_inputs": {label: {"class_layer": score["index"], "box_layer": box["index"]}
                                for label, (score, box) in head_records.items()},
            "proposal": {"parameters": proposal["params"], "block": proposal["parameters"]["proposal_parameters"],
                         "anchor_count": len(anchors), "coordinate_min": anchors.min(axis=0).tolist(),
                         "coordinate_max": anchors.max(axis=0).tolist(), "xm4_coordinate_convention": "UNKNOWN"},
        }
    left, right = (graphs[model] for model in MODELS)
    a, b = (parts[model] for model in MODELS)
    auxiliary = {kind: compare_parameters(a, left, span, b, right, right["layers"][0]["parameters"][kind])
                 for kind, span in left["layers"][0]["parameters"].items()}
    return {"evidence": "OFFLINE_VERIFIED", "member_sha256": identity["member_sha256"],
            "verified_segments": identity["verified_segments"], "models": models,
            "cross_model": compare_models(parts, graphs, heads), "cross_model_input_parameters": auxiliary,
            "cross_model_proposal_block": compare_parameters(
                a, left, models[MODELS[0]]["proposal"]["block"],
                b, right, models[MODELS[1]]["proposal"]["block"]),
            "host": audit_host(parts), "camera": "NOT_RUN"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", nargs="?", type=Path, default=FIRMWARE if FIRMWARE.is_file() else cdnn.FIRMWARE)
    parser.add_argument("--key-file", type=Path, default=cdnn.KEY_FILE, help="path to existing local key file")
    parser.add_argument("--format", choices=("json", "anchors", "mermaid", "dot"), default="json")
    parser.add_argument("--model", choices=MODELS, help="model to export for anchors or topology")
    args = parser.parse_args(argv)
    if (args.format == "json") != (args.model is None):
        parser.error("--model is required for anchors, mermaid and dot only")
    try:
        parts, identity = cdnn.load_firmware(args.firmware, args.key_file)
        if args.format == "json":
            graphs = {name: cdnn.parse_cdnn(parts[name]) for name in MODELS}
            print(json.dumps(audit(parts, identity, graphs), indent=2, allow_nan=False))
        else:
            graph = cdnn.parse_cdnn(parts[args.model])
            if args.format == "anchors":
                result = {"model": args.model, "columns": ["x_min", "y_min", "x_max", "y_max"],
                          "order": ["row", "column", "ratio", "scale"], "inclusive": True,
                          "anchors": generate_proposal_anchors(graph).tolist()}
                print(json.dumps(result, allow_nan=False))
            else:
                print(export_topology(graph, args.model, args.format), end="")
    except (OSError, BadZipFile, ValueError) as exc:
        parser.exit(1, f"CDNN audit failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
