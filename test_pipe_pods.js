const net = require('net');

const client = net.connect('\\\\.\\pipe\\podman-machine-default', () => {
    client.write('GET /v5.0.0/libpod/pods/json HTTP/1.0\r\nHost: localhost\r\n\r\n');
});

let body = '';
client.on('data', (d) => {
    body += d.toString();
});

client.on('end', () => {
    console.log('--- PODS RESPONSE ---');
    const parts = body.split('\r\n\r\n');
    if (parts.length > 1) {
        try {
            const pods = JSON.parse(parts[1]);
            pods.forEach(p => console.log('POD:', p.Name, 'STATUS:', p.Status, 'CONTAINERS:', p.Containers.length));
        } catch(e) {
            console.log('RAW BODY:', parts[1].slice(0, 200));
        }
    }
});
