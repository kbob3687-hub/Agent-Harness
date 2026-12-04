"""Read ordinary document sections and compare source-backed rule values."""

import hashlib
import re
from unicodedata import normalize


# Explicit anchors remain valid for versioned packs. Other headings are ordinary source text.
ANCHOR = re.compile(r"(?P<doc>[\w.-]+)#(?P<key>[\w.-]+)(?:\s+(?P<title>.+))?")
HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)\s*$")
SUBJECT = re.compile(r"([\w][\w -]{0,78}?)\s*(?:[:：]|调整为|变更为|改为|设为|仅限|为)\s*(.+)", re.S)
FAMILY = re.compile(r"[\w][\w .-]{0,79}")


def assignment(body):
    """Only treat a single explicit assignment as a comparable value."""
    statement = body.strip().rstrip("。；;.")
    match = SUBJECT.fullmatch(statement)
    if match and match[2].strip() != "准" and not re.search(r"[。！？；;\n]", statement):
        return match[1].strip(), match[2].strip()
    return None


def sections(text, doc):
    heading, lines, seen = "", [], set()

    def flush():
        body = "\n".join(lines).strip()
        if not body:
            return
        anchor = ANCHOR.fullmatch(heading)
        if anchor:
            if anchor["doc"] != doc["id"]:
                raise ValueError(f"{heading} 归属错误")
            family = anchor["key"]
            yield f"{doc['id']}#{family}", family, anchor["title"] or family, body
            return
        statements = [line.strip() for line in lines if line.strip()]
        if all(assignment(line) for line in statements):
            paragraphs = statements
        else:
            # Keep exceptions and qualifications with the section they modify.
            paragraphs = [body] if heading else re.split(r"\n\s*\n", body)
        for paragraph in paragraphs:
            pair = assignment(paragraph)
            family = (pair[0] if pair else heading) or doc["title"]
            digest = hashlib.sha256((heading + "\0" + paragraph).encode()).hexdigest()[:20]
            ref = f"{doc['id']}#{digest}"
            if ref not in seen:
                seen.add(ref)
                yield ref, family, heading or family, paragraph

    for line in text.splitlines():
        if match := HEADING.fullmatch(line):
            yield from flush()
            heading, lines = match[1], []
        else:
            lines.append(line)
    yield from flush()


def document_sections(text, doc):
    # Legacy packs include a title and byline before the first anchored section.
    anchored = re.search(r"^#{1,6}[ \t]+[\w.-]+#[\w.-]+(?:[ \t]|$)", text, re.M)
    if anchored and not re.search(r"^#{2,6}\s", text[:anchored.start()], re.M):
        text = text[anchored.start():]
    return sections(text, doc)


def value_for(row):
    if row["rule_value"] is not None:
        return row["family"], row["rule_value"]
    text = row["body"].strip().rstrip("。；;.")
    if re.fullmatch(r"(?:以[^。！？；\n]+为准|仅(?:限|面向|适用于)[^。！？；\n]+)", text):
        return row["family"], text
    return assignment(text)


def different_values(left, right):
    if left["amount"] is not None and right["amount"] is not None and left["amount"] != right["amount"]:
        return True
    a, b = value_for(left), value_for(right)
    if not a or not b or a[0] != b[0]:
        return False
    return normalize("NFKC", a[1]).strip() != normalize("NFKC", b[1]).strip()
