"""Block new diagnostic occurrences while existing findings are being fixed."""

from collections import Counter
from pathlib import Path
import re
import subprocess
import sys


def findings(root, tool):
    args = {
        "black": ["--check", "--diff", "--workers", "2"],
        "flake8": ["--max-line-length=100"],
        "mypy": ["--python-version", "3.12", "--no-incremental", "--no-color-output"],
    }
    result = subprocess.run(
        [sys.executable, "-m", tool, *args[tool], "src", "tests"],
        cwd=root, capture_output=True, text=True,
    )
    issues = Counter()
    path = None
    for line in result.stdout.splitlines():
        line = line.lstrip("\ufeff")
        if tool == "black":
            if line.startswith("--- "):
                path = line[4:].split("\t")[0].removeprefix(str(root) + "/")
            elif path and line.startswith(("+", "-")) and not line.startswith("+++ "):
                issues[(path, line)] += 1
        elif match := re.match(r"(.+?\.py):\d+:(?:\d+:)? (.*)", line):
            if tool == "flake8" or match[2].startswith("error:"):
                issues[(match[1], match[2])] += 1
    if result.returncode not in (0, 1) or (result.returncode and not issues):
        raise RuntimeError(result.stderr + result.stdout)
    return issues


if __name__ == "__main__":
    reference = Path(sys.argv[1]).resolve()
    failed = False
    for name in ("black", "flake8", "mypy"):
        before = findings(reference, name)
        after = findings(Path.cwd(), name)
        new = after - before
        print(name, "existing", sum(before.values()), "new", sum(new.values()))
        for file, message in new:
            print(file, message)
        failed |= bool(new)
    sys.exit(int(failed))
