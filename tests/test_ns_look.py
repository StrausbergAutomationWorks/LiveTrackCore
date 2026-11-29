"""Tests for the look in saw_livetrack.ns: NS's line colours from 13 December 2026 (backlog 369).

The expected values are transcribed here on their own, NOT read from the module, from the research notes
(30_Integrations/Live_Track_Intercity_Rail/20_Research/_shared/netherlands/NL_LINE_COLOURS_20261119.md, its "Per
line" table; NL_LINE_NUMBERS_OVAPI_20261128.md, its DECIDED sections) and from OVapi's timetable of 2026-11-28 (every
rail route of the owners the client routes, MEASURED). A typo in the module's table fails here.
Run:  python tests/test_ns_look.py  -> exit 0
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import saw_livetrack.ns as ns  # noqa: E402

CHECKS = []


def check(name, cond):
    CHECKS.append((name, bool(cond)))


# The Spoorkaart's colour per line (NL_LINE_COLOURS_20261119.md, "Per line"), owner by OVapi's agency.
PER_LINE = """
IC5 A70D17|IC6 A70D17|ICD7 ED1064|IC8 ED1064|IC9 ED1064|IC15 A70D17|IC17 ED1064|ICD18 ED1064|IC19 ED1064|IC20 0B917C|
IC21 0B917C|IC22 0B917C|IC23 ED1064|IC25 A70D17|IC27 0067B3|IC28 0067B3|IC29 0067B3|IC30 0388CB|IC31 0388CB|
IC32 0388CB|IC34 0B917C|IC35 2B479E|IC36 4D2977|IC37 0067B3|ICD38 ED1064|IC39 0067B3|S41 0067B3|S42 0F705E|S43 354868|
S44 354868|S45 623F99|S47 0067B3|S48 005C2D|S49 005C2D|S51 005C2D|S53 354868|S54 354868|S55 623F99|S56 623F99|
S57 623F99|S59 0F705E|S60 ED1064|S61 540013|S64 2B479E|S65 2B479E|S66 354868|S67 354868|S68 0067B3|S69 0067B3|
S70 A70D17|S72 0388CB|S73 002E6E|S74 002E6E|S75 002E6E|S77 0067B3|S78 0067B3|S79 0067B3|S81 002E6E|S85 623F99|
S86 354868|RS41 60758A
"""
REGIONAL = """
Arriva:RE1 60758A|Arriva:RE3 60758A|Arriva:RE6 60758A|Arriva:RE18 60758A|Arriva:RS1 354868|Arriva:RS2 354868|
Arriva:RS3 354868|Arriva:RS4 354868|Arriva:RS5 354868|Arriva:RS11 354868|Arriva:RS12 0067B3|Arriva:RS15 002E6E|
Arriva:RS18 354868|Blauwnet:IC23 EF403D|Blauwnet:RE20 60758A|Blauwnet:RS20 354868|Blauwnet:RS21 60758A|
Blauwnet:RS22 971641|Blauwnet:RS23 EF403D|Blauwnet:RS24 60758A|RRReis:RS30 354868|RRReis:RS31 60758A|
RRReis:RS32 354868|RRReis:RS33 60758A|RRReis:RS34 354868|Arriva:RS6 354868|Arriva:RS7 354868|RRReis:RE30 60758A
"""
EXPECT = {}
for item in PER_LINE.replace("\n", "").split("|"):
    line, hx = item.split()
    EXPECT[("NS", line)] = "#" + hx
for item in REGIONAL.replace("\n", "").split("|"):
    key, hx = item.split()
    owner, line = key.split(":")
    EXPECT[(owner, line)] = "#" + hx
TIER_EXPECT = {"W": "ED1064 0B917C 0388CB 0067B3 2B479E 971641", "G": "A70D17 0F705E 354868 623F99 60758A EF403D",
               "B": "540013 005C2D 002E6E 4D2977"}
NIGHT_A = {"IC14", "IC241", "IC242", "IC243"}
NIGHT_B = {"IC145", "IC240", "IC244", "IC245", "IC246"}
# MEASURED 2026-11-28 in OVapi's timetable of that day: every rail route of NS, R-net, Arriva, Blauwnet and RRReis in
# OVapi's timetable, its owner as the client gives it (NS and R-net have no brand: "NS").
MEASURED = """Arriva:Nachttrein Arriva:RE1 Arriva:RE18 Arriva:RE3 Arriva:RE6 Arriva:RS1 Arriva:RS11 Arriva:RS12 Arriva:RS15
Arriva:RS18 Arriva:RS2 Arriva:RS3 Arriva:RS4 Arriva:RS5 Arriva:RS6 Arriva:RS7 Blauwnet:IC23 Blauwnet:RE20 Blauwnet:RS20
Blauwnet:RS21 Blauwnet:RS22 Blauwnet:RS23 Blauwnet:RS24 NS:IC14 NS:IC145 NS:IC15 NS:IC17 NS:IC19 NS:IC20 NS:IC21 NS:IC22
NS:IC23 NS:IC240 NS:IC241 NS:IC242 NS:IC243 NS:IC244 NS:IC245 NS:IC246 NS:IC25 NS:IC27 NS:IC28 NS:IC29 NS:IC30 NS:IC31
NS:IC32 NS:IC34 NS:IC35 NS:IC36 NS:IC37 NS:IC39 NS:IC5 NS:IC6 NS:IC8 NS:IC9 NS:ICD18 NS:ICD38 NS:ICD7 NS:Intercity
NS:Intercity_direct NS:S41 NS:S42 NS:S43 NS:S44 NS:S45 NS:S47 NS:S48 NS:S49 NS:S51 NS:S53 NS:S54 NS:S55 NS:S56 NS:S57
NS:S59 NS:S60 NS:S61 NS:S64 NS:S65 NS:S66 NS:S67 NS:S68 NS:S69 NS:S70 NS:S72 NS:S73 NS:S74 NS:S75 NS:S77 NS:S78 NS:S79
NS:S81 NS:S85 NS:Sprinter NS:RS41 NS:S86 NS:Stoptrein RRReis:RE30 RRReis:RS30 RRReis:RS31 RRReis:RS32 RRReis:RS33
RRReis:RS34"""
MEASURED_PAIRS = [tuple(x.replace("_", " ").split(":")) for x in MEASURED.split()]
GENERIC = {"Intercity", "Intercity direct", "Sprinter", "Stoptrein", "Nachttrein"}
HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def valid(keys):
    """Every key in its contract form (D4a rule 2, the width's own form, D4a-pill's value)."""
    for k, v in keys.items():
        if k.endswith("_color") and not (HEX.match(str(v)) or (k == "marker_label_outline_color" and v == "none")):
            return False
        if k.endswith("_width") and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0.5 <= v <= 4):
            return False
        if k == "marker_shape" and v != "pill":
            return False
    return True


def tr(number, type_="IC", route_name=None, brand=None):
    t = {"number": number, "type": type_}
    if route_name is not None:
        t["route_name"] = route_name
    if brand is not None:
        t["brand"] = brand
    return t


# --- the table ---------------------------------------------------------------------------------------------------

check("table: every line of the Spoorkaart's per-line table has its colour, NS and the regional owners",
      all(ns.LINE_FILLS.get(k) == v for k, v in EXPECT.items()))
check("table: nothing in the table that the notes do not name (night lines aside)", set(ns.LINE_FILLS) == set(EXPECT))
check("table: two IC23s, NS's pink and Blauwnet's red-orange",
      ns.LINE_FILLS[("NS", "IC23")] == "#ED1064" and ns.LINE_FILLS[("Blauwnet", "IC23")] == "#EF403D")
check("tiers: each fill's ring tier as decided (02:41-03:37)",
      all(ns.TIERS.get("#" + hx) == tier for tier, hxs in TIER_EXPECT.items() for hx in hxs.split())
      and len(ns.TIERS) == 16)
check("tiers: every fill in the table has a tier", all(f in ns.TIERS for f in ns.LINE_FILLS.values()))
check("night: A IC14, IC241, IC242, IC243; B IC145, IC240, IC244, IC245, IC246 (04:16)",
      ns.NIGHT_A_LINES == NIGHT_A and ns.NIGHT_B_LINES == NIGHT_B)
check("borrowed: RS6, RS7 slate, RE30 grey-blue, marked",
      ns.BORROWED == {("Arriva", "RS6"), ("Arriva", "RS7"), ("RRReis", "RE30")}
      and ns.LINE_FILLS[("Arriva", "RS6")] == ns.LINE_FILLS[("Arriva", "RS7")] == "#354868"
      and ns.LINE_FILLS[("RRReis", "RE30")] == "#60758A")
uncovered = [p for p in MEASURED_PAIRS if p[1] not in GENERIC and ns.line_look(p[0], p[1]) is None]
check("coverage: every line OVapi runs for the client's owners has a look, generic names aside (MEASURED)",
      not uncovered)
check("coverage: every generic route name falls back", all(ns.line_look(o, n) is None for o, n in MEASURED_PAIRS
                                                           if n in GENERIC))

# --- shapes ------------------------------------------------------------------------------------------------------

check("shape: IC, ICD and RE are pills; S, RS and RB discs",
      [ns.line_shape(x) for x in ("IC5", "ICD18", "RE30", "IC145", "S86", "RS22", "RB51")]
      == ["pill", "pill", "pill", "pill", "disc", "disc", "disc"])
check("shape: a prefix alone or a word is no line",
      [ns.line_shape(x) for x in ("IC", "Intercity", "RSX", "S", "", None, "EuroCity", "ICE", "12")] == [None] * 9)
check("shape: Blauwnet's IC23 is a pill (04:16)", ns.line_look("Blauwnet", "IC23").get("marker_shape") == "pill")
check("shape: a disc sends no marker_shape (D0)", "marker_shape" not in ns.line_look("NS", "S41")
      and "marker_shape" not in ns.line_look("Blauwnet", "RS22"))

# --- the looks ---------------------------------------------------------------------------------------------------

w = ns.line_look("NS", "IC19")
check("W: pink fill, black ring 1.5 with a white ring 2.5 inside, white label outlined in the fill, arrow fill on black",
      w == {"marker_color": "#ED1064", "marker_label_color": "#FFFFFF", "marker_label_outline_color": "#ED1064",
            "marker_arrow_color": "#ED1064", "marker_ring_color": "#000000", "marker_ring_width": 1.5,
            "marker_inner_ring_color": "#FFFFFF", "marker_inner_ring_width": 2.5,
            "marker_arrow_outline_color": "#000000", "marker_shape": "pill"})
g = ns.line_look("NS", "S43")
check("G: slate fill, a 3 px #8C8C8C ring, no inner ring, arrow outlined in the ring",
      g == {"marker_color": "#354868", "marker_label_color": "#FFFFFF", "marker_label_outline_color": "#354868",
            "marker_arrow_color": "#354868", "marker_ring_color": "#8C8C8C", "marker_ring_width": 3,
            "marker_arrow_outline_color": "#8C8C8C"})
b = ns.line_look("NS", "IC36")
check("B: dark purple fill, a 3 px black ring, a pill",
      b == {"marker_color": "#4D2977", "marker_label_color": "#FFFFFF", "marker_label_outline_color": "#4D2977",
            "marker_arrow_color": "#4D2977", "marker_ring_color": "#000000", "marker_ring_width": 3,
            "marker_arrow_outline_color": "#000000", "marker_shape": "pill"})
check("wine RS22 takes the white ring (accepted 03:58)", ns.line_look("Blauwnet", "RS22")["marker_inner_ring_color"]
      == "#FFFFFF")
na, nb = ns.line_look("NS", "IC14"), ns.line_look("NS", "IC245")
check("night A: black fill, grey inner ring 2.5, black outer ring 1.5, white text outlined black, a pill",
      na == {"marker_color": "#000000", "marker_label_color": "#FFFFFF", "marker_label_outline_color": "#000000",
             "marker_ring_color": "#000000", "marker_ring_width": 1.5, "marker_inner_ring_color": "#8C8C8C",
             "marker_inner_ring_width": 2.5, "marker_arrow_color": "#000000", "marker_arrow_outline_color": "#8C8C8C",
             "marker_shape": "pill"})
check("night B: #4D4D4D fill, black inner ring 2.5, grey outer ring 1.5, white text outlined in the fill",
      nb == {"marker_color": "#4D4D4D", "marker_label_color": "#FFFFFF", "marker_label_outline_color": "#4D4D4D",
             "marker_ring_color": "#8C8C8C", "marker_ring_width": 1.5, "marker_inner_ring_color": "#000000",
             "marker_inner_ring_width": 2.5, "marker_arrow_color": "#4D4D4D", "marker_arrow_outline_color": "#000000",
             "marker_shape": "pill"})
check("night: every night line in its version", all(ns.line_look("NS", x)["marker_color"] == "#000000" for x in NIGHT_A)
      and all(ns.line_look("NS", x)["marker_color"] == "#4D4D4D" for x in NIGHT_B))
check("night: a regional owner's IC14 is not NS's night line", ns.line_look("Arriva", "IC14") is None)
check("every look in its contract form", all(valid(ns.line_look(o, n)) for o, n in list(EXPECT) +
                                             [("NS", x) for x in NIGHT_A | NIGHT_B]))
check("every width is a number, never a bool", all(type(v) in (int, float) for o, n in EXPECT
                                                for k, v in ns.line_look(o, n).items() if k.endswith("_width")))
check("a line not on the table is None, whatever the owner",
      ns.line_look("NS", "RS1") is None and ns.line_look("Keolis", "IC23") is None and ns.line_look("NS", "IC99") is None)
x1 = ns.line_look("NS", "IC19")
x1["marker_color"] = "#123456"
check("a new dict every time", ns.line_look("NS", "IC19")["marker_color"] == "#ED1064")

# --- the fallback ------------------------------------------------------------------------------------------------

fic, fspr = ns.fallback_look("IC"), ns.fallback_look("SPR")
check("fallback IC: NS yellow pill, blue ring 3, blue number outlined in the yellow (03:58), arrow yellow on blue",
      fic == {"marker_color": "#FFC917", "marker_ring_color": "#003082", "marker_ring_width": 3,
              "marker_label_color": "#003082", "marker_label_outline_color": "#FFC917",
              "marker_arrow_color": "#FFC917", "marker_arrow_outline_color": "#003082", "marker_shape": "pill"})
check("fallback Sprinter: the same as a disc", fspr == {k: v for k, v in fic.items() if k != "marker_shape"})
check("fallback: a regional train or an unknown type keeps the card's own look",
      ns.fallback_look("ARR") == {} and ns.fallback_look(None) == {} and ns.fallback_look("XYZ") == {})
check("fallback: the type in any case", ns.fallback_look(" ic ") == fic)

# --- train_look --------------------------------------------------------------------------------------------------

t = ns.train_look(tr("3666", "IC", "IC19"))
check("train: the label is the line; the line's look", t["marker_label"] == "IC19" and t["marker_color"] == "#ED1064"
      and t["marker_shape"] == "pill")
check("train: Blauwnet's IC23 by its brand, NS's IC23 without one",
      ns.train_look(tr("7927", "ARR", "IC23", "Blauwnet"))["marker_color"] == "#EF403D"
      and ns.train_look(tr("2827", "IC", "IC23"))["marker_color"] == "#ED1064")
check("train: R-net's S86 (no brand) is NS's slate disc",
      ns.train_look(tr("8726", "SPR", "S86")) == dict(ns.line_look("NS", "S86"), marker_label="S86"))
check("train: a Sprinter on its line is a disc labelled with the line",
      ns.train_look(tr("6632", "SPR", "S41")) == dict(ns.line_look("NS", "S41"), marker_label="S41"))
check("train: an Intercity with the generic name falls back, labelled with its number",
      ns.train_look(tr("1126", "IC", "Intercity")) == dict(fic, marker_label="1126"))
check("train: no route name (no timetable match) falls back", ns.train_look(tr("1126", "IC"))
      == dict(fic, marker_label="1126") and ns.train_look(tr("6632", "SPR")) == dict(fspr, marker_label="6632"))
check("train: an unmatched regional train keeps the card's look, labelled with its number",
      ns.train_look(tr("37000", "ARR", "Nachttrein", "Arriva")) == {"marker_label": "37000"}
      and ns.train_look(tr("8038", "ARR")) == {"marker_label": "8038"})
check("train: an international train (NS International, generic names) falls back",
      ns.train_look(tr("140", "IC", "EuroCity")) == dict(fic, marker_label="140"))
check("train: a route name with spaces round it is the line", ns.train_look(tr("3666", "IC", " IC19 "))["marker_label"]
      == "IC19")
check("train: a number given as an int is a string label", ns.train_look({"number": 1126, "type": "IC"})["marker_label"]
      == "1126")
check("train: a brand that is blank is NS", ns.train_look(tr("3666", "IC", "IC19", "  "))["marker_color"] == "#ED1064")
check("train: a night line keeps its version, labelled with the line",
      ns.train_look(tr("1407", "IC", "IC14")) == dict(na, marker_label="IC14"))
check("train: the train dict is not changed", (lambda d: (ns.train_look(d), d)[1])(tr("3666", "IC", "IC19"))
      == tr("3666", "IC", "IC19"))

failed = [n for n, ok in CHECKS if not ok]
for n, ok in CHECKS:
    print(("ok   " if ok else "FAIL ") + n)
print("%d checks, %d failed" % (len(CHECKS), len(failed)))
sys.exit(1 if failed else 0)
