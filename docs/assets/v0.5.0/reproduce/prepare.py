from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from PIL import Image


def checked(path, digest):
    path = Path(path)
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"unexpected file digest for {path}")
    return path


field = checked("field.jpg", "3a19c5dd8a927a9334bb1229a6d63711b1c0c767fb27e2286e7c84a3e2c2f5f4")
turbine = checked("turbine.zip", "55fdb1acc25f05bd9c77aac285c424e9154ffb0dbf1bbadb56b69a1142231295")
with Image.open(field) as image:
    assert image.size == (1000, 872)
    np.asarray(image.convert("L").crop((436, 187, 564, 685))).tofile("field.bin")
with ZipFile(turbine) as source:
    years = [np.loadtxt(source.open(f"gt_{year}.csv"), delimiter=",", skiprows=1)
             for year in range(2011, 2016)]
    assert years[-1].shape == (7384, 11)
    rows = np.vstack(years)
    assert rows.shape == (36733, 11) and np.isfinite(rows).all()
    rows.astype("<f8").tofile("turbine.bin")
