# IETF: Process & Formatting Reference

Research notes, 2026-10-07. Sources listed at the bottom.

## 1. The core fact to internalize

You do not "write an RFC." You write an **Internet-Draft (I-D)** and shepherd it
through a stream until some body approves it for publication; the RFC Editor then
publishes it and assigns the number. The number is assigned at the *end*. An I-D
may never cite itself as an RFC or imply standards status.

## 2. Pick a stream (this decides everything else)

| Stream | Approver | Use when |
|---|---|---|
| **IETF** | IESG (after WG consensus + IETF Last Call) | You want a real standard with community buy-in. Slowest, highest authority. |
| **IETF, AD-sponsored** | IESG, via an Area Director, no WG | No WG fits, but the work is IETF-relevant. Needs an AD willing to sponsor. |
| **Independent (ISE)** | Independent Submission Editor | Informational/Experimental only. Vendor protocol docs, retrospectives, ideas not ready for standardization, humor (April 1). |
| **IRTF / IAB / Editorial** | IRSG / IAB / RSAB | Research group output, architectural statements, RFC-series policy. |

ISE explicitly **will not** publish: anything that creates operational/security
risk, internal implementation descriptions, foundational formats meant to be built
on by standards, new IANA registries (generally), or work that conflicts with
IETF work. ISE output cannot be Standards Track or BCP.

ISE criteria (not all required): improves interoperability / contributes to
continuous improvement of the Internet / provides the community some levity.
Submit: post the I-D, fill the independent-submissions template, email
rfc-ise@rfc-editor.org.

## 3. Intended status (goes in the header, is only an aspiration)

- **Standards Track**: Proposed Standard → Internet Standard (two levels since
  RFC 6410; "Draft Standard" is gone).
- **Best Current Practice (BCP)**: operational/process guidance, consensus-driven.
- **Informational**: describes something; no consensus claim about quality.
- **Experimental**: may work, needs deployment experience.
- **Historic**: retired.

## 4. IETF-stream path, realistically

1. Write and submit `draft-<yourname>-<topic>-00` as an individual draft.
2. Find the right WG (or BOF if none exists). Join its mailing list. Lurk, read the
   charter, read existing drafts.
3. Present/discuss on-list. Mailing list is where the work happens, not meetings.
4. Ask chairs for an **adoption call**. On adoption the name changes to
   `draft-ietf-<wg>-<topic>-00` and version resets to 00. Chairs appoint
   authors/editors; the document now belongs to the WG, not you.
5. Iterate to **rough consensus** (substantial majority, minority views
   considered; chairs judge it, no voting).
6. **WG Last Call** → shepherd write-up → **IESG review** → **IETF Last Call**
   (4 weeks) → IESG ballot.
7. RFC Editor queue: editing, IANA actions, **AUTH48** (authors sign off on final
   text — only the authors listed in the header can).

Expect 1-3 years for Standards Track. Months for ISE if the draft is clean.

## 5. Internet-Draft mechanics

- **Name**: `draft-{source}-{shortname}-{VV}`; lowercase, digits, hyphens only.
  `source` = your surname for individual drafts, or `ietf`/`irtf`/`iab` + WG
  acronym once adopted. Reserved: `iana`, `rfc-editor`, WG acronyms you aren't.
- **Version**: two digits, starts `00`, increments by 1, resets to `00` on adoption.
- **Expiry**: 185 days after posting, unless held by IESG/ISE review. Repost to refresh.
- **Submission**: Datatracker submission tool. xml2rfc **v3 XML** preferred (v2
  accepted). Plain text accepted but discouraged. Email confirmation required —
  don't submit at the deadline.
