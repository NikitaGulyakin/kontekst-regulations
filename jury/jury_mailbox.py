"""Small private SMTP/IMAP mail store for the jury exercise. No external relay."""
import base64
import hmac
import os
import re
import shlex
import socketserver
import sqlite3
import ssl
import subprocess
import threading
from email import policy
from email.parser import BytesParser
from pathlib import Path


class MailServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(15)
        try:
            return self.tls.wrap_socket(sock, server_side=True), addr
        except OSError:
            sock.close()
            raise


class Protocol(socketserver.StreamRequestHandler):
    def line(self, text):
        self.wfile.write(text.encode() + b'\r\n')

    def login(self, name, password):
        if re.fullmatch('[0-9a-f]{32}', name) and hmac.compare_digest(password, self.server.password(name)):
            self.account = name
            return True
        return False

    def handle(self):
        self.account = None
        with sqlite3.connect(self.server.path, timeout=15) as self.db:
            if self.server.kind == 'SMTP':
                self.smtp()
            else:
                self.imap()

    def smtp(self):
        self.line('220 jury.invalid ESMTP')
        while raw := self.rfile.readline(8192):
            cmd, _, rest = raw.strip().partition(b' ')
            if cmd.upper() == b'EHLO':
                self.line('250-jury.invalid')
                self.line('250 AUTH PLAIN')
            elif cmd.upper() == b'AUTH':
                try:
                    _, user, pw = base64.b64decode(rest.split()[1], validate=True).decode().split('\0')
                    good = self.login(user, pw)
                except (IndexError, ValueError, UnicodeError):
                    good = False
                self.line('235 OK' if good else '535 Denied')
            elif cmd.upper() == b'QUIT':
                self.line('221 Bye')
                return
            elif not self.account:
                self.line('530 Login required')
            elif cmd.upper() in (b'MAIL', b'RCPT', b'RSET'):
                self.line('250 OK')
            elif cmd.upper() == b'DATA':
                self.line('354 Send message')
                data = bytearray()
                while chunk := self.rfile.readline(65536):
                    if chunk == b'.\r\n':
                        break
                    data.extend(chunk[1:] if chunk.startswith(b'..') else chunk)
                    if len(data) > 256000:
                        self.line('552 Too large')
                        return
                else:
                    return
                msg = BytesParser(policy=policy.default).parsebytes(bytes(data))
                with self.db:
                    self.db.execute('INSERT INTO messages(account,dest,subject,mid,raw) VALUES(?,?,?,?,?)',
                                    (self.account,str(msg['To']),str(msg['Subject']),str(msg['Message-ID']),bytes(data)))
                self.line('250 Queued')
            else:
                self.line('502 Unsupported')

    def imap(self):
        self.line('* OK Jury IMAP')
        while raw := self.rfile.readline(8192):
            tag, cmd, *args = shlex.split(raw.decode().strip())
            cmd = cmd.upper()
            if cmd == 'CAPABILITY':
                self.line('* CAPABILITY IMAP4rev1')
            elif cmd == 'LOGIN':
                if len(args) != 2 or not self.login(*args):
                    self.line(tag + ' NO Denied')
                    continue
            elif cmd == 'LOGOUT':
                self.line('* BYE')
                self.line(tag + ' OK logout')
                return
            elif not self.account:
                self.line(tag + ' NO Login required')
                continue
            elif cmd == 'EXAMINE':
                self.line('* OK [UIDVALIDITY 1] Valid')
                count = self.db.execute("SELECT count(*) FROM messages WHERE account=? AND dest='bot@jury.invalid'", (self.account,)).fetchone()[0]
                self.line(f'* {count} EXISTS')
            elif cmd == 'UID' and args[0].upper() == 'SEARCH':
                sql = "SELECT id FROM messages WHERE account=? AND dest='bot@jury.invalid'"
                params = [self.account]
                if args[1].upper() == 'SUBJECT':
                    sql += ' AND instr(subject,?)>0'
                    params.append(args[2])
                elif args[1].upper() == 'UID':
                    sql += ' AND id>=?'
                    params.append(int(args[2].split(':')[0]))
                ids = self.db.execute(sql+' ORDER BY id', params)
                self.line('* SEARCH ' + ' '.join(str(x[0]) for x in ids))
            elif cmd == 'UID' and args[0].upper() == 'FETCH' and args[1].isdigit():
                row = self.db.execute("SELECT raw FROM messages WHERE account=? AND id=? AND dest='bot@jury.invalid'", (self.account,int(args[1]))).fetchone()
                if row:
                    self.line(f'* {args[1]} FETCH (UID {args[1]} BODY[]<0> {{{len(row[0])}}}')
                    self.wfile.write(row[0]+b')\r\n')
            else:
                self.line(tag + ' BAD Unsupported')
                continue
            self.line(tag + ' OK done')


def start(directory, password):
    cert, key = directory/'mail.pem', directory/'mail-key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','30','-subj','/CN=localhost',
                    '-addext','subjectAltName=IP:127.0.0.1','-keyout',str(key),'-out',str(cert)],capture_output=True,check=True)
    bundle = directory/'trust.pem'
    bundle.write_bytes(Path('/etc/ssl/cert.pem').read_bytes()+b'\n'+cert.read_bytes())
    os.environ['SSL_CERT_FILE'] = str(bundle)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    path = directory/'mail.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,account TEXT,dest TEXT,subject TEXT,mid TEXT,raw BLOB)')
        db.execute('CREATE INDEX IF NOT EXISTS account_mail ON messages(account,dest,id)')
    servers = {}
    for kind in ['SMTP','IMAP']:
        server = MailServer(('127.0.0.1',0),Protocol)
        server.path, server.tls, server.password, server.kind = path, tls, password, kind
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers[kind] = server
    return servers
