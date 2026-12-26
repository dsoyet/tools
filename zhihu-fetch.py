# /// script
# requires-python = ">=3.12"
# dependencies = ["websockets>=15,<17", "markdownify>=0.14"]
# ///
"""Collect Zhihu questions, answers and comments through headless 115 browser CDP."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from html.parser import HTMLParser
from io import TextIOWrapper
from pathlib import Path
from typing import ClassVar
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import ProxyHandler, build_opener

ORIGIN = "https://www.zhihu.com"
ANSWER_FIELDS = "content,created_time,updated_time,voteup_count,comment_count,author,excerpt,question.detail,question.comment_count"


class FetchError(RuntimeError):
    pass


class AccessRestricted(FetchError):
    pass


class CDPError(FetchError):
    pass


def parse_url(value):
    if re.fullmatch(r"\d+", value):
        return value, None
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"zhihu.com", "www.zhihu.com"}
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
    ):
        raise ValueError(
            "Expected a Zhihu question ID or https://www.zhihu.com/question/... URL."
        )
    match = re.fullmatch(
        r"/question/(\d+)(?:/answer/(\d+)|/answers/(?:updated|default))?/?", parsed.path
    )
    if not match:
        raise ValueError("Only question and question/answer URLs are supported.")
    return match.groups()


def discover(port):
    endpoint = f"http://127.0.0.1:{port}/json/version"
    try:
        with build_opener(ProxyHandler({})).open(endpoint, timeout=1) as response:
            if response.geturl() != endpoint:
                raise FetchError("Unexpected CDP discovery redirect.")
            version = json.load(response)
    except HTTPError as exc:
        raise FetchError(
            f"CDP discovery failed (HTTP {exc.code}); check port {port}."
        ) from exc
    except (URLError, TimeoutError, OSError):
        return None
    except ValueError as exc:
        raise FetchError(f"Invalid CDP discovery response on port {port}.") from exc
    ws = version.get("webSocketDebuggerUrl") if isinstance(version, dict) else None
    parsed = urlsplit(ws or "")
    if (
        parsed.scheme != "ws"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.port != port
        or parsed.username
        or parsed.password
        or not parsed.path.startswith("/devtools/browser/")
    ):
        raise FetchError(f"Port {port} is not a local browser CDP endpoint.")
    return version


def wait_for(probe, timeout):
    deadline = time.monotonic() + timeout
    while True:
        result = probe()
        if result:
            return result
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.4)


def require_headless(args, version):
    """Do not attach to a normal GUI browser, or shut down another browser."""
    if os.name == "nt":
        # Some Chromium forks customize their User-Agent. Check the actual CDP
        # listener's process and launch mode instead of trusting that string.
        name = (
            args.browser_path.name if args.browser_path else "115chrome.exe"
        ).replace("'", "''")
        script = r"""
