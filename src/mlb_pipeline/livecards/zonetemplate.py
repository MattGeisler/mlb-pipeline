"""Render the approved Zone card design from its own markup.

THE DESIGN IS THE TEMPLATE, not a reimplementation of it.
``templates/zone_card.html`` is the approved artwork exactly as it was
handed over - every inline style, every dimension - with two mechanical
edits: the design tool's ``sc-camel-view-box`` spelled the way browsers
need it, and its editor-only ``hint-placeholder-count`` attributes
dropped. Nothing else was touched, and nothing about the look lives in
Python. That split is the point: a design change is a template change,
and this module only supplies numbers.

It carries two constructs from the tool it came out of:

    {{ name }}  and  {{ item.field }}     substitution
    <sc-for list="{{ things }}" as="x">   repeat the inner markup per item

``expand`` below implements exactly those two and nothing else. It is not
a template language and should not become one - a conditional or a filter
here would be a design decision smuggled into code.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

TEMPLATE_PATH = Path(__file__).with_name("templates") / "zone_card.html"

# <sc-for list="{{ x }}" as="i"> … </sc-for>, innermost first so nesting
# would resolve inside-out. The design does not nest them today.
_FOR = re.compile(
    r'<sc-for\s+list="\{\{\s*(?P<list>[\w.]+)\s*\}\}"\s+as="(?P<as>\w+)"\s*>'
    r'(?P<body>((?!<sc-for).)*?)</sc-for>', re.S)

_VAR = re.compile(r'\{\{\s*([\w.]+)\s*\}\}')


def _lookup(context: dict, path: str):
    node = context
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node


def _substitute(markup: str, context: dict) -> str:
    """Replace every {{ path }} with its value from ``context``.

    An unresolved placeholder becomes empty rather than staying on the
    card: a literal "{{ leadPct }}" printed at 118px is a worse failure
    than a blank, and the caller's own tests are what catch a missing
    key.

    Values are escaped unless the key is marked raw - the geometry
    strings (path data, polygon points, colours) are markup-safe by
    construction and must not have their quotes mangled.
    """
    def one(match):
        value = _lookup(context, match.group(1))
        if value is None:
            return ""
        if isinstance(value, _Raw):
            return str(value)
        return html.escape(str(value), quote=True)
    return _VAR.sub(one, markup)


class _Raw(str):
    """A value that is already safe to place in markup."""


def raw(value) -> _Raw:
    return _Raw(value)


def expand(markup: str, context: dict) -> str:
    """Expand every sc-for, then substitute the remaining placeholders."""
    def grow(match):
        items = _lookup(context, match.group("list")) or []
        body = match.group("body")
        out = []
        for item in items:
            scoped = dict(context)
            scoped[match.group("as")] = item
            out.append(_substitute(expand(body, scoped), scoped))
        return "".join(out)

    while _FOR.search(markup):
        markup = _FOR.sub(grow, markup)
    return _substitute(markup, context)


_TEMPLATE: str | None = None


def _template() -> str:
    """The template as it was when this process first rendered a card.

    Read ONCE, not per render. A watcher is a long-lived process: its Python
    is fixed at import, so a template re-read from disk every card means a
    deploy mid-game swaps the markup under code that does not know it. On
    2026-09-22 that is exactly what happened - #33 renamed the pitch tags'
    placeholder, the running watcher's old code kept filling the old name,
    and four ntfy cards went out with every pitch tag blank. Cached, a
    running watcher stays wholly on the version it started with until it is
    restarted, which is what "a deploy has no effect mid-game" should mean.
    """
    global _TEMPLATE
    if _TEMPLATE is None:
        _TEMPLATE = TEMPLATE_PATH.read_text(encoding="utf-8")
    return _TEMPLATE


def render(context: dict, fonts_css: str) -> str:
    """The card as a standalone 1600x900 document."""
    template = _template()
    # Fonts are substituted first and separately: the CSS is ~300 KB of
    # base64 and must never be walked by the placeholder regex.
    document = template.replace("%(fonts)s", fonts_css)
    return expand(document, context)
