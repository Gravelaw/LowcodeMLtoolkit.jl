exec(open(os.environ["W"]+"/pool.py").read())
from lowcodeml import portable as _c
import numpy as _np
_old=_c.check_patterns; _fp=_c.fit_patterns; _pp=_c.predict_pipeline
def _cp(df,spec,fitted,on_round=None,returned=None):
    groups,seed,n=spec["task"]=="clustering",spec["seed"],df.height
    looked=_c.some_rows(n,_c.CHECK_ROWS_ANOMALY,seed)
    if groups: looked=_np.union1d(looked,_c.some_rows(n,_c.CHECK_ROWS,seed))
    with pool("r",(df,spec,looked,None,groups)) as p: got=iter(list(p.map(w_.round_,range(_c.rounds_for(spec["task"],n)))))
    _c.fit_patterns=lambda *a,**k:"other"
    _c.predict_pipeline=lambda f,s,*a:(next(got),None) if f=="other" else _pp(f,s,*a)
    try: return _old(df,spec,fitted,on_round,returned)
    finally: _c.fit_patterns,_c.predict_pipeline=_fp,_pp
_c.check_patterns=_cp
