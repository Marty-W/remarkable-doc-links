#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal, NamedTuple


class PatchError(RuntimeError):
    pass


TokKind = Literal["kw", "symkw", "ident", "num", "str", "sym", "ws", "nl", "comment"]
DiffTokKind = Literal["kw", "ident", "str", "code", "sym"]
PropOp = Literal["exists", "eq", "contains"]


class SubstreamMatch(NamedTuple):
    start: int
    length: int


QML_KEYWORDS = {
    "import", "required", "pragma", "default", "property", "signal",
    "component", "readonly", "as", "function", "enum",
}
QML_SYMBOLIC_KEYWORDS = {"new", "instanceof"}

DIFF_KEYWORDS = {
    "AFFECT", "END", "IMPORT", "TRAVERSE", "ASSERT", "LOCATE", "BEFORE", "AFTER",
    "ALL", "INSERT", "REPLACE", "WITH", "REMOVE", "REBUILD", "REDEFINE",
    "ARGUMENT", "AT", "RENAME", "TO", "LOCATED", "UNTIL", "AS",
}


@dataclass
class Tok:
    kind: TokKind
    val: str

    def is_trivia(self) -> bool:
        return self.kind in ("ws", "nl", "comment")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_hash_parts(raw: str, hashtab: dict[str, str], quote: str | None = None) -> str:
    parts = raw.split(".")
    resolved: list[str] = []
    for p in parts:
        if p not in hashtab:
            raise PatchError(f"Unresolved hash in hashtab: {p}")
        resolved.append(hashtab[p])
    joined = ".".join(resolved)
    if quote is not None:
        return f"{quote}{joined}{quote}"
    return joined


def lex_qml(text: str, hashtab: dict[str, str] | None = None) -> list[Tok]:
    tokens: list[Tok] = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            tokens.append(Tok("nl", "\n"))
            i += 1
        elif c.isspace():
            j = i + 1
            while j < n and text[j].isspace() and text[j] != "\n":
                j += 1
            tokens.append(Tok("ws", text[i:j]))
            i = j
        elif c == "/" and i + 1 < n and text[i + 1] == "/":
            j = i + 2
            while j < n and text[j] != "\n":
                j += 1
            tokens.append(Tok("comment", text[i:j]))
            i = j
        elif c == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end < 0:
                raise PatchError("Unterminated block comment in QML")
            tokens.append(Tok("comment", text[i:end + 2]))
            i = end + 2
        elif c == "~" and i + 1 < n and text[i + 1] == "&":
            if hashtab is None:
                raise PatchError("Hashed QML token encountered without hashtab")
            j = i + 2
            quote = None
            if j < n and text[j] in ('"', "'", "`"):
                quote = text[j]
                j += 1
            end = text.find("&~", j)
            if end < 0:
                raise PatchError("Unterminated ~&...&~ hash token")
            raw = text[j:end]
            val = resolve_hash_parts(raw, hashtab, quote)
            if quote is not None:
                tokens.append(Tok("str", val))
            elif val in QML_KEYWORDS:
                tokens.append(Tok("kw", val))
            elif val in QML_SYMBOLIC_KEYWORDS:
                tokens.append(Tok("symkw", val))
            elif val and val[0].isdigit():
                tokens.append(Tok("num", val))
            else:
                tokens.append(Tok("ident", val))
            i = end + 2
        elif c in ('"', "'", "`"):
            quote = c
            j = i + 1
            escaped = False
            while j < n:
                ch = text[j]
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    break
                j += 1
            if j >= n:
                raise PatchError("Unterminated string literal in QML")
            tokens.append(Tok("str", text[i:j + 1]))
            i = j + 1
        elif c.isdigit():
            j = i + 1
            if c == "0" and j < n and text[j] in "xXoObB":
                j += 1
                while j < n and (text[j].isalnum()):
                    j += 1
            else:
                while j < n and (text[j].isdigit() or text[j] == "."):
                    j += 1
            tokens.append(Tok("num", text[i:j]))
            i = j
        elif c.isalpha() or c == "_":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            word = text[i:j]
            if word in QML_KEYWORDS:
                tokens.append(Tok("kw", word))
            elif word in QML_SYMBOLIC_KEYWORDS:
                tokens.append(Tok("symkw", word))
            else:
                tokens.append(Tok("ident", word))
            i = j
        else:
            tokens.append(Tok("sym", c))
            i += 1
    return tokens


def emit_tokens(tokens: list[Tok]) -> str:
    return "".join(t.val for t in tokens)


def sig_tokens(tokens: list[Tok]) -> list[Tok]:
    return [t for t in tokens if not t.is_trivia()]


@dataclass
class QmlImport:
    name: str
    version: str | None = None
    alias: str | None = None


@dataclass
class QmlPragma:
    text: str


@dataclass
class QmlProperty:
    name: str
    prop_type: str | None
    modifiers: list[str]
    default_tokens: list[Tok] | None = None
    default_object: QmlObject | None = None


@dataclass
class QmlAssignment:
    name: str
    value_tokens: list[Tok] | None = None
    value_object: QmlObject | None = None


@dataclass
class QmlFunction:
    name: str
    args: list[str]
    return_type: str | None
    body_tokens: list[Tok]


@dataclass
class QmlSignal:
    name: str
    args_tokens: list[Tok] | None


@dataclass
class QmlEnum:
    name: str
    values: list[tuple[str, str | None]]


@dataclass
class QmlComponent:
    name: str
    obj: QmlObject


@dataclass
class QmlObject:
    name: str
    children: list[object] = field(default_factory=list)


@dataclass
class QmlFile:
    pragmas: list[QmlPragma] = field(default_factory=list)
    imports: list[QmlImport] = field(default_factory=list)
    root: QmlObject | None = None


def child_name(child: object) -> str | None:
    if isinstance(child, (QmlProperty, QmlAssignment, QmlFunction, QmlSignal, QmlEnum, QmlComponent)):
        return child.name
    return None


def assignment_str_value(child: QmlAssignment) -> str | None:
    if child.value_tokens is None:
        return None
    parts = [t.val for t in child.value_tokens if not t.is_trivia()]
    return "".join(parts)


