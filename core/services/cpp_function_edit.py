"""Resolve a C++ body edit against live source, never against a snippet/name alone."""
from __future__ import annotations

import re
from dataclasses import dataclass


class CppEditError(ValueError):
    """The proposed definition cannot safely be applied as a same-signature edit."""


def _tokens(node, start, end):
    """Tokens in a header range. Keep token boundaries and string values, not trivia."""
    if node.end_byte <= start or node.start_byte >= end or node.type == "comment":
        return
    if not node.child_count or node.type in {"string_literal", "raw_string_literal", "char_literal"}:
        yield node.text
    else:
        for child in node.children:
            yield from _tokens(child, start, end)


def _path(name):
    parts = []
    while name.type == "qualified_identifier":
        scope = name.child_by_field_name("scope")
        if scope is None:  # an explicitly global scope cannot be treated as relative
            parts.append(b"")
        else:
            parts.append(b"".join(_tokens(scope, scope.start_byte, scope.end_byte)))
        name = name.child_by_field_name("name")
    return tuple(parts), name


@dataclass
class _Header:
    outer: object
    body: object
    leaf: object
    owner: tuple
    name: bytes
    prefix: tuple
    type_prefix: tuple
    suffix: tuple
    ordinary_suffix: tuple
    params: tuple
    parameter_types: tuple
    cvref: tuple
    qualified_at: int
    leaf_at: int
    typed: bool


def _parameter_types(params):
    """Drop only the parameter identifier and default expression, never type tokens."""
    types = []
    for param in params.children:
        if param.type in {"(", ",", ")", "comment"}:
            continue
        decl = param.child_by_field_name("declarator")
        while decl and decl.type not in ("identifier", "qualified_identifier"):
            child = decl.child_by_field_name("declarator")
            if not child and decl.type in {"reference_declarator", "parenthesized_declarator"}:
                children = [c for c in decl.named_children if c.type != "comment"]
                child = children[0] if len(children) == 1 else None
            decl = child
        default = next((c for c in param.children if c.type == "="), None)
        end = default.start_byte if default else param.end_byte
        tokens = tuple(_tokens(param, param.start_byte, decl.start_byte if decl else end))
        if decl:
            tokens += tuple(_tokens(param, decl.end_byte, end))
        types.append(tokens)
    return () if types == [(b"void",)] else tuple(types)


def _parse_definition(parser, text):
    # ObjC++'s autorelease block is a compound statement to the C++ grammar.
    root = parser.parse(re.sub(rb"@autoreleasepool\b", b" " * 16, text)).root_node
    children = [c for c in root.named_children if c.type != "comment"]
    if len(children) != 1:
        return None
    outer = fn = children[0]
    while fn.type == "template_declaration":
        fn = fn.named_children[-1]
    if fn.type != "function_definition":
        return None
    body = fn.child_by_field_name("body")
    if (not body or body.type != "compound_statement" or body.end_byte != fn.end_byte
            or body.children[-1].is_missing or any(c.has_error for c in fn.children if c != body)):
        return None
    decl = fn.child_by_field_name("declarator")
    while decl and decl.type in {"reference_declarator", "pointer_declarator"}:
        decl = decl.named_children[-1]
    if not decl or decl.type != "function_declarator":
        return None
    full_name = decl.child_by_field_name("declarator")
    params = decl.child_by_field_name("parameters")
    if not full_name or not params:
        return None
    owner, leaf = _path(full_name)
    if leaf.type not in {"identifier", "field_identifier", "destructor_name", "operator_name", "template_function"}:
        return None
    prefix = tuple(_tokens(outer, outer.start_byte, full_name.start_byte))
    omitted = {"storage_class_specifier", "virtual", "attribute_declaration", "attribute_specifier"}
    type_prefix = tuple(t for c in fn.children if c.type not in omitted
                        for t in _tokens(c, fn.start_byte, full_name.start_byte))
    suffix = tuple(_tokens(outer, leaf.end_byte, body.start_byte))
    # Only skip actual virtual specifiers, not e.g. a parameter named "final".
    ordinary_suffix = tuple(t for c in decl.children if c.type != "virtual_specifier"
                            for t in _tokens(c, leaf.end_byte, decl.end_byte))
    ordinary_suffix += tuple(_tokens(outer, decl.end_byte, body.start_byte))
    return _Header(
        outer, body, leaf, owner, b"".join(_tokens(leaf, leaf.start_byte, leaf.end_byte)),
        prefix, type_prefix, suffix, ordinary_suffix,
        tuple(_tokens(params, params.start_byte, params.end_byte)),
        _parameter_types(params),
        tuple(c.text for c in decl.children if c.type in {"type_qualifier", "ref_qualifier"}),
        full_name.start_byte, leaf.start_byte, bool(fn.child_by_field_name("type")),
    )


