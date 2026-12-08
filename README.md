# pei-parser

A small, dependency-light parser for Pico Envirotec **PEI** binary data files,
as produced by Mob-DOSE / PDOSE-3 portable radiation survey devices. Converts
a `.PEI` file to either a CSV table or an OGC GeoPackage of point
measurements.

## Why this works for different devices/firmware

A PEI file isn't just raw binary - each file's own text header includes a
machine-readable field table (`RECORDPEI definition`) describing the exact
layout of the binary records that follow: field names, array lengths, data
types, scaling constants and units. Rather than hard-coding that layout, this
parser reads the field table from the file at hand and builds the binary
decoder from it, so it keeps working for PEI files from a different device,
firmware version, or sensor configuration, as long as they follow the same
self-describing header format.

## Usage

```bash
# CSV
python pei_to_csv.py input.PEI [output.csv]

# OGC GeoPackage of point measurements (no CSV written)
python pei_to_csv.py input.PEI --gpkg output.gpkg [--layer NAME]
```

`--gpkg` and the CSV output are mutually exclusive - only one file is
written per run. If `output.csv` is omitted (and `--gpkg` isn't given), it
defaults to the input file name with a `.csv` extension.

## Requirements

- Python 3.8+
- CSV output uses only the standard library.
- `--gpkg` additionally requires [`geopandas`](https://geopandas.org) and
  `shapely` (`pip install geopandas`), imported only when that flag is used.

## GeoPackage output

Each record becomes a point built from the file's `Lat`/`Lon` fields,
carrying every decoded field as an attribute, in EPSG:4326. Attribute names
are sanitized to be ArcGIS-compatible: letters/digits/underscores only,
starting with a letter or underscore, at most 64 characters, with reserved
names (`fid`, `geom`, SQL keywords, ...) and duplicate names suffixed to stay
unique.

## Data source

Sample PEI files for testing against this parser come from
[juhele/opengeodata](https://github.com/juhele/opengeodata), by Jan Helebrant
(jan.helebrant@suro.cz).

## AI use note
Claude Code Sonnet 5 has been used to write the parser.

## License

MIT - see [LICENSE](LICENSE).