class QmlParser:
    def __init__(self, tokens: list[Tok]):
        self.tokens = tokens
        self.pos = 0
        self.n = len(tokens)

    def skip_trivia(self) -> None:
        while self.pos < self.n and self.tokens[self.pos].is_trivia():
            self.pos += 1

    def peek(self, offset: int = 0) -> Tok | None:
        idx = self.pos
        seen = 0
        while idx < self.n:
            if not self.tokens[idx].is_trivia():
                if seen == offset:
                    return self.tokens[idx]
                seen += 1
            idx += 1
        return None

    def next_sig(self) -> Tok:
        self.skip_trivia()
        if self.pos >= self.n:
            raise PatchError("Unexpected end of QML stream")
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def read_dotted_ident(self) -> str:
        tok = self.next_sig()
        if tok.kind not in ("ident", "kw"):
            raise PatchError(f"Expected identifier, got {tok}")
        parts = [tok.val]
        while True:
            nxt = self.peek()
            if nxt and nxt.kind == "sym" and nxt.val == ".":
                self.next_sig()
                seg = self.next_sig()
                if seg.kind not in ("ident", "kw"):
                    raise PatchError(f"Expected identifier after '.', got {seg}")
                parts.append(seg.val)
            else:
                break
        return ".".join(parts)

    def read_balanced(self, open_ch: str, close_ch: str) -> list[Tok]:
        tok = self.next_sig()
        if tok.kind != "sym" or tok.val != open_ch:
            raise PatchError(f"Expected '{open_ch}', got {tok}")
        depth = 1
        out: list[Tok] = []
        while self.pos < self.n:
            t = self.tokens[self.pos]
            self.pos += 1
            if t.kind == "sym" and t.val == open_ch:
                depth += 1
            elif t.kind == "sym" and t.val == close_ch:
                depth -= 1
                if depth == 0:
                    return out
            out.append(t)
        raise PatchError(f"Unclosed '{open_ch}' in QML")

    def parse_file(self) -> QmlFile:
        qf = QmlFile()
        while True:
            tok = self.peek()
            if tok is None:
                break
            if tok.kind == "kw" and tok.val == "pragma":
                self.next_sig()
                start = self.pos
                while self.pos < self.n and self.tokens[self.pos].kind != "nl":
                    self.pos += 1
                qf.pragmas.append(QmlPragma(emit_tokens(self.tokens[start:self.pos]).strip()))
            elif tok.kind == "kw" and tok.val == "import":
                qf.imports.append(self.parse_import())
            else:
                if qf.root is not None:
                    raise PatchError(f"Unexpected second root object starting with {tok}")
                qf.root = self.parse_object()
        return qf

    def parse_import(self) -> QmlImport:
        self.next_sig()
        first = self.peek()
        if first is None:
            raise PatchError("Unexpected EOF in import")
        if first.kind == "str":
            name = self.next_sig().val
        else:
            name = self.read_dotted_ident()
        version = None
        alias = None
        while self.pos < self.n:
            save = self.pos
            hit_nl = False
            while self.pos < self.n and self.tokens[self.pos].is_trivia():
                if self.tokens[self.pos].kind == "nl":
                    hit_nl = True
                self.pos += 1
            if hit_nl or self.pos >= self.n:
                self.pos = save
                break
            nxt = self.tokens[self.pos]
            if nxt.kind == "num":
                version = self.next_sig().val
            elif nxt.kind == "kw" and nxt.val == "as":
                self.next_sig()
                alias = self.next_sig().val
            elif nxt.kind == "sym" and nxt.val == ";":
                self.next_sig()
                break
            else:
                self.pos = save
                break
        return QmlImport(name=name, version=version, alias=alias)

    def parse_object(self, pre_name: str | None = None) -> QmlObject:
        name = pre_name if pre_name is not None else self.read_dotted_ident()
        brace = self.next_sig()
        if brace.kind != "sym" or brace.val != "{":
            raise PatchError(f"Expected '{{' for object {name}, got {brace}")
        children = self.parse_children_until_close()
        return QmlObject(name=name, children=children)

    def parse_children_until_close(self) -> list[object]:
        children: list[object] = []
        while True:
            tok = self.peek()
            if tok is None:
                raise PatchError("Unexpected EOF inside QML object")
            if tok.kind == "sym" and tok.val == "}":
                self.next_sig()
                return children
            if tok.kind == "sym" and tok.val == ";":
                self.next_sig()
                continue
            children.append(self.parse_child())

    def parse_children_snippet(self) -> list[object]:
        children: list[object] = []
        while True:
            tok = self.peek()
            if tok is None:
                return children
            if tok.kind == "sym" and tok.val == ";":
                self.next_sig()
                continue
            children.append(self.parse_child())

    def parse_child(self) -> object:
        tok = self.peek()
        assert tok is not None
        if tok.kind == "kw" and tok.val in ("readonly", "required", "default", "property"):
            nxt = self.peek(1)
            if not (tok.val == "property" and nxt and nxt.kind == "sym" and nxt.val == ":"):
                return self.parse_property()
        if tok.kind == "kw" and tok.val == "function":
            return self.parse_function()
        if tok.kind == "kw" and tok.val == "signal":
            return self.parse_signal()
        if tok.kind == "kw" and tok.val == "enum":
            return self.parse_enum()
        if tok.kind == "kw" and tok.val == "component":
            return self.parse_component()
        ident = self.read_dotted_ident()
        nxt = self.peek()
        if nxt is None:
            raise PatchError(f"Unexpected EOF after {ident}")
        if nxt.kind == "sym" and nxt.val == "{":
            return self.parse_object(pre_name=ident)
        if nxt.kind == "sym" and nxt.val == ":":
            self.next_sig()
            return self.parse_assignment_value(ident)
        raise PatchError(f"Unexpected token {nxt} after identifier {ident}")

    def parse_property(self) -> QmlProperty:
        modifiers: list[str] = []
        while True:
            t = self.peek()
            if t and t.kind == "kw" and t.val in ("readonly", "required", "default"):
                modifiers.append(self.next_sig().val)
            else:
                break
        kw = self.next_sig()
        if kw.kind != "kw" or kw.val != "property":
            raise PatchError(f"Expected 'property', got {kw}")
        prop_type = self.read_dotted_ident()
        if self.peek() and self.peek().kind == "sym" and self.peek().val == "<":
            self.next_sig()
            inner = self.read_dotted_ident()
            gt = self.next_sig()
            if gt.kind != "sym" or gt.val != ">":
                raise PatchError(f"Expected '>', got {gt}")
            prop_type = f"{prop_type}<{inner}>"
        name_tok = self.next_sig()
        name = name_tok.val
        nxt = self.peek()
        if nxt and nxt.kind == "sym" and nxt.val == ":":
            self.next_sig()
            val_obj, val_toks = self.parse_value_or_object()
            return QmlProperty(
                name=name,
                prop_type=prop_type,
                modifiers=modifiers,
                default_tokens=val_toks,
                default_object=val_obj,
            )
        return QmlProperty(name=name, prop_type=prop_type, modifiers=modifiers)

    def parse_function(self) -> QmlFunction:
        self.next_sig()
        name = self.next_sig().val
        arg_toks = self.read_balanced("(", ")")
        args_str = emit_tokens(arg_toks).strip()
        args = [a.strip() for a in args_str.split(",") if a.strip()] if args_str else []
        ret_type = None
        if self.peek() and self.peek().kind == "sym" and self.peek().val == ":":
            self.next_sig()
            ret_type = self.read_dotted_ident()
        body = self.read_balanced("{", "}")
        return QmlFunction(name=name, args=args, return_type=ret_type, body_tokens=body)

    def parse_signal(self) -> QmlSignal:
        self.next_sig()
        name = self.next_sig().val
        args_toks = None
        if self.peek() and self.peek().kind == "sym" and self.peek().val == "(":
            args_toks = self.read_balanced("(", ")")
        return QmlSignal(name=name, args_tokens=args_toks)

    def parse_enum(self) -> QmlEnum:
        self.next_sig()
        name = self.next_sig().val
        body = self.read_balanced("{", "}")
        text = emit_tokens(body).strip()
        values: list[tuple[str, str | None]] = []
        if text:
            for item in text.split(","):
                item = item.strip()
                if not item:
                    continue
                if "=" in item:
                    k, v = item.split("=", 1)
                    values.append((k.strip(), v.strip()))
                else:
                    values.append((item, None))
        return QmlEnum(name=name, values=values)

    def parse_component(self) -> QmlComponent:
        self.next_sig()
        name = self.next_sig().val
        colon = self.next_sig()
        if colon.kind != "sym" or colon.val != ":":
            raise PatchError(f"Expected ':' in component {name}, got {colon}")
        obj = self.parse_object()
        return QmlComponent(name=name, obj=obj)

    def parse_assignment_value(self, name: str) -> QmlAssignment:
        val_obj, val_toks = self.parse_value_or_object()
        return QmlAssignment(name=name, value_tokens=val_toks, value_object=val_obj)

    def _looks_like_object_value(self) -> bool:
        save = self.pos
        try:
            self.skip_trivia()
            if self.pos >= self.n or self.tokens[self.pos].kind != "ident":
                return False
            parts = [self.tokens[self.pos].val]
            self.pos += 1
            while True:
                self.skip_trivia()
                if self.pos < self.n and self.tokens[self.pos].kind == "sym" and self.tokens[self.pos].val == ".":
                    self.pos += 1
                    self.skip_trivia()
                    if self.pos < self.n and self.tokens[self.pos].kind == "ident":
                        parts.append(self.tokens[self.pos].val)
                        self.pos += 1
                    else:
                        return False
                else:
                    break
            self.skip_trivia()
            if self.pos < self.n and self.tokens[self.pos].kind == "sym" and self.tokens[self.pos].val == "{":
                return parts[-1][0].isupper()
            return False
        finally:
            self.pos = save

    def parse_value_or_object(self) -> tuple[QmlObject | None, list[Tok] | None]:
        self.skip_trivia()
        if self._looks_like_object_value():
            return self.parse_object(), None
        toks = self.read_expression_tokens()
        return None, toks

    def _next_starts_new_member_after_nl(self, idx: int) -> bool:
        n = self.n
        while idx < n and self.tokens[idx].is_trivia():
            idx += 1
        if idx >= n:
            return True
        t = self.tokens[idx]
        if t.kind == "sym" and t.val == "}":
            return True
        if t.kind == "kw" and t.val in ("property", "readonly", "required", "default", "function", "signal", "enum", "component"):
            return True
        if t.kind == "ident":
            j = idx + 1
            last_ident = t.val
            while True:
                while j < n and self.tokens[j].is_trivia():
                    j += 1
                if j < n and self.tokens[j].kind == "sym" and self.tokens[j].val == ".":
                    j += 1
                    while j < n and self.tokens[j].is_trivia():
                        j += 1
                    if j < n and self.tokens[j].kind in ("ident", "kw"):
                        last_ident = self.tokens[j].val
                        j += 1
                        continue
                break
            if j < n and self.tokens[j].kind == "sym":
                if self.tokens[j].val == "{":
                    return last_ident[0].isupper()
                if self.tokens[j].val == ":":
                    return True
        return False

    def read_expression_tokens(self) -> list[Tok]:
        self.skip_trivia()
        if self.pos < self.n and self.tokens[self.pos].kind == "sym" and self.tokens[self.pos].val == "{":
            open_tok = self.tokens[self.pos]
            inner = self.read_balanced("{", "}")
            return [open_tok] + inner + [Tok("sym", "}")]

        out: list[Tok] = []
        paren = 0
        bracket = 0
        brace = 0
        ternary_depth = 0
        last_sig: Tok | None = None

        while self.pos < self.n:
            t = self.tokens[self.pos]
            if paren == 0 and bracket == 0 and brace == 0:
                if t.kind == "sym" and t.val == "}":
                    break
                if t.kind == "sym" and t.val == ";":
                    self.pos += 1
                    break
                if t.kind == "nl":
                    j = self.pos + 1
                    while j < self.n and self.tokens[j].is_trivia():
                        j += 1
                    if j >= self.n:
                        self.pos += 1
                        break
                    nxt = self.tokens[j]
                    continues_prev = (
                        last_sig is not None
                        and last_sig.kind == "sym"
                        and last_sig.val in ("?", ":", "+", "-", "*", "/", "%", "&", "|", "=", "!", "<", ">", ",", ".")
                    )
                    continues_next = (
                        nxt.kind == "sym"
                        and (
                            nxt.val in ("?", "+", "*", "/", "%", "&", "|", ".", ",", "=")
                            or (nxt.val == ":" and ternary_depth > 0)
                            or (nxt.val == "-" and (last_sig is None or last_sig.kind != "sym"))
                        )
                    )
                    if continues_prev or continues_next:
                        out.append(t)
                        self.pos += 1
                        continue
                    if self._next_starts_new_member_after_nl(j):
                        self.pos += 1
                        break
                    if last_sig is not None:
                        self.pos += 1
                        break
            if t.kind == "sym":
                if t.val == "(":
                    paren += 1
                elif t.val == ")":
                    paren -= 1
                elif t.val == "[":
                    bracket += 1
                elif t.val == "]":
                    bracket -= 1
                elif t.val == "{":
                    brace += 1
                elif t.val == "}":
                    brace -= 1
                elif t.val == "?" and paren == 0 and bracket == 0 and brace == 0:
                    prev_c = self.tokens[self.pos - 1] if self.pos > 0 else None
                    nxt_c = self.tokens[self.pos + 1] if self.pos + 1 < self.n else None
                    is_nullish = (
                        (prev_c is not None and prev_c.kind == "sym" and prev_c.val == "?")
                        or (nxt_c is not None and nxt_c.kind == "sym" and nxt_c.val == "?")
                    )
                    is_optional_chain = nxt_c is not None and nxt_c.kind == "sym" and nxt_c.val == "."
                    if not is_nullish and not is_optional_chain:
                        ternary_depth += 1
                elif t.val == ":" and paren == 0 and bracket == 0 and brace == 0 and ternary_depth > 0:
                    ternary_depth -= 1
            if not t.is_trivia():
                last_sig = t
            out.append(t)
            self.pos += 1
            if brace == 0 and paren == 0 and bracket == 0 and t.kind == "sym" and t.val == "}":
                j = self.pos
                while j < self.n and self.tokens[j].is_trivia():
                    j += 1
                if j >= self.n or (self.tokens[j].kind == "sym" and self.tokens[j].val in ("}", ";")):
                    if j < self.n and self.tokens[j].val == ";":
                        self.pos = j + 1
                    break
        while out and out[-1].is_trivia():
            out.pop()
        return out


