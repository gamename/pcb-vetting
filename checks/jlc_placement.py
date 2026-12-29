#!/usr/bin/env python3
"""Standing check: JLC will put every part on its pads, the right way round.

Reads the placement file (CPL) that will be uploaded and lays JLC's own footprint for every part over the board, at
exactly the position and angle that file gives. That is what JLC's machine does. KiCad's origin and zero angle for a
footprint often differ from JLC's, so a CPL that agrees with KiCad can still put a connector millimetres off its pads
or a chip on backwards.

Why it exists: on one board (2026-12-25) 14 of 46 parts were wrong in a CPL that had passed every other check. It was
found by eye in JLC's preview. `pcb-gate cpl` compares the CPL with KiCad only, and `pcb-gate placement` checks the origin
but not the angle, and never reads the CPL.

FAIL when, for any part: a pad is less than half covered by JLC's pad of the same number; the CPL has no row for an
assembled part, or a row for a part that is not assembled; JLC publishes no footprint; or JLC's footprint is not
saved. A missing footprint is a failure because "not checked" must never look like "fine".
Diodes, LEDs, polarised capacitors and battery holders are paired by + and -, never by number alone: JLC numbers some
of them the other way round from KiCad (an earlier version of this check turned an LED backwards that way).
REVIEW when the pads line up but the pad numbers cannot settle the angle (some switches), JLC does not say which end of
a polarised part is which, JLC's footprint has a pad our board does not, or the part is on the bottom.
On FAIL it writes corrected-cpl.csv, which has itself passed this check except for parts JLC has no footprint for.

JLC footprints come from <project>/easyeda-saved/C<n>.json, so the check runs with no network. --fetch looks missing
ones up at easyeda.com (it sends LCSC part numbers only) and puts them in <out-dir>/easyeda-saved/ to commit.

Runs in the pcb-fab-gate virtualenv: it reuses that tool's KiCad and EasyEDA readers.
Exit 0 = pass or review, 1 = fail, 2 = could not run.
"""
import argparse
import csv
import json
import math
import os
import re
import shutil
import sys
from pathlib import Path

from pcb_gate import sexp
from pcb_gate.cpl import in_assembly_scope, pcb_footprints
from pcb_gate.footprints import LCSC_FIELDS, EasyEdaSource, FetchError, _local_pads, _property, easyeda_pads
from pcb_gate.layers import footprint_reference
from pcb_gate.placement import read_bom
from shapely.affinity import rotate, scale, translate
from shapely.ops import unary_union

MIN_COVER = 0.5                                   # minimum pad coverage
CANARY_MM = 0.85
# two-pad parts with no polarity: a half turn is harmless
UNPOLARISED = re.compile(r"^(Resistor_|Inductor_|Ferrite|Fuse:|Crystal:|Capacitor_SMD:C_|R_\d|C_\d|L_\d)")
# two-pad parts that have a right way round, by KiCad footprint name, with the role KiCad gives pad 1 and pad 2
POLARISED = ((re.compile(r"^(D|LED)_"), "-", "+"), (re.compile(r"^(CP|Battery\w*)_"), "+", "-"))
ROLE = {"K": "-", "C": "-", "CATHODE": "-", "-": "-", "N": "-", "A": "+", "ANODE": "+", "+": "+", "P": "+"}
TURNS = (0, 90, 180, 270)


def role(name):
    return ROLE.get(re.sub(r"_\d+$", "", str(name)).strip().upper())


def jlc_roles(rec):
    """{pad number: + or -} from the pin names of JLC's own symbol; {} if it does not name both ends."""
    data = (rec.get("result") or rec).get("dataStr") or {}
    data = json.loads(data) if isinstance(data, str) else data
    out = {}
    for sh in data.get("shape", []):
        seg = [x.split("~") for x in sh.split("^^")]
        if seg[0][0] == "P" and len(seg) > 4 and len(seg[3]) > 4 and len(seg[4]) > 4:
            out[seg[4][4]] = role(seg[3][4])
    return out if sorted(str(v) for v in out.values()) == ["+", "-"] else {}


