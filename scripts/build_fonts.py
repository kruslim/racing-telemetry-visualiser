"""Cut the app's font files from the Archivo variable font.

    python scripts/build_fonts.py path/to/Archivo[wdth,wght].ttf

Archivo is under the SIL Open Font License (``theme/fonts/OFL.txt``); the variable font is
at https://github.com/google/fonts/tree/main/ofl/archivo. Qt picks widths and tabular
figures of a variable font differently on each platform, so the app ships plain files
instead: the normal width in four weights and a narrower cut ("Archivo Condensed") for
headlines and table cells. In all of them the ordinary digits are the tabular ones, so
lap times line up without asking for it. Needs ``fonttools``; run by hand, never in CI.
"""

from __future__ import annotations

import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

OUT = Path(__file__).resolve().parents[1] / "src" / "rtv" / "desktop" / "theme" / "fonts"
WEIGHTS = {400: "Regular", 500: "Medium", 600: "SemiBold", 700: "Bold"}
CUTS = (("Archivo", 100, (400, 500, 600, 700)), ("Archivo Condensed", 80, (500, 600, 700)))
#: Latin and the punctuation and arrows the app prints.
CHARACTERS = [*range(0x20, 0x250), *range(0x2010, 0x2030), 0x2032, 0x20AC, 0x2122,
              *range(0x2190, 0x2194), 0x2212, 0x25CF]


def _tabular_digits(font: TTFont) -> None:
    """Point the characters 0-9 at the glyphs of the ``tnum`` feature."""
    gsub = font["GSUB"].table
    swaps: dict[str, str] = {}
    for record in gsub.FeatureList.FeatureRecord:
        if record.FeatureTag == "tnum":
            for index in record.Feature.LookupListIndex:
                for table in gsub.LookupList.Lookup[index].SubTable:
                    table = getattr(table, "ExtSubTable", table)
                    swaps.update(table.mapping)
    for table in font["cmap"].tables:
        for digit in range(0x30, 0x3A):
            if digit in table.cmap:
                table.cmap[digit] = swaps.get(table.cmap[digit], table.cmap[digit])


def _rename(font: TTFont, family: str, weight: int, width: int) -> None:
    style = WEIGHTS[weight]
    plain = weight in (400, 700)  # the only styles the old two-style naming knows
    table = font["name"]
    table.names = [r for r in table.names if r.nameID in (0, 5, 8, 9, 11, 13, 14)]
    for name_id, value in {
        1: family if plain else f"{family} {style}",
        2: style if plain else "Regular",
        3: f"{family} {style} RTV",
        4: f"{family} {style}",
        6: f"{family.replace(' ', '')}-{style}",
        16: family,
        17: style,
    }.items():
        table.setName(value, name_id, 3, 1, 0x409)
    os2 = font["OS/2"]
    os2.usWeightClass = weight
    os2.usWidthClass = 5 if width == 100 else 3
    os2.fsSelection = (os2.fsSelection & ~0x61) | {700: 0x20, 400: 0x40}.get(weight, 0)
    font["head"].macStyle = 1 if weight == 700 else 0
    if "STAT" in font:
        del font["STAT"]


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    for family, width, weights in CUTS:
        for weight in weights:
            font = instancer.instantiateVariableFont(
                TTFont(sys.argv[1]), {"wdth": width, "wght": weight}
            )
            _tabular_digits(font)
            options = subset.Options()
            options.name_IDs = ["*"]
            options.hinting = False
            cutter = subset.Subsetter(options)
            cutter.populate(unicodes=CHARACTERS)
            cutter.subset(font)
            _rename(font, family, weight, width)
            path = OUT / f"{family.replace(' ', '')}-{WEIGHTS[weight]}.ttf"
            font.save(path)
            print(f"{path.name}: {path.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
