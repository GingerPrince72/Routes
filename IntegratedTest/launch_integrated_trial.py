import ipaddress,socket
def allowed(address):
    if not isinstance(address,tuple):
        raise OSError('Only local connections are allowed in the Routes trial')
    host=address[0]
    if host == '10.77.95.1' and str(address[1]) == '8523':
        return
    try:
        local=ipaddress.ip_address(host).is_loopback
    except ValueError:
        local=host in ('localhost', None)
    if not local:
        raise OSError('External connections blocked in the Routes trial')
def wrap(fn):
    def call(self,address):
        allowed(address)
        return fn(self,address)
    return call
socket.socket.connect=wrap(socket.socket.connect)
socket.socket.connect_ex=wrap(socket.socket.connect_ex)
resolve=socket.getaddrinfo
def local_resolve(host,port,*a,**k):
    allowed((host,port))
    return resolve(host,port,*a,**k)
socket.getaddrinfo=local_resolve
from pathlib import Path
import os
import uvicorn
import streamlit as st
from streamlit import config
from txp_scan import routes

config.set_option("server.maxUploadSize", 10)
config.set_option("browser.gatherUsageStats", False)
if __name__ == "__main__":
    uvicorn.run(st.App(Path(__file__).with_name("app.py"), routes=routes),
                host="127.0.0.1", port=int(os.environ.get("ROUTES_TRIAL_PORT", "8772")),
                access_log=False, timeout_keep_alive=10)