- **Validation**: run `idnits` (and the Datatracker's own checks) before submitting.
- **Cutoff**: drafts freeze ~2 weeks before each IETF meeting.

## 6. Required document structure (RFC 7322 style guide)

Front matter (boilerplate; tooling generates it):
- First-page header: authors, org, series info, intended status, expiry date
- Title (centered; expand abbreviations; capitalize major words; don't put
  "Standard"/"Experimental"/etc. in the title)
- **Abstract** — 50-150 words, self-contained, **no citations**, must stand alone
  in announcements
- **Status of This Memo** — must include:
  "This Internet-Draft is submitted in full conformance with the provisions of
  BCP 78 and BCP 79." A draft without the IPR boilerplate is **rejected**; the
  Secretariat will not add it for you.
- **Copyright Notice** — pick an IPR value: `trust200902` (normal),
  `pre5378Trust200902`, `noModificationTrust200902`, `noDerivativesTrust200902`
- Table of Contents

Body (numbered):
1. **Introduction** (required) — motivation, applicability
2. **Conventions / Requirements Language** — if you use MUST/SHOULD/MAY, cite
   RFC 2119 **and** RFC 8174 normatively and use the BCP 14 boilerplate
3. Your technical content
4. **IANA Considerations** (required; say "This document has no IANA actions."
   if none — the RFC Editor removes an empty one at publication but the draft
   must have it). Use `TBD1`, `TBD2` placeholders for values to be assigned.
   Guidance: RFC 8126.
5. **Security Considerations** (required, and must be substantive — not "none").
   Guidance: RFC 3552.
6. **References** — split **Normative** (needed to implement/understand) and
   **Informative**. Alphanumeric by tag. Every citation needs an entry and vice
   versa. Citations are `[RFC2119]` (no space); prose is "RFC 2119" (with space).
   I-Ds may only be **informative** references, cited with version + date.

Back matter (unnumbered): Appendices (A, B, …), Acknowledgements, Contributors,
**Authors' Addresses** (required).

If you update/obsolete an RFC: say so in the abstract, explain why in the
introduction, and include a **Summary of Changes** section.

Other rules: max 5 authors in the header; header authors == Authors' Addresses
and they are who signs AUTH48; 72-char lines (69 for code) in text output; UTF-8;
no footnotes; use `example.com`, `192.0.2.0/24`, `2001:db8::/32`, no real phone
numbers; cite section numbers not page numbers; URIs in angle brackets.

## 7. Toolchain (nothing installed locally yet)

Recommended: author in **Markdown with kramdown-rfc**, output xml2rfc v3 XML,
render with **xml2rfc**. Diff-friendly, good for git review.

```sh
gem install kramdown-rfc2629     # provides kramdown-rfc
pip3 install xml2rfc             # or pipx install xml2rfc
pip3 install idnits              # or use the Datatracker checker
kramdown-rfc draft-foo.md > draft-foo.xml
xml2rfc --text --html draft-foo.xml
```

Alternatives: raw xml2rfc v3 XML (RFC 7991), mmark, AsciiRFC.
The martinthomson/i-d-template GitHub repo gives CI + auto-published HTML.

## 8. Three related documents

Options, roughly in order of preference:
- **Separate drafts, one cluster**: each is its own I-D with its own name; they
  reference each other normatively. The RFC Editor handles this as a *cluster*
  and publishes them together. This is the normal pattern (e.g. architecture +
  protocol + registry/YANG split).
- Watch for normative reference loops — allowed within a cluster, but they must
  all advance together, so the slowest one gates the rest.
- Decide early: does each need its own intended status? A common split is
  Informational architecture doc + Standards Track protocol doc(s).
- One draft can be "the" anchor that the others extend; keep terminology in
  exactly one of them and have the others cite it.

## Sources

- https://www.rfc-editor.org/rfc/rfc7322.html — RFC Style Guide
- https://ietf.github.io/id-guidelines/ — Guidelines to Authors of Internet-Drafts
- https://github.com/ietf/authors.ietf.org/blob/main/required-content.md — required content
- https://authors.ietf.org/ — Internet-Draft Author Resources
- https://www.rfc-editor.org/about/independent/ — Independent Submission stream
- https://www.ietf.org/process/wgs/ — Guide to IETF Working Groups
- https://www.ietf.org/about/participate/tao/ — Tao of the IETF
- https://www.rfc-editor.org/rfc/rfc2026.html — Internet Standards Process (BCP 9)
- https://datatracker.ietf.org/doc/html/rfc6410 — two maturity levels
- https://www.rfc-editor.org/info/rfc7991/ — xml2rfc v3 vocabulary
- https://github.com/cabo/kramdown-rfc — kramdown-rfc
- https://ietf-tools.github.io/xml2rfc/ — xml2rfc docs
