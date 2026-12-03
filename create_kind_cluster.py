import os
import subprocess
import sys

env = dict(os.environ)
env["KIND_EXPERIMENTAL_PROVIDER"] = "podman"
env["PATH"] = r"C:\Users\hites\AppData\Local\Programs\Podman;" + env.get("PATH", "")

cmd = [
    r"tools\kind.exe",
    "create",
    "cluster",
    "--name", "drs",
    "--image", "docker.io/kindest/node:v1.32.2",
    "-v", "1"
]

print("Executing:", " ".join(cmd))
sys.stdout.flush()

proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
for line in proc.stdout:
    print(line, end="")
    sys.stdout.flush()

proc.wait()
print(f"\nExited with code {proc.returncode}")
sys.exit(proc.returncode)
