from pathlib import Path

import numpy as np
import csv
import io
import json
import zipfile
from controllers.scan_result import ScanResult

class Raman2DScanReader:
    def read(self, path: Path) -> ScanResult:
        path = Path(path)

        with zipfile.ZipFile(path, "r") as zf:
            info = json.loads(zf.read("info.json"))

            with io.TextIOWrapper(zf.open("spectra.csv"), encoding="utf-8") as f:
                reader = csv.DictReader(f)
                spectra_rows = [
                    (
                        float(row["x"]),
                        float(row["y"]),
                        float(row["wavenumber_cm1"]),
                        float(row["intensity"]),
                    )
                    for row in reader
                ]

            heatmap_csv = next(
                name
                for name in zf.namelist()
                if name.startswith("heatmap_") and name.endswith(".csv")
            )

            with io.TextIOWrapper(zf.open(heatmap_csv), encoding="utf-8") as f:
                reader = csv.DictReader(f)
                heatmap_rows = [
                    (
                        int(row["x_index"]),
                        int(row["y_index"]),
                        float(row["integrated_intensity"]),
                    )
                    for row in reader
                ]

            if heatmap_rows:
                width = max(r[0] for r in heatmap_rows) + 1
                height = max(r[1] for r in heatmap_rows) + 1
                heatmap_grid = np.full((height, width), np.nan)
                for x_idx, y_idx, val in heatmap_rows:
                    heatmap_grid[y_idx, x_idx] = val
            else:
                heatmap_grid = np.full((0, 0), np.nan)

            heatmap_bounds = (
                info["heatmap"]["left_bound_cm1"],
                info["heatmap"]["right_bound_cm1"],
            )

            heatmap_png_name = f"heatmap_{heatmap_bounds[0]}_{heatmap_bounds[1]}.png"
            heatmap_png = (
                zf.read(heatmap_png_name) if heatmap_png_name in zf.namelist() else None
            )

            if "camera_overview.png" in zf.namelist():
                camera_overview_png = zf.read("camera_overview.png")
            elif "camera_view.png" in zf.namelist():
                camera_overview_png = zf.read("camera_view.png")
            else:
                camera_overview_png = None

            camera_raw_png = (
                zf.read("camera_raw.png") if "camera_raw.png" in zf.namelist() else None
            )

        return ScanResult(
            scan_meta=info["scan"],
            spectrometer_meta=info["spectrometer"],
            heatmap_bounds=heatmap_bounds,
            spectra_rows=spectra_rows,
            heatmap_grid=heatmap_grid,
            heatmap_png=heatmap_png,
            camera_overview_png=camera_overview_png,
            camera_raw_png=camera_raw_png,
        )
