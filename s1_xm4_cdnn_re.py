"""Memory-only analysis of stock DC-S1 V2.40 CDNN, XM4 and host drivers."""

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
import struct
from zipfile import BadZipFile

import inspect_container as upd
from s1_abi_probe import MODELS, MICROCODE, ProbeError
import s1_coproc_re as coproc
import s1_updater_map as stock


FIRMWARE = Path("/home/user/github-project/lumix/s1/lumix-s1/firmware/S1___V24.zip")
KEY_FILE = Path("/home/user/github-project/lumix/S1/S1-key.txt")
HOST_BASES = {**coproc.HOST_BASES, "postboot2": 0x13D0000, "postboot4": 0x1BD0000}
HOSTS = ("program", *(f"postboot{i}" for i in range(1, 6)))
SOURCE_DELTA = 0x3EDC0000
HM_CODE_BASE = 0x84268000
HM_DATA_BASE = 0x84568000
DATA_SEGMENTS = dict(zip(MICROCODE, ("ipu_data", "rc_data", "nr_data", "hm_d_prog", "hr_d_prog")))
LAYER_BODY_BYTES = {1: (387,), 5: (164,), 6: (208,), 8: (102,), 9: (102,),
                    10: (106,), 24: (132, 145), 29: (91,)}
LAYER_CLASSES = {"Input": ("InputLayer",), "Conv": ("ConvLayer", "CNNHAConvLayer"),
                 "TransposedConv": ("ConvLayer", "UpsampleLayer"), "Pool": ("PoolLayer",),
                 "Slice": ("SliceLayer",), "Concat": ("ConcatLayer",), "Reshape": ("ReshapeLayer",),
                 "Softmax": ("CrossChannelOperationLayer",), "Proposal": ("ProposalLayer",)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_firmware(path=FIRMWARE, key_file=KEY_FILE):
    """Check each of the 53 descriptors and bind analysis to the stock member."""
    parts, inventory = {}, {}
    image, crc = upd.load(path)
    with image:
        digest = upd.sha256(image)
        require(digest == stock.MEMBER_SHA, "unexpected stock firmware member SHA-256")
        stock.header_report(image)
        entries = stock.descriptor_table(image)
        require(len({row[0] for row in entries}) == len(entries), "duplicate stock partition")
        with upd.decoder(upd.read_key(key_file)) as decode:
            for index, (name, start, size, p14, flag, expected, iv) in enumerate(entries):
                with image[start:start+size] as payload:
                    plain = decode(iv, payload) if flag == 3 else bytes(payload)
                actual = upd.sha256(plain)
                require(actual == expected.hex(), f"{name}: plaintext digest mismatch")
                parts[name] = plain
                inventory[name] = {"index": index, "bin_offset": start, "size": size,
                                   "p14": p14, "encrypted": flag == 3, "sha256": actual}
    return parts, {"member_sha256": digest, "outer_crc32": f"{crc:08x}",
                   "verified_segments": len(parts), "segments": inventory}


def words(data, offset, count):
    require(0 <= offset <= len(data) - 4*count and count >= 0, "CDNN word span outside record")
    return struct.unpack_from(f"<{count}I", data, offset)


def parameter_span(data, start, size, end):
    require(size > 0 and start % 16 == size % 16 == 0 and start+size <= end <= len(data),
            "CDNN parameter span outside declared arena")
    return {"offset": start, "bytes": size, "sha256": upd.sha256(data[start:start+size])}


def execution_groups(data, start, first_record, layer_count, foreground):
    """Read the two-port graph outputs and the independently serialized layer groups."""
    output_count, = words(data, start+24, 1)
    require(output_count == 2*foreground, "CDNN graph output count mismatch")
    start += 28
    pairs = [list(words(data, start+8*i, 2)) for i in range(output_count)]
    require(len(set(map(tuple, pairs))) == len(pairs), "duplicate CDNN graph output")
    start += 8*output_count
    group_count, = words(data, start, 1)
    require(0 < group_count <= layer_count, "invalid CDNN execution group count")
    start += 4
    groups, members = [], []
    for index in range(group_count):
        count, group, flag = words(data, start, 3)
        require(group == index and 0 < count <= layer_count and start+12+4*count <= first_record,
                "invalid CDNN execution group")
        indices = list(words(data, start+12, count))
        members.extend(indices)
        groups.append({"layers": indices, "flag_word": flag})
        start += 12+4*count
    require(members == list(range(layer_count)) and start+13 == first_record,
            "CDNN execution groups do not cover the layer records")
    require(not any(data[start:start+9]) and words(data, start+9, 1) == (6,),
            "unrecognized CDNN group trailer")
    return pairs, groups


def tensor_quantization(record, offset):
    require(offset+52 <= len(record), "truncated CDNN tensor quantization")
    mode, bits = record[offset:offset+2]
    require(bits in (1, 16) and mode == 1, "unrecognized CDNN tensor quantization header")
    scales = struct.unpack_from("<10f", record, offset+2)
    require(all(math.isfinite(x) for x in scales), "nonfinite CDNN tensor scale")
    result = {"format_byte": bits, "scales_f32": list(scales)}
    tail = list(record[offset+42:offset+52])
    if any(tail):
        result["tail_bytes"] = tail
    return result


def coefficient_metadata(record, offset):
    size, *dimensions, layout, precision = words(record, offset, 7)
    scale, = struct.unpack_from("<f", record, offset+28)
    require(size > 0 and all(dimensions) and math.isfinite(scale) and scale > 0,
            "invalid CDNN coefficient descriptor")
    entry = {"descriptor_offset": offset, "packed_dims": dimensions, "layout_code": layout,
             "precision_bits": precision, "scale_f32": scale}
    aux = list(words(record, offset+32, 9))
    if any(aux):
        entry["scale_aux_words"] = aux
    return size, entry


def spatial_shape(shape, kernel, stride, dilation, padding, *, transpose=False, ceil=False):
    n, c, height, width = shape
    require(all(0 < v <= 0x10000 for v in (*kernel, *stride, *dilation))
            and all(v <= 0x10000 for v in padding), "invalid CDNN spatial geometry")
    output = []
    for size, k, s, d, p in zip((height, width), kernel, stride, dilation, padding, strict=True):
        effective = d*(k-1)+1
        if transpose:
            value = (size-1)*s - 2*p + effective
        else:
            value = (size+2*p-effective+(s-1 if ceil else 0))//s + 1
        require(value > 0, "CDNN operation produces an empty spatial dimension")
        output.append(value)
    return [n, c, *output]


def cdnn_layer(record, index, name, type_id, prior, parameter_data, cursor, parameter_end):
    """Decode one packed layer and enforce the tensor constraints from its producers."""
    size = len(record)
    require(size in LAYER_BODY_BYTES.get(type_id, ()), f"{name}: invalid CDNN type or body length")
    inputs = record[6]
    edge_offset = 8 if type_id == 5 else 7
    require(inputs == (3 if type_id in (9, 24) else 1), "invalid CDNN layer input count")
    edges = [list(struct.unpack_from("<ii", record, edge_offset+8*i)) for i in range(inputs)]
    input_shapes = []
    for producer, port in edges:
        if producer == port == -1:
            input_shapes.append(None)
        else:
            require(0 <= producer < index and 0 <= port < len(prior[producer]["outputs_nchw"]),
                    "CDNN edge has a forward or invalid producer port")
            input_shapes.append(prior[producer]["outputs_nchw"][port])

    shape = input_shapes[0]
    quant_offset = 20
    params, coefficients = {}, {}
    if type_id == 6:
        require(index == 0 and edges == [[-1, -1]], "invalid CDNN input sentinel")
        w, h = words(record, 73, 2)
        c = record[81]
        require(w > 0 and h > 0 and c > 0, "invalid CDNN input shape")
        shape = [1, c, h, w]
        operation = "Input"
        storage_elements, = words(record, 109, 1)
        require(storage_elements == h*(w+2)*c, "CDNN input parameter geometry mismatch")
        coefficients["normalization"] = parameter_span(parameter_data, cursor, 2*storage_elements, parameter_end)
        cursor += 2*storage_elements
        aux_size, = words(record, 163, 1)
        coefficients["input_auxiliary"] = parameter_span(parameter_data, cursor, aux_size, parameter_end)
        cursor += aux_size
        params = {"normalization_storage_elements": storage_elements, "source_element_bits": words(record, 82, 1)[0]}
    else:
        require(all(s is not None for s in input_shapes[:2 if type_id == 24 else inputs]),
                "invalid CDNN external edge")
        if type_id == 1:
            channels, = words(record, 72, 1)
            kernel = list(record[76:78])
            geometry = words(record, 78, 9)
            stride, dilation, padding = (list(geometry[i:i+2]) for i in (0, 2, 4))
            variant = tuple(record[123:125])
            require(variant in ((0, 1), (1, 2)), "invalid CDNN convolution variant bytes")
            transpose = variant == (1, 2)
            operation = "TransposedConv" if transpose else "Conv"
            params = {"kernel_hw": kernel, "stride_hw": stride, "dilation_hw": dilation,
                      "symmetric_pad_hw": padding, "extra_geometry_words": list(geometry[6:]),
                      "control_word_at_16": words(record, 16, 1)[0], "variant_bytes": list(variant)}
            shape = spatial_shape(shape, kernel, stride, dilation, padding, transpose=transpose)
            shape[1] = channels
            for label, offset in (("weight", 130), ("bias", 198)):
                byte_count, desc = coefficient_metadata(record, offset)
                coefficients[label] = {**desc, **parameter_span(parameter_data, cursor, byte_count, parameter_end)}
                cursor += byte_count
            weight, bias = coefficients["weight"], coefficients["bias"]
            require(weight["precision_bits"] == 8 and bias["precision_bits"] == 32
                    and (weight["layout_code"], bias["layout_code"]) == (24, 25)
                    and weight["bytes"] == 2*math.prod(weight["packed_dims"])
                    and bias["bytes"] == 8*((channels+3) & ~3)
                    and bias["packed_dims"] == [channels, 1, 1, 2],
                    f"{name}: CDNN convolution coefficient geometry mismatch")
            if transpose:
                require(input_shapes[0][1] == channels
                        and weight["packed_dims"] == [channels*math.prod(kernel), 1, 1, 4],
                        "CDNN transposed convolution coefficient geometry mismatch")
            else:
                packed_out, packed_in, one, tile = weight["packed_dims"]
                in_channels = input_shapes[0][1]
                # Spatial kernels pack input channels in groups of four.
                require(channels <= packed_out <= channels+3 and one == 1
                        and (packed_in, tile) == ((in_channels//4, 4*math.prod(kernel))
                                                  if kernel == [3, 3] else (in_channels, math.prod(kernel))),
                        f"{name}: CDNN convolution input or output channel mismatch")
            require(record[268:320] == b"\x01\x01"+record[22:72],
                    "CDNN convolution quantization replicas disagree")
        elif type_id == 5:
            require(record[7] == 1, "invalid CDNN pool edge layout")
            operation, quant_offset = "Pool", 21
            kh, kw, sh, sw, ph, pw = words(record, 77, 6)
            params = {"kernel_hw": [kh, kw], "stride_hw": [sh, sw], "symmetric_pad_hw": [ph, pw],
                      "rounding": "ceil", "pool_mode_word": words(record, 102, 1)[0]}
            shape = spatial_shape(shape, [kh, kw], [sh, sw], [1, 1], [ph, pw], ceil=True)
        elif type_id == 10:
            operation, quant_offset = "Slice", 32
            require(record[23] == 2, "invalid CDNN slice output arity")
            split, = words(record, 89, 1)
            require(0 < split < shape[1], "invalid CDNN channel slice")
            params = {"axis_nchw": 1, "split_channels": [split, shape[1]-split]}
        elif type_id == 9:
            operation, quant_offset = "Concat", 36
            require(all([s[0], *s[2:]] == [shape[0], *shape[2:]] for s in input_shapes),
                    "incompatible CDNN concatenation dimensions")
            shape = [shape[0], sum(s[1] for s in input_shapes), *shape[2:]]
            params = {"axis_nchw": 1}
        elif type_id == 8:
            operation, quant_offset = "Reshape", 37
            output = list(words(record, 21, 4))
            require(all(output) and math.prod(output) == math.prod(shape), "invalid CDNN reshape volume")
            shape = output
        elif type_id == 29:
            operation = "Softmax"
            require(shape[1] == 2 and name.startswith("rpn_cls_prob"), "invalid CDNN softmax input")
            params = {"axis_candidate": 1, "axis_evidence": "INFERRED", "mode_byte": record[72]}
        elif type_id == 24:
            operation, quant_offset = "Proposal", 40
            require(inputs == 3 and edges[2] == [-1, -1] and record[31] == 2,
                    "invalid CDNN proposal ports")
            step_h, step_w, base, ratios, scales, pre_nms, post_nms = words(record, 92, 7)
            threshold, = struct.unpack_from("<f", record, 120)
            require(ratios == scales == 5 and 0 < post_nms <= pre_nms and 0 < threshold < 1
                    and shape[1] == ratios*scales*2 and input_shapes[1][1] == ratios*scales*4
                    and shape[2:] == input_shapes[1][2:], "incompatible CDNN proposal inputs")
            coefficients["proposal_parameters"] = parameter_span(parameter_data, cursor, 576, parameter_end)
            ratios_values = struct.unpack_from("<5f", parameter_data, cursor)
            scales_values = struct.unpack_from("<5f", parameter_data, cursor+32)
            require(all(math.isfinite(x) and x > 0 for x in (*ratios_values, *scales_values)),
                    "invalid CDNN anchor arrays")
            cursor += 576
            params = {"stride_hw": [step_h, step_w], "base_size": base, "ratios": list(ratios_values),
                      "scales": list(scales_values), "anchor_count": ratios*scales*math.prod(shape[2:]),
                      "pre_nms_top_n": pre_nms, "post_nms_top_n": post_nms, "nms_threshold_f32": threshold,
                      "trailing_geometry_words": list(words(record, 124, 2)),
                      "output_shape_evidence": "UNKNOWN"}

    outputs = [shape]
    if operation == "Slice":
        outputs = [[shape[0], c, *shape[2:]] for c in params["split_channels"]]
    elif operation == "Proposal":
        outputs = [None, None]
    result = {"index": index, "name": name, "type_id": type_id, "op": operation,
              "input_edges": edges, "inputs_nchw": input_shapes, "outputs_nchw": outputs,
              "serialized_slot": words(record, 2, 1)[0], "flags": list(record[:2]),
              "quantization": tensor_quantization(record, quant_offset)}
    if params:
        result["params"] = params
    if coefficients:
        result["parameters"] = coefficients
    return result, cursor


def parse_cdnn(data):
    """Reconstruct the bounded stock CDNN v3 DAG and parameter offsets."""
    model = coproc.parse_cdnn_layer_table(data)
    graph_end = model["graph_offset"] + model["graph_bytes"]
    require(words(data, 0x100, 1) == (3,) and graph_end % 16 == 0, "unrecognized CDNN graph version")
    parameter_start = graph_end+16
    parameter_bytes, = words(data, 0x118, 1)
    parameter_end = parameter_start+parameter_bytes
    require(parameter_start < parameter_end <= len(data), "CDNN parameter arena extends outside partition")
    records = model.pop("layers")
    model.pop("layer_name_offsets")
    count = len(records)
    graph_outputs, groups = execution_groups(data, model["layer_count_offset"]+4, records[0]["offset"], count,
                                             model["foreground_count"])
    layers, cursor = [], parameter_start
    edges = []
    record_ends = [r["offset"] for r in records[1:]] + [parameter_start]
    for index, (header, end) in enumerate(zip(records, record_ends, strict=True)):
        start = header["name_offset"]+header["name_bytes"]
        type_id, = words(data, header["offset"]-4, 1)
        if index == count-1:
            require(type_id == 24 and graph_end < start+132 <= end
                    and not any(data[start+132:end]), "invalid CDNN final proposal or alignment")
            end = start+132
        require(start+7 <= end and data[start-1] == 0, "invalid CDNN layer record bounds")
        layer, cursor = cdnn_layer(data[start:end], index, header["name"], type_id, layers, data, cursor, parameter_end)
        layer.update(type_offset=header["offset"]-4, record_offset=header["offset"], body_offset=start, body_bytes=end-start)
        for input_port, (source, output_port) in enumerate(layer["input_edges"]):
            if source >= 0:
                edges.append([source, output_port, index, input_port])
        layers.append(layer)
    sinks = [row["index"] for row in layers if row["op"] == "Proposal"]
    require(sinks and not set(sinks).intersection(edge[0] for edge in edges)
            and {tuple(row) for row in graph_outputs} == {(i, p) for i in sinks for p in (0, 1)},
            "CDNN output table disagrees with Proposal sinks")
    require(set(sinks) | {edge[0] for edge in edges} == set(range(count)),
            "CDNN graph contains a disconnected sink")
    require(cursor == parameter_end, "unassigned CDNN parameter bytes")
    first_proposal = layers[sinks[0]]["parameters"]["proposal_parameters"]
    require(all(layers[i]["parameters"]["proposal_parameters"]["sha256"] == first_proposal["sha256"] for i in sinks),
            "CDNN proposal calibration blocks disagree")
    require(data[parameter_end:].count(0xFF) == len(data)-parameter_end, "CDNN trailing bytes are not stock fill")
    return {**model, "parameter_arena": {"offset": parameter_start, "bytes": parameter_bytes},
            "execution_groups": groups, "graph_outputs": graph_outputs, "edges": edges,
            "operator_counts": dict(Counter(row["op"] for row in layers)), "layers": layers}


def hm_rtti(parts):
    code = parts["hm_c_ddr"]
    # The occupied extent is independently measured in stock storage order.
    extent = len(code.rstrip(b"\0"))
    return coproc.parse_hm_rtti(parts["hm_d_ddr"], data_base=HM_DATA_BASE,
                               code_base=HM_CODE_BASE, code_bytes=extent), extent


def cdnn_graphs(parts, identity):
    """Bind the graphs to their partition and compare independent HM RTTI metadata."""
    rtti, _ = hm_rtti(parts)
    library = {re.sub(r"^\d+", "", rtti["records"][offset]["name"]): offset
               for offset in rtti["direct_cdnn_layer_types"]}
    models, anchors = {}, {}
    for name in MODELS:
        model = parse_cdnn(parts[name])
        model["partition"] = identity["segments"][name]
        model["layer_class_candidates"] = {
            op: [{"name": candidate, "hm_d_ddr_type_offset": library[candidate]} for candidate in candidates]
            for op, candidates in LAYER_CLASSES.items()
        }
        model["class_binding_evidence"] = "RTTI names and operator structure; exact factory dispatch UNKNOWN"
        model["mutable_weight_pointers"] = "UNKNOWN"
        proposals = [layer for layer in model["layers"] if layer["type_id"] == 24]
        model["head_order"] = [{"foreground_slot": slot, "label": model["class_slots"][slot],
                                "proposal_layer": layer["index"], "evidence": "SERIALIZED_ORDER"}
                               for slot, layer in enumerate(proposals, 1)]
        models[name] = model

        # Search all descriptor payloads for bounded samples of independently
        # placed coefficient spans. Only offsets and hit counts leave memory.
        candidates = [layer for layer in model["layers"] if "weight" in layer.get("parameters", {})]
        offsets = {
            "graph_header": model["graph_offset"],
            "first_weight": candidates[0]["parameters"]["weight"]["offset"],
            "largest_weight": max(candidates, key=lambda row: row["parameters"]["weight"]["bytes"])
            ["parameters"]["weight"]["offset"],
            "last_weight": candidates[-1]["parameters"]["weight"]["offset"],
            "proposal_parameters": proposals[0]["parameters"]["proposal_parameters"]["offset"],
        }
        probes = {}
        for label, offset in offsets.items():
            signature = parts[name][offset:offset+64]
            counts = {part: data.count(signature) for part, data in parts.items() if signature in data}
            require(counts.get(name, 0) > 0, "CDNN source signature missing")
            probes[label] = {"segment_offset": offset, "bytes": len(signature), "partitions_with_hits": counts}
        anchors[name] = probes
    return {"schema": 1, "evidence": "OFFLINE_VERIFIED", "member_sha256": identity["member_sha256"],
            "tensor_axis_order": ["N", "C", "H", "W"], "parameter_offsets": "partition-relative bytes",
            "models": models, "parameter_signatures": anchors,
            "source_partition_scan": len(parts),
            "hm_ddr_runtime": {"base": HM_DATA_BASE, "rtti_classes": len(rtti["classes"]),
                               "rtti_copy_stride": rtti["copy_stride"], "layer_type_records": library}}


def relative_candidate(halfwords, offset):
    """Decode only the signed field shared by the 494/495 and D2 variants."""
    require(offset % 2 == 0 and 0 <= offset <= 2*len(halfwords)-4, "invalid relative field offset")
    at = offset//2
    word = coproc.microcode_word(halfwords, at)
    family = word >> 21
    require((family & 0x5FF) in (0x494, 0x495), "unrecognized relative field family")
    low = (word >> 7) & 0x3FFF
    displacement = 2*coproc.signed(low, 14)
    suffix = halfwords[at+2] if at+2 < len(halfwords) else None
    extended = None
    if family & 0x200 and suffix is not None and suffix & 0xFC00 == 0x3800:
        extended = offset + 2*coproc.signed(((suffix & 0x3FF) << 14) | low, 24)
    return {"site": offset, "family": family, "word": word, "low7": word & 127,
            "displacement_bytes": displacement, "site_relative_target": offset+displacement,
            "pc_plus_4_target": offset+4+displacement, "pc_plus_8_target": offset+8+displacement,
            "suffix_extended_target_candidate": extended}


def copy_loop_pc(halfwords, start):
    """Use the two independent byte-copy paths to score the branch PC origin."""
    require(start % 2 == 0 and 0 <= start <= 2*len(halfwords)-0x5A, "truncated copy motif")
    start_index = start//2
    require(tuple(halfwords[start_index:start_index+6]) == (0xA802, 0x0C82, 0xE83A, 0xE042, 0x3E02, 0x3CC0),
            "unrecognized copy motif header")
    first_back = relative_candidate(halfwords, start+0x2C)
    second_test = start+0x3A
    if first_back["suffix_extended_target_candidate"] is not None:
        second_test += 2
    second_back = second_test+0x16
    back = relative_candidate(halfwords, second_back)
    second_head = second_test-0xA
    comparison_words = [coproc.microcode_word(halfwords, p//2) for p in (start+0xC, second_head)]
    require(comparison_words == [0xE81B0222, 0xE81B0224], "unrecognized control-flow copy targets")
    forward = relative_candidate(halfwords, start+0x16)
    skip_second = relative_candidate(halfwords, second_test)
    fallthrough = second_back+(6 if back["suffix_extended_target_candidate"] is not None else 4)
    expected = [second_head, start+0xC, fallthrough, second_head]
    branches = [forward, first_back, skip_second, back]
    scores = {bias: sum(row["site_relative_target"]+bias == goal
                        for row, goal in zip(branches, expected, strict=True)) for bias in (0, 2, 4, 6, 8)}
    return {"offset": start, "target_offsets": expected, "branches": branches, "matches_by_bias": scores}


def absolute_call_target(halfwords, index):
    """Accept the independently anchored F8FF/B/49B (8 B) address form."""
    require(0 <= index <= len(halfwords)-4 and halfwords[index] == 0xF8FF,
            "truncated or unrecognized call prefix")
    word = coproc.microcode_word(halfwords, index+2)
    require(word >> 21 == 0x49B, "unrecognized absolute call family")
    extension = halfwords[index+1]
    require(0 <= extension < 0x10000, "invalid absolute call high field")
    return 0x80000000 | (extension << 15) | (((word >> 7) & 0x3FFF) << 1)


def narrow_entry_controls(halfwords, rtti, xm4):
    entries = rtti["code_entries"]
    indirect_targets = [va-rtti["code_base"] for va in xm4["calls_49b"]["targets"]]
    widths = {width: dict(Counter(offset % width for offset in entries)) for width in (2, 4, 8, 16)}
    require(all(0 <= offset < 2*len(halfwords) and offset % 2 == 0 for offset in (*entries, *indirect_targets)),
            "out-of-range XM4 entry control")
    prologues = {offset//2 for offset in entries if halfwords[offset//2:offset//2+2] == (0xC401, 0x049B)}
    interiors = [i+1 for i in prologues]
    # Two cohorts avoid using the constant C401 prologue itself as a stop-bit classifier.
    starts = [offset//2 for offset in entries if offset//2 not in prologues]
    separated = []
    for relative in (-1, 0):
        positive = [halfwords[i+relative] for i in starts if i+relative >= 0]
        negative = [halfwords[i+relative] for i in interiors]
        require(positive and negative, "missing XM4 stop-bit comparison cohort")
        for bit in range(16):
            a, b = {value >> bit & 1 for value in positive}, {value >> bit & 1 for value in negative}
            if len(a) == len(b) == 1 and a != b:
                separated.append({"relative_halfword": relative, "bit": bit, "boundary_bit": next(iter(a))})
    return {"vtable_entries": len(entries), "call_targets": len(indirect_targets),
            "entry_counts_by_phase": widths, "six_byte_methods": len(xm4["six_byte_entries"]),
            "six_byte_methods_ending_3c10": xm4["returns_3c10"],
            "stop_bit_cohorts": [len(starts), len(interiors)], "perfect_single_bit_separators": separated,
            "issue_packet_width": "UNKNOWN", "stop_bit": "UNKNOWN"}


def xm4_audit(parts):
    rtti, extent = hm_rtti(parts)
    code = parts["hm_c_ddr"]
    halves = coproc.decode_shared_microcode(code)
    xm4 = coproc.xm4_kernel_evidence(code, rtti, extent)
    shared = coproc.shared_microcode_evidence(parts)
    trials = {}
    short_entries = {}
    for name in MICROCODE:
        logical = coproc.decode_shared_microcode(parts[name])
        startup = relative_candidate(logical, 0)
        short_entries[name] = {**startup, "entry_marker": list(logical[0x180:0x184])}
        loops = shared["copy_loops"][name]
        trials[name] = [copy_loop_pc(logical, loop["offset"]) for loop in loops]
        for row in trials[name]:
            require(row["matches_by_bias"][0] == 4, "copy motifs disagree on the relative field origin")

    hm = coproc.decode_shared_microcode(parts["hm_c_prog"])
    # The short HM program has one 49B form which enters the separate DDR image.
    call = absolute_call_target(hm, 0x822//2)
    target = call-HM_CODE_BASE
    require(0 <= target < extent-4 and halves[target//2:target//2+2] == (0xC401, 0x049B),
            "short HM call no longer lands on the DDR entry marker")
    vector = relative_candidate(hm, 0x44)
    require(hm[0x20:0x22] == (0xF8FF, 0x084D), "unexpected HM vector prefix")
    vector_control = 0x80000000 | (hm[0x21] << 15) | (((vector["word"] >> 7) & 0x3FFF) << 1)
    return {
        "evidence": "OFFLINE_VERIFIED",
        "storage_halfword_xor": shared["halfword_index_xor"],
        "rc_nr_signatures": shared["signatures"],
        "overlapping_opcode_families": shared["opcode_families"],
        "branch_495_scans": shared["branches"],
        "copy_data_evidence": {"matched_with_nonzero_data": shared["equal_copy_intervals"],
                               "nonempty_intervals": shared["nonempty_copy_intervals"],
                               "segments": shared["copy_loops"]},
        "short_relative_field_tests": trials, "startup_entries": short_entries,
        "xm4_virtual_methods": {"slots": xm4["kernel_count"], "layout_scores": xm4["self_rebuild_by_xor"],
                                "stack_adjustment_pairs": xm4["stack_pairs"], "kernels": xm4["kernels"]},
        "entry_and_stop_controls": narrow_entry_controls(halves, rtti, xm4),
        "ddr_call_field": xm4["calls_49b"],
        "hm_program_to_ddr": {"prefix_offset": 0x822, "target_va": call, "target_ddr_offset": target},
        "hm_vector": {"prefix_offset": 0x40, "prefix_halfwords": list(hm[0x20:0x22]),
                      "unextended_counterfactuals": vector, "extended_target": "UNKNOWN",
                      "49b_field_control": {"computed_va": vector_control,
                                            "has_call_or_vtable_anchor": vector_control in xm4["calls_49b"]["targets"]
                                            or vector_control-HM_CODE_BASE in rtti["code_entries"]}},
        "unresolved": ["complete instruction grammar", "hardware PC/packet boundary",
                       "condition-code enumeration", "link/return side effects", "emitted packet stop bits"],
    }


def movw_movt(data, addresses):
    """Search adjacent, same-register T32/A32 split immediates and lone MOVT upper fields."""
    upper = {value >> 16 for value in addresses}
    pairs = []
    moves = [{"site": row["site"], "mode": "T32", "register": row["register"], "high16": row["high16"]}
             for row in coproc.movt_seed_sites(data, addresses)]
    for row in moves:
        site = row["site"]
        if site < 4:
            continue
        hi, lo = struct.unpack_from("<HH", data, site-4)
        if hi & 0xFBF0 != 0xF240 or lo & 0x8000 or (lo >> 8 & 15) != row["register"]:
            continue
        low = (hi & 15) << 12 | (hi & 0x400) << 1 | (lo & 0x7000) >> 4 | lo & 0xFF
        value = (row["high16"] << 16) | low
        if value in addresses or value >> 16 in (0x7B18, 0x7C15, 0x7C16):
            pairs.append({"site": site-4, "mode": "T32", "value": value, "register": row["register"]})

    for match in re.finditer(rb"[\x40-\x4f][\x03\x13\x23\x33\x43\x53\x63\x73\x83\x93\xa3\xb3\xc3\xd3\xe3]", data):
        site = match.start()-2
        if site < 0 or site % 4:
            continue
        insn = stock.word(data, site)
        high = (insn >> 4 & 0xF000) | (insn & 0xFFF)
        reg = insn >> 12 & 15
        if high not in upper:
            continue
        moves.append({"site": site, "mode": "A32", "register": reg, "high16": high})
        if site < 4:
            continue
        prev = stock.word(data, site-4)
        if prev & 0x0FF00000 != 0x03000000 or (prev ^ insn) & 0xF000F000:
            continue
        value = (high << 16) | (prev >> 4 & 0xF000) | (prev & 0xFFF)
        if value in addresses or value >> 16 in (0x7B18, 0x7C15, 0x7C16):
            pairs.append({"site": site-4, "mode": "A32", "value": value, "register": reg})
    return pairs, moves


def host_reference_scan(data, base, addresses, routines):
    """Inventory defined encodings over the entire segment, including data and fill."""
    exact = {value: list(coproc.word_offsets(data, value)) for value in sorted(addresses)}
    pointers = {address: list(coproc.word_offsets(data, address))
                for target in sorted(routines) for address in (target, target | 1)}
    pools = {offset: value for value, offsets in exact.items() for offset in offsets}
    pools.update((offset, value) for value, offsets in pointers.items() for offset in offsets)
    window_words = {"7b18": [], "7c15": [], "7c16": []}
    for match in re.finditer(rb"[\x7b\x7c]", data[3::4]):
        offset = 4*match.start()
        value = stock.word(data, offset)
        category = f"{value >> 16:04x}"
        if category in window_words:
            window_words[category].append([offset, value])
            pools[offset] = value
    uses = [{"site": site, "pool": offset, "mode": isa, "value": pools[offset]}
            for site, offset, isa in coproc.pc_literal_encodings(data) if offset in pools]
    mov_pairs, movt = movw_movt(data, addresses | {0x7C150000, 0x7C160000})
    adr_targets = {target | bit for target in routines for bit in (0, 1)}
    # Include aliases/descriptor pools referenced as addresses, in addition to LDR values.
    adr_targets.update(base+offset for offset in pools if offset % 4 == 0)
    return {
        "bytes": len(data), "link_start": base, "non_ff_extent": len(data.rstrip(b"\xff")),
        "candidate_starts": {"bytewise_le32": max(0, len(data)-3), "t16": len(data)//2,
                             "t32": max(0, len(data)//2-1), "a32": len(data)//4},
        "word_offsets": exact, "window_aligned_words": window_words, "literal_uses": uses,
        "split_immediate_pairs": mov_pairs, "movt_upper16_candidates": movt,
        "function_pointer_words": pointers, "address_formation_candidates": coproc.adr_references(data, base, adr_targets),
        "direct_transfer_candidates": coproc.direct_edges(data, base, routines),
        "immediate_add_sub_candidates": coproc.ipu_immediate_candidates(data)["add_sub_counts"],
    }


def ipu_source_tables(data, aliases, locations):
    sizes = (0x40000, 0x10000)
    forms = (
        ("p14", 4, locations, sizes),
        ("source_alias", 4, aliases, sizes),
        ("storage_sector", 4, tuple((a-0x40000000)//512 for a in aliases), (512, 128)),
        ("p14_high16", 2, tuple(a >> 16 for a in locations), (4, 1)),
        ("source_alias_high16", 2, tuple(a >> 16 for a in aliases), (4, 1)),
        ("relative_high16", 2, (2, 6), (4, 1)),
    )
    return {name: coproc.ipu_table_shapes(data, width, sources, lengths)
            for name, width, sources, lengths in forms}


def hm_models_and_storage(parts, inventory, bodies, original_bindings):
    """Recompute the two model load gates and the shared media request descriptor."""
    program, base = parts["program"], HOST_BASES["program"]
    model_rows = bodies["program"]
    storage_targets = {0x277B8C, 0x60F5E6, 0xFFB184}
    reads = {}
    for name, intervals in {
        "program": ((0x392604, 0x392624), (0x431370, 0x4313A2), (0x4DF64A, 0x4DF70C)),
        "postboot3": ((0x16010, 0x16076),),
    }.items():
        reads[name] = {}
        for a, z in intervals:
            reads[name].update(coproc.loader_arguments(parts[name], bodies[name], HOST_BASES[name],
                                                        a, z, storage_targets))
    result = {}
    model_context = stock.thumb_literal(program, 0x4DF66E)
    magic = stock.thumb_literal(program, 0x4DF6A6)
    require(magic == int.from_bytes(b"CDNN", "little"), "missing HM magic")
    for name, site, cmp, valid_offset, buffer_offset, mode_offset in (
        ("hm_d_nw", 0x4DF6C2, 0x4DF6D0, 3, 16, 0x4DF6AE),
        ("hm_d_nw_sng", 0x4DF6EE, 0x4DF6FC, 4, 20, 0x4DF6DA),
    ):
        read = reads["program"][site]
        source, = read["r0"]
        size, = read["r2"]
        count = coproc.imm(model_rows, cmp, "cmp", "r0")
        coproc.verify_arm_operands(model_rows, [
            (mode_offset, "ldr", f"r4, [r5, #{buffer_offset}]"),
            (site-2, "ldr", f"r1, [r5, #{buffer_offset}]"),
            (cmp-2, "ldrh", "r0, [r4, #16]"),
        ])
        require((source, size, count) == (inventory[name]["p14"]+SOURCE_DELTA, inventory[name]["size"],
                                          struct.unpack_from("<H", parts[name], 0x10)[0]),
                "HM model load does not match the named partition")
        result[name] = {"host": "program", "caller_offset": site, "source_load_offset": site-6,
                        "source_alias": source, "descriptor_delta": source-inventory[name]["p14"], "bytes": size,
                        "destination_pointer_field": buffer_offset, "valid_flag_offset": valid_offset,
                        "foreground_count": count}
    allocate, _ = coproc.checked_host_span(program, base, 0x4DF51C, 0x4DF568)
    coproc.verify_arm_operands(allocate, [
        (0x4DF522, "str", "r0, [r5, #8]"), (0x4DF52A, "str", "r0, [r5, #12]"),
        (0x4DF54C, "str", "r0, [r5, #16]"), (0x4DF564, "str", "r0, [r5, #20]"),
    ])
    require(stock.thumb_literal(program, 0x4DF51C) == HM_CODE_BASE
            and stock.thumb_literal(program, 0x4DF526) == HM_DATA_BASE, "HM DDR address mismatch")
    coproc.verify_arm_operands(model_rows, [
        (0x4DF6A0, "ldrb", "r0, [r5, #3]"), (0x4DF6D4, "strb", "r6, [r5, #3]"),
        (0x4DF6D6, "ldrb", "r0, [r5, #4]"), (0x4DF706, "strb", "r6, [r5, #4]"),
        (0x4DF6B6, "ldr", "r0, [r4, #0]"), (0x4DF6E2, "ldr", "r0, [r4, #0]"),
    ])

    reader = coproc.checked_operands(program, 0x147A80, 0x147ACC, [
        (0x147A8C, "sub.w", "r6, r0, #1073741824"),
        (0x147AC8, "lsrs", "r0, r6, #9"),
    ])
    descriptor_rows, _ = coproc.checked_host_span(program, base, 0x147534, 0x147568)
    checks = [
        (0x147538, "movs", "r1, #32"),
        (0x14753C, "strb.w", "r1, [r9, #12]"),
        (0x147540, "strd", "r7, fp, [r9]"),
        (0x14755C, "add.w", "r1, r4, r1, lsl #9"),
        (0x147560, "str.w", "r1, [r9, #8]"),
        (0x147564, "bl", "0x266af2"),
    ]
    coproc.verify_arm_operands(descriptor_rows, checks)
    op, operands, _ = descriptor_rows[0x147534]
    request = coproc.loaded_literal(program, 0x147534, op, operands)
    require(request is not None and request["value"] == 0x0291D144, "unexpected storage request backing")
    nand = coproc.checked_operands(program, 0x136B80, 0x136B9A, [
        (0x136B80, "bl", "0x135f46"), (0x136B8E, "str", "r0, [r5, #0]"),
        (0x136B96, "str", "r0, [r5, #4]"),
    ])
    nand.extend(coproc.checked_operands(program, 0x13612A, 0x136154, [
        (0x13612A, "movs", "r0, #48"), (0x13612C, "strh", "r0, [r7, #24]"),
        (0x13612E, "movs", "r0, #0"), (0x136134, "strh", "r0, [r7, #16]"),
        (0x136140, "bl", "0x13408c"),
    ]))
    require(stock.thumb_literal(program, 0x135F56) == request["value"], "NAND request descriptor mismatch")
    return {"observed_bindings": {**original_bindings["observed"], **result}, "read_arguments": reads,
            "model_loads": result, "model_context": model_context,
            "model_magic": "CDNN", "model_size_field_limit": coproc.imm(model_rows, 0x4DF6A8, "mov.w", "r8"),
            "hm_ddr_storage_reads": {"code_bytes": reads["program"][0x4DF684]["r2"][0],
                                     "data_read_bytes": reads["program"][0x4DF69A]["r2"][0]},
            "storage_reader": {"source_base": 0x40000000, "sector_bytes": 512,
                               "window_end": stock.thumb_literal(program, 0x147A9E),
                               "argument_steps": reader, "request_steps": checks, "request_va": request["value"],
                               "request_fields": {"sector_count": 0, "sector_index": 4,
                                                  "destination": 8, "operation_byte": 12, "mode_byte": 16},
                               "nand_controller_base": stock.thumb_literal(program, 0x135FB4),
                               "nand_dispatch_anchors": nand}}


def window_7c16_paths(program):
    """Verify a TBB dispatch and the read/modify/poll chains behind two cases."""
    base, site = HOST_BASES["program"], 0x28103A
    dispatch, _ = coproc.checked_host_span(program, base, 0x281034, site+4)
    coproc.verify_arm_operands(dispatch, [(0x28103A, "tbb", "[pc, r4]")])
    mmio = stock.thumb_literal(program, 0x281034)
    require(mmio == 0x7C160000, "unexpected 7C16 control base")
    cases, table = [], site+4
    for offset in (0xC0, 0x120):
        slot = len(cases)
        pc = table+2*program[table+slot]
        rows, _ = coproc.checked_host_span(program, base, pc, pc+28)
        coproc.verify_arm_operands(rows, [
            (pc, "ldr.w", f"r2, [r0, #{offset}]"), (pc+4, "orr.w", "r2, r2, #1"),
            (pc+8, "str.w", f"r2, [r0, #{offset}]"),
            (pc+12, "ldr.w", f"r2, [r0, #{offset}]"), (pc+16, "lsls", "r2, r2, #27"),
            (pc+18, "bpl.n", f"{base+pc+12:#x}"),
            (pc+20, "ldr.w", f"r2, [r0, #{offset}]"), (pc+24, "lsls", "r2, r2, #23"),
            (pc+26, "bpl.n", f"{base+pc+20:#x}"),
        ])
        cases.append({"index": slot, "target_offset": pc, "register": mmio+offset, "set_bit": 0,
                      "wait_for_bits": [4, 8]})
    clear = coproc.checked_operands(program, 0x281940, 0x28197E, [
        (0x28194A, "str.w", "r1, [r0, #268]"), (0x28196A, "str.w", "r1, [r0, #272]"),
        (0x281946, "bic.w", "r1, r1, #1"), (0x281966, "bic.w", "r1, r1, #1"),
    ])
    require(stock.thumb_literal(program, 0x281940) == mmio, "unexpected 7C16 clear path")
    return {"evidence": "DISASM_VERIFIED", "dispatch_offset": site, "case_count": 32,
            "case_targets": [table+2*v for v in program[table:table+32]],
            "verified_cases": cases, "clear_anchors": clear, "clear_bit0_registers": [mmio+0x10C, mmio+0x110],
            "dmp_base": stock.thumb_literal(program, 0x2393BC), "component_identity": "UNKNOWN"}


def window_7c15_paths(data):
    """Reconstruct postboot3 A32 MMIO addresses, including negative register offsets."""
    pairs, _ = movw_movt(data, {0x7C150000})
    mmio = {row["site"]: row["value"] for row in pairs if row["mode"] == "A32"}
    checks = (
        (0x1471FC, 0x147218, [(0x147204, "mov", "r3, #1"), (0x147208, "str", "r3, [r2, #-2047]"),
                              (0x14720C, "mov", "r1, r3"), (0x147210, "mov", "r2, #0"),
                              (0x147214, "bl", "0x146f54")]),
        (0x146F30, 0x146F7C, [(0x146F40, "ldr", "ip, [r1]"), (0x146F44, "bic", "r0, ip, r0, lsl r3"),
                              (0x146F48, "orr", "r3, r0, r2, lsl r3"), (0x146F4C, "str", "r3, [r1]"),
                              (0x146F64, "str", "r3, [sp]"), (0x146F78, "bl", "0x146f30")]),
        (0x147490, 0x1474C4, [(0x147498, "ldr", "r2, [r3, #-2039]"), (0x1474A4, "ldr", "r3, [r3, #60]"),
                              (0x1474B0, "tst", "r2, #2"), (0x1474B8, "tst", "r3, #64")]),
        (0x147C50, 0x147C88, [(0x147C58, "ldr", "r1, [r3, #80]"), (0x147C5C, "ldr", "r0, [r3, #44]"),
                              (0x147C60, "ldr", "r2, [r3, #48]"), (0x147C64, "ldr", "r3, [r3, #52]"),
                              (0x147C68, "lsl", "r0, r0, #16"), (0x147C6C, "orr", "r0, r0, r1, lsl #24"),
                              (0x147C70, "orr", "r0, r0, r3"), (0x147C74, "orr", "r0, r0, r2, lsl #8"),
                              (0x147C80, "subhi", "r0, r0, #14")]),
        (0x147B78, 0x147BA4, [(0x147B80, "ldmdb", "r4, {r2, ip}"),
                              (0x147B90, "ldrb", "r1, [r0, r3]"), (0x147B94, "str", "r1, [r2], #4")]),
    )
    checked = []
    for start, end, anchors in checks:
        rows, _ = coproc.checked_host_span(data, 0, start, end, thumb=False)
        coproc.verify_arm_operands(rows, anchors)
        checked.extend(anchors)

    table_rows, _ = coproc.checked_host_span(data, 0, 0x147AA4, 0x147B30, thumb=False)
    regs, stack = {}, {}
    for pc, (op, args, _) in table_rows.items():
        if op == "movw":
            dst, value = args.split(", #")
            regs[dst] = int(value)
        elif op == "movt":
            dst, value = args.split(", #")
            regs[dst] |= int(value) << 16
            require(regs[dst] == mmio.get(pc-4), "7C15 table address assembly mismatch")
        elif op == "mov":
            dst, value = args.split(", #")
            regs[dst] = int(value)
        elif op == "str":
            match = re.fullmatch(r"(r\d+), \[sp, #(\d+)\]", args)
            require(match is not None and match[1] in regs, "invalid 7C15 table descriptor")
            stack[int(match[2])] = regs[match[1]]
        else:
            raise ValueError("unexpected 7C15 table descriptor instruction")
    transfers = [{"destination": stack[off], "stack_destination_offset": off, "elements": stack[off+4]}
                 for off in range(8, 96, 12)]
    return {
        "evidence": "DISASM_VERIFIED", "host": "postboot3",
        "register_setup": {"prewrite": [mmio[0x1471FC]-2047, 1],
                           "bit0_submit": [mmio[0x146F68], 1], "call_offset": 0x147214},
        "completion_tests": [[mmio[0x147490]-2039, 2], [mmio[0x14749C]+60, 64]],
        "result_length": {"registers_msb_to_lsb": [mmio[0x147C50]+v for v in (80, 44, 48, 52)],
                          "subtract_saturating": 14},
        "table_transfer": {"descriptors": transfers, "destination_stride": 4, "copy_type": "ARM byte load / word store"},
        "jpeg_driver_markers": {symbol: data.count(symbol.encode())
                                for symbol in ("VclCduJpegControlEnc", "VclCduJpegControlDec")},
        "anchors": checked,
    }


def relative_storage_routes(data):
    """Validate the request-based B3 routes whose source offset remains dynamic."""
    route_a = coproc.checked_operands(data, 0x24C4BE, 0x24C4D8, [
        (0x24C4BE, "ldrd", "r5, r0, [r4, #4]"), (0x24C4D0, "add", "r0, r2"),
        (0x24C4D4, "bl", "0xffc0b184"),
    ])
    route_b = coproc.checked_operands(data, 0x24C572, 0x24C596, [
        (0x24C572, "add", "r1, sp, #4"), (0x24C576, "bl", "0x24c536"),
        (0x24C57C, "ldrd", "r5, r0, [r4, #4]"), (0x24C58A, "ldr", "r2, [sp, #4]"),
        (0x24C58E, "add", "r0, r2"), (0x24C592, "bl", "0xffc0b184"),
    ])
    stores = coproc.checked_operands(data, 0x24C552, 0x24C568, [
        (0x24C558, "str", "r0, [r1, #0]"), (0x24C562, "str", "r3, [r1, #0]"),
    ])
    return [
        {"caller_offset": 0x24C4D4, "request_offset_field": 8, "checks": route_a,
         "source_bases": [stock.thumb_literal(data, 0x24C4CC)]},
        {"caller_offset": 0x24C592, "request_offset_field": 8, "checks": route_b+stores,
         "source_bases": [stock.thumb_literal(data, pc) for pc in (0x24C556, 0x24C542)]},
    ]


def host_audit(parts, identity):
    inventory = identity["segments"]
    components = {name: row for name, row in inventory.items()
                  if re.match(r"^(?:ipu|hm|rc|nr|hr|apu0|me|avc|hevc)(?:_|$)", name) or name == "usbcharge"}
    programs, bodies = coproc.host_bodies(parts)
    original_bindings = coproc.component_bindings(parts, inventory)
    require(original_bindings["alias_minus_descriptor"] == SOURCE_DELTA, "updated storage alias relation")
    traced = hm_models_and_storage(parts, inventory, bodies, original_bindings)

    addresses = {0x3EDC0000, 0x7B100000, 0x7B140000, 0x7B180000, 0x7C01F000,
                 0x7C150000, 0x7C156000, 0x7C157000, 0x7C160000, 0x7C168000}
    for row in components.values():
        addresses.update((row["p14"], row["p14"]+SOURCE_DELTA, row["bin_offset"], row["bin_offset"]-upd.BASE))
    routines = {0x277B8C, 0x277B66, 0x60F5E6, 0xFFB184, 0x5D62F4, 0x5D631A, 0x5D6350,
                0x572F20, 0x572F86, 0x626CC0, 0x626E2C, 0x26D6FAC}
    locations = tuple(inventory[name]["p14"] for name in ("ipu_data", "ipu_code"))
    aliases = tuple(value+SOURCE_DELTA for value in locations)
    scans = {}
    for host in HOSTS:
        data = parts[host]
        scan = host_reference_scan(data, HOST_BASES[host], addresses, routines)
        if host != "program":
            scan["load_header"] = stock.load_header(data, HOST_BASES[host])
        scan["ipu_table_forms"] = ipu_source_tables(data, aliases, locations)
        scan["ascii_and_utf16le_markers"] = {name: [data.count(name.encode()), data.count(name.encode("utf-16-le"))]
                                           for name in ("IPU", "ipu", "HandHeldModeSW", "AVC", "HEVC", "VclCdu")}
        scans[host] = scan
    access = coproc.host_accesses(parts, bodies)
    window = coproc.ipu_resource_and_window_chains(parts, inventory, scans, access)
    protocol = coproc.arm_shared_microcode_protocol(parts, window["window_submit"])

    bulk_rows, _ = coproc.checked_host_span(parts["program"], HOST_BASES["program"], 0x257886, 0x25789E)
    bulk = coproc.loader_arguments(parts["program"], bulk_rows, HOST_BASES["program"],
                                    0x257886, 0x25789E, routines)[0x257898]
    bulk_start, = bulk["r0"]
    bulk_size, = bulk["r2"]
    require(parts["program"][0x2578CC:0x2578CC+20] == b"LEICA-LENS-FILE-SOF:",
            "unexpected bulk directory tag")
    return {
        "evidence": "DISASM_VERIFIED",
        "inventory_count": len(inventory), "source_alias_delta": SOURCE_DELTA,
        "partitions": {name: {**row, "projected_source_alias": row["p14"]+SOURCE_DELTA}
                       for name, row in components.items()},
        "partition_search": {family: [name for name in inventory if name == family or name.startswith(family+"_")]
                             for family in ("ipu", "hm", "hm_w", "rc", "nr", "hr", "me", "avc", "hevc")},
        "host_scan_coverage": scans, "checked_function_spans": programs,
        "verified_load_paths": traced, "shared_submission": protocol,
        "other_window_7c15": window_7c15_paths(parts["postboot3"]),
        "other_window_7c16": window_7c16_paths(parts["program"]),
        "ipu": {"projected_sources": dict(zip(("ipu_data", "ipu_code"), aliases)),
                "media_sectors": [(a-0x40000000)//512 for a in aliases],
                "bulk_reader": {"caller_offset": 0x257898, "source_interval": [bulk_start, bulk_start+bulk_size],
                                "directory_tag_offset": 0x2578CC, "expected_directory_tag": "LEICA-LENS-FILE-SOF:",
                                "stock_source_segment": "usbcharge"},
                "resource_routes": {"fixed": window["resource_table"], "pseudo": window["pseudo_file_table"],
                                    "alternate": window["alternate_table"], "lens": window["lens_directory"]},
                "request_offset_routes": relative_storage_routes(parts["postboot3"]),
                "dedicated_runtime_entry": "UNKNOWN", "destination_7b180000": "UNKNOWN",
                "runtime_request_values": "UNKNOWN"},
    }


def summarize(result):
    lines = [f"MC892 V2.40 | SHA-256 校验 {result['firmware']['verified_segments']}/53 个分区"]
    if "cdnn" in result:
        for name, graph in result["cdnn"]["models"].items():
            lines.append(f"{name} | {graph['layer_count']} 层，{len(graph['edges'])} 条边，"
                         f"{graph['parameter_arena']['bytes']:,} B 参数，"
                         f"输入 {graph['layers'][0]['outputs_nchw'][0]}")
    if "xm4" in result:
        xm4 = result["xm4"]
        matches = sum(row["matches_by_bias"][0] for rows in xm4["short_relative_field_tests"].values() for row in rows)
        lines.append(f"XM4 | XOR{xm4['storage_halfword_xor']}，短分支自身原点 {matches} 条边，"
                     "包停止位与 HM 扩展向量目标 UNKNOWN")
    if "host" in result:
        host = result["host"]
        lines.append(f"宿主 | {len(host['host_scan_coverage'])} 段，"
                     f"{len(host['verified_load_paths']['observed_bindings'])} 个已绑定源，IPU 专用入口 UNKNOWN")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", nargs="?", type=Path, default=FIRMWARE)
    parser.add_argument("--section", choices=("all", "cdnn", "xm4", "host"), default="all")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--compact", action="store_true", help="emit compact CDNN registry for --section cdnn")
    args = parser.parse_args(argv)
    if args.compact and (args.section != "cdnn" or args.summary):
        parser.error("--compact requires --section cdnn with JSON output")
    try:
        parts, identity = load_firmware(args.firmware)
        result = {"firmware": identity}
        if args.section in ("all", "cdnn"):
            result["cdnn"] = cdnn_graphs(parts, identity)
        if args.section in ("all", "xm4"):
            result["xm4"] = xm4_audit(parts)
        if args.section in ("all", "host"):
            result["host"] = host_audit(parts, identity)
    except (BadZipFile, OSError, ProbeError, struct.error, ValueError) as exc:
        parser.exit(1, f"MC892 analysis failed: {exc}\n")
    if args.summary:
        print(summarize(result))
    elif args.compact:
        print(json.dumps(result["cdnn"], separators=(",", ":"), sort_keys=True, allow_nan=False))
    else:
        print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
