"""Journal gate for hardware dispatch and follow-up health checks."""
import re
import subprocess
import time


def journal_cursor():
    result = subprocess.run(["journalctl", "-k", "-n", "0", "--show-cursor", "--no-pager"],
                            capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise RuntimeError(f"cannot read kernel journal cursor: {result.stderr.strip()}")
    match = re.search(r"-- cursor: (.+)", result.stdout)
    return match.group(1) if match else ""


def read_kernel_delta(work, label, cursor):
    journal = subprocess.run(["journalctl", "-k", "--no-pager"] +
                             ([f"--after-cursor={cursor}"] if cursor else ["-n", "100"]),
                             capture_output=True, text=True, timeout=10)
    journal_path = work / f"journal_{label}.log"
    journal_path.write_text(journal.stdout + journal.stderr)
    if journal.returncode:
        raise RuntimeError(f"cannot read kernel log after {label}; see {journal_path}")
    return journal.stdout, journal_path


def kernel_reports_tdr(log_text):
    return bool(re.search(
        r"aie2_tdr|TDR[^\n]*timeout|device isn't making progress|hwctx[^\n]*restart failed",
        log_text, re.I))


def after_dispatch(work, label, cursor, *, failed, health=None,
                   wait=time.sleep, read=read_kernel_delta):
    """Allow delayed firmware errors to arrive before any health command."""
    wait(10 if failed else 2)
    text, path = read(work, label, cursor)
    if kernel_reports_tdr(text):
        raise RuntimeError(f"TDR in {path}, stop without another device command")
    if health is not None:
        return health(path)
    return path


def self_test():
    for failed in (False, True):
        for result in ("normal", "TDR timeout detected", "unreadable"):
            events = []

            def read(*args):
                events.append("journal")
                if result == "unreadable":
                    raise RuntimeError(result)
                return result, "test.log"

            try:
                after_dispatch(None, "test", "", failed=failed, wait=events.append, read=read,
                               health=lambda path: events.append("health"))
            except RuntimeError as exc:
                if result == "normal" or result.split()[0] not in str(exc):
                    raise
            else:
                if result != "normal":
                    raise AssertionError(f"journal gate accepted {result}")
            expected = [10 if failed else 2, "journal"]
            if result == "normal":
                expected.append("health")
            if events != expected:
                raise AssertionError(f"journal gate: {events} != {expected}")
    return 6
