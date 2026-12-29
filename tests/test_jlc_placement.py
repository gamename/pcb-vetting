"""Tests for checks/jlc_placement.py on a small made-up board. Plain asserts; needs pcb_gate and shapely only."""
import csv
import importlib.util
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = next(p for p in (os.path.join(HERE, "..", "checks", "jlc_placement.py"), "/opt/vetting/checks/jlc_placement.py") if os.path.exists(p))
spec = importlib.util.spec_from_file_location("jlc_placement", SRC)
jp = importlib.util.module_from_spec(spec); spec.loader.exec_module(jp)

T = tempfile.mkdtemp()
SOT = {"1": (-1, -0.95), "2": (-1, 0.95), "3": (1, 0)}
ROW = {"1": (0, 0), "2": (2.54, 0), "3": (5.08, 0)}           # KiCad origin on pin 1
TWO = {"1": (-1, 0), "2": (1, 0)}


def fp(ref, name, lcsc, x, y, a, pads, layer="F.Cu", attr="smd"):
    p = "".join('(pad "%s" smd rect (at %s %s %s) (size 0.8 0.8) (layers "%s"))' % (n, px, py, a, layer) for n, (px, py) in pads.items())
    return '(footprint "%s" (layer "%s") (at %s %s %s) (property "Reference" "%s") (property "LCSC" "%s") (attr %s) %s)' % (name, layer, x, y, a, ref, lcsc, attr, p)


def jlc(n, pads, size=0.8, pins=None):
    u = 1 / 0.254
    shape = ["PAD~RECT~%f~%f~%f~%f~1~~%s~0~~0~id" % (4000 + x * u, 3000 + y * u, size * u, size * u, k) for k, (x, y) in pads.items()]
    os.makedirs(T + "/easyeda-saved", exist_ok=True)
    sym = ["P~show~0~%s~0~0^^0~0^^M^^0~0~0~0~%s~end^^0~0~0~0~%s~end" % (k, v, k) for k, v in (pins or {}).items()]
    json.dump({"result": {"dataStr": {"shape": sym}, "packageDetail": {"dataStr": {"head": {"x": 4000, "y": 3000}, "shape": shape}}}}, open(T + "/easyeda-saved/%s.json" % n, "w"))


def board(*fps):
    open(T + "/b.kicad_pcb", "w").write("(kicad_pcb %s)" % " ".join(fps))


