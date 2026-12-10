#!/usr/bin/env python3
# SiemaszkoLab RTX Diag - KLIENT. Test sprawnosci karty GPU dla klientow serwisu.
# Windows: memtest_vulkan.exe (test integralnosci VRAM + obciazenie). Linux: binarka z toolkitu.
# Uruchamia lokalny serwer, otwiera przegladarke z panelem, generuje raport HTML.
import json, os, re, subprocess, threading, time, signal, sys, html, webbrowser, platform, datetime, atexit
import urllib.request, hashlib, tempfile, ctypes

# ---------- BRANDING (edytuj pod siebie) ----------
BRAND   = "SiemaszkoLab"
CONTACT = "serwis.mdq.pl"          # <- wpisz swój kontakt / stronę / e-mail
TAGLINE = "Serwis i modyfikacje kart graficznych"
# --------------------------------------------------

# ---------- WERSJA + AUTO-AKTUALIZACJA ----------
APP_VERSION = "1.1.15"              # <- PODBIJAJ przy każdym nowym buildzie .exe
# Manifest nowej wersji (hostowany na siemaszko.info): {version,url,sha256,notes}
UPDATE_MANIFEST_URL = os.environ.get(
    "DIAG_UPDATE_URL", "https://siemaszko.info/updates/rtx-test/latest.json")
# ------------------------------------------------

PORT = int(os.environ.get("DIAG_PORT", "7991"))
IS_WIN = platform.system() == "Windows"

# Na Windowsie każdy proces konsolowy (nvidia-smi itd.) błyska czarnym oknem.
# _NOWIN wymusza uruchomienie bez okna — inaczej panel "mruga" przy odpytywaniu karty.
_NOWIN = {}
if IS_WIN:
    _NOWIN["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        _si = subprocess.STARTUPINFO()
        _si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        _si.wShowWindow = 0  # SW_HIDE
        _NOWIN["startupinfo"] = _si
    except Exception:
        pass

BASE = os.path.dirname(os.path.abspath(__file__))
# PyInstaller: dane ladowane z sys._MEIPASS
RES = getattr(sys, "_MEIPASS", BASE)

def find_memtest():
    if IS_WIN:
        for c in [os.path.join(RES, "memtest_vulkan.exe"),
                  os.path.join(BASE, "memtest_vulkan.exe")]:
            if os.path.exists(c): return c
        return "memtest_vulkan.exe"
    # Linux (do testow u mnie)
    for c in ["/mnt/data/gpu-build/gpu-service-toolkit/chroot/opt/siemaszko/tools/memtest_vulkan",
              os.path.join(BASE, "memtest_vulkan")]:
        if os.path.exists(c): return c
    return "memtest_vulkan"

MEMTEST = find_memtest()
SAFE_SECONDS = 240     # health-check ~4 min
FULL_SECONDS = 900     # pelny stres ~15 min (za zgoda)

STATE = {
    "mode": "idle",        # idle | safe | full
    "running": False, "started": 0.0, "duration": 0,
    "bandwidth": 0.0, "iters": 0, "errors": 0, "verdict": "",
    "peak_temp": 0.0, "peak_power": 0.0, "min_headroom": 999.0,
    "last_line": "",
}
PROC = {"p": None}
LOCK = threading.Lock()

def smi():
    q = "name,memory.total,memory.used,temperature.gpu,power.draw,power.limit,utilization.gpu,clocks.sm,clocks.mem,fan.speed,pstate,driver_version,clocks_throttle_reasons.active"
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "-i", "0", f"--query-gpu={q}", "--format=csv,noheader,nounits"],
            text=True, timeout=5, **_NOWIN).strip()
        p = [x.strip() for x in out.split(",")]
        def f(i, d=0.0):
            try: return float(p[i])
            except Exception: return d
        thr = 0
        try: thr = int(p[12], 16)
        except Exception: thr = 0
        # bity poza "GpuIdle"(0x1) i "Applications Clocks Setting"(0x2) = realny throttle
        throttling = bool(thr & ~0x3)
        return {"name": p[0], "mem_total": f(1), "mem_used": f(2), "temp": f(3),
                "power": f(4), "power_limit": f(5), "util": f(6),
                "clk_sm": f(7), "clk_mem": f(8), "fan": f(9),
                "pstate": p[10] if len(p) > 10 else "?",
                "driver": p[11] if len(p) > 11 else "?",
                "throttling": throttling}
    except Exception as e:
        return {"name": "Brak karty NVIDIA?", "err": str(e), "mem_total": 0, "mem_used": 0,
                "temp": 0, "power": 0, "power_limit": 0, "util": 0, "clk_sm": 0, "clk_mem": 0,
                "fan": 0, "pstate": "?", "driver": "?", "throttling": False}

