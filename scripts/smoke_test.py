#!/usr/bin/env python3
# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Live smoke test — install the .oxt, run LibreOffice, exercise the server.

`make test` only covers pure-Python framework logic; it never starts
LibreOffice, so it cannot see the failures that actually happen. This does
the real thing: installs the built extension into a throwaway profile,
starts LibreOffice headless, and drives it over MCP.

The checks are not hypothetical. Each one is a bug that reached a release
and was caught by hand:

    #19  save_document_as overwrote the original file (data loss)
    #20  a copied file kept its doc_id, so id: targeted the wrong document
    #21  .xlsx cell comments read back empty after a reopen
    #22  an MCP edit switched change recording on for the whole document
    #11  50 read-only tools were silently reclassified as mutations
    CORS any web page could drive LibreOffice through the MCP endpoint
    #38  a stale session got 409, so no client ever re-initialized by itself
    #34  the call right after doc_open targeted no document, or the previous one

Where it can, it checks something other than the tool's own answer — the
bytes on disk, or the live document through the UNO socket. A tool
reporting on itself cannot catch a bug in how it reports.

    python3 scripts/smoke_test.py [--keep] [--port N] [--verbose] [--wbox]

`--wbox` runs LibreOffice with its real GUI inside a nested wbox compositor
instead of `soffice --headless`. Headless mode never starts the VCL event loop,
so it cannot see what depends on it — the cold-start dispatch behind #35/#37,
the first-document race of #34. The compositor is offscreen by default; set
WBOX_VISIBLE=1 to watch it.

Exit code 0 = every check passed.
"""

import argparse
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PORT = 8769
UNO_PORT = 2003
BOOT_TIMEOUT = 90
WBOX_INSTANCE = "nelson-smoke"


def _wbox_python():
    """The interpreter wbox is installed under — it is not the system one."""
    explicit = os.environ.get("WBOX_PYTHON")
    if explicit:
        return explicit
    launcher = shutil.which("wbox-mcp")
    if launcher:
        with open(launcher, encoding="utf-8", errors="replace") as f:
            first = f.readline().strip()
        if first.startswith("#!"):
            return first[2:].split()[0]
    raise RuntimeError("wbox not found: install wbox-mcp or set WBOX_PYTHON")


# ── plumbing ─────────────────────────────────────────────────────────────

class Fail(Exception):
    """A check failed."""


class Harness:
    def __init__(self, port, uno_port, verbose=False, keep=False, wbox=False):
        self.port = port
        self.uno_port = uno_port
        self.verbose = verbose
        self.keep = keep
        self.wbox = wbox
        self.extra_config = ""
        self.vcl = os.environ.get("VCL") or "gtk3"
        self.wbox_config = None
        self.profile = tempfile.mkdtemp(prefix="nelson-smoke-")
        self.workdir = tempfile.mkdtemp(prefix="nelson-smoke-docs-")
        self.log_path = os.path.join(self.profile, "nelson.log")
        self.proc = None
        self._id = 0
        # Substrings of log errors a check provoked deliberately. Without
        # this the harness cannot test an error path at all: asserting a
        # clean log and asserting good error handling would contradict.
        self._expected_errors = []

    # -- lifecycle --------------------------------------------------

    def oxt(self):
        for name in ("nelson.oxt",):
            p = os.path.join(ROOT, "build", name)
            if os.path.exists(p):
                return p
        raise Fail("no build/nelson.oxt — run `make build` first")

    def install(self):
        oxt = self.oxt()
        # The Windows payload is the one packaging mistake that survives a
        # green build, so check it here too rather than only at release.
        with zipfile.ZipFile(oxt) as z:
            if not any(n.startswith("nelson_mcp/lib/pysqlite3/") for n in z.namelist()):
                raise Fail("%s has no bundled pysqlite3 — it would fail on "
                           "Windows (run scripts/fetch_sqlite3.py)" % oxt)
        if self.wbox:
            # A GUI LibreOffice on a fresh profile opens the first-run wizard
            # and blocks. Seed before unopkg touches the profile, while the
            # registry file does not exist yet and nothing can be lost.
            self._run([sys.executable,
                       os.path.join(ROOT, "dev", "lo-wbox", "scripts",
                                    "seed_registry.py"), self.profile])
        unopkg = self._find("unopkg")
        self._run([unopkg, "add", "-f", oxt,
                   "-env:UserInstallation=file://%s" % self.profile])

    def launch(self):
        soffice = self._find("soffice")
        if self.wbox:
            # VCL=kf6 runs LibreOffice's KDE interface instead of GTK3: window
            # activation completes later there, which is the only setup where
            # /health went stale after doc_open (GitHub #41).
            plugin = os.path.join(os.path.dirname(os.path.realpath(soffice)),
                                  "libvclplug_%slo.so" % self.vcl)
            if not os.path.exists(plugin):
                raise Fail("VCL=%s: %s is not installed" % (self.vcl, plugin))
            print("  interface: %s" % self.vcl)
        try:
            version = subprocess.run([soffice, "--version"], capture_output=True,
                                     text=True, timeout=60).stdout.strip()
        except Exception:
            version = "?"
        print("  %s (%s)" % (version or "LibreOffice: unknown version", soffice))
        env = dict(os.environ)
        env["NELSON_LOG_PATH"] = self.log_path
        # The config API lets checks tune behaviour settings live on this
        # throwaway instance. Settings that protect Nelson (the token first)
        # cannot go through it: check_auth_token restarts with them instead.
        env["NELSON_SET_CONFIG"] = (
            "core.log_level=DEBUG,http.port=%d,http.enable_config_api=true"
            % self.port) + self.extra_config
        cmd = [
            soffice, "--nologo", "--norestore", "--nolockcheck",
            "-env:UserInstallation=file://%s" % self.profile,
            "--accept=socket,host=localhost,port=%d;urp;" % self.uno_port,
        ]
        if self.wbox:
            self._wbox_up(cmd, env)
        else:
            cmd.insert(1, "--headless")
            self.proc = subprocess.Popen(
                cmd, env=env, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        self._wait_healthy()

    def _wbox(self, action):
        ctl = os.path.join(ROOT, "scripts", "wbox_ctl.py")
        r = subprocess.run([_wbox_python(), ctl, action, self.wbox_config],
                           capture_output=True, text=True, timeout=120)
        if self.verbose or r.returncode != 0:
            print("    wbox %s: %s%s" % (action, r.stdout.strip(),
                                       r.stderr.strip()))
        return r

    def _wbox_up(self, cmd, env):
        # JSON is valid YAML, and it sidesteps quoting the ';' and ':' in the
        # soffice arguments. Only the variables Nelson reads are passed: wbox
        # builds the rest of the environment for the nested session itself.
        config = {
            "name": WBOX_INSTANCE,
            "compositor": "labwc",
            "screen": "1280x800",
            "input_backend": "hybrid",
            "app": {
                "command": cmd,
                "env": dict({k: env[k] for k in
                             ("NELSON_LOG_PATH", "NELSON_SET_CONFIG")},
                            SAL_USE_VCLPLUGIN=self.vcl),
            },
        }
        self.wbox_config = os.path.join(self.profile, "wbox.yaml")
        with open(self.wbox_config, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)
        self._wbox("down")               # a previous run may have crashed
        if self._wbox("up").returncode != 0:
            raise Fail("wbox could not start the compositor")

    def _wait_healthy(self):
        deadline = time.time() + BOOT_TIMEOUT
        last = None
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                        "http://localhost:%d/health" % self.port, timeout=3):
                    return
            except urllib.error.HTTPError as e:
                if e.code == 401:        # up, with an access token set
                    return
                last = e
                time.sleep(1)
            except Exception as e:                       # not up yet
                last = e
                time.sleep(1)
        raise Fail("server never answered /health on port %d within %ds (%s)"
                   % (self.port, BOOT_TIMEOUT, last))

    def relaunch(self, extra_config):
        """Restart LibreOffice on the same profile with more settings, as a
        user who changed them in Options and restarted would."""
        self._stop_process()
        self.extra_config = "," + extra_config
        self.launch()

    def _stop_process(self):
        if self.wbox and self.wbox_config:
            self._wbox("down")
            # A hung soffice.bin outlives the compositor that launched it.
            subprocess.run(["pkill", "-9", "-f",
                            "UserInstallation=file://%s" % self.profile],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def stop(self):
        self._stop_process()
        if self.keep:
            print("\nkept: profile=%s docs=%s" % (self.profile, self.workdir))
            return
        for d in (self.profile, self.workdir):
            shutil.rmtree(d, ignore_errors=True)

    # -- talking to it ----------------------------------------------

    def rpc(self, method, params=None, path="/mcp"):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id,
                           "method": method, "params": params or {}})
        req = urllib.request.Request(
            "http://localhost:%d%s" % (self.port, path),
            data=body.encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream"})
        with urllib.request.urlopen(req, timeout=60) as r:
            payload = json.loads(r.read().decode("utf-8"))
        if "error" in payload:
            raise Fail("%s -> %s" % (method, payload["error"]))
        return payload["result"]

    def call(self, tool, _path="/mcp", **args):
        """Call a tool and return its parsed result."""
        res = self.rpc("tools/call", {"name": tool, "arguments": args},
                       path=_path)
        content = res.get("content") or []
        if not content:
            raise Fail("%s returned no content" % tool)
        return json.loads(content[0]["text"])

    def expect_error(self, substring):
        """Tolerate log errors containing *substring* for this run."""
        self._expected_errors.append(substring)

    def reset(self):
        """Close every open document.

        Checks must not inherit each other's documents: `doc_create` returns
        before the new document is necessarily the active one, so a leftover
        document from an earlier check can absorb the next call and make the
        run non-deterministic. A flaky check is worse than no check.
        """
        for _ in range(25):
            try:
                docs = self.call("doc_list_open").get("documents") or []
            except Fail:
                return
            if not docs:
                return
            try:
                self.call("doc_close", save=False)
            except Fail:
                return

    def tool_names(self):
        return {t["name"] for t in self.rpc("tools/list")["tools"]}

    def uno_record_changes(self):
        """Read RecordChanges per document straight from LibreOffice.

        Out-of-band on purpose: Nelson exposes no tool for this on Calc, and
        a tool answering about itself proves less than an outside look.
        Returns None when the uno module is unavailable.
        """
        script = (
            "import uno\n"
            "l=uno.getComponentContext()\n"
            "c=l.ServiceManager.createInstanceWithContext("
            "'com.sun.star.bridge.UnoUrlResolver',l).resolve("
            "'uno:socket,host=localhost,port=%d;urp;StarOffice.ComponentContext')\n"
            "d=c.ServiceManager.createInstanceWithContext("
            "'com.sun.star.frame.Desktop',c)\n"
            "e=d.getComponents().createEnumeration()\n"
            "out=[]\n"
            "while e.hasMoreElements():\n"
            "    doc=e.nextElement()\n"
            "    try: out.append([doc.getURL(), bool(doc.getPropertyValue('RecordChanges'))])\n"
            "    except Exception: pass\n"
            "import json; print(json.dumps(out))\n" % self.uno_port)
        try:
            r = subprocess.run([sys.executable, "-c", script],
                               capture_output=True, text=True, timeout=60)
        except Exception:
            return None
        if r.returncode != 0:
            return None
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            return None

    def uno_append_heading(self, url_suffix, text):
        """Append a Heading 1 to an open document, from outside Nelson.

        Stands in for the user typing in the GUI: Nelson's caches must see
        a change no tool made. Returns False when uno is unavailable.
        """
        script = (
            "import uno, sys\n"
            "l=uno.getComponentContext()\n"
            "c=l.ServiceManager.createInstanceWithContext("
            "'com.sun.star.bridge.UnoUrlResolver',l).resolve("
            "'uno:socket,host=localhost,port=%d;urp;StarOffice.ComponentContext')\n"
            "d=c.ServiceManager.createInstanceWithContext("
            "'com.sun.star.frame.Desktop',c)\n"
            "e=d.getComponents().createEnumeration()\n"
            "while e.hasMoreElements():\n"
            "    doc=e.nextElement()\n"
            "    if doc.getURL().endswith(%r):\n"
            "        t=doc.getText(); cur=t.createTextCursor(); cur.gotoEnd(False)\n"
            "        t.insertControlCharacter(cur, 0, False)\n"
            "        cur.setPropertyValue('ParaStyleName', 'Heading 1')\n"
            "        t.insertString(cur, %r, False)\n"
            "        print('ok'); sys.exit(0)\n"
            "print('missing'); sys.exit(2)\n" % (self.uno_port, url_suffix, text))
        try:
            r = subprocess.run([sys.executable, "-c", script],
                               capture_output=True, text=True, timeout=60)
        except Exception:
            return False
        return r.returncode == 0

    def uno_run(self, body):
        """Run *body* in a Python connected to LibreOffice over UNO.

        *body* sees ``desktop`` and prints one JSON line. Returns the parsed
        value, or None when uno is unavailable or the script failed.
        """
        script = (
            "import uno, json\n"
            "from com.sun.star.beans import PropertyValue\n"
            "l=uno.getComponentContext()\n"
            "c=l.ServiceManager.createInstanceWithContext("
            "'com.sun.star.bridge.UnoUrlResolver',l).resolve("
            "'uno:socket,host=localhost,port=%d;urp;StarOffice.ComponentContext')\n"
            "desktop=c.ServiceManager.createInstanceWithContext("
            "'com.sun.star.frame.Desktop',c)\n" % self.uno_port) + body
        self.uno_last_error = None
        try:
            r = subprocess.run([sys.executable, "-c", script],
                               capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                self.uno_last_error = (r.stderr.strip().splitlines() or ["?"])[-1]
                return None
            return json.loads(r.stdout.strip().splitlines()[-1])
        except Exception as e:
            self.uno_last_error = str(e)
            return None

    def set_config(self, key, value):
        """Change a setting live through /api/config (smoke enables it)."""
        req = urllib.request.Request(
            "http://localhost:%d/api/config" % self.port, method="POST",
            data=json.dumps({key: value}).encode())
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=30) as r:
            if r.status != 200:
                raise Fail("setting %s returned %s" % (key, r.status))

    def log_errors(self):
        if not os.path.exists(self.log_path):
            return ["no log written at %s" % self.log_path]
        with open(self.log_path, encoding="utf-8", errors="replace") as f:
            # UNO touched from a Nelson thread is a deadlock waiting to happen
            # (GitHub #35/#37, #2625): as fatal here as an error.
            errors = [l.rstrip() for l in f
                      if "[ERROR]" in l or "UNO off the main thread" in l]
        return [e for e in errors
                if not any(x in e for x in self._expected_errors)]

    def doc(self, name):
        return os.path.join(self.workdir, name)

    # -- helpers ----------------------------------------------------

    def _find(self, binary):
        # SOFFICE=/opt/libreoffice26.8/program/soffice tests another
        # LibreOffice installed next to the system one: its unopkg sits in
        # the same directory.
        chosen = os.environ.get("SOFFICE")
        if chosen:
            cand = os.path.join(os.path.dirname(chosen), binary)
            if os.path.exists(cand):
                return cand
            raise Fail("%s not found next to SOFFICE=%s" % (binary, chosen))
        found = shutil.which(binary)
        if found:
            return found
        for p in ("/usr/lib64/libreoffice/program/", "/usr/lib/libreoffice/program/",
                  "/opt/libreoffice/program/"):
            cand = os.path.join(p, binary)
            if os.path.exists(cand):
                return cand
        raise Fail("%s not found on PATH" % binary)

    def _run(self, cmd):
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise Fail("%s failed: %s" % (cmd[0], (r.stderr or r.stdout)[:400]))
        return r.stdout


# ── the checks ───────────────────────────────────────────────────────────

def check_handshake(h):
    """initialize advertises what clients rely on."""
    res = h.rpc("initialize", {"protocolVersion": "2024-11-05",
                               "capabilities": {},
                               "clientInfo": {"name": "smoke", "version": "0"}})
    caps = res.get("capabilities", {})
    if not caps.get("tools", {}).get("listChanged"):
        raise Fail("tools.listChanged is not advertised (#24) — clients will "
                   "cache the tool list and miss the Writer/Calc switch")
    version = res.get("serverInfo", {}).get("version")
    expected = _declared_version()
    if version != expected:
        raise Fail("server reports %r, nelson_mcp/version.py says %r"
                   % (version, expected))
    return "version %s, listChanged advertised" % version


def check_tools_listed(h):
    names = h.tool_names()
    if len(names) < 20:
        raise Fail("only %d tools advertised — discovery likely broke" % len(names))
    # The reference page documents every tool, not only those that need no
    # document (GitHub #62: it listed 26).
    with urllib.request.urlopen(
            "http://localhost:%d/api/tools" % h.port, timeout=30) as r:
        page = r.read().decode("utf-8")
    m = re.search(r"(\d+) tools available", page)
    listed = int(m.group(1)) if m else 0
    for want in ("text_read", "calc_read_range", "table_list"):
        if want not in page:
            raise Fail("/api/tools does not document %s (%d tools)"
                       % (want, listed))
    return ("%d tools with no document open; /api/tools documents %d"
            % (len(names), listed))


def check_no_document_is_no_document(h):
    """#43: with nothing open, nothing is the active document.

    In the GUI the desktop's current component is then the Start Center
    (sfx2 BackingComp), which is not a document: /health advertised it as
    one, with a doc_id no tool could use, and the next call resolved to it
    and failed inside getURL. Headless has no Start Center, so the state
    only exists in the wbox run — LibreOffice is asked which component is
    current, so a pass here always says whether it was reached.
    """
    h.reset()
    current = h.uno_run(
        "c=desktop.getCurrentComponent()\n"
        "print(json.dumps([None, False] if c is None else "
        "[c.getImplementationName(), "
        "bool(c.supportsService('com.sun.star.document.OfficeDocument'))]))\n")
    h.tool_names()                 # tools/list refreshes /health's snapshot
    with urllib.request.urlopen(
            "http://localhost:%d/health" % h.port, timeout=5) as r:
        health = json.loads(r.read()).get("document") or {}
    if health.get("available") or health.get("doc_id"):
        raise Fail("/health advertises a document with nothing open: %s "
                   "(current component: %s)" % (health, current))
    info = h.call("doc_info")
    if info.get("code") != "no_document":
        raise Fail("doc_info with nothing open answers %s, not no_document"
                   % {k: info.get(k) for k in ("status", "code", "message")})
    docs = h.call("doc_list_open")
    if docs.get("count"):
        raise Fail("doc_list_open contradicts it: %s" % docs)
    if current is None:                    # uno unavailable, not an answer
        return ("/health and doc_info agree on nothing open; could not ask "
                "LibreOffice which component is current (%s)"
                % h.uno_last_error)
    name, is_document = current
    if is_document:
        raise Fail("a document is still current after reset: %s" % name)
    if name is None:
        return "nothing current (headless), /health and doc_info agree"
    return "%s is current, and is not a document" % name


def check_doc_type_filtering(h):
    """The tool list narrows to the active document."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    writer = h.tool_names()
    h.call("doc_create", doc_type="calc")
    calc = h.tool_names()
    if "text_read" not in writer:
        raise Fail("Writer session does not advertise text_read")
    if "text_read" in calc:
        raise Fail("Calc session advertises the Writer-only text_read")
    if "calc_sheet" not in calc:
        raise Fail("Calc session does not advertise calc_sheet")
    return "writer=%d calc=%d, correctly filtered" % (len(writer), len(calc))