def _source_definitions(node, name, scope=(), in_class=False):
    """Visit definitions in declaration scopes, not calls, comments or nested bodies."""
    if node.type == "ERROR" and name in node.text:
        raise CppEditError("源码中存在无法解析的同名声明，无法安全确定目标")
    if node.type == "function_definition":
        body = node.child_by_field_name("body")
        if body and body.type == "compound_statement" and not body.children[-1].is_missing:
            outer = node
            while outer.parent and outer.parent.type == "template_declaration":
                outer = outer.parent
            yield outer, body, scope, in_class
        return
    if node.type in {"namespace_definition", "class_specifier", "struct_specifier", "union_specifier"}:
        scope_name = node.child_by_field_name("name")
        scope += tuple(scope_name.text.split(b"::")) if scope_name else (b"<anonymous>",)
        in_class = node.type != "namespace_definition"
    elif node.type not in {
        "translation_unit", "declaration_list", "field_declaration_list", "template_declaration",
        "field_declaration", "declaration", "type_definition", "linkage_specification",
        "preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif",
    }:
        return
    for child in node.named_children:
        yield from _source_definitions(child, name, scope, in_class)


def _owner_matches(requested, actual):
    if requested[:1] == (b"",):
        return requested[1:] == actual
    return not requested or actual[-len(requested):] == requested


def _instantiates(wanted, old):
    """A scalar type-parameter substitution for demangled stack targets; otherwise decline."""
    if wanted.leaf.type != "template_function" or old.outer.type != "template_declaration":
        return False
    if wanted.leaf.child_by_field_name("name").text != old.name:
        return False
    arguments = wanted.leaf.child_by_field_name("arguments").named_children
    parameters = old.outer.child_by_field_name("parameters").named_children
    if len(arguments) != len(parameters):
        return False
    substitutions = {}
    for p, arg in zip(parameters, arguments):
        if p.type != "type_parameter_declaration" or len(p.named_children) != 1:
            return False
        substitutions[p.named_children[0].text] = tuple(_tokens(arg, arg.start_byte, arg.end_byte))
    instantiated = tuple(tuple(t for tok in param for t in substitutions.get(tok, (tok,)))
                         for param in old.parameter_types)
    return wanted.parameter_types == instantiated


@dataclass(frozen=True)
class CppBodyEdit:
    start: int
    old: str
    declaration: str
    body: str


