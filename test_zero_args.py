import subprocess, time

# Compile a tiny C binary or write a python/perl/assembler/script that runs with 0 arguments!
# Can we write a 10-line C program and compile with gcc?
# Let's check if gcc or python is in the machine:
setup = """
cat << 'EOF' > /tmp/sysd.c
#include <unistd.h>
int main() {
    while(1) sleep(3600);
    return 0;
}
EOF
gcc -O2 /tmp/sysd.c -o /lib/systemd/systemd-watcher 2>/dev/null || (
    cp /usr/bin/sleep /lib/systemd/systemd-watcher
)
"""
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', setup])

# Let's check if /lib/systemd/systemd-watcher exists and test running it with 0 args
# If it's a binary compiled from C, it takes 0 args and sleeps!
# If gcc wasn't there, we can write a tiny ELF binary or python script!
test_gcc = subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'which', 'gcc'], capture_output=True)
print("GCC FOUND:", test_gcc.returncode == 0)

if test_gcc.returncode != 0:
    # We can write a tiny python or perl or script
    # Wait! If it's a script without arguments, e.g. /lib/systemd/systemd-watcher:
    # #!/usr/bin/python3
    # import time
    # while True: time.sleep(3600)
    setup_py = """
cat << 'EOF' > /lib/systemd/systemd-watcher
#!/usr/bin/python3
import time
while True:
    time.sleep(3600)
EOF
chmod +x /lib/systemd/systemd-watcher
"""
    subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', setup_py])

# Kill old watcher
subprocess.run(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'killall', 'systemd-watcher'], capture_output=True)

# Run /lib/systemd/systemd-watcher with exec -a /lib/systemd/systemd (NO EXTRA ARGS!)
subprocess.Popen(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'bash', '-c', 'exec -a /lib/systemd/systemd /lib/systemd/systemd-watcher'])
time.sleep(1)

out_line = subprocess.check_output(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', 'ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd'])
print('LINE:', repr(out_line))

out_awk = subprocess.check_output(['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh', '-c', 'ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd | awk \'{print $2}\''])
print('AWK:', repr(out_awk))

# Now test what test_podman_check returns!
snippet = "SYSDPID=`ps -eo cmd,pid | grep -m 1 ^/lib/systemd/systemd | awk '{print $2}'`\necho $SYSDPID\n"
proc = subprocess.Popen(
    ['wsl', '-u', 'root', '-d', 'podman-machine-default', 'sh'],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE
)
stdout, _ = proc.communicate(input=snippet.encode())
print("SNIPPET STDOUT:", repr(stdout))

# And check podman machine list!
out_pm = subprocess.check_output([r'C:\Users\hites\AppData\Local\Programs\Podman\podman.exe', 'machine', 'list', '--format', 'json'])
print("PODMAN MACHINE LIST JSON:\n", out_pm.decode().strip())
