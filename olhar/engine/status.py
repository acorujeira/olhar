"""Run status and output manifest, written atomically so a viewer can read them at any time.

status.json   what the run is doing now (stage, step, progress, recent log lines)
manifest.json every output layer, with display name, group, style and draw order
run.log       full log
"""
import json
import os
import time


def _atomic_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


class Status:
    def __init__(self, site):
        self.out = site.out
        os.makedirs(self.out, exist_ok=True)
        self.path = os.path.join(self.out, "status.json")
        self.log_path = os.path.join(self.out, "run.log")
        self.man_path = os.path.join(self.out, "manifest.json")
        self.data = {
            "site": site.name,
            "state": "running",
            "started": time.strftime("%Y-%m-%d %H:%M:%S"),
            "updated": None,
            "stage": None,
            "step": None,
            "progress": 0.0,
            "pid": os.getpid(),
            "window": list(site.window),
            "crs": site.crs,
            "stages_done": [],
            "log": [],
        }
        try:
            with open(self.man_path) as f:
                self.manifest = json.load(f)
        except Exception:
            self.manifest = {"site": site.name, "crs": site.crs, "layers": []}
        self.write()

    def write(self):
        self.data["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _atomic_json(self.path, self.data)

    def log(self, msg):
        line = f"{time.strftime('%H:%M:%S')}  {msg}"
        print(line, flush=True)
        with open(self.log_path, "a") as f:
            f.write(line + "\n")
        self.data["log"] = (self.data["log"] + [line])[-12:]
        self.write()

    def step(self, step, progress=None):
        self.data["step"] = step
        if progress is not None:
            self.data["progress"] = round(float(progress), 3)
        self.log(f"[{self.data['stage']}] {step}")

    def set(self, **kw):
        self.data.update(kw)
        self.write()

    def output(self, path, name, group, style=None, layer=None, visible=True, z=0):
        """Register an output for viewers. z: higher draws on top."""
        rel = os.path.relpath(path, self.out)
        key = rel + (f"|{layer}" if layer else "")
        entry = {"key": key, "path": rel, "layer": layer, "name": name, "group": group,
                 "style": style, "visible": visible, "z": z,
                 "written": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.manifest["layers"] = [e for e in self.manifest["layers"] if e["key"] != key] + [entry]
        _atomic_json(self.man_path, self.manifest)
