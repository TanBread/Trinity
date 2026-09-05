import subprocess
import os
import ctypes

def detect_hardware():
    hardware = {
        "gpu_name": "Unknown",
        "vram_gb": 0,
        "ram_gb": 0,
        "cuda_available": False,
        "driver_version": "Unknown",
    }
    
    # Detect VRAM
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            parts = result.stdout.strip().split(", ")
            hardware["gpu_name"] = parts[0]
            hardware["vram_gb"] = round(float(parts[1]) / 1024)
            hardware["driver_version"] = parts[2]
            hardware["cuda_available"] = True
    except (FileNotFoundError, subprocess.TimeoutExpired, IndexError):
        pass
    
    # Detect RAM
    try:
        # Windows
        kernel32 = ctypes.windll.kernel32
        c_ulonglong = ctypes.c_ulonglong
        
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", c_ulonglong),
                ("ullAvailPhys", c_ulonglong),
                ("ullTotalPageFile", c_ulonglong),
                ("ullAvailPageFile", c_ulonglong),
                ("ullTotalVirtual", c_ulonglong),
                ("ullAvailVirtual", c_ulonglong),
                ("ullAvailExtendedVirtual", c_ulonglong),
            ]
        
        memory_status = MEMORYSTATUSEX()
        memory_status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        kernel32.GlobalMemoryStatusEx(ctypes.byref(memory_status))
        hardware["ram_gb"] = round(memory_status.ullTotalPhys / (1024**3))
    except:
        # Fallback for non-Windows or if ctypes fails
        try:
            result = subprocess.run(
                ["wmic", "memorychip", "get", "capacity"],
                capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0:
                total = 0
                for line in result.stdout.strip().split("\n")[1:]:
                    line = line.strip()
                    if line.isdigit():
                        total += int(line)
                hardware["ram_gb"] = int(total / (1024**3))
        except:
            pass
    
    return hardware
