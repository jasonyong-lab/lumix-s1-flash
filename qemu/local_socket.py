"""Local test transports: Unix sockets or explicit IPv4 loopback only."""
import os
import socket


def endpoint(address):
    name = os.fspath(address)
    if name.startswith("tcp:127.0.0.1:"):
        port = name.split(":")[-1]
        if name.count(":") != 2 or not port.isdecimal() or not 1 <= int(port) <= 65535:
            raise ValueError("invalid loopback port")
        return socket.AF_INET, ("127.0.0.1", int(port))
    if not hasattr(socket, "AF_UNIX"):
        raise ValueError("use tcp:127.0.0.1:PORT on Windows")
    return socket.AF_UNIX, name


def connect(address, timeout=5):
    family, target = endpoint(address)
    peer = socket.socket(family, socket.SOCK_STREAM)
    try:
        peer.settimeout(timeout)
        peer.connect(target)
        return peer
    except BaseException:
        peer.close()
        raise
