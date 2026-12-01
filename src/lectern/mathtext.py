"""LaTeX formulas: as Unicode text everywhere, as images where possible.

In saved texts an inline formula is written ``\\( ... \\)`` and a displayed one
``\\[ ... \\]`` in a paragraph of its own.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

MAX_LENGTH = 3000
SPAN = re.compile(r"\\\((.+?)\\\)", re.S)
DISPLAY = re.compile(r"\\\[(.+?)\\\]|\$\$(.+?)\$\$", re.S)

_SUPER = dict(zip("0123456789+-=()abcdefghijklmnoprstuvwxyzABDEGHIJKLMNOPRTUVWαβγδεθφχ′∗",
                  "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂᵅᵝᵞᵟᵋᶿᵠᵡ′*"))
_SUB = dict(zip("0123456789+-=()aehijklmnoprstuvxβγρφχ", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓᵦᵧᵨᵩᵪ"))
_SUPER["−"], _SUB["−"] = "⁻", "₋"
_ACCENTS = {
    "hat": "\u0302", "widehat": "\u0302", "check": "\u030c", "tilde": "\u0303", "widetilde": "\u0303", "acute": "\u0301",
    "grave": "\u0300", "dot": "\u0307", "ddot": "\u0308", "breve": "\u0306", "bar": "\u0304", "vec": "\u20d7",
    "mathring": "\u030a", "overline": "\u0305", "underline": "\u0332", "slashed": "\u0338", "not": "\u0338", "cancel": "\u0338",
}
_ALPHABETS = {
    "mathbb": "DOUBLE-STRUCK", "mathbf": "BOLD", "boldsymbol": "BOLD", "bm": "BOLD", "bf": "BOLD", "mathcal": "SCRIPT",
    "mathscr": "SCRIPT", "mathfrak": "FRAKTUR", "mathsf": "SANS-SERIF", "mathtt": "MONOSPACE",
}
_PLAIN = {
    "text", "textrm", "textnormal", "textit", "textbf", "textsf", "texttt", "mathrm", "mathit", "mathnormal", "operatorname",
    "mbox", "hbox", "rm", "it", "emph", "mathop", "mathbin", "mathrel", "mathord", "mathopen", "mathclose", "mathpunct", "boxed",
    "phantom", "smash", "ensuremath", "pmb", "overbrace", "underbrace", "overrightarrow", "substack",
}
_FUNCTIONS = {
    "arccos", "arcsin", "arctan", "arg", "cos", "cosh", "cot", "coth", "csc", "deg", "det", "dim", "exp", "gcd", "hom", "inf",
    "ker", "lg", "lim", "liminf", "limsup", "ln", "log", "max", "min", "Pr", "sec", "sin", "sinh", "sup", "tan", "tanh",
}
_IGNORED = {
    "displaystyle", "textstyle", "scriptstyle", "scriptscriptstyle", "limits", "nolimits", "left", "right", "middle", "big", "Big",
    "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr", "Biggl", "Biggr", "bigm", "Bigm", "nonumber", "notag",
    "relax", "cr", "hline", "strut", "mathstrut", "hfill", "centering", "thinspace", "unboldmath", "boldmath", "normalsize", "small",
}
_SPACES = {",": " ", "/": "", ":": " ", ";": " ", "!": "", " ": " ", ">": " ", "quad": "  ", "qquad": "    ", "enspace": " ", "\n": " "}
_SYMBOLS = {
    "to": "→", "gets": "←", "le": "≤", "leq": "≤", "leqslant": "≤", "ge": "≥", "geq": "≥", "geqslant": "≥", "ne": "≠", "neq": "≠",
    "cdot": "·", "cdots": "⋯", "ldots": "…", "dots": "…", "dotsc": "…", "dotsb": "⋯", "vdots": "⋮", "ddots": "⋱", "times": "×",
    "pm": "±", "mp": "∓", "infty": "∞", "partial": "∂", "nabla": "∇", "hbar": "ħ", "hslash": "ħ", "ell": "ℓ", "Re": "ℜ", "Im": "ℑ",
    "sum": "∑", "prod": "∏", "coprod": "∐", "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮", "in": "∈", "notin": "∉", "ni": "∋",
    "subset": "⊂", "subseteq": "⊆", "supset": "⊃", "supseteq": "⊇", "cup": "∪", "cap": "∩", "setminus": "∖", "emptyset": "∅",
    "varnothing": "∅", "forall": "∀", "exists": "∃", "neg": "¬", "lnot": "¬", "land": "∧", "wedge": "∧", "lor": "∨", "vee": "∨",
    "approx": "≈", "sim": "∼", "simeq": "≃", "cong": "≅", "equiv": "≡", "propto": "∝", "ll": "≪", "gg": "≫", "mid": "|", "parallel": "∥",
    "perp": "⊥", "bot": "⊥", "top": "⊤", "langle": "⟨", "rangle": "⟩", "lvert": "|", "rvert": "|", "vert": "|", "lVert": "‖",
    "rVert": "‖", "Vert": "‖", "|": "‖", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉", "dagger": "†", "dag": "†", "star": "⋆",
    "ast": "∗", "circ": "∘", "bullet": "•", "oplus": "⊕", "otimes": "⊗", "odot": "⊙", "rightarrow": "→", "leftarrow": "←",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "leftrightarrow": "↔", "Leftrightarrow": "⇔", "iff": "⇔", "implies": "⇒", "mapsto": "↦",
    "longrightarrow": "⟶", "longleftarrow": "⟵", "longmapsto": "⟼", "uparrow": "↑", "downarrow": "↓", "hookrightarrow": "↪",
    "prime": "′", "degree": "°", "angle": "∠", "triangle": "△", "square": "□", "Box": "□", "blacksquare": "■", "aleph": "ℵ",
    "epsilon": "ϵ", "varepsilon": "ε", "phi": "ϕ", "varphi": "φ", "vartheta": "ϑ", "varrho": "ϱ", "varsigma": "ς", "varpi": "ϖ",
    "omicron": "ο", "{": "{", "}": "}", "%": "%", "$": "$", "&": "&", "#": "#", "_": "_", "lbrace": "{", "rbrace": "}", "lbrack": "[",
    "rbrack": "]", "backslash": "\\", "colon": ":", "coloneqq": "≔", "triangleq": "≜", "imath": "ı", "jmath": "ȷ", "surd": "√",
    "div": "÷", "models": "⊨", "vdash": "⊢", "therefore": "∴", "because": "∵", "lesssim": "≲", "gtrsim": "≳", "S": "§", "copyright": "©",
    "AA": "Å", "wp": "℘", "complement": "∁", "bigcup": "⋃", "bigcap": "⋂", "bigoplus": "⨁", "bigotimes": "⨂", "bigwedge": "⋀",
    "bigvee": "⋁", "preceq": "⪯", "succeq": "⪰", "prec": "≺", "succ": "≻", "upharpoonright": "↾", "ltimes": "⋉", "rtimes": "⋊",
}
_SYMBOLS |= {
    name: unicodedata.lookup(f"GREEK SMALL LETTER {name.upper()}")
    for name in "alpha beta gamma delta zeta eta theta iota kappa mu nu xi pi rho sigma tau upsilon chi psi omega".split()
} | {"lambda": "λ", "Lambda": "Λ"} | {
    name.capitalize(): unicodedata.lookup(f"GREEK CAPITAL LETTER {name.upper()}")
    for name in "gamma delta theta xi pi sigma upsilon phi psi omega".split()
}

_TOKEN = re.compile(r"\\([A-Za-z]+\*?|.)\s*|([{}_^&~])|(\s+)|(.)", re.S)


class _Reader:
    """A forgiving recursive-descent reader of LaTeX mathematics."""

    def __init__(self, tex: str) -> None:
        self.tokens = [m for m in _TOKEN.finditer(tex)]
        self.at = 0
        self.depth = 0

    def peek(self) -> str | None:
        return self.tokens[self.at].group(0).strip() or " " if self.at < len(self.tokens) else None

    def skip_spaces(self) -> None:
        while self.at < len(self.tokens) and self.tokens[self.at].group(3):
            self.at += 1

    def sequence(self, closing: str | None = None) -> str:
        """Everything up to the closing token, which is consumed."""
        out: list[str] = []
        self.depth += 1
        if self.depth > 60:
            raise RecursionError("formula nested too deeply")
        while self.at < len(self.tokens):
            token = self.peek()
            if closing is not None and token == closing:
                self.at += 1
                break
            if token == "}" and closing is None:
                self.at += 1  # unbalanced
                continue
            out.append(self.item(out))
        self.depth -= 1
        return "".join(out)

    def argument(self) -> str:
        self.skip_spaces()
        if self.at >= len(self.tokens):
            return ""
        if self.peek() == "{":
            self.at += 1
            return self.sequence("}")
        return self.item([])

    def raw_argument(self) -> str:
        """An argument's source, for names and the like."""
        self.skip_spaces()
        if self.peek() != "{":
            return self.item([]) if self.at < len(self.tokens) else ""
        self.at += 1
        start, level = self.at, 1
        while self.at < len(self.tokens):
            token = self.peek()
            level += (token == "{") - (token == "}")
            self.at += 1
            if level == 0:
                break
        return "".join(t.group(0) for t in self.tokens[start : self.at - 1]).strip()

    def optional(self) -> str | None:
        self.skip_spaces()
        if self.peek() != "[":
            return None
        self.at += 1
        return self.sequence("]")

    def item(self, before: list[str]) -> str:
        match = self.tokens[self.at]
        self.at += 1
        command, special, space, char = match.groups()
        if space:
            return " "
        if char:
            return {"-": "−", "'": "′"}.get(char, char)
        if special:
            if special == "{":
                return self.sequence("}")
            if special in "_^":
                return self.script(special, self.argument())
            return {"~": " ", "&": " ", "}": ""}[special]
        return self.command(command, before)

    def script(self, kind: str, content: str) -> str:
        content = content.strip()
        table = _SUPER if kind == "^" else _SUB
        squeezed = content.replace(" ", "")
        if squeezed and all(char in table for char in squeezed):
            return "".join(table[char] for char in squeezed)
        if kind == "^" and squeezed in ("∘", "†", "⊤", "⋆", "*", "‡"):
            return {"∘": "°", "⊤": "ᵀ", "*": "*"}.get(squeezed, squeezed)
        return kind + (content if len(content) == 1 else f"({content})")

    def command(self, name: str, before: list[str]) -> str:
        name = name.rstrip("*") if len(name) > 1 else name
        if name in _SYMBOLS:
            return _SYMBOLS[name]
        if name in _SPACES:
            return _SPACES[name]
        if name == "\\":
            self.optional()
            return "\n"
        if name in _IGNORED:
            if name in ("left", "right", "middle"):
                self.skip_spaces()
                if self.peek() == ".":
                    self.at += 1
            return ""
        if name in _FUNCTIONS:
            self.skip_spaces()
            return name + ("" if self.peek() in ("_", "^", "(", "{", None) else " ")
        if name in ("frac", "dfrac", "tfrac", "cfrac", "nicefrac"):
            # spaces, so that neighbouring factors stay apart
            return f" {_group(self.argument())}/{_group(self.argument())} "
        if name in ("binom", "dbinom", "tbinom"):
            return f"C({self.argument()}, {self.argument()})"
        if name == "sqrt":
            index, content = self.optional(), self.argument()
            root = {None: "√", "3": "∛", "4": "∜"}.get(index) or self.script("^", index or "") + "√"
            return root + _group(content, root=True)
        if name in _ACCENTS:
            content = self.argument()
            return "".join(char + _ACCENTS[name] for char in content) if len(content) <= 3 else content
        if name in _ALPHABETS:
            return "".join(_letter(char, _ALPHABETS[name]) for char in self.argument())
        if name in ("text", "textrm", "textit", "textbf", "mbox", "hbox", "operatorname"):
            content = self.raw_argument()
            content = re.sub(r"\\[,;: ]|~", " ", content.replace("\\(", "").replace("\\)", "").replace("$", ""))
            content = re.sub(r"\\[A-Za-z]+\s*|[{}]", "", content)
            return content + (" " if name == "operatorname" and self.peek() not in ("_", "^", "(", "{", "\\left", None) else "")
        if name in _PLAIN:
            return self.argument()
        if name in ("overset", "stackrel", "underset"):
            mark, base = self.argument(), self.argument()
            return base + self.script("_" if name == "underset" else "^", mark)
        if name == "pmod":
            return f" (mod {self.argument()})"
        if name == "bmod":
            return " mod "
        if name in ("color", "textcolor", "hspace", "vspace", "hskip", "kern", "label", "ref", "eqref", "cite", "vphantom", "hphantom"):
            self.raw_argument()
            return self.argument() if name == "textcolor" else ""
        if name == "tag":
            return f"    ({self.argument()})"
        if name == "begin":
            return self.environment(self.raw_argument().rstrip("*"))
        if name == "end":
            self.raw_argument()
            return ""
        return _known_symbol(name)

    def environment(self, name: str) -> str:
        if name in ("array", "tabular", "alignedat", "alignat"):
            self.optional()
            self.raw_argument()
        self.depth += 1
        if self.depth > 60:
            raise RecursionError("formula nested too deeply")
        rows: list[list[str]] = [[""]]
        while self.at < len(self.tokens):
            token = self.peek()
            if token == "\\end":
                self.at += 1
                self.raw_argument()
                break
            if token == "&":
                self.at += 1
                rows[-1].append("")
            elif token == "\\\\":
                self.at += 1
                self.optional()
                rows.append([""])
            else:
                rows[-1][-1] += self.item([])
        self.depth -= 1
        cells = [[" ".join(cell.split()) for cell in row] for row in rows]
        cells = [row for row in cells if any(row)]
        if name in ("aligned", "align", "split", "gathered", "gather", "eqnarray", "multline", "alignedat", "alignat", "equation"):
            return "\n".join(" ".join(filter(None, row)) for row in cells)
        left, right = {
            "pmatrix": "()", "bmatrix": "[]", "Bmatrix": "{}", "vmatrix": "||", "Vmatrix": "‖‖", "cases": ("{", ""), "rcases": ("", "}"),
        }.get(name, ("", ""))
        comma = name in ("cases", "rcases")
        return left + "; ".join((", " if comma else " ").join(row) for row in cells) + right


