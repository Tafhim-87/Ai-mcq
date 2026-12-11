# AI OMR Evaluation System — Cross-Platform Launcher Guide (`LAUNCHER_GUIDE.md`)

This guide explains how to set up and double-click `launch_omr.py` to start **MongoDB**, the **FastAPI Backend** (`http://localhost:8000`), and the **Next.js Frontend** (`http://localhost:3000`) simultaneously on **Linux, Windows, and macOS**.

---

## 1. Prerequisites (One-Time Setup on Any PC)

Before launching, ensure the target computer has:
1. **Python 3.10+** installed (`python --version` or `python3 --version`).
2. **Node.js 18+ & npm** installed (`node -v` and `npm -v`).
3. **MongoDB** installed locally **or** **Docker Desktop** running (the launcher automatically falls back to a Docker MongoDB container if a local service is not active).
4. **Project Dependencies Installed:**
   - **Backend:**
     ```bash
     cd backend
     python -m venv .venv
     # Activate (.venv\Scripts\activate on Windows | source .venv/bin/activate on Linux/macOS)
     pip install -r requirements.txt
     ```
   - **Frontend:**
     ```bash
     cd frontend
     npm install
     ```

---

## 2. Universal Launcher Script (`launch_omr.py`)

Place `launch_omr.py` in the root `mcqOMR/` directory alongside `backend/` and `frontend/`.

```python
#!/usr/bin/env python3
import os
import sys
import time
import shutil
import socket
import signal
import platform
import subprocess
import webbrowser
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = ROOT_DIR / "backend"
FRONTEND_DIR = ROOT_DIR / "frontend"
OS_NAME = platform.system()  # "Windows", "Darwin" (macOS), or "Linux"
IS_WINDOWS = OS_NAME == "Windows"


def get_env_with_node() -> dict:
    """Ensures npm/node are found even when launched via double-click without a shell profile."""
    env = os.environ.copy()
    if not IS_WINDOWS:
        home = Path.home()
        extra_paths = [
            "/usr/local/bin",
            "/opt/homebrew/bin",
            str(home / ".local" / "bin"),
        ]
        nvm_versions = home / ".nvm" / "versions" / "node"
        if nvm_versions.is_dir():
            versions = sorted(nvm_versions.iterdir(), reverse=True)
            if versions:
                extra_paths.insert(0, str(versions[0] / "bin"))

        env["PATH"] = ":".join(extra_paths) + ":" + env.get("PATH", "")
    return env


def is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def start_database():
    if is_port_open(27017):
        print("[OK] MongoDB is already running.")
        return

    print("[*] Starting MongoDB...")
    if OS_NAME == "Windows":
        subprocess.run(["net", "start", "MongoDB"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif OS_NAME == "Darwin":
        subprocess.run(["brew", "services", "start", "mongodb-community"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(["systemctl", "start", "mongod"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if not is_port_open(27017) and shutil.which("docker"):
        print("[*] Starting MongoDB via Docker...")
        res = subprocess.run(["docker", "start", "omr_mongodb"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if res.returncode != 0:
            subprocess.run(
                ["docker", "run", "-d", "--name", "omr_mongodb", "-p", "27017:27017", "mongo:7"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


def find_backend_python() -> str:
    candidates = [
        BACKEND_DIR / ".venv" / "Scripts" / "python.exe",  # Windows
        BACKEND_DIR / ".venv" / "bin" / "python",          # Linux / macOS
        BACKEND_DIR / "venv" / "Scripts" / "python.exe",
        BACKEND_DIR / "venv" / "bin" / "python",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return sys.executable


def main():
    print("==========================================")
    print(f"   AI OMR System ({OS_NAME})")
    print("==========================================")

    env = get_env_with_node()
    start_database()

    procs = []

    def cleanup(*_args):
        print("\n[*] Shutting down Backend and Frontend...")
        for p in procs:
            try:
                if IS_WINDOWS:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(p.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                else:
                    p.terminate()
            except Exception:
                pass
        sys.exit(0)

    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    try:
        py_exec = find_backend_python()
        print("[*] Starting Backend on http://localhost:8000 ...")
        backend_proc = subprocess.Popen(
            [py_exec, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"],
            cwd=str(BACKEND_DIR),
            env=env,
        )
        procs.append(backend_proc)

        npm_exec = shutil.which("npm.cmd" if IS_WINDOWS else "npm", path=env.get("PATH"))
        if not npm_exec:
            print("[ERROR] Node.js / npm is not installed or not found on this PC.")
            input("Press Enter to exit...")
            return

        print("[*] Starting Frontend on http://localhost:3000 ...")
        frontend_proc = subprocess.Popen(
            [npm_exec, "run", "dev"],
            cwd=str(FRONTEND_DIR),
            env=env,
        )
        procs.append(frontend_proc)

        print("[*] Waiting for Frontend to respond...")
        for _ in range(30):
            if is_port_open(3000):
                print("[OK] Ready! Opening http://localhost:3000 ...")
                webbrowser.open("http://localhost:3000")
                break
            time.sleep(1)

        print("\n==========================================")
        print("  App is LIVE! Keep this window open.")
        print("  Close this window or press Ctrl+C to stop.")
        print("==========================================\n")

        while True:
            time.sleep(1)
            if backend_proc.poll() is not None or frontend_proc.poll() is not None:
                print("[!] A server process exited unexpectedly.")
                break

    except Exception as err:
        print(f"[ERROR] {err}")
        input("Press Enter to exit...")
    finally:
        cleanup()


if __name__ == "__main__":
    main()
```

