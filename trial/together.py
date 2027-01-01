"""All parts in one process: import in this order, use in turn, then in pairs at once. Prints the OpenMP libraries."""
import sys, json, itertools, hashlib, threading, time, faulthandler
faulthandler.enable()
order=sys.argv[1].split(",")
import importlib
for m in order: importlib.import_module(m)
import numpy as np
r=np.random.default_rng(0); X=r.normal(size=(20000,20)); y=(X[:,0]+X[:,1]*X[:,2]+r.normal(size=20000)>0).astype(int)
def h(a): return hashlib.sha256(np.round(np.asarray(a,float),6).tobytes()).hexdigest()[:8]
def lightgbm():
    import lightgbm as l; return h(l.train({"objective":"binary","num_threads":3,"verbose":-1,"deterministic":True,"force_row_wise":True},l.Dataset(X,y),60).predict(X))
def xgboost():
    import xgboost as l; d=l.DMatrix(X,y); return h(l.train({"objective":"binary:logistic","nthread":3,"verbosity":0},d,60).predict(d))
def catboost():
    import catboost as l; return h(l.CatBoostClassifier(iterations=60,thread_count=3,verbose=0,allow_writing_files=False).fit(X,y).predict_proba(X))
def sklearn():
    from sklearn.ensemble import HistGradientBoostingClassifier as H; return h(H(max_iter=60,random_state=0,early_stopping=False).fit(X,y).predict_proba(X))
def torch():
    import torch as t; t.manual_seed(0); n=t.nn.Sequential(t.nn.Linear(20,64),t.nn.ReLU(),t.nn.Linear(64,1)); o=t.optim.AdamW(n.parameters()); a=t.tensor(X,dtype=t.float32); b=t.tensor(y,dtype=t.float32)[:,None]
    for _ in range(60): o.zero_grad(); t.nn.functional.binary_cross_entropy_with_logits(n(a),b).backward(); o.step()
    with t.no_grad(): return h(np.round(n(a).numpy(),3))
def numba():
    import numba as n
    @n.njit(parallel=True)
    def f(x):
        s=np.zeros(len(x))
        for i in n.prange(len(x)): s[i]=np.exp(x[i]).sum()
        return s
    return h(f(X))+" "+n.threading_layer()
work={"lightgbm":lightgbm,"xgboost":xgboost,"catboost":catboost,"sklearn":sklearn,"torch":torch,"numba":numba}
base={}
for k in order:
    if k in work: t=time.perf_counter(); base[k]=work[k](); print(k,base[k],round(time.perf_counter()-t,2),flush=True)
pairs=[(a,b) for a,b in itertools.combinations(base,2)]
bad=[]
for a,b in pairs:
    got={}
    ts=[threading.Thread(target=lambda k=k:got.__setitem__(k,work[k]())) for k in (a,b)]
    [t.start() for t in ts]; [t.join() for t in ts]
    bad+=[(a,b,k) for k in (a,b) if got.get(k)!=base[k]]
print("pairs at once",len(pairs),"different or failed",bad,flush=True)
from threadpoolctl import threadpool_info
for i in threadpool_info(): print("  ",i["user_api"],i["internal_api"],i["filepath"][-70:],i["num_threads"])
if "torch" in order:
    import torch as t; print("torch",t.__version__,"cuda build",t.version.cuda)
