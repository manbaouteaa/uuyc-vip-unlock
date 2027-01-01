"""Generate a local CA and a TLS cert for the UU Remote API domains.

Produces (next to this script):
  ca.pem            -> import into Windows "Trusted Root Certification Authorities"
  server_cert.pem   -> served by uuyc_server.py
  server_key.pem

Requires: pip install cryptography
"""
import datetime
import ipaddress
import os

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

if __package__:
    from .private_io import write_private_file
else:
    from private_io import write_private_file

OUT = os.path.dirname(os.path.abspath(__file__))
DOMAINS = [
    'api.nrd.nie.163.com',
    'api-dcdn.nrd.nie.163.com',
    'api-ipv4.nrd.nie.163.com',
    'api-event.nrd.nie.163.com',
    'localhost',
]


def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _save(name, data):
    p = os.path.join(OUT, name)
    if name == 'server_key.pem':
        write_private_file(p, data)
    else:
        with open(p, 'wb') as f:
            f.write(data)
    print('wrote', p)


now = datetime.datetime.utcnow()
ca_key = _key()
ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'UU Remote local mock CA')])
ca_cert = (
    x509.CertificateBuilder()
    .subject_name(ca_name).issuer_name(ca_name)
    .public_key(ca_key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - datetime.timedelta(days=1))
    .not_valid_after(now + datetime.timedelta(days=3650))
    .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                 data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                 crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
    .sign(ca_key, hashes.SHA256())
)
_save('ca.pem', ca_cert.public_bytes(serialization.Encoding.PEM))

key = _key()
san = [x509.DNSName(d) for d in DOMAINS] + [x509.IPAddress(ipaddress.ip_address('127.0.0.1')),
                                            x509.IPAddress(ipaddress.ip_address('::1'))]
cert = (
    x509.CertificateBuilder()
    .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, DOMAINS[0])]))
    .issuer_name(ca_name)
    .public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - datetime.timedelta(days=1))
    .not_valid_after(now + datetime.timedelta(days=825))
    .add_extension(x509.SubjectAlternativeName(san), critical=False)
    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    .sign(ca_key, hashes.SHA256())
)
_save('server_cert.pem', cert.public_bytes(serialization.Encoding.PEM))
_save('server_key.pem', key.private_bytes(serialization.Encoding.PEM,
                                          serialization.PrivateFormat.TraditionalOpenSSL,
                                          serialization.NoEncryption()))
print('done. import ca.pem into the Windows trusted root store (LocalMachine\\Root)')
