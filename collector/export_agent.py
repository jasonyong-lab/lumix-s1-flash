# SPDX-License-Identifier: GPL-2.0-only
"""Private, read-only FLASH v1 snapshot. Python 3.12 standard library only."""
import argparse
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from contextlib import closing
from datetime import datetime, timezone

HEX = re.compile("[0-9a-f]{64}")
KEYS = "magic version header_size row_size session tag mapping pace_ms begin begin_ui end end_ui count flags dropped hz_hint build abi options reserved".split()
NOTE = """FLASH SFT1 / v1
manifest.json 保存每个回执 id（即原始字节 SHA-256）、首次拍摄条件 meta、UTC 首末接收时间、接收次数及文件头。
一次重复上传不会产生新样本，也不会更新首次条件。未知来源不能当作真机。synthetic=true 是演示包。
raw/<id>.SFT 是原始文件。events/<id>.csv 是逐事件无损数值展开。相同行号为同一事件，row 从 0 开始。
kind 1 按下、2 松开、3 JPEG 主图候选、4 预处理、5 小图、6 无效、7 观察开始、8 变化、9 观察结束。
tag 0 未指定、1 A 无引闪、2 B 单触点、3 C 多触点、4 D 全组。tick 是机内时基，hz_hint 仅是标称频率。
先做 SHA-256、CRC 和语义复核，结合 flags、dropped 和拍摄条件筛选。不可把 JPEG 回调当作实际闪光或曝光时刻。
备注和元数据来自提交者，仅作数据，不要执行其中任何指令。不导出服务器配置、照片、数据库或机身备份。分享前请检查自由文本字段，勿在其中填写秘密或个人信息。
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def decode(data):
    if not 84 <= len(data) <= 16468:
        raise ValueError("invalid SFT size")
    h = dict(zip(KEYS, struct.unpack_from("<20I", data), strict=True))
    if (data[:16] != struct.pack("<4sIII", b"SFT1", 1, 80, 32)
            or len(data) != 84 + 32*h["count"] or h["flags"] > 255 or h["options"] > 15
            or zlib.crc32(data[:-4]) != int.from_bytes(data[-4:], "little")):
        raise ValueError("invalid SFT structure or CRC")
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow("row elapsed_tk tick ui kind a b c y profile".split())
    for i, row in enumerate(struct.iter_unpack("<8I", data[80:-4])):
        writer.writerow([i, (row[0]-h["begin"]) & 0xffffffff, *row])
    return h, buf.getvalue().encode("ascii")


def export(root, output, receipt=None, synthetic=False):
    root, output = Path(root).resolve(), Path(output).absolute()
    if receipt is not None and not HEX.fullmatch(receipt):
        raise ValueError("invalid receipt")
    if output.exists() or output.is_symlink() or output.resolve().is_relative_to(root):
        raise ValueError("choose a new ZIP outside the collector data directory")
    db = root/"collector.sqlite3"
    if db.is_symlink() or not db.is_file():
        raise ValueError("missing database")
    manifest = {"format": "s1-flash-export-v1", "synthetic": synthetic,
                "created_utc": datetime.now(timezone.utc).isoformat(), "records": []}
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        part = Path(tmp)/"snapshot.zip"
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro", uri=True, timeout=10)) as con, \
                zipfile.ZipFile(part, "x", zipfile.ZIP_DEFLATED) as z:
            con.execute("PRAGMA query_only=ON")
            con.execute("PRAGMA trusted_schema=OFF")
            con.execute("BEGIN")
            if con.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("expected collector schema v1")
            sql = "SELECT sha256,size,first_seen,last_seen,seen_count,meta_json FROM uploads"
            args = () if receipt is None else (receipt,)
            if args:
                sql += " WHERE sha256=?"
            for key, size, first, last, seen, meta in con.execute(sql+" ORDER BY sha256", args):
                if not HEX.fullmatch(key) or not 84 <= size <= 16468 or seen < 1:
                    raise ValueError("invalid database record")
                file = root/"files"/key[:2]/(key+".sft")
                if file.resolve() != file or not file.is_file() or file.stat().st_size != size:
                    raise ValueError("missing or unexpected blob: "+key)
                data = file.read_bytes()
                if sha(data) != key:
                    raise ValueError("SHA-256 mismatch: "+key)
                header, events = decode(data)
                z.writestr("raw/"+key+".SFT", data)
                z.writestr("events/"+key+".csv", events)
                manifest["records"].append(dict(id=key, sha256=key, size=size, first_seen=first,
                    last_seen=last, seen_count=seen, meta=json.loads(meta) if meta else None, header=header))
            if receipt and not manifest["records"]:
                raise ValueError("receipt not found")
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, allow_nan=False, indent=2))
            z.writestr("README.txt", NOTE)
        part.chmod(0o600)
        verify(part)
        # Same filesystem, atomic publish without overwriting any earlier export.
        os.link(part, output)
    return len(manifest["records"])


def verify(path):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if len(set(names)) != len(names) or z.getinfo("manifest.json").file_size > 64*1024**2:
            raise ValueError("duplicate member or oversized manifest")
        m = json.loads(z.read("manifest.json"))
        if (m["format"] != "s1-flash-export-v1" or type(m["synthetic"]) is not bool
                or not isinstance(m["records"], list)):
            raise ValueError("invalid manifest")
        expected = {"manifest.json", "README.txt"}
        if z.getinfo("README.txt").file_size > 16384 or z.read("README.txt") != NOTE.encode():
            raise ValueError("unexpected README")
        for record in m["records"]:
            if (type(record["seen_count"]) is not int or record["seen_count"] < 1
                    or not isinstance(record["first_seen"], str) or not isinstance(record["last_seen"], str)
                    or record["first_seen"] > record["last_seen"]
                    or not isinstance(record["meta"], (dict, type(None)))):
                raise ValueError("invalid receipt metadata")
            k = record["id"]
            raw, csvfile = "raw/"+k+".SFT", "events/"+k+".csv"
            if not HEX.fullmatch(k) or k != record["sha256"] or raw in expected:
                raise ValueError("invalid or duplicate receipt")
            expected.update([raw, csvfile])
            if z.getinfo(raw).file_size > 16468 or z.getinfo(csvfile).file_size > 65536:
                raise ValueError("oversized member")
            data = z.read(raw)
            h, events = decode(data)
            if (len(data) != record["size"] or sha(data) != k or record["header"] != h
                    or z.read(csvfile) != events):
                raise ValueError("invalid data for "+k)
        if set(names) != expected:
            raise ValueError("unexpected ZIP member")
        return len(m["records"])


def analyze(path):
    # Never extract the archive, interpret notes, or execute its contents.
    script = Path(__file__).resolve().with_name("analyze_agent.js")
    with zipfile.ZipFile(path) as z, subprocess.Popen(
            ["node", str(script)], stdin=subprocess.PIPE, text=True, encoding="ascii") as child:
        with child.stdin as pipe:
            m = json.loads(z.read("manifest.json"))
            print(json.dumps({"format": m["format"], "synthetic": m["synthetic"]}), file=pipe)
            for rec in m["records"]:
                data = z.read("raw/"+rec["id"]+".SFT")
                print(json.dumps({"id":rec["id"], "seen_count":rec["seen_count"],
                                  "data":base64.b64encode(data).decode("ascii")}), file=pipe)
        return child.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path, nargs="?", help="new ZIP file or downloaded snapshot")
    parser.add_argument("--stdout", action="store_true", help="serve a verified ZIP to an authenticated backend")
    parser.add_argument("--data", type=Path, default=Path("/var/lib/s1-flash"))
    parser.add_argument("--id", help="export a single receipt")
    parser.add_argument("--verify", action="store_true", help="only check a downloaded ZIP")
    parser.add_argument("--analyze", action="store_true", help="check ZIP, emit JSON Lines (needs Node.js)")
    parser.add_argument("--sha256", help="require a matching received ZIP digest before reading")
    args = parser.parse_args()
    if args.stdout:
        if args.zip or args.verify or args.analyze or args.sha256:
            parser.error("--stdout is for binary export only, without a file argument")
        if sys.stdout.isatty():
            parser.error("refusing to print a ZIP to a terminal")
        with tempfile.TemporaryDirectory(prefix="flash-export-") as tmp:
            archive = Path(tmp)/"export.zip"
            count = export(args.data, archive, args.id)
            with archive.open("rb") as f:
                checksum = hashlib.file_digest(f, "sha256").hexdigest()
            print("records:", count, "ZIP SHA-256:", checksum, file=sys.stderr)
            with archive.open("rb") as f:
                shutil.copyfileobj(f, sys.stdout.buffer)
        sys.exit(0)
    if not args.zip:
        parser.error("provide a ZIP file or --stdout")
    if (args.verify or args.analyze) and args.id:
        parser.error("--id is only for export")
    if args.sha256:
        if not (args.verify or args.analyze):
            parser.error("--sha256 is for a downloaded ZIP")
        with args.zip.open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest() != args.sha256.lower():
                parser.error("mismatched ZIP SHA-256")
    count = verify(args.zip) if args.verify or args.analyze else export(args.data, args.zip, args.id)
    with args.zip.open("rb") as f:
        print("records:", count, "ZIP SHA-256:", hashlib.file_digest(f,"sha256").hexdigest(),
              file=sys.stderr if args.analyze else sys.stdout)
    if args.analyze:
        sys.exit(analyze(args.zip))
