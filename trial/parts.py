import importlib,importlib.metadata as m,sys,platform
print(platform.platform(),platform.processor(),sys.version)
for p in ("numpy","polars","duckdb","scikit-learn","lightgbm","xgboost","catboost","numba","llvmlite","pyod","torch","mcp","pandas"): print(p,m.version(p))
for p in ("keyring","oracledb","onnxscript","mcp","pyod.models.ecod","pyod.models.hbos","pyod.models.gmm","pyod.models.mcd","pyreadstat","fastexcel","statsmodels.api"): importlib.import_module(p)
import duckdb,pathlib
at=next(p for p in map(pathlib.Path,sys.path) if (p/".duckdb_extensions").exists())/".duckdb_extensions"
c=duckdb.connect(config={"extension_directory":str(at)})
for e in ("postgres_scanner","delta"):
    try: c.execute(f"LOAD {e}"); print("duckdb extension",e,"loads")
    except Exception as x: print("FAILED",e,str(x)[:300])
