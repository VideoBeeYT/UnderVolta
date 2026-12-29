#!/usr/bin/env python3
"""Generic 50 ms ECC-guarded command runner.
Usage: ecc_guard.py <gpu_index> <label> -- <command...>
Kills the process group immediately on any ECC counter increase; reports new Xid after.
"""
import os, sys, time, subprocess, signal, re, threading

gpu = sys.argv[1]; label = sys.argv[2]
assert sys.argv[3] == "--"
cmd = sys.argv[4:]
HERE = os.path.dirname(os.path.abspath(__file__))
FIELDS = "ecc.errors.corrected.volatile.total,ecc.errors.uncorrected.volatile.total,ecc.errors.corrected.aggregate.total,ecc.errors.uncorrected.aggregate.total"
def query():
    r = subprocess.run(["nvidia-smi", "-i", gpu, f"--query-gpu={FIELDS}", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
    return [int(x.strip()) for x in r.stdout.strip().splitlines()[0].split(",")]
base = query(); t0=time.time()
print(f"[ecc_guard {label}] gpu={gpu} baseline={base} cmd={' '.join(cmd)}", flush=True)
d0 = subprocess.run(["sudo","dmesg"], capture_output=True, text=True).stdout
xid_pat = re.compile(r"NVRM: Xid.*(48|63|64|31|32|13|43|45|79|94|95)")
xid0 = len([l for l in d0.splitlines() if xid_pat.search(l)])
proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
abort = threading.Event(); stop_mon = threading.Event()
def monitor():
    mon = subprocess.Popen(["nvidia-smi","-i",gpu,f"--query-gpu={FIELDS}","--format=csv,noheader,nounits","--loop-ms=50"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    for line in mon.stdout:
        if stop_mon.is_set(): break
        try: vals=[int(x.strip()) for x in line.strip().split(",")]
        except Exception: continue
        if any(v>b for v,b in zip(vals,base)):
            print(f"[ecc_guard {label}] ECC ALERT vals={vals} base={base} t={time.time()-t0:.3f}s -> KILL", flush=True)
            abort.set()
            try: os.killpg(proc.pid, signal.SIGKILL)
            except Exception: pass
            try: mon.kill()
            except Exception: pass
            break
    try: mon.kill()
    except Exception: pass
th=threading.Thread(target=monitor,daemon=True); th.start()
out=[]
def reader():
    for line in proc.stdout:
        out.append(line); print(line.rstrip(), flush=True)
rt=threading.Thread(target=reader,daemon=True); rt.start()
while proc.poll() is None:
    if abort.is_set():
        try: os.killpg(proc.pid, signal.SIGKILL)
        except Exception: pass
        break
    time.sleep(0.02)
try: proc.wait(timeout=5)
except Exception:
    try: os.killpg(proc.pid, signal.SIGKILL)
    except Exception: pass
stop_mon.set(); th.join(timeout=1); rt.join(timeout=1)
after=query()
print(f"[ecc_guard {label}] after={after} abort={abort.is_set()} elapsed={time.time()-t0:.1f}s", flush=True)
d1=subprocess.run(["sudo","dmesg"],capture_output=True,text=True).stdout
newx=[l for l in d1.splitlines() if xid_pat.search(l)][xid0:]
if newx: print("[ecc_guard] NEW XID:", *newx[-5:], sep="\n")
if abort.is_set() or any(a>b for a,b in zip(after,base)):
    print(f"[ecc_guard {label}] RESULT=ECC_ABORT", flush=True); sys.exit(2)
if newx:
    print(f"[ecc_guard {label}] RESULT=XID_ABORT", flush=True); sys.exit(4)
sys.exit(0 if proc.returncode==0 else 3)
