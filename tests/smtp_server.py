"""A small SMTP server for the tests: plain, STARTTLS or TLS from the start, with AUTH PLAIN; it keeps what it receives."""

import asyncio
import base64
import dataclasses
import datetime as dt
import email
import email.message
import email.policy
import pathlib
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def self_signed(directory: pathlib.Path) -> ssl.SSLContext:
  """A server context with a certificate for localhost that nobody trusts."""
  key = ec.generate_private_key(ec.SECP256R1())
  name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
  now = dt.datetime.now(dt.UTC)
  certificate = (
    x509.CertificateBuilder()
    .subject_name(name)
    .issuer_name(name)
    .public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - dt.timedelta(days=1))
    .not_valid_after(now + dt.timedelta(days=1))
    .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
    .sign(key, hashes.SHA256())
  )
  (directory / 'cert.pem').write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
  (directory / 'key.pem').write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
  context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
  context.load_cert_chain(directory / 'cert.pem', directory / 'key.pem')
  return context


@dataclasses.dataclass
class SmtpServer:
  """The server and what it received.

  Attributes:
    mode: `none`, `starttls` or `tls`.
    context: TLS context of the server.
    user: Accepted user name; empty: no AUTH offered.
    password: Accepted password.
    port: Where it listens.
    messages: Received mail.
    logins: User names that logged in.
  """

  mode: str
  context: ssl.SSLContext
  user: str = ''
  password: str = ''
  port: int = 0
  messages: list[email.message.Message] = dataclasses.field(default_factory=list)
  logins: list[str] = dataclasses.field(default_factory=list)
  _server: asyncio.Server | None = None

  async def start(self) -> None:
    """Listen on a free port of localhost."""
    self._server = await asyncio.start_server(self._session, '127.0.0.1', 0, ssl=self.context if self.mode == 'tls' else None)
    self.port = self._server.sockets[0].getsockname()[1]

  async def stop(self) -> None:
    """Stop listening."""
    if self._server is not None:
      self._server.close()
      await self._server.wait_closed()

  async def _session(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    secure = self.mode == 'tls'

    async def say(*lines: str) -> None:
      writer.write(''.join(f'{line}\r\n' for line in lines).encode())
      await writer.drain()

    await say('220 localhost test')
    try:
      while line := (await reader.readline()).decode().rstrip('\r\n'):
        verb = line.split(' ', 1)[0].upper()
        if verb in {'EHLO', 'HELO'}:
          offers = ['STARTTLS'] if self.mode == 'starttls' and not secure else []
          offers += ['AUTH PLAIN'] if self.user and secure else []
          names = ['localhost', *offers]
          await say(*(f'250-{name}' for name in names[:-1]), f'250 {names[-1]}')
        elif verb == 'STARTTLS':
          await say('220 go ahead')
          await writer.start_tls(self.context)
          secure = True
        elif verb == 'AUTH':
          given = base64.b64decode(line.split()[-1]).split(b'\0')
          if [part.decode() for part in given[1:]] == [self.user, self.password]:
            self.logins.append(self.user)
            await say('235 accepted')
          else:
            await say('535 5.7.8 authentication failed')
        elif verb == 'DATA':
          await say('354 end with a dot')
          data = b''
          while (chunk := await reader.readline()) not in {b'.\r\n', b''}:
            data += chunk
          self.messages.append(email.message_from_bytes(data, policy=email.policy.default))
          await say('250 queued')
        elif verb == 'QUIT':
          await say('221 bye')
          break
        else:
          await say('250 ok')
    except (ConnectionError, ssl.SSLError):
      pass
    finally:
      writer.close()
