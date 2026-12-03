const net = require('net');

const client = net.connect('\\\\.\\pipe\\podman-machine-default', () => {
    console.log('CONNECTED TO NAMED PIPE!');
    client.write('GET /_ping HTTP/1.0\r\nHost: localhost\r\n\r\n');
});

client.on('data', (d) => {
    console.log('NODE PIPE RESPONSE:\n' + d.toString());
    client.destroy();
});

client.on('error', (err) => {
    console.error('PIPE ERROR:', err);
});
