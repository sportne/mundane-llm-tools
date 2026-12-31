"""Check the five optional integrations using sample API responses.

Capture outbound requests to verify routes, parameters and authentication.
Distinct dummy tokens make credential mix-ups visible. Exercise missing
configuration and service errors without needing access to a private site.
"""

import io
import json
import os
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from mundane.__main__ import main
from mundane.diagnostics import Diagnostics
from mundane.tools.remote import service_tools
from scratch import scratch_workspace
from test_client import call, response


NAMES = ("gitlab", "bitbucket", "jira", "confluence", "sonarqube")
SETTINGS = {name: {"base_url": f"https://{name}.invalid/site", "token_env": name.upper()}
            for name in NAMES}
TOKENS = {name.upper(): "dummy-" + name for name in NAMES}


def payload(value):
    if isinstance(value, bytes):
        return io.BytesIO(value)
    return io.BytesIO(json.dumps(value).encode())


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, TOKENS))
        self.diagnostics = Diagnostics()
        self.tools = service_tools(SETTINGS, self.diagnostics)

    def run_tool(self, name, args, *values):
        tool = self.tools[name]
        replies = [v if isinstance(v, Exception) else payload(v) for v in values]
        with patch.object(tool.client.opener, "open", side_effect=replies) as send:
            result = tool.execute(None, tool.validate(args))
        self.sent = [c.args[0] for c in send.call_args_list]
        self.url = urlsplit(self.sent[0].full_url)
        return result

    def test_invalid_base_urls_fail_before_sending_or_disclosing_credentials(self):
        for base in ("http://host", "https://name:secret@host", "https://host:65536",
                     "https://host:bad", "\x1bhttps://host", "https://host/site\x00",
                     "https://host?", "https://host#"):
            with self.subTest(base=base), self.assertRaises(ValueError) as error:
                service_tools({"jira": dict(SETTINGS["jira"], base_url=base)}, self.diagnostics)
            self.assertNotIn("secret", str(error.exception))

    def test_gitlab(self):
        args = {"project": "acme/project"}
        result = self.run_tool("search_gitlab_code", dict(args, query="a+b"),
                               [{"path": "one.py", "startline": 3, "data": "a+b"}])
        self.assertIn("one.py", result)
        self.assertIn("acme%2Fproject/search", self.url.path)
        self.assertEqual(parse_qs(self.url.query)["search"], ["a+b"])
        result = self.run_tool("read_gitlab_file", dict(args, path="src/a b", start=2), b"old\nnew")
        self.assertIn("2: new", result)
        self.assertTrue(self.url.path.endswith("/files/src%2Fa%20b/raw"))
        mr = self.run_tool("read_gitlab_merge_request", dict(args, merge_request_iid=9),
                           {"title": "MR"}, [{"id": "123"}], [{"new_path": "new.py"}])
        self.assertIn("new.py", mr)
        self.assertIn("123", mr)
        self.assertTrue(self.sent[2].full_url.split("?")[0].endswith("/merge_requests/9/diffs"))

    def test_gitlab_patch_can_be_read_to_the_last_line(self):
        diff = "@@ -1 +1 @@\n-alpha\r\n+alpha\n" + "".join(f"+line {i}\n" for i in range(1200))
        args = dict(project="example", merge_request_iid=1)
        pages = []
        for _ in range(5):
            page = self.run_tool("read_gitlab_merge_request", args, {}, [], [{"diff": diff}])
            more = re.search(r"\n\[More available: repeat with start=(\d+)\]$", page)
            pages.append(page[:more.start()] if more else page)
            if not more:
                break
            args["start"] = int(more[1])
        self.assertGreater(len(pages), 1)
        lines = json.loads("\n".join(pages))["changes"][0]["diff"]
        self.assertEqual("".join(lines), diff)

    def test_bitbucket(self):
        result = self.run_tool("search_bitbucket_code", {"project_key": "DEMO", "query": "one"},
                               {"code": {"values": [{"path": "a.py"}]}})
        self.assertIn("a.py", result)
        self.assertEqual(self.sent[0].get_method(), "POST")
        self.assertEqual(json.loads(self.sent[0].data)["query"], "project:DEMO one")
        args = {"project_key": "DEMO", "repository_slug": "repo"}
        result = self.run_tool("read_bitbucket_file", dict(args, path="dir/a b", ref="main"), b"hello")
        self.assertIn("1: hello", result)
        self.assertIn("/raw/dir/a%20b", self.url.path)
        self.assertEqual(self.url.query, "at=main")
        pr = self.run_tool("read_bitbucket_pull_request", dict(args, pull_request_id=3),
                           {"title": "PR"}, {"values": [{"id": "abcd"}]},
                           {"values": [{"path": "renamed"}], "nextPageStart": 21})
        self.assertIn("renamed", pr)
        self.assertIn("abcd", pr)
        self.assertIn("21", pr)

    def test_service_responses_and_traces_drop_keys_containing_credentials(self):
        token = TOKENS["JIRA"]
        escaped = 'dummy"key\\test'
        data = {"code": [{"prefix-" + token: "sensitive", json.dumps({"key": escaped}): "sensitive",
                          "path": "file.py"}]}
        trace = io.StringIO()
        self.diagnostics.trace = trace
        self.diagnostics.secrets.append(escaped)
        result = self.run_tool("search_bitbucket_code", {"project_key": "DEMO", "query": "one"}, data)
        self.diagnostics.record("response", "model", message=data)
        for output in (result, trace.getvalue()):
            self.assertIn("file.py", output)
            self.assertNotIn(token, output)
            self.assertNotIn("sensitive", output)

    def test_post_uses_service_limits_and_errors(self):
        args = {"project_key": "DEMO", "query": "one"}
        with self.assertRaisesRegex(RuntimeError, "bitbucket response exceeds"):
            self.run_tool("search_bitbucket_code", args, b"x" * 4_000_001)
        with self.assertRaisesRegex(RuntimeError, "bitbucket endpoint returned HTTP 413"):
            self.run_tool("search_bitbucket_code", args, HTTPError(
                "https://bitbucket.invalid", 413, "too large", {}, None))

    def test_jira(self):
        data = {"key": "M-2", "fields": {"summary": "fix", "unrelated": "hidden"}}
        issues = self.run_tool("search_jira", {"jql": "project = M"}, {"issues": [data]})
        self.assertIn("M-2", issues)
        self.assertEqual(parse_qs(self.url.query)["jql"], ["project = M"])
        result = self.run_tool("read_jira_issue", {"issue_key": "M-2"}, data)
        self.assertIn("fix", result)
        self.assertNotIn("hidden", result)
        self.assertTrue(self.url.path.endswith("/rest/api/2/issue/M-2"))

    def test_confluence(self):
        row = {"id": "3", "title": "example"}
        self.assertIn("example", self.run_tool("search_confluence", {"cql": "type=page"},
                                               {"results": [row]}))
        data = dict(row, body={"storage": {"value": "<p>abc &amp; 123</p>"}},
                    children={"attachment": {"results": [{"title": "test.txt"}]}})
        page = self.run_tool("read_confluence_page", {"page_id": "3"}, data)
        self.assertIn("abc & 123", page)
        self.assertIn("test.txt", page)
        data["body"]["storage"]["value"] = "<p>dummy&#45;<b>confluence</b></p>"
        page = self.run_tool("read_confluence_page", {"page_id": "3"}, data)
        self.assertIn("1: [redacted]", page)
        self.assertNotIn(TOKENS["CONFLUENCE"], page)
        code = "if x < y && y > 0:\n    print('&amp;')"
        data["body"]["storage"]["value"] = (
            f"<p>Before</p><ac:plain-text-body><![CDATA[{code}]]></ac:plain-text-body><p>After</p>")
        page = self.run_tool("read_confluence_page", {"page_id": "3"}, data)
        self.assertIn("1: Before\n2: if x < y && y > 0:\n3:     print('&amp;')\n4: After", page)
        data["body"]["storage"]["value"] = "<ac:plain-text-body><![CDATA[    pass]]></ac:plain-text-body>"
        page = self.run_tool("read_confluence_page", {"page_id": "3"}, data)
        self.assertIn("1:     pass", page)
        args = {"page_id": "3", "filename": "a b.txt"}
        result = self.run_tool("read_confluence_attachment", args, b"alpha\nbeta")
        self.assertIn("2: beta", result)
        self.assertEqual(self.url.path, "/site/download/attachments/3/a%20b.txt")
        with self.assertRaisesRegex(ValueError, "binary"):
            self.run_tool("read_confluence_attachment", args, b"PDF\x00")
        with self.assertRaises(ValueError):
            self.run_tool("read_confluence_attachment", dict(args, filename="../x"))

    def test_sonarqube_projects(self):
        paging = {"pageIndex": 2, "pageSize": 20, "total": 21}
        row = {"name": "C++", "key": "acme:cpp", "qualifier": "TRK"}
        result = self.run_tool("search_sonarqube_projects", {"query": "C++", "page": 2},
                               {"paging": paging, "components": [row]})
        self.assertEqual(self.url.path, "/site/api/components/search")
        self.assertEqual(parse_qs(self.url.query),
                         {"q": ["C++"], "p": ["2"], "ps": ["20"], "qualifiers": ["TRK"]})
        self.assertEqual(json.loads(result), {"paging": paging,
                                             "projects": [{"name": "C++", "key": "acme:cpp"}]})

    def test_sonarqube_issues(self):
        args = {"component": "acme:cpp", "pull_request": "42", "rule_key": "cpp:S123",
                "new_code_only": True}
        issue = {"component": "acme:cpp:src/main.cpp", "line": 3, "message": "Unused variable",
                 "key": "ABC", "rule": "cpp:S123", "author": "private"}
        component = {"key": issue["component"], "path": "src/main.cpp"}
        data = {"paging": {"total": 1}, "issues": [issue], "components": [component]}
        result = self.run_tool("search_sonarqube_issues", args, data)
        self.assertEqual(self.url.path, "/site/api/issues/search")
        self.assertEqual(parse_qs(self.url.query), {
            "components": ["acme:cpp"], "pullRequest": ["42"], "rules": ["cpp:S123"],
            "resolved": ["false"], "inNewCodePeriod": ["true"], "p": ["1"], "ps": ["20"]})
        finding = json.loads(result)["issues"][0]
        self.assertEqual(finding["path"], "src/main.cpp")
        self.assertEqual(finding["line"], 3)
        self.assertNotIn("author", finding)
        result = self.run_tool("search_sonarqube_issues",
                               {"component": "abc", "include_resolved": True},
                               {"paging": {"total": 0}, "issues": []})
        self.assertEqual(json.loads(result)["issues"], [])
        self.assertEqual(parse_qs(self.url.query), {"components": ["abc"], "p": ["1"], "ps": ["20"]})

    def test_sonarqube_gate_and_measures(self):
        status = {"status": "ERROR", "conditions": [{"metricKey": "new_coverage",
                                                      "actualValue": "75", "errorThreshold": "80"}]}
        result = self.run_tool("read_sonarqube_quality_gate",
                               {"project_key": "acme", "branch": "fix/a&b"}, {"projectStatus": status})
        self.assertEqual(self.url.path, "/site/api/qualitygates/project_status")
        self.assertEqual(parse_qs(self.url.query), {"projectKey": ["acme"], "branch": ["fix/a&b"]})
        self.assertEqual(json.loads(result), status)
        data = {"key": "acme", "measures": [{"metric": "new_coverage", "period": {"value": "75"}}]}
        result = self.run_tool("read_sonarqube_measures",
                               {"component": "acme", "metric_keys": "new_coverage", "pull_request": "8"},
                               {"component": data})
        self.assertEqual(self.url.path, "/site/api/measures/component")
        self.assertEqual(parse_qs(self.url.query), {"component": ["acme"], "metricKeys": ["new_coverage"],
                                                   "pullRequest": ["8"]})
        self.assertEqual(json.loads(result), data)

    def test_sonarqube_rule(self):
        args = {"rule_key": "cpp:S123"}
        rule = {"key": "cpp:S123", "descriptionSections": [{"key": "how_to_fix", "content": "Fix"}]}
        result = self.run_tool("read_sonarqube_rule", args, {"rule": rule})
        self.assertEqual(self.url.path, "/site/api/rules/show")
        self.assertEqual(parse_qs(self.url.query), {"key": ["cpp:S123"]})
        self.assertEqual(json.loads(result)["description"], rule["descriptionSections"])
        result = self.run_tool("read_sonarqube_rule", args, {"rule": {"htmlDesc": "x" * 20000}})
        self.assertIn("More available", result)
        self.assertLess(len(result), 12100)

    def test_sonarqube_invalid_scope_and_response(self):
        for args in ({"component": " "}, {"component": "x,y"}, {"component": "x", "page": 0},
                     {"component": "x", "branch": "main", "pull_request": "8"}):
            with self.assertRaises(ValueError):
                self.run_tool("search_sonarqube_issues", args)
        with self.assertRaisesRegex(ValueError, "Unexpected sonarqube"):
            self.run_tool("search_sonarqube_issues", {"component": "x"}, {"error": "bad data"})

    def test_isolation_and_bounds(self):
        for name in NAMES:
            tool = next(t for t in self.tools.values() if t.client.name == name)
            client = tool.client
            with patch.object(client.opener, "open", return_value=payload({})) as send:
                client.fetch("sample")
            request = send.call_args.args[0]
            self.assertEqual(request.host, name + ".invalid")
            if name == "gitlab":
                self.assertEqual(request.get_header("Private-token"), TOKENS["GITLAB"])
                self.assertFalse(request.has_header("Authorization"))
            else:
                self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKENS[name.upper()])
            with self.assertRaises(HTTPError):
                client.opener.error("http", request, io.BytesIO(), 302, "redirect",
                                    {"location": "https://other.invalid/steal"})
            with patch.object(client.opener, "open", side_effect=HTTPError(
                    request.full_url, 403, TOKENS[name.upper()], {}, None)) as send:
                with self.assertRaisesRegex(RuntimeError, f"{name} endpoint returned HTTP 403$"):
                    client.fetch("sample")
                send.assert_called_once()
            with patch.object(client.opener, "open", return_value=payload(b"x" * 4_000_001)):
                with self.assertRaisesRegex(RuntimeError, "exceeds"):
                    client.fetch("sample", raw=True)
            with patch.dict(os.environ, {name.upper(): ""}), redirect_stderr(io.StringIO()):
                remaining = service_tools(SETTINGS, Diagnostics())
            self.assertEqual({t.client.name for t in remaining.values()}, set(NAMES) - {name})
        self.assertEqual(service_tools({}, Diagnostics()), {})

    def test_chat_opt_in(self):
        tmp = self.enterContext(scratch_workspace())
        cfg = tmp / "config.toml"
        cfg.write_text('[model]\nname="assistant"\nbase_url="http://localhost/v1"\n'
                       '[services.jira]\nbase_url="https://jira.invalid"\ntoken_env="JIRA"')
        replies = [response(calls=[call("read_jira_issue", {"issue_key": "Q-1"})]),
                   payload({"key": "Q-1", "fields": {"summary": "visible dummy-jira"}}),
                   response("Found it.")]
        with patch("urllib.request.OpenerDirector.open", side_effect=replies) as send:
            with patch("builtins.input", side_effect=["Read Q-1", "/exit"]):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    code = main(["chat", "--workspace", str(tmp), "--config", str(cfg)])
        self.assertEqual(code, 0)
        first, remote, last = [c.args[0] for c in send.call_args_list]
        self.assertIn(b"read_jira_issue", first.data)
        self.assertNotIn(b"search_gitlab_code", first.data)
        self.assertEqual(remote.host, "jira.invalid")
        self.assertIn(b"visible", last.data)
        self.assertNotIn(b"dummy-jira", last.data)

    @patch("mundane.client.time.sleep")
    def test_service_retry_and_malformed_response(self, sleep):
        args = {"jql": "project = M"}
        result = self.run_tool("search_jira", args, ConnectionResetError(), {"issues": []})
        self.assertIn("issues", result)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0].full_url, self.sent[1].full_url)
        with self.assertRaisesRegex(ValueError, "Unexpected jira"):
            self.run_tool("search_jira", args, {"error": "invalid response"})
