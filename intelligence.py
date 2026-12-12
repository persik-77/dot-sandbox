"""Static index of the armed snapshot only: Python AST, labelled lexical elsewhere."""
import ast
from collections import defaultdict
import re
import time

LANG = {".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".ts": "TypeScript",
        ".tsx": "TypeScript", ".go": "Go", ".rs": "Rust"}
IDENT = re.compile(r"[A-Za-z_$][\w$]*")
DECLARE = {
    "JavaScript": r"(?m)^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(class|function|const|let|var)\s+([\w$]+)",
    "TypeScript": r"(?m)^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+|async\s+)?(class|interface|type|enum|function|const|let|var)\s+([\w$]+)",
    "Go": r"(?m)^\s*(type|func|const|var)\s+(?:\([^)\n]+\)\s+)?(\w+)",
    "Rust": r"(?m)^\s*(?:pub(?:\([^)\n]+\))?\s+)?(?:async\s+)?(fn|struct|enum|trait|type|mod|const|static)\s+(\w+)",
}
IMPORT = {
    "JavaScript": r"""(?m)(?:\bfrom\s+|\bimport\s*|\brequire\(\s*)['"]([^'"\n]+)['"]""",
    "TypeScript": r"""(?m)(?:\bfrom\s+|\bimport\s*|\brequire\(\s*)['"]([^'"\n]+)['"]""",
    "Go": r'^\s*import\s+(?:[\w.]+\s+)?"([^"\n]+)"',
    "Rust": r"(?m)^\s*(?:pub\s+)?(?:use|extern\s+crate)\s+([^;\n]+)",
}
TOOLS = ("project_map", "find_symbol", "find_references", "get_dependencies", "impact_analysis",
         "get_outline", "review_coverage")


def specs(schema, path, limit, offset):
    symbol = {"type": "string", "minLength": 1, "maxLength": 160}
    base = {"path": {**path, "default": "."}, "offset": offset, "limit": limit}
    description = {
        "project_map": "List snapshot languages and source files.",
        "find_symbol": "Find declarations using Python AST or labelled lexical evidence.",
        "find_references": "Find syntactic usages and lexical candidates, not resolved call targets.",
        "get_dependencies": "List source-level imports with exact source positions.",
        "impact_analysis": "Return declaration and reference candidates for a symbol; not a runtime call graph.",
        "get_outline": "Outline declarations in one snapshot file.",
        "review_coverage": "Report actual read/search line ranges and bytes in this process.",
    }
    out = []
    for tool in TOOLS:
        properties, required = dict(base), []
        if tool in {"find_symbol", "find_references", "impact_analysis"}:
            properties["symbol"] = symbol
            required.append("symbol")
        if tool == "get_outline":
            properties["path"] = path
            required.append("path")
        out.append({"name": tool, "description": description[tool],
                    "inputSchema": schema(properties, required)})
    return out


