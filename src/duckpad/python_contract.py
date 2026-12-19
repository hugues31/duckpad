"""Static Python port and parameter discovery. Never import or execute project code."""

import ast
import copy
import difflib
import math
import re
import tokenize
from functools import lru_cache
from typing import NoReturn, get_args

from .python_sdk import Color, Icon
from .util import Problem

TYPES = {
    "str": "text",
    "int": "number",
    "float": "number",
    "bool": "boolean",
    "dp.Column": "column",
    "dp.Connection": "connection",
    "dp.File": "file",
    "dp.Destination": "destination",
    "dp.SchemaName": "schema_name",
    "dp.TableName": "table_name",
    "dp.Date": "date",
    "date": "date",
}
METADATA = {
    "default",
    "label",
    "description",
    "ge",
    "gt",
    "le",
    "lt",
    "input",
    "connection",
    "schema",
    "choices",
}


def spelling(node):
    return ast.unparse(node) if node is not None else ""


def fail(node, message) -> NoReturn:
    raise located(getattr(node, "lineno", 1), message)


def located(line, message):
    """A contract problem at a line of the code, which the editor marks from its `line`."""
    return Problem(f"Python line {line}: {message}", 422, {"code": "python_contract", "line": line})


def constant(node):
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError):
        fail(node, "Use an explicit literal for parameter defaults and metadata")
    if isinstance(value, float) and not math.isfinite(value):
        fail(node, "Parameter values must be finite")
    return value


# How a node is named and looks in the palette and on the canvas, declared as class keywords:
# `class Split(dp.Node, label="Split orders", icon="split", color="purple")`.
PRESENTATION = ("label", "icon", "color")
APPEARANCE = ("icon", "color")
NAMES = {"icon": get_args(Icon), "color": get_args(Color)}
LINE = re.compile(r".*?(?:\r\n|\r|\n)|.+", re.DOTALL)


def default_label(name):
    """The label of a node without one, from its class name: `SplitOrders` -> "Split orders"."""
    words = []
    for part in name.split("_"):
        for index, char in enumerate(part):
            # A capital starts a word after a lowercase letter or a digit, and the last capital of
            # an acronym starts the next word: LoadCSV, HTTPRequest.
            if not index or (
                char.isupper() and (not part[index - 1].isupper() or part[index + 1 : index + 2].islower())
            ):
                words.append("")
            words[-1] += char
    if not words:
        return name
    first, *rest = words
    # The label reads as a sentence; acronyms keep their capitals.
    return " ".join(
        [first[0].upper() + first[1:], *(w if w.isupper() and len(w) > 1 else w.lower() for w in rest)]
    )


def presentation(cls):
    """The label, icon and color a node class declares, validated like their types in the SDK."""
    declared = {}
    for keyword in cls.keywords:
        key = keyword.arg
        if key not in PRESENTATION:
            fail(keyword, f"Unsupported node keyword: {key or '**'}; use label, icon or color")
        value = keyword.value
        # None is the default of each keyword in the SDK: the same as leaving it out.
        if isinstance(value, ast.Constant) and value.value is None:
            continue
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            fail(keyword, f"Write {key} as a literal string")
        text = value.value
        if key == "label":
            text = text.strip()
            if len(text.splitlines()) != 1:
                fail(keyword, "A node label is a nonempty line of text")
        elif text not in NAMES[key]:
            close = difflib.get_close_matches(text.lower(), NAMES[key], n=1)
            hint = f"; did you mean {close[0]!r}?" if close else f"; see the {key} names in docs/ICONS.md"
            fail(keyword, f"Unknown {key} {text!r}{hint}")
        declared[key] = text
    return declared


def node_class(tree):
    """The single direct dp.Node subclass of a module, or None."""
    nodes = [
        n for n in tree.body if isinstance(n, ast.ClassDef) and any(spelling(b) == "dp.Node" for b in n.bases)
    ]
    return nodes[0] if len(nodes) == 1 else None


