import http.server, json, sys, os
class H(http.server.SimpleHTTPRequestHandler):
    error_message_format = '<html><head><title>404 Page Not Found</title></head><body><h1>Page Not Found</h1></body></html>'
    def do_POST(self):
        n=int(self.headers.get('content-length',0)); body=self.rfile.read(n)
        open(os.environ.get('LEADLOG','/tmp/leads.log'),'a').write(body.decode()+"\n")
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok":true}')
    def log_message(self,*a): pass
os.chdir(sys.argv[1]); http.server.ThreadingHTTPServer(('127.0.0.1',int(sys.argv[2])),H).serve_forever()