def _letter(char: str, style: str) -> str:
    special = {("ℎ", "x"): ""}
    if not char.isalnum() or not char.isascii():
        return special.get((char, style), char)
    if char.isdigit():
        kind = f"DIGIT {['ZERO', 'ONE', 'TWO', 'THREE', 'FOUR', 'FIVE', 'SIX', 'SEVEN', 'EIGHT', 'NINE'][int(char)]}"
    else:
        kind = f"{'CAPITAL' if char.isupper() else 'SMALL'} {char.upper()}"
    for name in (f"MATHEMATICAL {style} {kind}", f"{style} {kind}", {"FRAKTUR": f"BLACK-LETTER {kind}"}.get(style, "")):
        try:
            return unicodedata.lookup(name)
        except KeyError:
            continue
    return char


def _group(content: str, root: bool = False) -> str:
    """Parentheses where a fraction or root needs them."""
    content = content.strip()
    simple = r"[\w′″⁰-₟ᵃ-ᵿ∞∂∇\u0300-\u036f]+"
    if re.fullmatch(simple, content) and not (root and len(content) > 1 and not content.isdigit()) or len(content) <= 1:
        return content
    if content.startswith("(") and content.endswith(")") and _balanced(content[1:-1]):
        return content
    return f"({content})"


def _balanced(content: str) -> bool:
    level = 0
    for char in content:
        level += (char == "(") - (char == ")")
        if level < 0:
            return False
    return level == 0


