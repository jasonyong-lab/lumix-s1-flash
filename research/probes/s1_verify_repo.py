"""Offline T4-C repository verification. Run with python -B."""
import argparse
import base64
from collections import Counter
from fnmatch import fnmatchcase
import hashlib
import html
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[2]
S1_HOME = Path("/home/user/github-project/lumix/s1")
KEY_FILE = S1_HOME.parent / "S1/S1-key.txt"
LUMINOL = S1_HOME / "Luminol"
LUMINOL_HEAD = "626d3726b6c11e99c771e5d3a40b7c74633e6ce0"
FIRMWARE = "firmware/S1___V24.zip"
SENSITIVE = ("firmware/", "*-key.txt", "*.key", "*.bin")
# The public tree includes these reviewed source files under firmware/.
# Keep all other paths in that directory covered by the original deny rule.
FIRMWARE_SOURCES = frozenset({
    "firmware/lut_runtime/Makefile",
    "firmware/lut_runtime/README.md",
    "firmware/lut_runtime/golden_check.c",
    "firmware/lut_runtime/lut_runtime.c",
    "firmware/lut_runtime/lut_runtime.h",
    "firmware/lut_runtime/platform_hal.c",
    "firmware/lut_runtime/platform_hal.h",
    "firmware/lut_runtime/test_lut_runtime.c",
    "firmware/lut_runtime/vendor_cmd_router.c",
    "firmware/lut_runtime/vendor_cmd_router.h",
    "firmware/platform_glue/Makefile",
    "firmware/platform_glue/gen_mc892p_installer.py",
    "firmware/platform_glue/s1_glue.c",
    "firmware/platform_glue/s1_lut_poc.ld",
    "firmware/platform_glue/s1_lut_poc_plugin.c",
    "firmware/platform_glue/s1_patch_sites.h",
    "firmware/platform_glue/s1_symbols.ld",
    "firmware/platform_glue/test_s1_glue.c",
    "firmware/sd_catalog/Makefile",
    "firmware/sd_catalog/README.md",
    "firmware/sd_catalog/fs_hal.h",
    "firmware/sd_catalog/sd_lut_catalog.c",
    "firmware/sd_catalog/sd_lut_catalog.h",
    "firmware/sd_catalog/sd_lut_internal.h",
    "firmware/sd_catalog/sd_lut_state.c",
    "firmware/sd_catalog/sd_lut_state.h",
    "firmware/sd_catalog/test_sd_lut.c",
})
SECTIONS = ("hygiene", "links", "registries", "tests")


def run(command, root, **kwargs):
    return subprocess.run(command, cwd=root, capture_output=True, **kwargs)


def git(root, *args):
    return run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args], root, env=os.environ | {"GIT_NO_LAZY_FETCH": "1"}, timeout=60,
    )


def git_output(root, *args):
    result = git(root, *args)
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed")
    return result.stdout


def git_paths(data):
    return [os.fsdecode(item) for item in data.split(b"\0") if item]


def load_key(path):
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return "INVALID_KEY_FILE", None
        with path.open("rb") as stream:
            data = stream.read(65537)
    except FileNotFoundError:
        return "SKIPPED_NO_KEY_FILE", None
    except OSError:
        return "KEY_FILE_READ_ERROR", None
    if len(data) == 16:
        return "PASS", data
    fields = re.findall(rb"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])", data)
    if len(data) > 65536 or len(fields) != 1:
        return "INVALID_KEY_FILE", None
    return "PASS", bytes.fromhex(fields[0].decode("ascii"))


def key_patterns(key):
    patterns = {}
    for suffix, value in (("", key), ("_head8", key[:8]), ("_tail8", key[-8:])):
        patterns["raw_bytes" + suffix] = re.compile(re.escape(value))
        hex_text = value.hex()
        patterns["hex" + suffix] = re.compile(hex_text.encode("ascii"), re.I)
        for order in ("le", "be"):
            encoding = f"utf-16{order}"
            patterns[f"utf16{order}_hex" + suffix] = re.compile(hex_text.encode(encoding), re.I)
        for name, encode in (("base64", base64.b64encode), ("base64_urlsafe", base64.urlsafe_b64encode)):
            encoded = encode(value)
            # Some representations coincide. Record the representation once.
            if name == "base64" or encoded != base64.b64encode(value):
                prefix = re.escape(encoded.rstrip(b"="))
                patterns[name + suffix] = re.compile(prefix + b"=?" * encoded.count(b"="))
        decimal = rb"\s*,\s*".join(str(byte).encode("ascii") for byte in value)
        patterns["decimal_array" + suffix] = re.compile(rb"(?<![0-9])" + decimal + rb"(?![0-9])")
        hex_array = rb"\s*,\s*".join(f"0x{byte:02x}".encode("ascii") for byte in value)
        patterns["delimited_hex_array" + suffix] = re.compile(hex_array + rb"(?![0-9a-f])", re.I)
    return patterns


