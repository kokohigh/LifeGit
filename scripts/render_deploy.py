#!/usr/bin/env python3
"""Render deployment templates to a new directory outside this repository."""
import argparse
import json
import re
from pathlib import Path


def render(config, templates):
    result = {}
    for path in sorted(templates.glob("*.template")):
        text = path.read_text()
        keys = set(re.findall(r"@([A-Z_]+)@", text))
        for key in keys:
            value = config.get(key)
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_./:%-]+", value):
                raise ValueError(f"Missing or unsafe template value: {key}")
            text = text.replace(f"@{key}@", value)
        if re.search(r"@[A-Z_]+@", text):
            raise ValueError("Unresolved placeholder")
        result[path.name.removesuffix(".template")] = text
    if not result:
        raise ValueError("No templates found")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    if output == root or root in output.parents:
        parser.error("Rendered configurations must stay outside the repository")
    try:
        files = render(json.loads(args.config.read_text()), root / "deploy")
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name, content in files.items():
            target = output / name
            target.write_text(content)
            target.chmod(0o600)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"Rendered {len(files)} configurations outside the repository")


if __name__ == "__main__":
    main()