def emit_qml_object(obj: QmlObject, indent: int = 0) -> str:
    pad = "    " * indent
    lines = [f"{pad}{obj.name} {{"]
    for ch in obj.children:
        lines.append(emit_qml_child(ch, indent + 1))
    lines.append(f"{pad}}}")
    return "\n".join(lines)


def emit_qml_child(ch: object, indent: int) -> str:
    pad = "    " * indent
    if isinstance(ch, QmlObject):
        return emit_qml_object(ch, indent)
    if isinstance(ch, QmlProperty):
        mods = (" ".join(ch.modifiers) + " ") if ch.modifiers else ""
        head = f"{pad}{mods}property {ch.prop_type} {ch.name}"
        if ch.default_object is not None:
            rendered = emit_qml_object(ch.default_object, indent).lstrip()
            return f"{head}: {rendered}"
        if ch.default_tokens is not None:
            return f"{head}: {emit_tokens(ch.default_tokens).strip()}"
        return head
    if isinstance(ch, QmlAssignment):
        if ch.value_object is not None:
            rendered = emit_qml_object(ch.value_object, indent).lstrip()
            return f"{pad}{ch.name}: {rendered}"
        return f"{pad}{ch.name}: {emit_tokens(ch.value_tokens or []).strip()}"
    if isinstance(ch, QmlFunction):
        ret = f": {ch.return_type}" if ch.return_type else ""
        body = emit_tokens(ch.body_tokens)
        return f"{pad}function {ch.name}({', '.join(ch.args)}){ret} {{{body}}}"
    if isinstance(ch, QmlSignal):
        if ch.args_tokens is not None:
            return f"{pad}signal {ch.name}({emit_tokens(ch.args_tokens).strip()})"
        return f"{pad}signal {ch.name}"
    if isinstance(ch, QmlEnum):
        vals = ", ".join(f"{k} = {v}" if v is not None else k for k, v in ch.values)
        return f"{pad}enum {ch.name} {{ {vals} }}"
    if isinstance(ch, QmlComponent):
        rendered = emit_qml_object(ch.obj, indent).lstrip()
        return f"{pad}component {ch.name}: {rendered}"
    raise PatchError(f"Unknown QML child type: {type(ch)}")


