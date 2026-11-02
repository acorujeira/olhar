"""Thin wrapper around the WhiteboxTools command-line program (installed in the pixi env)."""
import os
import shutil
import subprocess


def exe():
    p = shutil.which("whitebox_tools")
    if not p:
        raise RuntimeError("whitebox_tools not found on PATH (run through `pixi run`)")
    return p


def run(tool, wd, **args):
    cmd = [exe(), f"--run={tool}", f"--wd={wd}", "-v=false"]
    for k, v in args.items():
        if v is True:
            cmd.append(f"--{k}")
        elif v is False or v is None:
            continue
        else:
            cmd.append(f"--{k}={v}")
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or "Error" in r.stdout[-400:]:
        raise RuntimeError(f"WhiteboxTools {tool} failed: {(r.stderr or r.stdout)[-600:]}")
    return r.stdout


def clean(*paths):
    for p in paths:
        for ext in ("", ".aux.xml"):
            if os.path.exists(p + ext):
                os.remove(p + ext)
