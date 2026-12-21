# /// script
# requires-python = ">=3.12"
# dependencies = ["selenium>=4.30", "markdownify>=0.14"]
# ///
"""Fetch a Zhihu question or answer using an existing Firefox login."""

import argparse
import configparser
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import sys
import time
from urllib.parse import urlsplit


# Read rendered DOM only. The browser performs all website requests.
DOM = r"""
const action = arguments[0], arg = arguments[1], extra = arguments[2];
const ANSWER = ".AnswerItem, [itemprop='suggestedAnswer'], [itemprop='acceptedAnswer'], [itemtype$='/Answer']";
const COMMENT = ".CommentItemV2, .CommentItem, .ReplyItem, .comment-item, [data-comment-id], [data-testid='comment-item'], [id^='comment-']";
const PANEL = ".Comments-container, .CommentsV2, .CommentListV2, .CommentList, [class*='CommentList'], [role='dialog']";
const visible = e => e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== "hidden";
const all = (root, selector) => Array.from(root.querySelectorAll(selector));
const find = (root, selectors) => {
    if (!root) return null;
    for (const selector of selectors) {
        const e = root.querySelector(selector);
        if (e) return e;
    }
    return null;
};
const text = e => e ? (e.innerText || e.textContent || "").trim() : "";
const label = e => [text(e), e.getAttribute("aria-label"), e.getAttribute("title")].filter(Boolean).join(" ");
const meta = (root, name) => {
    const e = root.querySelector('meta[itemprop="' + name + '"]');
    return e ? e.content : null;
};
const absolute = value => {
    try {
        const u = new URL(value, document.baseURI);
        return /^(https?):$/.test(u.protocol) ? u.href : null;
    } catch (_) { return null; }
};
const body = e => {
    if (!e) return {text:"", html:""};
    const c = e.cloneNode(true);
    for (const n of all(c, "script,style,noscript,button,[role='button'],.ContentItem-actions,.Comments-container,.ReplyItem")) n.remove();
    for (const n of all(c, "a[href]")) {
        const href = absolute(n.getAttribute("href"));
        if (href) n.setAttribute("href", href); else n.removeAttribute("href");
    }
    for (const n of all(c, "img")) {
        const src = n.getAttribute("data-original") || n.getAttribute("data-src") || n.getAttribute("src");
        const u = src && absolute(src);
        if (u) n.setAttribute("src", u); else n.remove();
    }
    return {text:text(e), html:c.innerHTML};
};
const questionRoot = () => document.querySelector(".QuestionHeader") || document.querySelector(".QuestionHeader-title")?.closest("header") || document.querySelector(".QuestionHeader-title")?.parentElement || null;
const cards = () => all(document, ANSWER).filter(e => visible(e) && !e.parentElement?.closest(ANSWER));
const answerId = e => {
    const url = meta(e, "url");
    const links = all(e, ".ContentItem-time a[href], .AnswerItem-meta a[href], a[itemprop='url']");
    for (const value of [url, ...links.map(a => a.href)]) {
        const m = (value || "").match(/\/answer\/(\d+)/);
        if (m) return m[1];
    }
    const candidates = [e, ...all(e, "[data-zop], [data-answer-id]")];
    for (const candidate of candidates) {
        const value = candidate.getAttribute("data-answer-id");
        if (value && /^\d+$/.test(value)) return value;
        // Extract ID as a string: JS numbers lose precision on 19-digit IDs.
        const m = (candidate.getAttribute("data-zop") || "").match(/"itemId"\s*:\s*"?(\d+)/);
        if (m) return m[1];
    }
    return null;
};
const author = (e, selectors) => {
    const node = find(e, selectors);
    const a = node?.matches("a[href]") ? node : node?.querySelector("a[href]");
    return {name:text(node) || null, url:a ? absolute(a.getAttribute("href")) : null};
};
const commentButton = owner => {
    if (!owner) return null;
    let scope = find(owner, [".ContentItem-actions", ".QuestionHeader-footer", ".QuestionHeader-actions"]) || owner;
    return all(scope, "button,[role='button']").find(e => visible(e) &&
        /^(?:\d[\d,.\s万千]*条?\s*评论|添加评论|查看评论|展开评论|评论|收起评论)(?:\s|$)/.test(label(e).trim())) || null;
};
const commentLabel = owner => text(commentButton(owner)) || null;
const commentId = e => {
    const data = e.getAttribute("data-comment-id");
    if (data) return data;
    return (e.id || "").match(/^(?:comment[-_]?)(\d+)$/i)?.[1] || null;
};
const panels = root => all(root || document, PANEL).filter(e => visible(e) &&
    (!e.matches("[role='dialog']") || /评论/.test(text(e).slice(0,300))) &&
    !e.parentElement?.closest(PANEL));
const commentRows = panel => all(panel, COMMENT).filter(e => visible(e) &&
    (!e.matches("[id^='comment-']") || commentId(e) || e.matches(".CommentItemV2,.CommentItem,.ReplyItem,.comment-item,[data-comment-id],[data-testid='comment-item']")) &&
    !(e.parentElement?.closest(COMMENT) && !e.matches(".ReplyItem") &&
      e.parentElement.closest(COMMENT).contains(e) &&
      !e.matches("[data-comment-id]")));
const button = (root, kind) => {
    const patterns = {
        expand: /^(?:展开(?:全文|全部|阅读)?|显示全部|阅读全文|查看全部(?:内容|回答)?)[\s\u200b]*$/,
        more_answers: /^(?:查看更多回答|加载更多回答|更多回答|下一页)[\s\u200b]*$/,
        more_comments: /^(?:查看|加载|显示)?(?:更多评论|下一页|加载更多|查看更多)[\s\u200b]*$/,
    };
    const scope = root || (kind === "more_answers" ? document.querySelector(".Question-main, .QuestionAnswers") : null) || document;
    return all(scope, "button, [role='button'], a").find(e =>
        visible(e) && patterns[kind].test(text(e))) || null;
};

switch(action) {
case "blocked":
    return /^(?:知乎[\s-]*|)(?:安全验证|人机验证|验证身份|请登录|登录知乎|访问受限|访问异常|403 Forbidden)/.test(document.title.trim())
        || all(document, ".SignFlow, .Captcha, .Unhuman").some(visible);
case "question_root": return questionRoot();
case "question": {
    const root = questionRoot();
    if (!root) return null;
    const title = text(find(root, [".QuestionHeader-title", "h1"]));
    if (!title) return null;
    const detail = find(root, [".QuestionHeader-detail .RichText", ".QuestionHeader-detail [itemprop='text']", ".QuestionHeader-detail"]);
    return {
        title, detail:body(detail), comment_label:commentLabel(root),
        answer_count:meta(document, "answerCount"),
        answer_count_text:text(find(document, [".QuestionAnswers-answerCount", ".List-headerText"])) || null
    };
}
case "answer_ids": return cards().map(answerId).filter(Boolean);
case "answer_root": {
    const found = cards().find(e => answerId(e) === arg);
    // A dedicated answer page can contain exactly one answer without an exposed ID.
    return found || (cards().length === 1 && !answerId(cards()[0]) ? cards()[0] : null);
}
case "answer": {
    const root = arg;
    const content = find(root, [".RichContent-inner .RichText", "[itemprop='text']", ".RichContent-inner", ".RichText"]);
    if (!content) return null;
    return {
        id:answerId(root),
        author:author(root, [".AuthorInfo-name a", ".AuthorInfo-name", ".UserLink", ".ContentItem-authorInfo a[href*='/people/']"]),
        content:body(content), vote_count:meta(root,"upvoteCount"),
        vote_text:text(find(root, [".VoteButton--up", ".Voters"])) || null,
        published_at:meta(root,"datePublished"), updated_at:meta(root,"dateModified"),
        time_text:text(find(root, [".ContentItem-time", ".AnswerItem-meta"])) || null,
        comment_label:commentLabel(root)
    };
}
case "button": return button(arg,extra);
case "comment_button": return commentButton(arg);
case "panels": return panels(arg);
case "comments": {
    const panel = arg;
    return commentRows(panel).map(e => {
        const message = find(e, [".CommentItemV2-content", ".CommentItem-content", ".ReplyItem-content", ".CommentContent", ".CommentRichText", "[data-testid='comment-content']", "[class*='CommentContent']", ".RichText"]);
        if (!message || !text(message)) return null;
        const parent = e.parentElement?.closest(COMMENT);
        return {
            id:commentId(e), parent_id:parent ? commentId(parent) : null,
            is_reply:Boolean(parent) || e.matches(".ReplyItem") || Boolean(e.closest(".NestComment--child")),
            author:author(e, [".CommentItemV2-author", ".CommentItem-author", ".ReplyItem-author", "a[href*='/people/']", ".UserLink"]),
            content:body(message),
            time_text:text(find(e, ["time", ".CommentItemV2-time", ".CommentItem-time", ".ReplyItem-time", "[class*='CommentTime']"])) || null,
            vote_text:text(find(e, [".VoteButton", "button[aria-label*='赞']"])) || null
        };
    }).filter(Boolean);
}
case "scroll": {
    const panel = arg;
    if (!panel) {
        const answers = cards();
        if (answers.length) answers[answers.length-1].scrollIntoView({block:"end"});
        window.scrollBy(0, Math.max(window.innerHeight * 0.9, 480));
        return;
    }
    // Scroll the actual comments viewport, including a portal/modal ancestor.
    const candidates = [panel, ...all(panel,"div")];
    for (let p=panel.parentElement; p && p !== document.body; p=p.parentElement) candidates.push(p);
    const scrollable = candidates.find(e => e.clientHeight > 80 && e.scrollHeight > e.clientHeight + 16 &&
        /auto|scroll/.test(getComputedStyle(e).overflowY));
    if (scrollable) scrollable.scrollBy(0, Math.max(scrollable.clientHeight * 0.9, 200));
    else {
        const rows = commentRows(panel);
        if (rows.length) rows[rows.length-1].scrollIntoView({block:"end"});
        window.scrollBy(0, Math.max(window.innerHeight * 0.7, 350));
    }
}
}
"""