@lru_cache(maxsize=2000)
def _known_symbol(name: str) -> str:
    """Less common symbols, from pylatexenc's tables."""
    from pylatexenc.latex2text import LatexNodes2Text

    try:
        found = LatexNodes2Text().latex_to_text(f"\\{name}").strip()
    except Exception:  # its errors have no common base
        return name
    return found if len(found) <= 2 and found else name


@lru_cache(maxsize=20000)
def to_unicode(tex: str) -> str:
    """The formula as readable text; the source if it cannot be understood."""
    source = " ".join(tex.split())
    if len(source) > MAX_LENGTH:
        return source
    try:
        out = _Reader(tex.strip()).sequence()
    except (RecursionError, IndexError, ValueError):
        return source
    lines = [re.sub(r" {2,}", lambda m: "  " if len(m.group(0)) > 3 else " ", line).strip() for line in out.split("\n")]
    out = "\n".join(line for line in lines if line)
    out = re.sub(r" ?([=<>≤≥≈≡≠∈→⇒∼≃∝±×⊂⊆]) ?", r" \1 ", out)
    out = re.sub(r"(?<=[\w)\]}′\u0300-\u036f⁰-₟ᵃ-ᵿ]) ?([+−]) ?(?=[\w(\[{√∑∫∂|‖⟨])", r" \1 ", out)
    out = re.sub(r"(?<=[(\[{⟨√∛]) | (?=[)\]}⟩,.;])|(?<=[−+]) (?=\d+/\d)", "", out)
    out = "\n".join(re.sub(r" {2,3}", " ", line).strip() for line in out.split("\n"))
    return unicodedata.normalize("NFC", out) or source


