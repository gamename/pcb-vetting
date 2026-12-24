#!/usr/bin/env python3
"""No-consignment check (Tennis's ironclad rule, Dec 16, 2026).

No component is ever consigned except by Tennis's explicit exception. Every
component must be soldered onto the board by JLC. The only exception is the
Walter card itself, which plugs into headers; those headers and everything
else must be soldered by JLC.

Flags, per board footprint and schematic symbol:
  FLAG    DNP set (board or schematic)
  FLAG    excluded from the BOM, or excluded from position files (JLC would
          not place it), unless the footprint is a bare copper feature with no
          paste and no plated hole (e.g. a bare test pad), which is NOTE
  FLAG    any field, value or description containing consigned / consign /
          hand-solder / hand solder / hand soldered / customer supplied /
          do not place / not assembled (bare copper features: NOTE)
  FLAG    assembled part (in BOM, not DNP) with no LCSC number: JLC cannot
          source and place it from the assembly BOM
  FLAG    through-hole part while cpl_include_tht is false (the fab gate's JLC
          BOM/CPL then omit through-hole parts)
  NOTE    excluded from the BOM/position files and a bare copper feature
  ALLOWED_EXCEPTION  the Walter card itself (value, footprint or description
          names the Walter card/module/unit, and it is not a header/socket)

Schematic symbols are read with a small S-expression reader, including
hierarchical sub-sheets.

Usage: no_consignment.py PROJECT_DIR --out-dir DIR [--cpl-include-tht]
Writes DIR/no-consignment.json and DIR/no-consignment.md.
Exit: 1 if any FLAG, 0 otherwise, 2 on error.
"""
import argparse
import json
import os
import re
import sys

import pcbnew

WORDS = re.compile(r"consign|hand[\s_-]*solder|customer[\s_-]*suppl|do\s+not\s+(place|fit|populate)|"
                   r"not\s+(assembled|placed|fitted|populated)|\bDNP\b|\bDNI\b", re.I)
WALTER = re.compile(r"walter", re.I)
HEADER = re.compile(r"header|socket|plug|connector|pin", re.I)


def parse(s):
    tok = re.compile(r'\s*("(?:[^"\\]|\\.)*"|\(|\)|[^\s()"]+)')
    st = [[]]
    for m in tok.finditer(s):
        t = m.group(1)
        if t == "(":
            st.append([])
        elif t == ")":
            x = st.pop()
            st[-1].append(x)
        else:
            st[-1].append(t)
    return st[0]


