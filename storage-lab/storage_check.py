"""Compare intended client storage mappings with local snapshots, without making changes."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE = Path(__file__).resolve().parent
LIMIT = 512 * 1024
SOURCES = {
    "nfs": r"(?:[a-zA-Z0-9_.-]+|\[[a-fA-F0-9:]+\]):/[^@?#\x00-\x1f]*",
    "smb": r"//[a-zA-Z0-9_.-]+/[^/:@?#\x00-\x1f]+",
    "iscsi": r"iqn\.[a-z0-9][a-z0-9.:_-]*/lun/[0-9]+",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def index(hosts, *, planned):
    """Use a machine alias and local mount as the stable key. Never infer a LUN."""
    require(isinstance(hosts, list) and hosts, "Expected a non-empty host array")
    result, systems = {}, {}
    for host in hosts:
        require(isinstance(host, dict) and set(host) == {"host", "os", "mounts"},
                "A host needs exactly host, os, mounts")
        alias, system, entries = host["host"], host["os"], host["mounts"]
        require(isinstance(alias, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}", alias),
                "Use a short machine alias")
        alias = alias.lower()
        require(system in ("linux", "windows"), "Unsupported operating system")
        require(alias not in systems, "Duplicate host alias")
        systems[alias] = system
        require(isinstance(entries, list) and (entries or not planned), "Invalid mounts array")
        for entry in entries:
            require(isinstance(entry, dict) and set(entry) == {"protocol", "source", "mount", "mode"},
                    "A mapping needs exactly protocol, source, mount, mode")
            require(all(isinstance(v, str) and v.strip() and v.isprintable() for v in entry.values()),
                    "Mapping fields must be printable, non-empty strings")
            protocol, source, dest, mode = (entry[k] for k in ("protocol", "source", "mount", "mode"))
            if protocol == "cifs":
                protocol = "smb"
            require(protocol in SOURCES, "Expected nfs, smb, cifs or iscsi")
            require(mode in ("ro", "rw", "any" if planned else "unknown"), "Invalid access mode")
            if system == "windows":
                require(re.fullmatch(r"[a-zA-Z]:", dest), "Use a drive letter such as R:")
                dest = dest.upper()
            else:
                require(dest.startswith("/") and not {"..", "."}.intersection(dest.split("/")),
                        "Use an absolute Linux mount path without dot segments")
                dest = dest.rstrip("/") or "/"
            if protocol == "smb":
                source = source.replace("\\", "/").rstrip("/").casefold()
            elif protocol == "nfs":
                server, separator, export = source.partition(":/")
                source = server.lower() + separator + export
            require(re.fullmatch(SOURCES[protocol], source) and "@" not in source,
                    "Use a canonical storage source without credentials")
            key = (alias, dest)
            require(key not in result, "Duplicate mount point on the same host")
            result[key] = {"protocol": protocol, "source": source, "mode": mode}
    return result, systems


def compare(payload):
    require(isinstance(payload, dict) and set(payload) == {"plan", "observed"},
            "Expected plan and observed arrays")
    planned, owners = index(payload["plan"], planned=True)
    observed, clients = index(payload["observed"], planned=False)
    require(all(owners[h] == clients[h] for h in owners.keys() & clients.keys()),
            "Operating system differs for the same host alias")
    rows = []
    for key in sorted(planned.keys() | observed.keys()):
        want, got = planned.get(key), observed.get(key)
        if not want:
            status = "unplanned"
        elif not got:
            status = "no_snapshot" if key[0] not in clients else "missing"
        elif want["protocol"] != got["protocol"] or want["source"] != got["source"]:
            status = "wrong_source"
        elif want["mode"] == "any":
            status = "mapping_only"
        elif got["mode"] == "unknown":
            status = "review_access"
        elif want["mode"] != got["mode"]:
            status = "wrong_mode"
        else:
            status = "match"
        rows.append(dict(host=key[0], mount=key[1], status=status, expected=want, observed=got))
    counts = dict(sorted(Counter(r["status"] for r in rows).items()))
    return {"ok": set(counts) <= {"match", "mapping_only"}, "counts": counts, "results": rows}


def read_json(path):
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    require(len(data) <= LIMIT, "Input over 512 KiB")
    return json.loads(data.decode("utf-8-sig"))


class Handler(BaseHTTPRequestHandler):
    """Loopback-only optional JSON endpoint. Does not read client-supplied paths."""
    def log_message(self, *args):
        pass

    def send_json(self, status, value):
        body = json.dumps(value, sort_keys=True, indent=2).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/check":
            return self.send_json(404, {"error": "Use POST /check"})
        if self.headers.get_content_type() != "application/json":
            return self.send_json(415, {"error": "Expected application/json"})
        if self.headers.get("Origin") is not None:
            return self.send_json(403, {"error": "Local CLI clients only"})
        try:
            n = int(self.headers.get("Content-Length", "-1"))
            if not 0 < n <= LIMIT:
                return self.send_json(413, {"error": "Expected 1 to 524288 bytes"})
            self.connection.settimeout(4)
            self.send_json(200, compare(json.loads(self.rfile.read(n).decode("utf-8-sig"))))
        except (ValueError, RecursionError, TimeoutError):
            self.send_json(400, {"error": "Invalid plan or snapshot. Check the README schema."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choices = parser.add_mutually_exclusive_group()
    choices.add_argument("--serve", action="store_true", help="Serve POST /check on 127.0.0.1:8765")
    choices.add_argument("--input", type=Path, help="Combined JSON input instead of the demo")
    choices.add_argument("--snapshots", type=Path, nargs="+", help="One JSON per machine")
    parser.add_argument("--plan", type=Path, help="JSON array of intended hosts, used with --snapshots")
    args = parser.parse_args()
    if bool(args.plan) != bool(args.snapshots):
        parser.error("Use --plan and --snapshots together")
    if args.serve:
        with HTTPServer(("127.0.0.1", 8765), Handler) as server:
            print("POST http://127.0.0.1:8765/check", flush=True)
            server.serve_forever()
        return 0
    try:
        if args.snapshots:
            data = {"plan": read_json(args.plan), "observed": [read_json(p) for p in args.snapshots]}
        else:
            data = read_json(args.input or BASE / "example.json")
        result = compare(data)
    except (ValueError, RecursionError, OSError) as exc:
        print(f"Invalid input: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
