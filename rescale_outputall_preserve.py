#!/usr/bin/env python3
"""Rescale ADVFoam outputAll values while preserving the original XLSX layout.

The script copies every ZIP member from the source workbook and changes only
the numeric ``<v>`` values of span-dependent worksheet cells. Workbook
structure, sheet order, styles, widths, filters, shared strings, and document
properties remain byte-for-byte identical to the source.
"""

from __future__ import annotations

import argparse
import copy
import math
import os
import posixpath
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

CELL_RE = re.compile(rb"(<c\b(?P<attrs>[^>]*)>)(?P<body>.*?)(</c>)", re.DOTALL)
REF_RE = re.compile(rb'\br="([A-Z]+)([0-9]+)"')
TYPE_RE = re.compile(rb'\bt="([^"]+)"')
VALUE_RE = re.compile(rb"<v>([^<]*)</v>")
INLINE_TEXT_RE = re.compile(rb"<t(?:\s[^>]*)?>(.*?)</t>", re.DOTALL)

SUMMARY_LINEAR = {
    "thrust[N]",
    "sideforce[N]",
    "Cp_mean[N.m]",
    "Cd_mean[N.m]",
    "Mh max",
    "DHP[W]",
}

TIMESERIES_LINEAR = {
    "Fx",
    "Fy",
    "Mz",
    "Mh",
    "SpindleTorque",
    "CoupleEffortsTransportes",
    "CoupleDirection",
    "FxAll",
    "FyAll",
    "MzAll",
    "SpindleTorqueAll",
    "CoupleEffortsTransportesAll",
    "CoupleDirectionAll",
    "CouplePropulsif",
    "DHP",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--old-span", type=float, required=True)
    parser.add_argument("--new-span", type=float, required=True)
    return parser.parse_args()


def shared_strings(archive: ZipFile) -> list[str]:
    root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    strings = []
    for item in root.findall(f"{{{MAIN_NS}}}si"):
        strings.append("".join(node.text or "" for node in item.iter(f"{{{MAIN_NS}}}t")))
    return strings


def sheet_paths(archive: ZipFile) -> dict[str, str]:
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = {
        rel.attrib["Id"]: rel.attrib["Target"]
        for rel in rels.findall(f"{{{PKG_REL_NS}}}Relationship")
    }
    result = {}
    for sheet in workbook.find(f"{{{MAIN_NS}}}sheets"):
        name = sheet.attrib["name"]
        target = targets[sheet.attrib[f"{{{REL_NS}}}id"]]
        if target.startswith("/"):
            path = target.lstrip("/")
        else:
            path = posixpath.normpath(posixpath.join("xl", target))
        result[path] = name
    return result


def cell_parts(match: re.Match[bytes]) -> tuple[str, int, bytes | None, bytes]:
    attrs = match.group("attrs")
    ref_match = REF_RE.search(attrs)
    if ref_match is None:
        raise ValueError("Worksheet cell has no reference")
    cell_type_match = TYPE_RE.search(attrs)
    cell_type = cell_type_match.group(1) if cell_type_match else None
    return (
        ref_match.group(1).decode("ascii"),
        int(ref_match.group(2)),
        cell_type,
        match.group("body"),
    )


def cell_text(cell_type: bytes | None, body: bytes, strings: list[str]) -> str | None:
    value_match = VALUE_RE.search(body)
    if cell_type == b"s" and value_match is not None:
        return strings[int(value_match.group(1))]
    if cell_type == b"inlineStr":
        parts = INLINE_TEXT_RE.findall(body)
        return b"".join(parts).decode("utf-8") if parts else None
    if cell_type in (b"str", b"e") and value_match is not None:
        return value_match.group(1).decode("utf-8")
    return None


def summary_factor(label: str | None, ratio: float) -> float | None:
    if label in SUMMARY_LINEAR:
        return ratio
    if label == "kth[-]":
        return 1.0 / ratio
    if label == "kqh[-]":
        return 1.0 / ratio**1.5
    return None


def transform_sheet(
    data: bytes,
    sheet_name: str,
    strings: list[str],
    ratio: float,
) -> tuple[bytes, int]:
    headers: dict[str, str] = {}
    summary_labels: dict[int, str] = {}
    for match in CELL_RE.finditer(data):
        column, row, cell_type, body = cell_parts(match)
        text = cell_text(cell_type, body, strings)
        if text is None:
            continue
        if row == 1:
            headers[column] = text
        if sheet_name != "Summary" and column == "A":
            summary_labels[row] = text

    changed = 0

    def replace(match: re.Match[bytes]) -> bytes:
        nonlocal changed
        column, row, cell_type, body = cell_parts(match)
        if cell_type not in (None, b"n"):
            return match.group(0)
        value_match = VALUE_RE.search(body)
        if value_match is None:
            return match.group(0)

        if sheet_name == "Summary":
            factor = summary_factor(headers.get(column), ratio) if row > 1 else None
        elif column == "B":
            factor = summary_factor(summary_labels.get(row), ratio)
        elif row > 1 and headers.get(column) in TIMESERIES_LINEAR:
            factor = ratio
        else:
            factor = None
        if factor is None:
            return match.group(0)

        raw = value_match.group(1)
        try:
            value = float(raw)
        except ValueError:
            return match.group(0)
        new_value = value * factor
        if not math.isfinite(new_value):
            raise ValueError(f"Non-finite result in {sheet_name}!{column}{row}")
        # postAll.py created the source workbook with float_format="%.6g".
        # Retain that precision so displayed values match the original style.
        replacement = format(new_value, ".6g").encode("ascii")
        new_body = body[: value_match.start(1)] + replacement + body[value_match.end(1) :]
        changed += 1
        return match.group(1) + new_body + match.group(4)

    return CELL_RE.sub(replace, data), changed


def main() -> None:
    args = parse_args()
    source = args.input.resolve()
    output = args.output.resolve()
    if source == output:
        raise SystemExit("Refusing to overwrite the source workbook")
    if args.old_span <= 0 or args.new_span <= 0:
        raise SystemExit("Spans must be positive")
    if output.exists():
        raise SystemExit(f"Refusing to overwrite existing output: {output}")

    ratio = args.new_span / args.old_span
    partial = output.with_suffix(output.suffix + ".partial")
    if partial.exists():
        partial.unlink()

    print(f"source={source}", flush=True)
    print(f"output={output}", flush=True)
    print(f"linear_ratio={ratio:.15g}", flush=True)

    try:
        with ZipFile(source, "r") as reader:
            strings = shared_strings(reader)
            worksheets = sheet_paths(reader)
            processed = 0
            changed_total = 0
            with ZipFile(partial, "w", compression=ZIP_DEFLATED, allowZip64=True) as writer:
                for info in reader.infolist():
                    data = reader.read(info.filename)
                    if info.filename in worksheets:
                        sheet_name = worksheets[info.filename]
                        data, changed = transform_sheet(data, sheet_name, strings, ratio)
                        processed += 1
                        changed_total += changed
                        if processed == 1 or processed % 25 == 0 or processed == len(worksheets):
                            print(
                                f"processed_sheets={processed}/{len(worksheets)} "
                                f"current={sheet_name} changed_cells={changed_total}",
                                flush=True,
                            )
                    writer.writestr(copy.copy(info), data)
        os.replace(partial, output)
    except BaseException:
        if partial.exists():
            partial.unlink()
        raise

    print(f"completed_bytes={output.stat().st_size}", flush=True)
    print(f"changed_cells={changed_total}", flush=True)


if __name__ == "__main__":
    main()
