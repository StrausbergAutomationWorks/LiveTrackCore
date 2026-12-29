"""The ferry picture, one drawing for Live Track Ships and Live Track Transit (Lee 2026-12-28: "Ferries should look like
ferries in Ships").

The art is Live Track Ships' icons/ferry.svg: a painted hull seen from above, its bow NORTH. render() writes what Ships'
own renderer writes for it (a test in Live Track Ships compares the two, byte for byte), so a boat keeps its look when
the marker passes from one integration to the other. The map card turns the picture; it is never drawn rotated here.
"""

from __future__ import annotations

import math

ART = (
    '<path fill-rule="evenodd" fill="#DDEBE3" d="M100 14 C122 22 133 44 133 70 L133 130 C133 156 122 178 100 186 '
    'C78 178 67 156 67 130 L67 70 C67 44 78 22 100 14 Z"/>'
    '<rect x="84" y="40" width="4" height="50" rx="1" fill="#9FB0A6"/>'
    '<rect x="84" y="110" width="4" height="50" rx="1" fill="#9FB0A6"/>'
    '<rect x="112" y="40" width="4" height="50" rx="1" fill="#9FB0A6"/>'
    '<rect x="112" y="110" width="4" height="50" rx="1" fill="#9FB0A6"/>'
    '<rect x="78" y="92" width="44" height="16" rx="3" fill="#6FA88F" stroke="#1F2327" stroke-opacity="0.45" '
    'stroke-width="1.2"/>'
)
EDGE = "#1F2327"
OUTLINE_PX = 2.0
SIZE_PX = 64
# Ships' size ramp: 8 m draws at 45% of the box, 300 m fills it, on a log scale.
MIN_WEIGHT, MIN_M, MAX_M = 0.45, 8.0, 300.0

_OUTLINE = (
    '<defs><filter id="e" filterUnits="userSpaceOnUse" x="0" y="0" '
    'width="200" height="200" color-interpolation-filters="sRGB">'
    '<feMorphology in="SourceAlpha" operator="dilate" radius="%.4f" result="d"/>'
    '<feFlood flood-color="%s" result="c"/>'
    '<feComposite in="c" in2="d" operator="in" result="edge"/>'
    '<feMerge><feMergeNode in="edge"/><feMergeNode in="SourceGraphic"/></feMerge>'
    "</filter></defs>"
)


def weight(length_m):
    """How much of the box a boat of `length_m` fills, 0.45 to 1."""
    m = max(MIN_M, min(MAX_M, float(length_m)))
    return round(MIN_WEIGHT + (1.0 - MIN_WEIGHT) * math.log(m / MIN_M) / math.log(MAX_M / MIN_M), 2)


def render(length_m, size=SIZE_PX):
    """The picture as SVG text."""
    k = weight(length_m)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 200 200">' % (size, size)
        + _OUTLINE % (OUTLINE_PX * 200.0 / size, EDGE)
        + '<g filter="url(#e)"><g transform="translate(%.4f %.4f) scale(%.6f)">' % (100 - 100 * k, 100 - 100 * k, k)
        + ART
        + "</g></g></svg>"
    )
