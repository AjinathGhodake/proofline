Study the existing system before any requirements are written. Say what the code already does that the problem statement touches.

PROBLEM STATEMENT:
$brief

CODEBASE OVERVIEW:
$overview

TEST FILES:
$tests

Rules:
- Use only what the overview shows. Do not guess at files you cannot see.
- "areas": the files or folders the problem statement touches, each with a plain one-line role.
- "reuse": existing code the new work should build on instead of rewriting, and where it is.
- "risks": what could break or be hard (callers, shared state, missing tests).
- "gaps": what the problem statement asks for that the code does not do yet.
- "questions": at most 5 things a person should decide before work starts. Leave empty if none.
- Keep every string under 300 characters and "summary" under 800.

Reply with ONLY this JSON, nothing else:
{"summary":"...","areas":[{"path":"...","role":"..."}],"reuse":[{"what":"...","where":"..."}],"risks":["..."],"gaps":["..."],"questions":["..."]}
