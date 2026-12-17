#!/usr/bin/env python3
"""Independent structural, outline, shaping, and rasterizer validation.

Verifies the native TrueType builds and the eight-face TTC against the
official release TTFs, including the recompiled VTT hinting.
This script is distributed with the modified font under SIL OFL 1.1.
It reads font files without rewriting them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import unicodedata as ud
from pathlib import Path

from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont, TTCollection
import freetype
import ots
import uharfbuzz as hb

EXPECTED_REGULAR_XHEIGHT = 490
EXPECTED_XHEIGHT_DELTA = 25
EXPECTED_ASCENT, EXPECTED_DESCENT = 1020, -360
EXPECTED_LINE_HEIGHT = EXPECTED_ASCENT - EXPECTED_DESCENT
RASTER_SIZES = (9, 12, 14, 16, 18, 20, 22, 24, 32)
LOAD_HINTED = freetype.FT_LOAD_NO_AUTOHINT | freetype.FT_LOAD_PEDANTIC


def shape(font, text, features=None, language="en"):
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    buf.language = language
    hb.shape(font, buf, features or {})
    return [
        (g.codepoint, p.x_advance, p.y_advance, p.x_offset, p.y_offset)
        for g, p in zip(buf.glyph_infos, buf.glyph_positions)
    ]


def coordinates(font, name):
    points, ends, flags = font["glyf"][name].getCoordinates(font["glyf"])
    return list(points), list(ends), list(flags)


def bounds(font, name):
    glyph = font["glyf"][name]
    glyph.recalcBounds(font["glyf"])
    if not glyph.numberOfContours:
        return None
    return [glyph.xMin, glyph.yMin, glyph.xMax, glyph.yMax]


def lowercase_s_spine_edges(font):
    pen = RecordingPen()
    font.getGlyphSet()["s"].draw(pen)
    edges = []
    for op, points in pen.value:
        if op == "lineTo":
            left, right = sorted((start, points[0]))
            # The central edges are shallow descending lines, unlike the
            # steep terminal cuts. Ignore zero-length lines from the converter.
            if 0 < left[1] - right[1] < right[0] - left[0]:
                edges.append((left, right))
        if points:
            start = points[-1]
    return sorted(edges, key=lambda edge: edge[0][1] + edge[1][1])


def spine_vertical_thickness(edges, x):
    if len(edges) != 2 or not all(left[0] <= x <= right[0] for left, right in edges):
        return None
    lower, upper = (
        y0 + (x - x0) * (y1 - y0) / (x1 - x0) for ((x0, y0), (x1, y1)) in edges
    )
    return round(upper - lower, 2)


def glyph_program(glyph):
    return glyph.program.getBytecode() if hasattr(glyph, "program") else b""


def normalized_table(font, tag):
    data = font.getTableData(tag)
    if tag == "head":
        # Serialization/container checksum and build timestamp are not
        # outline/layout content and may differ between equivalent builds.
        data = data[:8] + b"\x00" * 4 + data[12:28] + b"\x00" * 8 + data[36:]
    return data


def compare_payloads(a, b):
    atags, btags = set(a.reader.keys()), set(b.reader.keys())
    different = sorted(atags ^ btags)
    for tag in sorted(atags & btags):
        if normalized_table(a, tag) != normalized_table(b, tag):
            different.append(tag)
    return different


def validate(original_path, modified_path):
    original = TTFont(original_path, recalcTimestamp=False)
    modified = TTFont(modified_path, recalcTimestamp=False)
    source_bytes, final_bytes = original_path.read_bytes(), modified_path.read_bytes()
    ohb, mhb = hb.Font(hb.Face(source_bytes)), hb.Font(hb.Face(final_bytes))
    checks, failures = {}, []

    def check(name, result):
        checks[name] = bool(result)
        if not result:
            failures.append(name)

    try:
        ots_result = ots.sanitize(str(modified_path), check=True, capture_output=True)
        check("ots", ots_result.returncode == 0)
        ots_messages = (ots_result.stdout + ots_result.stderr).decode("utf-8", "replace").strip()
    except Exception as exc:
        check("ots", False)
        ots_messages = str(exc)

    check("final_is_TrueType_glyf_not_CFF", "glyf" in modified and "CFF " not in modified and modified.sfntVersion == "\x00\x01\x00\x00")
    glyphs = original.getGlyphOrder()
    ocmap, mcmap = original.getBestCmap(), modified.getBestCmap()
    check("glyph_order_preserved", glyphs == modified.getGlyphOrder())
    check("all_advance_widths_preserved", all(original["hmtx"][n][0] == modified["hmtx"][n][0] for n in glyphs))
    bearing_failures = []
    for n in glyphs:
        ob, mb = bounds(original, n), bounds(modified, n)
        change = mb[0] - ob[0] if ob and mb else 0
        if modified["hmtx"][n][1] != original["hmtx"][n][1] + change:
            bearing_failures.append(n)
    check("bearing_offsets_follow_native_outline_bounds", not bearing_failures)
    check("all_cmap_subtables_preserved", original["cmap"].compile(original) == modified["cmap"].compile(modified))
    check("GSUB_preserved", original["GSUB"].compile(original) == modified["GSUB"].compile(modified))
    if modified_path.name.startswith("IntelOneMono-"):
        display_ids = {1, 2, 4, 6, 16, 17, 18, 21, 22, 25}
        def display_names(font):
            return sorted((n.nameID, n.platformID, n.platEncID, n.langID, n.toUnicode())
                          for n in font["name"].names if n.nameID in display_ids)
        check("original_display_family_and_style_names_preserved", display_names(original) == display_names(modified))
    check("UPM_1000", modified["head"].unitsPerEm == 1000)
    real_xheight = bounds(modified, "x")[3]
    check("real_xheight_matches_expected_increase",
          real_xheight == bounds(original, "x")[3] + EXPECTED_XHEIGHT_DELTA == modified["OS/2"].sxHeight)
    if original["OS/2"].usWeightClass == 400:
        check("regular_weight_xheight_matches_target", real_xheight == EXPECTED_REGULAR_XHEIGHT)
    check("cap_height_655",
          bounds(modified, "H")[3] == modified["OS/2"].sCapHeight == original["OS/2"].sCapHeight == 655)
    check("ascender_and_dot_tops_preserved", all(bounds(modified, n)[3] == bounds(original, n)[3] for n in "bdfhijktl"))
    check("descender_bottoms_preserved", all(bounds(modified, n)[1] == bounds(original, n)[1] for n in "gjpqy"))
    check("plain_lowercase_body_tops_follow_xheight_increase",
          all(bounds(modified, n)[3] == bounds(original, n)[3] + EXPECTED_XHEIGHT_DELTA for n in "acegmnopqrsuvwxyz"))
    check("lowercase_s_bottom_preserved", bounds(modified, "s")[1] == bounds(original, "s")[1])

    before_spine, after_spine = lowercase_s_spine_edges(original), lowercase_s_spine_edges(modified)
    rise = EXPECTED_XHEIGHT_DELTA / 2
    shift = rise * math.tan(math.radians(-original["post"].italicAngle))
    center = original["hmtx"]["s"][0] / 2
    before_thickness = spine_vertical_thickness(before_spine, center)
    after_thickness = spine_vertical_thickness(after_spine, center + shift)
    check("lowercase_s_spine_is_translated_without_stretching",
          len(before_spine) == len(after_spine) == 2 and
          all(abs(x2 - x1 - shift) <= 1 and abs(y2 - y1 - rise) <= 1
              for old_edge, new_edge in zip(before_spine, after_spine)
              for (x1, y1), (x2, y2) in zip(old_edge, new_edge)))
    check("lowercase_s_spine_thickness_preserved",
          before_thickness is not None and after_thickness is not None
          and abs(before_thickness - after_thickness) <= 1)

    lower_targets = {n for cp, n in ocmap.items() if ud.category(chr(cp)) == "Ll" and cp != 0x2139}
    lower_targets |= {"i.dot", "w_w_w.liga"}
    protected = set(glyphs) - lower_targets
    altered_protected, point_order_changes, changed_hint_programs = [], [], []
    old_glyf, new_glyf = original["glyf"], modified["glyf"]
    for n in glyphs:
        old_points, old_ends, old_flags = coordinates(original, n)
        new_points, new_ends, new_flags = coordinates(modified, n)
        old, new = old_glyf[n], new_glyf[n]
        if n in protected and (old_points, old_ends, old_flags) != (new_points, new_ends, new_flags):
            altered_protected.append(n)
        if (old.numberOfContours, old_ends, [flag & 1 for flag in old_flags]) != (
            new.numberOfContours, new_ends, [flag & 1 for flag in new_flags]
        ) or [c.glyphName for c in getattr(old, "components", [])] != [
            c.glyphName for c in getattr(new, "components", [])
        ]:
            point_order_changes.append(n)
        if glyph_program(old) != glyph_program(new):
            changed_hint_programs.append(n)
    check("all_non_target_outlines_match_official_TrueType", not altered_protected)
    check("TrueType_contour_and_component_indices_preserved", not point_order_changes)
    check("original_glyph_hint_programs_preserved", not changed_hint_programs)
    check("compiled_VTT_tables_present", all(tag in modified for tag in ("fpgm", "prep", "cvt ", "gasp")))
    check("VTT_source_tables_stripped", not any(tag.startswith("TSI") for tag in modified.reader.keys()))
    check("original_hint_functions_and_gridfit_settings_preserved",
          all(original.getTableData(tag) == modified.getTableData(tag) for tag in ("fpgm", "gasp")))
    cvt_before, cvt_after = original["cvt "].values, modified["cvt "].values
    check("VTT_xheight_zone_matches_outline_and_other_CVT_values_preserved",
          cvt_after[6] == real_xheight and cvt_before[:6] == cvt_after[:6] and cvt_before[7:] == cvt_after[7:])

    hhea, os2 = modified["hhea"], modified["OS/2"]
    check("preferred_hhea_and_typo_metrics",
          (hhea.ascent, hhea.descent, hhea.lineGap) == (os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap)
          == (EXPECTED_ASCENT, EXPECTED_DESCENT, 0))
    check("USE_TYPO_METRICS_set", os2.fsSelection & (1 << 7))
    check("original_Win_metrics", (os2.usWinAscent, os2.usWinDescent) ==
          (original["OS/2"].usWinAscent, original["OS/2"].usWinDescent) == (1020, 360))
    all_bounds = {n: bounds(modified, n) for n in glyphs}
    outside_win = {n: b for n, b in all_bounds.items() if b and (b[1] < -360 or b[3] > 1020)}
    added_outside_win = [n for n, b in outside_win.items() if b != bounds(original, n)]
    check("no_new_glyph_bounds_outside_original_Win_metrics", not added_outside_win)
    cell_bounds = {hex(cp): bounds(modified, mcmap[cp]) for cp in (0x2500, 0x2502, 0x2503, 0x2580, 0x2584, 0x2588, 0x258C, 0x2590, 0xE0B0, 0xE0B2)}
    check("full_block_matches_cell", cell_bounds["0x2588"] == [0, EXPECTED_DESCENT, 614, EXPECTED_ASCENT])
    def covers_cell(cp):
        _, ymin, _, ymax = cell_bounds[hex(cp)]
        return ymin <= EXPECTED_DESCENT and ymax >= EXPECTED_ASCENT
    check("box_vertical_lines_cover_cell", all(covers_cell(cp) for cp in (0x2502, 0x2503)))
    check("powerline_arrows_cover_cell", all(covers_cell(cp) for cp in (0xE0B0, 0xE0B2)))

    face = freetype.Face(str(modified_path))
    rasterizer_failures = []
    for size in RASTER_SIZES:
        face.set_pixel_sizes(0, size)
        for gid in range(face.num_glyphs):
            try:
                face.load_glyph(gid, LOAD_HINTED)
            except Exception as exc:
                rasterizer_failures.append({"ppem": size, "glyph": glyphs[gid], "error": str(exc)})
    check("FreeType_native_hinting_at_screen_sizes", not rasterizer_failures)
    check("FreeType_preferred_height", face.height == EXPECTED_LINE_HEIGHT)
    hinted_xheights = {}
    for size in range(9, 33):
        face.set_pixel_sizes(0, size)
        face.load_char("x", LOAD_HINTED)
        hinted_xheights[size] = face.glyph.outline.get_bbox().yMax / 64
    heights = list(hinted_xheights.values())
    check("hinted_xheight_grows_monotonically_with_ppem", heights == sorted(heights))

    samples = [
        ("def choose_route(routes, forecast): return best.path", "en"),
        ("Il1| O0o aegs tfij xy []{}() +-*/_", "en"),
        ("!= !== == === => -> <- <= >= <=> <-> := www 303", "en"),
        ("á é ñ ö ü č ắ ậ ộ ǰ", "en"),
        ("İ I ı i i\u0301 j\u0301 i\u0307", "tr"),
        ("i\u0307\u0301 I\u0301 J\u0301", "lt"),
        ("a\u0306\u0301 a\u0323\u0306 o\u031b\u0301 o\u0323\u0302", "vi"),
        ("e\u0301 e\u0307 p\u0301 p\u0307 j\u0301 x\u0323", "en"),
    ]
    feature_sets = [{}, {"ss01": 1}, {"ss01": 1, "ss02": 1}, {"ss03": 1}, {"ss01": 1, "ss03": 1}, {"ss04": 1}]
    shaping_failures = []
    for text, language in samples:
        for features in feature_sets:
            before = shape(ohb, text, features, language)
            after = shape(mhb, text, features, language)
            # Glyph identities and advance widths must match. Combining-mark
            # offsets may move intentionally with the modified body height.
            if [r[:3] for r in before] != [r[:3] for r in after] or any(r[0] == 0 for r in after):
                shaping_failures.append({"text": text, "language": language, "features": features, "before": before, "after": after})
    check("sample_shaping_glyphs_and_advances_preserved", not shaping_failures)
    mark_position_probes = {}
    for text, expected_y_delta in [("p\u0303", EXPECTED_XHEIGHT_DELTA), ("j\u0301", EXPECTED_XHEIGHT_DELTA),
                                   ("P\u0303", 0), ("x\u0323", 0)]:
        before, after = shape(ohb, text), shape(mhb, text)
        found = (len(before) == len(after) == 2 and before[-1][1] == after[-1][1] == 0)
        delta = after[-1][4] - before[-1][4] if found else None
        mark_position_probes[text] = {"expected_y_delta": expected_y_delta, "observed_y_delta": delta}
    check("live_mark_attachment_top_moves_bottom_and_caps_stay", all(v["expected_y_delta"] == v["observed_y_delta"] for v in mark_position_probes.values()))

    canonical_count, canonical_failures, inherited_canonical_failures = 0, [], []
    for cp in ocmap:
        text = chr(cp)
        decomp = ud.normalize("NFD", text)
        if text == decomp or not all(ord(c) in ocmap for c in decomp):
            continue
        canonical_count += 1
        src_equal = shape(ohb, text) == shape(ohb, decomp)
        dst_equal = shape(mhb, text) == shape(mhb, decomp)
        if not dst_equal:
            record = {"codepoint": f"U+{cp:04X}", "text": text, "nfd": decomp}
            (inherited_canonical_failures if not src_equal else canonical_failures).append(record)
    check("no_new_canonical_equivalence_failures", not canonical_failures)

    feature_effects = {}
    for name, text, features in [
        ("ss01", "!= == -> <=", {"ss01": 1}),
        ("ss02", "<= >=", {"ss01": 1, "ss02": 1}),
        ("ss03", "www", {"ss03": 1}),
        ("ss04", "303", {"ss04": 1}),
    ]:
        feature_effects[name] = shape(mhb, text) != shape(mhb, text, features)
    check("all_requested_stylistic_sets_effective", all(feature_effects.values()))

    return {
        "file": modified_path.name,
        "sha256": hashlib.sha256(final_bytes).hexdigest(),
        "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "checks": checks,
        "failures": failures,
        "glyph_count": len(glyphs),
        "unicode_entries": len(mcmap),
        "protected_unchanged_glyphs_checked": len(protected),
        "altered_protected_glyphs": altered_protected,
        "changed_point_structures": point_order_changes,
        "changed_hint_programs": changed_hint_programs,
        "hinted_glyphs": sum(bool(glyph_program(new_glyf[n])) for n in glyphs),
        "hinted_xheight_by_ppem": hinted_xheights,
        "bearing_offset_failures": bearing_failures,
        "ots_message": ots_messages,
        "rasterizer_loads": face.num_glyphs * len(RASTER_SIZES),
        "rasterizer_failures": rasterizer_failures,
        "canonical_pairs_tested": canonical_count,
        "new_canonical_failures": canonical_failures,
        "inherited_canonical_failures": inherited_canonical_failures,
        "shaping_sample_configurations": len(samples) * len(feature_sets),
        "shaping_failures": shaping_failures,
        "mark_position_probes": mark_position_probes,
        "stylistic_set_effects": feature_effects,
        "lowercase_s_spine_thickness": {"original": before_thickness, "modified": after_thickness},
        "cell_bounds": cell_bounds,
        "inherited_outside_Win_bounds": len(outside_win) - len(added_outside_win),
        "new_outside_Win_bounds": added_outside_win,
        "real_xheight": real_xheight,
        "recorded_xheight": modified["OS/2"].sxHeight,
        "preferred_line_height": face.height,
        "Win_line_height": os2.usWinAscent + os2.usWinDescent,
    }


def validate_collection(collection_path, font_paths):
    """Verify the collection independently of the individual TTF tests."""
    collection = TTCollection(collection_path, lazy=False, shareTables=False)
    expected = {TTFont(p)["name"].getDebugName(6): p for p in font_paths}
    checks, failures = {}, []
    def check(name, result):
        checks[name] = bool(result)
        if not result:
            failures.append(name)
    check("TTC_signature", collection_path.read_bytes()[:4] == b"ttcf")
    check("exactly_eight_faces", len(collection.fonts) == len(font_paths) == 8)
    ps_names = [font["name"].getDebugName(6) for font in collection.fonts]
    check("unique_original_PostScript_names", len(set(ps_names)) == 8 and set(ps_names) == set(expected))
    face_results = []
    for index, font in enumerate(collection.fonts):
        ps = font["name"].getDebugName(6)
        source = TTFont(expected[ps], recalcTimestamp=False)
        differing_tables = compare_payloads(font, source)
        ft = freetype.Face(str(collection_path), index=index)
        render_failures = []
        for ppem in RASTER_SIZES:
            ft.set_pixel_sizes(0, ppem)
            for gid in range(ft.num_glyphs):
                try:
                    ft.load_glyph(gid, LOAD_HINTED)
                except Exception as exc:
                    render_failures.append({"ppem": ppem, "gid": gid, "error": str(exc)})
        ft_ps = ft.postscript_name.decode("ascii")
        matching = not differing_tables
        load_ok = not render_failures and ft.num_faces == 8 and ft.num_glyphs == len(source.getGlyphOrder()) and ft_ps == ps
        check(f"face_{index}_table_payloads_match_TTF", matching)
        check(f"face_{index}_FreeType_all_glyphs_all_sizes", load_ok)
        check(f"face_{index}_FreeType_preferred_height", ft.height == EXPECTED_LINE_HEIGHT)
        face_results.append({
            "index": index, "PostScript_name": ps,
            "family": font["name"].getBestFamilyName(),
            "subfamily": font["name"].getBestSubFamilyName(),
            "source_ttf": expected[ps].name,
            "different_tables": differing_tables,
            "rasterizer_loads": ft.num_glyphs * len(RASTER_SIZES),
            "rasterizer_failures": render_failures,
            "FreeType_num_faces": ft.num_faces,
            "FreeType_glyph_count": ft.num_glyphs,
            "preferred_line_height": ft.height,
        })
    try:
        result = ots.sanitize(str(collection_path), check=True, capture_output=True)
        check("OTS_collection", result.returncode == 0)
        ots_message = (result.stdout + result.stderr).decode("utf-8", "replace").strip()
    except Exception as exc:
        check("OTS_collection", False)
        ots_message = str(exc)
    return {
        "file": collection_path.name,
        "sha256": hashlib.sha256(collection_path.read_bytes()).hexdigest(),
        "checks": checks, "failures": failures,
        "face_count": len(collection.fonts), "faces": face_results,
        "ots_message": ots_message,
        "rasterizer_loads": sum(f["rasterizer_loads"] for f in face_results),
        "comparison_note": "All table payloads compared; only head checksumAdjustment and modified timestamp are normalized.",
    }


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=root / "upstream" / "fonts" / "intel-one-mono-ttf",
                        help="directory containing the official V1.5.0 TTFs")
    parser.add_argument("--fonts", "--modified", dest="fonts", type=Path, default=root / "fonts")
    parser.add_argument("--collection", type=Path, default=root / "collection" / "IntelOneMono.ttc")
    parser.add_argument("--report", type=Path, default=root / "Validation.json")
    args = parser.parse_args()
    fonts = sorted(args.fonts.glob("*.ttf"))
    if len(fonts) != 8:
        raise SystemExit("Expected eight final static TTF files")
    results = []
    for path in fonts:
        result = validate(args.source / path.name, path)
        results.append(result)
        print(path.name, "PASS" if not result["failures"] else "FAIL", result["failures"], flush=True)
    ttc_result = validate_collection(args.collection, fonts)
    print(args.collection.name, "PASS" if not ttc_result["failures"] else "FAIL", ttc_result["failures"], flush=True)
    failures = sum(len(r["failures"]) for r in results) + len(ttc_result["failures"])
    report = {
        "family": TTFont(fonts[0])["name"].getBestFamilyName(),
        "validation_date": "2026-12-17",
        "all_checks_passed": failures == 0,
        "total_failed_checks": failures,
        "total_TTF_rasterizer_loads": sum(r["rasterizer_loads"] for r in results),
        "total_TTC_rasterizer_loads": ttc_result["rasterizer_loads"],
        "limitations": [
            "No physical macOS or Windows installation was tested; application line-height overrides remain application-dependent.",
            "The hhea, OS/2 typographic and Windows line heights match the original 1.38 em.",
            "Original tall accented capitals and overshooting box strokes can exceed the original Windows clipping bounds.",
            "The original font supports only selected GPOS base/mark combinations; those source limitations remain.",
        ],
        "fonts": results,
        "collection": ttc_result,
    }
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Total failures:", failures, flush=True)
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
