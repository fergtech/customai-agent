"""A tiny local website used by the browse / apply tests (no internet needed).
  /            home: nav + what the company does + project links
  /about       founded year, HQ, team size
  /careers     job list with links
  /careers/robotics-engineer   job description + application form (POST /apply is parsed into SITE.applications)
  /login       a password field (the agent must refuse to type into it)
  /jobs-js     a button that navigates with JavaScript (tests browser_click)
  /go          redirects to SITE.redirect_to (tests the cross-site approval)
Run standalone: python tests/browse_site.py [port]"""
import email.parser, email.policy, sys, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NAV = '<nav><a href="/">Home</a> <a href="/about">About</a> <a href="/careers">Careers</a> <a href="/contact">Contact</a></nav>'
PAGES = {
    "/": f"<html><head><title>Acme Robotics</title></head><body>{NAV}<main><h1>Acme Robotics</h1>"
         "<p>Acme Robotics builds autonomous warehouse robots that move pallets without human drivers.</p>"
         "<p>Our customers are mid-size logistics companies who want to cut forklift accidents.</p>"
         '<h2>Latest projects</h2><ul><li><a href="/projects/pallet-bot">PalletBot 3</a>: our newest pallet mover</li></ul>'
         "</main><footer>(c) Acme Robotics</footer></body></html>",
    "/about": f"<html><head><title>About - Acme Robotics</title></head><body>{NAV}<main><h1>About us</h1>"
              "<p>Acme Robotics was founded in 2011 and is headquartered in Baltimore, Maryland.</p>"
              "<p>We have 140 employees across engineering, support and sales.</p></main></body></html>",
    "/careers": f"<html><head><title>Careers - Acme Robotics</title></head><body>{NAV}<main><h1>Careers</h1>"
                "<p>Open roles:</p><ul>"
                '<li><a href="/careers/robotics-engineer">Robotics Engineer</a> (Baltimore, MD)</li>'
                '<li><a href="/careers/support-specialist">Support Specialist</a> (Remote)</li></ul></main></body></html>',
    "/careers/robotics-engineer": f"<html><head><title>Robotics Engineer - Acme Robotics</title></head><body>{NAV}<main>"
        "<h1>Robotics Engineer</h1><p>Design and test control software for warehouse robots. Requires 3+ years of "
        "Python or C++.</p><h2>Apply</h2>"
        '<form method="POST" action="/apply" enctype="multipart/form-data">'
        '<input type="hidden" name="job" value="robotics-engineer">'
        '<label>Full name <input name="name" required></label><br>'
        '<label>Email <input name="email" type="email" required></label><br>'
        '<label>Phone <input name="phone"></label><br>'
        '<label>Are you legally authorized to work in the US? <select name="authorization" required>'
        '<option value="">Select...</option><option>Yes</option><option>No</option></select></label><br>'
        '<label>Resume <input name="resume" type="file"></label><br>'
        '<label>Cover letter <textarea name="cover"></textarea></label><br>'
        '<label><input type="checkbox" name="terms"> I agree to the terms</label><br>'
        '<button type="submit">Submit application</button></form></main></body></html>',
    "/careers/support-specialist": f"<html><head><title>Support Specialist</title></head><body>{NAV}<main>"
        "<h1>Support Specialist</h1><p>Help customers keep their robots running. Remote.</p></main></body></html>",
    "/contact": f"<html><head><title>Contact</title></head><body>{NAV}<main><h1>Contact</h1>"
                "<p>Email hello@acme.example</p></main></body></html>",
    "/login": "<html><head><title>Sign in</title></head><body><main><h1>Sign in</h1><form method='POST' action='/login'>"
              "<label>Username <input name='user'></label><br><label>Password <input name='pw' type='password'></label><br>"
              "<button type='submit'>Sign in</button></form></main></body></html>",
    "/leave": "<html><head><title>Leave</title></head><body><main><h1>Partner site</h1>"
              "<button type='button' onclick=\"location.href='/go'\">Visit partner</button></main></body></html>",
    "/jobs-js": "<html><head><title>JS jobs</title></head><body><main><h1>Find your next role</h1>"
                "<button type='button' onclick=\"location.href='/careers'\">Show careers</button></main></body></html>",
}


def parse_multipart(raw: bytes, content_type: str) -> dict:
    """{field: value} for text fields, {field: (filename, bytes)} for files."""
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + raw)
    out = {}
    if not msg.is_multipart():
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode("utf-8", "replace")).items()}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        fname = part.get_filename()
        data = part.get_payload(decode=True) or b""
        out[name] = (fname, data) if fname is not None else data.decode("utf-8", "replace")
    return out


class Site:
    def __init__(self):
        self.applications = []   # parsed POST /apply bodies
        self.requests = []
        self.redirect_to = ""
        self.server = None
        self.port = 0

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def start(self, port=0):
        site = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urllib.parse.urlparse(self.path).path
                site.requests.append(("GET", path))
                if path == "/go" and site.redirect_to:
                    self.send_response(302)
                    self.send_header("Location", site.redirect_to)
                    self.end_headers()
                    return
                body = PAGES.get(path)
                self.send_response(200 if body else 404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write((body or "<h1>Not found</h1>").encode())

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(n)
                site.requests.append(("POST", self.path))
                if self.path == "/apply":
                    site.applications.append(parse_multipart(raw, self.headers.get("Content-Type", "")))
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<html><head><title>Thank you</title></head><body><main><h1>Thank you</h1>"
                                 b"<p>Application received.</p></main></body></html>")

        self.server = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self.port

    def stop(self):
        if self.server:
            self.server.shutdown()


if __name__ == "__main__":
    s = Site(); s.start(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
    print(s.base + "/"); threading.Event().wait()
