"""Read local capacity and process counters on demand. Never collect command lines."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from locations import HOME, child_options


def call(args):
    return subprocess.run(args, check=True, encoding="utf8", errors="replace", stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=8, **child_options()).stdout


def linux():
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        name, _, value = line.partition(":")
        info[name] = int(value.split()[0]) * 1024
    def sample():
        cpu = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
        stats = {}
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                text = (proc/"stat").read_text(errors="replace")
                key, _, row = text.rpartition(")")
                name = key.partition("(")[2]
                values = row.split()
                resident = int(values[21]) * os.sysconf("SC_PAGE_SIZE")
                if resident <= 0 and int(proc.name) == os.getpid():
                    # Some environments omit RSS in stat but expose it in status.
                    details = (proc / "status").read_text(errors="replace")
                    rss = re.search(r"^VmRSS:\s+(\d+)\s+kB", details, re.MULTILINE)
                    if rss:
                        resident = int(rss[1]) * 1024
                stats[int(proc.name)] = (name, int(values[1]), resident,
                                         int(values[11]) + int(values[12]), values[19])
            except (PermissionError, OSError, IndexError, ValueError):
                continue
        return sum(cpu), cpu[3]+cpu[4], stats
    t, idle, first = sample()
    time.sleep(0.35)
    t2, idle2, second = sample()
    delta = max(1, t2-t)
    processes = []
    for pid, (name, parent, rss, ticks, start) in second.items():
        calc = first.get(pid)
        usage = 100*max(0,ticks-calc[3])/delta if calc and start == calc[4] else 0
        processes.append((pid, parent, name, rss, usage))
    return info["MemTotal"], info["MemAvailable"], max(0,100-100*(idle2-idle)/delta), processes


def darwin():
    total = int(call(["/usr/sbin/sysctl","-n","hw.memsize"]).strip())
    vm = call(["/usr/bin/vm_stat"])
    page = int(re.search(r"page size of (\d+)",vm)[1])
    free = sum(map(int,re.findall(r"Pages (?:free|inactive|speculative):\s+(\d+)",vm))) * page
    processes = []
    for line in call(["/bin/ps","-A","-o","pid=,ppid=,rss=,pcpu=,comm="]).splitlines():
        row = line.split(None,4)
        if len(row) == 5:
            processes.append((int(row[0]),int(row[1]),Path(row[4]).name,int(row[2])*1024,
                              float(row[3].replace(",","."))/(os.cpu_count() or 1)))
    return total,free,min(100,sum(p[4] for p in processes)),processes


def windows():
    """Use built-in read-only Windows counters without running a shell or requiring admin."""
    import ctypes as c
    from ctypes import wintypes as w
    kernel = c.WinDLL("kernel32", use_last_error=True)
    psapi = c.WinDLL("psapi", use_last_error=True)
    ptr, size, dword, ticks = c.POINTER, c.c_size_t, w.DWORD, c.c_ulonglong

    class Memory(c.Structure):
        _fields_ = [("length", dword), ("load", dword)] + [
            (key, ticks) for key in ("total", "available", "page", "avail_page", "virtual", "avail_virt", "extended")]

    class Process(c.Structure):
        _fields_ = [("size", dword), ("usage", dword), ("pid", dword), ("heap", size),
                    ("module", dword), ("threads", dword), ("parent", dword), ("priority", w.LONG),
                    ("flags", dword), ("name", w.WCHAR * 260)]

    class WorkingSet(c.Structure):
        _fields_ = [("size", dword), ("faults", dword)] + [
            (key, size) for key in ("peak", "current", "pool_peak", "pool", "np_peak", "np", "swap", "swap_peak")]

    def api(fn, result, *args):
        fn.argtypes, fn.restype = args, result
        return fn

    memory = api(kernel.GlobalMemoryStatusEx, w.BOOL, ptr(Memory))
    snapshot = api(kernel.CreateToolhelp32Snapshot, w.HANDLE, dword, dword)
    first = api(kernel.Process32FirstW, w.BOOL, w.HANDLE, ptr(Process))
    more = api(kernel.Process32NextW, w.BOOL, w.HANDLE, ptr(Process))
    opened = api(kernel.OpenProcess, w.HANDLE, dword, w.BOOL, dword)
    close = api(kernel.CloseHandle, w.BOOL, w.HANDLE)
    usage = api(psapi.GetProcessMemoryInfo, w.BOOL, w.HANDLE, ptr(WorkingSet), dword)
    system_cpu = api(kernel.GetSystemTimes, w.BOOL, *([ptr(ticks)] * 3))
    process_cpu = api(kernel.GetProcessTimes, w.BOOL, w.HANDLE, *([ptr(ticks)] * 4))
    mem = Memory(c.sizeof(Memory))
    if not memory(mem):
        raise c.WinError(c.get_last_error())

    def counters():
        idle, system, user = ticks(), ticks(), ticks()
        if not system_cpu(idle, system, user):
            raise c.WinError(c.get_last_error())
        listing = snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if listing in (None, c.c_void_p(-1).value):
            raise c.WinError(c.get_last_error())
        stats = {}
        try:
            proc = Process(c.sizeof(Process))
            ok = first(listing, proc)
            while ok:
                # Limited query access only. Omit unavailable processes.
                handle = opened(0x1000, False, proc.pid) if proc.pid else None
                if handle:
                    try:
                        started, exited, cpu, app = ticks(), ticks(), ticks(), ticks()
                        ws = WorkingSet(c.sizeof(WorkingSet))
                        if process_cpu(handle, started, exited, cpu, app) and usage(handle, ws, ws.size):
                            stats[proc.pid] = (proc.parent, proc.name, ws.current, cpu.value + app.value, started.value)
                    finally:
                        close(handle)
                ok = more(listing, proc)
        finally:
            close(listing)
        return system.value + user.value, idle.value, stats

    before, idle, old = counters()
    time.sleep(0.35)
    after, idle2, new = counters()
    delta = max(1, after - before)
    rows = []
    for pid, (ppid, name, ram, cpu, created) in new.items():
        prior = old.get(pid)
        load = max(0, cpu - prior[3]) / delta if prior and prior[4] == created else 0
        rows.append((pid, ppid, name, ram, min(100, 100 * load)))
    return mem.total, mem.available, min(100, max(0, 100 - 100 * (idle2 - idle) / delta)), rows


def sample():
    total, free, cpu, rows = (windows() if sys.platform=="win32" else darwin() if sys.platform=="darwin" else linux())
    if not total or not rows:
        raise ValueError("Resource counters unavailable.")
    family = {os.getpid()}
    while True:
        size = len(family)
        family.update(pid for pid, parent, *_ in rows if parent in family)
        if len(family) == size:
            break
    disk = shutil.disk_usage(HOME)
    return dict(total=total,used=total-free,cpu=cpu,space=disk.free,disk=disk.total,
                app=sum(r[3] for r in rows if r[0] in family),appCPU=sum(r[4] for r in rows if r[0] in family),
                family=family,rows=rows,at=time.time())


def bytes_text(n):
    return f"{n/(1<<30):.1f} GiB" if n >= 1<<30 else f"{n/(1<<20):.0f} MiB"
