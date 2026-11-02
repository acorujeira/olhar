"""Runs stages in order. A stage is skipped when its config and inputs are unchanged since its last run."""
import hashlib
import json
import os
import time
import traceback

from .stages import hydrology, terrain
from .status import Status

STAGES = {"terrain": terrain, "hydrology": hydrology}
ORDER = ["terrain", "hydrology"]


def _key(site, mod):
    sec = site.section(mod.NAME, mod.DEFAULTS)
    inputs = [(p, os.path.getsize(p), int(os.path.getmtime(p))) for p in mod.inputs(site) if os.path.exists(p)]
    blob = json.dumps({"v": mod.VERSION, "sec": sec, "window": site.window, "res": site.res,
                       "crs": site.crs, "inputs": inputs}, sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()


def run(site, stages=None, force=False):
    st = Status(site)
    state_path = os.path.join(site.out, ".state.json")
    try:
        state = json.load(open(state_path))
    except Exception:
        state = {}
    try:
        for name in ORDER:
            if stages and name not in stages:
                continue
            mod = STAGES[name]
            key = _key(site, mod)
            outs = mod.outputs(site)
            if not force and state.get(name) == key and all(os.path.exists(o) for o in outs):
                st.log(f"[{name}] up to date, skipped")
                continue
            state.pop(name, None)  # a stage stopped half-way must rerun next time
            json.dump(state, open(state_path, "w"), indent=1)
            st.set(stage=name, step="start", progress=0.0)
            t = time.time()
            mod.run(site, st)
            secs = round(time.time() - t, 1)
            state[name] = key
            json.dump(state, open(state_path, "w"), indent=1)
            st.data["stages_done"].append({"stage": name, "seconds": secs})
            st.log(f"[{name}] done in {secs} s")
        st.set(state="done", stage=None, step=None, progress=1.0)
        st.log("run finished")
        return True
    except KeyboardInterrupt:
        st.set(state="stopped")
        st.log("stopped")
        return False
    except Exception as e:
        st.set(state="failed", error=f"{type(e).__name__}: {e}")
        st.log("FAILED: " + traceback.format_exc().strip().splitlines()[-1])
        with open(st.log_path, "a") as f:
            f.write(traceback.format_exc())
        return False
