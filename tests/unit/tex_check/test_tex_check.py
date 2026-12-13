from __future__ import annotations

import pytest

from openphysics.tex_check import (
    format_tex_errors_for_user,
    validate_node_content,
)


def test_plain_text_with_inline_math_is_valid() -> None:
    text = "Let $x \\in \\mathbb{R}$ and consider $f(x) = x^2$."
    assert validate_node_content(text) == []


def test_display_math_with_balanced_braces_is_valid() -> None:
    text = (
        "We define\n"
        "\\[\n"
        "  \\int_{0}^{1} f(x) \\, dx = \\sum_{n=1}^{\\infty} a_n.\n"
        "\\]\n"
        "Therefore the series converges."
    )
    assert validate_node_content(text) == []


def test_unclosed_inline_dollar_is_reported() -> None:
    text = "Let $x = 1 and consider the rest."
    errors = validate_node_content(text)
    assert len(errors) == 1
    assert errors[0].message.startswith("Unclosed math delimiter '$'")


def test_unclosed_display_bracket_is_reported() -> None:
    text = "We have \\[ x = 1 + y "
    errors = validate_node_content(text)
    assert len(errors) == 1
    assert "Unclosed math delimiter '\\['" in errors[0].message


def test_unbalanced_close_brace_in_math_segment() -> None:
    text = "Consider $\\frac{1}{2}}$."
    errors = validate_node_content(text)
    assert any("Unmatched '}'" in err.message for err in errors)


def test_unclosed_open_brace_in_math_segment() -> None:
    text = "Consider $\\frac{1}{2$ end."
    errors = validate_node_content(text)
    assert any("Unclosed '{'" in err.message for err in errors)


def test_escaped_dollar_outside_math_is_ignored() -> None:
    text = "The price is \\$5 and not math."
    assert validate_node_content(text) == []


def test_double_dollar_display_math() -> None:
    text = "Consider $$x = y + 1$$ end."
    assert validate_node_content(text) == []


def test_paren_display_math_is_valid() -> None:
    text = "Inline \\(x = 1\\) end."
    assert validate_node_content(text) == []


def test_empty_content_is_valid() -> None:
    assert validate_node_content("") == []


def test_pure_text_without_math_is_valid() -> None:
    assert validate_node_content("This node is purely descriptive prose.") == []


def test_format_tex_errors_for_user_produces_bulleted_block() -> None:
    text = "Bad $x$ and $y"
    errors = validate_node_content(text)
    rendered = format_tex_errors_for_user(errors)
    assert "TeX syntax error" in rendered
    assert "line 1" in rendered


def test_line_column_reporting_for_multiline_input() -> None:
    text = "Line one.\nLine two with $x = 1\nLine three."
    errors = validate_node_content(text)
    assert len(errors) == 1
    assert errors[0].line == 2


def test_balanced_command_arguments_pass() -> None:
    text = "$\\sqrt{x^2 + y^2}$ and $\\frac{a}{b}$ with text in between."
    assert validate_node_content(text) == []


@pytest.mark.parametrize(
    "good",
    [
        "$a + b$",
        "$$a + b$$",
        "\\(a + b\\)",
        "\\[a + b\\]",
        "Some text with $a$, $b$, and $c$ all separate.",
    ],
)
def test_known_good_inputs(good: str) -> None:
    assert validate_node_content(good) == []