def check_open_documents_endpoint(h):
    """A custom endpoint can list the tools of every open document type.

    /mcp lists the tools of the document in front, so a client connected
    while Calc is in front never sees Writer's. An endpoint set to every
    open type lists both, its tool lines still narrow it, and _document
    picks the document a call works on. Editing the endpoint list applies
    without a restart.
    """
    h.reset()
    path = "/mcp/smoke-both"
    h.set_config("mcp.custom_endpoints", json.dumps([{
        "name": "both", "path": path, "enabled": True,
        "open_documents": True,
        "tools": "doc_list_open\ntext_read\ncalc_*"}]))
    writer = h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content="Writer body")
    h.call("doc_create", doc_type="calc")
    problems = []
    names = {t["name"] for t in h.rpc("tools/list", path=path)["tools"]}
    if "text_read" not in names or "calc_sheet" not in names:
        problems.append("both types not listed: %s" % sorted(names))
    if "text_set" in names:
        problems.append("the tool lines did not narrow it: text_set listed")
    if "text_read" in h.tool_names():
        problems.append("/mcp lists Writer tools while Calc is in front")
    doc_id = (writer.get("_resolved") or {}).get("doc_id") \
        or writer.get("doc_id")
    read = h.call("text_read", _path=path, _document="id:%s" % doc_id)
    if read.get("status") != "ok" or "Writer body" not in json.dumps(read):
        problems.append("text_read with _document answered %s" % read)
    h.set_config("mcp.custom_endpoints", "[]")
    try:
        h.rpc("tools/list", path=path)
        problems.append("the endpoint outlived its removal")
    except Exception:
        pass
    if problems:
        raise Fail("; ".join(problems))
    return ("Writer and Calc tools listed together, narrowed by the tool "
            "lines; _document targets the Writer document; edits apply live")


def check_alias_still_resolves(h):
    """Renamed tools keep their former names callable but unadvertised (#11)."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    names = h.tool_names()
    if "read_paragraphs" in names:
        raise Fail("the deprecated name read_paragraphs is being advertised")
    if "text_read" not in names:
        raise Fail("text_read is missing")
    h.call("text_insert", paragraph_index=0, text="alias check")
    old = h.call("read_paragraphs", start_index=0, count=1)
    if old.get("status") != "ok":
        raise Fail("deprecated alias read_paragraphs no longer works: %s" % old)
    return "old name callable, not advertised"


def check_mutation_classification(h):
    """Reads must not be treated as writes (#11).

    A misclassified read opens an undo context, burns an action id and — on
    older builds — switched change recording on. It is invisible unless you
    look for the action id, which is how it survived a release.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="mutation check")
    offenders = []
    for tool, args in (("text_read", {"start_index": 0, "count": 1}),
                       ("nav_outline", {}),
                       ("doc_info", {}),
                       ("image_list", {}),
                       ("table_list", {})):
        if "_action_id" in h.call(tool, **args):
            offenders.append(tool)
    if offenders:
        raise Fail("read-only tools classified as mutations: %s"
                   % ", ".join(offenders))
    if "_action_id" not in h.call("text_insert", paragraph_index=0, text="x"):
        raise Fail("text_insert is not classified as a mutation")
    return "5 reads clean, write still tracked"


def check_template_fields(h):
    """#62: template fields are seen, kept, and set by name.

    An input field (ClientName) and a user variable (ContractDate, shown
    twice) are made over UNO. Reads showed their values as plain text,
    and writing that text replaced a field with static text. Checked in
    the saved content.xml and meta.xml, as #62's acceptance asks.
    """
    path = h.doc("template_fields.odt")
    h.reset()
    h.call("doc_create", doc_type="writer")
    made = h.uno_run(
        "from com.sun.star.text.ControlCharacter import PARAGRAPH_BREAK\n"
        "doc=desktop.getCurrentComponent()\n"
        "t=doc.getText();c=t.createTextCursor();c.gotoEnd(False)\n"
        "t.insertString(c,'Client: ',False)\n"
        "f=doc.createInstance('com.sun.star.text.TextField.Input')\n"
        "f.Hint='ClientName';f.Content='ACME s.r.o.'\n"
        "t.insertTextContent(c,f,False)\n"
        "m=doc.createInstance('com.sun.star.text.fieldmaster.User')\n"
        "m.Name='ContractDate';m.Content='2027-01-01'\n"
        "for label in ('Signed: ','Due: '):\n"
        "    t.insertControlCharacter(c,PARAGRAPH_BREAK,False)\n"
        "    t.insertString(c,label,False)\n"
        "    u=doc.createInstance('com.sun.star.text.TextField.User')\n"
        "    u.attachTextFieldMaster(m);t.insertTextContent(c,u,False)\n"
        "doc.getTextFields().refresh()\n"
        "print(json.dumps(t.getString()))")
    if made is None or "ACME" not in made:
        raise Fail("fixture not built: %s" % (made or h.uno_last_error))
    problems = []

    listed = {f["name"]: f for f in h.call("doc_info").get("fields") or []}
    if (listed.get("ClientName", {}).get("kind") != "input"
            or listed.get("ContractDate", {}).get("count") != 2):
        problems.append("doc_info fields: %s" % listed)
    read = h.call("text_read", start_index=0, count=3)["paragraphs"]
    if "[field input ClientName: ACME s.r.o.]" not in read[0].get("text", ""):
        problems.append("text_read shows %r" % read[0].get("text"))

    hit = h.call("text_set", paragraph_index=0, text="Client: ACME s.r.o.")
    if hit.get("code") != "has_fields":
        problems.append("text_set over a field answered %s" % hit)
    rep = h.call("text_replace", search="ACME", replace="Other")
    if rep.get("replacements") != 0 or rep.get("skipped_in_fields") != 1:
        problems.append("text_replace into the field answered %s" % rep)

    wrong = h.call("doc_set_properties",
                   writer={"fields": {"ClientName": "X", "Nope": "Y"}})
    if wrong.get("code") != "field_not_found":
        problems.append("an unknown field name answered %s" % wrong)
    ok = h.call("doc_set_properties", custom={"Ref": "A-12"},
                writer={"fields": {"ClientName": "New client",
                                   "ContractDate": "2028-02-02"}})
    if ok.get("fields") != {"ClientName": 1, "ContractDate": 2}:
        problems.append("doc_set_properties answered %s" % ok)

    h.call("doc_save", path=path)
    with zipfile.ZipFile(path) as z:                     # ground truth
        content = z.read("content.xml").decode("utf-8", "replace")
        meta = z.read("meta.xml").decode("utf-8", "replace")
    if not re.search(r'<text:text-input text:description="ClientName">'
                     r'New client</text:text-input>', content):
        problems.append("content.xml lost the input field or its value")
    gets = re.findall(r'<text:user-field-get text:name="ContractDate">'
                      r'([^<]*)<', content)
    if gets != ["2028-02-02", "2028-02-02"]:
        problems.append("user field references in content.xml: %s" % gets)
    if "ACME" in content or "Other" in content:
        problems.append("old or replaced text left in content.xml")
    if not re.search(r'meta:name="Ref"[^>]*>A-12<', meta):
        problems.append("custom property not in meta.xml")
    if problems:
        raise Fail("; ".join(problems))
    return ("fields listed and marked, refused to text_set and text_replace, "
            "set by name; content.xml keeps both fields with the new values")


def check_round_trip(h):
    """Write, save, reopen, read back — checked against the file itself."""
    path = h.doc("round_trip.odt")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="ROUND TRIP MARKER")
    h.call("doc_save", path=path)
    if not os.path.exists(path):
        raise Fail("doc_save reported success but %s does not exist" % path)
    with zipfile.ZipFile(path) as z:                     # ground truth
        content = z.read("content.xml").decode("utf-8", "replace")
    if "ROUND TRIP MARKER" not in content:
        raise Fail("text is not in content.xml — saved file lost it")
    h.call("doc_close", save=False)
    h.call("doc_open", file_path=path)
    back = h.call("text_read", start_index=0, count=1)
    text = (back.get("paragraphs") or [{}])[0].get("text", "")
    if "ROUND TRIP MARKER" not in text:
        raise Fail("text did not survive the reopen: %r" % text)
    return "content.xml and reopen both carry the text"


def check_open_is_active(h):
    """#34: the document doc_open returns is the one the next call targets.

    Opened as the first document, so the Start Center is the current
    component when doc_open starts — the case that raced. The very next call
    names no document, exactly as braklo's failing sequence did.
    """
    path = h.doc("open_active.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.reset()
    opened = h.call("doc_open", file_path=path)
    if opened.get("status") != "ok":
        raise Fail("doc_open failed: %s" % opened)
    # GitHub #41: /health answered from a snapshot that only tools/list
    # refreshed, so right after doc_open it named no document, or the
    # previous one. Ask it first, before any other call can repair it.
    with urllib.request.urlopen(
            "http://localhost:%d/health" % h.port, timeout=5) as r:
        health = json.loads(r.read()).get("document") or {}
    if health.get("doc_id") != opened.get("doc_id") or \
            health.get("doc_type") != "writer":
        raise Fail("/health after doc_open names %s, not the document just "
                   "opened (%s)" % ({k: health.get(k) for k in
                                     ("available", "doc_type", "doc_id")},
                                    opened.get("doc_id")))
    info = h.call("doc_info")
    if info.get("status") != "ok":
        raise Fail("call right after doc_open failed: %s" % info)
    want = opened.get("file_url")
    if info.get("file_url") != want:
        raise Fail("call right after doc_open targeted %r, not the document "
                   "just opened (%r)" % (info.get("file_url"), want))
    if "warning" in opened:
        raise Fail("doc_open says the document is not active: %s"
                   % opened["warning"])
    # One document per answer: _resolved used to name whatever was active
    # before the call, next to the new document's doc_id (#2626).
    resolved = (opened.get("_resolved") or {}).get("doc_id")
    if resolved is not None and resolved != opened.get("doc_id"):
        raise Fail("doc_open names two documents: doc_id %s, _resolved %s"
                   % (opened.get("doc_id"), resolved))
    closed = h.call("doc_close")
    if (closed.get("_resolved") or {}).get("doc_id") != info.get(
            "_resolved", {}).get("doc_id"):
        raise Fail("doc_close's _resolved is not the document it closed: %s"
                   % closed.get("_resolved"))
    return ("first opened document is the active one, /health names it; "
            "one document per answer")


def check_save_as_keeps_original(h):
    """save_document_as must not write through to the source file (#19)."""
    a, b = h.doc("original.odt"), h.doc("saved_as.odt")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="ORIGINAL")
    h.call("doc_save", path=a)
    before = _digest(a)
    h.call("doc_save_as", target_path=b)
    h.call("text_insert", paragraph_index=0, text="EDITED AFTER SAVE AS")
    h.call("doc_save")
    if _digest(a) != before:
        raise Fail("the original file changed after save_as + save — #19 is back")
    if not os.path.exists(b):
        raise Fail("save_as target %s was not written" % b)
    with zipfile.ZipFile(b) as z:
        if "EDITED AFTER SAVE AS" not in z.read("content.xml").decode("utf-8", "replace"):
            raise Fail("the edit did not land in the save_as target")
    return "original untouched, edit landed in the new file"


def check_doc_ids_distinct(h):
    """A copied file must not keep the original's doc_id (#20)."""
    a, b = h.doc("id_a.odt"), h.doc("id_b.odt")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="id test")
    h.call("doc_save", path=a)
    h.call("doc_close", save=False)
    shutil.copyfile(a, b)                                # byte-identical copy
    h.call("doc_open", file_path=a)
    h.call("doc_open", file_path=b)
    docs = h.call("doc_list_open").get("documents", [])
    ids = [d.get("doc_id") for d in docs if d.get("url")]
    if len(ids) != len(set(ids)):
        raise Fail("two open documents share a doc_id — #20 is back: %s" % ids)
    return "%d open documents, all ids distinct" % len(ids)


