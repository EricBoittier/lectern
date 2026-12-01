"""MathML to LaTeX, for pages that no longer carry the LaTeX source."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Node:
    tag: str  # without a namespace
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["Node"] = field(default_factory=list)
    text: str = ""

    def all_text(self) -> str:
        return self.text + "".join(child.all_text() for child in self.children)


def from_element(element: Any) -> Node:
    """A node from an lxml element."""
    tag = element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""
    children = [from_element(child) for child in element if isinstance(child.tag, str)]
    attrs = {name.rpartition("}")[2]: value for name, value in element.attrib.items()}
    return Node(tag, attrs, children, element.text or "")


_ESCAPES = {"{": r"\{", "}": r"\}", "%": r"\%", "#": r"\#", "&": r"\&", "_": r"\_", "$": r"\$", "\\": r"\backslash "}
_INVISIBLE = "\u2061\u2062\u2063\u2064\u200b\u200c\u200d\u2060\ufeff\ufe00\ufe01"
_BIG = {
    "∑": r"\sum", "∏": r"\prod", "∐": r"\coprod", "∫": r"\int", "∬": r"\iint", "∭": r"\iiint", "∮": r"\oint", "⋃": r"\bigcup",
    "⋂": r"\bigcap", "⨁": r"\bigoplus", "⨂": r"\bigotimes", "⋀": r"\bigwedge", "⋁": r"\bigvee",
}
_OPERATORS = {
    "−": "-", "→": r"\to ", "⟨": r"\langle ", "⟩": r"\rangle ", "‖": r"\|", "∥": r"\|", "′": "'", "″": "''", "‴": "'''",
    "⋯": r"\cdots ", "…": r"\ldots ", "⋮": r"\vdots ", "⋱": r"\ddots ", "⋅": r"\cdot ", "·": r"\cdot ", "×": r"\times ",
    "≤": r"\le ", "≥": r"\ge ", "≠": r"\ne ", "∈": r"\in ", "≈": r"\approx ", "≡": r"\equiv ", "∣": "|", "∗": "*",
    "⇒": r"\Rightarrow ", "⟹": r"\Rightarrow ", "⟺": r"\Leftrightarrow ", "⇔": r"\Leftrightarrow ", "↦": r"\mapsto ",
    "⟶": r"\longrightarrow ", "∞": r"\infty ", "∂": r"\partial ", "∇": r"\nabla ", "ℏ": r"\hbar ", "∓": r"\mp ", "±": r"\pm ",
    "†": r"\dagger ", "∘": r"\circ ", "⊗": r"\otimes ", "⊕": r"\oplus ", "∼": r"\sim ", "∝": r"\propto ", "≪": r"\ll ", "≫": r"\gg ",
}
_FUNCTIONS = {
    "arccos", "arcsin", "arctan", "arg", "cos", "cosh", "cot", "coth", "csc", "deg", "det", "dim", "exp", "gcd", "inf", "ker",
    "lim", "liminf", "limsup", "ln", "log", "max", "min", "Pr", "sec", "sin", "sinh", "sup", "tan", "tanh",
}
_OVER = {
    "^": "hat", "ˆ": "hat", "~": "tilde", "˜": "tilde", "∼": "tilde", "¯": "bar", "ˉ": "bar", "‾": "overline", "―": "overline",
    "_": "overline", "→": "vec", "⃗": "vec", "˙": "dot", "¨": "ddot", "ˇ": "check", "˘": "breve", "⏞": "overbrace", "\u0302": "hat",
    "\u0303": "tilde", "\u0304": "bar", "\u0307": "dot", "\u0308": "ddot",
}
_UNDER = {"⏟": "underbrace", "_": "underline", "̲": "underline", "―": "underline"}
_VARIANTS = {
    "bold": "mathbf", "bold-italic": "boldsymbol", "double-struck": "mathbb", "script": "mathcal", "bold-script": "mathcal",
    "fraktur": "mathfrak", "sans-serif": "mathsf", "monospace": "mathtt",
}
_FENCES = {"(", ")", "[", "]", "{", "}", "|", "‖", "∥", "⟨", "⟩", "⌊", "⌋", "⌈", "⌉", "∣", ""}
_FENCE_NAMES = {"⌊": r"\lfloor ", "⌋": r"\rfloor ", "⌈": r"\lceil ", "⌉": r"\rceil "}
# ziamath and others render letters of MathJax's private variants by command
_MAX_DEPTH = 80


def to_tex(node: Node) -> str:
    """The formula in LaTeX. Never raises for odd input; unknown tags pass through."""
    return re.sub(r"\s+", " ", _convert(node, 0)).strip()


def _children(node: Node, depth: int) -> str:
    return "".join(_convert(child, depth + 1) for child in node.children)


def _braced(node: Node, depth: int) -> str:
    return "{" + _convert(node, depth + 1).strip() + "}"


def _characters(value: str) -> str:
    out = []
    for char in value.strip():
        if char in _INVISIBLE:
            continue
        out.append(_OPERATORS.get(char) or _BIG.get(char, "") + (" " if char in _BIG else "") or _ESCAPES.get(char) or char)
    return "".join(out)


def _fence(node: Node) -> str:
    value = node.all_text().strip()
    return _FENCE_NAMES.get(value) or _ESCAPES.get(value) or _OPERATORS.get(value) or value or "."


def _is_fence(node: Node, kind: str) -> bool:
    return (
        node.tag == "mo" and node.all_text().strip() in _FENCES
        and (node.attrs.get("data-mjx-texclass") == kind or node.attrs.get("fence") == "true" or node.attrs.get("stretchy") == "true")
    )


def _row(node: Node, depth: int) -> str:
    children = node.children
    if len(children) >= 2 and _is_fence(children[0], "OPEN") and _is_fence(children[-1], "CLOSE"):
        inner = "".join(_convert(child, depth + 1) for child in children[1:-1])
        return rf"\left{_fence(children[0])}{inner}\right{_fence(children[-1])}"
    return _children(node, depth)


def _identifier(node: Node) -> str:
    value = "".join(char for char in node.all_text().strip() if char not in _INVISIBLE)
    variant = node.attrs.get("mathvariant", "")
    body = _characters(value)
    if variant in _VARIANTS:
        return rf"\{_VARIANTS[variant]}{{{body}}}"
    if len(value) > 1 and value.isalpha():
        if value in _FUNCTIONS:
            return rf"\{value} "
        return rf"\mathrm{{{body}}}" if value.isascii() else body
    if variant == "normal" and value.isascii() and value.isalpha():
        return rf"\mathrm{{{body}}}"
    return body


def _base(node: Node, depth: int) -> str:
    """A base for scripts: big operators and functions stay bare."""
    tex = _convert(node, depth + 1).strip()
    return tex if re.fullmatch(r"\\[A-Za-z]+|[^\W_]", tex) else "{" + tex + "}"


def _takes_limits(node: Node) -> bool:
    value = node.all_text().strip()
    return value in _BIG or value in _FUNCTIONS


def _convert(node: Node, depth: int) -> str:
    if depth > _MAX_DEPTH:
        return node.all_text()
    tag, children = node.tag, node.children
    if tag in ("annotation", "annotation-xml", "mphantom", "none", "mprescripts"):
        return ""
    if tag == "mi":
        return _identifier(node)
    if tag == "mn":
        variant = _VARIANTS.get(node.attrs.get("mathvariant", ""))
        body = _characters(node.all_text())
        return rf"\{variant}{{{body}}}" if variant else body
    if tag == "mo":
        value = node.all_text().strip()
        if len(value) > 1 and value.isalpha():
            return rf"\{value} " if value in _FUNCTIONS else rf"\operatorname{{{value}}}"
        return _characters(value)
    if tag in ("mtext", "ms"):
        value = node.all_text().replace("\u00a0", " ")
        if not value.strip():
            return r"\ " if value else ""
        return r"\text{" + "".join(_ESCAPES.get(char, char) for char in value if char not in _INVISIBLE) + "}"
    if tag == "mspace":
        width = re.match(r"([\d.]+)em", node.attrs.get("width", ""))
        return (r"\quad " if float(width.group(1)) >= 0.8 else r"\,") if width else ""
    if tag == "mfrac" and len(children) == 2:
        if node.attrs.get("linethickness", "").startswith("0"):
            return rf"\begin{{matrix}}{_convert(children[0], depth + 1)}\\{_convert(children[1], depth + 1)}\end{{matrix}}"
        return rf"\frac{_braced(children[0], depth)}{_braced(children[1], depth)}"
    if tag == "msqrt":
        return rf"\sqrt{{{_children(node, depth).strip()}}}"
    if tag == "mroot" and len(children) == 2:
        return rf"\sqrt[{_convert(children[1], depth + 1).strip()}]{_braced(children[0], depth)}"
    if tag in ("msub", "msup") and len(children) == 2:
        script = _convert(children[1], depth + 1).strip()
        if tag == "msup" and re.fullmatch(r"'+", script):
            return _base(children[0], depth) + script
        return f"{_base(children[0], depth)}{'_' if tag == 'msub' else '^'}{{{script}}}"
    if tag == "msubsup" and len(children) == 3:
        return f"{_base(children[0], depth)}_{_braced(children[1], depth)}^{_braced(children[2], depth)}"
    if tag in ("mover", "munder") and len(children) == 2:
        mark = children[1].all_text().strip()
        name = (_OVER if tag == "mover" else _UNDER).get(mark)
        if name:
            return rf"\{name}{_braced(children[0], depth)}"
        if _takes_limits(children[0]):
            return f"{_base(children[0], depth)}{'^' if tag == 'mover' else '_'}{_braced(children[1], depth)}"
        return rf"\{'overset' if tag == 'mover' else 'underset'}{_braced(children[1], depth)}{_braced(children[0], depth)}"
    if tag == "munderover" and len(children) == 3:
        return f"{_base(children[0], depth)}_{_braced(children[1], depth)}^{_braced(children[2], depth)}"
    if tag == "mmultiscripts" and children:
        scripts = [_convert(child, depth + 1).strip() for child in children[1:] if child.tag not in ("none", "mprescripts")]
        return _base(children[0], depth) + (f"_{{{scripts[0]}}}" if scripts else "") + (f"^{{{scripts[1]}}}" if len(scripts) > 1 else "")
    if tag == "mtable":
        rows = []
        for row in children:
            if row.tag in ("mtr", "mlabeledtr"):
                cells = row.children[1:] if row.tag == "mlabeledtr" else row.children
                rows.append(" & ".join(_children(cell, depth + 2).strip() for cell in cells))
        align = node.attrs.get("columnalign", "")
        # aligned equations come as pairs of right- and left-aligned columns
        name = "aligned" if align.startswith("right left") or node.attrs.get("displaystyle") == "true" else "matrix"
        return rf"\begin{{{name}}}" + r" \\ ".join(rows) + rf"\end{{{name}}}"
    if tag == "mfenced":
        opening, closing = node.attrs.get("open", "("), node.attrs.get("close", ")")
        separator = (node.attrs.get("separators", ",").strip() or ",")[0]
        inner = separator.join(_convert(child, depth + 1) for child in children)
        return rf"\left{_fence(Node('mo', text=opening))}{inner}\right{_fence(Node('mo', text=closing))}"
    if tag == "semantics" and children:
        return _convert(children[0], depth + 1)
    if tag in ("mrow", "mstyle", "math", "mpadded", "menclose", "merror", "mtd", "maction"):
        return _row(node, depth)
    return _characters(node.text) + _children(node, depth)
