"""Chunked native storage and lossless raw recording interchange."""
from pathlib import Path
import csv
import json
import numpy as np


def _library():
    try:
        import h5py
        return h5py
    except ImportError as exc:
        raise ValueError("Install the h5py dependency or select CSV + JSON.") from exc


class H5Stream:
    """Append numeric blocks and publish the committed row count after flushing."""

    def __init__(self, path, columns):
        self.file = _library().File(path, "x")
        self.columns = columns
        try:
            self.data = self.file.create_dataset("samples", (0,len(columns)), dtype="f8",
                maxshape=(None,len(columns)), chunks=(1024,len(columns)),
                compression="gzip", compression_opts=1, shuffle=True, fletcher32=True)
            self.file.attrs["format"] = "eChemTips/1"
            self.file.attrs["columns"] = json.dumps(columns)
            self.file.attrs["committed"] = 0
            self.file.attrs["slot"] = 0
            self.pending = []
        except Exception:
            self.file.close()
            raise

    def writerow(self, row):
        """Keep native double precision, including acquisition timestamps."""
        self.pending.append([row[k] for k in self.columns])
        if len(self.pending) >= 1024:
            self.flush()

    def flush(self):
        """Expose only fully written blocks."""
        if self.pending:
            start = len(self.data)
            self.data.resize(start + len(self.pending), axis=0)
            self.data[start:] = self.pending
            self.file.flush()
            self.file.attrs.modify("committed",len(self.data))
            self.pending.clear()
        self.file.flush()

    def checkpoint(self, metadata):
        """Alternate metadata slots to retain the previous complete snapshot."""
        self.flush()
        slot = 1 - int(self.file.attrs["slot"])
        key = f"metadata_{slot}"
        if key in self.file:
            del self.file[key]
        self.file.create_dataset(key,data=np.frombuffer(json.dumps(metadata).encode(),dtype="u1"),compression="gzip")
        self.file.flush()
        self.file.attrs.modify("slot",slot)
        self.file.flush()

    def close(self):
        """Release the file even when finalization failed."""
        self.file.close()


def read_native(path):
    """Read committed rows and the matching recording schema."""
    with _library().File(path, "r") as f:
        if f.attrs.get("format") != "eChemTips/1":
            raise ValueError("Unsupported HDF5 recording format")
        columns = tuple(json.loads(f.attrs["columns"]))
        count = int(f.attrs["committed"])
        data = f["samples"]
        if not 0 <= count <= len(data) or data.ndim != 2 or data.shape[1] != len(columns) or "elapsed_s" not in columns:
            raise ValueError("Invalid sample shape or committed row count")
        metadata = json.loads(f["metadata_" + str(f.attrs["slot"])][:].tobytes())
        metadata["sample_count"] = count
        return columns, data[:count], metadata


def export_raw(source, target):
    """Export the entire native recording including markers and rejected landings."""
    target = Path(target).with_suffix(".csv")
    sidecar = target.with_suffix(".json")
    if target.exists() or sidecar.exists():
        raise ValueError("Choose a new name for both output files.")
    columns, rows, meta = read_native(source)
    created = []
    try:
        with target.open("x", encoding="utf-8", newline="") as out:
            created.append(target)
            writer = csv.writer(out)
            writer.writerow(columns)
            writer.writerows(rows)
        with sidecar.open("x", encoding="utf-8") as out:
            created.append(sidecar)
            json.dump(meta,out,indent=2)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return target