def check_recording_not_forced(h):
    """An MCP edit must not switch change recording on (#22)."""
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_write_range", start_cell="A1", values=[["recording check"]])
    state = h.uno_record_changes()
    if state is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"
    on = [url or "(unsaved)" for url, rec in state if rec]
    if on:
        raise Fail("change recording was switched on by an MCP edit (#22): %s"
                   % ", ".join(on))
    return "checked %d documents via UNO, none forced into recording" % len(state)


def check_search_backends_agree(h):
    """Both search backends must see the same document (#28).

    The index used to cover body paragraphs only, so a caption inside a
    text frame was found by the direct scan and missed entirely by the
    index-backed search — which answered "nothing found" rather than
    "not covered".
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="body mentions Kilimanjaro")
    h.call("table_create", rows=2, cols=2, paragraph_index=0)
    tables = h.call("table_list").get("tables") or []
    if tables:
        h.call("table_write_cell", table_name=tables[0]["name"],
               cell="B2", value="Zanzibar")

    direct = h.call("text_search", pattern="Kilimanjaro", backend="direct")
    if not direct.get("count"):
        raise Fail("the direct backend cannot find body text")

    idx = h.call("text_search_fulltext", query="Kilimanjaro")
    if not idx.get("total_found"):
        raise Fail("the index backend missed body text the direct one found")

    if tables:
        cell = h.call("text_search_fulltext", query="Zanzibar")
        if not cell.get("total_found"):
            raise Fail("table cell text is not indexed (#28)")

    coverage = (idx.get("index") or {}).get("searched")
    if not coverage:
        raise Fail("the index no longer reports what it searched — an empty "
                   "result must be distinguishable from 'not covered'")
    return "both backends agree; index covers %s" % ", ".join(coverage)


def check_sheet_qualified_refs(h):
    """Cross-sheet references must resolve, and land on the named sheet (#30).

    The parser had no room for a sheet prefix, so every qualified reference
    was rejected and nothing but the active sheet could be addressed. The
    part worth guarding is not that it parses but that a qualified write
    goes to the named sheet and not the active one.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_sheet", action="create", sheet_name="Summary")
    h.call("calc_sheet", action="create", sheet_name="Data Sheet")

    h.call("calc_write_range", start_cell="Summary.B2", values=[["MARKER"]])

    for ref in ("Summary.B2", "Summary.B2:B2", "'Summary'.B2", "Summary!B2"):
        got = h.call("calc_read_range", range_name=ref)
        if got.get("status") != "ok":
            raise Fail("%s was rejected: %s" % (ref, got.get("error")))
        cell = got["result"][0][0]
        if cell.get("value") != "MARKER":
            raise Fail("%s read %r, expected MARKER — it resolved the wrong "
                       "sheet" % (ref, cell.get("value")))

    # The write must not have touched the active sheet.
    active = h.call("calc_read_range", range_name="B2")["result"][0][0]
    if active.get("value"):
        raise Fail("a sheet-qualified write also landed on the active sheet: "
                   "%r" % active.get("value"))

    # A quoted name with a space, and a chart over data on another sheet.
    h.call("calc_write_range", start_cell="'Data Sheet'.A1",
           values=[["a", 1], ["b", 2]])
    chart = h.call("calc_chart", action="create",
                   data_range="'Data Sheet'.A1:B2", chart_type="bar")
    if chart.get("status") != "ok":
        raise Fail("a chart over another sheet's data failed: %s" % chart)

    h.expect_error("No sheet named 'Nope'")
    bad = h.call("calc_read_range", range_name="Nope.A1")
    if bad.get("status") == "ok":
        raise Fail("an unknown sheet was accepted")
    return "4 syntaxes resolve, write stays on its sheet, cross-sheet chart ok"


def check_origin_rejected(h):
    """A browser page must not be able to drive LibreOffice.

    The server binds to localhost, which protects nothing by itself: a page
    the user happens to be visiting can POST to the MCP endpoint. What stops
    it is Origin validation plus never answering `Allow-Origin: *`, which the
    MCP Streamable HTTP spec requires. A unit test cannot see this — it is a
    property of the real HTTP response.
    """
    url = "http://localhost:%d/mcp" % h.port
    evil = "https://evil.example"
    body = json.dumps({"jsonrpc": "2.0", "id": 9001,
                       "method": "tools/list", "params": {}}).encode("utf-8")

    def send(method, origin):
        req = urllib.request.Request(url, method=method)
        if method == "POST":
            req.data = body
            req.add_header("Content-Type", "application/json")
            req.add_header("Accept", "application/json, text/event-stream")
        if origin:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.headers

    status, headers = send("POST", evil)
    if status != 403:
        raise Fail("POST from %s returned %s, expected 403" % (evil, status))
    if headers.get("Access-Control-Allow-Origin"):
        raise Fail("refused origin still got Allow-Origin: %s"
                   % headers.get("Access-Control-Allow-Origin"))

    pre_status, pre_headers = send("OPTIONS", evil)
    if pre_status != 403:
        raise Fail("preflight from %s returned %s, expected 403"
                   % (evil, pre_status))
    if pre_headers.get("Access-Control-Allow-Origin"):
        raise Fail("refused preflight still got Allow-Origin")

    # The contrast that matters: an MCP client sends no Origin and is fine.
    ok_status, ok_headers = send("POST", None)
    if ok_status != 200:
        raise Fail("POST without Origin returned %s, expected 200" % ok_status)
    if ok_headers.get("Access-Control-Allow-Origin") == "*":
        raise Fail("server still answers Allow-Origin: *")

    h.expect_error("Rejected")
    return "browser origin refused (403), MCP client unaffected"


def check_session_semantics(h):
    """#38: a restarted server must tell clients to re-initialize.

    A session id from before a LibreOffice restart used to get 409, which no
    client acts on — so every client stayed silently dead. The Streamable HTTP
    spec makes 404 the signal a client MUST answer with a fresh initialize.
    """
    url = "http://localhost:%d/mcp" % h.port
    stale = "00000000-dead-beef-0000-000000000000"

    def send(method, session, rpc_method=None):
        req = urllib.request.Request(url, method=method)
        if rpc_method:
            req.data = json.dumps({"jsonrpc": "2.0", "id": 9002,
                                   "method": rpc_method,
                                   "params": {}}).encode("utf-8")
            req.add_header("Content-Type", "application/json")
            req.add_header("Accept", "application/json, text/event-stream")
        if session:
            req.add_header("Mcp-Session-Id", session)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    status = send("POST", stale, "tools/list")
    if status != 404:
        raise Fail("stale session on tools/list returned %s, expected 404 "
                   "(clients only re-initialize on 404)" % status)

    # The recovery the 404 asks for has to actually work on the same URL.
    status = send("POST", stale, "initialize")
    if status != 200:
        raise Fail("initialize carrying a stale session returned %s, "
                   "expected 200" % status)

    # One session id serves every client: DELETE must not pretend to end it.
    status = send("DELETE", stale)
    if status != 405:
        raise Fail("DELETE /mcp returned %s, expected 405" % status)

    return "stale session 404, re-initialize 200, DELETE 405"


def check_auth_token(h):
    """The access token cannot be changed through the config API, and once
    set it keeps out whoever does not carry it.

    Settings that protect Nelson are reserved to Options, so the token is
    set the way a user does: in the configuration, then LibreOffice restarts.
    Runs last (before the log check) and leaves the token set.
    """
    base = "http://localhost:%d" % h.port
    token = "smoke-%s" % os.urandom(8).hex()
    body = json.dumps({"jsonrpc": "2.0", "id": 9003, "method": "tools/list",
                       "params": {}}).encode("utf-8")

    def send(path, authorization=None, method="POST", data=body):
        req = urllib.request.Request(base + path, method=method)
        if data is not None:
            req.data = data
            req.add_header("Content-Type", "application/json")
            req.add_header("Accept", "application/json, text/event-stream")
        if authorization:
            req.add_header("Authorization", authorization)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    status, answer = send("/api/config", data=json.dumps(
        {"writer.max_content_chars": 60000, "http.auth_token": token,
         "launcher.terminal": "sh"}).encode())
    if status != 403 or answer.get("refused") != ["http.auth_token",
                                                  "launcher.terminal"]:
        raise Fail("the config API should refuse reserved settings with 403: "
                   "%s %s" % (status, answer))
    status, answer = send("/api/config?key=writer.max_content_chars",
                          method="GET", data=None)
    if answer.get("value") == 60000:
        raise Fail("a refused batch still wrote its allowed settings")
    if send("/mcp")[0] != 200:
        raise Fail("default configuration should need no token")

    h.relaunch("http.auth_token=%s" % token)
    bearer = "Bearer %s" % token
    results = {
        "no token": send("/mcp")[0],
        "wrong token": send("/mcp", "Bearer wrong")[0],
        "bearer": send("/mcp", bearer)[0],
        "query token": send("/mcp?token=%s" % token)[0],
        "health, no token": send("/health", method="GET", data=None)[0],
    }
    expected = {"no token": 401, "wrong token": 401, "bearer": 200,
                "query token": 200, "health, no token": 401}
    wrong = {k: v for k, v in results.items() if v != expected[k]}
    if wrong:
        raise Fail("with a token set: %s (expected %s)"
                   % (wrong, {k: expected[k] for k in wrong}))
    status, answer = send("/api/config?key=http.auth_token", bearer,
                          method="GET", data=None)
    if status != 200 or answer.get("value") != "***":
        raise Fail("the config API showed the token instead of masking it: "
                   "%s %s" % (status, answer))
    h.expect_error("Rejected unauthenticated")
    h.expect_error("Config API refused reserved settings")
    return "reserved settings refused (403, nothing written); token: 401 " \
           "without it, 200 with header or ?token=, masked when read"


def check_heading_bookmarks(h):
    """#2644: navigation's _mcp_ bookmarks obey writer.nav.heading_bookmarks.

    For each value, navigate a saved document, then save it again and look
    inside the file. Navigation must never mark the document modified, and
    only `keep` may leave _mcp_ bookmarks in content.xml.
    """
    base = "http://localhost:%d" % h.port
    html = "<h1>One</h1><p>a</p><h2>Two</h2><p>b</p><h1>Three</h1><p>c</p>"

    def set_mode(value):
        req = urllib.request.Request(
            base + "/api/config", method="POST",
            data=json.dumps({"writer.nav.heading_bookmarks": value}).encode())
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=30) as r:
            if r.status != 200:
                raise Fail("setting heading_bookmarks returned %s" % r.status)

    def bookmarks(tree):
        return [c.get("bookmark") for c in tree.get("children", [])]

    seen = {}
    try:
        for mode in ("strip_on_save", "keep", "off"):
            set_mode(mode)
            path = h.doc("bookmarks_%s.odt" % mode)
            h.reset()
            h.call("doc_create", doc_type="writer", path=path)
            h.call("text_apply_range", target="full", content=html)
            h.call("doc_save")
            if h.call("doc_info").get("is_modified"):
                raise Fail("%s: document still modified right after saving"
                           % mode)
            first = bookmarks(h.call("nav_tree"))
            if h.call("doc_info").get("is_modified"):
                raise Fail("%s: navigating marked the document modified"
                           % mode)
            if mode == "off":
                if any(first):
                    raise Fail("off: nav_tree created bookmarks %s" % first)
            elif not all(first):
                raise Fail("%s: headings got no bookmark: %s" % (mode, first))
            h.call("text_insert", paragraph_index=1, text="edit")
            h.call("doc_save")
            with zipfile.ZipFile(path) as z:
                in_file = z.read("content.xml").decode("utf-8", "replace") \
                    .count('text:name="_mcp_')
            after = bookmarks(h.call("nav_tree"))
            if h.call("doc_info").get("is_modified"):
                raise Fail("%s: document modified after save + navigation"
                           % mode)
            if mode != "off" and after != first:
                raise Fail("%s: bookmark names changed across a save: %s -> %s"
                           % (mode, first, after))
            h.call("doc_close", save=False)
            want_in_file = 3 if mode == "keep" else 0
            if in_file != want_in_file:
                raise Fail("%s: %d _mcp_ bookmark(s) in the saved file, "
                           "expected %d" % (mode, in_file, want_in_file))
            seen[mode] = in_file
    finally:
        set_mode("strip_on_save")
    return "in file: %s; never modified, names stable across saves" % seen


