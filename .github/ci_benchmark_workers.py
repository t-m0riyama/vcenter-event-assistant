from collections import defaultdict
import json
import time


_started = 0.0
_workers = defaultdict(lambda: {"seconds": 0.0, "last_report_s": 0.0, "cases": 0, "route_cases": 0})


def pytest_sessionstart(session):
    global _started
    _started = time.monotonic()


def pytest_runtest_logreport(report):
    worker = getattr(report, "worker_id", None)
    if worker is None:
        return
    info = _workers[worker]
    info["last_report_s"] = round(time.monotonic() - _started, 3)
    info["seconds"] += report.duration
    if report.when == "teardown":
        info["cases"] += 1
        if report.nodeid.startswith("tests/test_route_policy.py::"):
            info["route_cases"] += 1


def pytest_terminal_summary(terminalreporter):
    if _workers:
        for info in _workers.values():
            info["seconds"] = round(info["seconds"], 3)
        terminalreporter.write_line("benchmark workers=" + json.dumps(_workers, sort_keys=True))

# Benchmark trial 5.
