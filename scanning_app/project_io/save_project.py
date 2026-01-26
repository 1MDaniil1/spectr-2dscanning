import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
import csv

class Raman2DScanWriter:
    def write(
        self,
        path: Path,
        scan_meta: dict,
        spectrometer_meta: dict,
        heatmap_bounds: tuple[float, float],
        spectra_rows,
        heatmap_grid: np.ndarray,
        heatmap_png: bytes | None = None,
        camera_png: bytes | None = None,
        camera_raw_png: bytes | None = None,
    ) -> None:
        path = Path(path)
        if path.suffix != ".raman2dscan":
            path = path.with_suffix(".raman2dscan")

        left, right = heatmap_bounds

        info = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "scan": scan_meta,
            "spectrometer": spectrometer_meta,
            "heatmap": {
                "left_bound_cm1": float(left),
                "right_bound_cm1": float(right),
            },
        }

        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("info.json", json.dumps(info, indent=2))
            zf.writestr(
                "spectra.csv",
                self._rows_to_csv_bytes(spectra_rows, ["x","y","wavenumber_cm1","intensity"]),
            )

            heatmap_rows = self._heatmap_to_rows(heatmap_grid)
            zf.writestr(
                f"heatmap_{left}_{right}.csv",
                self._rows_to_csv_bytes(heatmap_rows, ["x_index","y_index","integrated_intensity"]),
            )

            if heatmap_png is not None:
                zf.writestr(
                    f"heatmap_{left}_{right}.png",
                    heatmap_png,
                )

            if camera_raw_png is not None:
                zf.writestr("camera_raw.png", camera_raw_png)

            if camera_png is not None:
                zf.writestr("camera_overview.png", camera_png)

    @staticmethod
    def _rows_to_csv_bytes(rows, header) -> bytes:
        buffer = io.StringIO()
        w = csv.writer(buffer)
        w.writerow(header)
        w.writerows(rows)
        return buffer.getvalue().encode("utf-8")

    @staticmethod
    def _heatmap_to_rows(grid):
        rows = []
        for y in range(grid.shape[0]):
            for x in range(grid.shape[1]):
                rows.append((x, y, float(grid[y, x])))
        return rows
