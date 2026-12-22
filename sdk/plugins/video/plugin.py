"""Join the verified video format, encoder and display-resource readouts."""
from collections import defaultdict
from itertools import product

from sdk.host.input import uint
from sdk.registry.verify import MEMBER_SHA256, require

RATE_LABEL = {"24000/1001": 23, "24": 24, "25": 25, "30000/1001": 29}
ALL_I_RASTERS = ((3328, 2496), (3840, 2160), (4096, 2160))
HDMI_RATES = {(5888, 3312): {24, 25, 30}, (4128, 2176): {24, 25, 30, 50, 60},
              (3536, 2656): {24, 25, 30, 50}}


def analyze(source):
    require(source["schema"] == 1 and source["firmware_sha256"] == MEMBER_SHA256
            and source["body_test"] == "NOT_RUN", "unexpected video evidence identity")
    require(source["table_counts"] == {"ui_attributes": 217, "formats": 216, "encoder_profiles": 284,
                                       "dispatch": 222}, "video table counts disagree")
    templates = source["templates"]
    require(set(templates) == {"ntsc", "mixed", "other_clock", "pal"}, "unexpected video templates")
    for name, count in (("ntsc", 29), ("mixed", 47), ("other_clock", 9), ("pal", 18)):
        qids = templates[name]["qids"]
        require(len(qids) == len(set(qids)) == count and all(uint(q, 221) for q in qids),
                "invalid video template QIDs")
    require(len(set().union(*(row["qids"] for row in templates.values()))) == 57,
            "unexpected combined video template coverage")
    remote = source["remote_quality_values"]
    require(len(remote) == len(set(remote)) == 56 and all(isinstance(v, str) for v in remote),
            "invalid remote quality list")
    remote_hits = [v for v in remote if "400mbps" in v.lower()]

    rows = {}
    rate_grid = set()
    for record in source["encoder_rows"]:
        p, index = record["profile"], record["profile_index"]
        w, h, cadence = p["coded_width"], p["coded_height"], p["cadence"]
        require(uint(index, 283) and index not in rows and p["offset"] == 0x675F50 + 116 * index
                and (w, h) == (record["width"], record["height"])
                and (w, h) in ALL_I_RASTERS and cadence in RATE_LABEL
                and record["rate_label"] == RATE_LABEL[cadence]
                and (record["codec"], record["sampling_label"], record["structure"], record["mbps"]) ==
                ("H264", "422", "Intra", 400)
                and (p["family_code"], p["rate_field_bps"], p["codec"]) == (2, 400_000_000, "H.264"),
                "invalid ALL-I encoder row")
        rows[index] = record
        rate_grid.add(((w, h), cadence))
    require(len(rows) == 12 and rate_grid == set(product(ALL_I_RASTERS, RATE_LABEL)),
            "incomplete ALL-I encoder raster coverage")

    found = []
    for row in source["all_i_qids"]:
        q, f = row["qid"], row["format"]
        ui, indices = row["ui"], f["profile_indices"]
        require(uint(q, 221) and q == ui["qid"] and ui["mbps"] == 400 and ui["container_code"] in (5, 6)
                and type(f["id"]) is int and f["bps"] == 400_000_000 and f["coding_code"] == 1
                and f["sampling"] == "4:2:2" and f["bits"] == 10
                and len(indices) == 2 and all(uint(i, 283) and i in rows for i in indices)
                and len({(rows[i]["width"], rows[i]["height"]) for i in indices}) == 1,
                "invalid ALL-I QID-to-encoder binding")
        members = [name for name, table in templates.items() if q in table["qids"]]
        found.append(dict(row, ui_container={5: "MP4", 6: "MOV"}[ui["container_code"]],
                          template_membership=members, in_any_menu_template=bool(members)))
    require(len(found) == len({r["qid"] for r in found}) == len({r["format"]["id"] for r in found}) == 18
            and {i for r in found for i in r["format"]["profile_indices"]} == rows.keys(),
            "incomplete ALL-I QID coverage")

    hdmi = source["hdmi_raw"]
    raster = hdmi["raster_geometry"]
    require(raster["columns"] == 7 and raster["offset"] == 0xBAD4D0
            and raster["end_offset"] == 0xBAD690 and len(raster["entries"]) == 56
            and tuple(hdmi["diagnostic_field_offsets"]) == (0x24, 0x28),
            "invalid HDMI raster table layout")
    positions = defaultdict(list)
    for i, entry in enumerate(raster["entries"]):
        group, col = divmod(i, 7)
        require((entry["group"], entry["column"], entry["offset"]) ==
                (group, col, raster["offset"] + i * 8), "invalid HDMI raster table index")
        positions[entry["width"], entry["height"]].append([group, col])
    rates = defaultdict(set)
    for label in hdmi["labels"]:
        key = label["width"], label["height"]
        require(key in HDMI_RATES and label["bits"] is None and label["sampling_label"] is None
                and key in positions and label["text"] == f'{key[0]}x{key[1]},{label["fps"]}p',
                "invalid HDMI display resource")
        rates[key].add(int(label["fps"]))
    require(rates == HDMI_RATES and len(hdmi["labels"]) == 12
            and tuple(hdmi["raw_label_offsets"]) == (0x26B124,), "incomplete HDMI RAW resource coverage")

    return {"body_test": "NOT_RUN", "evidence": "STATIC_FIRMWARE_TABLES",
            "table_counts": source["table_counts"], "menu_templates": templates, "all_i_400m_qids": found,
            "all_i_template_hits": sum(r["in_any_menu_template"] for r in found),
            "all_i_encoder_rows": list(rows.values()), "remote_400m_values": remote_hits,
            "remote_quality_count": len(remote),
            "hdmi_raw": {"display_labels": hdmi["labels"], "diagnostic_field_offsets": hdmi["diagnostic_field_offsets"],
                         "rasters": [dict(width=w, height=h, nominal_fps=sorted(rate),
                                          geometry_indices=positions[w, h]) for (w, h), rate in rates.items()],
                         "qid_to_wire_pixels": "UNKNOWN", "body_test": "NOT_RUN"}}


def init(source):
    return {"source": source}


def tick(state, _):
    state["report"] = analyze(state["source"])


def render(state):
    return state["report"]


def deinit(state):
    state.clear()
