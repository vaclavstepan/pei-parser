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

## How dose rate is calculated from the counts

The ambient dose equivalent rate fields (`FastDose`/`FltDose`, µSv/h or µGy/h)
aren't a simple multiple of the raw Geiger counts - they come from a few things
documented in each file's own text header:

- **Two GM tubes, auto-switched.** The header declares
  `SmallGM OFF=1500 BigGM OFF=2500 BigGM ON=35`: a more sensitive "Big" tube
  handles low/background dose rates, and a less sensitive "Small" tube takes
  over once the Big tube's count rate would saturate it (a GM tube's dead time
  caps how fast it can count accurately). The thresholds give the switch
  hysteresis so it doesn't flicker at a boundary; `TubeStatus` records which
  tube(s) are active (documented as `1 = Small On`).
- **Fast vs. Filtered counts.** `Time 40 sec` plus `Clear counts FIFO (fast
  response) enabled` describe a sliding 40-second window sampled once a second
  (`Data Logging Interval: 1`). `Flt*` fields are averaged over the full
  window (smoother, ~40 s of lag); `Fast*` fields come from a shorter
  effective window (noisier, but reacts quickly - useful for spotting a hot
  spot while moving).
- **Counts → dose is a non-linear calibration table, not a constant factor.**
  Each header embeds a "Dose Calibration Table" mapping `(Small_cnt, Big_cnt)`
  pairs to a reference dose rate, e.g. `Big_cnt=2.11 → 0.08 µSv/h` up to
  `Big_cnt=4236.80 → 2000.00 µSv/h`. The dose-per-count ratio in that table
  climbs steadily (0.038 at the low end to 0.47 near 2000 µSv/h) rather than
  staying flat - that's the tube's dead-time saturation being compensated for,
  which is exactly why a calibrated lookup/interpolation is needed instead of
  one multiplier. Above 2000 µSv/h, `Big_cnt` is `-1` (sentinel for "not
  used") and the dose comes from `Small_cnt` alone, up to 450,000 µSv/h at the
  top of the table. The exact interpolation method between rows isn't
  documented (proprietary firmware behavior).
- **`Confid` (%)** is presumably a statistical confidence measure of the dose
  estimate, but its precise formula isn't documented and wasn't recoverable by
  inspecting the sample data (no obvious ramp-up pattern, etc.) - treat it as
  an open question rather than a derived value.

## Running tests

```bash
python3 -m unittest discover -s tests -v
```

The suite is self-contained (synthetic PEI bytes built in-process, no fixture
files needed). Tests that exercise `--gpkg`/`convert_to_geopackage` are
skipped automatically if `geopandas` isn't installed.

## Data source

Sample PEI files for testing against this parser come from
[juhele/opengeodata](https://github.com/juhele/opengeodata), by Jan Helebrant
(jan.helebrant@suro.cz).

## AI use note
Claude Code Sonnet 5 has been used to write the parser.

## License

MIT - see [LICENSE](LICENSE).
