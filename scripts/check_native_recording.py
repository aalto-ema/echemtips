"""Exercise native checkpoints, partial tails, range lookup and text export offline."""
import argparse
import csv
from pathlib import Path
import tempfile
import numpy as np
from echemtips.recording_io import H5Stream, export_raw, native_landing, read_native


def exercise(rows):
    """Emit a reproducible status summary and fail if any round trip differs."""
    with tempfile.TemporaryDirectory() as root:
        path=Path(root)/"stress.h5"
        columns=("elapsed_s","scan_pixel","current1_na","voltage1_v")
        stream=H5Stream(path,columns)
        try:
            stream.checkpoint(dict(status="running"))
            for i in range(rows):
                stream.writerow(dict(elapsed_s=i*.00257,scan_pixel=i//1000,current1_na=1e-4*(i%123),voltage1_v=.2))
            stream.checkpoint(dict(status='aborted',parameters=dict(attempts=[dict(scan_pixel=i) for i in range(rows//1000)])))
            stream.data.resize(rows+100,axis=0)
        finally: stream.close()
        _,matrix,metadata=read_native(path)
        assert len(matrix)==rows and metadata["status"]=="aborted"
        k=(rows-1)//2000
        assert np.array_equal(native_landing(path,k)[1],matrix[matrix[:,1]==k])
        target=export_raw(path,Path(root)/'export.csv')
        with target.open() as file: assert sum(1 for _ in csv.reader(file))==rows+1
        print(f'{rows:,} committed samples, {rows*.00257/3600:.2f} simulated hours. Tail ignored, landing verified and CSV count matched.')


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument('--rows',type=int,default=1_500_000)
    exercise(parser.parse_args().rows)