class FetchError(RuntimeError):
    pass


def parse_url(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in {"zhihu.com", "www.zhihu.com", "m.zhihu.com"}:
        raise ValueError("Use an https://www.zhihu.com/question/... URL.")
    if parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError("Invalid Zhihu URL.")
    match = re.fullmatch(r"/question/(\d+)(?:/answer/(\d+)|/answers/(?:updated|default))?/?", parsed.path)
    if not match:
        raise ValueError("Only Zhihu question and question/answer URLs are supported.")
    question_id, answer_id = match.groups()
    return question_id, answer_id


def firefox_profile(requested, root=None):
    """Find the official Firefox profile, without inspecting its cookies."""
    if root is None:
        if os.name == "nt":
            root = Path(os.environ["APPDATA"]) / "Mozilla" / "Firefox"
        else:
            root = Path.home() / ".mozilla" / "firefox"
    root = Path(root)
    if requested:
        path = Path(requested).expanduser()
        if path.is_dir():
            return path.resolve()
    config = configparser.ConfigParser(interpolation=None)
    config.read(root / "profiles.ini", encoding="utf-8-sig")
    profiles = {}
    defaults = []
    for name in config.sections():
        section = config[name]
        if not name.startswith("Profile") or not section.get("Path"):
            continue
        path = Path(section["Path"])
        if section.get("IsRelative", "1") == "1":
            path = root / path
        if not path.is_dir():
            continue
        path = path.resolve()
        profiles[section.get("Name", name)] = path
        if section.get("Default") == "1":
            defaults.append(path)
    if requested:
        if requested in profiles:
            return profiles[requested]
        raise FetchError(f"Firefox profile not found: {requested}")
    install_defaults = []
    for name in config.sections():
        if name.startswith("Install") and config[name].get("Default"):
            path = Path(config[name]["Default"])
            if not path.is_absolute():
                path = root / path
            if path.is_dir():
                install_defaults.append(path.resolve())
    for candidates in (install_defaults, defaults, list(profiles.values())):
        unique = list(dict.fromkeys(candidates))
        if len(unique) == 1:
            return unique[0]
        if len(unique) > 1:
            choices = ", ".join(profiles) or "(give the full profile directory)"
            raise FetchError(f"Multiple Firefox profiles found; use --profile NAME/PATH. Profiles: {choices}")
    raise FetchError("No Firefox profile found. Open Firefox, sign in to Zhihu, then retry.")


def dom(driver, action, arg=None, extra=None):
    return driver.execute_script(DOM, action, arg, extra)


def wait_for(get_value, timeout):
    until = time.monotonic() + timeout
    while True:
        value = get_value()
        if value:
            return value
        if time.monotonic() >= until:
            return None
        time.sleep(0.4)


def check_access(driver):
    try:
        parse_url(driver.current_url)
    except ValueError as exc:
        raise FetchError("Zhihu redirected away from the requested page. Check login/verification in Firefox.") from exc
    if dom(driver, "blocked"):
        raise FetchError("Zhihu is showing a login or security verification page. Complete it manually in Firefox and retry.")


def open_page(driver, url, args):
    driver.get(url)
    # On a normal page the question header appears after the page is rendered.
    def ready():
        check_access(driver)
        return dom(driver, "question")
    question = wait_for(ready, args.timeout)
    if parse_url(driver.current_url) != parse_url(url):
        raise FetchError("Zhihu redirected to another question or answer.")
    if question is None:
        raise FetchError("Question header not found; the page may be blocked, unavailable, or its layout changed.")
    return question


def click(driver, element):
    if element is None:
        return False
    try:
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", element)
        element.click()
        return True
    except Exception as exc:
        # Only real visible browser controls are clicked. Do not use a forced JS click.
        print(f"Could not open/expand page control ({type(exc).__name__}).", file=sys.stderr)
        return False


def exact_count(value):
    if value is None:
        return None
    m = re.fullmatch(r"\s*([\d,]+)\s*(?:条?评论|个?回答)?\s*", str(value))
    return int(m.group(1).replace(",", "")) if m else None


def content_record(record):
    from markdownify import markdownify
    return {
        "text": record.get("text", ""),
        "markdown": markdownify(record.get("html", ""), heading_style="ATX").strip() or record.get("text", ""),
    }


def collect_answer_ids(driver, args, question):
    ids = {}
    unchanged = 0
    for _ in range(args.max_scrolls + 1):
        check_access(driver)
        old = len(ids)
        for answer_id in dom(driver, "answer_ids"):
            ids.setdefault(answer_id, None)
            if len(ids) >= args.max_answers:
                return list(ids), "limit_reached"
        if len(ids) == old:
            unchanged += 1
        else:
            unchanged = 0
        if unchanged >= 3:
            break
        more = dom(driver, "button", None, "more_answers")
        if not click(driver, more):
            dom(driver, "scroll")
        time.sleep(args.delay)
    total = exact_count(question.get("answer_count"))
    if total is None:
        total = exact_count(question.get("answer_count_text"))
    if total is not None and len(ids) >= total:
        status = "count_matched"
    elif total is not None and len(ids) < total:
        status = "partial"
    else:
        status = "visible_only"
    return list(ids), status


def collect_comments(driver, owner, label, args):
    result = {"status": "skipped", "displayed_count": exact_count(label), "items": []}
    if args.max_comments == 0:
        return result
    if owner is None:
        result["status"] = "unavailable"
        return result
    if result["displayed_count"] == 0 or label == "添加评论":
        result["status"] = "empty"
        return result

    existing = dom(driver, "panels", owner)
    if existing:
        panel = existing[0]
    else:
        before = {e.id for e in dom(driver, "panels")}
        if not click(driver, dom(driver, "comment_button", owner)):
            result["status"] = "unavailable"
            return result

        def opened():
            check_access(driver)
            newer = [e for e in dom(driver, "panels") if e.id not in before]
            return newer[0] if newer else None
        panel = wait_for(opened, args.timeout)
        if panel is None:
            result["status"] = "unavailable"
            return result

    items = {}
    unchanged = 0
    for _ in range(args.max_scrolls + 1):
        check_access(driver)
        old = len(items)
        try:
            for item in dom(driver, "comments", panel):
                key = item["id"] or (item["author"]["name"], item.get("time_text"), item["content"]["text"], item.get("parent_id"))
                if key not in items:
                    item["content"] = content_record(item["content"])
                    items[key] = item
                if len(items) >= args.max_comments:
                    break
            if len(items) >= args.max_comments:
                result["status"] = "limit_reached"
                break
            unchanged = unchanged + 1 if len(items) == old else 0
            if unchanged >= 3:
                break
            more = dom(driver, "button", panel, "more_comments")
            if not click(driver, more):
                dom(driver, "scroll", panel)
            time.sleep(args.delay)
        except Exception as exc:
            result["status"] = "partial" if items else "unavailable"
            result["error"] = f"Comment panel changed or became unavailable ({type(exc).__name__})."
            break
    result["items"] = list(items.values())
    if result["status"] == "skipped":
        total = result["displayed_count"]
        result["status"] = (
            "count_matched" if total is not None and len(items) >= total
            else "partial" if total is not None and len(items) < total
            else "visible_only" if items else "unavailable"
        )
    return result


def fetch_question(driver, url, qid, aid, args):
    question = open_page(driver, url, args)
    root = dom(driver, "question_root")
    if root is not None and click(driver, dom(driver, "button", root, "expand")):
        time.sleep(args.delay)
        question = dom(driver, "question") or question
        root = dom(driver, "question_root")
    if aid:
        ids, answer_status = [aid], "single_answer"
    else:
        ids, answer_status = collect_answer_ids(driver, args, question)
    # Return to the top before opening question comments. This does not use private APIs.
    if not aid:
        driver.execute_script("window.scrollTo(0, 0);")
    root = dom(driver, "question_root")
    question["detail"] = content_record(question["detail"])
    # A direct answer URL may not expose the question-level comment action.
    question["comments"] = collect_comments(driver, root, question["comment_label"], args)
    answers = []
    warnings = []
    if question["comments"]["status"] in {"unavailable", "partial"}:
        warnings.append(f"Question comments: {question['comments']['status']}")
    for index, answer_id in enumerate(ids, 1):
        answer_url = f"https://www.zhihu.com/question/{qid}/answer/{answer_id}"
        print(f"[{index}/{len(ids)}] Answer {answer_id}", file=sys.stderr, flush=True)
        try:
            open_page(driver, answer_url, args)
            if parse_url(driver.current_url) != (qid, answer_id):
                raise FetchError("Answer page redirected to another page.")
            owner = wait_for(lambda: dom(driver, "answer_root", answer_id), args.timeout)
            if owner is None:
                raise FetchError("Answer card not found.")
            if click(driver, dom(driver, "button", owner, "expand")):
                time.sleep(args.delay)
                owner = dom(driver, "answer_root", answer_id) or owner
            answer = dom(driver, "answer", owner)
            if not answer or not (answer["content"]["text"] or answer["content"]["html"]):
                raise FetchError("Answer body not found.")
            answer["id"] = answer_id
            answer["url"] = answer_url
            answer["content"] = content_record(answer["content"])
            answer["comments"] = collect_comments(driver, owner, answer["comment_label"], args)
            if answer["comments"]["status"] in {"unavailable", "partial"}:
                warnings.append(f"Answer {answer_id} comments: {answer['comments']['status']}")
            answers.append(answer)
        except FetchError as exc:
            warnings.append(f"Answer {answer_id}: {exc}")
            # Stop if access requires manual login or verification.
            if "verification" in str(exc) or "redirected" in str(exc):
                break
        time.sleep(args.delay)
    if len(answers) < len(ids):
        answer_status = "partial"
    if not ids and not aid and exact_count(question.get("answer_count")) != 0:
        warnings.append("No answer IDs found; the question may be empty, blocked, or its layout changed.")
    return {
        "schema_version": 1,
        "source_url": url,
        "question_id": qid,
        "question_url": f"https://www.zhihu.com/question/{qid}",
        "requested_answer_id": aid,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "question": question,
        "answers": answers,
        "capture": {
            "answers_status": answer_status,
            "max_answers": 1 if aid else args.max_answers,
            "max_comments_per_item": args.max_comments,
            "warnings": warnings,
        },
    }


def render_markdown(data):
    def comment_lines(comments):
        lines = [f"评论（采集 {len(comments['items'])} 条；状态：{comments['status']}）", ""]
        for item in comments["items"]:
            name = item["author"]["name"] or "匿名"
            prefix = "回复 · " if item.get("is_reply") else ""
            details = " · ".join(str(v) for v in (item.get("time_text"), item.get("vote_text")) if v)
            lines += [f"**{prefix}{name}**" + (f" · {details}" if details else ""), item["content"]["markdown"], ""]
        return lines

    q = data["question"]
    lines = [
        "# " + q["title"], "", f"来源：{data['source_url']}",
        f"抓取时间：{data['fetched_at']}",
        f"回答采集：{len(data['answers'])} 条（{data['capture']['answers_status']}）", "",
    ]
    if q["detail"]["markdown"]:
        lines += ["## 问题描述", "", q["detail"]["markdown"], ""]
    lines += ["## 问题评论", "", *comment_lines(q["comments"])]
    for index, a in enumerate(data["answers"], 1):
        author = a["author"]["name"] or "匿名"
        lines += [f"## 回答 {index} · {author}", "", a["url"], ""]
        if a.get("vote_count") is not None or a.get("vote_text"):
            votes = a["vote_count"] if a.get("vote_count") is not None else a.get("vote_text")
            lines += [f"赞同：{votes}", ""]
        if a.get("time_text"):
            lines += [a["time_text"], ""]
        lines += [a["content"]["markdown"], "", "### 回答评论", "", *comment_lines(a["comments"])]
    if data["capture"]["warnings"]:
        lines += ["## 采集备注", "", *["- " + x for x in data["capture"]["warnings"]], ""]
    return "\n".join(lines).rstrip() + "\n"


def write_results(data, output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    name = (f"answer-{data['requested_answer_id']}" if data["requested_answer_id"]
            else f"question-{data['question_id']}")
    md = output_dir / (name + ".md")
    js = output_dir / (name + ".json")
    md.write_text(render_markdown(data), encoding="utf-8")
    js.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return md, js


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Zhihu question or question/answer URL")
    parser.add_argument("--profile", help="Firefox profile name or directory (default: installed profile)")
    parser.add_argument("--output-dir", type=Path, default=Path("data") / "zhihu")
    parser.add_argument("--max-answers", type=int, default=10, help="Maximum answers per question (default: 10)")
    parser.add_argument("--max-comments", type=int, default=30, help="Maximum comments per question/answer; 0 skips comments")
    parser.add_argument("--max-scrolls", type=int, default=12, help="Maximum scroll rounds per list")
    parser.add_argument("--timeout", type=float, default=20, help="Page/element wait timeout in seconds")
    parser.add_argument("--delay", type=float, default=1.2, help="Pause between normal browser actions in seconds")
    parser.add_argument("--headed", action="store_true", help="Show Firefox instead of headless mode")
    args = parser.parse_args()
    try:
        qid, aid = parse_url(args.url)
        args.url = "https://www.zhihu.com" + urlsplit(args.url).path.rstrip("/")
    except ValueError as exc:
        parser.error(str(exc))
    if args.max_answers < 1 or args.max_comments < 0 or args.max_scrolls < 1 or args.timeout <= 0 or args.delay < 0.5:
        parser.error("Limits must be positive (comments may be 0); --delay must be at least 0.5 seconds.")
    try:
        profile = firefox_profile(args.profile)
    except FetchError as exc:
        parser.error(str(exc))

    if not (profile / "prefs.js").is_file() and not (profile / "cookies.sqlite").is_file():
        parser.error(f"Not an initialized Firefox profile: {profile}")

    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache")
    os.environ.setdefault("SE_CACHE_PATH", str(local / "Selenium"))
    from selenium import webdriver
    from selenium.webdriver.firefox.options import Options
    from selenium.webdriver.firefox.service import Service
    from selenium.common.exceptions import WebDriverException

    options = Options()
    if not args.headed:
        options.add_argument("-headless")
    print(f"Firefox profile: {profile}", file=sys.stderr)
    print("Using the existing Firefox profile directly. Close any Firefox instance using this profile first.", file=sys.stderr)
    options.add_argument("--profile")
    options.add_argument(str(profile))
    driver = None
    try:
        # geckodriver needs an explicit Marionette port for an in-place profile.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as port_socket:
            port_socket.bind(("127.0.0.1", 0))
            marionette_port = port_socket.getsockname()[1]
            service = Service(service_args=["--marionette-port", str(marionette_port)])
        driver = webdriver.Firefox(options=options, service=service)
        driver.set_page_load_timeout(args.timeout + 20)
        data = fetch_question(driver, args.url, qid, aid, args)
        md, js = write_results(data, args.output_dir.expanduser().resolve())
        print(f"Markdown: {md}")
        print(f"JSON: {js}")
        print(f"Answers: {len(data['answers'])}; status: {data['capture']['answers_status']}")
        for warning in data["capture"]["warnings"]:
            print(f"Warning: {warning}", file=sys.stderr)
        if aid and not data["answers"]:
            return 1
        return 0
    except (FetchError, WebDriverException, OSError) as exc:
        print(f"zhihu-fetch: {exc}", file=sys.stderr)
        return 1
    finally:
        if driver is not None:
            try:
                driver.quit()
            except WebDriverException:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
