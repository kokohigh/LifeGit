#!/usr/bin/env python3
"""Check repository-local Markdown links and deployment template completeness."""
import json
import re
from pathlib import Path

from render_deploy import render


def main():
    root = Path(__file__).resolve().parents[1]
    failures = []
    documents = [root / "README.md", *(root / "docs").glob("*.md"), *(root / "deploy").glob("*.md")]
    for document in documents:
        for label, target in re.findall(r"\[([^\]]+)\]\(([^)]+)\)", document.read_text()):
            if "://" in target or target.startswith("mailto:"):
                continue
            file, _, anchor = target.partition("#")
            destination = (document.parent / file).resolve() if file else document
            if not destination.is_file() or root not in destination.parents:
                failures.append(f"{document.relative_to(root)}: missing local link target")
                continue
            if anchor and destination.suffix == ".md":
                headings = []
                for title in re.findall(r"^#+ (.+)$", destination.read_text(), re.M):
                    title = re.sub(r"[^\w\s-]", "", title.lower()).replace(" ", "-")
                    headings.append(title)
                if anchor not in headings:
                    failures.append(f"{document.relative_to(root)}: missing local heading")
    files = render(json.loads((root / "deploy/settings.json.example").read_text()), root / "deploy")
    for name, content in files.items():
        if re.search(r"@[A-Z_]+@", content):
            failures.append(f"{name}: unresolved template field")
        if name.endswith(".conf") and content.count("{") != content.count("}"):
            failures.append(f"{name}: unbalanced configuration braces")
        if name.endswith(".service"):
            for section in ("[Unit]", "[Service]", "[Install]"):
                if section not in content:
                    failures.append(f"{name}: missing service section")
    if failures:
        raise SystemExit("\n".join(failures))
    print(f"Validated {len(documents)} Markdown files and {len(files)} rendered templates")


if __name__ == "__main__":
    main()