def emit_qml_file(qf: QmlFile) -> str:
    parts: list[str] = []
    for pr in qf.pragmas:
        parts.append(f"pragma {pr.text}")
    for imp in qf.imports:
        line = f"import {imp.name}"
        if imp.version:
            line += f" {imp.version}"
        if imp.alias:
            line += f" as {imp.alias}"
        parts.append(line)
    if parts:
        parts.append("")
    if qf.root is not None:
        parts.append(emit_qml_object(qf.root, 0))
    return "\n".join(parts) + "\n"


@dataclass
class DiffTok:
    kind: DiffTokKind
    val: str
    line: int


def lex_qmd(text: str, hashtab: dict[str, str]) -> list[DiffTok]:
    out: list[DiffTok] = []
    i = 0
    n = len(text)
    line = 1
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
        elif c.isspace():
            i += 1
        elif c == ";":
            while i < n and text[i] != "\n":
                i += 1
        elif c == "[" and i + 1 < n and text[i + 1] == "[":
            j = i + 2
            quote = None
            if j < n and text[j] in ('"', "'", "`"):
                quote = text[j]
                j += 1
            end = text.find("]]", j)
            if end < 0:
                raise PatchError(f"Line {line}: unterminated [[...]] hash")
            raw = text[j:end]
            val = resolve_hash_parts(raw, hashtab, quote)
            out.append(DiffTok("str" if quote else "ident", val, line))
            i = end + 2
        elif c in ('"', "'", "`"):
            quote = c
            j = i + 1
            escaped = False
            while j < n:
                ch = text[j]
                if ch == "\n":
                    line += 1
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    break
                j += 1
            if j >= n:
                raise PatchError(f"Line {line}: unterminated string")
            raw = text[i:j + 1]
            if quote == "`":
                raw = raw[1:-1]
            out.append(DiffTok("str", raw, line))
            i = j + 1
        elif c == "{":
            start_line = line
            j = i + 1
            depth = 1
            while j < n and depth > 0:
                ch = text[j]
                if ch == "\n":
                    line += 1
                    j += 1
                elif ch == "/" and j + 1 < n and text[j + 1] == "/":
                    while j < n and text[j] != "\n":
                        j += 1
                elif ch == "/" and j + 1 < n and text[j + 1] == "*":
                    end = text.find("*/", j + 2)
                    if end < 0:
                        raise PatchError(f"Line {start_line}: unterminated block comment in QML block")
                    line += text[j:end + 2].count("\n")
                    j = end + 2
                elif ch == "~" and j + 1 < n and text[j + 1] == "&":
                    end = text.find("&~", j + 2)
                    if end < 0:
                        raise PatchError(f"Line {start_line}: unterminated ~&...&~ inside QML block")
                    line += text[j:end + 2].count("\n")
                    j = end + 2
                elif ch in ('"', "'", "`"):
                    q = ch
                    j += 1
                    esc = False
                    while j < n:
                        if text[j] == "\n":
                            line += 1
                        if esc:
                            esc = False
                        elif text[j] == "\\":
                            esc = True
                        elif text[j] == q:
                            j += 1
                            break
                        j += 1
                elif ch == "{":
                    depth += 1
                    j += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        break
                    j += 1
                else:
                    j += 1
            if depth != 0:
                raise PatchError(f"Line {start_line}: unclosed '{{' block")
            out.append(DiffTok("code", text[i + 1:j], start_line))
            i = j + 1
        elif c.isalnum() or c in "_-/":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "_-./"):
                j += 1
            word = text[i:j]
            if word in DIFF_KEYWORDS:
                out.append(DiffTok("kw", word, line))
            else:
                out.append(DiffTok("ident", word, line))
            i = j
        else:
            out.append(DiffTok("sym", c, line))
            i += 1
    return out


@dataclass
class PropPredicate:
    op: PropOp
    value: str | None = None


@dataclass
class NodeSelector:
    obj_type: str | None = None
    wildcard: bool = False
    named: str | None = None
    props: dict[str, PropPredicate] = field(default_factory=dict)

    def is_simple(self) -> bool:
        return not self.wildcard and self.obj_type is not None and self.named is None and not self.props


@dataclass
class AffectBlock:
    target_path: str
    actions: list[tuple]


