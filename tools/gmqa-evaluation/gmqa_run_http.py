"""Submit a GMQA manifest to a running Zhiwei application and save authenticated query results."""
import argparse
import json
import os
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class SameOriginOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(req.full_url)[:2] != urlsplit(newurl)[:2]:
            raise ValueError("Unexpected redirect to another origin")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Base URL of the intended Zhiwei deployment")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--runs", required=True, type=Path)
    parser.add_argument("--mode", action="append", choices=["11", "10", "01", "00"])
    parser.add_argument("--timeout", default=600, type=int)
    args = parser.parse_args()
    address = urlsplit(args.url)
    if address.scheme not in {"https", "http"} or not address.hostname or address.username or address.password or address.path not in {"","/"} or address.query or address.fragment:
        parser.error("Supply a server origin without user information, query, or path")
    base = args.url.rstrip("/")
    opener = build_opener(SameOriginOnly())

    def post(path, data, token=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = Request(base + path, data=json.dumps(data).encode(), headers=headers, method="POST")
        try:
            result = opener.open(request, timeout=args.timeout)
        except HTTPError as exc:
            result = exc
        with result:
            body = result.read()
            try:
                parsed = json.loads(body)
            except (UnicodeDecodeError, ValueError):
                parsed = None
            return result.status, parsed

    os.umask(0o077)
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    questions = manifest["questions"]
    ids = [row["id"] for row in questions]
    if not questions or len(set(ids)) != len(ids) or any(type(i) is not int or i < 1 for i in ids):
        raise ValueError("Invalid or duplicate question IDs")
    if any(not isinstance(row.get("question"), str) or not row["question"].strip() for row in questions):
        raise ValueError("A question is missing")
    token = os.getenv("ZHIWEI_TOKEN")
    if not token:
        if not os.getenv("ZHIWEI_USERNAME") or not os.getenv("ZHIWEI_PASSWORD"):
            parser.error("Set ZHIWEI_TOKEN or both ZHIWEI_USERNAME and ZHIWEI_PASSWORD")
        status, response = post("/api/login", {"username": os.environ["ZHIWEI_USERNAME"],
                                "password": os.environ["ZHIWEI_PASSWORD"], "requested_role": "user"})
        if status != 200 or not isinstance(response, dict) or not response.get("token"):
            raise RuntimeError(f"Login failed (HTTP {status})")
        token = response["token"]
    # Write every request once. Reserve the directory so an interrupted run can
    # be inspected and a later run cannot silently replace or repeat its answers.
    args.runs.mkdir(parents=True, exist_ok=False)
    for mode in dict.fromkeys(args.mode or ["11", "10", "01", "00"]):
        folder = args.runs / mode
        folder.mkdir()
        for row in questions:
            request = {"question": row["question"], "dataset": "GMQA",
                       "use_ontology": mode[0] == "1", "use_repair": mode[1] == "1"}
            record = {"mode": mode, "id": row["id"], "request": request}
            start = time.monotonic()
            try:
                status, answer = post("/api/query", request, token)
                record.update(http=status, response=answer)
                if answer is None:
                    record["runner_error"] = "Non-JSON response"
            except (OSError, URLError, ValueError) as error:
                record["runner_error"] = type(error).__name__
            record["elapsed_sec"] = round(time.monotonic() - start, 2)
            path = folder / f"q{row['id']}.json"
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
            print(f"{mode} #{row['id']} HTTP {record.get('http', '-')} {record['elapsed_sec']}s", flush=True)


if __name__ == "__main__":
    main()