def temp_limits():
    lim = {"target": 83, "maxop": 90, "slowdown": 96, "shutdown": 100}
    try:
        out = subprocess.check_output(["nvidia-smi", "-i", "0", "-q", "-d", "TEMPERATURE"], text=True, timeout=5, **_NOWIN)
        def grab(label, d):
            m = re.search(label + r"\s*:\s*(\d+)\s*C", out); return int(m.group(1)) if m else d
        lim["target"]=grab(r"GPU Target Temperature Specification",83); lim["maxop"]=grab(r"GPU Max Operating Temp",90)
        lim["slowdown"]=grab(r"GPU Slowdown Temp",96); lim["shutdown"]=grab(r"GPU Shutdown Temp",100)
    except Exception: pass
    return lim
LIMITS = temp_limits()

# ---------- WENTYLATORY (info + sterowanie przez NVML) ----------
_NVML = {"lib": None, "h": None, "nfans": 0, "ok": False, "err": ""}

def _nvml_load():
    if _NVML["lib"] is not None:
        return _NVML["ok"]
    names = ["nvml.dll"] if IS_WIN else ["libnvidia-ml.so.1", "libnvidia-ml.so"]
    lib = None
    for n in names:
        try:
            lib = ctypes.CDLL(n); break
        except Exception:
            continue
    if lib is None:
        _NVML.update(lib=False, ok=False, err="NVML niedostępne"); return False
    try:
        if lib.nvmlInit_v2() != 0:
            raise RuntimeError("nvmlInit")
        h = ctypes.c_void_p()
        if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(h)) != 0:
            raise RuntimeError("handle")
        nf = ctypes.c_uint(1)
        try:
            lib.nvmlDeviceGetNumFans(h, ctypes.byref(nf))
        except Exception:
            nf = ctypes.c_uint(1)
        _NVML.update(lib=lib, h=h, nfans=max(1, nf.value), ok=True, err="")
        return True
    except Exception as e:
        _NVML.update(lib=False, ok=False, err=str(e)); return False

def _is_admin():
    """Czy proces ma prawa administratora (Win). Sterowanie went/zegarami tego wymaga."""
    if not IS_WIN:
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False

def fan_info():
    """{speeds:[%...], count, controllable, admin}. Odczyt z nvidia-smi, sterowalność z NVML."""
    speeds = []
    try:
        out = subprocess.check_output(["nvidia-smi", "-i", "0", "-q", "-d", "FAN"], text=True, timeout=5, **_NOWIN)
        for m in re.finditer(r"Fan Speed\s*:\s*(\d+)\s*%", out):
            speeds.append(int(m.group(1)))
    except Exception:
        pass
    controllable = False
    if _nvml_load():
        controllable = hasattr(_NVML["lib"], "nvmlDeviceSetFanSpeed_v2")
        if not speeds:
            try:
                lib = _NVML["lib"]; sp = ctypes.c_uint(0)
                lib.nvmlDeviceGetFanSpeed_v2.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)]
                for i in range(_NVML["nfans"]):
                    if lib.nvmlDeviceGetFanSpeed_v2(_NVML["h"], i, ctypes.byref(sp)) == 0:
                        speeds.append(sp.value)
            except Exception:
                pass
    return {"speeds": speeds, "count": (len(speeds) or _NVML.get("nfans", 0)),
            "controllable": controllable, "admin": _is_admin()}

_FAN_CACHE = {"ts": 0.0, "data": None}
def fan_info_cached():
    if _FAN_CACHE["data"] and (time.time() - _FAN_CACHE["ts"] < 3):
        return _FAN_CACHE["data"]
    d = fan_info(); _FAN_CACHE.update(ts=time.time(), data=d); return d

def fan_set(speed=None, auto=False):
    if not _is_admin():
        return False, "ADMIN"
    if not _nvml_load():
        return False, _NVML.get("err", "NVML niedostępne")
    lib = _NVML["lib"]; h = _NVML["h"]; n = _NVML["nfans"]
    try:
        if auto:
            if not hasattr(lib, "nvmlDeviceSetDefaultFanSpeed_v2"):
                return False, "brak trybu auto"
            lib.nvmlDeviceSetDefaultFanSpeed_v2.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            for i in range(n):
                lib.nvmlDeviceSetDefaultFanSpeed_v2(h, i)
            _FAN_CACHE["ts"] = 0.0
            return True, ""
        if not hasattr(lib, "nvmlDeviceSetFanSpeed_v2"):
            return False, "karta/sterownik bez kontroli wentylatora"
        sp = max(0, min(100, int(speed if speed is not None else 50)))
        lib.nvmlDeviceSetFanSpeed_v2.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
        ok_any = False
        for i in range(n):
            if lib.nvmlDeviceSetFanSpeed_v2(h, i, sp) == 0:
                ok_any = True
        _FAN_CACHE["ts"] = 0.0
        return (True, "") if ok_any else (False, "karta nie pozwala ustawić wentylatora")
    except Exception as e:
        return False, str(e)[:160]