class QmdParser:
    def __init__(self, tokens: list[DiffTok], source_name: str):
        self.tokens = tokens
        self.pos = 0
        self.n = len(tokens)
        self.source_name = source_name

    def peek(self) -> DiffTok | None:
        return self.tokens[self.pos] if self.pos < self.n else None

    def next(self) -> DiffTok:
        if self.pos >= self.n:
            raise PatchError(f"{self.source_name}: unexpected EOF")
        t = self.tokens[self.pos]
        self.pos += 1
        return t

    def expect_kw(self, kw: str) -> DiffTok:
        t = self.next()
        if t.kind != "kw" or t.val != kw:
            raise PatchError(f"{self.source_name}:{t.line}: expected {kw}, got {t.val}")
        return t

    def read_node(self) -> NodeSelector:
        t = self.next()
        if t.kind == "sym" and t.val == "?":
            sel = NodeSelector(wildcard=True)
        elif t.kind == "ident":
            sel = NodeSelector(obj_type=t.val)
        else:
            raise PatchError(f"{self.source_name}:{t.line}: expected selector type or '?', got {t.val}")

        while self.pos < self.n:
            p = self.tokens[self.pos]
            if p.kind != "sym":
                break
            if p.val in ("[", "]"):
                self.pos += 1
                continue
            if p.val == ":":
                self.pos += 1
                sel.named = self.next().val
            elif p.val == "#":
                self.pos += 1
                sel.props["id"] = PropPredicate("eq", self.next().val)
            elif p.val == "!":
                self.pos += 1
                sel.props[self.next().val] = PropPredicate("exists")
            elif p.val == ".":
                self.pos += 1
                prop = self.next().val
                op_tok = self.next()
                if op_tok.kind == "sym" and op_tok.val == "=":
                    sel.props[prop] = PropPredicate("eq", self.next().val)
                elif op_tok.kind == "sym" and op_tok.val == "~":
                    sel.props[prop] = PropPredicate("contains", self.next().val)
                else:
                    raise PatchError(f"{self.source_name}:{op_tok.line}: expected '=' or '~', got {op_tok.val}")
            else:
                break
        if sel.wildcard and not sel.props and sel.named is None:
            raise PatchError(f"{self.source_name}:{t.line}: wildcard selector requires specifiers")
        return sel

    def read_tree(self) -> list[NodeSelector]:
        nodes = [self.read_node()]
        while self.peek() and self.peek().kind == "sym" and self.peek().val == ">":
            self.next()
            nodes.append(self.read_node())
        return nodes

    def parse(self) -> list[AffectBlock]:
        blocks: list[AffectBlock] = []
        while self.peek() is not None:
            self.expect_kw("AFFECT")
            path_tok = self.next()
            target_path = path_tok.val.strip('"').strip("'")
            actions = self.parse_actions(end_kw="AFFECT")
            blocks.append(AffectBlock(target_path=target_path, actions=actions))
        return blocks

    def parse_actions(self, end_kw: str) -> list[tuple]:
        actions: list[tuple] = []
        while True:
            t = self.next()
            if t.kind != "kw":
                raise PatchError(f"{self.source_name}:{t.line}: expected action keyword, got {t.val}")
            if t.val == "END":
                self.expect_kw(end_kw)
                return actions
            if t.val == "IMPORT":
                mod = self.next().val
                ver = self.next().val
                alias = None
                if self.peek() and self.peek().kind == "kw" and self.peek().val == "AS":
                    self.next()
                    alias = self.next().val
                actions.append(("IMPORT", t.line, mod, ver, alias))
            elif t.val == "TRAVERSE":
                tree = self.read_tree()
                sub = self.parse_actions(end_kw="TRAVERSE")
                actions.append(("TRAVERSE", t.line, tree, sub))
            elif t.val == "ASSERT":
                tree = self.read_tree()
                actions.append(("ASSERT", t.line, tree))
            elif t.val == "LOCATE":
                dir_tok = self.next()
                if dir_tok.kind != "kw" or dir_tok.val not in ("BEFORE", "AFTER"):
                    raise PatchError(f"{self.source_name}:{dir_tok.line}: expected BEFORE or AFTER")
                if self.peek() and self.peek().kind == "kw" and self.peek().val == "ALL":
                    self.next()
                    actions.append(("LOCATE", t.line, dir_tok.val, None))
                else:
                    actions.append(("LOCATE", t.line, dir_tok.val, self.read_tree()))
            elif t.val == "INSERT":
                code = self.next()
                if code.kind != "code":
                    raise PatchError(f"{self.source_name}:{code.line}: expected '{{...}}' after INSERT")
                actions.append(("INSERT", t.line, code.val))
            elif t.val == "REPLACE":
                tree = self.read_tree()
                self.expect_kw("WITH")
                code = self.next()
                if code.kind != "code":
                    raise PatchError(f"{self.source_name}:{code.line}: expected '{{...}}' after WITH")
                actions.append(("REPLACE", t.line, tree, code.val))
            elif t.val == "REMOVE":
                sel = self.read_node()
                actions.append(("REMOVE", t.line, sel))
            elif t.val in ("REBUILD", "REDEFINE"):
                is_redefine = t.val == "REDEFINE"
                sel = self.read_node()
                steps = self.parse_rebuild_steps(end_kw=t.val)
                actions.append((t.val, t.line, sel, is_redefine, steps))
            else:
                raise PatchError(f"{self.source_name}:{t.line}: unsupported action {t.val}")

    def parse_rebuild_steps(self, end_kw: str) -> list[tuple]:
        steps: list[tuple] = []
        while True:
            t = self.next()
            if t.kind != "kw":
                raise PatchError(f"{self.source_name}:{t.line}: expected rebuild keyword, got {t.val}")
            if t.val == "END":
                self.expect_kw(end_kw)
                return steps
            if t.val == "LOCATE":
                dir_tok = self.next()
                if dir_tok.kind != "kw" or dir_tok.val not in ("BEFORE", "AFTER"):
                    raise PatchError(f"{self.source_name}:{dir_tok.line}: expected BEFORE or AFTER")
                nxt = self.next()
                if nxt.kind == "kw" and nxt.val == "ALL":
                    steps.append(("LOCATE", t.line, dir_tok.val, None))
                elif nxt.kind == "code":
                    steps.append(("LOCATE", t.line, dir_tok.val, nxt.val))
                else:
                    raise PatchError(f"{self.source_name}:{nxt.line}: expected ALL or '{{...}}'")
            elif t.val == "INSERT":
                nxt = self.next()
                if nxt.kind == "kw" and nxt.val == "ARGUMENT":
                    name = self.next().val
                    self.expect_kw("AT")
                    pos = int(self.next().val)
                    steps.append(("INSERT_ARG", t.line, name, pos))
                elif nxt.kind == "code":
                    steps.append(("INSERT", t.line, nxt.val))
                else:
                    raise PatchError(f"{self.source_name}:{nxt.line}: expected ARGUMENT or '{{...}}'")
            elif t.val == "REMOVE":
                nxt = self.next()
                if nxt.kind == "kw" and nxt.val == "LOCATED":
                    steps.append(("REMOVE_LOCATED", t.line))
                elif nxt.kind == "kw" and nxt.val == "ARGUMENT":
                    name = self.next().val
                    self.expect_kw("AT")
                    pos = int(self.next().val)
                    steps.append(("REMOVE_ARG", t.line, name, pos))
                elif nxt.kind == "kw" and nxt.val == "UNTIL":
                    u = self.next()
                    if u.kind == "kw" and u.val == "END":
                        steps.append(("REMOVE_UNTIL_END", t.line))
                    elif u.kind == "code":
                        steps.append(("REMOVE_UNTIL_STREAM", t.line, u.val))
                    else:
                        raise PatchError(f"{self.source_name}:{u.line}: expected END or '{{...}}'")
                elif nxt.kind == "code":
                    steps.append(("REMOVE_STREAM", t.line, nxt.val))
                else:
                    raise PatchError(f"{self.source_name}:{nxt.line}: unsupported REMOVE target {nxt.val}")
            elif t.val == "RENAME":
                self.expect_kw("ARGUMENT")
                name = self.next().val
                self.expect_kw("AT")
                pos = int(self.next().val)
                self.expect_kw("TO")
                new_name = self.next().val
                steps.append(("RENAME_ARG", t.line, name, pos, new_name))
            elif t.val == "REPLACE":
                nxt = self.next()
                if nxt.kind == "kw" and nxt.val == "LOCATED":
                    what = None
                elif nxt.kind == "code":
                    what = nxt.val
                else:
                    raise PatchError(f"{self.source_name}:{nxt.line}: invalid REPLACE target")
                self.expect_kw("WITH")
                repl = self.next()
                if repl.kind != "code":
                    raise PatchError(f"{self.source_name}:{repl.line}: expected '{{...}}' after WITH")
                steps.append(("REPLACE", t.line, what, repl.val))
            else:
                raise PatchError(f"{self.source_name}:{t.line}: unsupported rebuild instruction {t.val}")


def matches_object(obj: QmlObject, sel: NodeSelector, assigned_name: str | None) -> bool:
    if not sel.wildcard and sel.obj_type is not None and obj.name != sel.obj_type:
        return False
    if sel.named is not None and assigned_name != sel.named:
        return False
    for prop, pred in sel.props.items():
        matched = False
        for ch in obj.children:
            if isinstance(ch, QmlAssignment) and ch.name == prop:
                val = assignment_str_value(ch)
                if pred.op == "exists":
                    matched = True
                elif pred.op == "eq" and val == pred.value:
                    matched = True
                elif pred.op == "contains" and val is not None and pred.value is not None and pred.value in val:
                    matched = True
            elif isinstance(ch, QmlProperty) and ch.name == prop:
                if pred.op == "exists":
                    matched = True
                elif ch.default_tokens is not None:
                    val = "".join(t.val for t in ch.default_tokens if not t.is_trivia())
                    if pred.op == "eq" and val == pred.value:
                        matched = True
                    elif pred.op == "contains" and pred.value is not None and pred.value in val:
                        matched = True
        if not matched:
            return False
    return True


def locate_objects(roots: list[QmlObject], tree: list[NodeSelector]) -> list[QmlObject]:
    current = list(roots)
    for sel in tree:
        nxt: list[QmlObject] = []
        for parent in current:
            for ch in parent.children:
                cand: tuple[str | None, QmlObject] | None = None
                if isinstance(ch, QmlObject):
                    cand = (None, ch)
                elif isinstance(ch, QmlAssignment) and ch.value_object is not None:
                    cand = (ch.name, ch.value_object)
                elif isinstance(ch, QmlProperty) and ch.default_object is not None:
                    cand = (ch.name, ch.default_object)
                elif isinstance(ch, QmlComponent):
                    cand = (ch.name, ch.obj)
                if cand is None:
                    continue
                assigned_name, obj = cand
                if sel.wildcard:
                    # Wildcard: match directly and also descend recursively
                    if matches_object(obj, sel, assigned_name):
                        nxt.append(obj)
                    nxt.extend(locate_objects([obj], [sel]))
                else:
                    if matches_object(obj, sel, assigned_name):
                        nxt.append(obj)
        current = nxt
    return current


def find_matching_children(obj: QmlObject, tree: list[NodeSelector]) -> list[int]:
    indices: list[int] = []
    if len(tree) == 1 and tree[0].is_simple():
        target = tree[0].obj_type
        for i, ch in enumerate(obj.children):
            if isinstance(ch, QmlObject):
                if ch.name == target:
                    indices.append(i)
            elif child_name(ch) == target:
                indices.append(i)
        return indices
    for i, ch in enumerate(obj.children):
        wrapper = QmlObject(name="", children=[ch])
        if locate_objects([wrapper], tree):
            indices.append(i)
    return indices


