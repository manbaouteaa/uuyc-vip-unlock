"""Windows side: IPv6 listener on [::]:443 -> NAS mock API (8443).

hosts entries for 127.0.0.1 also resolve to :: on Windows, so the IPv4 forwarder alone
is not enough.
"""
import os
import socket
import threading

if __package__:
    from .private_io import EventLog
else:
    from private_io import EventLog

UP = (os.environ.get('UUYC_NAS_HOST', 'YOUR_NAS_TAILSCALE_IP'),
      int(os.environ.get('UUYC_API_PORT', '8443')))
PORT = int(os.environ.get('UUYC_LISTEN_PORT', '443'))
LOG = EventLog(os.environ.get('UUYC_FWD6_LOG',
                              os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fwd443v6.log')))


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
        for s in (a, b):
            try:
                s.close()
            except Exception:
                pass


def handle(c, addr):
    try:
        u = socket.create_connection(UP, timeout=10)
    except Exception:
        LOG.event('connect_error')
        c.close()
        return
    LOG.event('accept')
    threading.Thread(target=pipe, args=(c, u), daemon=True).start()
    threading.Thread(target=pipe, args=(u, c), daemon=True).start()


def main():
    s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    except Exception:
        pass
    s.bind(('::', PORT))
    s.listen(64)
    LOG.event('listening')
    while True:
        c, addr = s.accept()
        threading.Thread(target=handle, args=(c, addr), daemon=True).start()


if __name__ == '__main__':
    main()
