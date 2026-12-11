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
OS_NAME = platform.system()
IS_WINDOWS = OS_NAME == "Windows"

SKIP_DIRS = {"node_modules", ".next", ".git", "out"}


def get_env_with_node() -> dict:
    env = os.environ.copy()
    if not IS_WINDOWS:
        home = Path.home()
        extra_paths = ["/usr/local/bin", "/opt/homebrew/bin", str(home / ".local" / "bin")]
        nvm_versions = home / ".nvm" / "versions" / "node"
        if nvm_versions.is_dir():
            versions = sorted(nvm_versions.iterdir(), reverse=True)
            if versions:
                extra_paths.insert(0, str(versions[0] / "bin"))
        env["PATH"] = ":".join(extra_paths) + ":" + env.get("PATH", "")
    return env


def is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_for_port(port: int, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if is_port_open(port):
            return True
        time.sleep(0.2)
    return False


def start_database():
    if is_port_open(27017):
        print("[OK] MongoDB is already running.")
        return

    print("[*] Starting MongoDB...")
    quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if OS_NAME == "Windows":
        subprocess.run(["net", "start", "MongoDB"], **quiet)
    elif OS_NAME == "Darwin":
        subprocess.run(["brew", "services", "start", "mongodb-community"], **quiet)
    else:
        subprocess.run(["systemctl", "start", "mongod"], **quiet)

    if not wait_for_port(27017, 3) and shutil.which("docker"):
        print("[*] Starting MongoDB via Docker...")
        res = subprocess.run(["docker", "start", "omr_mongodb"], **quiet)
        if res.returncode != 0:
            subprocess.run(
                ["docker", "run", "-d", "--name", "omr_mongodb", "-p", "27017:27017", "mongo:7"],
                **quiet,
            )
        wait_for_port(27017, 15)


def find_backend_python() -> str:
    candidates = [
        BACKEND_DIR / ".venv" / "Scripts" / "python.exe",
        BACKEND_DIR / ".venv" / "bin" / "python",
        BACKEND_DIR / "venv" / "Scripts" / "python.exe",
        BACKEND_DIR / "venv" / "bin" / "python",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return sys.executable


def frontend_needs_build() -> bool:
    """Rebuild only if there is no build yet, or source files changed since the last build."""
    build_id = FRONTEND_DIR / ".next" / "BUILD_ID"
    if not build_id.is_file():
        return True
    built_at = build_id.stat().st_mtime
    for dirpath, dirnames, filenames in os.walk(FRONTEND_DIR):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            try:
                if os.path.getmtime(os.path.join(dirpath, name)) > built_at:
                    return True
            except OSError:
                pass
    return False


def main():
    print("==========================================")
    print(f"   AI OMR System ({OS_NAME})")
    print("==========================================")

    env = get_env_with_node()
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
        npm_exec = shutil.which("npm.cmd" if IS_WINDOWS else "npm", path=env.get("PATH"))
        if not npm_exec:
            print("[ERROR] Node.js / npm is not installed or not found on this PC.")
            input("Press Enter to exit...")
            return

        # 1. Database first (backend needs it)
        start_database()

        # 2. Start Backend right away (no --reload = faster startup)
        py_exec = find_backend_python()
        print("[*] Starting Backend on http://localhost:8000 ...")
        backend_proc = subprocess.Popen(
            [py_exec, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"],
            cwd=str(BACKEND_DIR),
            env=env,
        )
        procs.append(backend_proc)

        # 3. Frontend build runs WHILE the backend is booting
        if not (FRONTEND_DIR / "node_modules").is_dir():
            print("[*] Installing frontend packages (first run only)...")
            if subprocess.run([npm_exec, "install", "--no-audit", "--no-fund"],
                              cwd=str(FRONTEND_DIR), env=env).returncode != 0:
                print("[ERROR] npm install failed.")
                input("Press Enter to exit...")
                return

        if frontend_needs_build():
            print("[*] Building frontend (only when code changed)...")
            build_env = env.copy()
            build_env["NEXT_TELEMETRY_DISABLED"] = "1"
            if subprocess.run([npm_exec, "run", "build"],
                              cwd=str(FRONTEND_DIR), env=build_env).returncode != 0:
                print("[ERROR] Frontend build failed. See messages above.")
                input("Press Enter to exit...")
                return
        else:
            print("[OK] Frontend build is up to date, skipping build.")

        # 4. Start the production frontend
        print("[*] Starting Frontend on http://localhost:3000 ...")
        start_env = env.copy()
        start_env["NEXT_TELEMETRY_DISABLED"] = "1"
        frontend_proc = subprocess.Popen(
            [npm_exec, "run", "start"],
            cwd=str(FRONTEND_DIR),
            env=start_env,
        )
        procs.append(frontend_proc)

        # 5. Open browser as soon as the frontend responds
        print("[*] Waiting for Frontend to respond...")
        if wait_for_port(3000, 30):
            print("[OK] Ready! Opening http://localhost:3000 ...")
            webbrowser.open("http://localhost:3000")
        else:
            print("[!] Frontend did not respond in time.")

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