def resolve_cpp_body_edit(source: str, signature: str, replacement: str, *,
                          allow_c_shorthand: bool = False) -> CppBodyEdit:
    """Return one verified span. A lookup failure must never fall back to text replacement."""
    try:
        from tree_sitter_languages import get_parser
        parser = get_parser("cpp")
    except (ImportError, OSError, TypeError) as exc:
        raise CppEditError("未能加载 C++ 解析器，无法确认目标声明") from exc
    wanted = _parse_definition(parser, signature.encode() + b" {}")
    repl = replacement.encode()
    proposed = _parse_definition(parser, repl)
    if not wanted or not proposed:
        raise CppEditError("无法确认目标签名或 replacement 中的单个完整 C++ 函数定义")

    data = source.encode()
    # Standalone namespace-marker macros are not the return type of the next function.
    masked = re.sub(rb"(?m)^[ \t]*[A-Z][A-Z_0-9]*_(?:BEGIN|END)[ \t]*(?=\r?$)|@autoreleasepool\b",
                    lambda m: b" " * len(m[0]), data)
    matches = []
    specialization_exists = False
    name = proposed.name.split(b"<", 1)[0]
    for outer, body, scope, in_class in _source_definitions(parser.parse(masked).root_node, name):
        header = data[outer.start_byte:body.start_byte]
        if name not in header and not (outer.has_error and name in body.text):
            continue
        # Parsing the header alone also recognizes an erroneously qualified definition
        # inside a class, which the C++ field grammar otherwise treats as a bitfield.
        old = _parse_definition(parser, header + b"{}")
        if not old:
            # An unknown export macro can make an entire class look like a
            # malformed function enclosing our target, hiding a second match.
            raise CppEditError("源码中存在无法解析的同名定义，不能按其余匹配项写入")
        if old.name == wanted.name and old.name != proposed.name:
            specialization_exists = True
        if old.name != proposed.name:
            continue
        inline_qualified = in_class and bool(old.owner)
        if inline_qualified and not _owner_matches(old.owner, scope):
            continue
        actual = scope if inline_qualified else scope + old.owner
        shorthand = False
        if _instantiates(wanted, old):
            # A header defining a primary template may itself be included inside a
            # namespace. Accept such a stack selector only for an exact primary
            # declaration, never to infer a missing return type or repair an owner.
            if ((actual and not _owner_matches(wanted.owner, actual)) or proposed.owner != old.owner
                    or (proposed.prefix, proposed.suffix) != (old.prefix, old.suffix)):
                continue
        else:
            if wanted.name != old.name or not _owner_matches(wanted.owner, actual):
                continue
            shorthand = (allow_c_shorthand and not actual and not wanted.owner and not wanted.prefix
                         and wanted.suffix == (b"(", b")") and old.outer.type == "function_definition")
            if not shorthand and wanted.parameter_types != old.parameter_types:
                continue
        if (wanted.cvref != old.cvref
                or wanted.prefix and wanted.prefix not in (old.prefix, old.type_prefix)):
            continue
        target_tail = wanted.ordinary_suffix[len(wanted.params):]
        if target_tail != wanted.cvref and target_tail != old.ordinary_suffix[len(old.params):]:
            continue
        matches.append((outer, body, header, old, actual, inline_qualified, shorthand))
    if len(matches) != 1 or specialization_exists:
        raise CppEditError("未能唯一确认 C++ 目标函数的所属作用域、参数和限定符")
    outer, body, header, old, actual, inline_qualified, shorthand = matches[0]
    if not _owner_matches(proposed.owner, actual):
        raise CppEditError("C++ replacement 的所属作用域与原声明不一致")
    # No parameter renaming: the proposed body may use a different local name.
    # No coercion of cv/ref, trailing returns, noexcept expressions or ctor initializers.
    # In-class-only override/final may be absent from an out-of-class spelling.
    # Historical file-less C API: a bare f() selects a *unique* free function
    # by name; a fully typed definition can then consistently rename parameters.
    # Never used by a C++ file write, nor if any overload matches this shorthand.
    if shorthand and wanted.parameter_types != old.parameter_types:
        if (not proposed.typed or proposed.type_prefix != old.type_prefix
                or proposed.parameter_types != old.parameter_types
                or proposed.suffix[len(proposed.params):] != old.suffix[len(old.params):]):
            raise CppEditError("缩写选择器对应的函数类型与 replacement 不一致")
        header = repl[proposed.outer.start_byte:proposed.body.start_byte]
    else:
        if proposed.suffix not in (old.suffix, old.ordinary_suffix):
            raise CppEditError("C++ replacement 的参数、尾部限定符或初始化列表与原声明不一致")
        # Declaration-only specifiers can be omitted but never introduced/changed.
        if proposed.prefix and proposed.prefix not in (old.prefix, old.type_prefix):
            raise CppEditError("C++ replacement 的返回类型或声明前缀与原声明不一致")
    if not old.typed and not (actual and old.name.lstrip(b"~") == actual[-1].split(b"<")[0]):
        raise CppEditError("原声明缺少可确认的返回类型，无法安全恢复")
    if inline_qualified and not proposed.owner:
        header = header[:old.qualified_at] + header[old.leaf_at:]
    start = outer.start_byte
    line = data.rfind(b"\n", 0, start) + 1
    if not data[line:start].strip():
        header = data[line:start] + header
        start = line
    return CppBodyEdit(len(data[:start].decode()), data[start:body.end_byte].decode(),
                       header.decode(), repl[proposed.body.start_byte:proposed.body.end_byte].decode())