$owners = @(Get-NetTCPConnection -LocalPort PORT -State Listen -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess -Unique)
foreach ($owner in $owners) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$owner"
    if ($process.Name -ieq 'EXE_NAME') {
        if ($process.CommandLine -match '(^|[\s"])--headless(?:=new)?(?=$|[\s"])') {
            'headless'; exit
        }
        if ($process.CommandLine) { 'gui'; exit }
    }
}
'unknown'
""".replace("PORT", str(args.cdp_port)).replace("EXE_NAME", name)
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                errors="replace",
                check=True,
                timeout=max(10, args.timeout),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            mode = result.stdout.strip().lower()
        except (OSError, subprocess.SubprocessError):
            mode = "unknown"
        if mode == "gui":
            raise FetchError(
                "115 is running in normal GUI mode. Exit it normally before using zhihu-fetch."
            )
        if mode != "headless":
            raise FetchError(
                "Cannot confirm that the CDP listener is headless 115. Check the browser and port."
            )
    else:
        # Explicit executable override can be used for development on other OSes.
        product = (
            str(version.get("Browser", "")) + " " + str(version.get("User-Agent", ""))
        )
        if not re.search(r"Headless(?:Chrome|Chromium)", product, re.IGNORECASE):
            raise FetchError("CDP listener is not a confirmed headless browser.")
    return version["webSocketDebuggerUrl"]


def windows_browser_running(name):
    result = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return any(
        line.lower().startswith(f'"{name.lower()}",')
        for line in result.stdout.splitlines()
    )


def ensure_browser(args):
    version = discover(args.cdp_port)
    if version:
        ws = require_headless(args, version)
        print(
            f"Reusing existing headless 115 CDP: http://127.0.0.1:{args.cdp_port}",
            file=sys.stderr,
        )
        return ws
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise FetchError(
            "LOCALAPPDATA is required to locate the existing 115 user data."
        )
    root = Path(local) / "115Chrome"
    exe = (
        args.browser_path.expanduser().resolve()
        if args.browser_path
        else root / "Application" / "115chrome.exe"
    )
    data_dir = root / "User Data"
    if not exe.is_file():
        raise FetchError(f"115 browser executable not found: {exe}")
    if not (data_dir / "Default").is_dir():
        raise FetchError(
            f"Existing 115 Default profile not found: {data_dir / 'Default'}"
        )
    if os.name == "nt" and windows_browser_running(exe.name):
        version = wait_for(lambda: discover(args.cdp_port), args.timeout)
        if version:
            return require_headless(args, version)
        raise FetchError(
            "115 is already running without the requested CDP port. Exit it normally and retry."
        )
    print(f"Starting headless 115 browser: {exe}", file=sys.stderr)
    print(f"Using existing user data: {data_dir} (Default)", file=sys.stderr)
    subprocess.Popen(
        [
            str(exe),
            "--headless=new",
            f"--remote-debugging-port={args.cdp_port}",
            f"--user-data-dir={data_dir}",
            "--profile-directory=Default",
            "about:blank",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=(
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            if os.name == "nt"
            else 0
        ),
        start_new_session=os.name != "nt",
    )
    version = wait_for(lambda: discover(args.cdp_port), args.timeout)
    if not version:
        raise FetchError(
            "Headless 115 CDP did not become ready. Check its headless support and that the profile is not in use."
        )
    return require_headless(args, version)


class CDP:
    """Small synchronous client; owns a temporary tab, not the browser."""

    def __init__(self, ws_url, timeout):
        from websockets.sync.client import connect

        self.ws = connect(
            ws_url,
            proxy=None,
            open_timeout=timeout,
            close_timeout=2,
            ping_interval=None,
            max_size=32 * 1024 * 1024,
        )
        self.timeout = timeout
        self.seq = 0
        self.target = None
        self.session = None
        self.document_denied = None
        self.initial_document = None
        self.pending_403 = False

    def send(self, method, params=None, session=None, timeout=None):
        self.seq += 1
        request_id = self.seq
        message = {"id": request_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        self.ws.send(json.dumps(message))
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CDPError(f"CDP timed out: {method}")
            try:
                reply = json.loads(self.ws.recv(timeout=remaining))
            except TimeoutError as exc:
                raise CDPError(f"CDP timed out: {method}") from exc
            if reply.get("id") == request_id:
                if "error" in reply:
                    raise CDPError(
                        f"{method}: {reply['error'].get('message', 'CDP error')}"
                    )
                return reply.get("result", {})
            if (
                reply.get("sessionId") == self.session
                and reply.get("method") == "Network.responseReceived"
            ):
                params = reply.get("params", {})
                response = params.get("response", {})
                url = response.get("url", "")
                if (
                    params.get("type") != "Document"
                    or urlsplit(url).hostname != "www.zhihu.com"
                ):
                    continue
                status = response.get("status")
                if (params.get("frameId"), url) == self.initial_document:
                    # The browser can replace an initial 403 with a 200 on its
                    # own. Wait only for this exact main document, never retry.
                    if status == 403 and not self.pending_403:
                        self.pending_403 = True
                        continue
                    self.initial_document = None
                    if status == 200:
                        self.pending_403 = False
                if status in {401, 403, 429}:
                    self.document_denied = int(status)

    def check_document(self):
        if self.document_denied:
            raise AccessRestricted(
                f"Zhihu page denied access (HTTP {self.document_denied})."
            )

    def create_tab(self):
        self.target = self.send(
            "Target.createTarget",
            {"url": "about:blank", "background": True, "newWindow": False},
        )["targetId"]
        self.session = self.send(
            "Target.attachToTarget", {"targetId": self.target, "flatten": True}
        )["sessionId"]
        self.send("Page.enable", session=self.session)
        self.send("Network.enable", session=self.session)

    def navigate(self, url):
        self.document_denied = None
        tree = self.send("Page.getFrameTree", session=self.session)["frameTree"]
        self.initial_document = (tree["frame"]["id"], url)
        self.pending_403 = False
        result = self.send("Page.navigate", {"url": url}, self.session)
        if result.get("errorText"):
            raise CDPError(f"Page navigation failed: {result['errorText']}")
        self.check_document()

    def evaluate(self, expression, timeout=None):
        result = self.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
            self.session,
            timeout=timeout,
        )
        self.check_document()
        if result.get("exceptionDetails"):
            exc = result["exceptionDetails"]
            raise CDPError(
                exc.get("exception", {}).get("description")
                or exc.get("text")
                or "JavaScript error"
            )
        return result.get("result", {}).get("value")

    def close(self, keep_tab=False):
        # Cleanup is best-effort; log failures instead of masking collection results.
        try:
            if self.target and not keep_tab:
                # Do not close the final browser tab (which may exit the browser).
                tabs = self.send("Target.getTargets").get("targetInfos", [])
                if any(
                    t.get("type") == "page" and t.get("targetId") != self.target
                    for t in tabs
                ):
                    self.send("Target.closeTarget", {"targetId": self.target})
        except Exception as exc:  # noqa: BLE001
            print(f"Could not close temporary tab: {exc}", file=sys.stderr)
        finally:
            try:
                self.ws.close()
            except Exception as exc:  # noqa: BLE001
                print(f"Could not disconnect CDP: {exc}", file=sys.stderr)


def shutdown_browser(cdp, args):
    """Gracefully shut down an already-confirmed headless CDP browser."""
    from websockets.exceptions import ConnectionClosed

    try:
        try:
            cdp.send("Browser.close")
        except ConnectionClosed:
            # Chromium may close its transport before the reply is received.
            pass
    finally:
        # Browser.close handles all targets. Only disconnect the WebSocket here.
        cdp.close(keep_tab=True)
    name = args.browser_path.name if args.browser_path else "115chrome.exe"

    def exited():
        return discover(args.cdp_port) is None and (
            os.name != "nt" or not windows_browser_running(name)
        )

    if not wait_for(exited, args.timeout):
        raise FetchError(
            "Headless browser has not exited; wait before opening 115 normally."
        )
    print("Headless 115 browser closed. You can now open 115 normally.")


def stop_browser(args):
    """Explicitly shut down only a confirmed headless CDP browser."""
    version = discover(args.cdp_port)
    if not version:
        print("No headless CDP browser is listening on this port.")
        return
    ws = require_headless(args, version)
    shutdown_browser(CDP(ws, args.timeout), args)


PAGE_INFO = r"""(() => {
    const title = document.querySelector('h1')?.innerText?.trim()
        || document.querySelector('meta[property="og:title"]')?.content
        || document.title.trim();
    const detail = document.querySelector('.QuestionHeader-detail .RichText, .QuestionHeader-detail [itemprop="text"], .QuestionHeader-detail, [itemprop="description"]');
    const root = document.querySelector('.QuestionHeader') || document.querySelector('h1')?.closest('header');
    const comment = root && [...root.querySelectorAll('button')].find(e => /评论/.test(e.innerText || ''));
    return {
        url: location.href, ready: document.readyState, title,
        detail: detail?.innerHTML || '',
        comment_label: comment?.innerText || '',
        answer_count: document.querySelector('meta[itemprop="answerCount"]')?.content || null,
        blocked: /安全验证|人机验证|验证身份|访问受限|访问异常|403 Forbidden|请登录|登录知乎/.test(document.title)
            || /您当前请求存在异常|暂时限制本次访问/.test((document.body?.innerText || '').slice(0, 1000))
    };
})()"""


def open_page(cdp, url, args):
    cdp.navigate(url)
    expected = parse_url(url)
    last = {}

    def ready():
        nonlocal last
        try:
            last = cdp.evaluate(PAGE_INFO) or {}
        except CDPError as exc:
            if any(
                s in str(exc).lower()
                for s in (
                    "context was destroyed",
                    "cannot find context",
                    "target navigated",
                )
            ):
                return None
            raise
        if last.get("blocked"):
            raise AccessRestricted(
                "Zhihu is showing an access restriction or verification page."
            )
        if cdp.pending_403 or last.get("ready") == "loading":
            return None
        try:
            actual = parse_url(last.get("url", ""))
        except ValueError:
            return None
        title = (last.get("title") or "").strip()
        if (
            actual == expected
            and title
            and title not in {"知乎", "Zhihu", "知乎 - 有问题，就会有答案"}
        ):
            last["title"] = re.sub(r"\s*[-–]\s*知乎\s*$", "", title)
            return last
        return None

    result = wait_for(ready, args.timeout)
    if not result:
        if cdp.pending_403:
            raise AccessRestricted("Zhihu page denied access (HTTP 403).")
        raise FetchError(
            f"Cannot identify the requested page; URL={last.get('url')!r}, title={last.get('title')!r}."
        )
    return result


def api_url(path, params=None):
    return ORIGIN + path + ("?" + urlencode(params) if params else "")


def safe_next(value, path):
    if not isinstance(value, str) or not value:
        raise FetchError("Missing pagination URL.")
    url = urljoin(ORIGIN, value)
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "www.zhihu.com"
        or parsed.path != path
        or parsed.fragment
    ):
        raise FetchError("Unexpected pagination URL.")
    return url


class Reader:
    def __init__(self, cdp, args):
        self.cdp = cdp
        self.args = args
        self.last_request = None

    def get(self, url):
        if self.last_request is not None:
            time.sleep(max(0, self.args.delay - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        # A normal, read-only, same-origin request. No cookie extraction, signing,
        # custom authentication headers, retries or redirect to another origin.
        expression = f"""(async () => {{
            if (location.origin !== "https://www.zhihu.com") throw new Error("Unexpected page origin");
            const r = await fetch({json.dumps(url)}, {{credentials:"same-origin", redirect:"error",
                signal:AbortSignal.timeout({int(self.args.timeout * 1000)})}});
            return {{status:r.status, body:r.ok ? await r.text() : null}};
        }})()"""
        response = self.cdp.evaluate(expression, timeout=self.args.timeout + 5)
        if not isinstance(response, dict):
            raise FetchError("Unexpected API transport response.")
        status = response.get("status")
        if status in {401, 403, 429}:
            raise AccessRestricted(
                f"Zhihu restricted API access (HTTP {status}); stopped."
            )
        if status != 200:
            raise FetchError(f"Zhihu API returned HTTP {status}; stopped.")
        try:
            payload = json.loads(response["body"])
        except (ValueError, TypeError, KeyError) as exc:
            raise FetchError("Zhihu API did not return valid JSON.") from exc
        if not isinstance(payload, dict):
            raise FetchError("Unexpected API response.")
        if payload.get("error"):
            error = payload["error"]
            if isinstance(error, dict):
                code = error.get("code")
                message = str(error.get("message") or "")
                if str(code) == "40362" or re.search(
                    r"访问异常|请求存在异常|限制|验证|登录", message
                ):
                    raise AccessRestricted(
                        f"Zhihu denied access (code {code}); stopped."
                    )
                raise FetchError(f"Zhihu returned an API error (code {code}); stopped.")
            raise FetchError("Zhihu returned an API error; stopped.")
        return payload

    def pages(self, path, params, max_pages):
        url = api_url(path, params)
        visited = set()
        for _ in range(max_pages):
            url = safe_next(url, path)
            if url in visited:
                raise FetchError("Pagination loop detected.")
            visited.add(url)
            payload = self.get(url)
            data, paging = payload.get("data"), payload.get("paging")
            if (
                not isinstance(data, list)
                or not isinstance(paging, dict)
                or not isinstance(paging.get("is_end"), bool)
            ):
                raise FetchError("Unexpected list response: missing data or paging.")
            if not data and not paging["is_end"]:
                raise FetchError("Unexpected empty non-final page.")
            yield data, paging
            if paging["is_end"]:
                return
            url = safe_next(paging.get("next"), path)
        # Caller may stop before consuming this generator when its item limit is met.
        raise FetchError("Pagination safety limit reached.")


class PlainText(HTMLParser):
    BLOCKS: ClassVar[set[str]] = {
        "p",
        "div",
        "li",
        "blockquote",
        "h1",
        "h2",
        "h3",
        "h4",
        "pre",
        "br",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skip += 1
        elif not self.skip and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.skip = max(0, self.skip - 1)
        elif not self.skip and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

    def text(self):
        return re.sub(r"\n{3,}", "\n\n", "".join(self.parts)).strip()


def content_record(value):
    from markdownify import markdownify

    html = value if isinstance(value, str) else ""
    plain = PlainText()
    plain.feed(html)
    plain.close()
    return {
        "html": html,
        "text": plain.text(),
        "markdown": markdownify(
            html, heading_style="ATX", strip=["script", "style"]
        ).strip()
        or plain.text(),
    }


def numeric_id(value):
    # JSON is parsed in Python rather than the page's JavaScript runtime.
    if (
        isinstance(value, bool)
        or not isinstance(value, (str, int))
        or not re.fullmatch(r"\d+", str(value))
    ):
        raise FetchError("Unexpected non-numeric content ID.")
    return str(value)


def count(value):
    if isinstance(value, bool):
        return None
    try:
        result = int(value)
        return result if result >= 0 else None
    except (TypeError, ValueError):
        return None


def public_author(value):
    author = value if isinstance(value, dict) else {}
    if isinstance(author.get("member"), dict):
        author = author["member"]
    return {
        "id": str(author["id"]) if author.get("id") is not None else None,
        "name": author.get("name") or "",
        "url_token": author.get("url_token"),
    }


def answer_record(raw, qid):
    if not isinstance(raw, dict):
        raise FetchError("Unexpected answer record.")
    aid = numeric_id(raw.get("id"))
    question = raw.get("question") or {}
    if not isinstance(question, dict):
        raise FetchError("Unexpected question metadata.")
    if question.get("id") is not None and numeric_id(question["id"]) != qid:
        raise FetchError("Answer belongs to another question.")
    return {
        "id": aid,
        "url": f"{ORIGIN}/question/{qid}/answer/{aid}",
        "author": public_author(raw.get("author")),
        "created_time": raw.get("created_time"),
        "updated_time": raw.get("updated_time"),
        "voteup_count": count(raw.get("voteup_count")),
        "comment_count": count(raw.get("comment_count")),
        "content": content_record(raw.get("content")),
        "excerpt": raw.get("excerpt"),
        "content_need_truncated": bool(raw.get("content_need_truncated")),
        "comments": empty_comments(count(raw.get("comment_count"))),
    }


def empty_comments(total=None):
    return {"status": "not_fetched", "displayed_count": total, "items": []}


def new_data(info, qid, aid, args):
    m = re.fullmatch(r"\s*([\d,]+)\s*条?评论\s*", info.get("comment_label", ""))
    total = (
        count(m.group(1).replace(",", ""))
        if m
        else 0
        if info.get("comment_label") == "添加评论"
        else None
    )
    url = f"{ORIGIN}/question/{qid}"
    return {
        "schema_version": 2,
        "source_url": url + (f"/answer/{aid}" if aid else ""),
        "question_id": qid,
        "question_url": url,
        "requested_answer_id": aid,
        "fetched_at": datetime.now(UTC).isoformat(),
        "question": {
            "id": qid,
            "url": url,
            "title": info["title"],
            "detail": content_record(info["detail"]),
            "answer_count": count(info.get("answer_count")),
            "comment_count": total,
            "comments": empty_comments(total),
        },
        "answers": [],
        "capture": {
            "answers_status": "not_fetched",
            "max_answers": 1 if aid else args.max_answers,
            "max_comments_per_item": args.max_comments,
            "warnings": [],
            "stopped": False,
        },
    }


def update_question(question, raw):
    if not isinstance(raw, dict):
        return
    if raw.get("title"):
        question["title"] = raw["title"]
    if raw.get("detail"):
        question["detail"] = content_record(raw["detail"])
    if count(raw.get("answer_count")) is not None:
        question["answer_count"] = count(raw["answer_count"])
    if count(raw.get("comment_count")) is not None:
        question["comment_count"] = count(raw["comment_count"])
        question["comments"]["displayed_count"] = question["comment_count"]


def collect_answers(reader, data, args):
    qid, aid = data["question_id"], data["requested_answer_id"]
    capture = data["capture"]
    capture["answers_status"] = "partial"
    if aid:
        raw = reader.get(api_url(f"/api/v4/answers/{aid}", {"include": ANSWER_FIELDS}))
        record = answer_record(raw, qid)
        if record["id"] != aid:
            raise FetchError("Returned answer ID does not match the request.")
        update_question(data["question"], raw.get("question"))
        data["answers"].append(record)
        capture["answers_status"] = "single_answer"
        return
    path = f"/api/v4/questions/{qid}/answers"
    params = {
        "limit": min(20, args.max_answers),
        "offset": 0,
        "sort_by": "default",
        "include": "data[*]." + ANSWER_FIELDS,
    }
    seen = set()
    for raws, paging in reader.pages(path, params, max_pages=args.max_answers + 5):
        total = count(paging.get("totals"))
        if total is not None:
            data["question"]["answer_count"] = total
        for raw in raws:
            record = answer_record(raw, qid)
            if record["id"] in seen:
                continue
            seen.add(record["id"])
            update_question(data["question"], raw.get("question"))
            data["answers"].append(record)
            if len(seen) >= args.max_answers:
                break
        print(
            f"Answers: {len(seen)} / {data['question']['answer_count']}",
            file=sys.stderr,
            flush=True,
        )
        if paging["is_end"]:
            truncated = any(
                isinstance(raw, dict) and str(raw.get("id")) not in seen for raw in raws
            )
            if truncated or (
                len(seen) >= args.max_answers
                and total is not None
                and len(seen) < total
            ):
                capture["answers_status"] = "limit_reached"
            else:
                capture["answers_status"] = (
                    "complete" if total is None or len(seen) >= total else "partial"
                )
            return
        if len(seen) >= args.max_answers:
            capture["answers_status"] = "limit_reached"
            return


def comment_record(raw, parent=None):
    if not isinstance(raw, dict):
        raise FetchError("Unexpected comment record.")
    cid = numeric_id(raw.get("id"))
    parent_id = raw.get("reply_comment_id") or raw.get("parent_comment_id") or parent
    if parent_id in {0, "0", None, ""}:
        parent_id = parent
    return {
        "id": cid,
        "parent_id": str(parent_id) if parent_id else None,
        "is_reply": parent is not None or bool(parent_id),
        "author": public_author(raw.get("author")),
        "reply_to_author": public_author(raw.get("reply_to_author")),
        "created_time": raw.get("created_time"),
        "vote_count": count(raw.get("like_count", raw.get("vote_count"))),
        "child_comment_count": count(raw.get("child_comment_count")),
        "content": content_record(raw.get("content")),
    }


def collect_comments(reader, owner, kind, args):
    result = owner["comments"]
    limit = args.max_comments
    if not limit:
        result["status"] = "skipped"
        return
    if result["displayed_count"] == 0:
        result["status"] = "empty"
        return
    result["status"] = "partial"
    seen = set()
    root_path = f"/api/v4/comment_v5/{kind}/{owner['id']}/root_comment"

    def add(raw, parent=None):
        record = comment_record(raw, parent)
        if record["id"] not in seen and len(seen) < limit:
            seen.add(record["id"])
            result["items"].append(record)
        return record

    for roots, paging in reader.pages(
        root_path,
        {"limit": min(20, limit), "offset": "", "order_by": "score"},
        max_pages=limit + 5,
    ):
        if result["displayed_count"] is None:
            result["displayed_count"] = count(paging.get("totals"))
        for raw in roots:
            root = add(raw)
            children = raw.get("child_comments") or []
            if not isinstance(children, list):
                raise FetchError("Unexpected embedded replies.")
            child_ids = set()
            for child in children:
                if len(seen) >= limit:
                    break
                child_ids.add(add(child, root["id"])["id"])
            expected = root["child_comment_count"]
            if len(seen) < limit and expected is not None and expected > len(child_ids):
                child_path = f"/api/v4/comment_v5/comment/{root['id']}/child_comment"
                for replies, child_paging in reader.pages(
                    child_path,
                    {
                        "limit": min(20, limit - len(seen)),
                        "offset": "",
                        "order_by": "ts",
                    },
                    max_pages=limit + 5,
                ):
                    for reply in replies:
                        add(reply, root["id"])
                        if len(seen) >= limit:
                            break
                    if len(seen) >= limit or child_paging["is_end"]:
                        break
            if len(seen) >= limit:
                result["status"] = (
                    "complete"
                    if paging["is_end"] and result["displayed_count"] == len(seen)
                    else "limit_reached"
                )
                return
        if paging["is_end"]:
            total = result["displayed_count"]
            result["status"] = (
                "empty"
                if not seen
                else "complete"
                if total is None or len(seen) >= total
                else "partial"
            )
            return


def render_markdown(data):
    def render_comments(comments):
        lines = [f"评论（{len(comments['items'])} 条；{comments['status']}）", ""]
        for item in comments["items"]:
            author = item["author"]["name"] or "匿名"
            label = "回复 · " if item["is_reply"] else ""
            lines.extend([f"**{label}{author}**", "", item["content"]["markdown"], ""])
        return lines

    question = data["question"]
    lines = [
        "# " + question["title"],
        "",
        f"来源：{data['source_url']}",
        f"抓取时间：{data['fetched_at']}",
        f"回答：{len(data['answers'])} 条（{data['capture']['answers_status']}）",
        "",
    ]
    if question["detail"]["markdown"]:
        lines.extend(["## 问题描述", "", question["detail"]["markdown"], ""])
    lines.extend(["## 问题评论", "", *render_comments(question["comments"])])
    for i, answer in enumerate(data["answers"], 1):
        lines.extend(
            [
                f"## 回答 {i} · {answer['author']['name'] or '匿名'}",
                "",
                answer["url"],
                "",
                f"赞同：{answer['voteup_count'] if answer['voteup_count'] is not None else '未知'}",
                "",
                answer["content"]["markdown"],
                "",
                "### 回答评论",
                "",
                *render_comments(answer["comments"]),
            ]
        )
    if data["capture"]["warnings"]:
        lines.extend(
            ["## 采集备注", "", *["- " + s for s in data["capture"]["warnings"]], ""]
        )
    return "\n".join(lines).rstrip() + "\n"


def write_results(data, directory):
    directory.mkdir(parents=True, exist_ok=True)
    name = (
        "answer-" + data["requested_answer_id"]
        if data["requested_answer_id"]
        else "question-" + data["question_id"]
    )
    md, js = directory / (name + ".md"), directory / (name + ".json")
    for path, text in (
        (md, render_markdown(data)),
        (js, json.dumps(data, ensure_ascii=False, indent=2) + "\n"),
    ):
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return md, js


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "url", nargs="?", help="Zhihu question ID or question/answer URL"
    )
    parser.add_argument(
        "--stop-browser",
        action="store_true",
        help="Gracefully close the headless 115 instance",
    )
    parser.add_argument("--cdp-port", type=int, default=9222)
    parser.add_argument(
        "--browser-path", type=Path, help="Override the 115 browser executable"
    )
    parser.add_argument("--output-dir", type=Path, default=Path("data") / "zhihu")
    parser.add_argument("--max-answers", type=int, default=10)
    parser.add_argument(
        "--max-comments",
        type=int,
        default=30,
        help="Maximum comments (including replies) per question/answer; zero skips comments",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.2,
        help="Minimum interval between API requests in seconds (>=1)",
    )
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument(
        "--keep-browser",
        action="store_true",
        help="Keep the headless browser running after collection (default: close)",
    )
    parser.add_argument(
        "--keep-tab",
        action="store_true",
        help="Keep the collector tab and browser for inspection",
    )
    args = parser.parse_args()
    if args.stop_browser and args.url:
        parser.error("--stop-browser does not accept a question URL.")
    if not args.stop_browser and not args.url:
        parser.error("A question URL/ID or --stop-browser is required.")
    if not (
        1 <= args.cdp_port <= 65535
        and args.max_answers >= 1
        and args.max_comments >= 0
        and args.timeout > 0
        and args.delay >= 1
    ):
        parser.error("Invalid limits; --delay must be at least 1 second.")
    from websockets.exceptions import WebSocketException

    if args.stop_browser:
        try:
            stop_browser(args)
            return 0
        except (
            FetchError,
            OSError,
            WebSocketException,
            subprocess.SubprocessError,
        ) as exc:
            print(f"zhihu-fetch: {exc}", file=sys.stderr)
            return 1
    try:
        qid, aid = parse_url(args.url)
    except ValueError as exc:
        parser.error(str(exc))
    cdp = None
    data = None
    failed = False
    try:
        cdp = CDP(ensure_browser(args), args.timeout)
        cdp.create_tab()
        url = f"{ORIGIN}/question/{qid}" + (f"/answer/{aid}" if aid else "")
        info = open_page(cdp, url, args)
        data = new_data(info, qid, aid, args)
        reader = Reader(cdp, args)
        collect_answers(reader, data, args)
        # Capture answers before comments so access errors leave useful partial output.
        collect_comments(reader, data["question"], "questions", args)
        for answer in data["answers"]:
            print(f"Comments: answer {answer['id']}", file=sys.stderr, flush=True)
            collect_comments(reader, answer, "answers", args)
    except (FetchError, OSError, WebSocketException, subprocess.SubprocessError) as exc:
        print(f"zhihu-fetch: {exc}", file=sys.stderr)
        failed = True
        if data is not None:
            data["capture"]["stopped"] = True
            data["capture"]["warnings"].append(str(exc))
    finally:
        if cdp:
            if args.keep_browser or args.keep_tab:
                cdp.close(keep_tab=args.keep_tab)
            else:
                try:
                    shutdown_browser(cdp, args)
                except (
                    FetchError,
                    OSError,
                    WebSocketException,
                    subprocess.SubprocessError,
                ) as exc:
                    print(
                        f"zhihu-fetch: browser shutdown failed: {exc}", file=sys.stderr
                    )
                    failed = True
    if data is not None:
        try:
            md, js = write_results(data, args.output_dir.expanduser().resolve())
            print(f"Markdown: {md}\nJSON: {js}")
            print(
                f"Answers: {len(data['answers'])}; status: {data['capture']['answers_status']}"
            )
        except OSError as exc:
            print(f"zhihu-fetch: cannot write output: {exc}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    if "PYTHONIOENCODING" not in os.environ:
        os.environ["PYTHONIOENCODING"] = "utf-8"
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if isinstance(stream, TextIOWrapper):
                stream.reconfigure(encoding="utf-8", errors=stream.errors)
    raise SystemExit(main())
