#!/usr/bin/env python3
"""Footprint provenance, automated part (Tennis's standing check, Dec 16, 2026).

Rule: a footprint is trusted only if it is an unmodified KiCad stock library
footprint. Silkscreen-only edits still count as stock. Every other footprint
(project *.pretty, hand-drawn, script-generated, downloaded, or stock edited
in place beyond silkscreen) is UNVERIFIED until checked against the maker's
drawing.

This script never reports VERIFIED. Its results are:
  STOCK       - the footprint's library nickname maps (through the project's
                fp-lib-table, else the global table) to the KiCad stock
                library of the same name, and the board footprint equals the
                stock copy apart from silkscreen: pads, drills, mask/paste
                margins, copper, courtyard, fab and other non-silk graphics,
                footprint zones and visible fields are equal.
  UNVERIFIED  - anything else. A human must compare it with the maker's
                land-pattern drawing (pin 1, every pad, thermal pads,
                connector pitch / row spacing / position against the mating
                part). MISMATCH or NO DRAWING FOUND from that human step is a
                fab blocker.

Approach derived from the read-only padcmp.py / stockdiff.py comparisons
(pcbnew), generalised: no hard-coded board or project library paths, and the
comparison covers non-silk graphics, zones, fields and attributes, not only pads.

Usage: footprint_provenance.py BOARD.kicad_pcb --out-dir DIR [--stock DIR]
Writes DIR/footprint-provenance.json and DIR/footprint-provenance.md.
Exit: 0 when the comparison ran (UNVERIFIED is a review item, not an
automated failure); 2 if the board could not be loaded.
"""
import argparse
import json
import os
import re
import sys

import pcbnew

MM = pcbnew.ToMM
R = 4  # 0.0001 mm


def r(v):
    return round(MM(v), R)