# ---------- ZEGARY / OC (offsety rdzeń + pamięć przez NVML, R510+) ----------
def _clock_syms():
    """Zwróć lib NVML z gotowymi sygnaturami offsetów, albo None gdy brak wsparcia."""
    if not _nvml_load():
        return None
    lib = _NVML["lib"]
    if not hasattr(lib, "nvmlDeviceSetGpcClkVfOffset"):
        return None
    try:
        lib.nvmlDeviceSetGpcClkVfOffset.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.nvmlDeviceGetGpcClkVfOffset.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        if hasattr(lib, "nvmlDeviceSetMemClkVfOffset"):
            lib.nvmlDeviceSetMemClkVfOffset.argtypes = [ctypes.c_void_p, ctypes.c_int]
        if hasattr(lib, "nvmlDeviceGetMemClkVfOffset"):
            lib.nvmlDeviceGetMemClkVfOffset.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    except Exception:
        return None
    return lib

_CLK_APPLIED = {"core": 0, "mem": 0, "touched": False}

def clock_info():
    lib = _clock_syms()
    if lib is None:
        return {"available": False, "admin": _is_admin(), "core": 0, "mem": 0}
    h = _NVML["h"]; core = 0; mem = 0
    try:
        v = ctypes.c_int(0)
        if lib.nvmlDeviceGetGpcClkVfOffset(h, ctypes.byref(v)) == 0: core = v.value
    except Exception: pass
    try:
        if hasattr(lib, "nvmlDeviceGetMemClkVfOffset"):
            v = ctypes.c_int(0)
            if lib.nvmlDeviceGetMemClkVfOffset(h, ctypes.byref(v)) == 0: mem = v.value
    except Exception: pass
    cmn, cmx, mmn, mmx = -500, 1500, -2000, 4000   # bezpieczne domyślne zakresy
    try:
        if hasattr(lib, "nvmlDeviceGetGpcClkMinMaxVfOffset"):
            lib.nvmlDeviceGetGpcClkMinMaxVfOffset.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_int),ctypes.POINTER(ctypes.c_int)]
            a=ctypes.c_int(0); b=ctypes.c_int(0)
            if lib.nvmlDeviceGetGpcClkMinMaxVfOffset(h,ctypes.byref(a),ctypes.byref(b))==0: cmn,cmx=a.value,b.value
        if hasattr(lib, "nvmlDeviceGetMemClkMinMaxVfOffset"):
            lib.nvmlDeviceGetMemClkMinMaxVfOffset.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_int),ctypes.POINTER(ctypes.c_int)]
            a=ctypes.c_int(0); b=ctypes.c_int(0)
            if lib.nvmlDeviceGetMemClkMinMaxVfOffset(h,ctypes.byref(a),ctypes.byref(b))==0: mmn,mmx=a.value,b.value
    except Exception: pass
    return {"available": True, "admin": _is_admin(), "core": core, "mem": mem,
            "core_min": cmn, "core_max": cmx, "mem_min": mmn, "mem_max": mmx}

_CLK_CACHE = {"ts": 0.0, "data": None}
def clock_info_cached():
    if _CLK_CACHE["data"] and (time.time()-_CLK_CACHE["ts"] < 3):
        return _CLK_CACHE["data"]
    d = clock_info(); _CLK_CACHE.update(ts=time.time(), data=d); return d

_NVML_ERRS = {
    1: "UNINITIALIZED", 2: "zły argument", 3: "funkcja nieobsługiwana przez sterownik — zaktualizuj sterownik NVIDIA",
    4: "brak uprawnień — uruchom jako Administrator", 6: "nie znaleziono", 15: "karta zniknęła z magistrali (GPU lost)",
    17: "argument poza zakresem", 18: "offset poza dozwolonym zakresem karty", 999: "błąd wewnętrzny sterownika",
}
def _nvml_err(rc):
    return _NVML_ERRS.get(int(rc), "NVML kod %d" % int(rc))

def clock_set(core=None, mem=None):
    if not _is_admin():
        return False, "ADMIN"
    lib = _clock_syms()
    if lib is None:
        return False, "Sterownik/karta nie wspiera offsetów zegara (wymaga nowszego sterownika NVIDIA)."
    h = _NVML["h"]
    try:
        if core is not None:
            rc = lib.nvmlDeviceSetGpcClkVfOffset(h, int(core))
            if rc != 0:
                return False, "Karta odrzuciła offset rdzenia (%s)." % _nvml_err(rc)
            _CLK_APPLIED["core"] = int(core); _CLK_APPLIED["touched"] = True
        if mem is not None and hasattr(lib, "nvmlDeviceSetMemClkVfOffset"):
            rc = lib.nvmlDeviceSetMemClkVfOffset(h, int(mem))
            if rc != 0:
                return False, "Karta odrzuciła offset pamięci (%s)." % _nvml_err(rc)
            _CLK_APPLIED["mem"] = int(mem); _CLK_APPLIED["touched"] = True
        _CLK_CACHE["ts"] = 0.0
        return True, ""
    except Exception as e:
        return False, str(e)[:160]