def check_calc_sheet_targets(h):
    """Writes and charts go where the caller said (#31, #32, #33).

    #33: a prefix that disagrees with sheet_name is refused on the write
    paths too, an unknown sheet lists the real ones, and a single-cell read
    echoes a clean address. #31: a chart lands on the active sheet (or
    sheet_name), whatever sheet its data is on. #32: charts on two sheets get
    distinct names instead of an empty error.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_sheet", action="create", sheet_name="Summary")
    h.call("calc_sheet", action="create", sheet_name="Data Sheet")
    h.call("calc_write_range", start_cell="'Data Sheet'.A1",
           values=[["a", 1], ["b", 2], ["c", 3]])

    clash = h.call("calc_write_range", start_cell="Summary.B4",
                   values=[["CONFLICT"]], sheet_name="Data Sheet")
    if clash.get("status") == "ok":
        raise Fail("#33: calc_write_range accepted a prefix that disagrees "
                   "with sheet_name")
    for sheet in ("Summary", "Data Sheet"):
        got = h.call("calc_read_range", range_name="'%s'.B4" % sheet)
        if got["result"][0][0].get("value"):
            raise Fail("#33: the refused write still landed on %s" % sheet)
    note = h.call("calc_comment", action="add", cell="Summary.C2",
                  text="conflict", sheet_name="Data Sheet")
    if note.get("status") == "ok":
        raise Fail("#33: calc_comment accepted a prefix that disagrees with "
                   "sheet_name")
    if not note.get("message"):
        raise Fail("#33: calc_comment's error has no message (only error): "
                   "%s" % note)
    missing = h.call("calc_write_range", start_cell="Nope.A1", values=[["x"]])
    if "Available" not in json.dumps(missing):
        raise Fail("#33: an unknown sheet on write does not list the sheets: "
                   "%s" % missing)
    addr = h.call("calc_read_range", range_name="'Data Sheet'.B2")
    if addr["result"][0][0].get("address") != "B2":
        raise Fail("#33: single-cell read echoes %r, expected 'B2'"
                   % addr["result"][0][0].get("address"))

    h.call("calc_sheet", action="switch", sheet_name="Summary")
    first = h.call("calc_chart", action="create", chart_type="bar",
                   data_range="'Data Sheet'.A1:B3", position="D1")
    if first.get("status") != "ok":
        raise Fail("#31: cross-sheet chart failed: %s" % first)

    def names(sheet):
        listed = h.call("calc_chart", action="list", sheet_name=sheet)
        return [c["name"] for c in listed.get("charts", [])]

    if names("Summary") != [first.get("chart_name")] or names("Data Sheet"):
        raise Fail("#31: chart over 'Data Sheet' data should be on the active "
                   "sheet Summary only; got Summary=%s, Data Sheet=%s"
                   % (names("Summary"), names("Data Sheet")))

    second = h.call("calc_chart", action="create", chart_type="line",
                    data_range="A1:B3", sheet_name="Data Sheet")
    if second.get("status") != "ok":
        raise Fail("#32: a chart on a second sheet failed: %s" % second)
    if second.get("chart_name") == first.get("chart_name"):
        raise Fail("#32: both charts are named %s" % first.get("chart_name"))
    if names("Data Sheet") != [second.get("chart_name")]:
        raise Fail("#31: sheet_name did not place the chart: Data Sheet=%s"
                   % names("Data Sheet"))
    # A freed name is used again (GitHub #32 follow-up): the lowest free
    # number, not one past the count.
    h.call("calc_chart", action="delete", chart_name=first.get("chart_name"),
           sheet_name="Summary")
    third = h.call("calc_chart", action="create", chart_type="bar",
                   data_range="'Data Sheet'.A1:B3", sheet_name="Summary")
    if third.get("chart_name") != first.get("chart_name"):
        raise Fail("#32: the freed name %s was not reused (got %s)"
                   % (first.get("chart_name"), third.get("chart_name")))
    h.expect_error("No sheet named 'Nope'")
    return ("conflicts refused with a message, sheets listed, clean "
            "address; charts on the sheet asked for, names %s/%s, freed "
            "name reused"
            % (first.get("chart_name"), second.get("chart_name")))


def check_close_reports_truth(h):
    """doc_close closes the document it is aimed at, and says which (#36).

    Aimed at a document that is not the active one, it must close that one
    and leave the active one open; and it must never report ok for a
    document it did not close.
    """
    a, b = h.doc("close_a.odt"), h.doc("close_b.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=a)
    h.call("doc_create", doc_type="writer", path=b)
    h.call("doc_open", file_path=a)                  # A active, B behind

    closed = h.call("doc_close", _document="path:%s" % b)
    if closed.get("status") != "ok":
        raise Fail("closing B failed: %s" % closed)
    closed_url = (closed.get("closed") or {}).get("url") or ""
    if not closed_url.endswith("close_b.odt"):
        raise Fail("doc_close does not say it closed B: %s" % closed)
    urls = [d.get("url") or "" for d in
            h.call("doc_list_open").get("documents", [])]
    if any(u.endswith("close_b.odt") for u in urls):
        raise Fail("B is still open after doc_close reported closing it")
    if not any(u.endswith("close_a.odt") for u in urls):
        raise Fail("doc_close aimed at B closed A instead: open=%s" % urls)

    again = h.call("doc_close", _document="path:%s" % b)
    if again.get("status") == "ok":
        raise Fail("closing an already closed document reported ok: %s"
                   % again)
    return "closed the document aimed at, said so, refused a second close"


def check_heading_content_duplicates(h):
    """nav_heading_content reads the heading asked for, not its namesake.

    It used to walk to the heading by path and then look its title up again,
    so the second "Notes" section returned the first one's text (#2626).
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<h1>Chapter 1</h1><h2>Notes</h2><p>first notes</p>"
        "<h1>Chapter 2</h1><h2>Notes</h2><p>second notes</p>"))
    out = h.call("nav_outline").get("outline", [])
    try:
        second = out[1]["children"][0]
    except (IndexError, KeyError):
        raise Fail("unexpected outline: %s" % out)
    if second.get("path") != "2.1" or second.get("para_index") is None:
        raise Fail("nav_outline gives no usable path/para_index: %s" % second)
    got = h.call("nav_heading_content", heading_path=second["path"])
    text = " ".join(got.get("paragraphs", []))
    if "second notes" not in text or "first notes" in text:
        raise Fail("path %s returned %r — the other 'Notes' section"
                   % (second["path"], text))
    amb = h.call("nav_heading_content", heading_path="Notes")
    if amb.get("status") == "ok" or "2.1" not in json.dumps(amb):
        raise Fail("an ambiguous title should list the paths: %s" % amb)
    return "path 2.1 reads the second 'Notes'; ambiguous title lists paths"


def check_caches_follow_the_document(h):
    """Caches serve the right document and see edits made outside Nelson.

    The paragraph cache was keyed by the id() of pyuno proxies, which
    Python reuses, and no change ever reached the heading-tree and
    search-index caches (#2642). Churn through documents, then check a
    fresh one is read correctly, and that an edit made over UNO — as the
    user would in the GUI — shows up in nav_tree and the full-text index.
    """
    h.reset()
    for i in range(30):
        h.call("doc_create", doc_type="writer")
        h.call("text_insert", paragraph_index=0, text="churn %d decoy" % i)
        h.call("text_search", pattern="decoy")
        h.call("doc_close")
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>needle one</p><p>hay</p><p>needle two</p>")
    found = h.call("text_search", pattern="needle").get("count")
    if found != 2:
        raise Fail("after 30 open/close cycles, text_search counts %r "
                   "'needle', expected 2" % found)
    if h.call("text_search", pattern="decoy").get("count"):
        raise Fail("text_search found a closed document's text")

    path = h.doc("outside_edit.odt")
    h.call("doc_create", doc_type="writer", path=path)
    h.call("text_apply_range", target="full",
           content="<h1>Inside</h1><p>written by a tool</p>")
    h.call("doc_save")
    before = [c.get("text") for c in h.call("nav_tree").get("children", [])]
    h.call("text_search_fulltext", query="written")         # build the index
    if not h.uno_append_heading("outside_edit.odt", "Outsider Zebra"):
        return "SKIPPED — uno module unavailable for the out-of-band edit"
    after = [c.get("text") for c in h.call("nav_tree").get("children", [])]
    if "Outsider Zebra" not in [(t or "").strip() for t in after]:
        raise Fail("nav_tree still serves the tree from before an outside "
                   "edit: before %s, after %s" % (before, after))
    hits = h.call("text_search_fulltext", query="zebra").get("total_found")
    if not hits:
        raise Fail("the full-text index missed an edit made outside Nelson")
    return "30 doc churn: counts right; outside edit seen by nav_tree and index"


def check_search_reports_styles(h):
    """Search and read say which style a paragraph has, and filter on it.

    A table of contents repeats every chapter title in body text: without
    the style an agent cannot tell the entry from the heading, and restyles
    both (#2642).
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>CHAPTER 1. Loomings.</p><p>CHAPTER 2. The Carpet-Bag.</p>"
        "<h1>CHAPTER 1. Loomings.</h1><p>Call me Ishmael.</p>"
        "<h1>CHAPTER 2. The Carpet-Bag.</h1><p>I stuffed a shirt.</p>"))
    hits = h.call("text_search", pattern="CHAPTER [0-9]+\\.", regex=True,
                  max_results=10).get("matches", [])
    styles = sorted({m.get("style") or "" for m in hits})
    if len(hits) != 4 or len(styles) != 2 or not all(styles):
        raise Fail("expected 4 matches in 2 named styles, got %s"
                   % [(m.get("paragraph_index"), m.get("style")) for m in hits])
    heading = next(st for st in styles if "1" in st)
    toc = next(st for st in styles if st != heading)
    only = h.call("text_search", pattern="CHAPTER", style=heading.lower())
    if only.get("count") != 2 or any(m.get("style") != heading
                                     for m in only.get("matches", [])):
        raise Fail("style=%r did not keep just the headings: %s"
                   % (heading, only))
    skip = h.call("text_search", pattern="CHAPTER", exclude_style=toc)
    if skip.get("count") != 2:
        raise Fail("exclude_style=%r left %s matches" % (toc, skip.get("count")))
    read = h.call("text_read", start_index=2, count=1).get("paragraphs", [])
    if not read or read[0].get("style") != heading:
        raise Fail("text_read does not report the style: %s" % read)
    return "styles %s told apart; style and exclude_style filter" % styles


def check_style_set(h):
    """style_set changes a style, reports before/after, and it is saved (#2647).

    "Change the font of the body text" had no tool at all: styles were
    read-only.
    """
    path = h.doc("styled.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.call("text_apply_range", target="full",
           content="<h1>Title</h1><p>Body text to restyle.</p>")
    body = h.call("text_read", start_index=1, count=1)["paragraphs"][0]
    style = body.get("style")
    changed = h.call("style_set", style_name=style, properties={
        "font_name": "Liberation Serif", "font_size": 13, "bold": True,
        "align": "justify", "space_after": 3})
    if changed.get("status") != "ok":
        raise Fail("style_set on %r failed: %s" % (style, changed))
    after = changed.get("after", {})
    want = {"font_name": "Liberation Serif", "font_size": 13.0, "bold": True,
            "align": "justify", "space_after": 3.0}
    if after != want:
        raise Fail("style_set after=%s, expected %s" % (after, want))
    info = h.call("style_info", style_name=style, family="ParagraphStyles")
    if info.get("CharFontName") != "Liberation Serif":
        raise Fail("style_info does not see the new font: %s" % info)
    h.call("doc_save")
    with zipfile.ZipFile(path) as z:
        styles_xml = z.read("styles.xml").decode("utf-8", "replace")
    if 'style:font-name="Liberation Serif"' not in styles_xml:
        raise Fail("the saved styles.xml does not carry the new font")

    bad = h.call("style_set", style_name=style, properties={"align": "middle"})
    if bad.get("status") == "ok" or "left" not in json.dumps(bad):
        raise Fail("an invalid value was not refused with the choices: %s"
                   % bad)
    missing = h.call("style_set", style_name="Text bodyy",
                     properties={"bold": True})
    if missing.get("code") != "style_not_found" or not missing.get("similar"):
        raise Fail("a misspelt style gave no suggestion: %s" % missing)
    odd = h.call("style_set", style_name=style,
                 properties={"font_name": "No Such Font Nelson"})
    if odd.get("status") != "ok":
        raise Fail("an unknown font was refused instead of warned: %s" % odd)
    warned = "warning" in odd
    return "%r restyled and saved; bad value and misspelt name refused; " \
           "unknown font %s" % (style, "warned" if warned
                                else "not warned (font list unavailable)")


def _texts(h):
    read = h.call("text_read", start_index=0, count=20)
    return [p.get("text", "") for p in read.get("paragraphs") or []]


def check_insert_makes_paragraphs(h):
    """#46: text_insert before/after creates a paragraph, not a line break."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>Alpha.</p><p>Beta.</p><p>Gamma.</p>")
    h.call("text_insert", paragraph_index=1, text="Before.",
           position="before")
    h.call("text_insert", paragraph_index=2, text="After.",
           position="after", style="Heading 2")
    got = _texts(h)
    want = ["Alpha.", "Before.", "Beta.", "After.", "Gamma."]
    if got[:5] != want:
        raise Fail("paragraphs are %r, expected %r" % (got, want))
    styled = h.call("text_read", start_index=3, count=1)["paragraphs"][0]
    if "Heading 2" not in (styled.get("style") or ""):
        raise Fail("style went to the wrong paragraph: %r" % styled)
    return "before and after each made a paragraph; style on the new one"


def check_undo_after_edits(h):
    """#47: doc_undo undoes one Nelson call, doc_redo brings it back."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>Alpha.</p><p>Beta.</p><p>Gamma.</p>")
    before = _texts(h)
    h.call("text_insert", paragraph_index=1, text="NEW.", position="before")
    if _texts(h) == before:
        raise Fail("text_insert changed nothing")
    undo = h.call("doc_undo")
    if undo.get("undone") != 1:
        raise Fail("doc_undo undid nothing: %s" % undo)
    if _texts(h) != before:
        raise Fail("after doc_undo the text is %r, expected %r"
                   % (_texts(h), before))
    redo = h.call("doc_redo")
    if redo.get("redone") != 1 or "NEW." not in _texts(h):
        raise Fail("doc_redo did not bring the edit back: %s" % redo)
    h.call("doc_undo")
    h.call("text_replace", search="Beta", replace="Delta",
           case_sensitive=True, replace_all=False)
    h.call("doc_undo")
    if _texts(h) != before:
        raise Fail("text_replace was not undone: %r" % _texts(h))
    return "insert undone and redone, replace undone, one step per call"


def check_read_with_tracked_changes(h):
    """#48: text_read does not run deleted and inserted text together."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>Alpha paragraph.</p><p>Beta paragraph.</p>")
    h.call("change_set", enabled=True)
    h.call("text_replace", search="Beta", replace="Delta",
           case_sensitive=True, replace_all=False)
    seen = {}
    try:
        for view in ("accepted", "original", "marked"):
            h.set_config("writer.tracked_changes_view", view)
            read = h.call("text_read", start_index=0, count=2)
            para = read["paragraphs"][1]
            if not para.get("tracked_changes") \
                    or read.get("tracked_changes_view") != view:
                raise Fail("%s: change not flagged: %s" % (view, read))
            seen[view] = para["text"]
    finally:
        h.set_config("writer.tracked_changes_view", "accepted")
        h.call("change_set", enabled=False)
    want = {"accepted": "Delta paragraph.", "original": "Beta paragraph.",
            "marked": "<ins>Delta</ins><del>Beta</del> paragraph."}
    if seen != want:
        raise Fail("text_read gave %s, expected %s" % (seen, want))
    return "accepted, original and marked each read right"


def check_irregular_table(h):
    """#45: a merged first row does not hide the other columns."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<table><tr><td colspan='2'>Header</td></tr>"
        "<tr><td>Q1</td><td>A1</td></tr>"
        "<tr><td>Q2</td><td>A2</td></tr></table>"))
    listed = h.call("table_list")
    if not listed.get("tables"):
        raise Fail("no table was created: %s" % listed)
    name = listed["tables"][0]["name"]
    read = h.call("table_list", table_name=name)
    if read.get("data") != [["Header"], ["Q1", "A1"], ["Q2", "A2"]]:
        raise Fail("table read as %s" % read)
    if not read.get("irregular") or read.get("cols") != 2:
        raise Fail("irregular table not flagged as such: %s" % read)
    wrote = h.call("table_write_row", table_name=name, row=2,
                   values=["Q2", "changed"])
    again = h.call("table_list", table_name=name)["data"]
    if wrote.get("cells_written") != 2 or again[2] != ["Q2", "changed"]:
        raise Fail("table_write_row missed the second cell: %s, %s"
                   % (wrote, again))
    return "merged header row, both columns read and written, flagged"


def check_formulas_are_read(h):
    """#49: an equation-only paragraph is not read as empty."""
    path = h.doc("formulas.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.call("text_apply_range", target="full",
           content="<p>Before.</p><p>After.</p>")
    h.call("doc_save")
    added = h.uno_run(
        "e=desktop.getComponents().createEnumeration()\n"
        "while e.hasMoreElements():\n"
        "    doc=e.nextElement()\n"
        "    if not doc.getURL().endswith('formulas.odt'): continue\n"
        "    t=doc.getText(); p=t.createEnumeration().nextElement()\n"
        "    cur=t.createTextCursorByRange(p.getEnd())\n"
        "    t.insertControlCharacter(cur, 0, False)\n"
        "    o=doc.createInstance('com.sun.star.text.TextEmbeddedObject')\n"
        "    o.setPropertyValue('CLSID', "
        "'078B7ABA-54FC-457F-8551-6147e776a997')\n"
        "    o.setPropertyValue('AnchorType', uno.Enum("
        "'com.sun.star.text.TextContentAnchorType', 'AS_CHARACTER'))\n"
        "    t.insertTextContent(cur, o, False)\n"
        "    o.getEmbeddedObject().setPropertyValue('Formula', "
        "'{a} over {b}')\n"
        "    print(json.dumps(o.getName())); break\n")
    if not added:
        raise Fail("could not insert a formula over UNO: %s"
                   % h.uno_last_error)
    read = h.call("text_read", start_index=0, count=3)["paragraphs"]
    texts = [p.get("text") for p in read]
    if texts != ["Before.", "[equation: {a} over {b}]", "After."]:
        raise Fail("text_read gave %r" % texts)
    if read[1].get("equations") != [{"name": added,
                                     "formula": "{a} over {b}"}]:
        raise Fail("equation not listed: %s" % read[1])
    return "equation-only paragraph reads as its StarMath source, listed"


def check_equation_tools(h):
    """#49: equations listed, changed, inserted, deleted, kept safe."""
    path = h.doc("equations.docx")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>Alpha.</p><p>Beta x is</p><p>Gamma.</p>")
    block = h.call("equation_insert", formula="{a} over {b}",
                   paragraph_index=0, display="block", position="after")
    inline = h.call("equation_insert", formula="x^2", paragraph_index=2,
                    display="inline")
    h.call("table_create", rows=1, cols=2, paragraph_index=3,
           position="after")
    table = h.call("table_list")["tables"][0]["name"]
    cell = h.call("equation_insert", formula="sqrt{2}", table_name=table,
                  cell="B1")
    for r in (block, inline, cell):
        if r.get("status") != "ok":
            raise Fail("equation_insert failed: %s" % r)
    listed = h.call("equation_list")
    where = {e["name"]: e for e in listed.get("equations", [])}
    if listed.get("count") != 3:
        raise Fail("equation_list: %s" % listed)
    b, i, c = where[block["name"]], where[inline["name"]], where[cell["name"]]
    if (b.get("paragraph_index"), b.get("inline")) != (1, False) \
            or (i.get("paragraph_index"), i.get("inline")) != (2, True) \
            or (c.get("table"), c.get("cell")) != (table, "B1"):
        raise Fail("locations wrong: %s" % listed)
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=3)["paragraphs"]]
    if text[1:] != ["[equation: {a} over {b}]", "Beta x is[equation: x^2]"]:
        raise Fail("text_read: %r" % text)

    refused = h.call("text_set", paragraph_index=1, text=text[1])
    if refused.get("code") != "paragraph_has_equations":
        raise Fail("text_set over an equation was not refused: %s" % refused)

    changed = h.call("equation_set", name=block["name"],
                     formula="{c} over {d}")
    if changed.get("status") != "ok" or changed.get("mode") != "replace":
        raise Fail("equation_set: %s" % changed)
    now = {e["name"]: e["formula"] for e in
           h.call("equation_list")["equations"]}
    if now.get(block["name"]) != "{c} over {d}" or len(now) != 3:
        raise Fail("after equation_set the name or source is off: %s" % now)
    h.call("doc_undo")
    now = {e["name"]: e["formula"] for e in
           h.call("equation_list")["equations"]}
    if now.get(block["name"]) != "{a} over {b}" or len(now) != 3:
        raise Fail("doc_undo did not bring the old equation back: %s" % now)

    bad = h.call("equation_set", name=block["name"], formula="{a over")
    if "syntax" not in (bad.get("warning") or ""):
        raise Fail("a broken formula gave no warning: %s" % bad)
    h.call("doc_undo")

    gone = h.call("text_delete", paragraph_index=2)
    if gone.get("equations_removed") != [inline["name"]]:
        raise Fail("text_delete did not report the equation: %s" % gone)
    h.call("doc_undo")

    deleted = h.call("equation_delete", name=block["name"])
    if not deleted.get("removed_paragraph"):
        raise Fail("equation_delete left its empty paragraph: %s" % deleted)
    if h.call("equation_list")["count"] != 2:
        raise Fail("equation_delete did not delete")

    h.set_config("writer.equation_update", "in_place")
    try:
        quick = h.call("equation_set", name=inline["name"], formula="y^3")
        if quick.get("undo") is not False or "doc_undo" not in \
                (quick.get("warning") or ""):
            raise Fail("in_place mode not reported: %s" % quick)
    finally:
        h.set_config("writer.equation_update", "replace")

    h.call("doc_save", path=path)
    h.call("doc_close", save=False)
    h.call("doc_open", file_path=path)
    # LibreOffice normalizes the source on DOCX export (y^3 -> {y}^{3}).
    back = {re.sub(r"[{}\s]", "", e["formula"]) for e in
            h.call("equation_list")["equations"]}
    if back != {"y^3", "sqrt2"}:
        raise Fail("after a DOCX round trip: %s" % back)
    return ("insert (block, inline, cell), list with locations, set undone "
            "in one step, syntax warned, rewrite refused, removal reported, "
            "delete, in_place, DOCX round trip")


