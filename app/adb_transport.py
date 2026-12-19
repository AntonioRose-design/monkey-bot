"""Small persistent ADB-server transport with safe subprocess fallback."""
from __future__ import annotations
import socket, subprocess, threading

class ADBSocketClient:
    def __init__(self, host="127.0.0.1", port=5037, timeout=5.0, adb_path="adb"):
        self.host,self.port,self.timeout,self.adb_path=host,int(port),float(timeout),adb_path
        self._lock=threading.RLock()
        self._socket=None
        self._serial=None
    def close(self):
        with self._lock:
            if self._socket:
                try:self._socket.close()
                except OSError:pass
            self._socket=None; self._serial=None
    def _connect(self):
        if self._socket is None:
            self._socket=socket.create_connection((self.host,self.port),self.timeout)
            self._socket.settimeout(self.timeout)
        return self._socket
    @staticmethod
    def _read_exact(sock,size):
        chunks=[]; remaining=size
        while remaining:
            part=sock.recv(remaining)
            if not part: raise ConnectionError("ADB server closed the socket")
            chunks.append(part); remaining-=len(part)
        return b"".join(chunks)
    def _request(self,service):
        sock=self._connect()
        payload=service.encode("utf-8")
        sock.sendall(f"{len(payload):04x}".encode("ascii")+payload)
        status=self._read_exact(sock,4)
        if status==b"FAIL":
            length=int(self._read_exact(sock,4),16)
            raise RuntimeError(self._read_exact(sock,length).decode("utf-8","replace"))
        if status!=b"OKAY": raise ConnectionError("Invalid ADB server response")
        if service.startswith(("host:version", "host:devices", "host:features")):
            length=int(self._read_exact(sock,4),16)
            return self._read_exact(sock,length)
        return b""
    def _transport(self,serial):
        if self._serial!=serial:
            self._request("host:transport:"+serial)
            self._serial=serial
    def execute(self,serial,command,timeout=None):
        with self._lock:
            try:
                self._transport(str(serial))
                sock=self._connect()
                service = ("exec:" if command.startswith("screencap ") else "shell:") + command
                payload=service.encode()
                sock.sendall(f"{len(payload):04x}".encode()+payload)
                status=self._read_exact(sock,4)
                if status==b"FAIL":
                    n=int(self._read_exact(sock,4),16)
                    raise RuntimeError(self._read_exact(sock,n).decode("utf-8","replace"))
                if status!=b"OKAY": raise ConnectionError("Invalid ADB shell response")
                chunks=[]
                while True:
                    data=sock.recv(65536)
                    if not data: break
                    chunks.append(data)
                self.close()
                return b"".join(chunks)
            except (OSError,RuntimeError,ConnectionError,ValueError):
                self.close()
                raise
    def run(self,serial,args,timeout=15):
        command=list(args)
        if command and command[0] in ("exec-out","shell"):
            shell=" ".join(command[1:])
            try:
                output=self.execute(serial,shell,timeout)
                return subprocess.CompletedProcess(command,0,output,b"")
            except Exception:
                pass
        return subprocess.run([self.adb_path,"-s",str(serial),*command],
            capture_output=True,timeout=timeout,check=False)
