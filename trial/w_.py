# functions that run in a worker process (on PYTHONPATH)
import numpy as np
from lowcodeml import portable as c, portable_forecast as pf
KEEP={}
def start(key,val): KEEP[key]=val
def series(a): return pf._learn_series(KEEP["p"][0],KEEP["p"][1],KEEP["p"][2],a)
def round_(number):
    df,spec,looked,few,groups=KEEP["r"]; seed,n=spec["seed"],df.height; sample=df[looked]
    rng=np.random.default_rng([seed,number]); half=np.zeros(n,bool); half[rng.choice(n,min(n//2,c.FIT_ROWS),replace=False)]=True
    other=c.fit_patterns(df,{**spec,"threads":1,"seed":seed+number+1,"share":None},half); again,_=c.predict_pipeline(other,sample); return again
def tryk(k):
    df,spec,x=KEEP["k"]; f=c.fit_patterns(df,{**spec,"params":{"groups":k}}); return f
def stack_inner(a):
    fold,j=a; df,subs,spec,y=KEEP["s"]; rows=c.learned_weights(df,spec,None); learn,check=list(c.inner_folds(df,spec,None,5))[fold]
    here,there=(np.isin(np.arange(df.height),np.arange(df.height)[r]) for r in (learn,check)); made,seen={},{}
    return c._answer(c._fit_part(df,subs[j],here,None,made,False),subs[j],df,there,seen)[0]
def stack_member(j):
    df,subs,spec,y=KEEP["s"]; return c._fit_part(df,subs[j],None,None,{},None)
_ORIG=pf.fit_forecaster
def fitf(a): return _ORIG(*a)
def trys(a): sample,spec,k=a; return c.fit_patterns(sample,{**spec,"threads":1,"params":{"groups":k}})