---

## 3. Desktop Shortcut Setup by Operating System

### A. Linux (Ubuntu / GNOME / KDE / XFCE)

1. **Make `launch_omr.py` executable:**
   ```bash
   chmod +x /path/to/mcqOMR/launch_omr.py
   ```
2. **Create a Desktop launcher (`~/Desktop/OMR-System.desktop`):**
   *(Replace `/path/to/mcqOMR` with your actual folder path, e.g., `/home/tafhim/Desktop/extention/mcqOMR`)*
   ```bash
   cat << 'EOF' > ~/Desktop/OMR-System.desktop
   [Desktop Entry]
   Version=1.0
   Type=Application
   Name=AI OMR System
   Comment=Launch OMR Backend, Frontend, and Database
   Exec=python3 /path/to/mcqOMR/launch_omr.py
   Icon=/path/to/mcqOMR/icon.png
   Terminal=true
   Categories=Development;Education;
   EOF

   chmod +x ~/Desktop/OMR-System.desktop
   ```
3. **Enable Launching:**
   - Right-click **OMR-System.desktop** on your Desktop and select **Allow Launching**.
   - Double-click **AI OMR System** to start the app.

---

### B. Windows (Windows 10 / 11)

1. **Direct Double-Click:**
   - Windows automatically associates `.py` files with the Python Launcher (`py.exe`). Double-clicking `launch_omr.py` opens a Command Prompt window and starts all services.
2. **Create a Desktop Shortcut with Custom Icon:**
   - Right-click `launch_omr.py` → **Show more options** → **Send to** → **Desktop (create shortcut)**.
   - *(Optional Custom Icon)* Right-click the new Desktop shortcut → **Properties** → **Change Icon...** → browse to an `.ico` file → click **OK**.

---

### C. macOS (Apple Silicon & Intel)

1. **Allow Double-Click Execution:**
   - Open Finder and locate `launch_omr.py`.
   - Right-click (or `Control + Click`) `launch_omr.py` → **Open With** → **Other...**
   - Enable **All Applications**, navigate to `/System/Library/CoreServices/Applications/` (or `/Applications/Python 3.x/`), and select **Python Launcher.app**.
   - Check **Always Open With** and click **Open**.
2. **Create a Desktop Alias & Custom Icon:**
   - Right-click `launch_omr.py` → **Make Alias**, then drag the alias onto your Desktop.
   - *(Optional Custom Icon)* Copy any PNG image (`Cmd + C`), right-click the Desktop alias → **Get Info** (`Cmd + I`), click the small icon at the top-left of the Info window, and paste (`Cmd + V`).

---

## 4. Stopping the Application

On all three operating systems, simply **close the terminal/console window** (or press `Ctrl + C` inside it). The launcher automatically terminates both the FastAPI backend and Next.js frontend processes.