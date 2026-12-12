"""Offline Texas A&M catalog index reader. Offsets apply to search.body, never raw HTML."""

import re

URL = re.compile(r"https://catalog\.tamu\.edu/(undergraduate|graduate)/course-descriptions/([a-z]{2,5})/")
FOOT = re.compile(r"© (\d{4})-(\d{4}) Texas A&M University College Station, Texas 77843\b")
CODE = r"(?:LAW\xa0[0-9]{4}[A-Z]?|[A-Z]{2,5}\xa0[0-9]{3}[A-Z]?)"
HEADING = re.compile(rf"(?<![\w/])({CODE})(?:/{CODE})* ")
NUMBER = r"\d{1,2}(?:\.\d{1,2})?"
CREDIT = re.compile(rf"\b(?:Credits? {NUMBER}(?:(?: to |-){NUMBER})?\.(?= *\n)|Credits 0\.(?= [A-Z]))")


def parse(url, body):
    """Return exact blocks or abstain on unsupported, truncated or ambiguous pages."""
    url_match = URL.fullmatch(url)
    if not url_match or not body:
        return []
    level, slug = url_match.groups()
    subject = slug.upper()
    anchors = list(re.finditer(rf"Status Archives {subject} ?- ?", body))
    if len(anchors) != 1:
        return []
    start = anchors[0].end()
    footers = list(FOOT.finditer(body, start))
    if len(footers) != 1:
        return []
    footer = footers[0]
    if int(footer[2]) != int(footer[1]) + 1:
        return []
    end = footer.start()
    credits = list(CREDIT.finditer(body, start, end))
    if not credits or len(credits) != len(re.findall(r"\bCredits? +\d", body[start:end])):
        return []
    # Walk backwards from each credits label to avoid treating prerequisite references as headings.
    previous = start
    rows = []
    for credit in credits:
        heads = list(HEADING.finditer(body, previous, credit.start()))
        if not heads:
            return []
        # A second sentence-initial course heading could be missing its credits.
        # Abstain rather than appending it to the preceding course.
        for candidate in heads[:-1]:
            if (
                body[candidate.start() - 2 : candidate.start()] in (". ", ") ")
                and candidate[1].startswith(subject + "\xa0")
                and body[candidate.end()].isupper()
            ):
                return []
        head = heads[-1]
        title = body[head.end() : credit.start()].strip()
        if not head[1].startswith(subject + "\xa0") or len(title) > 160 or "\n" in title:
            return []
        if rows and body[head.start() - 2 : head.start()] not in (". ", ") "):
            return []
        rows.append(
            dict(
                course_code=head[1].replace("\xa0", " "),
                title=title,
                credits_text=credit.group(),
                catalog_year=footer[1] + "-" + footer[2],
                level=level,
                start=head.start(),
                credit_end=credit.end(),
            )
        )
        previous = credit.end()
    for candidate in HEADING.finditer(body, previous, end):
        if (
            body[candidate.start() - 2 : candidate.start()] in (". ", ") ")
            and candidate[1].startswith(subject + "\xa0")
            and body[candidate.end()].isupper()
        ):
            return []
    result = []
    for i, row in enumerate(rows):
        stop = rows[i + 1]["start"] if i + 1 < len(rows) else end
        description = body[row.pop("credit_end") : stop].strip()
        # A bare zero-credit code is a boundary, never a title or an inferred course.
        if not row["title"] and row["credits_text"] == "Credits 0." and not description:
            continue
        if not row["title"] or not description:
            return []
        row["excerpt"] = body[row["start"] : stop].rstrip()
        row["end"] = row["start"] + len(row["excerpt"])
        result.append(row)
    return result
