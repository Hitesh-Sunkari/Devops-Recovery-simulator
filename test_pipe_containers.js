const net = require('net');

const client = net.connect('\\\\.\\pipe\\docker_engine', () => {
    client.write('GET /v1.41/containers/json HTTP/1.0\r\nHost: localhost\r\n\r\n');
});

let body = '';
client.on('data', (d) => {
    body += d.toString();
});

client.on('end', () => {
    console.log('--- DOCKER ENGINE CONTAINERS ---');
    const parts = body.split('\r\n\r\n');
    if (parts.length > 1) {
        try {
            const containers = JSON.parse(parts[1]);
            console.log('COUNT:', containers.length);
            containers.forEach(c => console.log('CONTAINER:', c.Names.join(','), c.State, c.Status));
        } catch(e) {
            console.log('RAW BODY:', parts[1].slice(0, 200));
        }
    }
});
