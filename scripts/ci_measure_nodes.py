"""Record exact pytest node outcomes for a benchmark runner."""

import json
import os
from pathlib import Path


class NodeReport:
    def __init__(self, output):
        self.output = output
        self.outcomes = {}

    def pytest_runtest_logreport(self, report):
        previous = self.outcomes.get(report.nodeid)
        if previous == "failed":
            return
        if previous is None or report.failed or report.skipped:
            self.outcomes[report.nodeid] = report.outcome

    def pytest_sessionfinish(self):
        self.output.write_text(json.dumps(self.outcomes, sort_keys=True) + "\n")


def pytest_configure(config):
    if not hasattr(config, "workerinput"):
        config.pluginmanager.register(NodeReport(Path(os.environ["BENCHMARK_NODE_REPORT"])))

# Two-versus-three-shard benchmark.