def _clock_safety_reset():
    """Przy zamknięciu apki zeruj offsety — żeby zły OC nie został na karcie."""
    if _CLK_APPLIED.get("touched") and (_CLK_APPLIED.get("core") or _CLK_APPLIED.get("mem")):
        try:
            lib = _clock_syms()
            if lib is not None:
                h = _NVML["h"]
                lib.nvmlDeviceSetGpcClkVfOffset(h, 0)
                if hasattr(lib, "nvmlDeviceSetMemClkVfOffset"):
                    lib.nvmlDeviceSetMemClkVfOffset(h, 0)
        except Exception:
            pass
atexit.register(_clock_safety_reset)

def xid_count():
    if IS_WIN: return 0
    try:
        return int(subprocess.check_output("dmesg 2>/dev/null | grep -iE 'NVRM.*Xid|fallen off the bus' | wc -l",
                                            shell=True, text=True, timeout=4).strip() or "0")
    except Exception: return 0
XID_BASE = xid_count()

def parse_memtest(line):
    m = re.search(r"([\d.]+)\s*GB/sec", line)
    if m:
        with LOCK: STATE["bandwidth"] = float(m.group(1))
    if re.search(r"iteration", line):
        with LOCK: STATE["iters"] += 1
    low = line.lower()
    if "error" in low:
        m2 = re.search(r"(\d+)\s*error", low)
        if m2 and int(m2.group(1)) > 0:
            with LOCK: STATE["errors"] += int(m2.group(1))

def reader(proc):
    for raw in iter(proc.stdout.readline, b""):
        line = raw.decode("utf-8", "replace").rstrip()
        if not line: continue
        with LOCK: STATE["last_line"] = line[:200]
        parse_memtest(line)
    try: proc.stdout.close()
    except Exception: pass

def run_test(mode):
    secs = SAFE_SECONDS if mode == "safe" else FULL_SECONDS
    with LOCK:
        if STATE["running"]: return
        STATE.update(mode=mode, running=True, started=time.time(), duration=secs,
                     bandwidth=0.0, iters=0, errors=0, verdict="", last_line="start...",
                     peak_temp=0.0, peak_power=0.0, min_headroom=999.0)
    popen_kw = {}
    if IS_WIN:
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        popen_kw["preexec_fn"] = os.setsid
    try:
        p = subprocess.Popen([MEMTEST], cwd=BASE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **popen_kw)
    except Exception as e:
        with LOCK: STATE.update(running=False, verdict="FAIL", last_line="nie uruchomiono testu: "+str(e))
        return
    PROC["p"] = p
    threading.Thread(target=reader, args=(p,), daemon=True).start()
    def watchdog():
        while True:
            with LOCK: run, st, dur = STATE["running"], STATE["started"], STATE["duration"]
            if not run: break
            if dur > 0 and time.time()-st >= dur: stop_test(); break
            if p.poll() is not None: break
            time.sleep(0.5)
        try: p.wait()
        except Exception: pass
        with LOCK:
            STATE["running"] = False
            if not STATE["verdict"]:
                STATE["verdict"] = "FAIL" if (STATE["errors"] > 0 or xid_count() > XID_BASE) else "OK"
    threading.Thread(target=watchdog, daemon=True).start()

def stop_test():
    p = PROC.get("p")
    if p and p.poll() is None:
        try:
            if IS_WIN: p.terminate()
            else: os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        except Exception: pass
        time.sleep(1.2)
        try:
            if p.poll() is None:
                if IS_WIN: p.kill()
                else: os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except Exception: pass
    with LOCK:
        STATE["running"] = False
        if not STATE["verdict"]:
            STATE["verdict"] = "FAIL" if (STATE["errors"] > 0 or xid_count() > XID_BASE) else "OK"

