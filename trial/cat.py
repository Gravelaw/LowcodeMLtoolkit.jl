import os,sys,json
import lowcodeml as lc
from lowcodeml import training
p=lc.Project(os.environ["W"]+"/d/p-cl-medium-a")
import time
for n in (1,3,8):
    t=time.perf_counter(); r=training.train(p.store,"catboost",params={"n_estimators":60},threads=n); print("catboost threads",n,json.loads(json.dumps(r,default=str))["summary"]["log_loss"]["mean"],round(time.perf_counter()-t,1),flush=True)
