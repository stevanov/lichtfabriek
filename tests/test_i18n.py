"""The Dutch catalog is complete: every string the UI can show has an entry,
and there are no entries nothing uses (V: console i18n, SPEC §I)."""

import ast
import re
from pathlib import Path

from console import i18n
from shared import animation

REPO = Path(__file__).resolve().parent.parent
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def template_keys() -> set[str]:
    keys = set()
    for path in (REPO / "console" / "templates").glob("*.html"):
        source = path.read_text(encoding="utf-8")
        for match in re.finditer(r"""\bt\(\s*(['"])((?:\\.|(?!\1).)*)\1""", source, re.S):
            keys.add(match.group(2).replace("\\'", "'").replace('\\"', '"'))
    return keys


def _literals(node):
    """The string literals an expression can evaluate to: a constant, or
    either arm of `a if condition else b`."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.IfExp):
        yield from _literals(node.body)
        yield from _literals(node.orelse)


def app_keys() -> set[str]:
    """String literals passed to t(...) / i18n.t(...) / _flash(...)."""
    keys = set()
    tree = ast.parse((REPO / "console" / "app.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in ("t", "_flash"):
            if isinstance(node.args[0], ast.Name) and node.args[0].id == "key":
                continue  # _flash() itself, passing its argument on
            found = list(_literals(node.args[0]))
            assert found, f"line {node.lineno}: translate string literals only"
            keys.update(found)
    return keys


def used_keys() -> set[str]:
    return (template_keys() | app_keys() | set(i18n.JS_KEYS)
            | set(i18n.PRIMITIVE_DOCS.values()))


def test_the_scanners_find_the_strings():
    assert "Log in" in template_keys() and "Use as template" in template_keys()
    assert "Invalid credentials." in app_keys()
    assert "Sign forced off for another {n} min." in app_keys(), "both arms of a condition"
    assert len(used_keys()) > 150


def test_every_string_has_a_dutch_entry():
    missing = sorted(used_keys() - set(i18n.NL))
    assert not missing, f"no Dutch for: {missing}"


def test_no_stale_entries():
    stale = sorted(set(i18n.NL) - used_keys())
    assert not stale, f"catalog entries nothing uses: {stale}"


def test_translations_keep_their_placeholders():
    for english, dutch in i18n.NL.items():
        assert set(PLACEHOLDER.findall(english)) == set(PLACEHOLDER.findall(dutch)), english
        assert dutch.strip(), english


def test_every_primitive_is_documented():
    assert set(i18n.PRIMITIVE_DOCS) == set(animation.PRIMITIVES)


def test_editor_script_only_uses_strings_it_is_given():
    source = (REPO / "console" / "static" / "editor.js").read_text(encoding="utf-8")
    literal = set(re.findall(r"""T\[['"]([^'"]+)['"]""", source))
    literal |= {m for m in re.findall(r"\bT\.(\w+)", source)}
    dynamic = {"cube 1", "cube 2", "cube 3",                  # T['cube ' + n]
               "cube", "primitive", "color", "brightness", "speed", "offset"}  # T[key]
    assert literal - {"cube "} <= set(i18n.JS_KEYS)
    assert (literal - {"cube "}) | dynamic == set(i18n.JS_KEYS)