def scan_result(status, patterns):
    return {"status": status, "matches": 0, "bytes": 0,
            "forms": dict.fromkeys(patterns, 0), "hits": []}


def scan_bytes(result, patterns, data, filename, first_line=1):
    result["bytes"] += len(data)
    for encoding, pattern in patterns.items():
        lines = {first_line + data.count(b"\n", 0, match.start()) for match in pattern.finditer(data)}
        result["hits"].extend({"file": filename, "line": line, "encoding": encoding}
                              for line in sorted(lines))


def finalize_scan(result):
    unique = {(row["file"], row["line"], row["encoding"]): row for row in result["hits"]}
    result["hits"] = [unique[key] for key in sorted(unique)]
    result["matches"] = len(unique)
    result["forms"].update(Counter(row["encoding"] for row in result["hits"]))
    if unique:
        result["status"] = "FAIL"


def file_bytes(root, filename):
    path = root / filename
    if not path.parent.resolve().is_relative_to(root):
        raise OSError("file is outside worktree")
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return os.fsencode(os.readlink(path))
    if not stat.S_ISREG(mode):
        raise OSError("expected a regular file")
    return path.read_bytes()


HUNK = re.compile(rb"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def diff_hunks(patch):
    """Yield old/new hunk content with the corresponding source line numbers."""
    old, new = [], []
    starts = None
    # bytes.splitlines() and decoding can change the byte stream of binary patches.
    for line in patch.split(b"\n"):
        if match := HUNK.match(line):
            if starts is not None:
                yield starts[0], b"".join(old)
                yield starts[1], b"".join(new)
            starts = tuple(map(int, match.groups()))
            old, new = [], []
        elif starts is not None and line[:1] in (b" ", b"-", b"+"):
            if line[:1] != b"+":
                old.append(line[1:] + b"\n")
            if line[:1] != b"-":
                new.append(line[1:] + b"\n")
            previous = line[:1]
        elif starts is not None and line == br"\ No newline at end of file":
            if previous != b"+":
                old[-1] = old[-1][:-1]
            if previous != b"-":
                new[-1] = new[-1][:-1]
    if starts is not None:
        yield starts[0], b"".join(old)
        yield starts[1], b"".join(new)


def scan_repository(root, index, untracked, key_status, patterns):
    scans = {name: scan_result(key_status, patterns) for name in
             ("tracked_scan", "index_scan", "untracked_scan", "diff_scan")}
    errors = []
    if patterns:
        hash_name = git_output(root, "rev-parse", "--show-object-format").decode("ascii").strip()
        for filename, entries in index.items():
            scan_bytes(scans["tracked_scan"], patterns, os.fsencode(filename), filename)
            working_hash = None
            try:
                if any(mode != b"160000" for mode, _ in entries):
                    data = file_bytes(root, filename)
                    scan_bytes(scans["tracked_scan"], patterns, data, filename)
                    digest = hashlib.new(hash_name, b"blob %d\0" % len(data))
                    digest.update(data)
                    working_hash = digest.hexdigest()
            except (FileNotFoundError, NotADirectoryError):
                pass  # File deleted in the worktree. The indexed blob is still scanned.
            except OSError:
                errors.append({"file": filename, "kind": "TRACKED_READ_ERROR"})
            for mode, oid in entries:
                if mode != b"160000" and oid != working_hash:
                    data = git_output(root, "cat-file", "blob", oid)
                    scan_bytes(scans["index_scan"], patterns, data, filename)

        for filename in untracked:
            try:
                scan_bytes(scans["untracked_scan"], patterns, os.fsencode(filename), filename)
                scan_bytes(scans["untracked_scan"], patterns, file_bytes(root, filename), filename)
            except OSError:
                errors.append({"file": filename, "kind": "UNTRACKED_READ_ERROR"})

        flags = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                 "--ignore-submodules=all")
        for state in ((), ("--cached",)):
            for filename in git_paths(git_output(root, "diff", *flags, *state, "--name-only", "-z")):
                scan_bytes(scans["diff_scan"], patterns, os.fsencode(filename), filename)
                patch = git_output(root, "--literal-pathspecs", "diff", *flags, *state, "--text",
                                   "--unified=3", "--output-indicator-new=+",
                                   "--output-indicator-old=-", "--output-indicator-context= ",
                                   "--", filename)
                for first_line, data in diff_hunks(patch):
                    scan_bytes(scans["diff_scan"], patterns, data, filename, first_line)
    for result in scans.values():
        finalize_scan(result)
    return scans, errors