def build_report():
    g = smi()
    with LOCK: s = dict(STATE)
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    verdict = s["verdict"] or "—"
    vcol = "#2bff88" if verdict == "OK" else ("#ff3b4e" if verdict == "FAIL" else "#6d7f97")
    vtxt = {"OK": "KARTA SPRAWNA", "FAIL": "WYKRYTO BŁĄD"}.get(verdict, "test niezakończony")
    mode = {"safe": "health-check (bezpieczny)", "full": "pełny stres"}.get(s["mode"], s["mode"])
    rows = [
        ("Karta", g.get("name","?")),
        ("VRAM", f'{g.get("mem_total",0)/1024:.0f} GB'),
        ("Sterownik", g.get("driver","?")),
        ("Tryb testu", mode),
        ("Czas testu", f'{int(s["duration"]/60)} min'),
        ("Iteracje", s["iters"]),
        ("Przepustowość", f'{s["bandwidth"]:.0f} GB/s'),
        ("Temp. maks.", f'{s["peak_temp"]:.0f} °C'),
        ("Pobór maks.", f'{s["peak_power"]:.0f} W'),
        ("Min. zapas do throttlingu", f'{s["min_headroom"]:.0f} °C' if s["min_headroom"]<900 else "—"),
        ("Błędy pamięci", s["errors"]),
    ]
    tr = "".join(f'<tr><td>{html.escape(str(k))}</td><td><b>{html.escape(str(v))}</b></td></tr>' for k,v in rows)
    return f"""<!doctype html><html lang="pl"><head><meta charset="utf-8">
<title>Raport RTX Diag - {BRAND}</title><style>
*{{box-sizing:border-box}} body{{font-family:Segoe UI,Arial,sans-serif;background:#0b1018;color:#e7f0ff;max-width:720px;margin:24px auto;padding:0 18px}}
h1{{font-size:22px;letter-spacing:1px}} .b{{color:#2bff88}} .sub{{color:#6d7f97;margin-top:-8px}}
.verd{{border:2px solid {vcol};padding:18px 22px;margin:18px 0;text-align:center}}
.verd .v{{font-size:34px;font-weight:800;color:{vcol};letter-spacing:3px}}
table{{width:100%;border-collapse:collapse;margin-top:10px}} td{{padding:9px 10px;border-bottom:1px solid #1b2636;font-size:14px}}
td:first-child{{color:#9fb0c7}} .ft{{margin-top:22px;color:#6d7f97;font-size:12px;border-top:1px solid #1b2636;padding-top:12px}}
@media print{{body{{background:#fff;color:#000}} td{{border-color:#ccc}}}}
</style></head><body>
<h1>{BRAND}<span class="b"> · RTX Diag</span></h1>
<div class="sub">{TAGLINE} &nbsp;·&nbsp; raport z {now}</div>
<div class="verd"><div class="v">{vtxt}</div></div>
<table>{tr}</table>
<div class="ft">Test: integralność pamięci VRAM + monitoring termiki (memtest_vulkan + nvidia-smi).
Błędy pamięci &gt; 0 = wadliwe kości/niestabilność. Kontakt serwisu: <b>{CONTACT}</b>.</div>
</body></html>"""

# ---------- AUTO-AKTUALIZACJA ----------
UPDATE = {"state": "idle", "current": APP_VERSION, "latest": None,
          "available": False, "notes": "", "error": "", "progress": 0,
          "url": "", "sha256": ""}

def _ver_tuple(v):
    try:
        nums = re.findall(r"\d+", str(v))
        return tuple(int(x) for x in nums[:4]) or (0,)
    except Exception:
        return (0,)

def check_update():
    """Pobiera manifest i ustala, czy jest nowsza wersja. Nic nie pobiera/instaluje."""
    try:
        req = urllib.request.Request(UPDATE_MANIFEST_URL,
                                     headers={"User-Agent": "RTXDiag/" + APP_VERSION})
        with urllib.request.urlopen(req, timeout=10) as r:
            m = json.loads(r.read().decode("utf-8", "replace"))
        latest = str(m.get("version", "")).strip()
        avail = _ver_tuple(latest) > _ver_tuple(APP_VERSION)
        with LOCK:
            UPDATE.update(state="idle", latest=latest, available=avail,
                          notes=str(m.get("notes", ""))[:600], error="",
                          url=str(m.get("url", "")).strip(),
                          sha256=str(m.get("sha256", "")).strip().lower())
    except Exception as e:
        with LOCK:
            UPDATE.update(state="idle", error="Nie udało się sprawdzić: " + str(e)[:160])
    return dict(UPDATE)

