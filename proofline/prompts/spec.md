Turn this problem statement into testable requirements for the existing codebase.

PROBLEM STATEMENT:
$brief

CODEBASE OVERVIEW:
$overview

Rules:
- One requirement = one observable behaviour. Split compound sentences.
- Give each requirement 1 to 4 acceptance criteria written as "WHEN <situation> THEN <expected result>".
- Only what the statement asks for. Do not invent extra features.
- Give each requirement a "priority" and a one-line "why" (max 200 characters): "must" = the problem statement fails without it, "should" = expected but not fatal to leave out, "could" = nice to have. Use the analysis of the existing system in the overview to judge. At most $must_share_pct% of the requirements may be "must": rank them and keep "must" for the ones the problem statement cannot do without.
- If something is ambiguous, pick the most conservative reading and record it in "assumptions".

Reply with ONLY this JSON, nothing else:
{"requirements":[{"id":"R1","text":"...","acceptance":["WHEN ... THEN ..."],"priority":"must","why":"..."}],"assumptions":["..."]}
