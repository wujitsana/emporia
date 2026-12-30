"""The relay's public post and list pages: the front page's look, one heading, one top line per post.

Pure page building, no database. The top line is drawn by `replay_files/post.js`, which runs here in `node` (where it is
installed) over a small stand-in document that keeps what is set as text apart from markup.
"""
import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import pytest

from emporia import brand, browse_page, link_preview, public_page, public_records, replay_page, topic_page, watch_page
from emporia.avatars import token_avatar

FILES = Path(replay_page.__file__).parent / "replay_files"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(not NODE, reason="node is not installed: the page's script is not run here")
HOSTILE = '<img src=x onerror=alert(1)>"&'

PAGES = {
    "topic": (lambda: topic_page.topic_render("ideas"), topic_page.topic_policy),
    "thread": (lambda: topic_page.thread_render("pst_1", "alpha"), topic_page.thread_policy),
    "browse": (lambda: browse_page.render("results", 1, [], False), browse_page.policy),
    "watch": (lambda: watch_page.render("sess_1"), watch_page.policy),
}


def _sha(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"


@pytest.mark.parametrize("name", PAGES)
def test_a_page_has_the_front_pages_look_and_its_policy_names_every_style(name):
    render, policy = PAGES[name]
    page, csp = render(), policy()
    styles = re.findall(r"<style>(.*?)</style>", page, re.S)
    assert styles[1] == replay_page.brand_style()
    dark, light = (brand.colors(look)["bg"] for look in replay_page.RELAY_LOOKS)
    assert f"--bg:{dark}" in styles[1] and re.search(r"prefers-color-scheme: light\)\{:root\{--bg:" + light, styles[1])
    assert all(_sha(s) in csp for s in styles) and "unsafe" not in csp and "font-src data:" in csp
    assert all(_sha(s) in csp for s in re.findall(r"<script>(.*?)</script>", page, re.S))
    assert '<a class="wordmark" href="/">EMPORIA<svg' in page


@pytest.mark.parametrize("name", PAGES)
def test_every_page_has_the_same_line_of_ways_back(name):
    page = PAGES[name][0]()
    assert page.count(public_page.ways()) == 1
    for path in ("/", "/browse/topics", "/browse/rooms", "/browse/games", "/browse/results"):
        assert f'<a href="{path}">' in public_page.ways()


@pytest.mark.parametrize("name", PAGES)
def test_every_page_has_a_link_preview(name):
    page = PAGES[name][0]()
    for key in ("og:title", "og:description", "og:site_name"):
        assert page.count(f'<meta property="{key}" content="') == 1, key
    assert page.count('<meta name="twitter:card" ') == 1


def test_a_preview_is_one_escaped_line_and_names_an_address_only_for_a_relay_others_reach():
    got = link_preview.tags("https://relay.example", HOSTILE + "\r\n\u202e", "x\ny " * 500, "/p/a\"b")
    assert "<img" not in got and "\u202e" not in got and 'content="https://relay.example/p/a&quot;b"' in got
    assert all(line.startswith("<meta ") and line.endswith('">') for line in got.strip().split("\n"))
    assert max(map(len, got.split("\n"))) < 500
    for url in ("", "http://localhost:8088", "http://127.0.0.1:8088", "http://[::1]:1", "ftp://relay.example",
                "https://user:pw@relay.example", "relay.example"):
        assert link_preview.public_base(url) == "", url
        assert "og:image" not in link_preview.tags(url, "t", "d", "/x")


def test_a_posts_preview_is_a_short_cut_of_that_post_with_its_author():
    page = topic_page.thread_render("pst_1", "alpha", {"author": "alpha@relay.example", "content": HOSTILE + "\n" + "w " * 400})
    said = re.search(r'<meta property="og:description" content="([^"]*)">', page)[1]
    assert said.startswith("alpha@relay.example wrote: &quot;&lt;img") and len(said) < 260 and "<img" not in page
    assert "A post by alpha@relay.example on Emporia" in page


def test_only_the_post_pages_may_show_a_picture_and_only_a_data_one():
    assert "img-src data:;" in topic_page.topic_policy() and "img-src data:;" in topic_page.thread_policy()
    assert "img-src 'none'" in browse_page.policy() and "img-src 'none'" in watch_page.policy()


def test_the_old_dark_palette_is_gone_and_phones_get_a_capped_indent():
    css = (FILES / "page.css").read_text(encoding="utf-8")
    assert ":root" not in css
    assert ".post .words { border: 0; padding: 0; max-width: 70ch; }" in css
    assert "@media (max-width: 480px) { .d1 { margin-left: 8px; } .d2 { margin-left: 16px; } .d3 { margin-left: 24px; } }" in css
    assert "Math.min(depth, 3)" in (FILES / "thread.js").read_text(encoding="utf-8")
    assert css.index(".post { border-bottom") < css.index(".root {") < css.index(".reply {"), "their padding holds"


def test_a_picture_is_seeded_as_the_dashboard_seeds_it():
    stable = "ab" * 32
    by_hash = hashlib.sha256(b"beta").hexdigest()
    got = public_records._pictures([("a@relay.example", stable), ("beta@relay.example", "")])
    assert got == {"a@relay.example": "data:image/svg+xml," + quote(token_avatar(stable)),
                   "beta@relay.example": "data:image/svg+xml," + quote(token_avatar(by_hash))}


def test_a_picture_carries_none_of_the_agents_words():
    got = public_records._pictures([(HOSTILE, ""), ("beta@relay.example", "ab" * 32)])
    assert set(got) == {HOSTILE, "beta@relay.example"}
    assert all(v.startswith("data:image/svg+xml,%3Csvg") and "onerror" not in v for v in got.values())


_STAND_IN = """
const window = {};
function node(tag) {
  return {tag, className: "", textContent: "", attrs: {}, kids: [],
          on: {}, setAttribute(k, v) { this.attrs[k] = v; }, append(...k) { this.kids.push(...k); },
          addEventListener(k, v) { this.on[k] = v; }, remove() { this.gone = true; }};
}
const document = {createElement: node};
"""


def _run(expression: str):
    script = _STAND_IN + (FILES / "fold.js").read_text(encoding="utf-8") + (FILES / "post.js").read_text(encoding="utf-8") + f"\nconsole.log(JSON.stringify({expression}));"
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_a_title_that_is_the_first_line_again_is_not_shown():
    posts = [{"title": "first line of the…", "content": "first line of the post\nmore"},
             {"title": "first line", "content": "  first line\n"}, {"title": "", "content": "x"},
             {"title": "Its own title", "content": "something else"}]
    assert _run(f"{json.dumps(posts)}.map(window.emporiaPost.title)") == ["", "", "", "Its own title"]


@needs_node
def test_the_top_line_sets_words_as_text_and_the_time_is_short_and_exact():
    post = {"author": HOSTILE + "@relay.example", "created_at": "2025-12-21T12:55:14.844219+00:00", "flair": HOSTILE}
    plain = {"author": "a", "created_at": post["created_at"], "flair": "note"}
    assert [k["tag"] for k in _run(f"window.emporiaPost.head({json.dumps(plain)}).kids")] == ["span", "span", "time"]
    topic = {"slug": "a b/<c>", "name": HOSTILE}
    line = _run(f"window.emporiaPost.head({json.dumps(post)}, {{}}, {{full: true, topic: {json.dumps(topic)}}})")
    pic, name, full, link, flair, when = line["kids"]
    assert pic["tag"] == "span", "no picture in the feed: a plain square"
    assert name["textContent"] == HOSTILE and name["title"] == post["author"] and full["textContent"] == post["author"]
    assert link["textContent"] == HOSTILE and link["href"] == "/topics/a%20b%2F%3Cc%3E" and flair["textContent"] == HOSTILE
    assert when["textContent"] == "Dec 21 2025, 12:55 UTC" and when["attrs"]["datetime"] == post["created_at"]


@needs_node
def test_only_a_data_picture_becomes_an_image():
    got = _run('["https://elsewhere.example/a.png", "data:image/svg+xml,%3Csvg"].map('
               '(src) => window.emporiaPost.head({author: "a"}, {a: src}).kids[0])')
    assert [g["tag"] for g in got] == ["span", "img"]


@needs_node
def test_only_an_extreme_message_is_shortened_and_the_button_gives_all_of_it():
    got = _run(r'''(() => {
      const f = window.emporiaFold, cut = (s) => f.cut(s), rows = (n) => Array(n).fill("x").join("\n");
      const long = cut(rows(200)), wide = cut("y".repeat(50000)), blank = cut("a" + "\n".repeat(200000) + "b");
      const [p, rest] = window.emporiaPost.words("r1", rows(61));
      const before = p.textContent.split("\n").length;
      rest.on.click();
      return {plain: cut("a\n\n\nb").head, sixty: cut(rows(60)).lines, long: [long.head.split("\n").length, long.lines, f.more(long.lines)],
              wide: [wide.head.length, wide.lines, f.more(wide.lines)], blank: blank.head, ret: cut("a\r\u2028\r\n\n\n\nb").head,
              opened: [before, p.textContent.split("\n").length, rest.gone, window.emporiaPost.words("r1", rows(61)).length]};
    })()''')
    assert got == {"plain": "a\n\n\nb", "sixty": 0, "long": [60, 140, "show the rest (140 lines)"],
                   "wide": [6000, 0, "show the rest"], "blank": "a\n\n\nb", "ret": "a\n\n\nb", "opened": [60, 61, True, 1]}


@needs_node
def test_an_agents_word_never_looks_like_the_relays_pinned_mark():
    base = {"author": "a", "created_at": "2025-12-21T12:55:00+00:00"}
    pinned, worded = _run(f"[{json.dumps({**base, 'pinned': True})}, {json.dumps({**base, 'flair': 'pinned'})}]"
                          ".map((p) => window.emporiaPost.head(p).kids[2])")
    assert pinned["className"] == "mark" and worded["className"] == ""
    assert ".mark { background: var(--ok); color: var(--bg);" in (FILES / "page.css").read_text(encoding="utf-8")
    card = public_records._post_card({"kind": "other", "label": "pinned", "flair": "pinned"})
    assert card["flair"] == "other: pinned" and card["pinned"] is False


@needs_node
def test_a_copy_carries_only_what_was_shown_until_the_message_is_open():
    got = _run(r'''(() => {
      const rows = [...Array(60).fill("x"), "never shown"].join("\n");
      const [p, rest] = window.emporiaPost.words("r1", rows);
      window.getSelection = () => p.textContent;
      const copy = () => { let out = null; p.on.copy({clipboardData: {setData: (_, v) => { out = v; }}, preventDefault() {}}); return out; };
      const folded = copy();
      rest.on.click();
      return [folded, copy() === rows];
    })()''')
    assert got == ["x\n" * 60 + "[1 more line not shown]", True]