class Part:
    def __init__(self, node, info, lcsc):
        self.ref, self.name, self.lcsc = info["ref"], str(node[1]), lcsc
        self.x, self.y, self.angle = info["x"], info["y"], info["angle"]
        self.bottom = (info["layer"] or "").startswith("B.")
        self.ours = {}
        for n, g in _local_pads(node).items():    # footprint frame -> board, y down
            if self.bottom:
                g = scale(g, 1.0, -1.0, origin=(0, 0))
            self.ours[n] = translate(rotate(g, -self.angle, origin=(0, 0)), self.x, self.y)
        self.copper = unary_union(list(self.ours.values())) if self.ours else None
        self.jlc, self.unsure = None, False
        # which end is which on our board: the schematic's pin name if the board has it, else KiCad's rule for the name
        self.polarised, self.roles = False, {}
        if len(self.ours) == 2:
            for rx, one, two in POLARISED:
                if rx.match(self.name.split(":")[-1]):
                    self.polarised, self.roles = True, {"1": one, "2": two}
            named = {str(p[1]): role(f[1]) for p in sexp.children(node, "pad") for f in sexp.children(p, "pinfunction")}
            if sorted(str(v) for v in named.values()) == ["+", "-"]:
                self.polarised, self.roles = True, named

    def use(self, rec):
        """Take JLC's footprint. On a polarised part, pair pads by + and -, not by number: JLC numbers some LEDs and
        battery holders the other way round from KiCad, and matching numbers would put them in backwards."""
        self.jlc = easyeda_pads(rec)
        if not self.polarised or not self.jlc:
            return
        theirs, mine = jlc_roles(rec), {v: k for k, v in self.roles.items()}
        if theirs and set(theirs) <= set(self.jlc) and set(mine.values()) == set(self.ours):
            self.jlc = {(mine[theirs[n]] if n in theirs else "JLC-" + n): g for n, g in self.jlc.items()}
        else:
            self.unsure = True

    def laid(self, x, y, turn):
        """JLC's pads on the board for CPL position x, y (y down) and angle `turn`.

        `turn` is counter-clockwise looking at the side the part is on, so for the bottom it is clockwise in this
        top view. JLC's preview confirmed that on a real board (bottom-side SOT-23-5)."""
        out = {}
        for n, g in self.jlc.items():
            g = rotate(g, -turn, origin=(0, 0))
            if self.bottom:
                g = scale(g, -1.0, 1.0, origin=(0, 0))
            out[n] = translate(g, x, y)
        return out


def cover(a, b):
    return a.intersection(b).area / max(min(a.area, b.area), 1e-12)


def judge(part, x, y, turn):
    """(numbered pads all right, every pad on copper, worst cover by number, worst cover by copper, problems)"""
    laid = part.laid(x, y, turn)
    by_number, by_copper, problems = 1.0, 1.0, []
    for n, g in laid.items():
        # against the best single pad, so a JLC pad much bigger than ours still counts as on it
        c = max(cover(g, o) for o in part.ours.values())
        by_copper = min(by_copper, c)
        if n in part.ours:
            k = cover(g, part.ours[n])
            by_number = min(by_number, k)
            if k < MIN_COVER:
                problems.append("pad %s %d%% on its pad" % (n, round(100 * k)))
        elif c < MIN_COVER:
            problems.append("pad %s %d%% on copper" % (n, round(100 * c)))
    ok_copper = by_copper >= MIN_COVER
    return (by_number >= MIN_COVER and ok_copper), ok_copper, by_number, by_copper, problems


def extra_only(part, x, y, turn):
    """Pads JLC draws and our board does not have, when every pad of ours is under JLC's pad of the same number."""
    laid = part.laid(x, y, turn)
    if not part.ours or any(n not in laid or cover(laid[n], g) < MIN_COVER for n, g in part.ours.items()):
        return []
    return [n for n, g in laid.items() if n not in part.ours and cover(g, part.copper) < MIN_COVER]