# -- paragraphs --------------------------------------------------------------


def has_math(content: str) -> bool:
    return "\\(" in content or "\\[" in content or "$$" in content


def inline(content: str) -> str:
    """Replace inline formulas by text."""
    return SPAN.sub(lambda match: to_unicode(match.group(1)).replace("\n", " "), content)


def split(paras: list[str]) -> tuple[list[str], dict[int, str]]:
    """Readable paragraphs, and the LaTeX of those that are displayed formulas."""
    out: list[str] = []
    formulas: dict[int, str] = {}

    def add_formula(tex: str) -> None:
        tex = " ".join(tex.split())
        formulas[len(out)] = tex
        out.append("\n".join("  " + line for line in to_unicode(tex).split("\n")))

    for para in paras:
        if not has_math(para):
            out.append(para)
            continue
        alone = re.fullmatch(r"\s*\\\(((?:(?!\\\)).)+)\\\)\s*([.,;:]?)\s*", para, re.S)
        if alone:  # wikis write many displayed formulas this way
            add_formula(alone.group(1) + (f"\\,{alone.group(2)}" if alone.group(2) else ""))
            continue
        position = 0
        indented = para.startswith(" ")
        for match in DISPLAY.finditer(para):
            before = inline(para[position : match.start()])
            if before.strip():
                out.append(before.rstrip() if indented else before.strip())
            add_formula(match.group(1) or match.group(2))
            position = match.end()
        rest = inline(para[position:])
        if rest.strip():
            out.append(rest if indented and position == 0 else rest.strip())
    return out, formulas


