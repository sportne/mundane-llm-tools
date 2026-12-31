"""Find Confluence pages and read their text and UTF-8 attachments.

Search returns page identifiers. Page reads turn storage markup into text
and list attachment names. Build each download path from a page ID and
filename so the credential stays at the configured site. Reading an
attachment never writes it to the workspace.
"""

import re
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser

from . import page
from .remote import RemoteTool, offset, segment, selected, show
from ..diagnostics import redact


class PageText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in ("p", "br", "tr", "li", "pre", "h1", "h2", "h3", "h4", "ac:plain-text-body"):
            self.parts.append("\n")
        if tag in ("th", "td"):
            self.parts.append("\t")


@dataclass
class Search:
    cql: str
    offset: int = 0
    start: int = 1


class SearchConfluence(RemoteTool):
    name = "search_confluence"
    description = "Find Confluence content with CQL. offset is zero-based, start is a result line."
    input_model = Search

    def read(self, args):
        data = self.client.fetch("rest/api/content/search",
                                 {"cql": args.cql, "start": offset(args.offset), "limit": 20})
        return show([selected(item, "id", "type", "title", "status")
                     for item in data["results"][:20]], args.start)


@dataclass
class Page:
    page_id: str
    start: int = 1


class ReadPage(RemoteTool):
    name = "read_confluence_page"
    description = "Read a Confluence page by ID with numbered text and attachment names."
    input_model = Page

    def __init__(self, client):
        super().__init__(client)
        self.secrets = client.diagnostics.secrets

    def read(self, args):
        data = self.client.fetch("rest/api/content/" + segment(args.page_id),
                                 {"expand": "body.storage,version,children.attachment"})
        parser = PageText()
        # HTMLParser can discard CDATA. Feed code as escaped literal text instead.
        markup = data["body"]["storage"]["value"]
        parser.feed(re.sub(r"<!\[CDATA\[(.*?)\]\]>", lambda m: escape(m[1]), markup, flags=re.S))
        parser.close()
        attachments = data.get("children", {}).get("attachment", {}).get("results", [])
        header = selected(data, "title", "id")
        header["version"] = data.get("version", {}).get("number")
        header["attachments"] = [a["title"] for a in attachments[:20]]
        # Decoding entities or joining adjacent tags can reconstruct credentials.
        text = redact("".join(parser.parts).strip("\r\n"), self.secrets)
        return show(header)[:2000] + "\n" + page(text, args.start, numbered=True, limit=10000)


@dataclass
class Attachment:
    page_id: str
    filename: str
    start: int = 1


class ReadAttachment(RemoteTool):
    name = "read_confluence_attachment"
    description = "Read a UTF-8 text attachment by page ID and exact filename in memory. start is a line number."
    input_model = Attachment

    def read(self, args):
        if "/" in args.filename:
            raise ValueError("Expected an attachment filename.")
        route = f"download/attachments/{segment(args.page_id)}/{segment(args.filename)}"
        text = self.client.fetch(route, raw=True)
        return f"Page {args.page_id}, {args.filename}\n" + page(text, args.start, numbered=True)


TOOLS = [SearchConfluence, ReadPage, ReadAttachment]
