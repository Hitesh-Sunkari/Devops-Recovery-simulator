const net = require('net');

function createBridge(pipeName, port = 8888) {
    const server = net.createServer((pipeSocket) => {
        const tcpSocket = net.connect(port, '127.0.0.1', () => {
            pipeSocket.pipe(tcpSocket).pipe(pipeSocket);
        });
        tcpSocket.on('error', (err) => {
            pipeSocket.destroy();
        });
        pipeSocket.on('error', (err) => {
            tcpSocket.destroy();
        });
    });

    server.on('error', (err) => {
        console.error(`Error on ${pipeName}:`, err);
    });

    server.listen(pipeName, () => {
        console.log(`Bridge listening on ${pipeName} -> 127.0.0.1:${port}`);
    });

    return server;
}

createBridge('\\\\.\\pipe\\podman-machine-default', 8888);
createBridge('\\\\.\\pipe\\docker_engine', 8888);
