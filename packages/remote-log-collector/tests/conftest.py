import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

# BSD の stat は -c を、head は 0 バイトの指定を受けない。プラグインが使う形だけを読み替える。
BSD_COMMANDS = {
    "stat": """exec /usr/bin/stat -L -f "$(printf %s "$3" | sed 's/%s/%z/;s/%Y/%m/;s/%n/%N/')" "$4" """,
    "head": """if [ "$*" = "-c 0" ]; then exit 0; fi; exec /usr/bin/head "$@" """,
}


@pytest.fixture(scope="session")
def shell_env(tmp_path_factory):
    """収集のコマンドを手元のシェルで動かす環境。GNU 形式の stat が無ければ、読み替えを足す。"""
    environment = {**os.environ, "LC_ALL": "C"}
    if subprocess.run(["stat", "-L", "-c", "%s", "."], capture_output=True).returncode:
        folder = tmp_path_factory.mktemp("bin")
        for name, script in BSD_COMMANDS.items():
            (folder / name).write_text(f"#!/bin/sh\n{script}\n")
            (folder / name).chmod(0o755)
        environment["PATH"] = f"{folder}{os.pathsep}{environment['PATH']}"
    return environment
