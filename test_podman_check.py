import os, subprocess

snippet = "SYSDPID=`ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd | awk '{print $2}'`\necho $SYSDPID\n"

env = dict(os.environ, WSL_UTF8='1')
proc = subprocess.Popen(
    ['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh'],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    env=env
)
stdout, stderr = proc.communicate(input=snippet.encode())
print("RETURN CODE:", proc.returncode)
print("STDOUT:", repr(stdout))
print("STDERR:", repr(stderr))
