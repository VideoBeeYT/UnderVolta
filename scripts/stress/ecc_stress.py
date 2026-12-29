#!/usr/bin/env python3
"""Run stress_clock.py on one GPU with a 50 ms ECC watchdog; kill immediately on any ECC delta.
Usage: ecc_stress.py <gpu_index> <pci_bdf> <seconds> [label]
Exit 0 = clean, 2 = ECC abort, 3 = stress failed/timeout, 4 = Xid seen.
"""
import os, sys, time, subprocess, signal, re, threading, queue

gpu = sys.argv[1]; pci = sys.argv[2]; secs = sys.argv[3]; label = sys.argv[4] if len(sys.argv) > 4 else "run"
HERE = os.path.dirname(os.path.abspath(__file__))
FIELDS = "ecc.errors.corrected.volatile.total,ecc.errors.uncorrected.volatile.total,ecc.errors.corrected.aggregate.total,ecc.errors.uncorrected.aggregate.total"
def query():
    r = subprocess.run(["nvidia-smi", "-i", gpu, f"--query-gpu={FIELDS}", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
    vals = [int(x.strip()) for x in r.stdout.strip().splitlines()[0].split(",")]
    return vals

t0 = time.time()
base = query()
print(f"[ecc_stress {label}] gpu={gpu} pci={pci} baseline={base} secs={secs}", flush=True)
log = open(os.path.join(HERE, f"stress_{label}.log"), "w")
# baseline dmesg Xid signatures count (we only read new lines after start)
d0 = subprocess.run(["sudo", "dmesg"], capture_output=True, text=True).stdout
xid_pat = re.compile(r"NVRM: Xid.*(48|63|64|31|32|13|43|45)")
xid0 = len([l for l in d0.splitlines() if xid_pat.search(l)])
proc = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "stress_clock.py"), pci, str(secs)],
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
abort = threading.Event(); stop_mon = threading.Event(); err_info = {}
def monitor():
    # persistent nvidia-smi loop for low-latency polling
    mon = subprocess.Popen(["nvidia-smi", "-i", gpu, f"--query-gpu={FIELDS}", "--format=csv,noheader,nounits", "--loop-ms=50"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        for line in mon.stdout:
            if stop_mon.is_set():
                break
            try:
                vals = [int(x.strip()) for x in line.strip().split(",")]
            except Exception:
                continue
            if any(v > b for v, b in zip(vals, base)):
                err_info["vals"] = vals; err_info["t"] = time.time() - t0
                print(f"[ecc_stress {label}] ECC ALERT at {err_info['t']:.3f}s vals={vals} baseline={base} -> KILLING STRESS", flush=True)
                abort.set()
                try: os.killpg(proc.pid, signal.SIGKILL)
                except Exception: pass
                try: mon.kill()
                except Exception: pass
                break
    except Exception as e:
        err_info["mon_err"] = str(e)
    finally:
        try: mon.kill()
        except Exception: pass
th = threading.Thread(target=monitor, daemon=True); th.start()
# read stress output live and enforce a hard timeout
out_lines = []
def reader():
    for line in proc.stdout:
        out_lines.append(line)
        if "????" in line or "SM ??" in line:
            print(line.rstrip(), flush=True)
rt = threading.Thread(target=reader, daemon=True); rt.start()
deadline = time.time() + float(secs) * 4 + 90
while proc.poll() is None:
    if time.time() > deadline:
        print(f"[ecc_stress {label}] TIMEOUT -> killing stress", flush=True)
        abort.set()
        try: os.killpg(proc.pid, signal.SIGKILL)
        except Exception: pass
        break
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
after = query()
log.write("".join(out_lines)); log.write(f"\nAFTER {after}\n"); log.close()
print("".join(out_lines[-8:]))
print(f"[ecc_stress {label}] after={after} abort={abort.is_set()} elapsed={time.time()-t0:.1f}s", flush=True)
d1 = subprocess.run(["sudo", "dmesg"], capture_output=True, text=True).stdout
newx = [l for l in d1.splitlines() if xid_pat.search(l)][xid0:]
if newx: print("[ecc_stress] NEW XID:", *newx[-5:], sep="\n")
if abort.is_set() or any(a > b for a, b in zip(after, base)):
    print(f"[ecc_stress {label}] RESULT=ECC_ABORT", flush=True); sys.exit(2)
if newx:
    print(f"[ecc_stress {label}] RESULT=XID_ABORT", flush=True); sys.exit(4)
if proc.returncode not in (0, -9):
    print(f"[ecc_stress {label}] stress rc={proc.returncode}", flush=True); sys.exit(3)
print(f"[ecc_stress {label}] RESULT=CLEAN", flush=True); sys.exit(0)
