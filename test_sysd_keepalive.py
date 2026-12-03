import subprocess, time

# Create a bash script at /lib/systemd/systemd_keepalive
setup = """
cat << 'EOF' > /lib/systemd/systemd_keepalive
#!/bin/bash
while true; do
    sleep 3600
done
EOF
chmod +x /lib/systemd/systemd_keepalive
"""
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', setup])

# Launch it in background with NO ARGUMENTS
subprocess.Popen(['wsl', '-u', 'root', '-d', 'podman-machine-default', '/lib/systemd/systemd_keepalive'])
time.sleep(1)

# Check ps grep line
out_line = subprocess.check_output(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', 'ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd'])
print("MATCHED LINE:", repr(out_line.decode().strip()))

# Check snippet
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