def solve(part):
    """The CPL position and angle that put JLC's pads on ours, or None. Keeps the angle nearest KiCad's on a tie."""
    best = None
    shared = [n for n in part.jlc if n in part.ours]
    for turn in TURNS:
        turn = (part.angle + turn) % 360
        laid = part.laid(0.0, 0.0, turn)
        starts = []
        a, b = unary_union(list(laid.values())).bounds, part.copper.bounds
        starts.append(((b[0] + b[2] - a[0] - a[2]) / 2, (b[1] + b[3] - a[1] - a[3]) / 2))
        if shared:
            starts.append(tuple(sum(getattr(part.ours[n].centroid, k) - getattr(laid[n].centroid, k) for n in shared) / len(shared)
                                for k in ("x", "y")))
        for x, y in starts:
            good, copper, num, cop, _ = judge(part, x, y, turn)
            off = abs((turn - part.angle + 180) % 360 - 180)
            rank = (good, copper, round(min(num, cop), 2) if good else round(cop, 2), -off)
            if best is None or rank > best[0]:
                best = (rank, x, y, turn, good, copper)
    if best is None or not best[5]:
        return None
    return best[1], best[2], best[3], best[4]


def check(part, x, y, turn):
    """-> (status, text)"""
    good, copper, num, cop, problems = judge(part, x, y, turn)
    plain = len(part.ours) == 2 and bool(UNPOLARISED.match(part.name))
    if good and part.bottom and not plain:
        return "REVIEW", "bottom side: on its pads by number; confirm the angle in JLC's preview"
    if good and part.unsure:
        return "REVIEW", "on its pads by number, but JLC does not name + and - for it: check the polarity mark in JLC's preview"
    if good:
        return "PASS", "worst pad %d%% covered" % round(100 * min(num, cop))
    if copper:
        if plain:
            return "PASS", "on its pads; turned half way, which does not matter for this part"
        fix = solve(part)
        if fix is None or not fix[3]:
            return "REVIEW", "on its pads, but JLC numbers the pads differently, so check the angle in JLC's preview"
        return "FAIL", "on its pads but turned the wrong way: %s" % "; ".join(problems[:4])
    extra = extra_only(part, x, y, turn)
    if extra:
        return "REVIEW", "on its pads, but JLC's footprint also has pad %s, which our board does not: compare with the maker's drawing" % ", ".join(extra)
    return "FAIL", "off its pads: %s%s" % ("; ".join(problems[:4]), " ..." if len(problems) > 4 else "")


def read_cpl(path):
    rows = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        need = {"Designator", "Mid X", "Mid Y", "Layer", "Rotation"}
        if not need <= set(rd.fieldnames or []):
            raise ValueError("%s: needs the columns %s" % (path, ", ".join(sorted(need))))
        for r in rd:
            if r["Designator"] in rows:
                raise ValueError("%s: %s is listed twice" % (path, r["Designator"]))
            num = lambda k: float(r[k].strip().removesuffix("mm"))
            rows[r["Designator"]] = (num("Mid X"), -num("Mid Y"), float(r["Rotation"]) % 360, r["Layer"].strip().lower())
    return rows