def check_reads_agree(h):
    """Every read shows tracked changes and equations as text_read does."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<h1>Intro Beta</h1><p>Beta paragraph.</p><p>Gamma.</p>"
        "<h1>Second</h1><p>where x is</p>"))
    h.call("equation_insert", formula="{a} over {b}", paragraph_index=2,
           display="block", position="after")
    h.call("equation_insert", formula="x^2", paragraph_index=5,
           display="inline")
    h.call("change_set", enabled=True)
    h.call("text_replace", search="Beta", replace="Delta",
           case_sensitive=True, replace_all=True)
    h.call("change_set", enabled=False)
    problems = []

    titles = [n["title"] for n in h.call("nav_outline")["outline"]]
    if titles != ["Intro Delta", "Second"]:
        problems.append("nav_outline titles %r" % titles)
    content = h.call("nav_heading_content", heading_path="1")
    if content.get("heading_title") != "Intro Delta" \
            or content.get("paragraphs", [])[:3] != [
                "Delta paragraph.", "Gamma.", "[equation: {a} over {b}]"]:
        problems.append("nav_heading_content %s" % content)
    tree = h.call("nav_tree", content_strategy="full")["children"]
    bodies = [n.get("body_text", "") for n in tree]
    if "BetaDelta" in "".join(bodies) or "[equation: x^2]" not in bodies[-1]:
        problems.append("nav_tree bodies %r" % bodies)

    if h.call("text_search", pattern="Beta", backend="direct",
              case_sensitive=True).get("count") != 0:
        problems.append("text_search finds deleted text")
    found = h.call("text_find", search="Beta")["ranges"]
    if len(found) != 2 or not all(r.get("in_deletion") for r in found):
        problems.append("text_find Beta not flagged: %s" % found)
    if any(r.get("in_deletion") for r in
           h.call("text_find", search="Delta")["ranges"]):
        problems.append("text_find flags inserted text")

    for fmt in ("markdown", "html"):
        text = h.call("text_get_range", scope="full", format=fmt)["content"]
        if "data:image" in text or "[equation: {a} over {b}]" not in text \
                or "[equation: x^2]" not in text:
            problems.append("text_get_range %s: %r" % (fmt, text[:300]))
    if problems:
        raise Fail("; ".join(problems))
    return ("outline, heading content, tree, search, find and get_range "
            "agree with text_read")


def check_ranges_follow_text_find(h):
    """Range reads and writes land where text_find says (known-issues.md).

    Offsets count table text and tracked deletions but not equations, and
    goRight counted equations: every range after one drifted. The range
    export also rebuilt plain text and lost equations and changes.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>Intro text.</p>"
        "<table><tr><td>T1</td><td>T2</td></tr></table>"
        "<p>where x is</p><h2>Summary</h2><p>Beta closes it.</p>"))
    h.call("equation_insert", formula="x^2", paragraph_index=2,
           display="inline")
    h.call("change_set", enabled=True)
    h.call("text_replace", search="Beta", replace="Delta",
           case_sensitive=True, replace_all=False)
    h.call("change_set", enabled=False)
    problems = []

    found = h.call("text_find", search="Summary")["ranges"][0]
    part = h.call("text_get_range", scope="range", format="markdown",
                  start=found["start"], end=found["end"])["content"]
    if "Summary" not in part or "where" in part:
        problems.append("range after an equation read %r" % part)

    start = h.call("text_find", search="where")["ranges"][0]["start"]
    end = h.call("text_find", search="closes")["ranges"][0]["end"]
    part = h.call("text_get_range", scope="range", format="markdown",
                  start=start, end=end)["content"]
    for want in ("[equation: x^2]", "<del", "<ins"):
        if want not in part:
            problems.append("range lost %r: %r" % (want, part[:300]))
    if not re.search(r"^## .*Summary", part, re.M):
        problems.append("range lost the heading: %r" % part[:300])
    if "Intro" in part or "data:image" in part:
        problems.append("range read too much: %r" % part[:300])

    hit = h.call("text_find", search="closes")["ranges"][0]
    h.call("text_apply_range", target="range", start=hit["start"],
           end=hit["end"], content="ends")
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=8)["paragraphs"]]
    if not any(t.endswith("ends it.") for t in text) \
            or any("closes" in t for t in text):
        problems.append("range write missed its target: %r" % text)
    if h.call("equation_list")["count"] != 1:
        problems.append("range write removed the equation")
    if problems:
        raise Fail("; ".join(problems))
    return ("range read and write land on text_find offsets past a table, "
            "an equation and a tracked change; range keeps equations and "
            "changes")


