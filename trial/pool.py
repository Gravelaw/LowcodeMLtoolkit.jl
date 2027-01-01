import os
import multiprocessing as _mp, sys as _s
from concurrent.futures import ProcessPoolExecutor as _P
_s.path.insert(0,os.environ["W"]); import w_
def pool(key,val,n=4):
    for k in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","POLARS_MAX_THREADS"): os.environ[k]="1"
    os.environ["PYTHONPATH"]=os.environ["W"]
    m=_s.modules["__main__"]; f=m.__dict__.pop("__file__",None)
    p=_P(n,_mp.get_context("spawn"),w_.start,(key,val)); list(p.map(abs,range(n)))  # started now
    for k in ("OMP_NUM_THREADS","OPENBLAS_NUM_THREADS","POLARS_MAX_THREADS"): del os.environ[k]
    return p