def run(pcb, cpl, bom=None, tht=False, saved=None, fetch_to=None, exceptions=(), reason=""):
    """-> (results [(ref, lcsc, status, text)], corrected rows or None, parts)"""
    root = sexp.parse_file(pcb)
    info = {i["ref"]: i for i in pcb_footprints(root) if in_assembly_scope(i, tht)}
    order = read_bom(bom) if bom else None
    if order is not None:
        info = {r: i for r, i in info.items() if r in order}
    rows, results, parts = read_cpl(cpl), [], {}
    live = EasyEdaSource(cache_dir=fetch_to) if fetch_to else None
    for node in sexp.children(root, "footprint"):
        ref = footprint_reference(node)
        if ref not in info:
            continue
        lcsc = (order[ref] if order is not None else _property(node, LCSC_FIELDS)).strip().upper()
        part = Part(node, info[ref], lcsc)
        if not part.ours:
            continue
        parts[ref] = part
        if ref not in rows:
            results.append((ref, lcsc, "FAIL", "assembled part has no row in the CPL")); continue
        if (rows[ref][3] in ("bottom", "b")) != part.bottom:
            results.append((ref, lcsc, "FAIL", "the CPL has it on the wrong side of the board")); continue
        if not re.match(r"^C\d+$", lcsc):
            results.append((ref, lcsc, "FAIL", "no LCSC number, so JLC's footprint is unknown")); continue
        have = Path(saved) / (lcsc + ".json") if saved else None
        try:
            if have and have.is_file():
                rec = json.loads(have.read_text(encoding="utf-8"))
            elif live:
                rec = live.component(lcsc)
            else:
                results.append((ref, lcsc, "FAIL", "NOT CHECKED: JLC's footprint %s is not saved in easyeda-saved/" % lcsc)); continue
            part.use(rec)
        except (FetchError, ValueError) as ex:
            results.append((ref, lcsc, "FAIL", "NOT CHECKED: %s" % ex)); continue
        if not part.jlc:
            results.append((ref, lcsc, "FAIL", "JLC publishes no footprint, so where it will land cannot be checked")); continue
        results.append((ref, lcsc) + check(part, *rows[ref][:3]))
    for ref in sorted(set(rows) - set(parts)):
        results.append((ref, "", "FAIL", "the CPL has a row for a part that is not assembled"))
    if exceptions:
        results = [(r, c, "ALLOWED_EXCEPTION", "%s [%s]" % (t, reason)) if r in exceptions and s == "FAIL" else (r, c, s, t)
                   for r, c, s, t in results]
    fixed = None
    if any(s == "FAIL" for _, _, s, _ in results) and any(p.jlc for p in parts.values()):
        fixed = {}
        for ref, p in parts.items():
            row = rows.get(ref)
            if not p.jlc:                       # nothing to correct it with: keep the row, it still fails as not checked
                if row:
                    fixed[ref] = row[:3]
                continue
            if row and check(p, *row[:3])[0] != "FAIL":
                fixed[ref] = row[:3]; continue
            sol = solve(p)
            if sol is None or check(p, *sol[:3])[0] == "FAIL":
                return results, None, parts
            fixed[ref] = sol[:3]
    return results, fixed, parts