def check_replace_all_once(h):
    """Replace-all replaces each match once (GitHub #51).

    It searched again from the top after every replacement: with recording
    on, the deleted text stays and was found again, and a replacement that
    contains the search text was found again too, up to 200 times.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html",
           content="<p>a cat sat</p><p>the cat ran</p>")
    problems = []

    h.call("change_set", enabled=True)
    r = h.call("text_apply_range", target="search", search="cat",
               content="dog", all_matches=True)
    h.call("change_set", enabled=False)
    if "Replaced 2 " not in r.get("message", ""):
        problems.append("tracked replace-all answered %s" % r)
    changes = h.uno_run(
        "doc=desktop.getCurrentComponent()\n"
        "e=doc.getRedlines().createEnumeration();n=0\n"
        "while e.hasMoreElements():\n"
        "    e.nextElement();n+=1\n"
        "print(json.dumps(n))")
    if changes is None or changes > 4:
        problems.append("tracked replace-all made %s changes for 2 words"
                        % changes)
    h.call("change_accept_all")
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=4)["paragraphs"]]
    if text[:2] != ["a dog sat", "the dog ran"]:
        problems.append("tracked replace-all left %r" % text)

    r = h.call("text_apply_range", target="search", search="dog",
               content="dogs", all_matches=True)
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=4)["paragraphs"]]
    if "Replaced 2 " not in r.get("message", "") \
            or text[:2] != ["a dogs sat", "the dogs ran"]:
        problems.append("replacing dog with dogs: %s, %r" % (r, text))

    # A range taken before an edit is stale after it: expect= refuses it.
    hit = h.call("text_find", search="ran")["ranges"][0]
    h.call("text_insert", paragraph_index=0, position="before",
           text="Intro")
    stale = h.call("text_apply_range", target="range", start=hit["start"],
                   end=hit["end"], content="sat", expect=hit["text"])
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=4)["paragraphs"]]
    if stale.get("code") != "range_mismatch" \
            or text[:3] != ["Intro", "a dogs sat", "the dogs ran"]:
        problems.append("stale range with expect: %s, %r" % (stale, text))
    hit = h.call("text_find", search="ran")["ranges"][0]
    fresh = h.call("text_apply_range", target="range", start=hit["start"],
                   end=hit["end"], content="sat", expect=hit["text"])
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=4)["paragraphs"]]
    if fresh.get("status") != "ok" or text[2] != "the dogs sat":
        problems.append("fresh range with expect: %s, %r" % (fresh, text))

    # Text deleted under recording is left alone, and the answer says so.
    h.call("change_accept_all")
    h.call("change_set", enabled=True)
    h.call("text_apply_range", target="search", search="Intro",
           content="Preface")
    again = h.call("text_apply_range", target="search", search="Intro",
                   content="Foreword", all_matches=True)
    h.call("change_set", enabled=False)
    if "Replaced 0 " not in again.get("message", "") \
            or "tracked deletions" not in again.get("message", ""):
        problems.append("replace in deleted text answered %s" % again)
    if problems:
        raise Fail("; ".join(problems))
    return ("replace-all replaces each match once, with recording on and "
            "when the new text contains the old; expect= refuses a stale "
            "range")


def check_ranges_in_table_cells(h):
    """text_find offsets inside table cells work as ranges (#51 follow-up).

    A match in a cell was measured from the start of the cell, so its
    offsets pointed somewhere near the top of the body. The fixture has a
    merged row, a split cell (its covered places read as empty
    paragraphs) and a table nested in a cell.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    built = h.uno_run(
        "from com.sun.star.text.ControlCharacter import PARAGRAPH_BREAK\n"
        "doc=desktop.getCurrentComponent();text=doc.getText()\n"
        "cur=text.createTextCursor()\n"
        "text.insertString(cur,'Before',False)\n"
        "text.insertControlCharacter(cur,PARAGRAPH_BREAK,False)\n"
        "t=doc.createInstance('com.sun.star.text.TextTable');t.initialize(2,3)\n"
        "text.insertTextContent(cur,t,False)\n"
        "text.insertString(text.getEnd(),'After alpha',False)\n"
        "for n in t.getCellNames():\n"
        "    t.getCellByName(n).setString('cell '+n.lower())\n"
        "tc=t.createCursorByCellName('A2');tc.gotoCellByName('B2',True)\n"
        "tc.mergeRange()\n"
        "t.createCursorByCellName('C1').splitRange(1,True)\n"
        "for n in t.getCellNames():\n"
        "    if not t.getCellByName(n).getString():\n"
        "        t.getCellByName(n).setString('split alpha')\n"
        "a1=t.getCellByName('A1');ac=a1.createTextCursor();ac.gotoEnd(False)\n"
        "a1.insertControlCharacter(ac,PARAGRAPH_BREAK,False)\n"
        "nt=doc.createInstance('com.sun.star.text.TextTable');nt.initialize(1,2)\n"
        "a1.insertTextContent(ac,nt,False)\n"
        "nt.getCellByName('B1').setString('nested alpha')\n"
        "print(json.dumps({'outer':t.getName(),'inner':nt.getName()}))")
    if built is None:
        raise Fail("UNO fixture failed: %s" % h.uno_last_error)
    problems = []

    found = h.call("text_find", search="alpha")
    hits = found.get("ranges") or []
    want = ["nested alpha", "split alpha", "After alpha"]
    if len(hits) != 3:
        raise Fail("text_find alpha found %s" % hits)
    for hit, whole in zip(hits, want):
        # Write "ALPHA" over each match, checking the text first.
        r = h.call("text_apply_range", target="range", start=hit["start"],
                   end=hit["end"], content="ALPHA", expect="alpha")
        if r.get("status") != "ok":
            problems.append("range write at %s (%s) answered %s"
                            % (hit, whole, r))
    if hits[0].get("table") != built["inner"] or \
            hits[1].get("table") != built["outer"] or "table" in hits[2]:
        problems.append("table and cell not reported: %s" % hits)

    truth = h.uno_run(
        "doc=desktop.getCurrentComponent()\n"
        "k=doc.getText().createTextCursor();k.gotoStart(False);k.gotoEnd(True)\n"
        "print(json.dumps(k.getString()))")
    if truth is None:
        raise Fail("UNO probe failed: %s" % h.uno_last_error)
    for whole in want:
        upper = whole.replace("alpha", "ALPHA")
        if upper not in truth:
            problems.append("%r was not rewritten: %r" % (whole, truth))
    if "alpha" in truth:
        problems.append("a write landed elsewhere: %r" % truth)
    for word in ("cell a1", "cell b1", "cell c1", "cell a2", "Before"):
        if word not in truth:
            problems.append("%r was damaged: %r" % (word, truth))
    if problems:
        raise Fail("; ".join(problems))
    return ("text_find offsets in a merged, split and nested table cell "
            "write where they point, with table and cell reported")


def check_tables_in_the_body(h):
    """A table's slot in the body is located, paged and refused as text.

    A table has no getStart(): its page fell back to 1, nav_page_objects
    listed it on the wrong page, and a paragraph tool aimed at its slot
    died on a raw UNO traceback. A negative index hit the last paragraph.
    text_find(start=) skipped the match at that very offset.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>Alpha</p><p>Beta</p>"
        "<p style='page-break-before: always'>Second page</p>"
        "<table><tr><td>T1</td><td>T2</td></tr></table>"
        "<p>where x is</p><p>Gamma Gamma</p>"))
    h.call("equation_insert", formula="x^2", paragraph_index=3,
           display="inline")
    problems = []

    # Out of band: the table's page, and its body slot, from UNO. The probe
    # leaves the view cursor in cell A1 on purpose: a user's cursor sitting
    # in a table made every tool that saves the cursor fail.
    truth = h.uno_run(
        "doc=desktop.getCurrentComponent()\n"
        "t=doc.getTextTables().getByIndex(0)\n"
        "vc=doc.getCurrentController().getViewCursor()\n"
        "vc.gotoRange(t.getCellByName('A1').getStart(),False)\n"
        "e=doc.getText().createEnumeration();i=0\n"
        "while e.hasMoreElements():\n"
        "    if e.nextElement().supportsService('com.sun.star.text.TextTable'):\n"
        "        break\n"
        "    i+=1\n"
        "print(json.dumps({'page':vc.getPage(),'index':i,'name':t.getName()}))")
    if truth is None:
        raise Fail("UNO probe failed: %s" % h.uno_last_error)
    if truth["page"] != 2:
        raise Fail("fixture: the table should be on page 2: %s" % truth)
    idx = truth["index"]

    resolved = h.call("nav_resolve", locator="paragraph:%d" % idx)
    if resolved.get("page") != 2:
        problems.append("nav_resolve put the table on page %s"
                        % resolved.get("page"))
    on2 = h.call("nav_page_objects", page=2).get("tables") or []
    on1 = h.call("nav_page_objects", page=1).get("tables") or []
    if truth["name"] not in [t["name"] for t in on2] or on1:
        problems.append("nav_page_objects: page 1 %s, page 2 %s" % (on1, on2))

    hit = h.call("text_set", paragraph_index=idx, text="x")
    if hit.get("code") != "not_a_paragraph":
        problems.append("text_set on the table slot answered %s" % hit)
    last = h.call("text_set", paragraph_index=-1, text="overwritten")
    if last.get("status") != "error":
        problems.append("text_set accepted paragraph_index=-1: %s" % last)
    body = h.uno_run(
        "doc=desktop.getCurrentComponent()\n"
        "print(json.dumps(doc.getText().getString()))")
    if body is None or "overwritten" in body or "Gamma Gamma" not in body:
        problems.append("the body changed: %r" % body)

    # Past a break and an equation, a search from a match's own offset
    # must find that match first.
    second = h.call("text_find", search="Gamma")["ranges"][1]
    again = h.call("text_find", search="Gamma", start=second["start"])
    first = (again.get("ranges") or [{}])[0]
    if first.get("start") != second["start"]:
        problems.append("text_find(start=%d) found %s"
                        % (second["start"], first))
    part = h.call("text_get_range", scope="range", format="markdown",
                  start=second["start"], end=second["end"])["content"]
    if part.strip() != "Gamma":
        problems.append("range at the second Gamma read %r" % part)
    if problems:
        raise Fail("; ".join(problems))
    return ("table paged and listed on page 2, its slot refused as text, "
            "index -1 refused, text_find(start=) keeps its match")


def check_listing_leaves_documents_alone(h):
    """Nelson reads a document without marking it modified or writing to it.

    get_doc_id stored a NelsonDocId property in every document it touched —
    doc_list_open, _resolved, id: addressing — which set the modified flag on
    documents the agent had only listed and left the id in the saved file
    (#2627). The document is opened and checked from outside Nelson.
    """
    path = h.doc("untouched.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.call("text_insert", paragraph_index=0, text="leave me alone")
    h.call("doc_save")
    h.call("doc_close")

    opened = h.uno_run(
        "p=PropertyValue(); p.Name='Hidden'; p.Value=False\n"
        "d=desktop.loadComponentFromURL(%r,'_blank',0,(p,))\n"
        "print(json.dumps(bool(d.isModified())))\n"
        % ("file://" + path))
    if opened is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"

    listed = h.call("doc_list_open").get("documents", [])
    mine = [d for d in listed if (d.get("url") or "").endswith("untouched.odt")]
    if not mine or not mine[0].get("doc_id"):
        raise Fail("doc_list_open does not list the document: %s" % listed)
    doc_id = mine[0]["doc_id"]
    h.call("doc_info", _document="id:%s" % doc_id)
    again = h.call("doc_list_open").get("documents", [])
    if doc_id not in [d.get("doc_id") for d in again]:
        raise Fail("doc_id changed between two doc_list_open calls")

    modified = h.uno_run(
        "e=desktop.getComponents().createEnumeration()\n"
        "out=None\n"
        "while e.hasMoreElements():\n"
        "    d=e.nextElement()\n"
        "    try:\n"
        "        url=d.getURL()\n"
        "    except Exception:\n"
        "        continue\n"                    # Start Center and the like
        "    if url.endswith('untouched.odt'):\n"
        "        out=[bool(d.isModified()), "
        "d.getDocumentProperties().getUserDefinedProperties()"
        ".getPropertySetInfo().hasPropertyByName('NelsonDocId')]\n"
        "print(json.dumps(out))\n")
    if modified is None:
        raise Fail("could not read the document back over UNO: %s"
                   % h.uno_last_error)
    if modified[0]:
        raise Fail("listing and addressing the document marked it modified")
    if modified[1]:
        raise Fail("a NelsonDocId property was written into the document")

    h.call("doc_save", _document="id:%s" % doc_id)
    with zipfile.ZipFile(path) as z:
        meta = z.read("meta.xml").decode("utf-8", "replace")
    if "NelsonDocId" in meta:
        raise Fail("the saved file carries NelsonDocId")
    return "listed, addressed by id and saved: never modified, no NelsonDocId"


def check_reads_are_capped(h):
    """Large reads are capped by the settings and say so (#2628, GH #39).

    writer.max_content_chars and calc.max_rows_display were shown in Options
    and never read: a 60 000-character document came back whole, and a
    spreadsheet read had no limit at all.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    para = "<p>%s</p>" % ("lorem ipsum dolor sit amet " * 4)
    h.call("text_apply_range", target="full", content=para * 600)
    full = h.call("text_get_range", scope="full")
    if not full.get("truncated") or full["length"] > 50000 + 40:
        raise Fail("a ~65 000-character document was not capped at 50 000: "
                   "length %s, truncated %s"
                   % (full.get("length"), full.get("truncated")))
    if full["content"].rstrip().endswith("<p") or not full.get("hint"):
        raise Fail("capped content is cut badly or gives no hint")
    whole = h.call("text_get_range", scope="full", max_chars=200000)
    if whole.get("truncated") or whole["length"] != full.get(
            "content_total_length"):
        raise Fail("max_chars=200000 did not return the whole content: %s"
                   % {k: whole.get(k) for k in ("length", "truncated")})
    h.set_config("writer.max_content_chars", 20000)
    try:
        small = h.call("text_get_range", scope="full")
        if small.get("length", 0) > 20000 + 40:
            raise Fail("changing Max Content Size had no effect: length %s"
                       % small.get("length"))
    finally:
        h.set_config("writer.max_content_chars", 50000)

    h.reset()
    h.call("doc_create", doc_type="calc")
    rows = [["r%d" % i, i] for i in range(1, 1501)]
    h.call("calc_write_range", start_cell="A1", values=rows)
    first = h.call("calc_read_range", range_name="A1:B1500")
    if not first.get("truncated") or len(first["result"]) != 1000:
        raise Fail("1500 rows were not capped at 1000: %s rows, truncated %s"
                   % (len(first.get("result", [])), first.get("truncated")))
    if first.get("next_range") != "A1001:B1500":
        raise Fail("next_range is %r, expected A1001:B1500"
                   % first.get("next_range"))
    rest = h.call("calc_read_range", range_name=first["next_range"])
    got = [[c["value"] for c in row] for row in first["result"] + rest["result"]]
    if rest.get("truncated") or got != [[r[0], float(r[1])] for r in rows]:
        raise Fail("reading next_range did not complete the data exactly")
    h.set_config("calc.max_rows_display", 200)
    try:
        few = h.call("calc_read_range", range_name="A1:B1500")
        if len(few.get("result", [])) != 200:
            raise Fail("changing Max Rows Display had no effect: %s rows"
                       % len(few.get("result", [])))
    finally:
        h.set_config("calc.max_rows_display", 1000)
    return ("Writer capped at 50 000 with hint, max_chars and the setting "
            "apply; Calc 1000 + next_range = all 1500 rows, setting applies")


def check_markdown_exchange(h):
    """Markdown in, Markdown out, and the setting chooses the default (#2650).

    Markdown given to text_apply_range went through the HTML filter and
    landed as literal '#' and '**' (#2635); and the format setting was read
    but never declared, so reads were always HTML.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    md = ("# Quarterly Report\n\nSales reached **4.2 million**.\n\n"
          "## Regions\n\n- North\n- South\n\n"
          "| Region | Sales |\n|---|---|\n| North | 3 |\n| South | 1 |\n")
    applied = h.call("text_apply_range", target="full", content=md)
    if applied.get("status") != "ok":
        raise Fail("text_apply_range refused Markdown: %s" % applied)
    outline = [n.get("title") for n in _flatten_outline(
        h.call("nav_outline").get("outline", []))]
    if outline[:2] != ["Quarterly Report", "Regions"]:
        raise Fail("Markdown headings did not become headings: %s" % outline)
    text = " ".join(p.get("text", "") for p in
                    h.call("text_read", count=20).get("paragraphs", []))
    if "**" in text or "# " in text:
        raise Fail("Markdown syntax landed literally: %r" % text[:200])
    bold = h.uno_run(
        "d=desktop.getCurrentComponent()\n"
        "import json\n"
        "out=None\n"
        "e=d.getText().createEnumeration()\n"
        "while e.hasMoreElements():\n"
        "    p=e.nextElement()\n"
        "    if not p.supportsService('com.sun.star.text.Paragraph'): continue\n"
        "    for r in p.createEnumeration():\n"
        "        if '4.2 million' in r.getString():\n"
        "            out=r.getPropertyValue('CharWeight')\n"
        "print(json.dumps(out))\n")
    if bold is not None and bold < 150:
        raise Fail("**4.2 million** is not bold (CharWeight %s)" % bold)
    tables = h.call("table_list").get("tables") or []

    as_md = h.call("text_get_range", scope="full", format="markdown")
    as_html = h.call("text_get_range", scope="full", format="html")
    if as_md.get("format") != "markdown" or "# Quarterly Report" not in \
            as_md.get("content", ""):
        raise Fail("format=markdown did not return Markdown: %s"
                   % as_md.get("content", "")[:120])
    if as_html.get("format") != "html" or "<h1" not in as_html.get(
            "content", "").lower():
        raise Fail("format=html did not return HTML")

    default = h.call("text_get_range", scope="full")
    if default.get("format") != "markdown":
        raise Fail("the default format is not Markdown (#2650): %s"
                   % default.get("format"))
    h.set_config("core.document_format", "html")
    try:
        setting = h.call("text_get_range", scope="full")
        if setting.get("format") != "html":
            raise Fail("the Document format setting did not change the "
                       "default: %s" % setting.get("format"))
    finally:
        h.set_config("core.document_format", "markdown")

    # Round trip: read as Markdown, write it back, same structure.
    h.call("text_apply_range", target="full", content=as_md["content"],
           format="markdown")
    again = [n.get("title") for n in _flatten_outline(
        h.call("nav_outline").get("outline", []))]
    tables_again = h.call("table_list").get("tables") or []
    if again != outline or len(tables_again) != len(tables):
        raise Fail("Markdown round trip changed the structure: headings "
                   "%s -> %s, tables %d -> %d"
                   % (outline, again, len(tables), len(tables_again)))
    return ("Markdown imported as headings%s%s; Markdown by default, html "
            "per call and by setting; round trip keeps %d headings, "
            "%d table(s)"
            % ("" if bold is None else ", bold",
               ", table" if tables else " (no table: filter)",
               len(again), len(tables_again)))


def _flatten_outline(nodes):
    for n in nodes:
        yield n
        yield from _flatten_outline(n.get("children", []))


def check_report_building_blocks(h):
    """Page numbers, a table of contents and a page break (#2634).

    "Page <page>" in a footer used to stay literal text, and nothing could
    insert a table of contents or a page break. Saved as .docx and read in
    the XML, so the fields are real ones Word understands.
    """
    path = h.doc("report.docx")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<h1>Quarterly Report</h1><p>Intro.</p>"
        "<h2>Sales</h2><p>Up.</p><h2>Costs</h2><p>Down.</p>"))
    foot = h.call("header_footer_set", region="footer",
                  text="Page {page} of {pages}")
    if foot.get("status") != "ok" or foot.get("fields") != ["page", "pages"]:
        raise Fail("footer fields not inserted: %s" % foot)
    bad = h.call("header_footer_set", region="header", text="{chapter}")
    if bad.get("status") == "ok" or "{page}" not in json.dumps(bad):
        raise Fail("an unknown field was not refused with the known ones")

    toc = h.call("doc_insert_toc", position="after_heading")
    if toc.get("status") != "ok" or toc.get("entries", 0) < 3:
        raise Fail("table of contents not inserted or empty: %s" % toc)
    again = h.call("doc_insert_toc")
    if again.get("code") != "toc_exists":
        raise Fail("a second table of contents was not refused: %s" % again)

    paras = h.call("text_read", count=40).get("paragraphs", [])
    costs = next((p["index"] for p in paras if p.get("text") == "Costs"), None)
    if costs is None:
        raise Fail("cannot find the Costs heading: %s" % paras)
    brk = h.call("text_insert_break", paragraph_index=costs, type="page")
    if brk.get("status") != "ok":
        raise Fail("text_insert_break failed: %s" % brk)

    saved = h.call("doc_save_as", target_path=path)
    if saved.get("status") != "ok":
        raise Fail("saving as .docx failed: %s" % saved)
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        footers = "".join(z.read(n).decode("utf-8", "replace")
                          for n in names if n.startswith("word/footer"))
        body = z.read("word/document.xml").decode("utf-8", "replace")
    missing = [w for w, where in (("PAGE", footers), ("NUMPAGES", footers))
               if w not in where]
    # Word stores a table of contents as a TOC field built from outline
    # levels ("TOC \\o", possibly with other switches between).
    if not re.search(r"TOC\s[^<]*\\o", body):
        missing.append("TOC field")
    if "Page {page}" in footers or "<page>" in footers:
        missing.append("literal token left in the footer")
    if 'w:type="page"' not in body and "w:pageBreakBefore" not in body:
        missing.append("page break")
    if missing:
        at = body.find("TOC")
        raise Fail("the saved .docx lacks: %s (TOC context: %r)"
                   % (", ".join(missing), body[max(0, at - 80):at + 120]))
    return ("footer PAGE/NUMPAGES fields, TOC with %d entries, page break — "
            "all in the .docx" % toc["entries"])


def check_close_after_rewrite(h):
    """Closing a rewritten document does not abort LibreOffice (#2651).

    doc_close ran inside the undo context Nelson opens around every
    mutation, so the document was destroyed with a list action still open;
    after full rewrites involving a table, ~SfxUndoArray aborted the whole
    office. Three rewrite-and-close rounds, then LibreOffice must answer.
    """
    md = ("# Report\n\nSome **bold** text.\n\n"
          "| Region | Sales |\n|---|---|\n| North | 3 |\n| South | 1 |\n")
    for round_ in range(3):
        h.reset()
        h.call("doc_create", doc_type="writer")
        h.call("text_apply_range", target="full", content=md)
        h.call("text_apply_range", target="full", content=md + "\nMore.\n")
        closed = h.call("doc_close")
        if closed.get("status") != "ok":
            raise Fail("round %d: doc_close failed: %s" % (round_ + 1, closed))
        listed = h.call("doc_list_open")
        if listed.get("status") != "ok":
            raise Fail("round %d: LibreOffice stopped answering after "
                       "doc_close: %s" % (round_ + 1, listed))
    return "3 rewrite-and-close rounds, LibreOffice still answering"


def check_array_formulas(h):
    """FILTER/SORT results come back whole, or not at all (#2631).

    LibreOffice does not spill: written to one cell, =SORT(FILTER(...))
    showed one value and dropped the rest, with status ok.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    rows = [["country", "year", "co2"]]
    data = [["A", 2021, 5], ["B", 2022, 30], ["C", 2022, 10], ["D", 2020, 7],
            ["E", 2022, 20], ["F", 2021, 1], ["G", 2022, 40]]
    rows += data
    h.call("calc_write_range", start_cell="A1", values=rows)
    expected = sorted([r for r in data if r[1] == 2022], key=lambda r: -r[2])

    res = h.call("calc_write_formula", range_name="E1",
                 formula_or_values="=SORT(FILTER(A2:C8;B2:B8=2022);3;-1)")
    if res.get("status") != "ok" or res.get("rows") != len(expected) \
            or res.get("columns") != 3:
        raise Fail("array formula not entered over its result: %s" % res)
    got = h.call("calc_read_range", range_name="E1:G%d" % len(expected))
    values = [[c["value"] for c in row] for row in got["result"]]
    want = [[r[0], float(r[1]), float(r[2])] for r in expected]
    if values != want:
        raise Fail("array result %s, expected %s" % (values, want))
    last = got["result"][-1][-1]
    if last.get("array_range") != "E1:G%d" % len(expected):
        raise Fail("calc_read_range does not report the array range: %s"
                   % last)

    none = h.call("calc_write_formula", range_name="J1",
                  formula_or_values="=FILTER(A2:C8;B2:B8=1999)")
    if none.get("code") != "formula_error":
        raise Fail("a FILTER with no match was not reported: %s" % none)

    h.call("calc_write_range", start_cell="M2", values=[["keep me"]])
    blocked = h.call("calc_write_formula", range_name="L1",
                     formula_or_values="=SORT(FILTER(A2:C8;B2:B8=2022);3;-1)")
    kept = h.call("calc_read_range", range_name="L1")["result"][0][0]
    if blocked.get("code") != "target_not_empty" or kept.get("value"):
        raise Fail("an occupied target was overwritten or not refused: %s"
                   % blocked)

    scalar = h.call("calc_write_formula", range_name="I1",
                    formula_or_values="=SUM(FILTER(C2:C8;B2:B8=2022))")
    total = h.call("calc_read_range", range_name="I1")["result"][0][0]
    if scalar.get("array") or total.get("value") != 100.0 \
            or total.get("array_range"):
        raise Fail("=SUM(FILTER()) should stay a single cell worth 100: %s %s"
                   % (scalar, total))

    small = h.call("calc_write_formula", range_name="E20:G21",
                   formula_or_values="=SORT(FILTER(A2:C8;B2:B8=2022);3;-1)")
    if "cut" not in (small.get("warning") or ""):
        raise Fail("a too-small explicit range gave no warning: %s" % small)
    return ("SORT(FILTER) over E1:G%d with the right values; no-match error, "
            "occupied target refused, SUM(FILTER) scalar, cut range warned"
            % len(expected))


def check_sheet_analysis(h):
    """Read compactly, profile a sheet, and query it without changing it (#2630).

    Answering "top emitters of 2022" meant reading megabytes cell by cell,
    sorting the user's table in place, or knowing AGGREGATE.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    table = [["country", "year", "iso_code", "co2"],
             ["China", 2022, "CHN", 11711.808], ["World", 2022, "", 37149.8],
             ["United States", 2022, "USA", 5055.403],
             ["India", 2022, "IND", 2831.132], ["China", 2021, "CHN", 11472],
             ["Japan", 2022, "JPN", 1029.645], ["Russia", 2022, "RUS", "=1675+0.461"]]
    h.call("calc_write_range", start_cell="A1", values=table)

    cells = h.call("calc_read_range", range_name="A1:D8")["result"]
    rows = h.call("calc_read_range", range_name="A1:D8", format="rows")
    compact = rows.get("result", {})
    if [[c["value"] for c in r] for r in cells] != compact.get("rows"):
        raise Fail("format=rows values differ from format=cells: %s"
                   % compact)
    if compact.get("formulas", {}).get("D8") != "=1675+0.461":
        raise Fail("format=rows does not list the formula: %s" % compact)

    overview = h.call("calc_sheet_overview")
    headers = [c.get("header") for c in overview.get("columns", [])]
    types = [c.get("type") for c in overview.get("columns", [])]
    if headers != ["country", "year", "iso_code", "co2"] \
            or types[1] != "number" or len(overview.get("sample_rows", [])) != 5:
        raise Fail("calc_sheet_overview lacks headers/types/sample: %s"
                   % {k: overview.get(k) for k in ("columns", "sample_rows")})

    top = h.call("calc_query",
                 where=[{"column": "year", "op": "=", "value": 2022},
                        {"column": "iso_code", "op": "not_empty"}],
                 select=["country", "co2"], order_by="co2 desc", limit=3)
    if top.get("rows") != [["China", 11711.808], ["United States", 5055.403],
                           ["India", 2831.132]] or top.get("matched") != 5:
        raise Fail("calc_query top 3 wrong: %s" % top)
    grouped = h.call("calc_query", group_by=["country"],
                     aggregate=[{"column": "co2", "fn": "sum", "as": "total"}],
                     order_by="total desc", limit=2)
    if grouped.get("rows") != [["World", 37149.8], ["China", 23183.808]]:
        raise Fail("calc_query group_by wrong: %s" % grouped)
    bad = h.call("calc_query", where=[{"column": "nope", "op": "="}])
    if bad.get("code") != "invalid_query" or "Headers" not in bad.get(
            "message", ""):
        raise Fail("an unknown column did not list the headers: %s" % bad)
    after = h.call("calc_read_range", range_name="A2:A3", format="rows")
    if after["result"]["rows"] != [["China"], ["World"]]:
        raise Fail("calc_query changed the sheet")
    return "rows format = cells, overview with headers, query top-N and " \
           "group_by right, sheet untouched"


def check_planning_sheet(h):
    """ISO dates become dates; columns can be sized and panes frozen (#2632).

    "2026-10-01" was stored as text, and nothing could widen a column or
    freeze a header row.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_set_style", range_name="C3", number_format="DD/MM/YYYY")
    wrote = h.call("calc_write_range", start_cell="A1", values=[
        ["Task", "Owner", "Start", "Days", "End", "Code"],
        ["Kick-off meeting with every stakeholder", "Ana", "2026-10-01", 3,
         "=C2+D2-1", "00123"],
        ["Design", "Ben", "2026-10-06", 5, "=C3+D3-1", "'2026-10-06"],
        ["Review", "Cy", "2026-02-30", 1, "", "1-2"],
    ])
    if wrote.get("dates") != 2:
        raise Fail("expected 2 ISO dates converted, got %s" % wrote)
    cells = h.call("calc_read_range", range_name="A2:F4")["result"]
    start, end, code = cells[0][2], cells[0][4], cells[0][5]
    if start.get("type") != "value" or start.get("value") != 46296.0:
        raise Fail("2026-10-01 is not the date 46296: %s" % start)
    if end.get("value") != 46298.0:
        raise Fail("C2+D2-1 did not compute on a date: %s" % end)
    # Numeric strings were already written as numbers, as typing them in
    # Calc does: "00123" is 123. Only ISO dates are new.
    if code.get("value") != 123.0:
        raise Fail("00123 is not written as it was before (123): %s" % code)
    if cells[1][5].get("value") != "2026-10-06" or cells[1][5].get(
            "type") != "text":
        raise Fail("an apostrophe did not keep text: %s" % cells[1][5])
    if cells[2][2].get("type") != "text" or cells[2][5].get("value") != "1-2":
        raise Fail("invalid date or 1-2 was converted: %s" % cells[2])
    # Compare what Calc displays: format codes are shown in the profile's
    # language (AAAA-MM-JJ in French), the rendered dates are not.
    shown = h.uno_run(
        "d=desktop.getCurrentComponent(); s=d.getSheets().getByIndex(0)\n"
        "print(json.dumps([s.getCellRangeByName(n).getCellByPosition(0,0)"
        ".getString() for n in ('C2','C3')]))\n")
    if shown is not None and shown != ["2026-10-01", "06/10/2026"]:
        raise Fail("dates display as %s: expected 2026-10-01 (ISO format "
                   "set) and 06/10/2026 (the agent's DD/MM/YYYY kept)" % shown)

    fit = h.call("calc_columns", action="autofit", columns="A")
    if fit.get("status") != "ok" or fit["after_mm"]["A"] <= fit["before_mm"]["A"]:
        raise Fail("autofit did not widen column A: %s" % fit)
    width = h.call("calc_columns", action="width", columns="B:C", width_mm=30)
    if width.get("after_mm") != {"B": 30.0, "C": 30.0}:
        raise Fail("width not applied: %s" % width)
    frozen = h.call("calc_columns", action="freeze", cell="B2")
    if not frozen.get("frozen"):
        raise Fail("panes not frozen: %s" % frozen)
    bad = h.call("calc_columns", action="width", columns="A1:C3", width_mm=20)
    if bad.get("code") != "invalid_params":
        raise Fail("a cell range was accepted as columns: %s" % bad)
    return ("2 ISO dates as dates (agent format kept), text left alone; "
            "autofit, width and freeze applied")


def check_chart_legend_and_params(h):
    """Legends by default for several series; foreign parameters refused (#2641).

    has_legend was accepted by calc_chart create and silently dropped: it
    belongs to edit, and merged tools passed any action's parameter along.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_write_range", start_cell="A1", values=[
        ["Year", "China", "USA", "India", "Russia", "Japan"],
        [2020, 10.9, 4.7, 2.4, 1.6, 1.0], [2021, 11.5, 5.0, 2.7, 1.7, 1.0],
        [2022, 11.7, 5.1, 2.8, 1.7, 1.0]])

    def legend(name):
        return h.call("calc_chart", action="info",
                      chart_name=name).get("has_legend")

    five = h.call("calc_chart", action="create", chart_type="line",
                  data_range="A1:F4", position="H2")
    if five.get("series") != 5 or not five.get("has_legend") \
            or legend(five.get("chart_name")) is not True:
        raise Fail("5 series should get a legend by default: %s" % five)
    off = h.call("calc_chart", action="create", chart_type="line",
                 data_range="A1:F4", position="H20", has_legend=False)
    if legend(off.get("chart_name")) is not False:
        raise Fail("has_legend=false was not applied: %s" % off)
    one = h.call("calc_chart", action="create", chart_type="bar",
                 data_range="A1:B4", position="H40")
    if one.get("series") != 1 or legend(one.get("chart_name")) is not False:
        raise Fail("a single series should have no legend: %s" % one)
    foreign = h.call("calc_chart", action="create", chart_type="bar",
                     data_range="A1:B4", chart_name="Chart_0")
    if foreign.get("code") != "invalid_params" \
            or "chart_name" not in foreign.get("message", ""):
        raise Fail("a parameter of another action was not refused: %s"
                   % foreign)
    return "legend on 5 series, off on request and for 1 series; " \
           "another action's parameter refused by name"


def check_table_text(h):
    """Text in table cells is searchable and commentable (#2637).

    text_search skipped table cells, and comment_add failed on text found in
    one ("End of content node...") with retryable: true.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>Article 17: the right to be forgotten.</p>"
        "<table><tr><td>right to be forgotten</td><td>other</td></tr>"
        "<tr><td>none</td><td>the right to be forgotten applies</td></tr>"
        "</table><p>End.</p>"))
    found = h.call("text_search", pattern="right to be forgotten",
                   backend="direct", max_results=10)
    cells = sorted((m.get("table"), m.get("cell")) for m in
                   found.get("matches", []) if m.get("source") == "table_cell")
    if found.get("count") != 3 or found.get("table_count") != 2 \
            or [c for _, c in cells] != ["A1", "B2"]:
        raise Fail("expected 1 body + 2 cell matches (A1, B2): %s"
                   % {k: found.get(k) for k in
                      ("count", "body_count", "table_count")})
    first = h.call("comment_add", search_text="right to be forgotten",
                   content="body note", author="smoke")
    second = h.call("comment_add", search_text="right to be forgotten",
                    occurrence=2, content="cell note", author="smoke")
    if first.get("status") != "ok" or second.get("status") != "ok":
        raise Fail("comments not added: %s / %s" % (first, second))
    if (second.get("anchor") or {}).get("in") != "table_cell":
        raise Fail("the second occurrence is in a cell: %s" % second)
    listed = h.call("comment_list").get("comments", [])
    if len([c for c in listed if c.get("author") == "smoke"]) != 2:
        raise Fail("comment_list does not show both comments: %s" % listed)
    import datetime
    today = datetime.date.today().isoformat()
    if any(not (c.get("date") or "").startswith(today)
           for c in listed if c.get("author") == "smoke"):
        raise Fail("new comments are not dated today (LibreOffice shows "
                   "'(no date)'): %s" % [c.get("date") for c in listed])
    missing = h.call("comment_add", search_text="not in this document",
                     content="x")
    if missing.get("code") != "text_not_found" or missing.get("retryable"):
        raise Fail("absent text should be text_not_found, not retryable: %s"
                   % missing)
    return "3 matches incl. cells A1 and B2; dated comments in body and " \
           "cell; absent text not retryable"


def check_review_changes(h):
    """Tracked changes can be read and paged; page count is known (#2636).

    change_list gave type, author and date but not what changed, all at once;
    doc_stats reported page_count 0 on a long document.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    para = "<p>The supervisory authority shall act. %s</p>" % ("filler " * 60)
    h.call("text_apply_range", target="full", content=para * 60)
    stats = h.call("doc_stats")
    if not stats.get("page_count"):
        raise Fail("doc_stats page_count is %r on a ~60-paragraph document"
                   % stats.get("page_count"))
    h.call("change_set", enabled=True)
    replaced = h.call("text_replace", search="supervisory authority",
                      replace="data protection authority", replace_all=True)
    if replaced.get("status") != "ok":
        raise Fail("tracked replace failed: %s" % replaced)
    page = h.call("change_list", limit=5)
    summary = page.get("summary", {})
    if summary.get("total") != 120 or page.get("returned") != 5 \
            or page.get("next_offset") != 5:
        raise Fail("expected 120 changes paged by 5: %s"
                   % {k: page.get(k) for k in
                      ("summary", "returned", "next_offset")})
    texts = {c.get("type"): c.get("text") for c in page.get("changes", [])}
    if not any("supervisory authority" in (t or "") or
               "data protection authority" in (t or "")
               for t in texts.values()):
        raise Fail("changes do not carry their text: %s" % page["changes"][:2])
    if any(c.get("paragraph_index") is None for c in page["changes"]):
        raise Fail("changes lack their paragraph: %s" % page["changes"][:2])
    deletes = h.call("change_list", type="delete", limit=500)
    if deletes.get("matched") != 60 or any(
            c.get("type", "").lower() != "delete"
            for c in deletes.get("changes", [])):
        raise Fail("type filter wrong: matched %s" % deletes.get("matched"))
    h.call("change_set", enabled=False)
    return "page_count %s; 120 changes with text and paragraph, paged and " \
           "filtered" % stats.get("page_count")


def check_change_author(h):
    """The agent's tracked changes carry writer.change_author (#2636).

    Writer signs changes with the user's name, so an agent's edits looked
    like the user's. Nelson swaps the profile name during the call; the
    user's own name must be back afterwards.
    """
    profile = (
        "from com.sun.star.beans import PropertyValue as P\n"
        "a=P(); a.Name='nodepath'; a.Value='/org.openoffice.UserProfile/Data'\n"
        "cp=c.ServiceManager.createInstanceWithContext("
        "'com.sun.star.configuration.ConfigurationProvider',c)\n"
        "d=cp.createInstanceWithArguments("
        "'com.sun.star.configuration.ConfigurationUpdateAccess',(a,))\n")
    user = h.uno_run(profile + "d.setPropertyValue('givenname','Smoke')\n"
                     "d.setPropertyValue('sn','User'); d.commitChanges()\n"
                     "print(json.dumps(d.getPropertyValue('givenname')))\n")
    if user is None:
        return "SKIPPED — uno module unavailable to set the user's name"
    try:
        h.reset()
        h.call("doc_create", doc_type="writer")
        h.set_config("writer.change_author", "AI agent (Nelson)")
        on = h.call("change_set", enabled=True)
        if on.get("author") != "AI agent (Nelson)":
            raise Fail("change_set does not say who signs: %s" % on)
        h.call("text_insert", paragraph_index=0, text="agent edit")
        after = h.uno_run(profile + "print(json.dumps([d.getPropertyValue("
                          "'givenname'), d.getPropertyValue('sn')]))\n")
        if after != ["Smoke", "User"]:
            raise Fail("user's name not restored after the call: %r" % after)
        h.set_config("writer.change_author", "")
        mine = h.call("change_set", enabled=True)
        if mine.get("author") != "Smoke User":
            raise Fail("without the setting, changes should carry the "
                       "user's name: %s" % mine)
        h.call("text_insert", paragraph_index=0, text="user-named edit")
        authors = h.call("change_list").get("summary", {}).get("by_author", {})
        if set(authors) != {"AI agent (Nelson)", "Smoke User"}:
            raise Fail("authors in the document: %s" % authors)
        h.call("change_set", enabled=False)
        return "agent edit signed 'AI agent (Nelson)', user's name restored " \
               "and used without the setting"
    finally:
        h.set_config("writer.change_author", "")
        h.uno_run(profile + "d.setPropertyValue('givenname','')\n"
                  "d.setPropertyValue('sn',''); d.commitChanges()\n"
                  "print('null')\n")


def check_open_twice(h):
    """doc_open on an open file switches to it (GitHub #40).

    It used to load the file again: a second document over the same file,
    two doc_ids both reported active, and closing either removed the lock
    file while the other stayed open. The first open here comes from
    outside Nelson, as in the report.
    """
    path = h.doc("open_twice.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.call("doc_close")
    outside = h.uno_run(
        "p=PropertyValue(); p.Name='Hidden'; p.Value=False\n"
        "d=desktop.loadComponentFromURL(%r,'_blank',0,(p,))\n"
        "print(json.dumps(bool(d)))\n" % ("file://" + path))
    if outside is None:
        return "SKIPPED — uno module unavailable to open the file outside Nelson"
    first = h.call("doc_open", file_path=path)
    again = h.call("doc_open", file_path=path)
    if not first.get("already_open") or not again.get("already_open"):
        raise Fail("doc_open loaded an open file again: %s / %s"
                   % (first, again))
    if first.get("doc_id") != again.get("doc_id"):
        raise Fail("two doc_ids for one open file: %s, %s"
                   % (first.get("doc_id"), again.get("doc_id")))
    docs = h.call("doc_list_open").get("documents", [])
    mine = [d for d in docs if (d.get("url") or "").endswith("open_twice.odt")]
    if len(mine) != 1:
        raise Fail("doc_list_open lists the file %d times" % len(mine))
    if sum(1 for d in docs if d.get("is_active")) != 1:
        raise Fail("not exactly one active document: %s"
                   % [(d.get("title"), d.get("is_active")) for d in docs])
    lock = os.path.join(os.path.dirname(path),
                        ".~lock.open_twice.odt#")
    if not os.path.exists(lock):
        raise Fail("no lock file for the open document")
    h.call("doc_close", _document="id:%s" % first["doc_id"])
    return "second doc_open switched to the open file: one doc_id, one " \
           "active, lock held"


def check_open_answers_questions(h):
    """doc_open answers when LibreOffice would ask a question (#2836).

    With no interaction handler, a question during a load (a lock file, a
    password, a damaged file) opened a dialog nobody could answer: doc_open
    waited 60 s and ended in a 504, and every later call queued behind it.
    Each case must now come back at once with its own code, a CSV must still
    open (its import dialog takes the defaults), and read_only must open a
    locked file without touching the lock.
    """
    h.reset()
    locked, damaged = h.doc("locked.odt"), h.doc("damaged.odt")
    secret, csv = h.doc("secret.odt"), h.doc("data.csv")
    h.call("doc_create", doc_type="writer", path=locked)
    h.call("doc_close")
    lock = os.path.join(os.path.dirname(locked), ".~lock.locked.odt#")
    with open(lock, "w") as f:
        f.write("Ana Lopez,ana,otherhost,22.09.2026 10:00,file:///x;")
    with open(locked, "rb") as f:
        head = f.read(3000)
    with open(damaged, "wb") as f:
        f.write(head)
    with open(csv, "w") as f:
        f.write("name,value\nalpha,1\nbeta,2\n")
    made = h.uno_run(
        "p=PropertyValue(); p.Name='Hidden'; p.Value=True\n"
        "d=desktop.loadComponentFromURL('private:factory/swriter','_blank',"
        "0,(p,))\n"
        "d.getText().setString('secret')\n"
        "f=PropertyValue(); f.Name='FilterName'; f.Value='writer8'\n"
        "w=PropertyValue(); w.Name='Password'; w.Value='x'\n"
        "d.storeToURL(%r,(f,w))\n"
        "print(json.dumps(True))\n" % ("file://" + secret))

    def timed(**args):
        t0 = time.time()
        result = h.call("doc_open", **args)
        return result, time.time() - t0

    for path, code in ((locked, "document_locked"),
                       (damaged, "document_damaged"))\
            + (((secret, "password_required"),) if made else ()):
        got, took = timed(file_path=path)
        if got.get("code") != code or took > 10:
            raise Fail("%s: expected %s at once, got %s after %.1fs"
                       % (os.path.basename(path), code,
                          got.get("code") or got.get("status"), took))
    if "Ana Lopez" not in h.call("doc_open", file_path=locked).get(
            "message", ""):
        raise Fail("document_locked does not name who holds the lock")
    ro = h.call("doc_open", file_path=locked, read_only=True)
    if ro.get("status") != "ok":
        raise Fail("read_only did not open the locked file: %s" % ro)
    with open(lock) as f:
        if "Ana Lopez" not in f.read():
            raise Fail("opening read-only touched the other user's lock")
    h.call("doc_close")
    opened = h.call("doc_open", file_path=csv)
    if opened.get("status") != "ok":
        raise Fail("a CSV no longer opens: %s" % opened)
    h.call("doc_close")
    os.remove(lock)
    return "locked, damaged%s refused at once with their code; read_only " \
           "opens a locked file, lock kept; CSV opens" \
           % (", password" if made else "")


def check_formula_fill(h):
    """A single formula on a range shifts its relative references (#2633).

    E2:E9 with =C2+D2-1 used to put =C2+D2-1 in all eight cells: every row
    computed row 2.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_sheet", action="create", sheet_name="Data Sheet")
    h.call("calc_write_range", start_cell="C2", values=[
        [i * 10, i] for i in range(1, 9)])
    res = h.call("calc_write_formula", range_name="E2:E9",
                 formula_or_values="=C2+D2-1")
    if res.get("status") != "ok":
        raise Fail("fill failed: %s" % res)
    cells = h.call("calc_read_range", range_name="E2:E9")["result"]
    formulas = [row[0].get("formula") for row in cells]
    values = [row[0].get("value") for row in cells]
    if formulas[3] != "=C5+D5-1" or values != [i * 11 - 1.0
                                               for i in range(1, 9)]:
        raise Fail("references not shifted: %s / %s" % (formulas, values))

    h.call("calc_write_range", start_cell="A1", values=[[100]])
    h.call("calc_write_formula", range_name="F2:G3",
           formula_or_values="=$A$1+C2")
    block = h.call("calc_read_range", range_name="F2:G3")["result"]
    if block[1][1].get("formula") != "=$A$1+D3":
        raise Fail("absolute kept, relative shifted in both directions "
                   "expected =$A$1+D3, got %s" % block[1][1].get("formula"))

    h.call("calc_write_formula", range_name="H2:H4", formula_or_values="7")
    sevens = [r[0].get("value") for r in
              h.call("calc_read_range", range_name="H2:H4")["result"]]
    if sevens != [7.0, 7.0, 7.0]:
        raise Fail("a constant was incremented: %s" % sevens)

    h.call("calc_write_range", start_cell="'Data Sheet'.A1",
           values=[[1], [2], [3]])
    h.call("calc_write_formula", range_name="'Data Sheet'.B1:B3",
           formula_or_values="=A1*2")
    other = [r[0].get("value") for r in h.call(
        "calc_read_range", range_name="'Data Sheet'.B1:B3")["result"]]
    if other != [2.0, 4.0, 6.0]:
        raise Fail("fill on a qualified range wrong: %s" % other)
    return "E2:E9 shifted (E5 = =C5+D5-1), $A$1 kept, constants copied, " \
           "qualified range filled"


def check_log_clean(h):
    errors = h.log_errors()
    if errors:
        raise Fail("%d error(s) in the log:\n    %s"
                   % (len(errors), "\n    ".join(errors[:5])))
    return "no errors logged"


CHECKS = [
    ("handshake", check_handshake),
    ("tools listed", check_tools_listed),
    ("no document is no document (#43)", check_no_document_is_no_document),
    ("doc-type filtering", check_doc_type_filtering),
    ("deprecated aliases", check_alias_still_resolves),
    ("mutation classification", check_mutation_classification),
    ("document round-trip", check_round_trip),
    ("template fields (#62)", check_template_fields),
    ("insert makes paragraphs (#46)", check_insert_makes_paragraphs),
    ("undo after edits (#47)", check_undo_after_edits),
    ("read with tracked changes (#48)", check_read_with_tracked_changes),
    ("irregular table (#45)", check_irregular_table),
    ("equations are read (#49)", check_formulas_are_read),
    ("equation tools (#49)", check_equation_tools),
    ("reads agree (#48, #49)", check_reads_agree),
    ("ranges follow text_find", check_ranges_follow_text_find),
    ("tables in the body", check_tables_in_the_body),
    ("replace-all once", check_replace_all_once),
    ("open documents endpoint", check_open_documents_endpoint),
    ("ranges in table cells", check_ranges_in_table_cells),
    ("open is active (#34)", check_open_is_active),
    ("open twice (#40)", check_open_twice),
    ("open answers questions", check_open_answers_questions),
    ("save-as keeps original", check_save_as_keeps_original),
    ("doc_id uniqueness", check_doc_ids_distinct),
    ("listing leaves documents alone", check_listing_leaves_documents_alone),
    ("recording not forced", check_recording_not_forced),
    ("search backends agree", check_search_backends_agree),
    ("sheet-qualified refs", check_sheet_qualified_refs),
    ("calc sheet targets (#31-33)", check_calc_sheet_targets),
    ("array formulas (#2631)", check_array_formulas),
    ("sheet analysis (#2630)", check_sheet_analysis),
    ("planning sheet (#2632)", check_planning_sheet),
    ("chart legend and params (#2641)", check_chart_legend_and_params),
    ("text in tables (#2637)", check_table_text),
    ("review changes (#2636)", check_review_changes),
    ("change author (#2636)", check_change_author),
    ("formula fill (#2633)", check_formula_fill),
    ("doc_close truthful (#36)", check_close_reports_truth),
    ("browser origin refused", check_origin_rejected),
    ("session semantics (#38)", check_session_semantics),
    ("heading bookmarks (#2644)", check_heading_bookmarks),
    ("heading content by path", check_heading_content_duplicates),
    ("caches follow the document", check_caches_follow_the_document),
    ("search reports styles", check_search_reports_styles),
    ("style_set (#2647)", check_style_set),
    ("reads are capped (#39)", check_reads_are_capped),
    ("markdown exchange (#2635)", check_markdown_exchange),
    ("close after rewrite (#2651)", check_close_after_rewrite),
    ("report building blocks (#2634)", check_report_building_blocks),
    # Restarts LibreOffice with a token and leaves it set: keep it last.
    ("access token", check_auth_token),
    ("log clean", check_log_clean),          # last: sees everything above
]


# ── helpers ──────────────────────────────────────────────────────────────

def _declared_version():
    ns = {}
    with open(os.path.join(ROOT, "nelson_mcp", "version.py"), encoding="utf-8") as f:
        exec(f.read(), ns)                               # noqa: S102
    return ns["EXTENSION_VERSION"]


def _digest(path):
    import hashlib
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


# ── main ─────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--uno-port", type=int, default=UNO_PORT)
    ap.add_argument("--keep", action="store_true",
                    help="keep the profile and documents for inspection")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--only", action="append", default=[], metavar="NAME",
                    help="run only the checks whose name contains NAME "
                         "(repeatable); the log check always runs last")
    ap.add_argument("--wbox", action="store_true",
                    help="run LibreOffice's GUI in a wbox compositor "
                         "(offscreen unless WBOX_VISIBLE=1)")
    args = ap.parse_args()

    h = Harness(args.port, args.uno_port, args.verbose, args.keep, args.wbox)
    print("Nelson smoke test — profile %s" % h.profile)

    failures = []
    try:
        print("  installing extension ...", flush=True)
        h.install()
        if h.wbox:
            visible = os.environ.get("WBOX_VISIBLE", "").lower() in (
                "1", "true", "yes", "on")
            print("  starting LibreOffice in wbox (%s) ..."
                  % ("visible" if visible else "offscreen"), flush=True)
        else:
            print("  starting LibreOffice headless ...", flush=True)
        h.launch()
        print("  server up on port %d\n" % h.port, flush=True)

        checks = [(n, f) for n, f in CHECKS
                  if not args.only or n == "log clean"
                  or any(o.lower() in n.lower() for o in args.only)]
        for name, fn in checks:
            try:
                detail = fn(h)
                print("  PASS  %-26s %s" % (name, detail or ""))
            except Fail as e:
                failures.append((name, str(e)))
                print("  FAIL  %-26s %s" % (name, e))
            except Exception as e:                       # unexpected
                failures.append((name, "%s: %s" % (type(e).__name__, e)))
                print("  ERROR %-26s %s: %s" % (name, type(e).__name__, e))
    except Fail as e:
        print("\nsetup failed: %s" % e)
        h.stop()
        return 2
    finally:
        if not failures:
            h.stop()

    if failures:
        print("\n%d of %d checks failed:" % (len(failures), len(checks)))
        for name, why in failures:
            print("  - %s: %s" % (name, why))
        h.stop()
        return 1

    print("\nall %d checks passed" % len(checks))
    return 0


if __name__ == "__main__":
    sys.exit(main())