def find_substream_matches(haystack: list[Tok], needle: list[Tok], start: int) -> list[SubstreamMatch]:
    sig_needle = sig_tokens(needle)
    if not sig_needle:
        raise PatchError("Empty REBUILD LOCATE substream")
    sig_indices = [i for i in range(start, len(haystack)) if not haystack[i].is_trivia()]
    matches: list[SubstreamMatch] = []
    k = len(sig_needle)
    for pos in range(len(sig_indices) - k + 1):
        ok = True
        for offset in range(k):
            ht = haystack[sig_indices[pos + offset]]
            nt = sig_needle[offset]
            if ht.val != nt.val:
                ok = False
                break
        if ok:
            s_idx = sig_indices[pos]
            e_idx = sig_indices[pos + k - 1] + 1
            matches.append(SubstreamMatch(start=s_idx, length=e_idx - s_idx))
    return matches


def execute_rebuild(
    steps: list[tuple],
    args: list[str] | None,
    stream: list[Tok],
    hashtab: dict[str, str],
    ctx: str,
    *,
    strict: bool,
    forbid_rebuild_replace: bool,
) -> tuple[list[str] | None, list[Tok]]:
    stream = list(stream)
    args = list(args) if args is not None else None
    position: int | None = None
    located_tokens: list[Tok] | None = None

    for step in steps:
        op = step[0]
        line = step[1]
        if op == "INSERT_ARG":
            _, _, name, idx = step
            if args is None:
                raise PatchError(f"{ctx}:{line}: INSERT ARGUMENT on non-function")
            if idx > len(args):
                raise PatchError(f"{ctx}:{line}: argument index {idx} out of range")
            args.insert(idx, name)
        elif op == "REMOVE_ARG":
            _, _, name, idx = step
            if args is None or idx >= len(args) or args[idx] != name:
                raise PatchError(f"{ctx}:{line}: cannot remove argument {name} at {idx}")
            args.pop(idx)
        elif op == "RENAME_ARG":
            _, _, name, idx, new_name = step
            if args is None or idx >= len(args) or args[idx] != name:
                raise PatchError(f"{ctx}:{line}: cannot rename argument {name} at {idx}")
            args[idx] = new_name
        elif op == "LOCATE":
            _, _, direction, code = step
            if code is None:
                position = 0 if direction == "BEFORE" else len(stream)
                located_tokens = None
            else:
                needle = lex_qml(code, hashtab)
                cur = 0 if position is None else position
                matches = find_substream_matches(stream, needle, cur)
                if not matches:
                    raise PatchError(f"{ctx}:{line}: REBUILD LOCATE substream not found: {code.strip()!r}")
                if strict and len(matches) > 1:
                    raise PatchError(
                        f"{ctx}:{line}: ambiguous REBUILD LOCATE substream ({len(matches)} matches): {code.strip()!r}"
                    )
                hit = matches[0]
                located_tokens = needle
                position = hit.start if direction == "BEFORE" else hit.start + hit.length
        elif op == "INSERT":
            _, _, code = step
            if position is None:
                raise PatchError(f"{ctx}:{line}: REBUILD INSERT requires LOCATE first")
            ins = [Tok("ws", " ")] + lex_qml(code, hashtab) + [Tok("ws", " ")]
            stream[position:position] = ins
            position += len(ins)
        elif op == "REMOVE_LOCATED":
            if position is None or located_tokens is None:
                raise PatchError(f"{ctx}:{line}: REMOVE LOCATED requires LOCATE substream first")
            matches = find_substream_matches(stream, located_tokens, position)
            if not matches or matches[0].start != position:
                raise PatchError(f"{ctx}:{line}: LOCATED substream not at current cursor position")
            hit = matches[0]
            del stream[hit.start:hit.start + hit.length]
        elif op == "REMOVE_STREAM":
            _, _, code = step
            if position is None:
                raise PatchError(f"{ctx}:{line}: REMOVE stream requires LOCATE first")
            needle = lex_qml(code, hashtab)
            matches = find_substream_matches(stream, needle, position)
            if not matches or matches[0].start != position:
                raise PatchError(f"{ctx}:{line}: REMOVE substream not at current cursor")
            hit = matches[0]
            del stream[hit.start:hit.start + hit.length]
        elif op == "REMOVE_UNTIL_END":
            if position is None:
                raise PatchError(f"{ctx}:{line}: REMOVE UNTIL END requires LOCATE first")
            del stream[position:]
        elif op == "REMOVE_UNTIL_STREAM":
            _, _, code = step
            if position is None:
                raise PatchError(f"{ctx}:{line}: REMOVE UNTIL requires LOCATE first")
            needle = lex_qml(code, hashtab)
            matches = find_substream_matches(stream, needle, position)
            if not matches:
                raise PatchError(f"{ctx}:{line}: REMOVE UNTIL substream not found")
            if strict and len(matches) > 1:
                raise PatchError(f"{ctx}:{line}: ambiguous REMOVE UNTIL substream ({len(matches)} matches)")
            del stream[position:matches[0].start]
            located_tokens = needle
        elif op == "REPLACE":
            if forbid_rebuild_replace:
                raise PatchError(
                    f"{ctx}:{line}: REPLACE inside REBUILD is forbidden (triggers qmldiff unsigned underflow); "
                    "use LOCATE BEFORE + REMOVE LOCATED + INSERT"
                )
            _, _, what_code, repl_code = step
            if position is None:
                raise PatchError(f"{ctx}:{line}: REBUILD REPLACE requires LOCATE first")
            needle = located_tokens if what_code is None else lex_qml(what_code, hashtab)
            if needle is None:
                raise PatchError(f"{ctx}:{line}: REPLACE LOCATED without LOCATE")
            matches = find_substream_matches(stream, needle, position)
            if not matches:
                raise PatchError(f"{ctx}:{line}: REBUILD REPLACE substream not found")
            hit = matches[0]
            repl = lex_qml(repl_code, hashtab)
            stream[hit.start:hit.start + hit.length] = repl
            position = hit.start + len(repl)
        else:
            raise PatchError(f"{ctx}:{line}: unsupported rebuild op {op}")
    return args, stream


