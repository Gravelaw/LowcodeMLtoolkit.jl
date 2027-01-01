"""suite.py SIZE STEP [TAG] -> one JSON line (wall, core-seconds, cores, peak memory of the whole process tree)."""
import sys, os, json, time, hashlib, shutil, threading
size, step = sys.argv[1:3]; tag = sys.argv[3] if len(sys.argv)>3 else "a"
import numpy as np, polars as pl, psutil
D=os.environ["W"]+"/d"; os.makedirs(D,exist_ok=True)
rows={"small":1500,"medium":50000,"ten":10000,"large":3000000}[size]
def base(rng):
    nums,cats=20,4; x=rng.normal(size=(nums,rows)); lab=[rng.integers(0,6+6*i,rows) for i in range(cats)]
    sig=x[0]-.6*x[1]+.5*x[2]*x[3]+np.sin(x[4]*2)+.3*(lab[0]%3); d={"id":np.arange(rows)}
    for i in range(nums):
        s=pl.Series(np.round(x[i],4))
        if i%5==0: s=pl.DataFrame({"a":s,"m":rng.random(rows)<.05}).select(pl.when("m").then(None).otherwise("a").alias("a"))["a"]
        d[f"x{i}"]=s
    for i in range(cats): d[f"c{i}"]=pl.Series(lab[i]).cast(pl.String)+"_label"
    return d,sig
def make(kind):
    rng=np.random.default_rng(1)
    if kind=="fc":
        n=rows//500 if size=="small" else rows//1000; per=rows//n; t=np.arange(per)
        y=np.concatenate([50+10*np.sin(2*np.pi*t/7+k)+.01*t+np.cumsum(rng.normal(0,.3,per))+rng.normal(0,2,per) for k in range(n)])
        day=pl.date_range(pl.date(2020,1,1),pl.date(2020,1,1)+pl.duration(days=per-1),eager=True)
        return pl.DataFrame({"day":pl.concat([day]*n),"shop":np.repeat([f"s{k}" for k in range(n)],per),"sales":np.round(y,3)})
    d,sig=base(rng)
    if kind=="sv":
        T=np.ceil(rng.exponential(300*np.exp(-.5*sig))).clip(1); C=np.ceil(rng.uniform(50,900,rows)); d["days"]=np.minimum(T,C).astype(int); d["died"]=(T<=C).astype(np.int8)
    else: d["y"]=(sig+rng.logistic(size=rows)>0).astype(np.int8)
    return pl.DataFrame(d)
name,_,arg=step.partition(":"); kind={"fc":"fc","sv":"sv"}.get(name[:2],"cl")
csv=f"{D}/{kind}-{size}.csv"; proj=f"{D}/p-{kind}-{size}-{tag}"; new=f"{D}/new-{size}.csv"
if not os.path.exists(csv):
    f=make(kind); f.write_csv(csv)
    if kind=="cl": f.drop("y").write_csv(new)
me=psutil.Process(); os.makedirs(D,exist_ok=True)
t0=time.perf_counter(); import lowcodeml as lc; t_import=time.perf_counter()-t0
def cpu():
    a=me.cpu_times(); return a.user+a.system
peak=[0,0]
def watch():
    while True:
        try:
            kids=me.children(recursive=True); m=me.memory_info().rss
            for k in kids:
                try: m+=k.memory_info().rss
                except psutil.Error: pass
            peak[0]=max(peak[0],m); peak[1]=max(peak[1],len(kids))
        except psutil.Error: pass
        time.sleep(.1)
stepname=name[3:] if kind!="cl" else name
if stepname=="import" and os.path.exists(proj): shutil.rmtree(proj)
p=lc.create(proj,task={"cl":"classification","fc":"forecasting","sv":"survival"}[kind]) if stepname=="import" else lc.Project(proj)
def hook(): pass
if os.environ.get("PATCH"): exec(open(os.environ["PATCH"]).read())
threading.Thread(target=watch,daemon=True).start()
prof=None
if os.environ.get("CPROF"): import cProfile; prof=cProfile.Profile(); prof.enable()
c,t=cpu(),time.perf_counter(); val=run=None; extra={}
last=lambda m:[r for r in p.runs() if r["model"]==m][0]
if stepname=="import": p.add(csv,"t")
elif stepname=="profile": val=p.profile("t")["columns"]
elif stepname=="overview": val=str(p.overview("t"))[:3000]
elif stepname=="roles": p.roles("t",**({"y":"target","id":"id"} if kind=="cl" else {"days":"target","died":"event","id":"id"} if kind=="sv" else {"sales":"target","day":"time","shop":"group"}))
elif stepname=="split": val=(p.split("t",horizon=14) if kind=="fc" else p.split("t"))["checksum"]
elif stepname=="clean":
    p.steps("t",[{"op":"derive","name":"z","formula":"x1 * 2 + x2"},{"op":"filter","formula":"x1 > -3"}]); val=p.frame("t").height; 
elif stepname=="unclean": p.steps("t",[])
elif stepname=="train": run=p.train(arg)
elif stepname=="tune": run=p.tune(arg or "lightgbm",trials=12 if size=="small" else 4)
elif stepname=="score":
    out=f"{D}/out-{size}-{tag}-{arg}.csv"; p.predict(last(arg),new,out,output="both"); val=hashlib.sha256(open(out,"rb").read()).hexdigest()
elif stepname=="importance": val=p.importance(last(arg))
elif stepname=="shap": v=p.shap_values(last(arg),**({"rows":150} if arg in("svm","neural_network","stack") else {})); val=str(v.head(5)); extra["shape"]=v.shape
elif stepname=="unusual": run=p.find_unusual("t",method=arg,threads=int(os.environ["NT"]) if os.environ.get("NT") else None); val=run["summary"]; 
elif stepname=="groups": val=p.find_groups("t",threads=int(os.environ["NT"]) if os.environ.get("NT") else None)["summary"]
elif stepname=="curves": val=str(p.survival_curves("t","days","died",group="c0"))[:2000]
elif stepname=="factors": val=str(p.survival_factors("t","days","died",[f"x{i}" for i in range(1,5)]+["c0"]))[:2000]
elif stepname=="one":
    from lowcodeml.scoring import Scorer
    s=Scorer(f"{proj}/runs/{last(arg)['id']}"); row={k:"0.5" if k[0]=="x" else "7" if k=="id" else "1_label" for k in s.spec["inputs"]}; s.records([row]); t=time.perf_counter(); c=cpu()
    for _ in range(50): val=str(s.records([row])[0])
else: raise SystemExit("unknown step "+step)
w,c=time.perf_counter()-t,cpu()-c
if prof: prof.disable(); prof.dump_stats(os.environ["CPROF"])
time.sleep(.11)
if run and stepname in("train","tune"): val=[run["summary"],run.get("folds"),run.get("trials") and [x.get("mean") for x in run["trials"]],run.get("explanation")]
print(json.dumps({"size":size,"step":step,"s":round(w,2),"cpu":round(c,2),"cores":round(c/w,2),"gb":round(peak[0]/2**30,2),"kids":peak[1],"imp":round(t_import,2),"hash":hashlib.sha256(json.dumps(val,default=str,sort_keys=True).encode()).hexdigest()[:10],**extra}),flush=True)
