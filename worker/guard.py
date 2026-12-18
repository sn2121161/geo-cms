"""Load the reviewed code, then restrict the interpreter before reading the job."""
import ctypes
import json
import os
import resource
import socket
import sys

script, work = sys.argv[1:]
with open(script, "rb") as source:
    code = compile(source.read(), script, "exec")
profile = '(version 1)(deny default)(allow file-read* file-write* (subpath ' + json.dumps(work) + '))'
resource.setrlimit(resource.RLIMIT_FSIZE, (262144, 262144))
sandbox = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
if sandbox.sandbox_init(profile.encode(), 0, None):
    sys.exit(1)
# Fail closed if the profile did not take effect.
try:
    open(script, "rb").close()
except PermissionError:
    exec(code, {"__name__": "__main__"})
else:
    sys.exit(1)