def apply_actions(
    qml_file: QmlFile,
    roots: list[QmlObject],
    actions: list[tuple],
    hashtab: dict[str, str],
    source_name: str,
    *,
    strict: bool,
    forbid_rebuild_replace: bool,
    is_top_level: bool,
) -> None:
    current = list(roots)
    cursor: int | None = None

    def require_single(line: int, op: str) -> QmlObject:
        if len(current) == 0:
            raise PatchError(f"{source_name}:{line}: {op} has 0 target objects")
        if len(current) > 1:
            raise PatchError(f"{source_name}:{line}: ambiguous {op} target ({len(current)} objects)")
        return current[0]

    for action in actions:
        op = action[0]
        line = action[1]
        if op == "IMPORT":
            if not is_top_level:
                raise PatchError(f"{source_name}:{line}: IMPORT is only valid at top level of AFFECT")
            _, _, mod, ver, alias = action
            existing = next((imp for imp in qml_file.imports if imp.name == mod), None)
            if existing is not None:
                if existing.version is None:
                    existing.version = ver
                if existing.version != ver or existing.alias != alias:
                    raise PatchError(f"{source_name}:{line}: conflicting IMPORT {mod} {ver}")
            else:
                qml_file.imports.append(QmlImport(name=mod, version=ver, alias=alias))
        elif op == "TRAVERSE":
            _, _, tree, sub = action
            if is_top_level:
                # Top-level TRAVERSE matches against the file's root object itself
                wrapper = QmlObject(name="", children=[qml_file.root] if qml_file.root else [])
                matched = locate_objects([wrapper], tree)
            else:
                matched = locate_objects(current, tree)
            if not matched:
                raise PatchError(f"{source_name}:{line}: TRAVERSE matched 0 objects")
            if strict and len(matched) > 1 and not (sub and sub[0][0] == "ASSERT"):
                raise PatchError(f"{source_name}:{line}: ambiguous TRAVERSE matched {len(matched)} objects")
            apply_actions(
                qml_file,
                matched,
                sub,
                hashtab,
                source_name,
                strict=strict,
                forbid_rebuild_replace=forbid_rebuild_replace,
                is_top_level=False,
            )
        elif op == "ASSERT":
            _, _, tree = action
            kept: list[QmlObject] = []
            for obj in current:
                if len(tree) == 1 and tree[0].is_simple():
                    if any(child_name(ch) == tree[0].obj_type for ch in obj.children):
                        kept.append(obj)
                        continue
                if locate_objects([obj], tree):
                    kept.append(obj)
            if not kept:
                raise PatchError(f"{source_name}:{line}: ASSERT eliminated all target objects")
            current = kept
        elif op == "LOCATE":
            _, _, direction, tree = action
            obj = require_single(line, "LOCATE")
            if tree is None:
                cursor = 0 if direction == "BEFORE" else len(obj.children)
            else:
                idxs = find_matching_children(obj, tree)
                if not idxs:
                    raise PatchError(f"{source_name}:{line}: LOCATE matched 0 children")
                if strict and len(idxs) > 1:
                    raise PatchError(f"{source_name}:{line}: ambiguous LOCATE matched {len(idxs)} children")
                cursor = idxs[0] if direction == "BEFORE" else idxs[0] + 1
        elif op == "INSERT":
            _, _, code = action
            obj = require_single(line, "INSERT")
            if cursor is None:
                raise PatchError(f"{source_name}:{line}: INSERT requires LOCATE first")
            new_children = QmlParser(lex_qml(code, hashtab)).parse_children_snippet()
            obj.children[cursor:cursor] = new_children
            cursor += len(new_children)
        elif op == "REPLACE":
            _, _, tree, code = action
            obj = require_single(line, "REPLACE")
            idxs = find_matching_children(obj, tree)
            if not idxs:
                raise PatchError(f"{source_name}:{line}: REPLACE matched 0 children")
            if strict and len(idxs) > 1:
                raise PatchError(f"{source_name}:{line}: ambiguous REPLACE matched {len(idxs)} children")
            idx = idxs[0]
            new_children = QmlParser(lex_qml(code, hashtab)).parse_children_snippet()
            obj.children[idx:idx + 1] = new_children
            cursor = idx + len(new_children)
        elif op == "REMOVE":
            _, _, sel = action
            obj = require_single(line, "REMOVE")
            idxs = find_matching_children(obj, [sel])
            if not idxs:
                raise PatchError(f"{source_name}:{line}: REMOVE matched 0 children for {sel.obj_type}")
            if strict and len(idxs) > 1:
                raise PatchError(f"{source_name}:{line}: ambiguous REMOVE matched {len(idxs)} children for {sel.obj_type}")
            del obj.children[idxs[0]]
        elif op in ("REBUILD", "REDEFINE"):
            _, _, sel, is_redefine, steps = action
            obj = require_single(line, op)
            idxs = find_matching_children(obj, [sel])
            if not idxs:
                raise PatchError(f"{source_name}:{line}: {op} matched 0 children for {sel.obj_type}")
            if strict and len(idxs) > 1:
                raise PatchError(f"{source_name}:{line}: ambiguous {op} matched {len(idxs)} children for {sel.obj_type}")
            idx = idxs[0]
            ch = obj.children[idx]
            ctx = f"{source_name}({op} {sel.obj_type})"
            if is_redefine:
                rendered = emit_qml_child(ch, 0)
                toks = lex_qml(rendered)
                _, new_toks = execute_rebuild(
                    steps, None, toks, hashtab, ctx,
                    strict=strict, forbid_rebuild_replace=forbid_rebuild_replace,
                )
                new_children = QmlParser(new_toks).parse_children_snippet()
                obj.children[idx:idx + 1] = new_children
            else:
                if isinstance(ch, QmlFunction):
                    new_args, new_body = execute_rebuild(
                        steps, ch.args, ch.body_tokens, hashtab, ctx,
                        strict=strict, forbid_rebuild_replace=forbid_rebuild_replace,
                    )
                    assert new_args is not None
                    ch.args = new_args
                    ch.body_tokens = new_body
                elif isinstance(ch, QmlAssignment) and ch.value_tokens is not None:
                    _, new_val = execute_rebuild(
                        steps, None, ch.value_tokens, hashtab, ctx,
                        strict=strict, forbid_rebuild_replace=forbid_rebuild_replace,
                    )
                    ch.value_tokens = new_val
                elif isinstance(ch, QmlProperty) and ch.default_tokens is not None:
                    _, new_val = execute_rebuild(
                        steps, None, ch.default_tokens, hashtab, ctx,
                        strict=strict, forbid_rebuild_replace=forbid_rebuild_replace,
                    )
                    ch.default_tokens = new_val
                else:
                    raise PatchError(f"{source_name}:{line}: cannot REBUILD child {sel.obj_type} of type {type(ch)}")
        else:
            raise PatchError(f"{source_name}:{line}: unknown action {op}")


def load_qml_tree(stock_dir: Path) -> dict[str, QmlFile]:
    tree: dict[str, QmlFile] = {}
    for p in sorted(stock_dir.rglob("*.qml")):
        rel = "/" + p.relative_to(stock_dir).as_posix()
        toks = lex_qml(p.read_text(encoding="utf-8"))
        tree[rel] = QmlParser(toks).parse_file()
    return tree


def apply_qmd_file(
    qml_tree: dict[str, QmlFile],
    qmd_path: Path,
    hashtab: dict[str, str],
    *,
    strict: bool,
    forbid_rebuild_replace: bool,
) -> list[str]:
    text = qmd_path.read_text(encoding="utf-8")
    diff_toks = lex_qmd(text, hashtab)
    blocks = QmdParser(diff_toks, qmd_path.name).parse()
    touched: list[str] = []
    for block in blocks:
        target = block.target_path
        if not target.startswith("/"):
            target = "/" + target
        if target not in qml_tree:
            raise PatchError(f"{qmd_path.name}: AFFECT target not found in QML tree: {target}")
        qml_file = qml_tree[target]
        if qml_file.root is None:
            raise PatchError(f"{qmd_path.name}: target {target} has no root QML object")
        apply_actions(
            qml_file,
            [qml_file.root],
            block.actions,
            hashtab,
            qmd_path.name,
            strict=strict,
            forbid_rebuild_replace=forbid_rebuild_replace,
            is_top_level=True,
        )
        touched.append(target)
    return touched