def executable_python(source):
    """Node code without what only presents it: its class keywords and docstring.

    Renaming, restyling or describing a node then never invalidates its results. The SDK drops
    both at run time, so run() cannot read them either.
    """
    source = source or ""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return source
    cls = node_class(tree)
    if cls is None or len(cls.bases) != 1:
        return source
    # Lines as Python counts them: a form feed or U+2028 inside a string ends none.
    lines = LINE.findall(source)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))

    def offset(line, column):
        # ast counts columns in UTF-8 bytes.
        return starts[line - 1] + len(lines[line - 1].encode()[:column].decode())

    cuts = []
    body = cls.body[0]
    if (
        isinstance(body, ast.Expr)
        and isinstance(body.value, ast.Constant)
        and isinstance(body.value.value, str)
        and not reads_docstring(tree)
    ):
        start, end = offset(body.lineno, body.col_offset), offset(body.end_lineno, body.end_col_offset)
        # A docstring on lines of its own leaves no blank line behind.
        if (
            not source[starts[body.lineno - 1] : start].strip()
            and not source[end : starts[body.end_lineno]].strip()
        ):
            start, end = starts[body.lineno - 1], starts[body.end_lineno]
        cuts.append((start, end, ""))
    # The parentheses of the header become `(dp.Node)`, whatever they hold and however laid out.
    first = offset(cls.lineno, cls.col_offset)
    rest = iter([source[first : starts[cls.lineno]], *lines[cls.lineno :]])

    def located(position):
        # tokenize counts columns in characters, from where it started reading.
        line, column = position
        return (first if line == 1 else starts[cls.lineno + line - 2]) + column

    depth, opened = 0, None
    try:
        for token in tokenize.generate_tokens(lambda: next(rest, "")):
            if token.type != tokenize.OP or token.string not in "()[]{}":
                continue
            # Type parameters, as in `class Split[T](dp.Node)`, come before the parentheses.
            if not depth and token.string == "(":
                opened = located(token.start)
            depth += 1 if token.string in "([{" else -1
            if not depth and opened is not None:
                cuts.append((opened, located(token.end), f"({spelling(cls.bases[0])})"))
                break
    except (tokenize.TokenError, SyntaxError):
        # Code ast reads is tokenized the same way; this only keeps a fingerprint from failing.
        return source
    for start, end, text in sorted(cuts, reverse=True):
        source = source[:start] + text + source[end:]
    return source


def reads_docstring(tree):
    """Whether the code names `__doc__`, as a class body can to keep its docstring for run()."""
    return any(
        (isinstance(node, ast.Name) and node.id == "__doc__")
        or (isinstance(node, ast.Attribute) and node.attr == "__doc__")
        or (isinstance(node, ast.Constant) and node.value == "__doc__")
        for node in ast.walk(tree)
    )


def parse_python(source):
    """The static contract of a node's code; snapshots parse the same unchanged code often."""
    return copy.deepcopy(parsed_contract(source))


@lru_cache(maxsize=256)
def parsed_contract(source):
    try:
        return read_contract(source)
    except (RecursionError, MemoryError):
        # Python's parser and the standard library recurse into nested expressions.
        raise Problem(
            "Python code nests expressions too deeply to read its contract", 422, {"code": "python_contract"}
        ) from None


