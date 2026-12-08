#!/usr/bin/env python3
"""
pei_to_csv.py - convert Pico Envirotec PEI binary data files to CSV.

A PEI file has three parts:

  1. A plain-text header describing the device, measurement settings and
     dose calibration table, ending with a machine-readable field table
     ("RECORDPEI definition") that fully describes the binary record
     layout used by the rest of the file.
  2. A single 0x1A ("SUB"/end-of-text) byte terminating the header.
  3. A sequence of fixed-size, little-endian binary records - one per
     logging interval - laid out exactly as declared by the field table
     from part 1.

Rather than hard-coding the record layout, this parser reads the field
table embedded in each file's own header and builds the binary decoder
from it. That keeps it working for any PEI file sharing this header
format, even if the record layout differs (e.g. a different device,
firmware version, or sensor configuration).

Usage:
    python pei_to_csv.py input.PEI [output.csv]
    python pei_to_csv.py input.PEI --gpkg output.gpkg [--layer NAME]

By default this writes a CSV using only the standard library. Passing --gpkg
writes an OGC GeoPackage of point measurements instead (one point per record,
built from the file's Lat/Lon fields) with ArcGIS-compatible attribute names,
and no CSV is written; that output requires the optional 'geopandas' package
(and shapely), imported only when --gpkg is used.
"""

import argparse
import csv
import re
import struct
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import List, Optional, Tuple, Union

Cell = Union[int, float, str]  # one decoded CSV cell value

HEADER_END_BYTE = b"\x1a"  # legacy end-of-text marker written by the device firmware

# Maps a PEI "Data_type" code to a struct format character.
# 'as' (ascii string) is handled separately since it is a fixed-length byte
# string rather than a scalar/array of numbers.
STRUCT_TYPES = {
    "by": "B",  # byte,     unsigned 0..255
    "si": "b",  # shortint, signed -128..127
    "wd": "H",  # word,     unsigned 0..65535
    "in": "h",  # integer,  signed -32768..32767
    "li": "i",  # longint,  signed 32-bit
    "fl": "f",  # float,    IEEE754 32-bit
    "db": "d",  # real,     IEEE754 64-bit
}


@dataclass
class Field:
    """One column of a PEI record, as declared in the file's own header."""

    name: str
    count: int                 # 'Array': element count ('as': string length)
    dtype: str                 # key of STRUCT_TYPES, or 'as'
    const: Optional[float]     # multiplication constant (None for 'as'/'fl'/'db')
    offset: Optional[float]    # additive offset (None for 'as')
    decimals: int              # decimal places to round to
    unit: str

    @property
    def is_string(self) -> bool:
        return self.dtype == "as"

    @property
    def is_float_type(self) -> bool:
        """'fl'/'db' values are already physical floats/doubles, not integer
        counts - per the header spec, their 'Const' column means a decimal-digit
        display precision rather than a multiplication constant.
        """
        return self.dtype in ("fl", "db")

    @property
    def column_names(self) -> List[str]:
        """CSV header name(s) this field expands to."""
        suffix = f"_{self.unit}" if self.unit else ""
        if self.is_string or self.count == 1:
            return [f"{self.name}{suffix}"]
        return [f"{self.name}{i + 1}{suffix}" for i in range(self.count)]

    @property
    def struct_format(self) -> str:
        if self.is_string:
            return f"{self.count}s"
        return STRUCT_TYPES[self.dtype] * self.count


def _decimals_from_const(const_text: str) -> int:
    """Decimal places implied by a constant string such as '1E-7' or '0.01'.

    Driving rounding from the calibration constant (rather than a fixed
    guess) keeps e.g. GPS coordinates at full precision while leaving
    integer-only fields such as timestamps and raw counts as integers.
    """
    try:
        exponent = Decimal(const_text).as_tuple().exponent
        return max(0, -exponent)
    except InvalidOperation:
        return 0


def _decimal_digit_count(const_text: str) -> int:
    """Parse a 'dec.digits' count - the header spec's meaning of the 'Const'
    column for 'fl'/'db' fields (a display precision, not a multiplier).
    """
    try:
        return max(0, int(round(float(const_text))))
    except ValueError:
        return 0