def verify_stock_checksums(stock_qml_dir: Path, checksums_path: Path) -> None:
    if not checksums_path.is_file():
        raise PatchError(f"Stock QML checksum manifest not found: {checksums_path}")
    try:
        expected = json.loads(checksums_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PatchError(f"Invalid JSON in stock QML checksum manifest {checksums_path}: {exc}") from exc
    if not isinstance(expected, dict) or not expected:
        raise PatchError(f"Stock QML checksum manifest must be a non-empty object: {checksums_path}")

    actual: dict[str, str] = {}
    for p in sorted(stock_qml_dir.rglob("*.qml")):
        rel = "/" + p.relative_to(stock_qml_dir).as_posix()
        actual[rel] = sha256_file(p)

    if sorted(actual.keys()) != sorted(expected.keys()):
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        raise PatchError(f"Stock QML inventory mismatch: missing={missing}, extra={extra}")

    for rel, want in sorted(expected.items()):
        got = actual[rel]
        if got != want:
            raise PatchError(f"Stock QML checksum mismatch for {rel}: got {got}, expected {want}")


def verify_patches(
    *,
    stock_qml_dir: Path,
    hashtab_path: Path,
    qmd_paths: list[Path],
    upstream_bettertoc: Path | None,
    expected_upstream_sha256: str | None,
    emit_dir: Path | None,
    strict: bool = True,
    stock_checksums_path: Path | None = None,
) -> dict[str, str]:
    if not stock_qml_dir.is_dir():
        raise PatchError(f"Stock QML directory not found: {stock_qml_dir}")
    if not hashtab_path.is_file():
        raise PatchError(f"Hashtab file not found: {hashtab_path}")
    if stock_checksums_path is not None:
        verify_stock_checksums(stock_qml_dir, stock_checksums_path)

    hashtab: dict[str, str] = json.loads(hashtab_path.read_text(encoding="utf-8"))

    # Match upstream checks against the actual betterToc.qmd bytes being applied.
    applied_bt = [p for p in qmd_paths if p.name == "betterToc.qmd"]
    if len(applied_bt) > 1:
        raise PatchError(f"Multiple betterToc.qmd files supplied: {[str(p) for p in applied_bt]}")
    checked_upstream = applied_bt[0] if applied_bt else upstream_bettertoc

    upstream_before: str | None = None
    if checked_upstream is not None:
        if not checked_upstream.is_file():
            raise PatchError(f"Upstream betterToc.qmd not found: {checked_upstream}")
        upstream_before = sha256_file(checked_upstream)
        if expected_upstream_sha256 and upstream_before != expected_upstream_sha256:
            raise PatchError(
                f"Upstream betterToc.qmd sha256 mismatch: got {upstream_before}, expected {expected_upstream_sha256}"
            )
    if (
        upstream_bettertoc is not None
        and checked_upstream is not None
        and upstream_bettertoc.resolve() != checked_upstream.resolve()
        and expected_upstream_sha256
    ):
        raise PatchError(
            f"Applied betterToc.qmd ({checked_upstream}) differs from --upstream-bettertoc ({upstream_bettertoc})"
        )

    qml_tree = load_qml_tree(stock_qml_dir)
    if not qml_tree:
        raise PatchError(f"No .qml files found in {stock_qml_dir}")

    # Apply in alphabetical basename order (matching qt-resource-rebuilder / qmldiff directory order)
    ordered = sorted(qmd_paths, key=lambda p: p.name)
    for qmd_path in ordered:
        if not qmd_path.is_file():
            raise PatchError(f"QMD patch file not found: {qmd_path}")
        is_upstream = checked_upstream is not None and qmd_path.resolve() == checked_upstream.resolve()
        apply_qmd_file(
            qml_tree,
            qmd_path,
            hashtab,
            strict=strict,
            forbid_rebuild_replace=not is_upstream,
        )

    if checked_upstream is not None:
        upstream_after = sha256_file(checked_upstream)
        if upstream_after != upstream_before:
            raise PatchError("Upstream betterToc.qmd was modified during patch verification")

    emitted: dict[str, str] = {}
    for rel, qf in sorted(qml_tree.items()):
        rendered = emit_qml_file(qf)
        QmlParser(lex_qml(rendered)).parse_file()
        emitted[rel] = rendered
        if emit_dir is not None:
            dest = emit_dir / rel.lstrip("/")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(rendered, encoding="utf-8")

    return emitted


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    repo_root = Path(__file__).resolve().parent
    fixtures = repo_root / "tests" / "fixtures" / "doc-links"

    parser = argparse.ArgumentParser(description="Apply and strictly verify doc-links QMD patches offline")
    parser.add_argument("--stock-qml", type=Path, default=fixtures / "stock-qml")
    parser.add_argument("--stock-checksums", type=Path, default=fixtures / "stock-qml-checksums.json")
    parser.add_argument("--allow-unpinned-stock", action="store_true", help="Skip stock QML checksum verification")
    parser.add_argument("--hashtab", type=Path, default=fixtures / "hashtab.json")
    parser.add_argument("--upstream-bettertoc", type=Path, default=None)
    parser.add_argument("--inputs", type=Path, default=repo_root / "inputs.json")
    parser.add_argument("--expected-upstream-sha256", default=None)
    parser.add_argument("--qmd", type=Path, action="append", default=None, help="QMD file to apply (repeatable)")
    parser.add_argument("--emit-dir", type=Path, default=None, help="Write patched QML tree to this directory")
    parser.add_argument("--no-strict", action="store_true", help="Disable strict ambiguity rejection")
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root = Path(__file__).resolve().parent
    manifest: dict[str, object] | None = None
    need_sha = args.expected_upstream_sha256 is None
    need_fixture = args.qmd is None and args.upstream_bettertoc is None

    if need_sha or need_fixture:
        if not args.inputs or not args.inputs.is_file():
            raise PatchError(f"Declared inputs manifest not found: {args.inputs}")
        try:
            manifest = json.loads(args.inputs.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PatchError(f"Invalid JSON in {args.inputs}: {exc}") from exc
        if not isinstance(manifest, dict):
            raise PatchError(f"Declared inputs manifest must be an object: {args.inputs}")

    bt_entry: dict[str, object] = {}
    if manifest is not None:
        pinned_upstream = manifest.get("pinned_upstream")
        if isinstance(pinned_upstream, dict) and isinstance(pinned_upstream.get("betterToc.qmd"), dict):
            bt_entry = pinned_upstream["betterToc.qmd"]

    expected_sha = args.expected_upstream_sha256
    if need_sha:
        expected_sha = bt_entry.get("sha256")
        if not isinstance(expected_sha, str) or not expected_sha:
            raise PatchError(f"Declared inputs manifest missing pinned upstream betterToc.qmd sha256: {args.inputs}")

    if args.qmd is not None:
        qmd_paths = list(args.qmd)
        applied_bt = [p for p in qmd_paths if p.name == "betterToc.qmd"]
        if args.upstream_bettertoc is not None:
            upstream_path = args.upstream_bettertoc
        elif applied_bt:
            upstream_path = applied_bt[0]
        else:
            upstream_path = None
    else:
        if args.upstream_bettertoc is not None:
            upstream_path = args.upstream_bettertoc
        else:
            fixture_path = bt_entry.get("fixture_path")
            if not isinstance(fixture_path, str) or not fixture_path:
                raise PatchError(
                    f"Declared inputs manifest missing pinned upstream betterToc.qmd fixture_path: {args.inputs}"
                )
            if Path(fixture_path).is_absolute():
                raise PatchError(f"Declared inputs manifest fixture_path must be relative: {fixture_path}")
            manifest_root = args.inputs.resolve().parent
            resolved_upstream = (manifest_root / fixture_path).resolve()
            if not resolved_upstream.is_relative_to(manifest_root):
                raise PatchError(f"Declared inputs manifest fixture_path escapes manifest root: {fixture_path}")
            upstream_path = resolved_upstream
        qmd_paths = [
            upstream_path,
            repo_root / "files" / "docLinks.qmd",
            repo_root / "files" / "linkToDocumentFromSelection.qmd",
        ]

    emitted = verify_patches(
        stock_qml_dir=args.stock_qml,
        hashtab_path=args.hashtab,
        qmd_paths=qmd_paths,
        upstream_bettertoc=upstream_path,
        expected_upstream_sha256=expected_sha,
        emit_dir=args.emit_dir,
        strict=not args.no_strict,
        stock_checksums_path=None if args.allow_unpinned_stock else args.stock_checksums,
    )
    print(f"Verified {len(qmd_paths)} QMD patch(es) across {len(emitted)} QML file(s).")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PatchError as exc:
        print(f"PATCH VERIFICATION FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
