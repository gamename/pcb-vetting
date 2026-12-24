#!/usr/bin/env python3
"""Render a KiCad board with its components mounted, for the CI artifact.

Writes PNG renders (top, bottom, isometric top and isometric bottom) made by
`kicad-cli pcb render` with the stock KiCad 3D model library from the -full
base image, plus a list of footprints whose 3D model is missing, so a part
that does not appear in the pictures is named rather than silently absent.

Advisory only: exit 0 when the renders were written (missing models are
reported, not failed), 2 when a render could not be made.
"""
import argparse
import json
import os
import re
import subprocess
import sys

STOCK_3D = "/usr/share/kicad/3dmodels"

# Older boards name the 3D library with an older KiCad version variable.
# Point all of them at the image's stock library.
MODEL_VARS = {"KICAD%d_3DMODEL_DIR" % v: STOCK_3D for v in range(6, 11)}
MODEL_VARS["KISYS3DMOD"] = STOCK_3D

VIEWS = [
    # name, side, rotate, zoom (below 1 leaves a margin so parts that
    # overhang the board edge, such as USB connectors, stay in frame)
    ("top", "top", None, "0.8"),
    ("bottom", "bottom", None, "0.8"),
    ("iso-top", "top", "-45,0,45", "0.7"),
    ("iso-bottom", "bottom", "45,0,45", "0.7"),
]


def expand(path, project_dir, env):
    def rep(m):
        name = m.group(1) or m.group(2)
        if name == "KIPRJMOD":
            return project_dir
        return env.get(name, m.group(0))
    return re.sub(r"\$\{([^}]+)\}|\$\(([^)]+)\)", rep, path)


def model_inventory(pcb_path, env):
    """List each footprint and whether at least one 3D model file resolves.

    Reads the .kicad_pcb text directly so it works without pcbnew bindings.
    """
    text = open(pcb_path, encoding="utf-8", errors="replace").read()
    project_dir = os.path.dirname(os.path.abspath(pcb_path))
    rows = []
    # Split on top-level footprint blocks.
    starts = [m.start() for m in re.finditer(r"\n\t\(footprint \"", text)]
    starts.append(len(text))
    for i in range(len(starts) - 1):
        block = text[starts[i]:starts[i + 1]]
        lib = re.match(r"\s*\(footprint \"([^\"]+)\"", block)
        ref = re.search(r"\(property \"Reference\" \"([^\"]*)\"", block)
        layer = re.search(r"\n\t\t\(layer \"([^\"]+)\"\)", block)
        models = re.findall(r"\(model \"([^\"]+)\"((?:(?!\n\t\t\(model ).)*)", block, re.S)
        attrs = re.search(r"\n\t\t\(attr ([^)]*)\)", block)
        attr = attrs.group(1).split() if attrs else []
        resolved, missing, hidden = [], [], []
        for path, body in models:
            if re.search(r"\(hide yes\)|\n\t\t\t\(hide\)", body):
                hidden.append(path)
                continue
            full = expand(path, project_dir, env)
            (resolved if os.path.isfile(full) else missing).append(path)
        rows.append({
            "ref": ref.group(1) if ref else "?",
            "footprint": lib.group(1) if lib else "?",
            "side": "bottom" if layer and layer.group(1).startswith("B.") else "top",
            "not_assembled": "board_only" in attr
                             or ("exclude_from_pos_files" in attr and "exclude_from_bom" in attr),
            "models_found": resolved,
            "models_missing": missing,
            "models_hidden": hidden,
        })
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pcb")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--width", type=int, default=2000)
    ap.add_argument("--height", type=int, default=1500)
    ap.add_argument("--quality", default="high")
    a = ap.parse_args()

    os.makedirs(a.out_dir, exist_ok=True)
    env = dict(os.environ)
    for k, v in MODEL_VARS.items():
        env.setdefault(k, v)

    made, failed, log = [], [], []
    for name, side, rot, zoom in VIEWS:
        png = os.path.join(a.out_dir, "board-%s.png" % name)
        cmd = ["kicad-cli", "pcb", "render", "--side", side, "--quality", a.quality,
               "-w", str(a.width), "-h", str(a.height), "--background", "opaque", "--zoom", zoom, "-o", png]
        if rot:
            cmd += ["--rotate", rot, "--perspective"]
        cmd.append(a.pcb)
        p = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, errors="replace", timeout=900)
        log.append("$ %s\n%s" % (" ".join(cmd), p.stdout))
        if p.returncode == 0 and os.path.isfile(png) and os.path.getsize(png) > 0:
            made.append(os.path.basename(png))
        else:
            failed.append(name)

    inv = model_inventory(a.pcb, env)
    # Footprints that should show a part but will not: no model at all, or
    # every listed model missing. Footprints nothing gets soldered to
    # (board-only, or left out of both BOM and position files, such as
    # mounting holes, logos and bare test pads) are expected to have none.
    no_model = [r for r in inv if not r["not_assembled"] and not r["models_found"]]

    json.dump({"renders": made, "failed_views": failed, "footprints": len(inv),
               "without_model": no_model}, open(os.path.join(a.out_dir, "board-render.json"), "w"), indent=1)
    open(os.path.join(a.out_dir, "board-render.log"), "w").write("\n".join(log))

    md = ["Renders (components mounted, KiCad stock 3D library plus the project's own models):", ""]
    for f in made:
        md.append("![%s](board-render/%s)" % (f, f))
    if failed:
        md.append("")
        md.append("Views that could not be rendered: %s (see board-render/board-render.log)." % ", ".join(failed))
    md.append("")
    if no_model:
        md.append("%d footprint(s) will not appear as a mounted part, because no 3D model was found:" % len(no_model))
        md.append("")
        md.append("| Ref | Side | Footprint | Missing model path |")
        md.append("|---|---|---|---|")
        for r in sorted(no_model, key=lambda r: r["ref"]):
            md.append("| %s | %s | %s | %s |" % (r["ref"], r["side"], r["footprint"],
                                              ", ".join(r["models_missing"]) or "none set"))
    else:
        md.append("Every assembled footprint has a 3D model, so every part appears in the renders.")
    open(os.path.join(a.out_dir, "board-render.md"), "w").write("\n".join(md) + "\n")

    print("%d of %d views rendered; %d of %d footprints have no 3D model" %
          (len(made), len(VIEWS), len(no_model), len(inv)))
    return 0 if made and not failed else 2


if __name__ == "__main__":
    sys.exit(main())
