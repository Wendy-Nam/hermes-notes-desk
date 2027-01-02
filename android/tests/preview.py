"""Run the APK's static UI with fake API responses on loopback only."""
import os
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

base = Path(__file__).resolve().parents[1]
with TemporaryDirectory() as temp:
    root = Path(temp).resolve()
    with zipfile.ZipFile(base / 'build/NotesDesk.apk') as apk:
        for entry in apk.namelist():
            if entry.startswith('assets/') and not entry.endswith('/'):
                dest = root / entry[7:]
                if root not in dest.resolve().parents:
                    raise ValueError(entry)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(apk.read(entry))
    page = root / 'index.html'
    app = '<script src="app.js">'
    page.write_text(page.read_text().replace(app, '<script src="shim.js"></script>' + app))
    (root / 'shim.js').write_bytes((base / 'tests/shim.js').read_bytes())
    os.chdir(root)
    with ThreadingHTTPServer(('127.0.0.1', 18887), SimpleHTTPRequestHandler) as server:
        server.serve_forever()
