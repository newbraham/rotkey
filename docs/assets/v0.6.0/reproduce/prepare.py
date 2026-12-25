import csv
from hashlib import sha256
import io
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from PIL import Image


def checked(path, digest):
    path = Path(path)
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"unexpected file digest for {path}")
    return path


moon = checked("moon.png", "78739619d11f7eb9c165bb5d2efd4772cee557812ec847532dbb1d92ef71f577")
energy = checked("energy.zip", "2fccf354445d886e7917620b0195db1f3e3e34d5a067a93b844694a4c561255a")

with Image.open(moon) as image:
    assert image.size == (512, 512)
    crop = np.asarray(image.convert("L"), dtype=np.uint8)[14:498, 192:320]
    assert crop.shape == (484, 128)
    crop.tofile("moon.bin")

with ZipFile(energy) as source:
    with source.open("energydata_complete.csv") as handle:
        reader = csv.reader(io.TextIOWrapper(handle, encoding="utf-8"))
        header = next(reader)
        assert header[1] == "Appliances" and len(header) == 29
        rows = np.array(
            [[float(row[1]), *(float(row[i]) for i in range(2, 27))] for row in reader],
            dtype="<f8",
        )
    assert rows.shape == (19735, 26) and np.isfinite(rows).all()
    rows.tofile("energy.bin")
