import subprocess, time

setup = """
cp /usr/bin/cat /lib/systemd/systemd-keepalive
chmod +x /lib/systemd/systemd-keepalive
rm -f /run/systemd_fifo
mkfifo /run/systemd_fifo
"""
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', setup])

# Launch it in background with stdin redirected from /run/systemd_fifo
cmd = 'nohup /lib/systemd/systemd-keepalive < /run/systemd_fifo >/dev/null 2>&1 &'
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', cmd])

time.sleep(1)

out_line = subprocess.check_output(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', 'ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd'])
print("MATCHED LINE:", repr(out_line.decode().strip()))

snippet = "SYSDPID=`ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd | awk '{print $2}'`\necho $SYSDPID\n"
proc = subprocess.Popen(
    ['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh'],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE
)
stdout, _ = proc.communicate(input=snippet.encode())
print("SYSDPID EXTRACTED:", repr(stdout.decode().strip()))

# Now check podman machine list!
out_pm = subprocess.check_output([r'C:\Users\hites\AppData\Local\Programs\Podman\podman.exe', 'machine', 'list', '--format', 'json'])
print("PODMAN MACHINE LIST JSON:\n", out_pm.decode().strip())