def hygiene(root, luminol, key_status, patterns):
    sensitive = git(root, "ls-files", "-z", "--", *SENSITIVE)
    index, unmerged = {}, set()
    for entry in git_output(root, "ls-files", "--stage", "-z").split(b"\0"):
        if entry:
            metadata, filename = entry.split(b"\t", 1)
            mode, oid, stage = metadata.split()
            file = os.fsdecode(filename)
            index.setdefault(file, []).append((mode, oid.decode("ascii")))
            if stage != b"0":
                unmerged.add(file)
    untracked = git_paths(git_output(root, "ls-files", "--others", "--exclude-standard", "-z"))
    checks = ("--no-ext-diff", "--no-textconv", "--check")
    work = git(root, "diff", *checks)
    cached = git(root, "diff", "--cached", *checks)
    ignored = git(root, "check-ignore", "-v", "--", FIRMWARE)
    ignore_ok = not git(root, "check-ignore", "-q", "--", FIRMWARE).returncode
    scans, errors = scan_repository(root, index, untracked, key_status, patterns)
    errors.extend({"file": file, "kind": "UNMERGED_INDEX_PATH"} for file in sorted(unmerged))

    reference_head = None
    reference_status = None
    try:
        reference_head = git_output(luminol, "rev-parse", "HEAD").decode("ascii").strip()
        reference_root = Path(os.fsdecode(git_output(luminol, "rev-parse", "--show-toplevel").rstrip(b"\n")))
        if reference_root.resolve() != luminol.resolve():
            raise RuntimeError("unexpected reference root")
        reference_status = not git_output(luminol, "status", "--porcelain", "--untracked-files=all")
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        errors.append({"kind": "LUMINOL_GIT_ERROR"})

    sensitive_paths = git_paths(sensitive.stdout) if not sensitive.returncode else []
    sensitive_paths = [p for p in sensitive_paths if p not in FIRMWARE_SOURCES]
    if sensitive.returncode:
        errors.append({"kind": "SENSITIVE_INDEX_QUERY_ERROR"})
    # Keep child output private, including Git's whitespace-error excerpts.
    failed = (errors or work.returncode or cached.returncode or not ignore_ok or ignored.returncode
              or sensitive_paths or reference_head != LUMINOL_HEAD or not reference_status
              or any(scan["matches"] for scan in scans.values())
              or key_status not in ("PASS", "SKIPPED_NO_KEY_FILE"))
    status = "FAIL" if failed else key_status
    return {
        "status": status,
        "head": git_output(root, "rev-parse", "HEAD").decode("ascii").strip(),
        "tracked_files": len(index),
        "untracked_files": len(untracked),
        **scans,
        "fragment_minimums": {"raw_bytes": 8, "hex_characters": 16,
                              "decoded_base64_bytes": 8, "array_elements": 8},
        "tracked_firmware_key_bin_paths": len(sensitive_paths),
        "sensitive_paths": sensitive_paths,
        "git_check_ignore": os.fsdecode(ignored.stdout).rstrip("\n") if ignore_ok and not ignored.returncode else "FAIL",
        "git_diff_check": "FAIL" if work.returncode else "PASS",
        "git_diff_cached_check": "FAIL" if cached.returncode else "PASS",
        "luminol_path": str(luminol),
        "luminol_head": reference_head,
        "luminol_expected_head": LUMINOL_HEAD,
        "luminol_status_porcelain_empty": reference_status,
        "main_status_porcelain_empty": not git_output(root, "status", "--porcelain", "--untracked-files=all"),
        "errors": errors,
    }


FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
ATX = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+(.*)|$)")
SETEXT = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
CODE_SPAN = re.compile(r"(?<![`\\])(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)
LABEL = r"(?:\\.|[^\[\]\\]|\[(?:\\.|[^\[\]\\])*\])*"
LINK_LABEL = re.compile(r"(?<!\\)\[(" + LABEL + r")\]")
LINK_DEF = re.compile(r"(?m)^ {0,3}\[((?:\\.|[^\[\]\n\\])+)\]:[ \t]*")
HTML_ATTR = re.compile(
    r"""\b(href|src|id|name)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""", re.I
)
MD_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")


def hide(match):
    return "".join("\n" if char == "\n" else " " for char in match[0])


def markdown_blocks(text):
    """Keep line numbers while omitting code blocks and HTML comments."""
    fence = None
    comment = False
    in_indented_code = False
    paragraph = False
    lines = []
    for line in text.split("\n"):
        # Blockquote markers and list fence openers can precede an ordinary fence.
        content = re.sub(r"^(?: {0,3}>[ \t]?)+", "", line)
        fence_text = re.sub(r"^ {0,3}(?:[-+*]|\d+[.)])[ \t]+(?=[`~])", "", content)
        if fence:
            close = fence_text.lstrip(" ")
            if re.fullmatch(re.escape(fence[0]) + "{%d,}[ \t]*" % len(fence), close):
                fence = None
            lines.append("")
            paragraph = False
            continue
        if not comment and (match := FENCE.match(fence_text)):
            marker, info = match.groups()
            if marker[0] != "`" or "`" not in info:
                fence = marker
                lines.append("")
                paragraph = False
                continue
        if not comment and (content.startswith(("    ", "\t")) and (in_indented_code or not paragraph)):
            in_indented_code = True
            lines.append("")
            continue
        if content.strip():
            in_indented_code = False
        if comment:
            end = content.find("-->")
            if end < 0:
                lines.append("")
                continue
            content = " " * (end + 3) + content[end + 3:]
            comment = False
        content = re.sub(r"<!--.*?-->", hide, content)
        if (start := content.find("<!--")) >= 0:
            content = content[:start]
            comment = True
        lines.append(content)
        paragraph = bool(content.strip()) and not (ATX.match(content) or SETEXT.match(content))
    return "\n".join(lines)


def destination_at(text, start):
    """Read a Markdown destination, allowing escaped and balanced parentheses."""
    while start < len(text) and text[start].isspace():
        start += 1
    if text[start:start + 1] == "<":
        match = re.match(r"<((?:\\.|[^<>\n\\])*)>", text[start:])
        return (match[1], start + match.end()) if match else ("", start)
    end, depth = start, 0
    while end < len(text):
        char = text[end]
        if char.isspace() or char == ")" and depth == 0:
            break
        if char == "\\" and end + 1 < len(text):
            end += 2
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        end += 1
    return (text[start:end], end) if depth == 0 else ("", start)


def html_attributes(text):
    for tag in re.finditer(r"<(?:a|img|h[1-6])\b[^>]*>", text, re.I):
        for attr in HTML_ATTR.finditer(tag[0]):
            yield tag.start(), attr[1].lower(), next(value for value in attr.groups()[1:] if value is not None)


def markdown_links(text):
    text = CODE_SPAN.sub(hide, text)
    definitions = set()
    for match in LINK_DEF.finditer(text):
        label = " ".join(match[1].split()).casefold()
        target, _ = destination_at(text, match.end())
        if target and label not in definitions:
            definitions.add(label)
            yield text.count("\n", 0, match.start()) + 1, target
    consumed = 0
    for match in LINK_LABEL.finditer(text):
        if match.start() < consumed or text[match.end():match.end() + 1] != "(":
            continue
        target, end = destination_at(text, match.end() + 1)
        close = re.match(r"""(?:\s+(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\([^)]*\)))?\s*\)""",
                         text[end:])
        if target and close:
            consumed = end + close.end()
            yield text.count("\n", 0, match.start()) + 1, target
    for offset, name, value in html_attributes(text):
        if name in ("href", "src") and value:
            yield text.count("\n", 0, offset) + 1, value


def slug(heading):
    # Resolve inline markup before filtering punctuation. A protected code span
    # keeps literal underscores and hyphens in the heading's rendered text.
    code_spans = []

    def save_code(match):
        code_spans.append(match[2].replace("\n", " "))
        return f"\0{len(code_spans) - 1}\0"

    heading = CODE_SPAN.sub(save_code, heading.strip().replace("\0", ""))
    heading = re.sub(r"!?\[(" + LABEL + r")\](?:\([^)]*\)|\[[^\]]*\])?", r"\1", heading)
    heading = re.sub(r"</?[A-Za-z][\w:-]*(?:\s+[^>]*)?\s*/?>", "", heading)
    heading = re.sub(r"(?<![\w\\])(_{1,3})(?=\S)(.*?\S)\1(?!\w)", r"\2", heading)
    heading = MD_ESCAPE.sub(r"\1", heading)
    heading = re.sub(r"\0(\d+)\0", lambda m: code_spans[int(m[1])], heading)
    heading = html.unescape(heading).lower()
    return "".join("-" if char == " " else char for char in heading
                   if char in " -" or unicodedata.category(char)[0] in "LM"
                   or unicodedata.category(char) in ("Nd", "Nl", "Pc"))


def markdown_anchors(text):
    automatic, counters = set(), Counter()
    previous = ""
    for line in text.split("\n"):
        if match := ATX.match(line):
            heading = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", match[1] or "")
        elif (SETEXT.match(line) and previous.strip() and not ATX.match(previous)
              and not SETEXT.match(previous) and not re.match(r"^\s*(?:[-+*]\s|\d+[.)]\s|\||<)", previous)
              and not LINK_DEF.match(previous)):
            heading = previous
        else:
            previous = line
            continue
        base = candidate = slug(heading)
        while candidate in automatic:
            counters[base] += 1
            candidate = f"{base}-{counters[base]}"
        automatic.add(candidate)
        previous = ""
    custom = {html.unescape(value) for _, name, value in html_attributes(CODE_SPAN.sub(hide, text))
              if name in ("id", "name")}
    return automatic | custom


TEMP_PATH = re.compile(r"^/(?:tmp|var/tmp|private/tmp|private/var/(?:tmp|folders))(?:/|$)", re.I)
PERSONAL_PATH = re.compile(r"^/(?:home|users|root|run/user|mnt|media|volumes)(?:/|$)", re.I)


def link_destination(root, source, target):
    target = html.unescape(MD_ESCAPE.sub(r"\1", target))
    windows = re.match(r"^(?:[a-z]:[/\\]|\\\\)", target, re.I)
    if not windows and not target.lower().startswith("file:"):
        if target.startswith("//") or re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I):
            return None, "", None
    path, _, fragment = target.partition("#")
    path = unquote(path.partition("?")[0])
    fragment = unquote(fragment)
    local_file = (windows or re.match(r"^(?:[a-z]:[/\\]|\\\\)", path, re.I)
                  or path.lower().startswith("file:"))
    if not windows and local_file:
        path = re.sub(r"^file:(?://(?:localhost)?)?", "", path, flags=re.I)
    if TEMP_PATH.match(path):
        return None, "", "TMP_LINK"
    if local_file or PERSONAL_PATH.match(path) or path.startswith("~/"):
        return None, "", "ABSOLUTE_LOCAL_PATH"
    candidate = source if not path else (root if path.startswith("/") else source.parent) / path.lstrip("/")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        if TEMP_PATH.match(str(resolved)) and Path(os.path.abspath(candidate)).is_relative_to(root):
            return None, "", "TMP_LINK"
        return None, "", "OUTSIDE_REPOSITORY" if resolved.exists() else "MISSING_TARGET"
    if not resolved.exists():
        return None, "", "MISSING_TARGET"
    return resolved, fragment, None


