"""Tests for pei_to_csv.py.

Every PEI input here is a synthetic byte string assembled in-process by
`build_pei_bytes()` rather than a binary fixture file, so this suite is
self-contained and runs the same on a bare clone of the repository - no
large binary blobs committed, no dependency on the demo datasets this
parser was originally validated against.

Run with:
    python3 -m unittest discover -s tests -v

Tests that need the optional 'geopandas' dependency are skipped
automatically when it isn't installed.
"""

import csv
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pei_to_csv as pc

try:
    import geopandas  # noqa: F401
    HAVE_GEOPANDAS = True
except ImportError:
    HAVE_GEOPANDAS = False


# --- Synthetic PEI file construction ---------------------------------------

HEADER_PREAMBLE = (
    "/mnt/sdcard/PEI/PDose/Data/TEST.PEI\r\n"
    "TEST-0000\r\n"
    "1.1.2020 00:00:00\r\n"
    "Pico Envirotec Inc. BINARY Data Format, Test\r\n"
    "Free-form preamble text that is not part of the field table.\r\n"
)


def build_pei_bytes(field_lines, records):
    """Assemble a synthetic PEI file: text header + 0x1A + binary records."""
    header_text = (
        HEADER_PREAMBLE
        + "RECORDPEI definition:\r\n"
        + "BEGIN\r\n"
        + "\r\n".join(field_lines)
        + "\r\nEND\r\n\r\n"
    )
    return header_text.encode("latin-1") + b"\x1a" + b"".join(records)


# A field table exercising every PEI data type - including 'fl'/'db' and a
# count>1 *numeric* field - none of which appear in the real demo captures
# this parser was first validated against (those only use li/by/wd/as).
FULL_FIELD_TABLE = [
    "RECS,1,li,1,0,fid,fiducial-records",
    "Lat,1,li,1E-7,0,deg,",
    "Lon,1,li,1E-7,0,deg,",
    "Flag,1,by,1,0,,",
    "Small,1,si,1,0,,",
    "Short,1,in,1,0,,",
    "Word,1,wd,0.0016,0,pct,",
    "Temp,1,fl,1,0,C,",
    "Big,1,db,3,0,m,",
    "Label,5,as,0.000000,0.000000,,",
    "Multi,2,li,0.5,1,x,",
]
# Independently derived from FULL_FIELD_TABLE above (not via pei_to_csv) so
# this test doesn't just check the library against itself.
FULL_RECORD_FORMAT = "<iiiBbhHfd5sii"

EXPECTED_COLUMNS = [
    "RECS_fid", "Lat_deg", "Lon_deg", "Flag", "Small", "Short", "Word_pct",
    "Temp_C", "Big_m", "Label", "Multi1_x", "Multi2_x",
]

SAMPLE_RECORD_VALUES = [
    dict(recs=0, lat=501234567, lon=142345678, flag=200, small=-100, short_=-12345,
         word=12345, temp=23.5, big=123.456789, label="AB", multi=(10, 20)),
    dict(recs=1, lat=501234999, lon=142345999, flag=1, small=5, short_=100,
         word=100, temp=-1.25, big=-0.004, label="", multi=(0, -4)),
]


def pack_full_record(recs, lat, lon, flag, small, short_, word, temp, big, label, multi):
    return struct.pack(
        FULL_RECORD_FORMAT,
        recs, lat, lon, flag, small, short_, word, temp, big,
        label.encode("latin-1").ljust(5, b" ")[:5],
        multi[0], multi[1],
    )


def build_full_sample_bytes():
    records = [pack_full_record(**v) for v in SAMPLE_RECORD_VALUES]
    return build_pei_bytes(FULL_FIELD_TABLE, records)


def expected_rows():
    """Expected decoded rows, computed from the header spec's own formulas:
    raw*const+offset (rounded) for integer-backed types, raw+offset
    (rounded) for 'fl'/'db', and stripped text for 'as'.
    """
    rows = []
    for v in SAMPLE_RECORD_VALUES:
        rows.append([
            v["recs"],
            round(v["lat"] * 1e-7, 7),
            round(v["lon"] * 1e-7, 7),
            v["flag"],
            v["small"],
            v["short_"],
            round(v["word"] * 0.0016, 4),
            round(v["temp"], 1),
            round(v["big"], 3),
            v["label"],
            round(v["multi"][0] * 0.5 + 1, 1),
            round(v["multi"][1] * 0.5 + 1, 1),
        ])
    return rows


