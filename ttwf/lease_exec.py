"""Keep the inherited run lock open for launchers that close non-standard file descriptors."""
import signal
import subprocess
import sys


def keep_waiting(signum, frame):
    # The scheduler signals the entire process group. Retain the lease while the child shuts down.
    pass


def main():
    for signum in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(signum, keep_waiting)
    code = subprocess.call(sys.argv[1:])
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main())