def links(root):
    issues, anchors = [], {}
    documents = sorted(set(root.glob("*.md")) |
                       {root / name for name in ("README.md", "HANDOVER.md", "PERFORMANCE_GOALS.md")})
    documents += sorted((root / "docs").rglob("*.md"))
    link_count = 0
    for source in documents:
        file = source.relative_to(root).as_posix()
        try:
            if not source.resolve().is_relative_to(root):
                issues.append({"file": file, "kind": "OUTSIDE_REPOSITORY"})
                continue
            contents = markdown_blocks(source.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            issues.append({"file": file, "kind": "DOCUMENT_READ_ERROR"})
            continue
        for line, target in markdown_links(contents):
            link_count += 1
            try:
                resolved, fragment, kind = link_destination(root, source, target)
                if resolved is not None and fragment and resolved.suffix.lower() == ".md":
                    if resolved not in anchors:
                        text = resolved.read_text(encoding="utf-8")
                        anchors[resolved] = markdown_anchors(markdown_blocks(text))
                    if fragment not in anchors[resolved]:
                        kind = "MISSING_ANCHOR"
            except (OSError, ValueError, UnicodeError, RuntimeError):
                kind = "LINK_TARGET_READ_ERROR"
            if kind:
                issue = {"file": file, "line": line, "kind": kind}
                if kind in ("MISSING_TARGET", "MISSING_ANCHOR", "OUTSIDE_REPOSITORY"):
                    issue["target"] = target
                issues.append(issue)
    issues.sort(key=lambda row: (row["file"], row.get("line", 0), row["kind"]))
    return {"status": "FAIL" if issues else "PASS", "documents": len(documents),
            "links": link_count, "issues": issues}


REQUIRED_REGISTRIES = (
    "registry/mc892_hw_map.json", "registry/mc892_v24.json",
    "registry/mc892_rtos_abi.json", "registry/mc892_runtime_snapshot.json",
    "sdk/registry/abi_v24.json", "sdk/registry/ptp_v24.json", "sdk/registry/video_v24.json",
)
RUNTIME_STOPS = {"cpu3_handoff", "post_handoff_final"}


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON keys")
    return result


def invalid_json_constant(_value):
    raise ValueError("nonfinite JSON constant")


def partition_count(data, rtos):
    parts = data["partitions"]
    indices = [p["index"] for p in parts]
    component_count = rtos["target"]["component_count"]
    if type(component_count) is not int:
        raise TypeError("invalid component count")
    return (len(parts), len({p["name"] for p in parts}),
            all(type(idx) is int for idx in indices) and sorted(indices) == list(range(53)), component_count)


def tcb_count(rtos, runtime):
    tasks = rtos["kernel"]["tasks"]
    ids = [ident for group in tasks["by_linked_component"].values() for ident in group["task_ids"]]
    snapshots = runtime["snapshots"]
    cross_run = runtime["cross_run"]
    coverage = set(snapshots) == set(cross_run) == RUNTIME_STOPS
    counts = []
    for phase in sorted(RUNTIME_STOPS):
        if phase not in snapshots or phase not in cross_run:
            counts.append(None)
            continue
        threadx = snapshots[phase]["threadx"]
        audit = cross_run[phase]["threadx_summary"]
        rows = threadx["tasks"]
        counts.append(len(rows))
        coverage &= (
            threadx["slots"] == threadx["live"] == audit["slots"] == audit["live"] == 294
            and sorted(row["id"] for row in rows) == list(range(1, 295))
        )
    count = tasks["distinct_ids"]
    if type(count) is not int:
        raise TypeError("invalid TCB count")
    return count, counts, coverage and sorted(ids) == list(range(1, 295))


def graphics_count(data, abi):
    tables = data["static_analysis"]["program_symbols"]["review"]["graphics_tables"]
    registry = [(row["name"], row["link_va"], row["thumb_pointer"])
                for table in tables for row in table["records"]]
    sdk = [(row["name"], row["va"], row["thumb_pointer"])
           for row in abi["symbols"] if row["binding"] == "v24:graphics"]
    return len(registry), len(sdk), registry == sdk and len({row[0] for row in registry}) == 43


def registries(root):
    reports, parsed, checks = [], {}, {}
    paths = {p.relative_to(root).as_posix() for folder in ("registry", "sdk/registry")
             for p in (root / folder).glob("*.json")}
    for file in sorted(paths.union(REQUIRED_REGISTRIES)):
        row = {"file": file, "status": "PASS"}
        try:
            value = json.loads((root / file).read_text(encoding="utf-8"),
                               object_pairs_hook=unique_object, parse_constant=invalid_json_constant)
            if not isinstance(value, dict):
                raise ValueError("expected JSON object")
            parsed[file] = value
        except FileNotFoundError:
            row["status"] = "MISSING_FILE"
        except OSError:
            row["status"] = "REGISTRY_READ_ERROR"
        except (ValueError, RecursionError):
            row["status"] = "INVALID_JSON"
        reports.append(row)

    main = "registry/mc892_v24.json"
    rtos = "registry/mc892_rtos_abi.json"
    runtime = "registry/mc892_runtime_snapshot.json"
    abi = "sdk/registry/abi_v24.json"
    for name, callback, sources, expected in (
        ("partitions", partition_count, (main, rtos), (53, 53, True, 53)),
        ("tcbs", tcb_count, (rtos, runtime), (294, [294, 294], True)),
        ("egl_vg", graphics_count, (main, abi), (43, 43, True)),
    ):
        if any(file not in parsed for file in sources):
            checks[name] = {"status": "MISSING_INPUT", "files": sources}
            continue
        try:
            actual = callback(*(parsed[file] for file in sources))
        except (KeyError, TypeError, IndexError, AttributeError):
            checks[name] = {"status": "INVALID_SCHEMA", "files": sources}
            continue
        checks[name] = {"status": "PASS" if actual == expected else "DRIFT",
                        "actual": actual, "expected": expected, "files": sources}

    if (root / "sdk/registry/verify.py").is_file():
        result = run([sys.executable, "-B", "-c", "from sdk.registry.verify import verify; verify()"],
                     root, timeout=60)
        checks["sdk_self_check"] = {"status": "FAIL" if result.returncode else "PASS",
                                    "exit_code": result.returncode}
    else:
        checks["sdk_self_check"] = {"status": "MISSING_FILE"}
    audited = reports + list(checks.values())
    return {"status": "PASS" if all(row["status"] == "PASS" for row in audited) else "FAIL",
            "files": reports, "checks": checks}


COUNT_FIELDS = ("ran", "passed", "failed", "errors", "skipped", "expected_failures", "unexpected_successes")


def discover_suites(root):
    suites = {p.stem: [p.stem] for p in sorted(root.glob("test_*.py")) if p.is_file()}
    suites.update({f"qemu.{p.stem}": [f"qemu.{p.stem}"]
                   for p in sorted((root / "qemu").glob("test_*.py")) if p.is_file()})
    if any((root / "sdk/tests").rglob("test_*.py")):
        suites["sdk/tests"] = ["discover", "-s", "sdk/tests"]
    return suites


def suite_counts(stderr):
    counts = dict.fromkeys(COUNT_FIELDS, 0)
    summaries = list(re.finditer(rb"(?m)^Ran (\d+) tests? in [0-9.]+s\r?\n"
                                 rb"(?:\r?\n)*(?:OK|FAILED)(?: \(([^\r\n]+)\))?\s*$", stderr))
    if not summaries:
        return counts, False
    summary = summaries[-1]
    counts["ran"] = int(summary[1])
    counts["passed"] = len(re.findall(rb"(?m)^\S[^\r\n]+ \.\.\. ok\r?$", stderr[:summary.start()]))
    fields = {b"failures": "failed", b"errors": "errors", b"skipped": "skipped",
              b"expected failures": "expected_failures", b"unexpected successes": "unexpected_successes"}
    for name, count in re.findall(rb"([a-z ]+)=(\d+)", summary[2] or b""):
        if name.strip() in fields:
            counts[fields[name.strip()]] = int(count)
    return counts, True


def tests(root, filters, dry_run, qemu_build, board_qemu):
    found = discover_suites(root)
    matched = {pattern: any(fnmatchcase(name, pattern) for name in found) for pattern in filters}
    missing = [pattern for pattern, valid in matched.items() if not valid]
    suites = []
    env = os.environ | {"PYTHON_COLORS": "0", "NO_COLOR": "1"}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [
        str(root / "research" / "probes"), env.get("PYTHONPATH")]))
    for flag, value in (("MC892_QEMU_BUILD", qemu_build), ("MC892_BOARD_QEMU", board_qemu)):
        if value is not None:
            env[flag] = str(value.resolve())
    if not missing:
        for name, unittest_args in found.items():
            if filters and not any(fnmatchcase(name, pattern) for pattern in filters):
                continue
            command = [sys.executable, "-B", "-m", "unittest", *unittest_args, "-v"]
            row = {"suite": name, "status": "DRY_RUN", "command": command}
            if not dry_run:
                start = time.monotonic()
                with tempfile.TemporaryDirectory(prefix="mc892-p6h-", dir="/tmp") as tmp:
                    result = run(command, root, env=env | {"TMPDIR": tmp})
                counts, complete = suite_counts(result.stderr)
                elapsed = round(time.monotonic() - start, 3)
                if not complete:
                    status = "UNPARSED_RESULT"
                elif result.returncode or counts["failed"] or counts["errors"] or counts["unexpected_successes"]:
                    status = "FAIL"
                elif counts["skipped"] or counts["expected_failures"] or counts["passed"] != counts["ran"]:
                    status = "INCOMPLETE"
                elif not counts["ran"]:
                    status = "NO_TESTS"
                else:
                    status = "PASS"
                row.update(counts, status=status, exit_code=result.returncode,
                           elapsed_s=elapsed, seconds=elapsed)
            suites.append(row)
    success = suites and all(row["status"] in ("PASS", "DRY_RUN") for row in suites)
    return {
        "status": ("DRY_RUN" if dry_run else "PASS") if success else "FAIL",
        "python": sys.executable, "worktree": str(root), "qemu": env.get("MC892_BOARD_QEMU"),
        "build": env.get("MC892_QEMU_BUILD"), "suites": suites, "suite_count": len(suites),
        "totals": None if dry_run else {key: sum(row.get(key, 0) for row in suites) for key in COUNT_FIELDS},
        "unmatched_filters": missing,
    }