def _spawn_swapper(newexe):
    """Windows (.exe): odpala pośrednika, który czeka aż apka padnie, podmienia plik i ją odpala."""
    if not (IS_WIN and getattr(sys, "frozen", False)):
        with LOCK:
            UPDATE.update(state="idle",
                          error="Auto-podmiana działa tylko w wersji .exe (tu uruchomiono skrypt).")
        return False
    target = sys.executable
    img = os.path.basename(target)
    tmp = tempfile.gettempdir()
    bat = os.path.join(tmp, "rtxdiag_update.bat")
    vbs = os.path.join(tmp, "rtxdiag_update.vbs")
    log = os.path.join(tmp, "rtxdiag_update.log")
    # Onefile PyInstaller = DWA procesy (bootloader-rodzic + dziecko). Plik .exe
    # trzyma RODZIC, więc czekanie na konkretny PID zawieszało podmianę w kółko
    # (to był czarny cmd z "find <PID>" — stary błąd).
    # Pewny wzorzec: ubij wszystkie instancje po NAZWIE (zwalnia blokadę pliku na
    # pewno), potem przenieś nowy plik w pętli z limitem prób i odpal na nowo.
    script = (
        "@echo off\r\n"
        "setlocal enableextensions enabledelayedexpansion\r\n"
        "chcp 65001 >nul\r\n"
        f'set "NEW={newexe}"\r\n'
        f'set "DST={target}"\r\n'
        f'set "IMG={img}"\r\n'
        f'set "LOG={log}"\r\n'
        f'set "VBS={vbs}"\r\n'
        'echo [update] start > "%LOG%"\r\n'
        'ping -n 2 127.0.0.1 >nul\r\n'
        # bezpiecznik: zamknij każdą pozostałą kopię, żeby plik .exe się zwolnil
        'taskkill /f /im "%IMG%" >> "%LOG%" 2>&1\r\n'
        "set /a N=0\r\n"
        ":retry\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        'move /Y "%NEW%" "%DST%" >> "%LOG%" 2>&1\r\n'
        "if not errorlevel 1 goto done\r\n"
        "set /a N+=1\r\n"
        'echo [update] plik zajety, proba !N! >> "%LOG%"\r\n'
        "if !N! GEQ 40 goto giveup\r\n"
        "goto retry\r\n"
        ":giveup\r\n"
        'copy /Y "%NEW%" "%DST%" >> "%LOG%" 2>&1\r\n'
        ":done\r\n"
        'echo [update] uruchamiam nowa wersje >> "%LOG%"\r\n'
        'start "" "%DST%"\r\n'
        'del "%NEW%" >nul 2>&1\r\n'
        'del "%VBS%" >nul 2>&1\r\n'
        'del "%~f0" >nul 2>&1\r\n'
    )
    with open(bat, "w", encoding="utf-8") as f:
        f.write(script)
    # VBS odpala bata z oknem w stylu 0 = CAŁKOWICIE niewidoczne (pewniejsze niż
    # samo CREATE_NO_WINDOW, które czasem i tak mignie czarnym cmd).
    vbscript = (
        'Set s = CreateObject("WScript.Shell")\r\n'
        's.Run Chr(34) & "' + bat + '" & Chr(34), 0, False\r\n'
    )
    with open(vbs, "w", encoding="utf-8") as f:
        f.write(vbscript)
    # własna grupa procesów, żeby pośrednik przeżył zamknięcie apki.
    kw = {"close_fds": True,
          "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    if "startupinfo" in _NOWIN:
        kw["startupinfo"] = _NOWIN["startupinfo"]
    subprocess.Popen(["wscript.exe", "//B", "//Nologo", vbs], **kw)
    threading.Timer(1.0, lambda: os._exit(0)).start()   # daj HTTP odpowiedzi dojść, potem wyjdź
    return True

def apply_update():
    """Pobiera nowy .exe do temp, weryfikuje sha256, odpala pośrednika podmiany."""
    with LOCK:
        if UPDATE.get("state") == "downloading":
            return
        url = UPDATE.get("url", ""); want = (UPDATE.get("sha256", "") or "").lower()
        UPDATE.update(state="downloading", progress=0, error="")
    try:
        if not url:
            raise RuntimeError("Brak adresu pliku w manifeście — najpierw sprawdź aktualizacje.")
        newexe = os.path.join(tempfile.gettempdir(), "SiemaszkoLab-RTX-Test.new.exe")
        req = urllib.request.Request(url, headers={"User-Agent": "RTXDiag/" + APP_VERSION})
        hsh = hashlib.sha256(); done = 0
        with urllib.request.urlopen(req, timeout=120) as r:
            total = int(r.headers.get("Content-Length", "0") or "0")
            with open(newexe, "wb") as f:
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    f.write(chunk); hsh.update(chunk); done += len(chunk)
                    if total:
                        with LOCK:
                            UPDATE["progress"] = min(99, int(done * 100 / total))
        if want and hsh.hexdigest().lower() != want:
            try: os.remove(newexe)
            except Exception: pass
            raise RuntimeError("Suma kontrolna się nie zgadza — pobranie uszkodzone, przerwano.")
        with LOCK:
            UPDATE.update(state="ready", progress=100)
        _spawn_swapper(newexe)
    except Exception as e:
        with LOCK:
            UPDATE.update(state="idle", error=str(e)[:200], progress=0)

INDEX = open(os.path.join(RES, "index.html"), encoding="utf-8").read()

class H:
    pass

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def _send(self, code, body, ctype="application/json", extra=None):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b))); self.send_header("Cache-Control","no-store")
        for k,v in (extra or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        HB["last"] = time.time(); HB["served"] = True
        if self.path == "/" or self.path.startswith("/?") or self.path.startswith("/index"):
            return self._send(200, INDEX, "text/html; charset=utf-8")
        if self.path.startswith("/api/metrics"):
            g = smi()
            with LOCK:
                if STATE["running"]:
                    STATE["peak_temp"] = max(STATE["peak_temp"], g.get("temp",0))
                    STATE["peak_power"] = max(STATE["peak_power"], g.get("power",0))
                    hr = LIMITS["slowdown"] - g.get("temp",0)
                    STATE["min_headroom"] = min(STATE["min_headroom"], hr)
                s = dict(STATE)
            elapsed = (time.time()-s["started"]) if s["running"] else 0
            return self._send(200, json.dumps({
                "gpu": g, "mode": s["mode"], "running": s["running"],
                "elapsed": round(elapsed,1), "duration": s["duration"],
                "bandwidth": s["bandwidth"], "iters": s["iters"], "errors": s["errors"],
                "xid": max(0, xid_count()-XID_BASE), "verdict": s["verdict"], "last": s["last_line"],
                "limits": LIMITS, "headroom": round(LIMITS["slowdown"]-g.get("temp",0),1),
                "peak_temp": s["peak_temp"], "peak_power": s["peak_power"],
                "min_headroom": (s["min_headroom"] if s["min_headroom"]<900 else None),
                "brand": BRAND, "contact": CONTACT, "tagline": TAGLINE, "ts": time.time(),
                "fan": fan_info_cached(), "clk": clock_info_cached(),
            }))
        if self.path.startswith("/api/update"):
            with LOCK: u = dict(UPDATE)
            u.pop("url", None); u.pop("sha256", None)
            return self._send(200, json.dumps(u))
        if self.path.startswith("/api/report"):
            rep = build_report().encode("utf-8")
            fn = f'RTX-Diag-{datetime.datetime.now().strftime("%Y%m%d-%H%M")}.html'
            return self._send(200, rep, "text/html; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="{fn}"'})
        return self._send(404, "{}")
    def do_POST(self):
        HB["last"] = time.time(); HB["served"] = True
        if self.path.startswith("/api/start"):
            ln = int(self.headers.get("Content-Length","0") or "0")
            try: d = json.loads(self.rfile.read(ln) or b"{}")
            except Exception: d = {}
            g = smi()
            if g.get("err") or (g.get("mem_total",0) <= 0) or "brak karty" in str(g.get("name","")).lower():
                return self._send(200, json.dumps({"ok": False, "error": "no_card"}))
            mode = "full" if d.get("mode")=="full" else "safe"
            threading.Thread(target=run_test, args=(mode,), daemon=True).start()
            return self._send(200, json.dumps({"ok":True}))
        if self.path.startswith("/api/stop"):
            stop_test(); return self._send(200, json.dumps({"ok":True}))
        if self.path.startswith("/api/update/check"):
            u = check_update(); u = dict(u); u.pop("url", None); u.pop("sha256", None)
            return self._send(200, json.dumps(u))
        if self.path.startswith("/api/update/apply"):
            threading.Thread(target=apply_update, daemon=True).start()
            return self._send(200, json.dumps({"ok": True, "state": "downloading"}))
        if self.path.startswith("/api/fan/set"):
            ln = int(self.headers.get("Content-Length", "0") or "0")
            try: d = json.loads(self.rfile.read(ln) or b"{}")
            except Exception: d = {}
            ok, err = fan_set(speed=d.get("speed"), auto=bool(d.get("auto")))
            return self._send(200, json.dumps({"ok": ok, "error": err}))
        if self.path.startswith("/api/clocks/set"):
            ln = int(self.headers.get("Content-Length", "0") or "0")
            try: d = json.loads(self.rfile.read(ln) or b"{}")
            except Exception: d = {}
            ok, err = clock_set(core=d.get("core"), mem=d.get("mem"))
            return self._send(200, json.dumps({"ok": ok, "error": err}))
        if self.path.startswith("/api/clocks/reset"):
            ok, err = clock_set(core=0, mem=0)
            return self._send(200, json.dumps({"ok": ok, "error": err}))
        return self._send(404, "{}")

PROFILE_MARK = "SiemaszkoLabRTXTest"   # stały znacznik profilu okna — po nim poznajemy NASZE okna

def _close_old_app_windows():
    """Zamyka WSZYSTKIE stare okna panelu (osobne procesy msedge/chrome z naszym profilem),
    żeby nowy start nigdy nie pokazał starego interfejsu z pamięci. Nie rusza zwykłej
    przeglądarki użytkownika — filtruje po naszym katalogu profilu. Windows only."""
    if not IS_WIN:
        return
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' or Name='chrome.exe'\" "
          "| Where-Object { $_.CommandLine -like '*" + PROFILE_MARK + "*' } "
          "| ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } catch {} }")
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    if "startupinfo" in _NOWIN:
        kw["startupinfo"] = _NOWIN["startupinfo"]
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                        "-Command", ps], timeout=8, **kw)
    except Exception:
        pass

