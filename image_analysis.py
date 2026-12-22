"""Measure RGB image code values or a calibrated, linear grayscale step wedge."""

import argparse
from io import BytesIO
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps


def analyze_wedge(path, patches, first_ev, step_ev, black, white, threshold):
    with Image.open(path) as image:
        if image.mode not in {"L", "I", "I;16", "I;16B", "I;16L", "I;16N"}:
            raise ValueError("wedge requires grayscale intensity samples")
        pixels = np.asarray(image)
    if pixels.ndim != 2 or pixels.dtype.kind not in "ui":
        raise ValueError("wedge requires an integer, linear, single-channel image")
    height, width = pixels.shape
    if patches < 2 or width < 4 * patches or height < 4:
        raise ValueError("need at least two patches, four pixels wide each and four pixels high")
    if not all(map(math.isfinite, [first_ev, step_ev, black, white, threshold])):
        raise ValueError("calibration inputs must be finite")
    if step_ev <= 0 or threshold <= 0 or not 0 <= black < white <= np.iinfo(pixels.dtype).max:
        raise ValueError("invalid EV step, SNR threshold, black level or white level")
    rows, run, longest = [], [], []
    edges = np.linspace(0, width, patches + 1, dtype=int)
    for i, (left, right) in enumerate(zip(edges[:-1], edges[1:])):
        trim = (right - left) // 4
        roi = pixels[height // 4:height - height // 4, left + trim:right - trim]
        mean, noise = float(roi.mean()), float(roi.std())
        clipped = float(np.mean(roi >= white))
        snr = (mean - black) / noise if noise > 0 else None
        ev = first_ev + i * step_ev
        usable = clipped == 0 and snr is not None and snr >= threshold
        rows.append(dict(ev=ev, mean=mean, noise_sd=noise, snr=snr,
                         clipped_fraction=clipped, usable=usable))
        if usable:
            run.append(ev)
            if len(run) > len(longest):
                longest = run.copy()
        else:
            run = []
    return dict(file=path.name, black=black, white=white, snr_threshold=threshold,
                first_clipped_ev=next((r["ev"] for r in rows if r["clipped_fraction"]), None),
                usable_centres_ev=[longest[0], longest[-1]] if longest else [],
                span_ev=longest[-1] - longest[0] if longest else None, patches=rows)


def synthesize(path):
    # 14 one-stop patches, a 12-bit linear signal in a 16-bit PNG, balanced ±4-code noise.
    noise = np.tile([-4, 4], (32, 16))
    patches = [np.clip(64 + 4096 * 2.0 ** ev + noise, 0, 4095) for ev in range(-12, 2)]
    encoded = BytesIO()
    Image.fromarray(np.hstack(patches).astype(np.uint16)).save(encoded, format="PNG")
    contents = encoded.getvalue()
    if path.exists():
        if path.read_bytes() != contents:
            raise ValueError("existing PNG differs from the synthetic chart; choose a new output path")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as output:
        output.write(contents)


def scopes(path, output, roi):
    if path.resolve() == output.resolve() or (output.exists() and output.samefile(path)):
        raise ValueError("choose a separate output PNG to preserve the source")
    if output.suffix.lower() != ".png":
        raise ValueError("scope output must be a PNG")
    with Image.open(path) as image:
        if image.mode != "RGB":
            raise ValueError("scopes expects an 8-bit RGB image, with display encoding already applied")
        exif = image.getexif()
        camera = exif.get(272)
        settings = exif.get_ifd(0x8769)
        img = ImageOps.exif_transpose(image)
        if roi:
            x, y, w, h = roi
            if min(x, y) < 0 or min(w, h) <= 0 or x + w > img.width or y + h > img.height:
                raise ValueError("ROI must be inside the oriented image")
            img = img.crop((x, y, x + w, y + h))
        histogram = np.array(img.histogram()).reshape(3, 256)
        luma = img.convert("L", (.2126, .7152, .0722, 0))
        levels = luma.histogram()
        thumb = ImageOps.contain(img, (400, 244))
    small = np.asarray(thumb.convert("L", (.2126, .7152, .0722, 0)))
    sample = np.asarray(thumb).copy()
    high = small >= 242
    y, x = np.indices(high.shape)
    sample[high & ((x + y) % 8 < 4)] = [255, 0, 255]
    false_colors = np.array([[18, 30, 120], [44, 110, 166], [45, 147, 77],
                             [222, 144, 39], [235, 45, 52]], dtype=np.uint8)
    false = false_colors[np.digitize(small, [13, 64, 192, 242])]
    density = np.zeros((256, thumb.width), dtype=int)
    np.add.at(density, (255 - small, x), 1)
    wave = (255 * np.log1p(density) / np.log1p(density.max())).astype(np.uint8)
    hist = Image.new("RGB", (400, 244))
    draw = ImageDraw.Draw(hist)
    scale = 238 / np.log1p(histogram.max())
    for channel, color in zip(histogram, ("#f87171", "#4ade80", "#60a5fa")):
        draw.line([(i * 399 / 255, 242 - np.log1p(v) * scale) for i, v in enumerate(channel)], fill=color)
    sheet = Image.new("RGB", (824, 560), "#202328")
    draw = ImageDraw.Draw(sheet)
    panels = [(Image.fromarray(wave), "Waveform | 0..255 display luma"),
              (hist, "RGB histogram | log count"), (Image.fromarray(sample), "Zebra | Y' >= 242"),
              (Image.fromarray(false), "False color | cuts at 13 / 64 / 192 / 242")]
    for i, (panel, label) in enumerate(panels):
        left, top = 8 + i % 2 * 412, 8 + i // 2 * 280
        draw.text((left, top), label, fill="white")
        sheet.paste(ImageOps.contain(panel, (400, 244)), (left, top + 22))
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)
    return dict(file=path.name, model=camera, iso=settings.get(34855),
                exposure_s=str(settings.get(33434, "")), aperture=str(settings.get(33437, "")),
                focal_mm=str(settings.get(37386, "")), roi=roi, size=list(img.size),
                rgb_zero=histogram[:, 0].tolist(), rgb_255=histogram[:, 255].tolist(),
                luma_le_12=sum(levels[:13]), luma_ge_242=sum(levels[242:]), preview=str(output))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="task", required=True)
    demo = sub.add_parser("demo", help="generate the calibrated synthetic wedge and analyze it")
    demo.add_argument("file", type=Path, help="output PNG")
    wedge = sub.add_parser("wedge", help="equal-width patch centres, darkest on the left")
    wedge.add_argument("file", type=Path)
    wedge.add_argument("--patches", required=True, type=int)
    for flag in ["first-ev", "step-ev", "black", "white", "snr"]:
        wedge.add_argument("--" + flag, required=True, type=float)
    rgb = sub.add_parser("scopes")
    rgb.add_argument("file", type=Path)
    rgb.add_argument("--out", required=True, type=Path)
    rgb.add_argument("--roi", nargs=4, type=int, metavar=("X", "Y", "W", "H"))
    a = p.parse_args()
    try:
        if a.task == "scopes":
            result = scopes(a.file, a.out, a.roi)
        elif a.task == "demo":
            if a.file.suffix.lower() != ".png":
                raise ValueError("demo requires a PNG output")
            synthesize(a.file)
            result = analyze_wedge(a.file, 14, -12, 1, 64, 4095, 2)
            result["status"] = "SIMULATED"
        else:
            result = analyze_wedge(a.file, a.patches, a.first_ev, a.step_ev, a.black, a.white, a.snr)
    except (OSError, ValueError) as error:
        p.exit(1, f"{error}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
