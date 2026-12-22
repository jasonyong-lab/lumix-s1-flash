"""Query documented DC-S1 recording modes by region, firmware and activation."""

import argparse
import json
from pathlib import Path


TABLE = Path(__file__).resolve().parent / "docs/video-modes.md"
MANUAL = "https://help.na.panasonic.com/wp-content/uploads/2024/02/DCS1_DVQP1869ZA_V09.00_ENG.pdf"
EU_MANUAL = ("https://tda.panasonic-europe-service.com/docs/1524932804-6011-C7F19B7195C945BD2DF58F09956583F4563558C9/"
             "tsn3/data/ALL/DCS1E/OI/1001495/dvqp1874za.pdf")
FIELDS = "id since sfu2 path area resolution aspect capture_fps file_fps sampling bits mbps codec reason pages".split()
VERSIONS = ("1.0", "1.1", "1.2", "1.3", "1.4", "1.5", "1.6", "1.7", "2.0", "2.1", "2.2", "2.3", "2.4")
REGIONS = ("NA", "EU")
SYSTEMS = ("NTSC", "PAL")
PATHS = ("card", "hdmi", "ninja", "assist")
AREAS = ("FULL", "APS-C", "P-P", "FULL缩窄")


def modes():
    rows = [line for line in TABLE.read_text(encoding="utf-8").splitlines() if line.startswith("|")]
    for line in rows[2:]:
        cells = [s.strip() for s in line.strip("|").split("|")]
        yield dict(zip(FIELDS, cells, strict=True))


def query_modes(firmware="2.4", sfu2=False, region="NA", system=None, mode=None, path=None, fps=None, area=None):
    """Return the CLI's result dictionary, with an empty list for no matches.

    Raise ValueError for invalid selectors or an unsupported NA PAL setting.
    """
    for name, value, choices in (("firmware", firmware, VERSIONS), ("region", region, REGIONS),
                                 ("system", system, (*SYSTEMS, None)), ("path", path, (*PATHS, None)),
                                 ("area", area, (*AREAS, None))):
        if value not in choices:
            raise ValueError(f"invalid {name}: {value!r}")
    system = system or ("NTSC" if region == "NA" else None)
    firmware_index = VERSIONS.index(firmware)
    if region == "NA" and system == "PAL" and firmware_index < VERSIONS.index("1.5"):
        raise ValueError("North American DC-S1 needs firmware 1.5 for PAL selection")
    chosen = []
    for row in modes():
        since = "1.0" if row["since"] == "基础" else row["since"]
        if VERSIONS.index(since) > firmware_index or (row["sfu2"] == "是" and not sfu2):
            continue
        if (mode and row["id"] != mode) or (path and row["path"] != path):
            continue
        if area and area not in row["area"].split("/"):
            continue
        pages = [v.removeprefix("EU") for v in row["pages"].split(",") if v.startswith("EU") == (region == "EU")]
        if not pages:
            continue
        rates = []
        for rate in row["capture_fps"].split("/"):
            stored = rate if row["file_fps"] == "同采集" else row["file_fps"]
            family = "PAL" if stored in {"25", "50"} else "NTSC"
            if (not system or system == family) and (not fps or fps == rate):
                rates.append({"capture": rate, "output": stored})
        if rates:
            card = {k: v for k, v in row.items() if k not in ("capture_fps", "file_fps", "pages")}
            card["fps"] = rates
            manual = EU_MANUAL if region == "EU" else MANUAL
            card["sources"] = [f"{manual}#page={page}" for page in pages]
            chosen.append(card)
    return {"model": "DC-S1", "region": region, "firmware": firmware,
            "sfu2_active": sfu2, "system": system, "status": "OFFICIAL", "modes": chosen}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--firmware", choices=VERSIONS, default="2.4")
    p.add_argument("--sfu2", action="store_true", help="body already has DMW-SFU2 activated")
    p.add_argument("--region", choices=REGIONS, default="NA", help="North American or European manual")
    p.add_argument("--system", choices=SYSTEMS, help="NA menu system, or optional EU frame-rate family filter")
    p.add_argument("--mode", help="exact mode ID from the table")
    p.add_argument("--path", choices=PATHS)
    p.add_argument("--fps", help="nominal capture fps, e.g. 24 or 180")
    p.add_argument("--area", choices=AREAS)
    try:
        result = query_modes(**vars(p.parse_args()))
    except ValueError as error:
        p.exit(1, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["modes"]:
        p.exit(1, "No documented mode matches these firmware, activation and recording conditions\n")


if __name__ == "__main__":
    main()
