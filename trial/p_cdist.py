import numpy as _np
from lowcodeml import portable as _c
from scipy.spatial.distance import cdist as _cd
from concurrent.futures import ThreadPoolExecutor as _T
_n=int(os.environ.get("THR","1")); _pool=_T(_n)
def _pk(model,x):
    V=_np.array(model["vectors"],dtype=_np.float64); W,s=_np.atleast_2d(_np.array(model["coef"])),_np.atleast_1d(model["intercept"])
    def scores(part):
        near=_cd(part.astype(_np.float64),V,"sqeuclidean"); near=_np.exp(-model["gamma"]*near)
        return _np.column_stack([(near*w).sum(axis=1)+b for w,b in zip(W,s,strict=True)])
    rows=max(1,200_000//max(len(V),1)); at=range(0,max(len(x),1),rows)
    f=lambda i:scores(x[i:i+rows])
    got=list(_pool.map(f,at)) if _n>1 and len(at)>3 else [f(i) for i in at]
    out=_c._linked(_np.concatenate(got),model["link"]); return out if model["link"]=="softmax" else out[:,0]
_c._predict_kernel=_pk