class Index:
    def __init__(self, files):
        self.files = files
        self.symbols, self.references, self.deps = [], [], []
        self.parse_errors = set()
        self.ranges = defaultdict(list)
        self.started = time.monotonic()
        self.wire_bytes = self.snippet_bytes = 0
        self.indexed = False
        self.truncated = False

    def observed(self, tool, payload):
        if tool == "read_file" and payload["content"]:
            start = payload["start_line"]
            self.add_range(payload["path"], start, start + len(payload["content"].splitlines()) - 1)
            self.snippet_bytes += len(payload["content"].encode("utf-8"))
        if tool == "search_text":
            for hit in payload["matches"]:
                if not hit["excerpt"]:
                    self.add_range(hit["path"], hit["line"], hit["line"])
                self.snippet_bytes += len(hit["text"].encode("utf-8"))

    def add_range(self, path, lo, hi):
        intervals = sorted([*self.ranges[path], (lo, hi)])
        merged = []
        for start, end in intervals:
            if merged and start <= merged[-1][1] + 1:
                merged[-1] = merged[-1][0], max(end, merged[-1][1])
            else:
                merged.append((start, end))
        self.ranges[path] = merged

    def record(self, table, row):
        if len(table) >= 16000:
            self.truncated = True
        else:
            table.append(row)

    def build(self):
        if self.indexed:
            return
        for path, text in sorted(self.files.items()):
            lang = LANG.get("." + path.rsplit(".", 1)[-1])
            if not lang:
                continue
            if lang == "Python":
                try:
                    tree = ast.parse(text, filename=path)
                except (ValueError, SyntaxError, RecursionError):
                    self.parse_errors.add(path)
                    continue
                def add(table, node, value, kind):
                    self.record(table, dict(path=path, line=node.lineno, end_line=getattr(node, "end_lineno", node.lineno),
                                      name=value, kind=kind, evidence="python_ast"))
                for node in ast.walk(tree):
                    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                        add(self.symbols, node, node.name, type(node).__name__)
                    elif isinstance(node, ast.Name):
                        table = self.symbols if isinstance(node.ctx, ast.Store) else self.references
                        add(table, node, node.id, type(node.ctx).__name__)
                    elif isinstance(node, ast.Attribute):
                        add(self.references, node, node.attr, type(node.ctx).__name__)
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            add(self.deps, node, alias.name, "import")
                    elif isinstance(node, ast.ImportFrom):
                        add(self.deps, node, "." * node.level + (node.module or ""), "from")
                continue
            # Lexical candidates: comments, aliases, strings and dynamic imports may be imprecise.
            # Index declarations/imports now; scan references on demand to bound memory.
            go_import = False
            for line, src in enumerate(text.splitlines(), 1):
                for match in re.finditer(DECLARE[lang], src):
                    self.record(self.symbols, dict(path=path, line=line, end_line=line, name=match[2],
                                             kind=match[1], evidence="lexical"))
                pattern = IMPORT[lang]
                if lang == "Go":
                    if re.match(r'^\s*import\s*\(', src):
                        go_import = True
                    elif go_import and src.lstrip().startswith(")"):
                        go_import = False
                    elif go_import:
                        pattern = r'^\s*(?:[\w.]+\s+)?"([^"\n]+)"'
                for match in re.finditer(pattern, src):
                    self.record(self.deps, dict(path=path, line=line, end_line=line, name=match[1],
                                          kind="import", evidence="lexical"))
        self.indexed = True

    def query(self, tool, args):
        path, limit, offset = args["path"], args["limit"], args["offset"]
        selected = {p for p in self.files if path == "." or p == path or p.startswith(path + "/")}
        if not selected or (tool == "get_outline" and path not in self.files):
            raise ValueError("Path is not included in the snapshot")
        symbol = args.get("symbol")

        def search_refs():
            for record in self.references:
                if record["path"] in selected and record["name"] == symbol:
                    yield record
            for file in sorted(selected):
                if file.endswith(".py"):
                    continue
                for line, body in enumerate(self.files[file].splitlines(), 1):
                    if any(m[0] == symbol for m in IDENT.finditer(body)):
                        yield dict(path=file, line=line, end_line=line, name=symbol,
                                   kind="candidate", evidence="lexical")

        if tool == "review_coverage":
            rows = [dict(path=p, total_lines=len(self.files[p].splitlines()), read_ranges=self.ranges.get(p, []))
                    for p in sorted(selected)]
        elif tool == "project_map":
            rows = [dict(path=p, language=LANG["." + p.rsplit(".", 1)[-1]],
                         bytes=len(self.files[p].encode("utf-8"))) for p in sorted(selected)]
        else:
            self.build()
            table = self.deps if tool == "get_dependencies" else self.symbols
            declarations = [x for x in table if x["path"] in selected and
                            (not symbol or x["name"] == symbol)]
            if tool in {"find_references", "impact_analysis"}:
                from itertools import islice, chain
                refs = search_refs()
                stream = refs if tool == "find_references" else chain(declarations, refs)
                window = list(islice(stream, offset, offset + limit + 1))
                return {"entries": window[:limit], "next_offset": offset + limit if len(window) > limit else None,
                        "index_truncated": self.truncated,
                        "limitations": "Static candidates; non-Python is lexical, not a resolved call graph."}
            rows = sorted(declarations, key=lambda x: (x["path"], x["line"], x["name"]))
        value = {"entries": rows[offset:offset+limit], "next_offset": offset + limit if offset + limit < len(rows) else None}
        if tool == "review_coverage":
            value.update(mcp_response_bytes_before_this_reply=self.wire_bytes, snippet_bytes=self.snippet_bytes,
                         elapsed_seconds=round(time.monotonic() - self.started, 3))
        elif tool != "project_map":
            value.update(limitations="Non-Python evidence is lexical; dynamic behavior is not resolved.",
                         python_parse_errors=sorted(self.parse_errors & selected), index_truncated=self.truncated)
        return value
