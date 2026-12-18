"""Generate a reviewable patch without writing to a Compose project."""

import argparse
import difflib
import json
import math
from pathlib import Path

import yaml


def propose(source, service, recommendation, name="compose.yaml"):
    def child(mapping, key):
        nodes = [v for k, v in mapping.value if k.value == key]
        if len(nodes) != 1 or not isinstance(nodes[0], yaml.MappingNode):
            raise ValueError(f"Expected one mapping for {key}")
        return nodes[0]

    document = yaml.compose(source, Loader=yaml.SafeLoader)
    services = child(document, "services")
    node = child(services, service)
    if node.flow_style or any(n is node for k, n in services.value if k.value != service):
        raise ValueError("Use a standalone block-style service")
    if node.start_mark.index < next(k.end_mark.index for k, _ in services.value if k.value == service):
        raise ValueError("Cannot safely edit an alias")
    lines = source.splitlines(keepends=True)
    cpus = float(recommendation["recommended_cpu_pct"]) / 100
    memory = int(recommendation["recommended_memory_bytes"])
    if not math.isfinite(cpus) or cpus < 0.001 or memory < 6 * 1024**2:
        raise ValueError("Recommendation below minimum Docker limits")
    values = {"cpus": f'"{cpus:.6f}"', "mem_limit": str(memory)}
    if any(k.value in ("deploy", "<<") for k, _ in node.value):
        raise ValueError("Review inherited or deploy limits manually")
    for key, value in node.value:
        if key.value in values:
            if not isinstance(value, yaml.ScalarNode) or value.start_mark.line != key.start_mark.line:
                raise ValueError("Expected a single-line limit")
            i = value.start_mark.line
            lines[i] = lines[i][:value.start_mark.column] + values.pop(key.value) + lines[i][value.end_mark.column:]
    first = node.value[0][0].start_mark
    lines[first.line:first.line] = [
        " " * first.column + key + ": " + value + "\n" for key, value in values.items()
    ]
    return "".join(difflib.unified_diff(source.splitlines(True), lines, "a/" + name, "b/" + name))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("compose", type=Path)
    parser.add_argument("service")
    parser.add_argument("recommendation", type=Path)
    args = parser.parse_args()
    print(propose(args.compose.read_text(), args.service, json.loads(args.recommendation.read_text()),
                  args.compose.name), end="")
