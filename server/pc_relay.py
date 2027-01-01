import os
import socket
import threading

NAS = os.environ.get('UUYC_NAS_HOST', 'YOUR_NAS_TAILSCALE_IP')
PAIRS = [(8443, 8443), (8444, 8444), (8445, 8445)]


def pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d:
                break
            b.sendall(d)
    except Exception:
        pass
    finally:
        try:
            b.shutdown(socket.SHUT_WR)
        except Exception:
            pass


def handle(client, dst_port):
    try:
        up = socket.create_connection((NAS, dst_port), timeout=10)
    except Exception:
        client.close()
        return
    threading.Thread(target=pipe, args=(client, up), daemon=True).start()
    pipe(up, client)


def listen(port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('127.0.0.1', port))
    s.listen(64)
    print('relay listening on port', port, flush=True)
    while True:
        c, _ = s.accept()
        threading.Thread(target=handle, args=(c, port), daemon=True).start()


for lp, dp in PAIRS:
    threading.Thread(target=listen, args=(lp,), daemon=True).start()
threading.Event().wait()