# -- images ------------------------------------------------------------------


def svg(tex: str, size: float, colour: str) -> str:
    """The formula drawn. Raises ``ValueError`` if it cannot be."""
    if len(tex) > MAX_LENGTH:
        raise ValueError("formula too long")
    import ziamath

    tex = re.sub(r"\\(?:label|nonumber|notag)\b(?:\{[^}]*\})?", "", tex)
    tex = re.sub(r"\\begin\{(align|gather|equation|multline|eqnarray)\*?\}", r"\\begin{aligned}", tex)
    tex = re.sub(r"\\end\{(align|gather|equation|multline|eqnarray)\*?\}", r"\\end{aligned}", tex)
    tex = re.sub(r"\\tag\*?\{([^}]*)\}", r"\\qquad(\1)", tex)
    tex = re.sub(r"\\(bm|pmb)\b", r"\\boldsymbol", tex)
    try:
        return ziamath.Latex(tex, size=size, color=colour).svg()
    except (Exception, RecursionError) as exc:  # any input may break the renderer
        raise ValueError("formula cannot be drawn") from exc


def png(tex: str, size: float, colour: str) -> bytes:
    import resvg_py

    try:
        return bytes(resvg_py.svg_to_bytes(svg_string=svg(tex, size, colour)))
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("formula cannot be drawn") from exc