def parse_header(raw: bytes) -> Tuple[str, List[Field], int]:
    """Split off the text header and parse its binary field table.

    Returns (header_text, fields, binary_start) where binary_start is the
    byte offset at which the fixed-size binary records begin.
    """
    end = raw.find(HEADER_END_BYTE)
    if end == -1:
        raise ValueError("No header terminator (0x1A) found - not a PEI file?")
    header_text = raw[:end].decode("latin-1")

    match = re.search(
        r"RECORDPEI definition:\s*\r?\nBEGIN\r?\n(.*?)\r?\nEND",
        header_text,
        re.DOTALL,
    )
    if not match:
        raise ValueError("Could not find 'RECORDPEI definition' field table in header")

    fields = []
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line:
            continue
        # Field,Array,Data_type,Const,Offset,Unit,Comment - comment is
        # descriptive only and isn't needed to decode the binary layout.
        parts = line.split(",", 6)
        parts += [""] * (7 - len(parts))
        name, count, dtype, const, offset, unit, _comment = (p.strip() for p in parts)
        is_string = dtype == "as"
        is_float_type = dtype in ("fl", "db")
        if is_string:
            decimals = 0
        elif is_float_type:
            decimals = _decimal_digit_count(const)
        else:
            decimals = _decimals_from_const(const)
        fields.append(
            Field(
                name=name,
                count=int(count),
                dtype=dtype,
                const=None if (is_string or is_float_type) else float(const),
                offset=None if is_string else float(offset),
                decimals=decimals,
                unit=unit,
            )
        )

    binary_start = end + 1  # the 0x1A byte itself is not part of the data
    return header_text, fields, binary_start


def decode_record(raw_values: Tuple, fields: List[Field]) -> List[Cell]:
    """Expand one struct.unpack() result into output row cells.

    Integer-backed numeric fields are scaled as `raw * const + offset`.
    'fl'/'db' fields are already physical floats/doubles, so they're only
    offset and rounded to their declared decimal-digit precision, never
    multiplied or collapsed to int. String fields are decoded and have
    their fixed-width padding (spaces/NULs) stripped.
    """
    row: List[Cell] = []
    pos = 0
    for field in fields:
        if field.is_string:
            text = raw_values[pos].decode("latin-1", errors="replace")
            row.append(text.strip(" \x00"))
            pos += 1
        elif field.is_float_type:
            for _ in range(field.count):
                value = raw_values[pos] + field.offset
                row.append(round(value, field.decimals))
                pos += 1
        else:
            for _ in range(field.count):
                value = raw_values[pos] * field.const + field.offset
                value = round(value, field.decimals)
                row.append(int(value) if field.decimals == 0 else value)
                pos += 1
    return row


def iter_records(raw: bytes, binary_start: int, fields: List[Field]):
    """Yield one decoded row (list of cells) per binary record in the file."""
    record_format = "<" + "".join(field.struct_format for field in fields)
    record_size = struct.calcsize(record_format)
    payload = raw[binary_start:]

    if len(payload) % record_size != 0:
        raise ValueError(
            f"Binary payload ({len(payload)} bytes) is not a whole number of "
            f"{record_size}-byte records - header field table may not match "
            f"this file's actual layout."
        )

    for offset in range(0, len(payload), record_size):
        raw_values = struct.unpack(record_format, payload[offset:offset + record_size])
        yield decode_record(raw_values, fields)


def convert(input_path: Path, output_path: Path) -> int:
    """Convert one PEI file to CSV. Returns the number of records written."""
    raw = input_path.read_bytes()
    _, fields, binary_start = parse_header(raw)
    columns = [name for field in fields for name in field.column_names]

    count = 0
    with output_path.open("w", newline="") as out_file:
        writer = csv.writer(out_file)
        writer.writerow(columns)
        for row in iter_records(raw, binary_start, fields):
            writer.writerow(row)
            count += 1
    return count


# --- Optional OGC GeoPackage output (requires geopandas + shapely) --------
#
# ArcGIS (and the GeoPackage/geodatabase spec in general) restricts field
# names to letters, digits and underscores, starting with a letter or
# underscore, at most 64 characters, and not a reserved word - whereas a
# PEI header is free to use any text as a field name or unit. These names
# are sanitized independently of the CSV column names above so plain CSV
# output (already verified against vendor reference exports) is unaffected.
ARCGIS_MAX_FIELD_NAME_LENGTH = 64