def _kill_other_instances():
    """Pojedyncza instancja: przy starcie ubija WSZYSTKIE inne kopie naszego .exe
    (oprócz własnego procesu i rodzica-bootloadera), żeby zombie-serwery się nie
    nawarstwiały i żeby zwolnić port. Windows + frozen only."""
    if not (IS_WIN and getattr(sys, "frozen", False)):
        return
    me = os.getpid()
    try: par = os.getppid()
    except Exception: par = -1
    # Dopasowanie po PREFIKSIE nazwy — łapie wszystkie warianty pliku
    # (SiemaszkoLab-RTX-Test.exe, ...-NAJNOWSZA.exe, ...-1.1.13.exe itd.),
    # nie tylko aktualną nazwę. Wyklucza własny proces i rodzica-bootloadera.
    ps = ("Get-CimInstance Win32_Process -Filter \"Name LIKE 'SiemaszkoLab-RTX-Test%'\" "
          "| Where-Object { $_.ProcessId -ne " + str(me) + " -and $_.ProcessId -ne " + str(par) + " } "
          "| ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } catch {} }")
    kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    if "startupinfo" in _NOWIN:
        kw["startupinfo"] = _NOWIN["startupinfo"]
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                        "-Command", ps], timeout=8, **kw)
    except Exception:
        pass