def read_contract(source):
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise located(error.lineno or 1, error.msg) from None
    cls = node_class(tree)
    if cls is None:
        raise Problem(
            "Declare exactly one direct dp.Node subclass and import duckpad as dp",
            422,
            {"code": "python_contract"},
        )
    if len(cls.bases) != 1 or cls.decorator_list:
        fail(cls, "Node inheritance and decorators must not change the static contract")
    presented = presentation(cls)
    methods = {n.name: n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if "__init__" in methods or "__new__" in methods:
        fail(cls, "Use the supplied Node constructor; custom constructors are unsupported")
    run = methods.get("run")
    if not isinstance(run, ast.FunctionDef) or run.decorator_list:
        fail(cls, "Declare an ordinary run(self, ...) method")
    args = run.args
    if args.posonlyargs or args.vararg or args.kwarg or args.defaults or any(args.kw_defaults):
        fail(run, "Inputs need explicit named arguments without defaults, *args or **kwargs")
    if not args.args or args.args[0].arg != "self":
        fail(run, "The first argument of run must be self")
    inputs = []
    for argument in [*args.args[1:], *args.kwonlyargs]:
        if spelling(argument.annotation) != "dp.Relation":
            fail(argument, "Each run input must be annotated dp.Relation")
        inputs.append(argument.arg)
    output = spelling(run.returns)
    outputs = []
    if output == "dp.Relation":
        outputs = ["result"]
    elif output != "None":
        declarations = [n for n in cls.body if isinstance(n, ast.ClassDef) and n.name == output]
        if len(declarations) != 1 or [spelling(b) for b in declarations[0].bases] != ["dp.Outputs"]:
            fail(run, "Return dp.Relation, None, or a nested class inheriting dp.Outputs")
        declaration = declarations[0]
        if declaration.decorator_list or declaration.keywords:
            fail(declaration, "Output declarations must be static")
        for field in declaration.body:
            if (
                isinstance(field, ast.Expr)
                and isinstance(field.value, ast.Constant)
                and isinstance(field.value.value, str)
            ):
                continue
            if (
                not isinstance(field, ast.AnnAssign)
                or not isinstance(field.target, ast.Name)
                or field.value is not None
                or spelling(field.annotation) != "dp.Relation"
            ):
                fail(field, "Output fields must be name: dp.Relation without defaults")
            outputs.append(field.target.id)
    if len(outputs) != len(set(outputs)):
        fail(cls, "Output names must be unique")
    parameters = []
    for field in cls.body:
        docstring = (
            isinstance(field, ast.Expr)
            and isinstance(field.value, ast.Constant)
            and isinstance(field.value.value, str)
        )
        if not docstring and not isinstance(
            field, (ast.AnnAssign, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Pass)
        ):
            fail(
                field, "Use annotated parameters or ClassVar constants; dynamic declarations are unsupported"
            )
        if not isinstance(field, ast.AnnAssign):
            continue
        if not isinstance(field.target, ast.Name):
            fail(field, "Parameter declarations need a simple attribute name")
        annotation = spelling(field.annotation)
        if annotation.startswith(("ClassVar[", "typing.ClassVar[")):
            continue
        name = field.target.id
        if name.startswith("_") or name in {
            "run",
            "db",
            "write",
            "partition",
            "message",
            "check",
            "artifact",
            "connection",
            "Outputs",
        }:
            fail(field, f"Reserved parameter name: {name}")
        metadata = {}
        if isinstance(field.value, ast.Call):
            if spelling(field.value.func) != "dp.param" or field.value.args:
                fail(field, "Use dp.param with explicit keyword arguments")
            for kw in field.value.keywords:
                if kw.arg not in METADATA or kw.arg in metadata:
                    fail(field, f"Unsupported or repeated parameter metadata: {kw.arg}")
                value = constant(kw.value)
                # None is the SDK default of every keyword but default: the same as leaving it out.
                if value is not None or kw.arg == "default":
                    metadata[kw.arg] = value
        elif field.value is not None:
            metadata["default"] = constant(field.value)
        if any(not isinstance(metadata[key], str) for key in ("label", "description") if key in metadata):
            fail(field, "Parameter labels and descriptions must be literal strings")
        kind = TYPES.get(annotation)
        if isinstance(field.annotation, ast.Subscript) and spelling(field.annotation.value) in (
            "Literal",
            "typing.Literal",
        ):
            literal = field.annotation.slice
            choices = (
                [constant(n) for n in literal.elts] if isinstance(literal, ast.Tuple) else [constant(literal)]
            )
            metadata["choices"] = choices
            kind = "choice"
        if not kind:
            fail(field, f"Unsupported parameter annotation: {annotation}")
        if "choices" in metadata:
            choices = metadata["choices"]
            if (
                not isinstance(choices, list)
                or not choices
                or any(
                    not isinstance(x, str) or not x or x != x.strip() or any(c in x for c in "|()")
                    for x in choices
                )
                or len(set(choices)) != len(choices)
            ):
                fail(
                    field,
                    "Choices must be a nonempty list of distinct, nonempty literal strings "
                    "without |, parentheses, or spaces around them",
                )
            kind = "choice(" + "|".join(choices) + ")"
        binding = metadata.get("input") or metadata.get("connection") or metadata.get("schema")
        if kind == "column" and binding not in inputs:
            fail(field, "A column parameter requires input= naming a declared input")
        if binding:
            if not isinstance(binding, str) or not binding.isidentifier():
                fail(field, "Parameter bindings must be identifiers")
            kind += "(" + binding + ")"
        for bound in ("ge", "gt", "le", "lt"):
            if bound in metadata and (
                annotation not in ("int", "float") or type(metadata[bound]) not in (int, float)
            ):
                fail(field, "Numeric constraints require a numeric parameter and literal number")
        parameters.append({"name": name, "type": kind, "python_type": annotation, **metadata})
    if len({p["name"] for p in parameters}) != len(parameters):
        fail(cls, "Parameter names must be unique")
    return contract(cls.name, presented, ast.get_docstring(cls) or "", inputs, outputs, parameters)


def contract(name, presented, description, inputs, outputs, parameters):
    """The contract of the node class `name`, from what its code declares."""
    return {
        "label": presented.get("label", default_label(name)),
        **{key: presented[key] for key in APPEARANCE if key in presented},
        "description": description,
        "class": name,
        "language": "python",
        "inputs": inputs,
        "outputs": outputs,
        "parameters": parameters,
        # Every Python node may write in write() and downloads its managed artifacts as one ZIP.
        "blocks": [],
        "writes_external": True,
        "download": {"parameter": "", "format": "zip"},
    }


def header_contract(source):
    """The contract of code that does not parse, read from its node class header alone.

    The editor saves as you type: a half-written line further down keeps the node's label, icon
    and color. The ports and parameters are not known; flow.json keeps the last valid ones.
    """
    lines = LINE.findall(source or "")
    for index, line in enumerate(lines):
        if not re.match(r"class\s", line):
            continue
        try:
            header = class_header(lines[index:])
            cls = node_class(ast.parse(header + " ...")) if header else None
        except (tokenize.TokenError, SyntaxError, ValueError, RecursionError, MemoryError):
            continue
        if cls is not None:
            try:
                presented = presentation(cls)
            except Problem:
                presented = {}
            return contract(cls.name, presented, "", [], [], [])
    return contract("", {"label": "Python"}, "", [], [], [])


def class_header(lines):
    """The class header the lines start with, up to its colon, however it is laid out."""
    rest = iter(lines)
    depth = 0
    for token in tokenize.generate_tokens(lambda: next(rest, "")):
        if token.type != tokenize.OP:
            continue
        if token.string in ("(", "[", "{"):
            depth += 1
        elif token.string in (")", "]", "}"):
            depth -= 1
        elif token.string == ":" and not depth:
            row, column = token.end
            return "".join(lines[: row - 1]) + lines[row - 1][:column]
    return None
