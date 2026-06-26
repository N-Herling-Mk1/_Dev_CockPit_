#!/usr/bin/env python3
"""
netutil.py -- tiny network helpers shared across the dev-cockpit WinCC tools.

find_free_port: deterministic upward scan from a start port, returning the
first port with NOTHING already serving on it.

Why not a simple SO_REUSEADDR bind-test: on Windows SO_REUSEADDR lets two
servers bind the SAME port at once, so a bind-test happily reports an occupied
port as "free" and you end up co-bound with whatever's already there (e.g.
another Flask app on :5000). So the reliable, cross-platform check is:
  1. CONNECT to the port -- if anything answers, a server is live -> busy.
  2. then try an EXCLUSIVE bind (no SO_REUSEADDR; SO_EXCLUSIVEADDRUSE on
     Windows) to confirm we can actually claim it.

CLI:
    python3 netutil.py --start 5000        # prints first free port to stdout
"""
import os
import socket
import sys


def port_listening(host: str, port: int, timeout: float = 0.4) -> bool:
    """True if something is accepting connections at host:port. This is the
    decisive 'is this port already taken by a running server?' check."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def is_port_free(host: str, port: int) -> bool:
    """True only if (a) nothing is currently listening there, and (b) we can
    bind it exclusively. Correct on Windows, where a SO_REUSEADDR bind-test
    would lie about occupied ports."""
    # (a) decisive: is a server already answering here?
    if port_listening(host, port):
        return False
    # (b) can we actually claim it? Exclusive bind, NO SO_REUSEADDR.
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        except OSError:
            pass
    try:
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def find_free_port(host: str = "127.0.0.1", start_port: int = 5000,
                   max_tries: int = 100, log=None) -> int:
    """Return the first free port at/above start_port. Raises if none in
    [start_port, start_port + max_tries). Pass log=print for a status walk."""
    for offset in range(max_tries):
        port = start_port + offset
        if port > 65535:
            break
        if is_port_free(host, port):
            if log:
                log(f"[port] {host}:{port} free")
            return port
        if log:
            log(f"[port] {host}:{port} busy -> trying {port + 1}")
    raise RuntimeError(
        f"no free port in {host}:{start_port}..{start_port + max_tries - 1}")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="print first free TCP port from a start")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--start", type=int, default=5000)
    ap.add_argument("--max-tries", type=int, default=100)
    a = ap.parse_args()
    # status walk on stderr, the chosen port alone on stdout (script-friendly)
    print(find_free_port(a.host, a.start, a.max_tries,
                         log=lambda m: print(m, file=sys.stderr)))