# --- heartbeat: zamknięcie okna = koniec apki (serwer sam gaśnie, gdy okno nie pinga) ---
HB = {"last": time.time(), "served": False}
_START = time.time()
def _shutdown():
    try: stop_test()
    except Exception: pass
    try: _clock_safety_reset()
    except Exception: pass
    os._exit(0)
def _idle_watchdog():
    while True:
        time.sleep(4)
        try:
            with LOCK: running = STATE.get("running")
        except Exception:
            running = False
        if running:
            continue   # trwa test — nie zamykaj, nawet jeśli okno chwilowo milczy
        now = time.time()
        if HB["served"]:
            if now - HB["last"] > 12:   # okno zamknięte (nie odpytuje od 12 s) → zakończ
                _shutdown()
        elif now - _START > 40:         # okno nigdy się nie otworzyło → nie zostawaj sierotą
            _shutdown()

def _open_app_window(url):
    """Otwiera panel jako OSOBNE OKNO APLIKACJI (tryb --app Edge/Chrome), nie kartę przeglądarki.
    Najpierw ubija stare okna panelu, więc ZAWSZE jest dokładnie jedno, świeże okno.
    Fallback: zwykła przeglądarka."""
    if IS_WIN:
        _close_old_app_windows()   # zamknij poprzednie okno(a), nim otworzymy nowe
        pf   = os.environ.get("ProgramFiles", r"C:\Program Files")
        pfx  = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        lad  = os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local"))
        cands = [
            os.path.join(pf,  r"Microsoft\Edge\Application\msedge.exe"),
            os.path.join(pfx, r"Microsoft\Edge\Application\msedge.exe"),
            os.path.join(pf,  r"Google\Chrome\Application\chrome.exe"),
            os.path.join(pfx, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(lad, r"Microsoft\Edge\Application\msedge.exe"),
            os.path.join(lad, r"Google\Chrome\Application\chrome.exe"),
        ]
        profile = os.path.join(lad, PROFILE_MARK)
        for exe in cands:
            try:
                if os.path.exists(exe):
                    subprocess.Popen([exe, f"--app={url}", "--window-size=1340,920",
                                      f"--user-data-dir={profile}", "--no-first-run",
                                      "--no-default-browser-check",
                                      "--disable-session-crashed-bubble", "--noerrdialogs"],
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    return True
            except Exception:
                continue
    # fallback: domyślna przeglądarka (gdy brak Edge/Chrome)
    try: webbrowser.open(url)
    except Exception: pass
    return False

if __name__ == "__main__":
    _kill_other_instances()   # pojedyncza instancja: ubij stare kopie, zwolnij port
    HB["last"] = time.time()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        # Port 7991 zajęty — najczęściej STARA kopia apki wciąż działa w tle.
        # Zamiast cicho paść (noconsole!) bierzemy wolny port, żeby świeżo
        # uruchomiony .exe ZAWSZE otworzył własne okno ze SWOJĄ wersją.
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    PORT = srv.server_address[1]
    # Unikalny adres przy każdym starcie (wersja + znacznik czasu) — Edge/Chrome
    # w trybie --app wiąże okno z adresem. Ten sam adres = odświeża/pokazuje STARĄ
    # stronę z pamięci. Inny adres = ZAWSZE świeże okno i świeży interfejs.
    url = f"http://127.0.0.1:{PORT}/?v={APP_VERSION}&t={int(time.time())}"
    print(f"{BRAND} RTX Test v{APP_VERSION} -> {url}  (memtest: {MEMTEST})")
    try: threading.Timer(1.0, lambda: _open_app_window(url)).start()
    except Exception: pass
    # sprawdzenie aktualizacji: raz przy starcie + cyklicznie co 30 min,
    # żeby długo otwarta apka sama zauważyła nowszą wersję (nie tylko przy restarcie)
    threading.Timer(2.0, check_update).start()
    def _periodic_check():
        while True:
            time.sleep(1800)
            try: check_update()
            except Exception: pass
    threading.Thread(target=_periodic_check, daemon=True).start()
    # watchdog: gdy okno zamknięte (X) i nie trwa test — serwer sam się kończy,
    # żeby proces nie wisiał w Menedżerze i kopie się nie nawarstwiały
    threading.Thread(target=_idle_watchdog, daemon=True).start()
    srv.serve_forever()
