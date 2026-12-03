import subprocess
import time

# Start background process with argv[0] = /lib/systemd/systemd
p = subprocess.Popen(['wsl', '-d', 'podman-machine-default', '-u', 'root', '--', 'bash', '-c', 'exec -a /lib/systemd/systemd sleep infinity'])
time.sleep(1)

# Check what Podman's grep finds
out = subprocess.check_output(['wsl', '-d', 'podman-machine-default', '-u', 'root', '--', 'sh', '-c', 'ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd | awk \'{print $2}\''])
print('SYSDPID FOUND:', out.decode().strip())

# Check what podman machine list returns!
out_pm = subprocess.check_output([r'C:\Users\hites\AppData\Local\Programs\Podman\podman.exe', 'machine', 'list', '--format', 'json'])
print('PODMAN MACHINE LIST JSON:\n', out_pm.decode().strip())
