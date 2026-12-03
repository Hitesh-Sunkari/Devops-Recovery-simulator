import socket
import select
import sys
import threading

def handle_client(client_sock):
    try:
        unix_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        unix_sock.connect("/run/podman/podman.sock")
    except Exception as e:
        client_sock.close()
        return

    socks = [client_sock, unix_sock]
    try:
        while True:
            r, _, _ = select.select(socks, [], [], 60)
            if not r:
                break
            for s in r:
                other = unix_sock if s is client_sock else client_sock
                data = s.recv(65536)
                if not data:
                    return
                other.sendall(data)
    finally:
        client_sock.close()
        unix_sock.close()

def main():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", 8888))
    server.listen(128)
    print("TCP Bridge listening on 0.0.0.0:8888 -> /run/podman/podman.sock")
    sys.stdout.flush()
    while True:
        client_sock, _ = server.accept()
        t = threading.Thread(target=handle_client, args=(client_sock,), daemon=True)
        t.start()

if __name__ == "__main__":
    main()
