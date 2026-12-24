# SPDX-License-Identifier: GPL-2.0-only
"""Bundle the offline viewer with a known simulated pair from tests/arm.py."""
import base64
import json
import hashlib

from build import HERE, OUT


def make_viewer():
    folder = HERE / "viewer"
    text = (folder / "index.html").read_text(encoding="utf-8")
    for mark, source in [("CSS", "theme.css"), ("PARSER", "sft.js"), ("APP", "app.js"), ("CARD", "card.js")]:
        data = (folder / source).read_text(encoding="utf-8")
        if "</script" in data.lower():
            raise ValueError("unexpected script end tag")
        text = text.replace("/* " + mark + " */", data)
    text = text.replace("FLASH_DIGEST", hashlib.sha256((OUT / "FLASH.S1P").read_bytes()).hexdigest())
    samples = [base64.b64encode((OUT / f"simulated-{tag}.SFT").read_bytes()).decode("ascii")
               for tag in "AB"]
    text = text.replace("/* SAMPLES */", json.dumps(samples))
    (OUT / "FLASH.html").write_text(text, encoding="utf-8", newline="\n")
    return text


if __name__ == "__main__":
    make_viewer()
