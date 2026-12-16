"""Un vrai serveur HTTP local pour les tests, qui joue un éditeur de presse.

Chaque chemin a un comportement : servir un flux (avec ETag), renvoyer une erreur, ou
enchaîner plusieurs réponses (par ex. 503 puis 200). Le serveur compte les requêtes reçues.
"""

import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class ServeurDeFlux:
    def __init__(self) -> None:
        # chemin -> liste de réponses (code, contenu) ; la dernière se répète
        self.reponses: dict[str, list[tuple[int, bytes]]] = {}
        self.requetes: Counter[str] = Counter()
        self.respecter_etag = True
        serveur = self

        class Gestionnaire(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (nom imposé par http.server)
                serveur.requetes[self.path] += 1
                file = serveur.reponses.get(self.path, [(404, b"")])
                code, contenu = file.pop(0) if len(file) > 1 else file[0]
                etag = f'"{hash(contenu) & 0xFFFF:x}"'
                if (
                    code == 200
                    and serveur.respecter_etag
                    and self.headers.get("If-None-Match") == etag
                ):
                    code, contenu = 304, b""
                self.send_response(code)
                self.send_header("Content-Type", "text/plain")  # exprès : ne pas s'y fier
                if code == 200:
                    self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(contenu)))
                self.end_headers()
                self.wfile.write(contenu)

            def log_message(self, *args: object) -> None:
                pass  # silencieux pendant les tests

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Gestionnaire)
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._fil = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "ServeurDeFlux":
        self._fil.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