# --- Header parsing ----------------------------------------------------------

class HeaderParsingTests(unittest.TestCase):
    def test_parses_all_data_types(self):
        raw = build_full_sample_bytes()
        header_text, fields, binary_start = pc.parse_header(raw)

        self.assertIn("RECORDPEI definition", header_text)
        self.assertEqual(
            [f.name for f in fields],
            ["RECS", "Lat", "Lon", "Flag", "Small", "Short", "Word", "Temp",
             "Big", "Label", "Multi"],
        )
        self.assertEqual(
            [f.dtype for f in fields],
            ["li", "li", "li", "by", "si", "in", "wd", "fl", "db", "as", "li"],
        )
        self.assertEqual(raw[binary_start - 1:binary_start], b"\x1a")

    def test_fl_and_db_const_is_a_decimal_digit_count_not_a_multiplier(self):
        # Per the header's own documentation: "For 'db' and 'fl' Const =
        # dec.digits" / "For other Const = multiplication constant".
        raw = build_full_sample_bytes()
        _, fields, _ = pc.parse_header(raw)
        by_name = {f.name: f for f in fields}

        self.assertTrue(by_name["Temp"].is_float_type)
        self.assertIsNone(by_name["Temp"].const)
        self.assertEqual(by_name["Temp"].decimals, 1)

        self.assertTrue(by_name["Big"].is_float_type)
        self.assertIsNone(by_name["Big"].const)
        self.assertEqual(by_name["Big"].decimals, 3)

        # A non-fl/db type with the same-looking constant is still a multiplier.
        self.assertFalse(by_name["Word"].is_float_type)
        self.assertEqual(by_name["Word"].const, 0.0016)

    def test_missing_terminator_raises(self):
        text = HEADER_PREAMBLE + "RECORDPEI definition:\r\nBEGIN\r\nRECS,1,li,1,0,fid,\r\nEND\r\n\r\n"
        raw = text.encode("latin-1")  # deliberately no 0x1A terminator byte
        with self.assertRaises(ValueError):
            pc.parse_header(raw)

    def test_missing_field_table_raises(self):
        raw = (HEADER_PREAMBLE + "no field table in this header\r\n").encode("latin-1") + b"\x1a"
        with self.assertRaises(ValueError):
            pc.parse_header(raw)


# --- Record decoding -----------------------------------------------------------

class RecordDecodingTests(unittest.TestCase):
    def test_decode_matches_header_spec_formulas(self):
        raw = build_full_sample_bytes()
        _, fields, binary_start = pc.parse_header(raw)
        rows = list(pc.iter_records(raw, binary_start, fields))
        self.assertEqual(rows, expected_rows())

    def test_string_padding_is_stripped(self):
        raw = build_full_sample_bytes()
        _, fields, binary_start = pc.parse_header(raw)
        rows = list(pc.iter_records(raw, binary_start, fields))
        label_col = EXPECTED_COLUMNS.index("Label")
        self.assertEqual(rows[0][label_col], "AB")
        self.assertEqual(rows[1][label_col], "")

    def test_mismatched_payload_length_raises(self):
        raw = build_full_sample_bytes()
        _, fields, binary_start = pc.parse_header(raw)
        truncated = raw[:-1]  # chop one trailing byte off the binary payload
        with self.assertRaises(ValueError):
            list(pc.iter_records(truncated, binary_start, fields))


# --- End-to-end CSV conversion --------------------------------------------------

class ConvertCsvTests(unittest.TestCase):
    def test_convert_writes_expected_csv(self):
        raw = build_full_sample_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            pei_path = Path(tmp) / "sample.PEI"
            csv_path = Path(tmp) / "out.csv"
            pei_path.write_bytes(raw)

            count = pc.convert(pei_path, csv_path)

            self.assertEqual(count, len(SAMPLE_RECORD_VALUES))
            with csv_path.open(newline="") as f:
                reader = list(csv.reader(f))

            self.assertEqual(reader[0], EXPECTED_COLUMNS)
            for row, expected in zip(reader[1:], expected_rows()):
                self.assertEqual(len(row), len(expected))
                for cell, exp in zip(row, expected):
                    if isinstance(exp, float):
                        self.assertAlmostEqual(float(cell), exp)
                    else:
                        self.assertEqual(cell, str(exp))


# --- ArcGIS-safe field names --------------------------------------------------

