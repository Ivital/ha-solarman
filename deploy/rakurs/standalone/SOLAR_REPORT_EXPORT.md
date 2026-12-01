# RAKURS engineering report export (V61)

Available from the rendered POA scenario, PV forecast, tilt optimization,
matched-year comparison and multi-year optimization reports.

- JSON retains the complete exact response, with report kind and UTC export time.
- XLSX is generated locally as a genuine Open XML workbook with typed numeric
  and boolean cells, blank null cells, text-only strings (never formulas),
  separate tables for nested record collections, and a report passport.
  Parent context identifies the inverter, month, year, angle and interval.
- Print / PDF prepares an independent A4 landscape document, without the
  dashboard or navigation, with repeated table headings and wide tables split
  into readable column groups. Choose Save as PDF in the browser print dialog.
  This is browser PDF export, not a direct server-generated PDF download.

All formats use the already displayed report response. No additional API calls,
MySQL writes, hardware commands, external libraries or third-party document
services are needed. Missing data are never substituted with zero; the report
preserves coverage, UTC timestamps, scenario parameters and the distinction
between modeled energy and measurements. JSON is the lossless interchange
format. XLSX and PDF are human-readable representations, not new measurements.

The Chromium acceptance test downloads an actual XLSX, checks ZIP integrity,
parses the workbook and worksheet XML, verifies numeric cells and absence of
formulas, then renders the print-only report as PDF and checks cleanup.
