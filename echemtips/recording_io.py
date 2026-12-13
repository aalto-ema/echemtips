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
            self.offset = 0
            self.ranges = []
            self.pixel = columns.index("scan_pixel") if "scan_pixel" in columns else None
        except Exception:
            self.file.close()
            raise

    def writerow(self, row):
        """Keep native double precision, including acquisition timestamps."""
        if self.pixel is not None:
            tag = int(row["scan_pixel"])
            offset = self.offset
            if self.ranges and self.ranges[-1][0] == tag:
                self.ranges[-1][2] += 1
            else:
                self.ranges.append([tag,offset,offset+1])
            self.offset += 1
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
        if self.ranges and metadata.get('status') in ('complete','aborted') and "landing_ranges" not in self.file:
            self.file.create_dataset("landing_ranges",data=np.asarray(self.ranges,dtype="i8"),fletcher32=True)
            self.file.attrs["indexed_rows"]=self.offset
        self.file.flush()

    def close(self):
        """Release the file even when finalization failed."""
        self.file.close()


def _read_header(f):
    """Validate native schema and identify the last readable metadata slot."""
    if f.attrs.get("format") != "eChemTips/1":
        raise ValueError("Unsupported HDF5 recording format")
    columns = tuple(json.loads(f.attrs["columns"]))
    count = int(f.attrs["committed"])
    data = f["samples"]
    if not 0 <= count <= len(data) or data.ndim != 2 or data.shape[1] != len(columns) or "elapsed_s" not in columns:
        raise ValueError("Invalid sample shape or committed row count")
    active = int(f.attrs["slot"])
    for slot in (active, 1-active):
        try:
            metadata = json.loads(f[f"metadata_{slot}"][:].tobytes())
            if isinstance(metadata,dict) and metadata.get("status"):
                break
        except (OSError, KeyError, ValueError):
            continue
    else:
        raise ValueError("Both native metadata checkpoints are unavailable")
    metadata["sample_count"] = count
    return columns, count, metadata


def read_native(path):
    """Read committed rows and the matching recording schema."""
    with _library().File(path,"r") as f:
        columns,count,metadata=_read_header(f)
        rows=f["samples"][:count]
    recover_progress(path,columns,rows,metadata)
    return columns,rows,metadata


def export_raw(source, target):
    """Export the entire native recording including markers and rejected landings."""
    target = Path(target).with_suffix(".csv")
    sidecar = target.with_suffix(".json")
    if target.exists() or sidecar.exists():
        raise ValueError("Choose a new name for both output files.")
    created = []
    try:
        with _library().File(source,"r") as f:
            columns,count,meta=_read_header(f)
            with target.open("x", encoding="utf-8", newline="") as out:
                created.append(target)
                writer = csv.writer(out)
                writer.writerow(columns)
                for first in range(0,count,8192):
                    writer.writerows(f["samples"][first:min(first+8192,count)])
            recover_progress(source,columns,f["samples"],meta,count)
            meta.update(storage="CSV + JSON",exported_from="HDF5")
        with sidecar.open("x", encoding="utf-8") as out:
            created.append(sidecar)
            json.dump(meta,out,indent=2)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return target


def _entries(path):
    if not path.exists():
        return
    with path.open("rb") as stream:
        for line in stream:
            try:
                entry = json.loads(line)
            except ValueError:
                break  # interrupted last line
            if not isinstance(entry, dict):
                break
            yield entry


def recover_progress(path, columns, matrix, metadata, count=None):
    """Read partial checkpoints in memory. Never change raw files or infer completion."""
    schema = metadata.get("recording_schema_version", 1)
    if schema not in (1, 2):
        metadata.setdefault("analysis_warnings", []).append("Unknown metadata version. Verify all program settings.")
    if metadata.get("status") not in ("running","error"):
        return
    if count is None: count = len(matrix)
    params = metadata.get("parameters") or {}
    metadata["sample_count"] = count
    warnings = metadata.setdefault("analysis_warnings", [])
    warnings.append("Partial recording. Check the last landing before quantitative use.")
    try:
        for entry in _entries(Path(path).with_suffix(".progress.jsonl")):
            if not metadata.get("recording_id") or entry.get("recording_id") != metadata["recording_id"]:
                break
            if not 0 <= entry["sample_count"] <= count:
                break
            metadata["source_elapsed_origin_s"] = entry.get("origin")
            for key in ("attempts", "motion_events", "retraction_events"):
                if key in entry:
                    offset, items = entry[key]
                    if isinstance(items,list) and 0 <= offset <= len(params.get(key, [])):
                        params.setdefault(key, [])[offset:] = items
            if "marker_result" in entry:
                params["marker_result"] = entry["marker_result"]
        if "attempts" in params and "scan_pixel" in columns:
            ids = set(np.unique(matrix[:count,columns.index("scan_pixel")]))
            attempts = {a["scan_pixel"]:a for a in params["attempts"]}
            for item in _entries(Path(path).with_suffix(".decisions.jsonl")):
                k = item.get("scan_pixel")
                if item.get("event") != "landing_result" or k not in ids or len(item.get("xy",())) != 2:
                    continue
                if k in attempts and attempts[k]["xy"] != item["xy"]:
                    continue
                attempts[k] = {key:value for key,value in item.items() if key not in ("event","elapsed_s")}
            params["attempts"] = [attempts[k] for k in sorted(attempts)]
            from .data import DataRecorder
            from types import SimpleNamespace
            metadata["scan_grid"] = DataRecorder._scan_grid_metadata(SimpleNamespace(attempts=params["attempts"]))
    except (OSError, KeyError, TypeError, ValueError, IndexError) as exc:
        warnings.append(f"Partial progress log could not be fully recovered ({exc}).")

def native_landing(path,pixel):
    """Read just one landing in acquisition order, with bounded legacy fallback."""
    if not isinstance(pixel,int) or pixel<0: raise ValueError('Expected a nonnegative scan_pixel')
    with _library().File(path,'r') as f:
        columns,count,metadata=_read_header(f)
        col=columns.index('scan_pixel')
        data=f['samples']
        parts=[]
        if 'landing_ranges' in f and f.attrs.get('indexed_rows',-1)==count:
            for tag,start,stop in f['landing_ranges'][:]:
                if tag!=pixel: continue
                if not 0<=start<stop<=count: raise ValueError('Invalid native landing range')
                rows=data[start:stop]
                if not np.all(rows[:,col]==pixel): raise ValueError('Native index and sample tags disagree')
                parts.append(rows)
        else:
            for start in range(0,count,8192):
                block=data[start:min(start+8192,count)]
                match=block[block[:,col]==pixel]
                if len(match): parts.append(match)
    if not parts: raise ValueError('No samples for this scan_pixel')
    return columns,np.concatenate(parts),metadata
