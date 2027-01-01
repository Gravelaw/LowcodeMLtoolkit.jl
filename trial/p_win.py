exec(open(os.environ["W"]+"/pool.py").read())
from lowcodeml import portable_forecast as _pf
_bt=_pf.backtest; _ff=_pf.fit_final; _fit=_pf.fit_forecaster; _P1=[]; _fin=[]
def _heavy(s): return s["model"] in ("neural_network","lightgbm","xgboost","catboost","arima")
def _b(panel,spec,on_fold=None,own=None,on_series=None):
    if not _heavy(spec): return _bt(panel,spec,on_fold,own,on_series)
    if not _P1: _P1.append(pool("p",None))
    s={**spec,"threads":1}; st=spec["split"]
    hs=[_pf.cut(panel,o) for o in _pf.window_origins(st)]
    last=_pf.cut(panel,_pf.last_period(panel)-_pf.delay_of(st)) if st["test_size"] else panel
    _fin[:]=[_P1[0].submit(w_.fitf,(last,s))]; fs=iter([_P1[0].submit(w_.fitf,(h,s)) for h in hs])
    _pf.fit_forecaster=lambda *a,**k:next(fs).result()
    try: return _bt(panel,spec,on_fold,own,on_series)
    finally: _pf.fit_forecaster=_fit
def _f(panel,spec,tested,on_series=None):
    if not _fin: return _ff(panel,spec,tested,on_series)
    _pf.fit_forecaster=lambda *a,**k:_fin.pop().result()
    try: return _ff(panel,spec,tested,on_series)
    finally: _pf.fit_forecaster=_fit
_pf.backtest=_b; _pf.fit_final=_f
