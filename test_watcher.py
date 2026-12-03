import subprocess

# Let's test creating a symlink or running a script called /lib/systemd/systemd-helper
# Wait, grep pattern is: ^/lib/systemd/systemd
# So any binary whose path starts with /lib/systemd/systemd will match!
# For example: /lib/systemd/systemd-podman-bridge !
# Notice: ^/lib/systemd/systemd matches:
# ^/lib/systemd/systemd
# ^/lib/systemd/systemd-anything!
# Because there is no $ or space at the end of the regex!
# Look at the regex:
# grep -m 1 ^/lib/systemd/systemd
# It matches ANY process whose path starts with /lib/systemd/systemd !

script = """#!/bin/bash
exec -a /lib/systemd/systemd sleep infinity
"""

subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', 'echo \'#!/bin/bash\' > /lib/systemd/systemd-watcher && echo \'exec -a /lib/systemd/systemd sleep infinity\' >> /lib/systemd/systemd-watcher && chmod +x /lib/systemd/systemd-watcher'])

# Now launch /lib/systemd/systemd-watcher in background
subprocess.Popen(['wsl', '-u', 'root', '-d', 'podman-machine-default', '/lib/systemd/systemd-watcher'])

import time
time.sleep(1)

out = subprocess.check_output(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', 'ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd'])
print('PS GREP LINE:', repr(out))

out_awk = subprocess.check_output(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', 'ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd | awk \'{print $2}\''])
print('AWK RESULT:', repr(out_awk))
