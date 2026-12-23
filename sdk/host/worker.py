"""Short-lived runner for a single shipped plugin. The pipe carries data only."""
from collections.abc import Mapping
import json
from pathlib import Path
import os
import sys
from types import ModuleType

# Isolated mode excludes the working directory from the module search path.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sdk.host.input import MAX_INPUT, freeze, parse_json
from sdk.host.manifest import load_manifest, plugin_source

MAX_REQUEST = MAX_INPUT * 2 + (64 << 10)
MAX_REPORT = 2 << 20


def pack(value):
    def mapping(item):
        if not isinstance(item, Mapping):
            raise TypeError("report is not serializable")
        return dict(item)

    return json.dumps(value, allow_nan=False, ensure_ascii=True, default=mapping, separators=(",", ":")).encode("ascii")


def execute(plugin, source, snapshots, output_limit=MAX_REPORT):
    """Each successful init has one deinit, including on tick/render failure."""
    reports, size = [], 0
    stage = "init"
    initialized = False
    result = {"status": "OK"}
    try:
        state = plugin.init(source)
        initialized = True
        for snapshot in snapshots:
            stage = "tick"
            plugin.tick(state, snapshot)
            stage = "render"
            report = plugin.render(state)
            if not isinstance(report, Mapping):
                raise ValueError("render must produce a JSON object")
            # Copy the report before another callback or deinit can change state.
            encoded = pack(report)
            size += len(encoded) + 1
            if size + 128 > output_limit:
                raise ValueError("plugin output limit exceeded")
            reports.append(parse_json(encoded))
        result["reports"] = reports
    except Exception as error:
        result = {"status": "FAILED", "stage": stage, "error": type(error).__name__}
    finally:
        if initialized:
            try:
                plugin.deinit(state)
            except Exception as error:
                failure = {"stage": "deinit", "error": type(error).__name__}
                if result["status"] == "OK":
                    result = {"status": "FAILED", **failure}
                else:
                    result["cleanup_failure"] = failure
    return result


def main():
    try:
        if os.name == "nt":
            # Keep the handle alive until the worker exits. Fail closed if
            # pywin32 is unavailable or the job cannot be assigned.
            import win32api
            import win32job
            job = win32job.CreateJobObject(None, "")
            kind = win32job.JobObjectExtendedLimitInformation
            limits = win32job.QueryInformationJobObject(job, kind)
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
            limits["ProcessMemoryLimit"] = 256 << 20
            win32job.SetInformationJobObject(job, kind, limits)
            win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        else:
            import resource
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            resource.setrlimit(resource.RLIMIT_AS, (256 << 20, 256 << 20))
        request = sys.stdin.buffer.read(MAX_REQUEST + 1)
        if len(request) > MAX_REQUEST:
            raise ValueError("request exceeds byte limit")
        doc = parse_json(request)
        name = doc["plugin"]
        manifest = load_manifest()
        source = plugin_source(name, manifest[name])
        module = ModuleType("mc892_" + name)
        exec(compile(source, f"sdk/plugins/{name}/plugin.py", "exec"), module.__dict__)
        result = execute(module, freeze(doc["source"]), freeze(doc["snapshots"]))
        sys.stdout.buffer.write(pack(result))
    except Exception:
        # Startup and protocol failures carry no input or stack trace.
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
