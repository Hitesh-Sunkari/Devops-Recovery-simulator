import ctypes
from ctypes import wintypes
import socket
import sys
import threading
import time

PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
PIPE_UNLIMITED_INSTANCES = 255
BUFFER_SIZE = 65536
INVALID_HANDLE_VALUE = -1

kernel32 = ctypes.windll.kernel32

CreateNamedPipeW = kernel32.CreateNamedPipeW
CreateNamedPipeW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID
]
CreateNamedPipeW.restype = wintypes.HANDLE

ConnectNamedPipe = kernel32.ConnectNamedPipe
ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
ConnectNamedPipe.restype = wintypes.BOOL

DisconnectNamedPipe = kernel32.DisconnectNamedPipe
DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
DisconnectNamedPipe.restype = wintypes.BOOL

ReadFile = kernel32.ReadFile
ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
ReadFile.restype = wintypes.BOOL

WriteFile = kernel32.WriteFile
WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
WriteFile.restype = wintypes.BOOL

CloseHandle = kernel32.CloseHandle
CloseHandle.argtypes = [wintypes.HANDLE]
CloseHandle.restype = wintypes.BOOL


def pipe_to_tcp(pipe_handle, tcp_sock, stop_event):
    buf = ctypes.create_string_buffer(BUFFER_SIZE)
    bytes_read = wintypes.DWORD()
    try:
        while not stop_event.is_set():
            success = ReadFile(pipe_handle, buf, BUFFER_SIZE, ctypes.byref(bytes_read), None)
            if not success or bytes_read.value == 0:
                break
            tcp_sock.sendall(buf.raw[:bytes_read.value])
    except Exception:
        pass
    finally:
        stop_event.set()


def tcp_to_pipe(tcp_sock, pipe_handle, stop_event):
    bytes_written = wintypes.DWORD()
    try:
        while not stop_event.is_set():
            data = tcp_sock.recv(BUFFER_SIZE)
            if not data:
                break
            success = WriteFile(pipe_handle, data, len(data), ctypes.byref(bytes_written), None)
            if not success:
                break
    except Exception:
        pass
    finally:
        stop_event.set()


def handle_pipe_connection(pipe_handle, tcp_port=8888):
    try:
        tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        tcp_sock.connect(("127.0.0.1", tcp_port))
    except Exception as e:
        print(f"Failed to connect to TCP bridge on port {tcp_port}: {e}")
        DisconnectNamedPipe(pipe_handle)
        CloseHandle(pipe_handle)
        return

    stop_event = threading.Event()
    t1 = threading.Thread(target=pipe_to_tcp, args=(pipe_handle, tcp_sock, stop_event), daemon=True)
    t2 = threading.Thread(target=tcp_to_pipe, args=(tcp_sock, pipe_handle, stop_event), daemon=True)
    t1.start()
    t2.start()

    stop_event.wait()
    try:
        tcp_sock.close()
    except Exception:
        pass
    try:
        DisconnectNamedPipe(pipe_handle)
    except Exception:
        pass
    try:
        CloseHandle(pipe_handle)
    except Exception:
        pass


def serve_named_pipe(pipe_name, tcp_port=8888):
    print(f"Named Pipe Server listening on {pipe_name} -> 127.0.0.1:{tcp_port}")
    sys.stdout.flush()
    while True:
        handle = CreateNamedPipeW(
            pipe_name,
            PIPE_ACCESS_DUPLEX,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
            PIPE_UNLIMITED_INSTANCES,
            BUFFER_SIZE,
            BUFFER_SIZE,
            0,
            None
        )
        if handle == INVALID_HANDLE_VALUE:
            err = kernel32.GetLastError()
            print(f"Error creating named pipe {pipe_name}: code {err}")
            time.sleep(1)
            continue

        connected = ConnectNamedPipe(handle, None)
        # ConnectNamedPipe returns FALSE and GetLastError = ERROR_PIPE_CONNECTED if client connected before call
        ERROR_PIPE_CONNECTED = 535
        if not connected and kernel32.GetLastError() != ERROR_PIPE_CONNECTED:
            CloseHandle(handle)
            time.sleep(0.1)
            continue

        # Client connected! Start worker thread
        t = threading.Thread(target=handle_pipe_connection, args=(handle, tcp_port), daemon=True)
        t.start()


def main():
    pipes = [
        r"\\.\pipe\podman-machine-default",
        r"\\.\pipe\docker_engine"
    ]
    threads = []
    for p in pipes:
        t = threading.Thread(target=serve_named_pipe, args=(p, 8888), daemon=True)
        t.start()
        threads.append(t)

    print("All named pipe bridges started successfully.")
    sys.stdout.flush()
    while True:
        time.sleep(1)


if __name__ == "__main__":
    main()