def safe_report(value, patterns):
    if isinstance(value, str):
        # Filenames and link destinations can themselves contain a secret.
        candidates = (os.fsencode(value), os.fsencode(unquote(html.unescape(value))))
        if any(pattern.search(data) for data in candidates for pattern in patterns.values()):
            return "[REDACTED]"
        return value
    if isinstance(value, dict):
        return {key: safe_report(item, patterns) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [safe_report(item, patterns) for item in value]
    return value


def print_human(section, report):
    if section != "tests" or "suites" not in report:
        print(f"{section}: {report['status']}")
        print(json.dumps({k: v for k, v in report.items() if k != "status"}, indent=2, ensure_ascii=True))
        return
    print(f"tests: {report['status']} ({report['suite_count']} suites)")
    if report["unmatched_filters"]:
        print("Unmatched suite filters:", json.dumps(report["unmatched_filters"]))
    if report["status"] == "DRY_RUN":
        for row in report["suites"]:
            print(f"  {row['suite']}")
        return
    print(f"{'suite':32} {'passed':>6} {'failed':>6} {'errors':>6} {'skipped':>7} {'seconds':>8}  status")
    for row in report["suites"]:
        print(f"{row['suite']:32} {row['passed']:6} {row['failed']:6} {row['errors']:6} "
              f"{row['skipped']:7} {row['elapsed_s']:8.3f}  {row['status']}")
    print("Totals:", json.dumps(report["totals"]))


def add_options(parser):
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="emit JSON to stdout")


