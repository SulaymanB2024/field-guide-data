# UT Law section lookup

Students comparing sections need a term, section number, grading rules and enrollment restrictions. The exam table often omits all of them. This offline reader looks at the published section heading and registration block. It stops before meeting information and never opens sign-in links.

Choose a new private database path for `$snapshot`. The script reads the existing collector queue. Add `--queue /path/to/queue.sqlite` to build or verify against a different retained snapshot.

```sh
python3 -B scripts/section_index.py "$snapshot" --build
python3 -B scripts/section_index.py "$snapshot" --verify
python3 -B scripts/section_index.py "$snapshot" --find 392C --term 20272 --section 29725
python3 -B scripts/section_index.py "$snapshot" --find 284W-2
(cd scripts && python3 -B -m unittest test_section_index)
```

The lookup returns one JSON object per observation. The course ID must match exactly, including a topic suffix. Omit the term for history. Section numbers repeat across terms, so filtering by section also requires the term. The last digit of the term is 2 for spring, 6 for summer and 9 for fall. Online and alternate sections retain their own identifiers.

- Only complete, non-archive captures with a unique linked text, matching course title, section and term can supply evidence. The excerpt preserves registration details and grading context. Null fields remain unknown.
- `registration_at_capture` is the published status when the page was saved. Check the university before acting on enrollment, grading or eligibility. No live seat check is performed.
- The sources table includes excluded documents and the original hash. Excerpt offsets use Unicode characters in retained text, inclusive start and exclusive end. A separate SHA-256 covers that text. Verification replays every candidate through the recorded document boundary, including exclusions. The original HTML cannot be authenticated from extracted text.
- The database is private research staging. No refresh jobs, public guide edits or automated admissions result from this command.

## December 11, 2026 replay

The November 30–December 1 UTC captures yielded 6,565 sections across 59 terms, from fall 2007 through spring 2027. They included 397 distinct course IDs. Grading appeared in 5,451 sections, registration information in 6,564 and registration status at capture in 423. These are the retained pages only. They do not establish full historical coverage.
