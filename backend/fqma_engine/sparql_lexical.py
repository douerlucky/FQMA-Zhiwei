"""Small SPARQL lexical helpers shared by generation and validation.

These helpers deliberately do not interpret graph semantics.  They only keep
IRIREF detection separate from comparison operators, comments and string
literals so an execution gate cannot mistake ``?p < 0.2`` or ``"<text>"`` for
a relative IRI.
"""

from __future__ import annotations


def mask_sparql_comments_and_strings(query: str) -> str:
    """Blank comments and string literals while preserving source offsets.

    Dependency placeholders are workflow syntax rather than SPARQL tokens.
    Searching the raw text would therefore accept examples hidden in a
    comment or quoted literal as an executable ``FILTER``.  This small lexer
    replaces those regions with spaces (but preserves newlines and length),
    so callers can safely run structural regexes and still use match offsets
    against the original query.  IRIREFs are skipped as lexical units because
    their fragment ``#`` is data, not the start of a comment.
    """

    text = query or ""
    masked = list(text)
    index = 0
    length = len(text)

    def blank(start: int, end: int) -> None:
        for position in range(start, min(end, length)):
            if text[position] not in {"\n", "\r"}:
                masked[position] = " "

    while index < length:
        char = text[index]

        if char == "#":
            newline = text.find("\n", index + 1)
            end = length if newline < 0 else newline
            blank(index, end)
            index = end
            continue

        if char in {"'", '"'}:
            quote = char
            delimiter = quote * (3 if text.startswith(quote * 3, index) else 1)
            start = index
            index += len(delimiter)
            while index < length:
                if text[index] == "\\":
                    index = min(length, index + 2)
                    continue
                if text.startswith(delimiter, index):
                    index += len(delimiter)
                    break
                index += 1
            blank(start, index)
            continue

        if char == "<":
            # Preserve valid-looking IRIREFs, including ``#`` fragments.  A
            # comparison operator and the workflow ``<<SUBQUERY_n>>`` marker
            # do not satisfy this lexical shape and are scanned normally.
            next_char = text[index + 1] if index + 1 < length else ""
            if next_char and not next_char.isspace() and next_char not in {"=", "<"}:
                end = text.find(">", index + 1)
                if end >= 0:
                    body = text[index + 1:end]
                    if not any(
                        value.isspace() or value in '<>{}|^`"'
                        for value in body
                    ):
                        index = end + 1
                        continue

        index += 1

    return "".join(masked)


def dependency_placeholders_as_sparql_literals(query: str) -> str:
    """Make real workflow placeholders parseable without touching examples.

    A placeholder inside a quoted string/comment is ordinary text and must be
    left alone. Only lexical placeholders in executable query text are
    replaced by temporary string literals for rdflib parsing.
    """

    import re

    original = query or ""
    structural = mask_sparql_comments_and_strings(original)
    matches = list(re.finditer(r"<<SUBQUERY_(\d+)>>", structural))
    result = original
    for match in reversed(matches):
        replacement = f'"__FQMA_SUBQUERY_{match.group(1)}__"'
        result = result[:match.start()] + replacement + result[match.end():]
    return result


def sparql_iri_refs(query: str) -> list[str]:
    """Return lexical ``<...>`` IRIREF bodies outside strings/comments.

    SPARQL uses the same ``<`` character for IRIREF tokens and numeric
    comparisons.  A regex spanning to the next ``>`` cannot distinguish the
    two and also sees examples inside comments and string literals.  This
    compact scanner follows only the lexical states needed for that decision;
    the full parser remains responsible for SPARQL syntax.
    """

    text = query or ""
    values: list[str] = []
    index = 0
    length = len(text)

    while index < length:
        char = text[index]

        if char == "#":
            newline = text.find("\n", index + 1)
            index = length if newline < 0 else newline + 1
            continue

        if char in {"'", '"'}:
            quote = char
            triple = text.startswith(quote * 3, index)
            delimiter = quote * (3 if triple else 1)
            index += len(delimiter)
            while index < length:
                if text[index] == "\\":
                    # Escaped quote/backslash (and unicode escapes) cannot end
                    # the current lexical string token.
                    index += 2
                    continue
                if text.startswith(delimiter, index):
                    index += len(delimiter)
                    break
                index += 1
            continue

        if char == "<":
            # Whitespace (or '=') immediately after '<' proves a comparison,
            # not an IRIREF.  RDF-star '<<' is likewise not an IRIREF token.
            next_char = text[index + 1] if index + 1 < length else ""
            if next_char and not next_char.isspace() and next_char not in {"=", "<"}:
                end = text.find(">", index + 1)
                if end >= 0:
                    body = text[index + 1:end]
                    # IRIREF grammar forbids whitespace and these delimiters.
                    # Requiring that lexical shape prevents a later comparison
                    # operator from being consumed as the closing bracket.
                    if not any(
                        value.isspace() or value in '<>{}|^`"'
                        for value in body
                    ):
                        values.append(body)
                        index = end + 1
                        continue

        index += 1

    return values
