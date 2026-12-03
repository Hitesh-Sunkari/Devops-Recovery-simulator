import subprocess, time

subprocess.run(['python', 'create_elf.py'])
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'cp', '/mnt/e/Devops Recovery simulator/systemd-keepalive', '/lib/systemd/systemd-keepalive'])
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'chmod', '755', '/lib/systemd/systemd-keepalive'])

# Create systemd service
service = """[Unit]
Description=Podman State Provider Keepalive
After=basic.target

[Service]
Type=simple
ExecStart=/lib/systemd/systemd-keepalive
Restart=always

[Install]
WantedBy=multi-user.target
"""
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', f'echo "{service}" > /etc/systemd/system/podman-keepalive.service'])
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'systemctl', 'daemon-reload'])
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'systemctl', 'enable', '--now', 'podman-keepalive.service'])

time.sleep(1)

status = subprocess.check_output(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'systemctl', 'status', 'podman-keepalive.service'])
print("SERVICE STATUS:\n", status.decode())

# Now test the grep snippet!
snippet = "SYSDPID=`ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd | awk '{print $2}'`\necho $SYSDPID\n"
proc = subprocess.Popen(
    ['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh'],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE
)
stdout, _ = proc.communicate(input=snippet.encode())
print("SNIPPET STDOUT (PID):", repr(stdout.decode().strip()))

# Now test podman machine list!
out_pm = subprocess.check_output([r'C:\Users\hites\AppData\Local\Programs\Podman\podman.exe', 'machine', 'list', '--format', 'json'])
print("PODMAN MACHINE LIST JSON:\n", out_pm.decode().strip())