def add_hygiene_options(parser):
    parser.add_argument("--key-file", type=Path, default=argparse.SUPPRESS, help="external AES-128 key file")
    parser.add_argument("--luminol", type=Path, default=argparse.SUPPRESS, help="reference Luminol checkout")


def add_test_options(parser):
    parser.add_argument("--suite", action="append", default=argparse.SUPPRESS, help="repeatable suite name or glob")
    parser.add_argument("--qemu-build", type=Path, default=argparse.SUPPRESS, help="set MC892_QEMU_BUILD")
    parser.add_argument("--board-qemu", type=Path, default=argparse.SUPPRESS, help="set MC892_BOARD_QEMU")
    parser.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="list suites without executing")


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__)
    add_options(parser)
    add_hygiene_options(parser)
    add_test_options(parser)
    parser.add_argument("--all", action="store_true", help="run hygiene, links, registries and tests")
    subparsers = parser.add_subparsers(dest="section")
    for name in SECTIONS:
        subparser = subparsers.add_parser(name)
        add_options(subparser)
        if name == "hygiene":
            add_hygiene_options(subparser)
        if name == "tests":
            add_test_options(subparser)
    args = parser.parse_args(argv)
    if args.all == bool(args.section):
        parser.error("select --all or exactly one subcommand")
    if args.section and args.section != "hygiene" and hasattr(args, "luminol"):
        parser.error("--luminol applies to hygiene or --all")
    if args.section and args.section != "tests" and any(
        hasattr(args, option) for option in ("suite", "qemu_build", "board_qemu", "dry_run")
    ):
        parser.error("suite options apply to tests or --all")
    root = root.resolve()
    key_status, key = load_key(getattr(args, "key_file", KEY_FILE))
    patterns = key_patterns(key) if key is not None else {}
    actions = {
        "hygiene": lambda: hygiene(root, getattr(args, "luminol", LUMINOL), key_status, patterns),
        "links": lambda: links(root),
        "registries": lambda: registries(root),
        "tests": lambda: tests(root, getattr(args, "suite", ()), getattr(args, "dry_run", False),
                               getattr(args, "qemu_build", None), getattr(args, "board_qemu", None)),
    }
    reports = {}
    for section in SECTIONS if args.all else (args.section,):
        try:
            reports[section] = safe_report(actions[section](), patterns)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            # Child output, input strings and exception text may contain key bytes.
            reports[section] = {"status": "ERROR", "error": type(error).__name__}
    statuses = {report["status"] for report in reports.values()}
    exit_code = 2 if "ERROR" in statuses else int(bool(statuses - {"PASS", "DRY_RUN"}))
    if getattr(args, "json", False):
        output = ({"status": "ERROR" if exit_code == 2 else "FAIL" if exit_code else "PASS", **reports}
                  if args.all else reports[args.section])
        print(json.dumps(output, indent=2, ensure_ascii=True))
    else:
        for section, report in reports.items():
            print_human(section, report)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
