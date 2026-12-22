"""Deterministic offline simulation of DC-S1 USB PC(Tether) workflows."""

from abc import ABC, abstractmethod
import argparse
from collections import deque
from enum import Enum
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


class State(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED_IDLE = "CONNECTED_IDLE"
    LIVE_VIEW_ACTIVE = "LIVE_VIEW_ACTIVE"
    CAPTURING = "CAPTURING"
    RECORDING = "RECORDING"
    ERROR_TIMEOUT = "ERROR_TIMEOUT"
    RECONNECTING = "RECONNECTING"


class TransportAdapter(ABC):
    """Synchronous operations used by the state machine."""

    @abstractmethod
    def connect(self) -> bool:
        """Open a PC(Tether) session, returning false on timeout."""

    @abstractmethod
    def disconnect(self) -> None:
        """Release session resources, including after an unexpected link loss."""

    @abstractmethod
    def start_live_view(self) -> None:
        """Start streaming live view."""

    @abstractmethod
    def wait_first_frame(self) -> bool:
        """Wait for the first frame, returning false on timeout."""

    @abstractmethod
    def stop_live_view(self) -> None:
        """Stop the live-view stream."""

    @abstractmethod
    def capture(self, destination: str) -> None:
        """Complete a still capture to the requested destination."""

    @abstractmethod
    def start_recording(self) -> None:
        """Start recording video."""

    @abstractmethod
    def stop_recording(self) -> None:
        """Stop recording video."""


class SimulatedTransport(TransportAdapter):
    """Consume scripted outcomes in order, then succeed by default."""

    def __init__(self, *, connect_results=(), first_frame_results=()):
        self._connect_results = deque(connect_results)
        self._first_frame_results = deque(first_frame_results)

    def connect(self):
        return self._connect_results.popleft() if self._connect_results else True

    def disconnect(self):
        pass

    def start_live_view(self):
        pass

    def wait_first_frame(self):
        return self._first_frame_results.popleft() if self._first_frame_results else True

    def stop_live_view(self):
        pass

    def capture(self, destination):
        pass

    def start_recording(self):
        pass

    def stop_recording(self):
        pass


READY_STATES = (State.CONNECTED_IDLE, State.LIVE_VIEW_ACTIVE)
SESSION_STATES = (*READY_STATES, State.RECORDING, State.ERROR_TIMEOUT)
ALLOWED_STATES = {
    "connect": (State.DISCONNECTED,),
    "disconnect": SESSION_STATES,
    "start_live_view": (State.CONNECTED_IDLE,),
    "stop_live_view": (State.LIVE_VIEW_ACTIVE,),
    "capture": READY_STATES,
    "start_recording": READY_STATES,
    "stop_recording": (State.RECORDING,),
    "link_lost": SESSION_STATES,
    "reconnect": (State.ERROR_TIMEOUT,),
}
WIRELESS_ACTIONS = ("enable_wifi", "enable_ble")
TRANSPORT_FAULTS = ("connect_timeout", "first_frame_timeout", "link_lost")


class TetherSimulator:
    def __init__(self, transport: TransportAdapter):
        self.transport = transport
        self.state = State.DISCONNECTED
        self._session_open = False
        self._recording_origin = None
        self.first_frame_received = False
        self.transitions = []
        self.events = []
        self.saves = []
        self.errors = []

    @property
    def wifi_ble_available(self):
        return not self._session_open

    def _transition(self, state, reason):
        self.transitions.append({
            "event": len(self.events), "from": self.state.value,
            "to": state.value, "reason": reason,
            "wifi_ble_available": self.wifi_ble_available,
        })
        self.state = state

    def _error(self, code, reason):
        self.errors.append({
            "event": len(self.events), "code": code, "reason": reason,
            "state": self.state.value, "recovered": False,
        })

    def _close_session(self):
        self.transport.disconnect()
        self._session_open = False
        self._recording_origin = None

    def _open_session(self, connecting_state):
        self._transition(connecting_state, "open_pc_tether")
        self._session_open = self.transport.connect()
        if not self._session_open:
            self._transition(State.ERROR_TIMEOUT, "connect_timeout")
            self._error("connect_timeout", "Timed out opening PC(Tether)")
            return
        self._transition(State.CONNECTED_IDLE, "pc_tether_connected")
        if connecting_state == State.RECONNECTING:
            for error in self.errors:
                if error["code"] in TRANSPORT_FAULTS:
                    error["recovered"] = True

    def _connect(self):
        self._open_session(State.CONNECTING)

    def _reconnect(self):
        self._close_session()
        self._open_session(State.RECONNECTING)

    def _link_lost(self):
        if not self._session_open:
            self._error("invalid_transition", "link_lost requires an open PC(Tether) session")
            return
        self._error("link_lost", "PC(Tether) transport disconnected unexpectedly")
        self._reconnect()

    def _disconnect(self):
        self._close_session()
        self._transition(State.DISCONNECTED, "disconnect")

    def _start_live_view(self):
        self.transport.start_live_view()
        self._transition(State.LIVE_VIEW_ACTIVE, "start_live_view")
        if self.transport.wait_first_frame():
            self.first_frame_received = True
            return
        self.transport.stop_live_view()
        self._transition(State.ERROR_TIMEOUT, "first_frame_timeout")
        self._error("first_frame_timeout", "Timed out waiting for the first live-view frame")

    def _stop_live_view(self):
        self.transport.stop_live_view()
        self._transition(State.CONNECTED_IDLE, "stop_live_view")

    def _capture(self, destination):
        origin = self.state
        self._transition(State.CAPTURING, "capture")
        self.transport.capture(destination)
        self.saves.append({
            "event": len(self.events), "kind": "still", "destination": destination,
            "status": "SIMULATED", "file": None,
        })
        self._transition(origin, "capture_complete")

    def _start_recording(self):
        self.transport.start_recording()
        self._recording_origin = self.state
        self._transition(State.RECORDING, "start_recording")

    def _stop_recording(self):
        self.transport.stop_recording()
        self._transition(self._recording_origin, "stop_recording")
        self._recording_origin = None

    def apply(self, action, *, destination="card"):
        """Apply a validated script action and record its outcome."""
        before = self.state
        error_count = len(self.errors)
        event = {"event": len(self.events), "action": action, "state_before": before.value}
        if action == "capture":
            event["destination"] = destination
        if action in WIRELESS_ACTIONS:
            if not self.wifi_ble_available:
                wireless = "Wi-Fi" if action == "enable_wifi" else "BLE"
                self._error("wireless_conflict", f"{wireless} is unavailable during PC(Tether)")
        elif before not in ALLOWED_STATES[action]:
            self._error("invalid_transition", f"{action} is not allowed in {before.value}")
        elif action == "capture":
            self._capture(destination)
        else:
            getattr(self, f"_{action}")()
        event.update(
            state_after=self.state.value, wifi_ble_available=self.wifi_ble_available,
            error_codes=[error["code"] for error in self.errors[error_count:]],
        )
        self.events.append(event)

    def report(self):
        return {
            "status": "SIMULATED", "body_sdk": "NOT_RUN", "model": "DC-S1",
            "usb_mode": "PC(Tether)", "sdk_device_id": "UNKNOWN", "usb_pid": "UNKNOWN",
            "liveview_frame_layout": "UNKNOWN", "liveview_frame_rate": "UNKNOWN",
            "final_state": self.state.value, "wifi_ble_available": self.wifi_ble_available,
            # Run-level observation retained after stopping or disconnecting.
            "first_frame_received": self.first_frame_received,
            "events": self.events, "transitions": self.transitions,
            "saves": self.saves, "errors": self.errors,
        }


SCENARIOS = {
    "happy-path": [
        "connect", "start_live_view", {"action": "capture", "destination": "card"},
        {"action": "capture", "destination": "pc"}, "stop_live_view", "disconnect",
    ],
    "first-frame-timeout": {
        "events": ["connect", "start_live_view"], "first_frame_results": [False],
    },
    "disconnect-reconnect": ["connect", "start_live_view", "link_lost", "start_live_view"],
    "invalid-transition": ["start_live_view"],
    "wifi-conflict": ["connect", "enable_wifi"],
}


def parse_script(script):
    """Validate all script entries before opening a simulated session."""
    if isinstance(script, list):
        script = {"events": script}
    if not isinstance(script, dict) or set(script) - {
        "events", "connect_results", "first_frame_results",
    }:
        raise ValueError("expected an event array or an object with events and optional result arrays")
    events = script.get("events")
    if not isinstance(events, list):
        raise ValueError("events must be an array")
    outcomes = {}
    for key in ("connect_results", "first_frame_results"):
        values = script.get(key, [])
        if not isinstance(values, list) or any(type(value) is not bool for value in values):
            raise ValueError(f"{key} must be an array of booleans")
        outcomes[key] = values
    actions = []
    for index, entry in enumerate(events):
        if isinstance(entry, str):
            entry = {"action": entry}
        if not isinstance(entry, dict):
            raise ValueError(f"events[{index}] must be an action string or object")
        action = entry.get("action")
        if not isinstance(action, str) or action not in (*ALLOWED_STATES, *WIRELESS_ACTIONS):
            raise ValueError(f"events[{index}] has an unknown action: {action!r}")
        allowed_keys = {"action", "destination"} if action == "capture" else {"action"}
        if set(entry) - allowed_keys:
            raise ValueError(f"events[{index}] has unexpected fields for {action}")
        if entry.get("destination", "card") not in ("card", "pc"):
            raise ValueError(f"events[{index}] destination must be card or pc")
        actions.append(entry)
    return actions, SimulatedTransport(**outcomes)


def render(report):
    return json.dumps(report, indent=2) + "\n"


def write_archive(out_dir, report):
    out_dir.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=out_dir, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(render(report))
        temporary.replace(out_dir / "tether_archive.json")
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Events: " + ", ".join((*ALLOWED_STATES, *WIRELESS_ACTIONS)) + ". "
            'Example script: ["connect", {"action":"capture", "destination":"pc"}, "disconnect"]. '
            "Capture defaults to card. For fault injection, use an object with events and optional "
            "connect_results / first_frame_results arrays of booleans. Each call consumes one result. "
            "A link_lost event attempts one reconnection to CONNECTED_IDLE."
        ),
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--scenario", choices=SCENARIOS)
    source.add_argument("--script", type=Path, help="JSON event script")
    parser.add_argument("--out-dir", type=Path, help="write tether_archive.json with events and save metadata")
    args = parser.parse_args(argv)
    try:
        if args.script is None:
            script = SCENARIOS[args.scenario]
        else:
            script = json.loads(args.script.read_text(encoding="utf-8"))
        actions, transport = parse_script(script)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    simulator = TetherSimulator(transport)
    for action in actions:
        simulator.apply(**action)
    report = simulator.report()
    if args.out_dir is not None:
        try:
            write_archive(args.out_dir, report)
        except OSError as error:
            report["errors"].append({
                "event": None, "code": "archive_error", "reason": str(error),
                "state": report["final_state"], "recovered": False,
            })
    print(render(report), end="")
    return int(any(not error["recovered"] for error in report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
