#!/usr/bin/env python3
"""Install the repository pre-push guard while chaining existing hooks unchanged."""
import os
import subprocess
from pathlib import Path


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def main():
    root = Path(git("rev-parse", "--show-toplevel"))
    common = Path(git("rev-parse", "--git-common-dir")).resolve()
    target = common / "lifegit-security-hooks"
    marker = target / ".lifegit-managed"
    existing_setting = subprocess.run(["git", "config", "--get", "core.hooksPath"], capture_output=True, text=True).stdout.strip()
    if existing_setting and Path(existing_setting).resolve() == target:
        if not marker.exists() or not (target / "pre-push").is_file():
            raise SystemExit("Managed hook directory is incomplete; refusing to overwrite it")
        print("Sensitive-information hook already installed")
        return
    original = Path(git("rev-parse", "--git-path", "hooks")).resolve()
    target.mkdir(mode=0o700, exist_ok=False)
    # Preserve the rest of the hook family rather than disabling it with hooksPath.
    if original.is_dir():
        for hook in original.iterdir():
            if hook.is_file() and not hook.name.endswith(".sample") and hook.name != "pre-push":
                (target / hook.name).symlink_to(hook)
    prior = original / "pre-push"
    wrapper = "#!/usr/bin/env python3\n# LifeGit managed hook; previous hooks are never overwritten.\n"
    wrapper += "import pathlib, subprocess, sys\ndata = sys.stdin.buffer.read()\n"
    wrapper += f"prior = pathlib.Path({str(prior)!r})\n"
    wrapper += "if prior.is_file() and prior.stat().st_mode & 0o111:\n"
    wrapper += "    result = subprocess.run([str(prior), *sys.argv[1:]], input=data)\n"
    wrapper += "    if result.returncode: sys.exit(result.returncode)\n"
    wrapper += "root = subprocess.check_output(['git','rev-parse','--show-toplevel'], text=True).strip()\n"
    wrapper += "checker = pathlib.Path(root) / 'scripts/check_sensitive.py'\n"
    wrapper += "if not checker.is_file():\n    print('Sensitive-information checker missing; push refused', file=sys.stderr)\n    sys.exit(2)\n"
    wrapper += "sys.exit(subprocess.run([sys.executable, str(checker), '--pre-push', sys.argv[1]], input=data).returncode)\n"
    with (target / "pre-push").open("x") as output:
        output.write(wrapper)
    (target / "pre-push").chmod(0o700)
    marker.touch(mode=0o600)
    subprocess.run(["git", "config", "--local", "core.hooksPath", str(target)], check=True)
    print("Sensitive-information hook installed; existing hooks retained")


if __name__ == "__main__":
    main()