def unq(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    return s


def parse_lib_table(path):
    out = {}
    if not path or not os.path.isfile(path):
        return out
    txt = open(path, encoding="utf-8").read()
    for m in re.finditer(r"\(lib\s(.*?)\)\s*(?=\(lib\s|\)\s*$)", txt, re.S):
        body = m.group(1)
        n = re.search(r'\(name\s+("(?:[^"\\\\]|\\\\.)*"|[^\s)]+)\)', body)
        u = re.search(r'\(uri\s+("(?:[^"\\\\]|\\\\.)*"|[^\s)]+)\)', body)
        if n and u:
            out[unq(n.group(1))] = unq(u.group(1))
    return out


def expand(uri, proj_dir, stock):
    env = dict(os.environ)
    env.setdefault("KICAD10_FOOTPRINT_DIR", stock)
    env["KIPRJMOD"] = proj_dir
    p = re.sub(r"\$\{([^}]+)\}", lambda m: env.get(m.group(1), m.group(0)), uri)
    if not os.path.isabs(p):
        p = os.path.join(proj_dir, p)
    return os.path.normpath(p)


def layer_name(board, layer):
    try:
        return board.GetLayerName(layer) if board is not None else pcbnew.LayerName(layer)
    except Exception:
        return pcbnew.LayerName(layer)


def is_silk(name):
    return name.endswith(".Silkscreen") or name.endswith(".SilkS")


def pad_rec(fp, p):
    board = fp.GetBoard()
    pos = p.GetFPRelativePosition()
    try:
        sz = p.GetSize(pcbnew.PADSTACK.ALL_LAYERS)
    except Exception:
        sz = p.GetSize()
    try:
        shp = int(p.GetShape(pcbnew.PADSTACK.ALL_LAYERS))
    except Exception:
        shp = int(p.GetShape())
    try:
        rr = round(p.GetRoundRectRadiusRatio(pcbnew.PADSTACK.ALL_LAYERS), 4)
    except Exception:
        rr = None
    drill = p.GetDrillSize()
    off = p.GetOffset()
    return {
        "num": p.GetNumber(),
        "x": r(pos.x), "y": r(pos.y),
        "w": r(sz.x), "h": r(sz.y),
        "shape": shp, "rr": rr,
        "rot": round(p.GetFPRelativeOrientation().AsDegrees() % 360, 3),
        "drill_w": r(drill.x), "drill_h": r(drill.y),
        "drill_shape": int(p.GetDrillShape()),
        "off_x": r(off.x), "off_y": r(off.y),
        "attr": int(p.GetAttribute()),
        "layers": sorted(layer_name(board, l) for l in p.GetLayerSet().Seq()),
        "mask": str(p.GetLocalSolderMaskMargin()),
        "paste": str(p.GetLocalSolderPasteMargin()),
        "paste_ratio": str(p.GetLocalSolderPasteMarginRatio()),
    }


def poly_pts(shape):
    try:
        if shape.GetShape() == pcbnew.SHAPE_T_POLY:
            ps = shape.GetPolyShape()
            out = []
            for k in range(ps.OutlineCount()):
                o = ps.COutline(k)
                out.append(tuple((r(o.CPoint(i).x), r(o.CPoint(i).y)) for i in range(o.PointCount())))
            return tuple(out)
    except Exception:
        return ("poly?",)
    return ()


def gfx_rec(fp, g):
    board = fp.GetBoard()
    L = layer_name(board, g.GetLayer())
    cls = g.GetClass()
    if cls in ("PCB_SHAPE", "FP_SHAPE"):
        st = g.GetShape()
        mid = ()
        try:
            if st == pcbnew.SHAPE_T_ARC:
                m = g.GetArcMid()
                mid = (r(m.x), r(m.y))
        except Exception:
            pass
        s, e = g.GetStart(), g.GetEnd()
        try:
            fill = int(g.GetFillMode())
        except Exception:
            fill = None
        return ("shape", L, int(st), r(s.x), r(s.y), r(e.x), r(e.y), mid, r(g.GetWidth()), fill, poly_pts(g))
    if cls in ("PCB_TEXT", "FP_TEXT", "PCB_TEXTBOX", "FP_TEXTBOX"):
        pos = g.GetPosition()
        return ("text", L, g.GetText(), r(pos.x), r(pos.y),
                round(g.GetTextAngle().AsDegrees() % 360, 2), bool(g.IsVisible()), bool(g.IsMirrored()))
    return ("other", L, cls)


ALL_CU = None


def zone_rec(fp, z, copper_layers=None):
    """copper_layers: the board's copper layer names. A footprint zone on every
    copper layer is stored by the library as all copper layers (F, B, In1..In30)
    and KiCad trims it to the board's copper layers when the footprint is placed,
    so both are recorded as 'ALL_BOARD_COPPER'."""
    global ALL_CU
    board = fp.GetBoard()
    names = set(layer_name(board, l) for l in z.GetLayerSet().Seq())
    if ALL_CU is None:
        ALL_CU = set(pcbnew.LayerName(l) for l in pcbnew.LSET.AllCuMask().Seq())
    if names == ALL_CU or (copper_layers and names == set(copper_layers)):
        layers = ("ALL_BOARD_COPPER",)
    else:
        layers = tuple(sorted(names))
    pts = []
    try:
        o = z.Outline()
        for i in range(o.OutlineCount()):
            ol = o.Outline(i)
            pts.append(tuple((r(ol.CPoint(k).x), r(ol.CPoint(k).y)) for k in range(ol.PointCount())))
    except Exception:
        pts.append(("?",))
    flags = tuple(bool(getattr(z, m)()) for m in ("GetIsRuleArea", "GetDoNotAllowTracks", "GetDoNotAllowVias",
                                                   "GetDoNotAllowPads", "GetDoNotAllowZoneFills",
                                                   "GetDoNotAllowFootprints"))
    return (layers, tuple(pts), flags)


def field_rec(fp, f):
    board = fp.GetBoard()
    pos = f.GetFPRelativePosition()
    return (f.GetName(), layer_name(board, f.GetLayer()), bool(f.IsVisible()), r(pos.x), r(pos.y))


def snapshot(fp, copper_layers=None):
    return {
        "pads": [pad_rec(fp, p) for p in fp.Pads()],
        "gfx": [gfx_rec(fp, g) for g in fp.GraphicalItems()],
        "zones": [zone_rec(fp, z, copper_layers) for z in fp.Zones()],
        "fields": [field_rec(fp, f) for f in fp.GetFields()],
        "attrs": int(fp.GetAttributes()) & (pcbnew.FP_SMD | pcbnew.FP_THROUGH_HOLE),
    }


def normalise(fp):
    c = pcbnew.FOOTPRINT(fp)
    if c.IsFlipped():
        c.Flip(c.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
    c.SetOrientationDegrees(0)
    c.SetPosition(pcbnew.VECTOR2I(0, 0))
    return c


def diff_pads(a, b):
    out = []
    if len(a) != len(b):
        out.append("pad count %d on board vs %d in stock" % (len(a), len(b)))
    used = set()
    for pa in a:
        best = None
        for i, pb in enumerate(b):
            if i not in used and pb["num"] == pa["num"] and pb["x"] == pa["x"] and pb["y"] == pa["y"]:
                best = i
                break
        if best is None:
            out.append("pad %s at (%s, %s): no pad with this number at this position in stock" % (pa["num"], pa["x"], pa["y"]))
            continue
        used.add(best)
        pb = b[best]
        for k in pa:
            if pa[k] != pb[k]:
                out.append("pad %s %s: board=%s stock=%s" % (pa["num"], k, pa[k], pb[k]))
    for i, pb in enumerate(b):
        if i not in used and not any(pa["num"] == pb["num"] and pa["x"] == pb["x"] and pa["y"] == pb["y"] for pa in a):
            out.append("pad %s at (%s, %s): in stock but not on board" % (pb["num"], pb["x"], pb["y"]))
    return out


def layer_of(rec):
    if isinstance(rec, tuple) and len(rec) > 1 and isinstance(rec[1], str):
        return rec[1]
    if isinstance(rec, tuple) and rec and isinstance(rec[0], tuple):
        return " ".join(rec[0])
    return ""


def compare(bs, ss):
    pads = diff_pads(bs["pads"], ss["pads"])
    nonsilk, silk = [], []
    a, b = set(bs["gfx"]), set(ss["gfx"])
    for x in sorted(a - b, key=repr):
        (silk if is_silk(layer_of(x)) else nonsilk).append("board-only %r" % (x,))
    for x in sorted(b - a, key=repr):
        (silk if is_silk(layer_of(x)) else nonsilk).append("stock-only %r" % (x,))
    a, b = set(bs["zones"]), set(ss["zones"])
    for x in sorted(a - b, key=repr):
        (silk if is_silk(layer_of(x)) else nonsilk).append("board-only zone %r" % (x,))
    for x in sorted(b - a, key=repr):
        (silk if is_silk(layer_of(x)) else nonsilk).append("stock-only zone %r" % (x,))
    fa = {f[0]: f for f in bs["fields"]}
    fb = {f[0]: f for f in ss["fields"]}
    for name in sorted(set(fa) | set(fb)):
        x, y = fa.get(name), fb.get(name)
        if x == y:
            continue
        if x is None or y is None:
            present = x or y
            if not present[2] and name not in ("Reference", "Value"):
                continue  # invisible metadata field added by the schematic (LCSC, MPN ...)
        layers = [t[1] for t in (x, y) if t]
        msg = "field %s: board=%s stock=%s" % (name, x, y)
        (silk if all(is_silk(l) for l in layers) else nonsilk).append(msg)
    if bs["attrs"] != ss["attrs"]:
        nonsilk.append("footprint type attribute differs: board=%s stock=%s" % (bs["attrs"], ss["attrs"]))
    return pads, nonsilk, silk


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("board")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--stock", default=os.environ.get("KICAD10_FOOTPRINT_DIR", "/usr/share/kicad/footprints"))
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    try:
        b = pcbnew.LoadBoard(a.board)
    except Exception as e:
        b = None
        print("cannot load board:", e, file=sys.stderr)
    if b is None:
        print("cannot load board: " + a.board, file=sys.stderr)
        return 2
    proj_dir = os.path.dirname(os.path.abspath(a.board))
    stock = os.path.normpath(a.stock)
    proj_table = parse_lib_table(os.path.join(proj_dir, "fp-lib-table"))
    glob_table = {}
    for g in (os.path.expanduser("~/.config/kicad/10.0/fp-lib-table"),
              "/home/kicad/.config/kicad/10.0/fp-lib-table"):
        glob_table.update(parse_lib_table(g))

    cu = [pcbnew.LayerName(l) for l in b.GetEnabledLayers().CuStack()]
    rows = []
    for fp in b.GetFootprints():
        fid = fp.GetFPID()
        lib = str(fid.GetLibNickname())
        name = str(fid.GetLibItemName())
        row = {"ref": fp.GetReference(), "footprint": "%s:%s" % (lib, name),
               "side": "B" if fp.IsFlipped() else "F"}
        stock_dir = os.path.join(stock, lib + ".pretty")
        stock_file = os.path.join(stock_dir, name + ".kicad_mod")
        lib_is_stock = os.path.isdir(stock_dir)
        if lib in proj_table:
            resolved, src = expand(proj_table[lib], proj_dir, stock), "project fp-lib-table"
        elif lib in glob_table:
            resolved, src = expand(glob_table[lib], proj_dir, stock), "global fp-lib-table"
        elif lib_is_stock:
            resolved, src = stock_dir, "nickname not in any fp-lib-table; assumed stock path"
        else:
            resolved, src = None, "not found"
        row["library_source"] = src
        row["library_path"] = resolved
        maps_to_stock = bool(resolved) and os.path.normpath(resolved) == stock_dir and lib_is_stock
        bs = snapshot(normalise(fp), cu)
        row["pads"] = len(bs["pads"])
        if not maps_to_stock:
            row["result"] = "UNVERIFIED"
            row["reason"] = ("library nickname '%s' resolves to %s, not the stock library" % (lib, resolved)
                             if lib_is_stock else
                             "not a KiCad stock library (project, downloaded or hand-made footprint)")
            rows.append(row)
            continue
        st = pcbnew.FootprintLoad(stock_dir, name) if os.path.isfile(stock_file) else None
        if st is None:
            row["result"] = "UNVERIFIED"
            row["reason"] = "stock library '%s' has no loadable footprint named '%s'" % (lib, name)
            rows.append(row)
            continue
        st.SetPosition(pcbnew.VECTOR2I(0, 0))
        pads, nonsilk, silk = compare(bs, snapshot(st, cu))
        row["pad_diffs"] = pads
        row["nonsilk_diffs"] = nonsilk
        row["silk_diffs_count"] = len(silk)
        if pads or nonsilk:
            row["result"] = "UNVERIFIED"
            row["reason"] = "stock footprint edited in place beyond silkscreen"
        else:
            row["result"] = "STOCK"
            row["reason"] = ("unmodified KiCad stock footprint" if not silk
                             else "KiCad stock footprint with silkscreen-only edits (%d)" % len(silk))
        rows.append(row)

    def key(rw):
        m = re.match(r"([^\d]*)(\d*)", rw["ref"])
        return (m.group(1), int(m.group(2) or 0))
    rows.sort(key=key)
    n_stock = sum(1 for x in rows if x["result"] == "STOCK")
    n_unv = sum(1 for x in rows if x["result"] == "UNVERIFIED")
    summary = {"board": os.path.basename(a.board), "stock_dir": stock, "kicad": pcbnew.Version(),
               "footprints": len(rows), "stock": n_stock, "unverified": n_unv, "rows": rows}
    json.dump(summary, open(os.path.join(a.out_dir, "footprint-provenance.json"), "w"), indent=1)

    md = ["Stock library: `%s` (KiCad %s). Footprints: %d. STOCK: %d. UNVERIFIED: %d.\n" %
          (stock, pcbnew.Version(), len(rows), n_stock, n_unv),
          "| Ref | Side | Footprint | Automated result | Why |", "|---|---|---|---|---|"]
    for x in rows:
        md.append("| %s | %s | %s | %s | %s |" % (x["ref"], x["side"], x["footprint"], x["result"], x["reason"]))
    md.append("")
    for x in rows:
        d = (x.get("pad_diffs") or []) + (x.get("nonsilk_diffs") or [])
        if d:
            md.append("- %s (%s) differences from stock:" % (x["ref"], x["footprint"]))
            for t in d[:12]:
                md.append("  - `%s`" % t.replace("`", "'"))
            if len(d) > 12:
                md.append("  - ... %d more (see JSON)" % (len(d) - 12))
    if n_unv:
        md.append("")
        md.append("**Human step still required for every UNVERIFIED footprint.** Compare each against the maker's "
                  "land-pattern drawing and fill in:")
        md.append("")
        md.append("| Ref | Footprint | Source drawing | Pads checked | Worst deviation | Result (VERIFIED / MISMATCH / NO DRAWING FOUND) |")
        md.append("|---|---|---|---|---|---|")
        seen = {}
        for x in rows:
            if x["result"] == "UNVERIFIED":
                seen.setdefault(x["footprint"], []).append(x["ref"])
        for f, refs in seen.items():
            md.append("| %s | %s | | | | |" % (", ".join(refs), f))
    md.append("")
    md.append("STOCK is not VERIFIED: this check compares against the KiCad stock library, not against the "
              "maker's drawing, and it never marks a footprint VERIFIED. MISMATCH or NO DRAWING FOUND from "
              "the drawing comparison is a fab blocker.")
    open(os.path.join(a.out_dir, "footprint-provenance.md"), "w").write("\n".join(md) + "\n")
    print("footprint provenance: %d footprints, %d STOCK, %d UNVERIFIED" % (len(rows), n_stock, n_unv))
    return 0


if __name__ == "__main__":
    sys.exit(main())
