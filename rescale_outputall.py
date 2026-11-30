#!/usr/bin/env python3
"""Create a span-rescaled copy of an ADVFoam outputAll workbook.

ADVFoam post-processing scales the 0.1 m CFD slice by ``Lpale / 0.1``.
Consequently, dimensional forces, moments, and power are linear in Lpale.
Most nondimensional coefficients are invariant; kth and kqh retain an
explicit swept-area dependence and therefore scale as L^-1 and L^-3/2.
"""

from __future__ import annotations

import argparse
import math
import os
from datetime import datetime
from numbers import Real
from pathlib import Path

from openpyxl import load_workbook
import xlsxwriter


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


def scaled_summary(value: object, label: object, ratio: float) -> object:
    if not isinstance(value, Real) or isinstance(value, bool):
        return value
    if label in SUMMARY_LINEAR:
        return value * ratio
    if label == "kth[-]":
        return value / ratio
    if label == "kqh[-]":
        return value / ratio**1.5
    return value


def scaled_timeseries(value: object, label: object, ratio: float) -> object:
    if (
        isinstance(value, Real)
        and not isinstance(value, bool)
        and label in TIMESERIES_LINEAR
    ):
        return value * ratio
    return value


def write_cell(sheet, row: int, col: int, value: object, cell_format=None) -> None:
    if value is None:
        return
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        sheet.write_blank(row, col, None, cell_format)
        return
    sheet.write(row, col, value, cell_format)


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
    print(f"old_span_m={args.old_span:.12g}", flush=True)
    print(f"new_span_m={args.new_span:.12g}", flush=True)
    print(f"linear_ratio={ratio:.15g}", flush=True)

    reader = load_workbook(source, read_only=True, data_only=False)
    writer = xlsxwriter.Workbook(
        partial,
        {"constant_memory": True, "nan_inf_to_errors": True},
    )
    writer.use_zip64()
    header_format = writer.add_format({"bold": True})
    index_format = writer.add_format({"bold": True})
    title_format = writer.add_format({"bold": True, "font_size": 14})
    number_format = writer.add_format({"num_format": "0.######"})

    try:
        total = len(reader.sheetnames)
        for sheet_number, sheet_name in enumerate(reader.sheetnames, start=1):
            source_sheet = reader[sheet_name]
            target_sheet = writer.add_worksheet(sheet_name)
            target_sheet.set_column(0, 0, 22)
            target_sheet.set_column(1, 2, 15)
            target_sheet.set_column(3, max(3, source_sheet.max_column - 1), 17)

            if sheet_name == "Summary":
                header = []
                for row_number, row in enumerate(
                    source_sheet.iter_rows(values_only=True)
                ):
                    values = list(row)
                    if row_number == 0:
                        header = values
                    for column_number, value in enumerate(values):
                        label = header[column_number] if header else None
                        value = scaled_summary(value, label, ratio)
                        fmt = header_format if row_number == 0 else number_format
                        if column_number == 0 and row_number > 0:
                            fmt = index_format
                        write_cell(
                            target_sheet,
                            row_number,
                            column_number,
                            value,
                            fmt,
                        )
                    extra_column = len(values)
                    write_cell(
                        target_sheet,
                        row_number,
                        extra_column,
                        "Lpale [m]" if row_number == 0 else args.new_span,
                        header_format if row_number == 0 else number_format,
                    )
                target_sheet.freeze_panes(1, 1)
                target_sheet.autofilter(
                    0, 0, source_sheet.max_row - 1, source_sheet.max_column
                )
                target_sheet.set_column(source_sheet.max_column, source_sheet.max_column, 13)
            else:
                timeseries_header: list[object] = []
                for row_number, row in enumerate(
                    source_sheet.iter_rows(values_only=True)
                ):
                    values = list(row)
                    if row_number == 0:
                        timeseries_header = values
                    summary_label = values[0] if values else None
                    for column_number, value in enumerate(values):
                        if column_number == 1:
                            value = scaled_summary(value, summary_label, ratio)
                        if column_number >= 3 and timeseries_header:
                            value = scaled_timeseries(
                                value,
                                timeseries_header[column_number],
                                ratio,
                            )
                        fmt = number_format
                        if row_number == 0 and column_number >= 3:
                            fmt = header_format
                        elif column_number == 0 and summary_label is not None:
                            fmt = index_format
                        elif row_number == 2 and column_number == 1:
                            fmt = header_format
                        write_cell(
                            target_sheet,
                            row_number,
                            column_number,
                            value,
                            fmt,
                        )
                target_sheet.freeze_panes(1, 3)

            if sheet_number == 1 or sheet_number % 25 == 0 or sheet_number == total:
                print(
                    f"processed_sheets={sheet_number}/{total} current={sheet_name}",
                    flush=True,
                )

        metadata = writer.add_worksheet("Rescaling")
        metadata.set_column(0, 0, 32)
        metadata.set_column(1, 1, 80)
        metadata.write(0, 0, "ADVFoam outputAll rescaling", title_format)
        rows = [
            ("Source workbook", str(source)),
            ("Source Lpale [m]", args.old_span),
            ("Rescaled Lpale [m]", args.new_span),
            ("Linear scale factor", ratio),
            ("Generated", datetime.now().astimezone().isoformat()),
            (
                "Linear fields",
                ", ".join(sorted(SUMMARY_LINEAR | TIMESERIES_LINEAR)),
            ),
            ("kth scaling", "old kth / linear scale factor"),
            ("kqh scaling", "old kqh / (linear scale factor ^ 1.5)"),
            (
                "Invariant outputs",
                "eta_Cp, ktvoith, kqvoith, ks, kd, geometry angles, speeds",
            ),
            (
                "Method",
                "Exact span rescaling of the existing 0.1 m quasi-2D CFD outputs; no CFD rerun.",
            ),
        ]
        for row_number, (key, value) in enumerate(rows, start=2):
            metadata.write(row_number, 0, key, index_format)
            metadata.write(row_number, 1, value, number_format)
    except BaseException:
        reader.close()
        writer.close()
        if partial.exists():
            partial.unlink()
        raise
    else:
        reader.close()
        writer.close()
        os.replace(partial, output)
        print(f"completed_bytes={output.stat().st_size}", flush=True)


if __name__ == "__main__":
    main()
