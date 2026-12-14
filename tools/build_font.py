#!/usr/bin/env python3
"""Build Intel One Mono from the upstream TrueType UFO and VTT sources.

Serialize the edited quadratic UFO outlines, build layout with AFDKO makeotf
in release mode, then recompile the upstream manual hints with Microsoft VTT.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import re
import subprocess
import sys
import unicodedata
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from fontTools.misc.roundTools import otRound
from fontTools.misc.transform import Transform
from fontTools.pens.ttGlyphPen import TTGlyphPointPen
from fontTools.ttLib import TTCollection, TTFont
from fontTools.ttLib.tables._g_l_y_f import Glyph
from ufo2ft import compileTTF
from ufoLib2 import Font
from vttcompilepy import Compiler, StripLevel

FAMILY = "Intel One Mono"
VERSION = "1.513"
BUILD_DATE = "2026-12-14"
UPSTREAM_COMMIT = "40cd758a4a4f0178ef22d1f98837734325c4ab07"
REGULAR_XHEIGHT = 495
DELTA = REGULAR_XHEIGHT - 465  # Upstream Regular and Italic x-height
ASCENT, DESCENT = 1020, -360
LINE_HEIGHT = ASCENT - DESCENT
STYLES = ["Regular", "Italic", "Light", "LightItalic", "Medium", "MediumItalic", "Bold", "BoldItalic"]
ASCENDERS = {
    "b", "d", "f", "h", "k", "l", "t", "dcroat", "uni1E29", "hbar",
    "lslash", "germandbls", "uni0163", "tbar", "eth", "thorn",
}
DOTTED = {"i", "j", "iogonek"}
PROTECTED_MIDDLE = {"e", "ae", "oe", "uni0259"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def body_rise(y: float, xheight: float, guard: float, middle: bool) -> float:
    low, high = guard, xheight - guard
    if y <= low:
        return 0.0
    if y >= high:
        return float(DELTA)
    if middle:
        center, half = xheight * 0.505, guard * 0.58
        a, b = max(low + 8, center - half), min(high - 8, center + half)
        if y < a:
            return 0.5 * DELTA * ease((y - low) / (a - low))
        if y <= b:
            return 0.5 * DELTA
        return 0.5 * DELTA * (1 + ease((y - b) / (high - b)))
    return DELTA * ease((y - low) / (high - low))


def glyph_rise(y: float, name: str, top: float, xheight: float, guard: float) -> float:
    if name in ASCENDERS and y > xheight + 12:
        start = xheight + 12
        end = min(top, max(top - guard, start + DELTA * 1.65))
        if y >= end:
            return 0.0
        return DELTA * (1 - ease((y - start) / (end - start)))
    return body_rise(y, xheight, guard, name in PROTECTED_MIDDLE)


def raise_s_contour(contour, slope: float) -> None:
    """Lift both edges of the s spine together instead of stretching across it."""
    bottom, lower_turn, spine, upper_turn, top = (DELTA * i / 4 for i in range(5))
    # Point order of the native 1.5.0 quadratic s. For a curve with two
    # controls, each control follows its adjacent on-curve to keep the tangent.
    segments = (
        ("qcurve", lower_turn), ("qcurve", bottom), ("qcurve", bottom),
        ("line", bottom), ("qcurve", bottom), ("qcurve", lower_turn),
        ("qcurve", spine), ("line", spine),
        ("qcurve", upper_turn), ("qcurve", top), ("qcurve", top),
        ("line", top), ("qcurve", top), ("qcurve", upper_turn),
        ("qcurve", spine), ("line", spine),
    )
    point_types, point_rises = [], []
    for (kind, rise), (next_kind, next_rise) in zip(segments, (*segments[1:], segments[0]), strict=True):
        point_types.append(kind)
        point_rises.append(rise)
        if next_kind == "qcurve":
            point_types.extend((None, None))
            point_rises.extend((rise, next_rise))
    assert [point.type for point in contour.points] == point_types
    for point, rise in zip(contour.points, point_rises, strict=True):
        point.x += slope * rise
        point.y += rise


def preserve_names_update_metadata(font: TTFont, style: str) -> None:
    table = font["name"]
    replacement = {
        3: f"{VERSION};XHED;IntelOneMono-{style};XH{REGULAR_XHEIGHT}LH{LINE_HEIGHT}Custom{BUILD_DATE.replace('-', '')}",
        5: f"Version {VERSION}; Custom XH{REGULAR_XHEIGHT} LH{LINE_HEIGHT}; TrueType UFO and VTT",
        10: (
            "User-requested custom edit of Intel One Mono 1.5.0. Original family, "
            f"style and PostScript names retained. Regular/Italic x-height {REGULAR_XHEIGHT}; "
            f"all weights raised {DELTA} units to preserve original weight differences. "
            "The lowercase s spine retains its original weight. "
            f"Original line height {LINE_HEIGHT}/1000 em. Built from the native TrueType "
            "UFOs, with upstream manual hints recompiled in Microsoft VTT. Not an official Intel "
            "release. Original OFL and Reserved Font Name provisions still apply."
        ),
    }
    table.names = [item for item in table.names if item.nameID not in replacement]
    for name_id, value in replacement.items():
        table.setName(value, name_id, 3, 1, 0x409)
        table.setName(value, name_id, 1, 0, 0)
    original_copyright = table.getDebugName(0) or ""
    table.names = [item for item in table.names if item.nameID != 0]
    for platform, encoding, language in ((3, 1, 0x409), (1, 0, 0)):
        table.setName(original_copyright + "; Custom geometric modifications 2026.",
                      0, platform, encoding, language)
    font["head"].fontRevision = float(VERSION)
    font["OS/2"].achVendID = "XHED"


def point_structure(glyph):
    return list(glyph.endPtsOfContours), [flag & 1 for flag in glyph.flags]


def edit_lowercase(ufo: Font, font: TTFont, glyph_names: dict, targets: list[str]) -> None:
    outline = font["glyf"]
    xheight = ufo.info.xHeight
    slope = math.tan(math.radians(-ufo.info.italicAngle))
    i_bar = min(y for _, y in outline["i"].coordinates if 0 < y < xheight / 2)
    guard = max(40, min(135, i_bar))
    friendly_names = {production: friendly for friendly, production in glyph_names.items()}

    for name in targets:
        glyph = ufo[friendly_names[name]]
        source = outline[name]
        if source.isComposite():
            assert not glyph.contours
            base = source.components[0].glyphName
            for index, (component, hinted) in enumerate(zip(glyph.components, source.components, strict=True)):
                assert glyph_names[component.baseGlyph] == hinted.glyphName
                # The shipping VTT version has a few final refinements to
                # component placement, so use its offsets as the starting point.
                xx, xy, yx, yy, x, y = hinted.getComponentInfo()[1]
                assert component.transformation[:4] == (xx, xy, yx, yy) == (1, 0, 0, 1)
                rise = 0
                if index and base not in ASCENDERS and outline[hinted.glyphName].yMin + y > xheight:
                    rise = DELTA
                if name == "ldot" and hinted.glyphName == "middotcat":
                    rise = DELTA // 2
                component.transformation = Transform(xx, xy, yx, yy, x + otRound(slope * rise), y + rise)
            continue

        # VTT points are indexed. Check the source's point order before editing,
        # including positions of all quadratic controls and explicit on-curves.
        pen = TTGlyphPointPen(ufo)
        glyph.drawPoints(pen)
        original = pen.glyph()
        assert original.coordinates == source.coordinates and point_structure(original) == point_structure(source), name
        for contour in glyph.contours:
            if name == "s":
                raise_s_contour(contour, slope)
                continue
            if name in DOTTED and min(point.y for point in contour.points) > xheight + 40:
                continue
            for point in contour.points:
                rise = glyph_rise(point.y, name, source.yMax, xheight, guard)
                point.x += slope * rise
                point.y += rise


def write_features(ufo: Font, ufo_path: Path, destination: Path) -> int:
    # The upstream feature includes are relative to the UFO's parent folder.
    features = re.sub(r"include\(([^)]+)\);",
                      lambda match: (ufo_path.parent / match[1]).read_text(encoding="utf-8"),
                      ufo.features.text)
    shift = otRound(DELTA * math.tan(math.radians(-ufo.info.italicAngle)))
    features, count = re.subn(
        r"(pos base \[[^\]]+\] <anchor )(-?\d+) (-?\d+)(> mark @mark_aboveLC;)",
        lambda match: f"{match[1]}{int(match[2]) + shift} {int(match[3]) + DELTA}{match[4]}",
        features,
    )
    assert count == 14
    destination.write_text(features, encoding="utf-8")
    return count


def merge_edited_outlines(font: TTFont, edited: TTFont, targets: list[str]) -> None:
    outline, edited_outline = font["glyf"], edited["glyf"]
    assembly = font["TSI1"].glyphPrograms
    for name in targets:
        glyph, replacement = outline[name], edited_outline[name]
        assert glyph.numberOfContours == replacement.numberOfContours, name
        if glyph.isComposite():
            program = assembly[name].replace("\r", "\n")
            for component, updated in zip(glyph.components, replacement.components, strict=True):
                assert component.glyphName == updated.glyphName
                if (component.x, component.y) == (updated.x, updated.y):
                    continue
                gid = font.getGlyphID(component.glyphName)
                program, count = re.subn(
                    rf"(?m)^(OFFSET\[[^\]]*\],\s*{gid},\s*){component.x},\s*{component.y}[ \t]*$",
                    lambda match: f"{match[1]}{updated.x}, {updated.y}",
                    program,
                )
                assert count == 1, (name, component.glyphName)
                component.x, component.y = updated.x, updated.y
            assembly[name] = program.replace("\n", "\r")
        else:
            assert point_structure(glyph) == point_structure(replacement), name
            glyph.coordinates = replacement.coordinates

    for name in targets:
        outline[name].recalcBounds(outline)
        width, _ = font["hmtx"][name]
        font["hmtx"][name] = (width, outline[name].xMin)


def update_xheight_hint(font: TTFont, xheight: int) -> None:
    cvt = font["TSI1"].extraPrograms
    # At 9 ppem the original targeted five pixels. Keep the lift only
    # when the new x-height does not round to five pixels on its own.
    delta = "\n\nDelta(1@9)" if otRound(xheight * 9 / 1000) < 5 else ""
    source, changed = re.subn(
        r"(?m)^([ \t]*6:[ \t]*)\d+([ \t]*/\* x height \*/)\n\n?Delta\([^\n]+\)",
        lambda match: f"{match[1]}{xheight}{match[2]}{delta}",
        cvt["cvt"].replace("\r", "\n"),
    )
    assert changed == 1
    cvt["cvt"] = source.replace("\n", "\r")


def run_logged(command: list[str], cwd: Path, log_path: Path) -> None:
    env = {**os.environ, "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")}
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("Command: " + " ".join(command[1:]) + "\n\n" + result.stdout + result.stderr, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"AFDKO failed ({result.returncode}):\n{result.stdout}{result.stderr}")


def build_face(upstream: Path, stage: Path, style: str) -> dict:
    stem = f"IntelOneMono-{style}"
    ufo_relative = Path("sources/instances/truetype", f"{stem}.ufo")
    vtt_relative = Path("sources/hinting/truetype hinting source", f"{stem}-vtt.ttf")
    release_path = upstream / "fonts" / "intel-one-mono-ttf" / f"{stem}.ttf"
    ufo = Font.open(upstream / ufo_relative)
    source_path = upstream / vtt_relative
    font = TTFont(source_path, recalcTimestamp=False)
    release = TTFont(release_path, recalcTimestamp=False)
    order, cmap = release.getGlyphOrder(), release.getBestCmap()
    assert font.getGlyphOrder() == order and font.getTableData("glyf") == release.getTableData("glyf")
    glyph_names = dict(zip(ufo.glyphOrder, order, strict=True))
    assert all(glyph_names[name] == final for name, final in ufo.lib["public.postscriptNames"].items())
    assert {cp: glyph_names[g.name] for g in ufo for cp in g.unicodes} == cmap
    assert all(ufo[name].width == font["hmtx"][final][0] for name, final in glyph_names.items())

    xheight = ufo.info.xHeight
    assert xheight == font["OS/2"].sxHeight == font["glyf"]["x"].yMax
    targets = {name for cp, name in cmap.items() if unicodedata.category(chr(cp)) == "Ll" and cp != 0x2139}
    targets |= {"i.dot", "w_w_w.liga"}
    lowercase = [name for name in order if name in targets]
    edit_lowercase(ufo, font, glyph_names, lowercase)
    ufo.info.xHeight = xheight + DELTA

    work = stage / style
    work.mkdir()
    anchors_changed = write_features(ufo, upstream / ufo_relative, work / "features.fea")
    alias_rows = []
    for friendly, production in glyph_names.items():
        codepoints = ",".join(f"uni{cp:04X}" if cp <= 0xFFFF else f"u{cp:05X}" for cp in ufo[friendly].unicodes)
        alias_rows.append(f"{production}\t{friendly}\t{codepoints}\n")
    (work / "GlyphOrderAndAliasDB").write_text("".join(alias_rows), encoding="utf-8")

    # Hinting is supplied by the separate VTT source. Some UFO glyphs still
    # carry stale per-glyph instruction hashes from an earlier editor export.
    for glyph in ufo:
        glyph.lib.pop("public.truetype.instructions", None)
    native = compileTTF(ufo, convertCubics=False, reverseDirection=False,
                        useProductionNames=False, skipFeatureCompilation=True)
    # AFDKO tx cannot read the empty component of the Braille space. Flatten
    # only that blank in its temporary input. The release VTT outline is kept.
    native["glyf"]["uni2800"] = Glyph()
    native.save(work / "native.ttf")
    command = [sys.executable, "-m", "afdko.makeotf", "-r", "-f", "native.ttf",
               "-ff", "features.fea", "-gf", "GlyphOrderAndAliasDB", "-o", "layout.ttf",
               "-omitDSIG", "-nshw"]
    run_logged(command, work, stage / "logs" / f"makeotf-{style}.log")
    with TTFont(work / "layout.ttf") as edited:
        assert edited.getGlyphOrder() == order and edited.getBestCmap() == cmap
        merge_edited_outlines(font, edited, lowercase)
        font["GPOS"] = edited["GPOS"]

    # Keep the released substitutions, mapping and names; the only layout
    # change is in the rebuilt mark positioning table.
    for tag in ("GSUB", "cmap", "name"):
        font[tag] = deepcopy(release[tag])
    os2, hhea = font["OS/2"], font["hhea"]
    assert (hhea.ascent, hhea.descent, hhea.lineGap) == (ASCENT, DESCENT, 0)
    assert (os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap) == (ASCENT, DESCENT, 0)
    os2.sxHeight = xheight + DELTA
    os2.yStrikeoutPosition += DELTA // 2
    preserve_names_update_metadata(font, style)
    update_xheight_hint(font, os2.sxHeight)
    if "DSIG" in font:
        del font["DSIG"]

    output = stage / "fonts" / f"{stem}.ttf"
    compiler = Compiler.from_ttfont(font)
    compiler.compile_all()
    with compiler.get_ttfont(StripLevel.STRIP_SOURCE) as final:
        # VTT normalizes the empty Braille composite too. Restore its exact
        # release representation; it has no points or bytecode of its own.
        final["glyf"]["uni2800"] = deepcopy(release["glyf"]["uni2800"])
        final.recalcTimestamp = False
        final.save(output)
        assert final["glyf"]["x"].yMax == final["OS/2"].sxHeight == os2.sxHeight == final["cvt "].values[6]
        assert final["glyf"]["H"].yMax == final["OS/2"].sCapHeight == 655
        assert all(tag in final for tag in ("fpgm", "prep", "cvt ", "gasp"))
        global_y_bounds = [final["head"].yMin, final["head"].yMax]
    print(f"{style}: TrueType x-height {xheight} -> {os2.sxHeight}; VTT compiled", flush=True)
    result = {
        "style": style, "file": output.name, "sha256": sha256(output),
        "source_ufo": str(ufo_relative), "source_vtt": str(vtt_relative),
        "source_vtt_sha256": sha256(source_path), "original_ttf_sha256": sha256(release_path),
        "xheight_before": xheight, "xheight_after": os2.sxHeight,
        "cap_height": os2.sCapHeight, "units_per_em": font["head"].unitsPerEm,
        "glyph_count": len(order), "unicode_entries": len(cmap), "ascii_advance": font["hmtx"]["x"][0],
        "preferred_line_height_before": LINE_HEIGHT, "preferred_line_height_after": LINE_HEIGHT,
        "hhea_and_typo": [ASCENT, DESCENT, 0], "win_metrics": [os2.usWinAscent, os2.usWinDescent],
        "lowercase_changed": lowercase, "mark_base_anchors_changed": anchors_changed,
        "global_y_bounds": global_y_bounds,
    }
    font.close()
    release.close()
    return result


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=root)
    parser.add_argument("--upstream", type=Path, help="Intel One Mono V1.5.0 checkout (default: ROOT/upstream)")
    args = parser.parse_args()
    root = args.root.resolve()
    upstream = (args.upstream or root / "upstream").resolve()
    if not (upstream / "sources" / "instances" / "truetype").is_dir():
        parser.error(f"Missing Intel One Mono V1.5.0 source checkout: {upstream}")

    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".truetype-build-", dir=root) as temp:
        stage = Path(temp)
        for directory in ("fonts", "collection", "logs"):
            (stage / directory).mkdir()
        records = [build_face(upstream, stage, style) for style in STYLES]
        assert all(record["xheight_after"] == REGULAR_XHEIGHT for record in records if record["style"] in ("Regular", "Italic"))
        collection = Path("collection/IntelOneMono.ttc")
        input_ttfs = [f"fonts/{record['file']}" for record in records]
        collect = [sys.executable, "-m", "afdko.otf2otc", "-o", str(collection), *input_ttfs]
        run_logged(collect, stage, stage / "logs/otf2otc.log")
        with TTCollection(stage / collection) as ttc:
            assert [font["name"].getDebugName(6) for font in ttc.fonts] == [f"IntelOneMono-{style}" for style in STYLES]
        report = {
            "family": FAMILY, "version": VERSION, "date": BUILD_DATE, "regular_xheight": REGULAR_XHEIGHT,
            "upstream": "https://github.com/intel/intel-one-mono/releases/tag/V1.5.0",
            "upstream_commit": UPSTREAM_COMMIT,
            "weight_policy": f"Each original style x-height +{DELTA} units; original inter-weight offsets retained.",
            "name_policy": "Original family/full/PostScript/style names retained at user request.",
            "license": "SIL Open Font License 1.1; original Reserved Font Name remains applicable",
            "toolchain": {
                **{package: importlib.metadata.version(package)
                   for package in ("afdko", "fonttools", "ufo2ft", "ufoLib2", "vttcompilepy")},
                "outlines": "Upstream TrueType UFO instances, with native quadratic point order preserved",
                "layout_compiler": "AFDKO makeotf release mode; rebuilt mark attachment with released substitutions",
                "hinting": "Upstream manual VTT sources recompiled with the new x-height control value",
                "collection_builder": "afdko.otf2otc",
            },
            "fonts": records,
            "collection": {"file": str(collection), "sha256": sha256(stage / collection), "face_order": STYLES, "face_count": 8},
        }
        (stage / "Build-info.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        outputs = [*(Path(path) for path in input_ttfs), collection, Path("Build-info.json")]
        outputs.extend(path.relative_to(stage) for path in sorted((stage / "logs").glob("*.log")))
        for path in outputs:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (stage / path).replace(root / path)
    print("Built 8 hinted TrueType faces and", collection.name, flush=True)


if __name__ == "__main__":
    main()
