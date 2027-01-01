"""One pair of libraries in a new process: each alone, in turn, then at once. Ends itself after 60 s and says where."""
import faulthandler,sys,threading,time
faulthandler.dump_traceback_later(60,exit=True)
sys.argv=[sys.argv[0],*sys.argv[1:]]
src=open(__file__.replace("mac.py","together.py")).read()
head,rest=src.split("base={}\n")
exec(head)
for k in order: t=time.perf_counter(); print(" in turn",k,work[k](),round(time.perf_counter()-t,2),flush=True)
for k in order: work[k]()
print(" in turn twice: fine",flush=True)
ts=[threading.Thread(target=work[k]) for k in order]; [t.start() for t in ts]; [t.join() for t in ts]
print(" at once: fine",flush=True)
from threadpoolctl import threadpool_info
for i in threadpool_info(): print("   ",i["internal_api"],i["filepath"][-60:],i["num_threads"])