class ArcgisSafeNamesTests(unittest.TestCase):
    def test_sanitizes_and_dedupes(self):
        names = [
            "RECS_fid", "fid", "geom", "Confid_pct", "1stReading",
            "Temp (°C)", "SELECT", "Confid_pct", "a" * 70,
        ]
        result = pc.arcgis_safe_names(names)

        self.assertEqual(result[0], "RECS_fid")      # no conflict - untouched
        self.assertEqual(result[1], "fid_2")         # reserved ('fid') - suffixed
        self.assertEqual(result[2], "geom_2")        # reserved ('geom') - suffixed
        self.assertEqual(result[3], "Confid_pct")    # untouched (first occurrence)
        self.assertTrue(result[4].startswith("F_"))  # digit-leading - prefixed
        self.assertTrue(all(c.isalnum() or c == "_" for c in result[5]))
        self.assertEqual(result[6], "SELECT_2")       # reserved SQL keyword - suffixed
        self.assertEqual(result[7], "Confid_pct_2")   # duplicate - suffixed
        self.assertLessEqual(len(result[8]), 64)      # truncated to ArcGIS's limit
        self.assertEqual(len({n.lower() for n in result}), len(result))  # all unique


# --- Lat/Lon geometry location ------------------------------------------------

class LocateLatLonTests(unittest.TestCase):
    def test_locates_lat_lon_cell_indices(self):
        raw = build_full_sample_bytes()
        _, fields, _ = pc.parse_header(raw)
        self.assertEqual(pc._locate_lat_lon(fields), (1, 2))

    def test_raises_without_lat_lon_fields(self):
        raw = build_pei_bytes(["RECS,1,li,1,0,fid,"], [struct.pack("<i", 0)])
        _, fields, _ = pc.parse_header(raw)
        with self.assertRaises(ValueError):
            pc._locate_lat_lon(fields)


# --- GeoPackage output (requires geopandas) -----------------------------------

@unittest.skipUnless(HAVE_GEOPANDAS, "geopandas is not installed")
class GeoPackageConversionTests(unittest.TestCase):
    def test_convert_to_geopackage(self):
        import geopandas as gpd

        raw = build_full_sample_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            pei_path = Path(tmp) / "sample.PEI"
            gpkg_path = Path(tmp) / "out.gpkg"
            pei_path.write_bytes(raw)

            count = pc.convert_to_geopackage(pei_path, gpkg_path, layer="sample")
            self.assertEqual(count, len(SAMPLE_RECORD_VALUES))

            gdf = gpd.read_file(gpkg_path, layer="sample")
            self.assertEqual(len(gdf), len(SAMPLE_RECORD_VALUES))
            self.assertEqual(str(gdf.crs), "EPSG:4326")
            self.assertEqual(set(EXPECTED_COLUMNS) - set(gdf.columns), set())

            expected = expected_rows()[0]
            point = gdf.geometry.iloc[0]
            self.assertAlmostEqual(point.x, expected[2])  # Lon
            self.assertAlmostEqual(point.y, expected[1])  # Lat
            self.assertEqual(gdf["Label"].iloc[0], "AB")
            self.assertEqual(int(gdf["RECS_fid"].iloc[1]), 1)


# --- CLI: --gpkg and CSV output are mutually exclusive ------------------------

class CliMutualExclusionTests(unittest.TestCase):
    def test_default_writes_only_csv(self):
        raw = build_full_sample_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            pei_path = Path(tmp) / "sample.PEI"
            csv_path = Path(tmp) / "out.csv"
            pei_path.write_bytes(raw)

            pc.main([str(pei_path), str(csv_path)])

            self.assertTrue(csv_path.exists())
            self.assertFalse((Path(tmp) / "out.gpkg").exists())

    @unittest.skipUnless(HAVE_GEOPANDAS, "geopandas is not installed")
    def test_gpkg_flag_suppresses_csv(self):
        raw = build_full_sample_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            pei_path = Path(tmp) / "sample.PEI"
            csv_path = Path(tmp) / "would_be.csv"  # positional output - should be ignored
            gpkg_path = Path(tmp) / "out.gpkg"
            pei_path.write_bytes(raw)

            pc.main([str(pei_path), str(csv_path), "--gpkg", str(gpkg_path)])

            self.assertTrue(gpkg_path.exists())
            self.assertFalse(csv_path.exists())


if __name__ == "__main__":
    unittest.main()