def canary(parts, rows):
    """A good part moved 0.85 mm must fail, and a good polarised part turned half way must fail."""
    moved = turned = None
    for ref, p in parts.items():
        if not p.jlc or p.bottom or ref not in rows or check(p, *rows[ref][:3])[0] != "PASS":
            continue
        x, y, a = rows[ref][:3]
        if moved is None:
            small = min(min(g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1]) for g in p.ours.values())
            if small < 2 * CANARY_MM:
                moved = "FAIL" in (check(p, x + CANARY_MM, y, a)[0], check(p, x, y + CANARY_MM, a)[0])
        if turned is None and not (len(p.ours) == 2 and UNPOLARISED.match(p.name)) and judge(p, x, y, (a + 180) % 360)[2] < MIN_COVER:
            turned = check(p, x, y, (a + 180) % 360)[0] == "FAIL"
    return moved, turned


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("pcb"); ap.add_argument("--cpl", required=True); ap.add_argument("--bom")
    ap.add_argument("--out-dir", required=True); ap.add_argument("--cpl-include-tht", action="store_true")
    ap.add_argument("--saved"); ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--approved", default=""); ap.add_argument("--approved-reason", default="")
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    saved = a.saved or os.path.join(os.path.dirname(os.path.abspath(a.pcb)), "easyeda-saved")
    fetch_to = os.path.join(a.out_dir, "easyeda-saved") if a.fetch else None
    allowed = {r.strip() for r in a.approved.split(",") if r.strip()}
    if allowed and not a.approved_reason.strip():
        print("jlc placement: approved exceptions need a reason"); return 2
    try:
        results, fixed, parts = run(a.pcb, a.cpl, a.bom, a.cpl_include_tht, saved, fetch_to, allowed, a.approved_reason)
        rows = read_cpl(a.cpl)
    except (OSError, ValueError, KeyError) as ex:
        print("jlc placement: could not run: %s" % ex); return 2
    if fetch_to:                                    # leave one complete folder to commit
        os.makedirs(fetch_to, exist_ok=True)
        for p in parts.values():
            f = os.path.join(saved, p.lcsc + ".json")
            if os.path.isfile(f) and not os.path.exists(os.path.join(fetch_to, p.lcsc + ".json")):
                shutil.copy(f, fetch_to)
    out_cpl = os.path.join(a.out_dir, "corrected-cpl.csv")
    if os.path.exists(out_cpl):
        os.remove(out_cpl)
    if fixed:
        with open(out_cpl, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, quoting=csv.QUOTE_ALL); w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
            for ref in [r for r in rows if r in fixed] + [r for r in fixed if r not in rows]:
                x, y, t = fixed[ref]
                w.writerow([ref, "%.4f" % x, "%.4f" % -y, "Bottom" if parts[ref].bottom else "Top", "%.1f" % (t % 360)])
        again, _, _ = run(a.pcb, out_cpl, a.bom, a.cpl_include_tht, saved, fetch_to, allowed, a.approved_reason)
        unchecked = sorted(ref for ref, p in parts.items() if not p.jlc and ref not in allowed)
        same = all(rows.get(ref) and rows[ref][:3] == fixed[ref] for ref in fixed) and set(rows) == set(fixed)
        if same or any(s == "FAIL" and ref not in unchecked for ref, _, s, _ in again):
            os.remove(out_cpl); fixed = None
    moved, turned = canary(parts, read_cpl(out_cpl) if fixed else rows)
    if moved is False or turned is False:
        results.append(("canary", "", "FAIL", "a part moved or turned on purpose still passed: this check cannot be trusted"))
    count = {s: sum(1 for r in results if r[2] == s) for s in ("PASS", "FAIL", "REVIEW", "ALLOWED_EXCEPTION")}
    order = {"FAIL": 0, "REVIEW": 1, "ALLOWED_EXCEPTION": 2, "PASS": 3}
    results.sort(key=lambda r: order[r[2]])
    word = {True: "caught", False: "MISSED", None: "not run"}
    md = ["Placement file checked: `%s`. JLC's own footprint is laid on the board at the position and angle in that file.\n" % os.path.basename(a.cpl),
          "Self-test: part moved %.2f mm: %s; part turned half way: %s.\n" % (CANARY_MM, word[moved], word[turned])]
    if fixed:
        md.append("**A corrected placement file is in `corrected-cpl.csv`.** %s Commit it, set `order_cpl` in `pcb-vetting.yml`, and upload that one.\n"
                  % ("It passes this same check." if not unchecked else
                     "Every part that could be checked passes. **Still not checked, rows left as they were: %s.**" % ", ".join(unchecked)))
    md += ["| Part | LCSC | Result | Detail |", "|---|---|---|---|"]
    md += ["| %s | %s | %s | %s |" % r for r in results if r[2] != "PASS"] or ["| all | | PASS | |"]
    open(os.path.join(a.out_dir, "jlc-placement.md"), "w", encoding="utf-8").write("\n".join(md) + "\n")
    json.dump({"cpl": a.cpl, "counts": count, "canary_moved": moved, "canary_turned": turned, "corrected": bool(fixed),
               "results": [dict(zip(("ref", "lcsc", "status", "detail"), r)) for r in results]},
              open(os.path.join(a.out_dir, "jlc-placement.json"), "w"), indent=1)
    for r in results:
        if r[2] != "PASS":
            print("%-18s %-6s %-10s %s" % (r[2], r[0], r[1], r[3]))
    print("jlc placement: %d part(s) on their pads, %d FAIL, %d REVIEW, %d allowed exception%s"
          % (count["PASS"], count["FAIL"], count["REVIEW"], count["ALLOWED_EXCEPTION"], "; corrected-cpl.csv written" if fixed else ""))
    return 1 if count["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