# GeoPackage's own reserved identifiers ('fid' primary key, 'geom'/'geometry'
# geometry column) plus common SQL reserved words ArcGIS also disallows.
ARCGIS_RESERVED_NAMES = {
    "fid", "geom", "geometry", "oid", "objectid", "shape", "shape_length", "shape_area",
    "add", "all", "alter", "and", "any", "as", "asc", "between", "by", "case", "check",
    "column", "create", "date", "default", "delete", "desc", "distinct", "drop", "else",
    "exists", "for", "from", "group", "having", "in", "insert", "into", "is", "like",
    "not", "null", "on", "or", "order", "primary", "select", "set", "table", "then",
    "to", "union", "update", "user", "values", "view", "when", "where",
}


def _arcgis_safe_name(name: str) -> str:
    """Reduce one name to the character set/length ArcGIS field names allow."""
    safe = re.sub(r"[^0-9A-Za-z_]", "_", name)
    if not safe or not (safe[0].isalpha() or safe[0] == "_"):
        safe = f"F_{safe}"
    return safe[:ARCGIS_MAX_FIELD_NAME_LENGTH]


def arcgis_safe_names(names: List[str]) -> List[str]:
    """Sanitize column names for ArcGIS, de-duplicating any that collide
    (case-insensitively) after sanitization or that hit a reserved word.
    """
    used = set()
    result = []
    for name in names:
        base = _arcgis_safe_name(name)
        candidate = base
        suffix = 1
        while candidate.lower() in used or candidate.lower() in ARCGIS_RESERVED_NAMES:
            suffix += 1
            tail = f"_{suffix}"
            candidate = (base[: ARCGIS_MAX_FIELD_NAME_LENGTH - len(tail)] + tail)
        used.add(candidate.lower())
        result.append(candidate)
    return result


def _locate_lat_lon(fields: List[Field]) -> Tuple[int, int]:
    """Row-cell indices of the 'Lat'/'Lon' fields used to build point geometry."""
    index = 0
    lat_idx = lon_idx = None
    for field in fields:
        if field.name.lower() == "lat":
            lat_idx = index
        elif field.name.lower() == "lon":
            lon_idx = index
        index += len(field.column_names)

    if lat_idx is None or lon_idx is None:
        raise ValueError(
            "Could not find 'Lat'/'Lon' fields in this file's header - "
            "cannot build point geometry for GeoPackage output."
        )
    return lat_idx, lon_idx


def convert_to_geopackage(input_path: Path, output_path: Path, layer: Optional[str] = None) -> int:
    """Convert one PEI file to an OGC GeoPackage of point measurements.

    Every record becomes a point (from its Lat/Lon fields) carrying every
    decoded field as an attribute, with ArcGIS-compatible attribute names.
    Returns the number of points written.
    """
    try:
        import geopandas as gpd
        from shapely.geometry import Point
    except ImportError as exc:
        raise RuntimeError(
            "GeoPackage output requires the optional 'geopandas' package "
            "(and 'shapely'): pip install geopandas"
        ) from exc

    raw = input_path.read_bytes()
    _, fields, binary_start = parse_header(raw)
    lat_idx, lon_idx = _locate_lat_lon(fields)

    columns = arcgis_safe_names([name for field in fields for name in field.column_names])
    rows = list(iter_records(raw, binary_start, fields))

    geometry = [Point(row[lon_idx], row[lat_idx]) for row in rows]
    attributes = [dict(zip(columns, row)) for row in rows]

    gdf = gpd.GeoDataFrame(attributes, geometry=geometry, crs="EPSG:4326")
    gdf.to_file(output_path, layer=layer or input_path.stem, driver="GPKG")
    return len(rows)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert a Pico Envirotec PEI binary data file to CSV."
    )
    parser.add_argument("input", type=Path, help="input .PEI file")
    parser.add_argument(
        "output",
        type=Path,
        nargs="?",
        help="output .csv file (default: input file name with .csv extension; "
        "ignored if --gpkg is given, since only one output is written)",
    )
    parser.add_argument(
        "--gpkg",
        type=Path,
        metavar="FILE",
        help="write an OGC GeoPackage of point measurements instead of CSV "
        "(requires geopandas)",
    )
    parser.add_argument(
        "--layer",
        metavar="NAME",
        help="layer name inside the GeoPackage (default: input file name)",
    )
    args = parser.parse_args(argv)

    if args.gpkg:
        point_count = convert_to_geopackage(args.input, args.gpkg, layer=args.layer)
        print(f"Wrote {point_count} points to {args.gpkg}", file=sys.stderr)
    else:
        output_path = args.output or args.input.with_suffix(".csv")
        count = convert(args.input, output_path)
        print(f"Wrote {count} records to {output_path}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
