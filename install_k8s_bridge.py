import subprocess

unit_content = """[Unit]
Description=Kubernetes API TCP Bridge
After=network.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/bin/k8s_bridge.py
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
"""

# Copy script to /usr/local/bin
subprocess.run(["wsl", "-d", "podman-machine-default", "-u", "root", "--", "cp", "/mnt/e/Devops Recovery simulator/k8s_bridge.py", "/usr/local/bin/k8s_bridge.py"], check=True)

# Write unit file
p = subprocess.Popen(["wsl", "-d", "podman-machine-default", "-u", "root", "--", "tee", "/etc/systemd/system/k8s-bridge.service"], stdin=subprocess.PIPE, text=True)
p.communicate(input=unit_content)

# Enable and start service
subprocess.run(["wsl", "-d", "podman-machine-default", "-u", "root", "--", "systemctl", "daemon-reload"], check=True)
subprocess.run(["wsl", "-d", "podman-machine-default", "-u", "root", "--", "systemctl", "enable", "--now", "k8s-bridge.service"], check=True)
subprocess.run(["wsl", "-d", "podman-machine-default", "-u", "root", "--", "systemctl", "status", "k8s-bridge.service", "--no-pager"])
