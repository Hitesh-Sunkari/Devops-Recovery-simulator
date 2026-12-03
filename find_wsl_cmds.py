with open(r'C:\Users\hites\AppData\Local\Programs\Podman\podman.exe', 'rb') as f:
    data = f.read().decode('latin1')

import re
matches = re.findall(r'wsl(?:\.exe)?[^\x00]{1,60}', data, re.I)
for m in sorted(set(matches))[:30]:
    print(m)
