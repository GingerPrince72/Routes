# TXP Routes 9.6 Integrated Test

This directory contains the Dellboy Integrated Test source and offline tests. It is not a production deployment. Launch from the repository root with `Start-IntegratedTest.ps1`; add `-Relay` only when the private relay also needs starting. The launcher expects existing private runtime data under `.routes-local`, outside the tracked source.

The outlet database, request journal, backups, credentials, TLS material and OCR model files are private runtime dependencies and are not included. Do not use production data for automated tests. The external OCR language model is not included in this source baseline.

For offline tests, use Python with the existing application dependencies and pytest, then run `python -B run_offline_tests.py tests` from this directory. The runner blocks non-loopback connections and uses temporary database and journal paths. A real iPhone Shortcut-to-review test remains necessary; no paid Google call is needed for the offline suite.

The Malta street-name reference is derived from OpenStreetMap data: © OpenStreetMap contributors, ODbL 1.0; see https://www.openstreetmap.org/copyright and https://download.geofabrik.de/europe/malta/. It is not a house-number verification service.

The offline baseline on 18 December 2026 reported 132 passed, 7 failed, 4 subtests passed and 3 OR-Tools warnings. Failures cover active-route UI, release UI, residential UI/update, and the legacy revision 9.3 app mock; investigate before treating the suite as green.