def go(rows, saved=T + "/easyeda-saved", **k):
    with open(T + "/cpl.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]); w.writerows(rows)
    res, fixed, parts = jp.run(T + "/b.kicad_pcb", T + "/cpl.csv", saved=saved, **k)
    return {r: s for r, _, s, _ in res}, fixed, parts, {r: t for r, _, _, t in res}


jlc("C1", {k: (-x, -y) for k, (x, y) in SOT.items()})          # JLC draws it half a turn from KiCad
jlc("C2", {k: (x - 2.54, y) for k, (x, y) in ROW.items()})     # JLC's origin in the middle of the row
jlc("C3", TWO); jlc("C4", {"1": (1, 0), "2": (-1, 0)}, pins={"1": "K", "2": "A"})
jlc("C5", {"1": (-1, -1), "2": (1, -1), "3": (-1, 1), "4": (1, 1)})

for ang in (0, 90, 180, 270):
    board(fp("Q1", "Package_TO_SOT_SMD:SOT-23", "C1", 100, 50, ang, SOT), fp("J1", "Conn:Row", "C2", 120, 60, ang, ROW))
    st, fixed, _, _ = go([["Q1", 100, -50, "Top", ang], ["J1", 120, -60, "Top", ang]])       # KiCad's own numbers
    assert st == {"Q1": "FAIL", "J1": "FAIL"}, (ang, st)                                      # turned; shifted
    dx, dy = {0: (2.54, 0), 90: (0, -2.54), 180: (-2.54, 0), 270: (0, 2.54)}[ang]
    good = [["Q1", 100, -50, "Top", (ang + 180) % 360], ["J1", 120 + dx, -(60 + dy), "Top", ang]]   # worked out by hand
    st, _, parts, _ = go(good); assert st == {"Q1": "PASS", "J1": "PASS"}, (ang, st)
    assert abs(fixed["J1"][0] - 120 - dx) < .01 and abs(fixed["J1"][1] - 60 - dy) < .01 and fixed["Q1"][2] == (ang + 180) % 360, (ang, fixed)
    assert jp.canary(parts, jp.read_cpl(T + "/cpl.csv")) == (True, True)

# polarity: a turned resistor is harmless, a turned diode is not
board(fp("R1", "Resistor_SMD:R_0805_2012Metric", "C4", 10, 10, 0, TWO), fp("D1", "LED_SMD:LED_0805_2012Metric", "C4", 20, 10, 0, TWO))
st, fixed, _, _ = go([["R1", 10, -10, "Top", 0], ["D1", 20, -10, "Top", 0]])
assert st == {"R1": "PASS", "D1": "FAIL"} and fixed["D1"][2] == 180, st

# polarity goes by name, not number. JLC numbers this LED's anode 1; KiCad's pad 1 is the cathode (C2286, C2297).
jlc("C10", TWO, pins={"1": "A", "2": "K"}); jlc("C11", TWO)
board(fp("D1", "LED_SMD:LED_0805_2012Metric", "C10", 20, 10, 0, TWO), fp("BT1", "x:BatteryHolder_18650", "C12", 40, 10, 0, TWO),
      fp("CP1", "Capacitor_Tantalum_SMD:CP_EIA-7343", "C11", 60, 10, 0, TWO), fp("Y1", "Crystal:Crystal_SMD_3215-2Pin", "C4", 80, 10, 0, TWO))
jlc("C12", TWO, pins={"1": "-", "2": "+"})
st, fixed, _, _ = go([["D1", 20, -10, "Top", 0], ["BT1", 40, -10, "Top", 0], ["CP1", 60, -10, "Top", 0], ["Y1", 80, -10, "Top", 0]])
assert st == {"D1": "FAIL", "BT1": "FAIL", "CP1": "REVIEW", "Y1": "PASS"} and fixed["D1"][2] == fixed["BT1"][2] == 180, (st, fixed)
st = go([["D1", 20, -10, "Top", 180], ["BT1", 40, -10, "Top", 180], ["CP1", 60, -10, "Top", 180], ["Y1", 80, -10, "Top", 0]])[0]
assert st == {"D1": "PASS", "BT1": "PASS", "CP1": "FAIL", "Y1": "PASS"}, st

# a switch whose contacts JLC numbers its own way needs eyes, not a pass; off its pads it still fails
board(fp("SW1", "Button:SW", "C5", 30, 30, 0, {"1": (-1, -1), "2": (-1, 1), "3": (1, 1), "4": (1, -1)}))
assert go([["SW1", 30, -30, "Top", 0]])[0] == {"SW1": "REVIEW"}
assert go([["SW1", 31, -30, "Top", 0]])[0] == {"SW1": "FAIL"}

# never silent: not saved, missing row, extra row, wrong side, twice in the file
board(fp("Q1", "X:SOT", "C1", 100, 50, 0, SOT))
st, _, _, t = go([["Q1", 100, -50, "Top", 180]], saved=T + "/none"); assert st["Q1"] == "FAIL" and "NOT CHECKED" in t["Q1"]
assert go([])[0] == {"Q1": "FAIL"}
assert go([["Q1", 100, -50, "Top", 180], ["Z9", 0, 0, "Top", 0]])[0] == {"Q1": "PASS", "Z9": "FAIL"}
assert go([["Q1", 100, -50, "Bottom", 180]])[0] == {"Q1": "FAIL"}
try:
    go([["Q1", 100, -50, "Top", 180]] * 2); raise SystemExit("a part listed twice was accepted")
except ValueError:
    pass

# JLC's pads much bigger than ours, same centres: on its pads. An extra JLC pad with no copper under it: look at it.
jlc("C6", TWO, size=2.0, pins={"1": "K", "2": "A"}); jlc("C7", dict(SOT, **{"9": (4, 4)}))
board(fp("D1", "X:D", "C6", 10, 10, 0, TWO), fp("Q1", "X:SOT", "C7", 100, 50, 0, SOT))
st = go([["D1", 10, -10, "Top", 0], ["Q1", 100, -50, "Top", 0]])[0]; assert st == {"D1": "PASS", "Q1": "REVIEW"}, st
assert go([["D1", 13, -10, "Top", 0], ["Q1", 103, -50, "Top", 0]])[0] == {"D1": "FAIL", "Q1": "FAIL"}

# a part JLC has no footprint for still fails, but the other rows are corrected
jlc("C8", {})
board(fp("Q1", "X:SOT", "C1", 100, 50, 0, SOT), fp("U9", "X:SOT", "C8", 60, 50, 0, SOT))
st, fixed, _, _ = go([["Q1", 100, -50, "Top", 0], ["U9", 60, -50, "Top", 0]])
assert st == {"Q1": "FAIL", "U9": "FAIL"} and fixed["Q1"][2] == 180 and fixed["U9"][2] == 0, (st, fixed)

# bottom side. JLC turns a part counter-clockwise looking at the side it is on. JLC's preview settled these on a real
# board (2026-12-07): SOT-23-5 at KiCad 0 needs 90, and 270 put the 3-lead side on the 2-pad side.
S5K = {"1": (-1.1375, -.95), "2": (-1.1375, 0), "3": (-1.1375, .95), "4": (1.1375, .95), "5": (1.1375, -.95)}
S5J = {"1": (-.95, 1.3), "2": (0, 1.3), "3": (.95, 1.3), "4": (.95, -1.3), "5": (-.95, -1.3)}
jlc("C9", S5J)
flip = {k: (x, -y) for k, (x, y) in S5K.items()}              # how KiCad stores a footprint on the bottom
board(fp("U5", "X:SOT-23-5", "C9", 100, 50, 0, flip, layer="B.Cu"))
for turn in (0, 90, 180, 270):
    st, fixed, _, _ = go([["U5", 100, -50, "Bottom", turn]])
    assert st == {"U5": "REVIEW" if turn == 90 else "FAIL"}, (turn, st)
    assert turn == 90 or fixed["U5"][2] == 90, (turn, fixed)
assert go([["U5", 103, -50, "Bottom", 90]])[0] == {"U5": "FAIL"}
board(fp("U1", "X:DFN", "C3", 100, 50, 0, TWO, layer="B.Cu"))    # polarised, half a turn out: now a failure
assert go([["U1", 100, -50, "Bottom", 0]])[0] == {"U1": "FAIL"} and go([["U1", 100, -50, "Bottom", 180]])[0] == {"U1": "REVIEW"}
board(fp("R1", "Resistor_SMD:R_0805_2012Metric", "C3", 100, 50, 0, TWO, layer="B.Cu"))
assert go([["R1", 100, -50, "Bottom", 0]])[0] == {"R1": "PASS"} and go([["R1", 100, -50, "Bottom", 90]])[0] == {"R1": "FAIL"}
print("test_jlc_placement: all passed")