def unq(x):
    if isinstance(x, str) and x.startswith('"'):
        return x[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return x


def kids(n, name):
    return [c for c in n if isinstance(c, list) and c and c[0] == name]


def sch_symbols(path, seen=None):
    """Yield dicts for placed symbols in a schematic and its sub-sheets."""
    seen = seen if seen is not None else set()
    path = os.path.abspath(path)
    if path in seen or not os.path.isfile(path):
        return
    seen.add(path)
    root = parse(open(path, encoding="utf-8").read())[0]

    def walk(n):
        for c in n:
            if isinstance(c, list):
                if c and c[0] == "symbol" and kids(c, "lib_id"):
                    yield c
                elif not (c and c[0] == "lib_symbols"):
                    yield from walk(c)
    for s in walk(root):
        props = {unq(p[1]): unq(p[2]) for p in kids(s, "property")}
        flags = {}
        for k in ("in_bom", "on_board", "dnp", "in_pos_files", "exclude_from_sim"):
            if k in s:
                flags[k] = s[s.index(k) + 1]
        yield {"file": os.path.basename(path), "ref": props.get("Reference", ""),
               "value": props.get("Value", ""), "lib_id": unq(kids(s, "lib_id")[0][1]),
               "props": props, "flags": flags}
    for sh in kids(root, "sheet"):
        for p in kids(sh, "property"):
            if unq(p[1]) == "Sheetfile":
                yield from sch_symbols(os.path.join(os.path.dirname(path), unq(p[2])), seen)


def lcsc_of(props):
    for k, v in props.items():
        if k.strip().lower() in ("lcsc", "lcsc part #", "jlcpcb part #", "lcsc part", "jlcpcb"):
            if v and v.strip() not in ("~", ""):
                return v.strip()
    return ""


def is_bare_copper(fp):
    """No paste on any pad and no plated hole: nothing is soldered (bare test pad, logo...)."""
    pads = list(fp.Pads())
    if not pads:
        return True
    for p in pads:
        layers = [pcbnew.LayerName(l) for l in p.GetLayerSet().Seq()]
        if any(l.endswith(".Paste") for l in layers):
            return False
        if p.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH,):
            return False
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project_dir")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--cpl-include-tht", action="store_true")
    ap.add_argument("--approved", default="", help="comma-separated refs Tennis approved as exceptions "
                    "(pcb-vetting.yml approved_exceptions, with approved_exceptions_reason)")
    ap.add_argument("--approved-reason", default="")
    a = ap.parse_args()
    approved = {r.strip() for r in a.approved.split(",") if r.strip()}
    os.makedirs(a.out_dir, exist_ok=True)
    pros = sorted(f for f in os.listdir(a.project_dir) if f.endswith(".kicad_pro"))
    if len(pros) != 1:
        print("expected one .kicad_pro in %s, found %d" % (a.project_dir, len(pros)), file=sys.stderr)
        return 2
    base = pros[0][:-len(".kicad_pro")]
    pcb = os.path.join(a.project_dir, base + ".kicad_pcb")
    sch = os.path.join(a.project_dir, base + ".kicad_sch")
    b = pcbnew.LoadBoard(pcb) if os.path.isfile(pcb) else None
    if b is None:
        print("cannot load board " + pcb, file=sys.stderr)
        return 2

    schs = {}
    if os.path.isfile(sch):
        for s in sch_symbols(sch):
            if s["ref"] and not s["ref"].startswith("#"):
                schs.setdefault(s["ref"], s)

    rows = []
    board_refs = set()
    for fp in b.GetFootprints():
        ref = fp.GetReference()
        board_refs.add(ref)
        props = {f.GetName(): f.GetText() for f in fp.GetFields()}
        s = schs.get(ref)
        sprops = s["props"] if s else {}
        sflags = s["flags"] if s else {}
        dnp = bool(fp.IsDNP()) or sflags.get("dnp") == "yes"
        ex_bom = bool(fp.IsExcludedFromBOM()) or sflags.get("in_bom") == "no"
        ex_pos = bool(fp.IsExcludedFromPosFiles()) or sflags.get("in_pos_files") == "no"
        text = " | ".join([fp.GetValue()] + [v for k, v in props.items() if k not in ("Reference",)]
                          + [v for k, v in sprops.items() if k != "Reference"])
        words = sorted(set(m.group(0).lower() for m in WORDS.finditer(text)))
        lcsc = lcsc_of(props) or lcsc_of(sprops)
        tht = bool(fp.GetAttributes() & pcbnew.FP_THROUGH_HOLE)
        bare = is_bare_copper(fp)
        board_only = bool(fp.IsBoardOnly()) or ref.startswith("#")
        # Only the part's own identity counts (value or footprint name), never a
        # description that merely mentions Walter (e.g. "as Walter's 3V3").
        ident = fp.GetValue() + " " + fp.GetFPIDAsString().split(":")[-1]
        walter_card = bool(WALTER.search(ident)) and not HEADER.search(ident)
        issues = []
        level = "OK"
        if walter_card:
            level = "ALLOWED_EXCEPTION"
            issues.append("Walter card itself (plugs into headers): the only allowed exception")
        elif ref in approved:
            level = "ALLOWED_EXCEPTION"
            issues.append("approved by Tennis (pcb-vetting.yml approved_exceptions): " + (a.approved_reason or "no reason given"))
        else:
            if dnp:
                issues.append("DNP")
            if ex_bom:
                issues.append("excluded from BOM")
            if ex_pos:
                issues.append("excluded from position files")
            if words:
                issues.append("text mentions: " + ", ".join(words))
            if issues:
                level = "NOTE" if (bare and not dnp) else "FLAG"
                if bare and not dnp:
                    issues.append("bare copper feature (no paste, no plated hole): nothing is soldered")
            if not dnp and not ex_bom and not bare and not board_only and not lcsc:
                issues.append("no LCSC number: JLC cannot place it from the assembly BOM")
                level = "FLAG"
            if tht and not a.cpl_include_tht and not bare and not ex_bom and not dnp:
                issues.append("through-hole part with cpl_include_tht=false: left out of the JLC BOM/CPL")
                level = "FLAG"
        rows.append({"ref": ref, "value": fp.GetValue(), "footprint": fp.GetFPIDAsString(),
                     "side": "B" if fp.IsFlipped() else "F", "dnp": dnp, "excluded_from_bom": ex_bom,
                     "excluded_from_pos": ex_pos, "lcsc": lcsc, "tht": tht, "bare_copper": bare,
                     "board_only": board_only, "result": level, "issues": issues})

    # schematic symbols with no footprint on the board
    for ref, s in schs.items():
        if ref in board_refs:
            continue
        if s["flags"].get("on_board") == "no" or s["flags"].get("in_bom") == "no":
            rows.append({"ref": ref, "value": s["value"], "footprint": s["props"].get("Footprint", ""),
                         "side": "-", "result": "NOTE",
                         "issues": ["schematic symbol not on the board (on_board/in_bom off)"],
                         "dnp": s["flags"].get("dnp") == "yes", "lcsc": lcsc_of(s["props"])})
        else:
            rows.append({"ref": ref, "value": s["value"], "footprint": s["props"].get("Footprint", ""),
                         "side": "-", "result": "FLAG",
                         "issues": ["schematic symbol has no footprint on the board"],
                         "dnp": s["flags"].get("dnp") == "yes", "lcsc": lcsc_of(s["props"])})

    def key(rw):
        m = re.match(r"([^\d]*)(\d*)", rw["ref"])
        return (m.group(1), int(m.group(2) or 0))
    rows.sort(key=key)
    counts = {k: sum(1 for x in rows if x["result"] == k) for k in ("OK", "NOTE", "FLAG", "ALLOWED_EXCEPTION")}
    out = {"project": base, "cpl_include_tht": a.cpl_include_tht, "counts": counts, "rows": rows}
    json.dump(out, open(os.path.join(a.out_dir, "no-consignment.json"), "w"), indent=1)
    md = ["Parts checked: %d. OK: %d. NOTE: %d. FLAG: %d. Allowed exception (Walter card): %d.\n" %
          (len(rows), counts["OK"], counts["NOTE"], counts["FLAG"], counts["ALLOWED_EXCEPTION"]),
          "| Ref | Value | Footprint | LCSC | Result | Issues |", "|---|---|---|---|---|---|"]
    for x in rows:
        md.append("| %s | %s | %s | %s | %s | %s |" % (x["ref"], x["value"].replace("|", "/"), x["footprint"],
                                                     x.get("lcsc", ""), x["result"], "; ".join(x["issues"])))
    md.append("")
    md.append("Rule: every component must be soldered by JLC. The only exception is the Walter card itself, "
              "which plugs into headers; the headers and everything else must be JLC-soldered. "
              "Any other exception needs Tennis's explicit approval.")
    open(os.path.join(a.out_dir, "no-consignment.md"), "w").write("\n".join(md) + "\n")
    print("no consignment: %d parts, %d FLAG, %d NOTE, %d allowed exception" %
          (len(rows), counts["FLAG"], counts["NOTE"], counts["ALLOWED_EXCEPTION"]))
    return 1 if counts["FLAG"] else 0


if __name__ == "__main__":
    sys.exit(main())
