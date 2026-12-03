"""Deliberate failure after the Supervisor sends a consumed-permit envelope."""
import sys

if __name__ == "__main__":
    if not sys.stdin.buffer.readline(32769):
        raise SystemExit(2)
    raise SystemExit(3)
